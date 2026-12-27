"""Candidate onboarding attestation, exam sitting lifecycle, telemetry, recordings, events, and proctoring actions."""

from __future__ import annotations

import hmac
import json
import secrets
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response

from core import config, database, security
from core.schemas import AnswersIn, AttemptIn, AttemptOut, CommandIn, EventIn, GradeIn, LiveIn, OnboardingAttestIn, QuestionOut, ReviewIn
from routes import auth, id_checks, invites, questions, skills
from services import attempt_service, hiring_service, pdf_scorecard

router = APIRouter()


@router.post("/api/onboarding/attest")
def attest_onboarding(body: OnboardingAttestIn, request: Request) -> dict[str, object]:
    auth.RATE_LIMITER.check(
        "onboarding_attest",
        security.real_client_ip(request),
        config.CANDIDATE_FLOW_RATE_LIMIT,
        300,
        "Too many onboarding verification attempts. Wait a few minutes and try again.",
    )
    raw_invite = body.inviteCode.strip() if body.inviteCode else None
    invite_code = invites._resolve_invite_input(raw_invite) if raw_invite else None
    if config.REQUIRE_INVITE and not invite_code:
        raise HTTPException(status_code=403, detail="An invite code is required to start this assessment")
    candidate_name = body.candidateName.strip()
    profile_id = body.profileId
    with database.open_db() as conn:
        if invite_code:
            invite = invites.validate_invite_row(conn.execute("SELECT * FROM invites WHERE code = ?", (invite_code,)).fetchone())
            profile_id = invite["profile_id"]
            if invite["candidate_name"]:
                candidate_name = str(invite["candidate_name"])
        if profile_id not in config.PROFILES:
            raise HTTPException(status_code=400, detail="Unknown security level")
        if (config.REQUIRE_INVITE or invite_code) and (profile_id == "practice" or body.profileId == "practice"):
            raise HTTPException(status_code=403, detail="Practice mode is disabled for invited or protected assessments")
        if profile_id != "practice":
            if not body.faceMatched:
                raise HTTPException(status_code=403, detail="Complete identity face matching before starting the assessment")
            if config.REQUIRE_ID_CHECK and not body.idCheckId:
                raise HTTPException(status_code=403, detail="Upload a PAN or Aadhaar card before this sitting")
            if body.idCheckId:
                id_row = conn.execute("SELECT * FROM id_checks WHERE id = ?", (body.idCheckId,)).fetchone()
                if id_row is None or id_row["status"] != "approved":
                    raise HTTPException(status_code=403, detail="The centre has not approved this ID check")
                reused = conn.execute("SELECT id FROM attempts WHERE id_check_id = ? LIMIT 1", (body.idCheckId,)).fetchone()
                if reused is not None:
                    raise HTTPException(status_code=409, detail="This ID check was already used for another sitting")
                expected_check_tok = id_row["check_token"] if "check_token" in id_row.keys() else None
                if not expected_check_tok or not body.checkToken or not hmac.compare_digest(str(expected_check_tok), body.checkToken.strip()):
                    raise HTTPException(status_code=403, detail="ID check verification token is missing or invalid")
                if id_row["candidate_name"] and id_row["candidate_name"].strip().lower() != candidate_name.lower():
                    raise HTTPException(status_code=403, detail="Candidate name does not match the verified ID check")
            if body.roomSessionId:
                rm_row = conn.execute("SELECT id, token FROM room_sessions WHERE id = ?", (body.roomSessionId,)).fetchone()
                if rm_row is None:
                    raise HTTPException(status_code=403, detail="Room camera session was not found")
                if not body.roomToken or not hmac.compare_digest(str(rm_row["token"]), body.roomToken.strip()):
                    raise HTTPException(status_code=403, detail="Room camera verification token is missing or invalid")
    nonce = secrets.token_hex(12)
    payload = {
        "nonce": nonce,
        "sub": candidate_name.lower(),
        "profile": profile_id,
        "invite": invite_code or "",
        "idCheckId": body.idCheckId or "",
        "exp": int(time.time()) + 600,
    }
    tok = security.sign_token(config.SIGNING_SECRET, "ONB1", payload)
    return {"onboardingToken": tok, "expiresInSec": 600}


@router.post("/api/attempts", response_model=AttemptOut)
def create_attempt(
    body: AttemptIn,
    request: Request,
    x_proctor_client: str | None = Header(default=None),
) -> AttemptOut:
    raw_invite = body.inviteCode.strip() if body.inviteCode else None
    invite_code = invites._resolve_invite_input(raw_invite) if raw_invite else None
    if config.REQUIRE_INVITE and not invite_code:
        raise HTTPException(status_code=403, detail="An invite code is required to start this assessment")
    attempt_id = f"PA-{uuid.uuid4().hex[:8].upper()}"
    candidate_token = secrets.token_urlsafe(24)
    profile_id = body.profileId
    skill_val = questions.normalize_skill_filter(body.skill)
    limit_count: int | None = None
    candidate_name = body.candidateName.strip()
    ua_hash = security.fingerprint_user_agent(request)
    with database.open_db() as conn:
        default_pass_pct, default_min_trust = hiring_service.get_cutoff_settings(conn)
        pass_cutoff = default_pass_pct
        trust_cutoff = default_min_trust
        if invite_code:
            invite = invites.validate_invite_row(conn.execute("SELECT * FROM invites WHERE code = ?", (invite_code,)).fetchone())
            profile_id = invite["profile_id"]
            if "skill" in invite.keys() and invite["skill"]:
                skill_val = invite["skill"]
            if "question_count" in invite.keys() and invite["question_count"]:
                limit_count = int(invite["question_count"])
            if invite["candidate_name"]:
                candidate_name = invite["candidate_name"]
            if "pass_score_percent" in invite.keys() and invite["pass_score_percent"] is not None:
                pass_cutoff = float(invite["pass_score_percent"])
            if "min_trust_score" in invite.keys() and invite["min_trust_score"] is not None:
                trust_cutoff = int(invite["min_trust_score"])
        if profile_id not in config.PROFILES:
            raise HTTPException(status_code=400, detail="Unknown security level")
        if (config.REQUIRE_INVITE or invite_code) and (profile_id == "practice" or body.profileId == "practice"):
            raise HTTPException(status_code=403, detail="Practice mode is disabled for invited or protected assessments")
        auth.require_real_sitting_client(profile_id, x_proctor_client, request=request)
        id_checks.require_approved_id_check(conn, profile_id, body.idCheckId, candidate_name=candidate_name)
        if config.STRICT_ONBOARDING and profile_id != "practice":
            if not body.onboardingToken:
                raise HTTPException(status_code=403, detail="Complete pre-exam onboarding verification before starting")
            try:
                onb = security.verify_token(config.SIGNING_SECRET, body.onboardingToken, "ONB1")
            except ValueError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            if (
                str(onb.get("sub") or "") != candidate_name.strip().lower()
                or str(onb.get("profile") or "") != profile_id
                or str(onb.get("invite") or "") != (invite_code or "")
                or ((config.REQUIRE_ID_CHECK or body.idCheckId) and str(onb.get("idCheckId") or "") != (body.idCheckId or ""))
            ):
                raise HTTPException(status_code=403, detail="Onboarding verification token does not match this candidate sitting")
            attempt_service._consume_nonce(conn, str(onb.get("nonce") or ""), "onboarding")
        if invite_code:
            cur = conn.execute(
                "UPDATE invites SET used_count = used_count + 1 WHERE code = ? AND used_count < max_uses AND (revoked IS NULL OR revoked = 0)",
                (invite_code,),
            )
            if getattr(cur, "rowcount", 1) == 0:
                raise HTTPException(status_code=409, detail="Invite code has already been used")
        if skill_val:
            check_info = skills.analyze_skill_in_db(conn, skill_val)
            exact = check_info.get("exactMatch")
            canonical = check_info.get("canonicalMatch")
            if exact and isinstance(exact, dict):
                skill_val = str(exact["skill"])
            elif canonical and isinstance(canonical, dict):
                skill_val = str(canonical["skill"])
        duration_ms = config.PROFILE_DURATION_MS[profile_id]
        question_order = questions.build_question_order(conn, attempt_id, candidate_name, skill_val, limit_count)
        initial_room_shot: str | None = None
        initial_live_at: str | None = None
        if body.roomSessionId:
            rm_initial = conn.execute(
                "SELECT room_shot, updated_at FROM room_sessions WHERE id = ?",
                (body.roomSessionId,),
            ).fetchone()
            if rm_initial is not None and rm_initial["room_shot"]:
                initial_room_shot = rm_initial["room_shot"]
                initial_live_at = rm_initial["updated_at"] or config.now_iso()
        started_str = config.now_iso()
        conn.execute(
            """
            INSERT INTO attempts (
              id, candidate_name, profile_id, skill, exam_title, duration_ms,
              status, started_at, candidate_token, invite_code, question_order_json, last_heartbeat_at,
              id_check_id, room_session_id, live_room_shot, live_at, candidate_ua_hash,
              pass_score_percent, min_trust_score
            )
            VALUES (?, ?, ?, ?, ?, ?, 'in_progress', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                attempt_id,
                candidate_name,
                profile_id,
                skill_val,
                body.examTitle.strip(),
                duration_ms,
                started_str,
                candidate_token,
                invite_code,
                json.dumps(question_order),
                started_str,
                body.idCheckId,
                body.roomSessionId,
                initial_room_shot,
                initial_live_at,
                ua_hash,
                pass_cutoff,
                trust_cutoff,
            ),
        )
        if body.roomSessionId:
            conn.execute(
                "UPDATE room_sessions SET attempt_id = ? WHERE id = ?",
                (attempt_id, body.roomSessionId),
            )
        conn.commit()
        attempt = attempt_service.load_attempt(conn, attempt_id, include_token=True)
    skills._maybe_replenish_skill(skill_val)
    return attempt


@router.get("/api/attempts/{attempt_id}/scorecard.pdf")
def get_attempt_scorecard_pdf(
    attempt_id: str,
    authorization: str | None = Header(default=None),
) -> Response:
    role = auth.require_proctor(authorization)
    with database.open_db() as conn:
        attempt = attempt_service.load_attempt(conn, attempt_id, include_shot=True, include_results=True)
        pdf_bytes = pdf_scorecard.build_scorecard_pdf(attempt)
        database.record_audit(conn, role, "scorecard_exported", attempt_id, f"Exported PDF scorecard ({attempt.verdictLabel}).")
        conn.commit()
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{attempt_id}-scorecard.pdf"'},
    )


@router.get("/api/attempts/{attempt_id}/questions", response_model=list[QuestionOut])
def attempt_questions(
    attempt_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
    x_candidate_token: str | None = Header(default=None),
) -> list[QuestionOut]:
    is_staff = auth.staff_signed_in(authorization)
    with database.open_db() as conn:
        row = conn.execute(f"SELECT {attempt_service._ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        if not is_staff:
            auth.require_candidate(row, x_candidate_token, request=request)
        raw_order = row["question_order_json"] if "question_order_json" in row.keys() else None
        if raw_order:
            order_items = json.loads(raw_order)
            qids = [str(item["id"]) for item in order_items if isinstance(item, dict) and item.get("id")]
            if qids:
                placeholders = ", ".join("?" for _ in qids)
                q_rows = conn.execute(f"SELECT * FROM questions WHERE id IN ({placeholders})", tuple(qids)).fetchall()
            else:
                q_rows = []
        else:
            skill_filter = questions.normalize_skill_filter(row["skill"] if "skill" in row.keys() else None)
            if skill_filter:
                q_rows = conn.execute(
                    "SELECT * FROM questions WHERE LOWER(skill) = LOWER(?) ORDER BY position, id",
                    (skill_filter,),
                ).fetchall()
            else:
                q_rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
    by_id = {q["id"]: q for q in q_rows}
    if not raw_order:
        return [questions.question_out(q, is_staff) for q in q_rows]
    order_items = json.loads(raw_order)
    ordered: list[QuestionOut] = []
    for item in order_items:
        qid = item.get("id")
        if qid in by_id:
            ordered.append(questions.question_out(by_id[qid], is_staff, item.get("options")))
    return ordered


@router.get("/api/attempts", response_model=list[AttemptOut])
def list_attempts(
    limit: int = 250,
    authorization: str | None = Header(default=None),
) -> list[AttemptOut]:
    auth.require_proctor(authorization)
    with database.open_db() as conn:
        return attempt_service._list_attempt_summaries(conn, limit=limit)


@router.get("/api/attempts/{attempt_id}", response_model=AttemptOut)
def get_attempt(
    attempt_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    is_proctor = auth.proctor_signed_in(authorization)
    cols = "*" if is_proctor else attempt_service._ATTEMPT_META_COLS
    with database.open_db() as conn:
        row = conn.execute(f"SELECT {cols} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        if not is_proctor:
            auth.require_candidate(row, x_candidate_token, request=request)
        return attempt_service.load_attempt(
            conn,
            attempt_id,
            include_shot=is_proctor,
            include_results=is_proctor,
            pre_row=row,
        )


@router.post("/api/attempts/{attempt_id}/heartbeat", response_model=AttemptOut)
def heartbeat_attempt(
    attempt_id: str,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    with database.open_db() as conn:
        row = conn.execute(f"SELECT {attempt_service._ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        auth.require_candidate(row, x_candidate_token, request=request)
        if row["status"] == "in_progress":
            now_str = config.now_iso()
            conn.execute("UPDATE attempts SET last_heartbeat_at = ? WHERE id = ?", (now_str, attempt_id))
            conn.commit()
            row = conn.execute(f"SELECT {attempt_service._ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
            if attempt_service.apply_heartbeat_watch(conn, attempt_id, row=row):
                row = None
        return attempt_service.load_attempt(conn, attempt_id, pre_row=row, skip_events=True)


@router.post("/api/attempts/{attempt_id}/live", response_model=AttemptOut)
def post_live_view(
    attempt_id: str,
    body: LiveIn,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    face = config.clip_shot(body.faceShot)
    room = config.clip_shot(body.roomShot)
    screen = config.clip_shot(body.screenShot)
    with database.open_db() as conn:
        row = conn.execute(f"SELECT {attempt_service._ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        auth.require_candidate(row, x_candidate_token, request=request)
        now_str = config.now_iso()
        conn.execute(
            """
            UPDATE attempts
            SET live_face_shot = COALESCE(?, live_face_shot),
                live_room_shot = COALESCE(?, live_room_shot),
                live_screen_shot = COALESCE(?, live_screen_shot),
                live_at = ?
            WHERE id = ?
            """,
            (face, room, screen, now_str, attempt_id),
        )
        conn.commit()
        return attempt_service.load_attempt(conn, attempt_id, pre_row=row, skip_events=True, check_lifecycle=False)


def _save_screen_chunk_sync(
    attempt_id: str,
    payload: bytes,
    request: Request,
    x_candidate_token: str | None,
) -> dict[str, object]:
    with database.open_db() as conn:
        row = conn.execute(f"SELECT {attempt_service._ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        auth.require_candidate(row, x_candidate_token, request=request)
        seq_row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS n FROM screen_chunks WHERE attempt_id = ?",
            (attempt_id,),
        ).fetchone()
        seq = int(seq_row["n"]) + 1
        folder = config.RECORDINGS_DIR / attempt_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"screen-{seq:04d}.webm"
        path.write_bytes(payload)
        conn.execute(
            "INSERT INTO screen_chunks (attempt_id, seq, path, created_at) VALUES (?, ?, ?, ?)",
            (attempt_id, seq, str(path), config.now_iso()),
        )
        conn.commit()
    return {"seq": seq}


@router.post("/api/attempts/{attempt_id}/screen")
async def post_screen_chunk(
    attempt_id: str,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> dict[str, object]:
    payload = await request.body()
    if not payload or len(payload) > config.MAX_CLIP_BYTES:
        raise HTTPException(status_code=400, detail="Screen recording chunk is missing or too large")
    return await run_in_threadpool(_save_screen_chunk_sync, attempt_id, payload, request, x_candidate_token)


def _save_room_scan_sync(
    attempt_id: str,
    payload: bytes,
    request: Request,
    x_candidate_token: str | None,
) -> dict[str, object]:
    with database.open_db() as conn:
        row = conn.execute(f"SELECT {attempt_service._ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        auth.require_candidate(row, x_candidate_token, request=request)
        folder = config.RECORDINGS_DIR / attempt_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "room-scan.webm"
        path.write_bytes(payload)
        conn.execute("UPDATE attempts SET room_scan_path = ? WHERE id = ?", (str(path), attempt_id))
        conn.commit()
    return {"ok": True}


@router.post("/api/attempts/{attempt_id}/room-scan")
async def post_room_scan(
    attempt_id: str,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> dict[str, object]:
    payload = await request.body()
    if not payload or len(payload) > config.MAX_CLIP_BYTES:
        raise HTTPException(status_code=400, detail="Room scan is missing or too large")
    return await run_in_threadpool(_save_room_scan_sync, attempt_id, payload, request, x_candidate_token)


@router.get("/api/attempts/{attempt_id}/screen/{seq}")
def get_screen_chunk(
    attempt_id: str,
    seq: int,
    authorization: str | None = Header(default=None),
) -> FileResponse:
    auth.require_proctor(authorization)
    with database.open_db() as conn:
        row = conn.execute(
            "SELECT path FROM screen_chunks WHERE attempt_id = ? AND seq = ?",
            (attempt_id, seq),
        ).fetchone()
    if row is None or not Path(row["path"]).is_file():
        raise HTTPException(status_code=404, detail="Screen recording chunk not found")
    return FileResponse(Path(row["path"]), media_type="video/webm")


@router.get("/api/attempts/{attempt_id}/room-scan")
def get_room_scan(attempt_id: str, authorization: str | None = Header(default=None)) -> FileResponse:
    auth.require_proctor(authorization)
    with database.open_db() as conn:
        row = conn.execute("SELECT room_scan_path FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None or not row["room_scan_path"] or not Path(row["room_scan_path"]).is_file():
        raise HTTPException(status_code=404, detail="Room scan not found")
    return FileResponse(Path(row["room_scan_path"]), media_type="video/webm")


@router.put("/api/attempts/{attempt_id}/answers", response_model=AttemptOut)
def save_answers(
    attempt_id: str,
    body: AnswersIn,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    with database.open_db() as conn:
        row = conn.execute(f"SELECT {attempt_service._ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        auth.require_candidate(row, x_candidate_token, request=request)
        if attempt_service.close_if_expired(conn, attempt_id, row=row):
            raise HTTPException(status_code=409, detail="Attempt is already closed")
        if row["status"] != "in_progress":
            raise HTTPException(status_code=409, detail="Attempt is already closed")
        if attempt_service.apply_heartbeat_watch(conn, attempt_id, row=row):
            row = conn.execute(f"SELECT {attempt_service._ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if "paused_at" in row.keys() and row["paused_at"]:
            raise HTTPException(status_code=409, detail="Exam is currently paused by the proctor")
        if "heartbeat_lost_at" in row.keys() and row["heartbeat_lost_at"]:
            raise HTTPException(status_code=409, detail="Exam is paused because the session server lost contact")
        if config.now_utc() > attempt_service.deadline_for(row):
            raise HTTPException(status_code=409, detail="The server deadline has passed")
        answers_str = json.dumps(body.answers)
        conn.execute("UPDATE attempts SET answers_json = ? WHERE id = ?", (answers_str, attempt_id))
        conn.commit()
        return attempt_service.load_attempt(conn, attempt_id, skip_events=True, check_lifecycle=False)


@router.post("/api/attempts/{attempt_id}/events", response_model=AttemptOut)
def add_event(
    attempt_id: str,
    body: EventIn,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    if not body.id.strip() or not body.signal.strip() or not body.level.strip():
        raise HTTPException(status_code=400, detail="Event id, signal, and level are required")
    raw_shot = body.shot if body.shot and len(body.shot) <= config.MAX_SHOT_BYTES else None
    stored_shot = config.encrypt_shot(raw_shot)
    with database.open_db() as conn:
        row = conn.execute(f"SELECT {attempt_service._ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        auth.require_candidate(row, x_candidate_token, request=request)
        conn.execute(
            """
            INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall, shot)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (id) DO NOTHING
            """,
            (body.id, attempt_id, body.signal, body.level, body.message, body.detail, body.at, body.wall, stored_shot),
        )
        if config.AUTO_LOCK_STRIKES and row["status"] == "in_progress" and body.level in config.FLAG_LEVELS:
            max_strikes = config.PROFILE_MAX_STRIKES.get(row["profile_id"])
            paused_now = row["paused_at"] if "paused_at" in row.keys() else None
            if max_strikes and not paused_now:
                open_row = conn.execute(
                    "SELECT COUNT(*) AS n FROM events WHERE attempt_id = ? AND level IN ('flag', 'live') AND (review IS NULL OR review = '')",
                    (attempt_id,),
                ).fetchone()
                open_count = int(open_row["n"]) if open_row is not None else 0
                if open_count >= max_strikes:
                    now = config.now_utc()
                    now_str = now.isoformat()
                    wall_ms = int(now.timestamp() * 1000)
                    msg = f"Exam auto-paused: {open_count} integrity flags reached the {max_strikes}-strike limit."
                    conn.execute(
                        "UPDATE attempts SET paused_at = ?, proctor_message = ?, proctor_message_at = ? WHERE id = ?",
                        (now_str, msg, now_str, attempt_id),
                    )
                    conn.execute(
                        "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?) ON CONFLICT (id) DO NOTHING",
                        (f"auto_paused-{wall_ms}", attempt_id, "auto_paused", "log", "Exam auto-paused after maximum strikes.", msg, wall_ms),
                    )
                    database.record_audit(conn, "system", "auto_pause", attempt_id, msg)
        conn.commit()
        return attempt_service.load_attempt(conn, attempt_id)


@router.post("/api/attempts/{attempt_id}/events/{event_id}/review", response_model=AttemptOut)
def review_event(
    attempt_id: str,
    event_id: str,
    body: ReviewIn,
    authorization: str | None = Header(default=None),
) -> AttemptOut:
    role = auth.require_proctor(authorization)
    if body.status not in {"reviewed", "dismissed"}:
        raise HTTPException(status_code=400, detail="Review must be reviewed or dismissed")
    with database.open_db() as conn:
        row = conn.execute(
            "SELECT id, signal FROM events WHERE id = ? AND attempt_id = ?",
            (event_id, attempt_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Event not found")
        conn.execute("UPDATE events SET review = ? WHERE id = ?", (body.status, event_id))
        database.record_audit(conn, role, f"event_{body.status}", attempt_id, f"Event {row['signal']} ({event_id}) marked {body.status}.")
        conn.commit()
        return attempt_service.load_attempt(conn, attempt_id, include_shot=True, include_results=True)


@router.post("/api/attempts/{attempt_id}/command", response_model=AttemptOut)
def proctor_command(
    attempt_id: str,
    body: CommandIn,
    authorization: str | None = Header(default=None),
) -> AttemptOut:
    role = auth.require_proctor(authorization)
    action = body.action.strip().lower()
    if action not in {"warn", "pause", "resume", "extend", "terminate"}:
        raise HTTPException(status_code=400, detail="Unsupported proctor command")
    with database.open_db() as conn:
        row = conn.execute(f"SELECT {attempt_service._ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        if attempt_service.close_if_expired(conn, attempt_id, row=row):
            raise HTTPException(status_code=409, detail="Attempt is already closed")
        if row["status"] != "in_progress":
            raise HTTPException(status_code=409, detail="Attempt is already closed")

        now = config.now_utc()
        now_str = now.isoformat()
        wall_ms = int(now.timestamp() * 1000)

        if action == "warn":
            msg = (body.message or "Please focus strictly on the exam screen.").strip()
            conn.execute(
                "UPDATE attempts SET proctor_message = ?, proctor_message_at = ? WHERE id = ?",
                (msg, now_str, attempt_id),
            )
            conn.execute(
                "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (f"proctor_warning-{wall_ms}", attempt_id, "proctor_warning", "nudge", msg, f"Proctor notice: {msg}", wall_ms),
            )
            database.record_audit(conn, role, "proctor_warn", attempt_id, msg)
        elif action == "pause":
            if not row["paused_at"]:
                conn.execute("UPDATE attempts SET paused_at = ? WHERE id = ?", (now_str, attempt_id))
                conn.execute(
                    "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                    (f"proctor_paused-{wall_ms}", attempt_id, "proctor_paused", "log", "Exam paused by proctor.", "Sitting paused by live proctor.", wall_ms),
                )
                database.record_audit(conn, role, "proctor_pause", attempt_id, "Paused candidate sitting.")
        elif action == "resume":
            if row["paused_at"]:
                paused_ms = max(0, int((now - config.parse_time(row["paused_at"])).total_seconds() * 1000))
                conn.execute(
                    "UPDATE attempts SET paused_at = NULL, extra_ms = COALESCE(extra_ms, 0) + ? WHERE id = ?",
                    (paused_ms, attempt_id),
                )
                conn.execute(
                    "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                    (f"proctor_resumed-{wall_ms}", attempt_id, "proctor_resumed", "log", "Exam resumed by proctor.", f"Sitting resumed (+{round(paused_ms / 1000)}s pause restored).", wall_ms),
                )
                database.record_audit(conn, role, "proctor_resume", attempt_id, f"Resumed after {round(paused_ms / 1000)}s.")
        elif action == "extend":
            added_ms = body.minutes * 60 * 1000
            conn.execute(
                "UPDATE attempts SET extra_ms = COALESCE(extra_ms, 0) + ? WHERE id = ?",
                (added_ms, attempt_id),
            )
            conn.execute(
                "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (f"proctor_extended-{wall_ms}", attempt_id, "proctor_extended", "log", f"Proctor added {body.minutes} min.", f"Granted {body.minutes} extra minutes.", wall_ms),
            )
            database.record_audit(conn, role, "proctor_extend", attempt_id, f"Added {body.minutes} minutes.")
        elif action == "terminate":
            reason = (body.message or "Terminated by proctor review.").strip()
            answers = json.loads(row["answers_json"] or "{}")
            q_order = row["question_order_json"] if "question_order_json" in row.keys() else None
            correct, choice_count = questions.score_answers(conn, answers, q_order)
            conn.execute(
                """
                UPDATE attempts
                SET status = 'terminated', submitted_at = ?, paused_at = NULL,
                    terminated_reason = ?, correct = ?, choice_count = ?
                WHERE id = ?
                """,
                (now_str, reason, correct, choice_count, attempt_id),
            )
            conn.execute(
                "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (f"proctor_terminated-{wall_ms}", attempt_id, "proctor_terminated", "flag", "Sitting terminated by proctor.", reason, wall_ms),
            )
            database.record_audit(conn, role, "proctor_terminate", attempt_id, reason)

        conn.commit()
        return attempt_service.load_attempt(conn, attempt_id, include_shot=True, include_results=True)


@router.post("/api/attempts/{attempt_id}/grade", response_model=AttemptOut)
def grade_attempt(
    attempt_id: str,
    body: GradeIn,
    authorization: str | None = Header(default=None),
) -> AttemptOut:
    role = auth.require_proctor(authorization)
    cleaned: dict[str, float] = {}
    for qid, score in body.writtenScores.items():
        if score < 0 or score > 10:
            raise HTTPException(status_code=400, detail="Written score must be between 0 and 10")
        cleaned[qid] = round(float(score), 2)
    with database.open_db() as conn:
        row = conn.execute("SELECT id FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        conn.execute(
            "UPDATE attempts SET written_scores_json = ? WHERE id = ?",
            (json.dumps(cleaned), attempt_id),
        )
        database.record_audit(conn, role, "attempt_graded", attempt_id, f"Written scores updated: {cleaned}")
        conn.commit()
        return attempt_service.load_attempt(conn, attempt_id, include_shot=True, include_results=True)


@router.post("/api/attempts/{attempt_id}/submit", response_model=AttemptOut)
def submit_attempt(
    attempt_id: str,
    body: AnswersIn,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    with database.open_db() as conn:
        row = conn.execute(f"SELECT {attempt_service._ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        auth.require_candidate(row, x_candidate_token, request=request)
        if attempt_service.close_if_expired(conn, attempt_id, row=row):
            return attempt_service.load_attempt(conn, attempt_id)
        if row["status"] != "in_progress":
            return attempt_service.load_attempt(conn, attempt_id, pre_row=row, skip_events=True)
        late = config.now_utc() > attempt_service.deadline_for(row)
        answers = json.loads(row["answers_json"] or "{}") if late else body.answers
        q_order = row["question_order_json"] if "question_order_json" in row.keys() else None
        correct, choice_count = questions.score_answers(conn, answers, q_order)
        conn.execute(
            """
            UPDATE attempts
            SET answers_json = ?, status = ?, submitted_at = ?, paused_at = NULL, correct = ?, choice_count = ?
            WHERE id = ?
            """,
            (json.dumps(answers), "expired" if late else "submitted", config.now_iso(), correct, choice_count, attempt_id),
        )
        conn.commit()
        return attempt_service.load_attempt(conn, attempt_id)
