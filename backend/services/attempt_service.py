"""Attempt deadline calculation, heartbeat watch, trust scoring, answer sheets, summaries, and nonce tracking."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta

from fastapi import HTTPException

from core import config
from core.schemas import AnswerSheetItem, AttemptOut
from routes import questions
from services import hiring_service

_ATTEMPT_META_COLS = (
    "id, candidate_name, profile_id, skill, exam_title, duration_ms, status, started_at, "
    "submitted_at, correct, choice_count, answers_json, written_scores_json, candidate_token, "
    "invite_code, question_order_json, paused_at, extra_ms, proctor_message, proctor_message_at, "
    "terminated_reason, last_heartbeat_at, heartbeat_lost_at, live_at, id_check_id, "
    "room_session_id, room_scan_path, candidate_ua_hash, offline_grace_ms, pass_score_percent, min_trust_score"
)

CRITICAL_SIGNALS = {
    "identity_mismatch",
    "second_face",
    "virtual_camera",
    "exam_locked",
    "background_app",
    "prohibited_object",
    "devtools_open",
}
MAJOR_SIGNALS = {"left_exam", "camera_off", "microphone_off", "fullscreen_exit", "proctor_terminated"}


def status_label(status: str) -> str:
    if status == "submitted":
        return "Submitted"
    if status == "expired":
        return "Time expired"
    if status == "terminated":
        return "Terminated"
    return "In progress"


def remaining_ms(started: datetime, duration_ms: int, now: datetime, extra_ms: int = 0) -> int:
    deadline = started + timedelta(milliseconds=duration_ms + extra_ms)
    return max(0, int((deadline - now).total_seconds() * 1000))


def deadline_for(row: sqlite3.Row) -> datetime:
    extra = int(row["extra_ms"] or 0) if "extra_ms" in row.keys() else 0
    return config.parse_time(row["started_at"]) + timedelta(milliseconds=int(row["duration_ms"]) + extra)


def remaining_for_row(row: sqlite3.Row, now: datetime) -> int:
    if row["status"] != "in_progress":
        return 0
    keys = row.keys()
    extra = int(row["extra_ms"] or 0) if "extra_ms" in keys else 0
    paused_at = row["paused_at"] if "paused_at" in keys else None
    lost_at = row["heartbeat_lost_at"] if "heartbeat_lost_at" in keys else None
    freeze_at = paused_at or lost_at
    effective_now = config.parse_time(freeze_at) if freeze_at else now
    return remaining_ms(config.parse_time(row["started_at"]), int(row["duration_ms"]), effective_now, extra)


def apply_heartbeat_watch(conn: sqlite3.Connection, attempt_id: str, row=None) -> bool:  # type: ignore[no-untyped-def]
    if row is None:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None or row["status"] != "in_progress":
        return False
    keys = row.keys()
    if "paused_at" in keys and row["paused_at"]:
        return False
    last = row["last_heartbeat_at"] if "last_heartbeat_at" in keys and row["last_heartbeat_at"] else row["started_at"]
    age = (config.now_utc() - config.parse_time(last)).total_seconds()
    lost = row["heartbeat_lost_at"] if "heartbeat_lost_at" in keys else None
    if age >= config.HEARTBEAT_STALE_SEC and not lost:
        now_dt = config.now_utc()
        conn.execute("UPDATE attempts SET heartbeat_lost_at = ? WHERE id = ?", (now_dt.isoformat(), attempt_id))
        wall_ms = int(now_dt.timestamp() * 1000)
        conn.execute(
            "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?) ON CONFLICT (id) DO NOTHING",
            (f"network_disconnect-{wall_ms}", attempt_id, "network_disconnect", "nudge", "Session heartbeat interrupted.", "Browser lost connection to session server.", wall_ms),
        )
        conn.commit()
        return True
    if age < config.HEARTBEAT_STALE_SEC and lost:
        raw_lost_ms = max(0, int((config.now_utc() - config.parse_time(lost)).total_seconds() * 1000))
        used_grace = int(row["offline_grace_ms"] or 0) if "offline_grace_ms" in keys else 0
        allowed_extra = max(0, min(raw_lost_ms, config.MAX_OFFLINE_GRACE_MS - used_grace))
        conn.execute(
            "UPDATE attempts SET heartbeat_lost_at = NULL, extra_ms = COALESCE(extra_ms, 0) + ?, offline_grace_ms = COALESCE(offline_grace_ms, 0) + ? WHERE id = ?",
            (allowed_extra, allowed_extra, attempt_id),
        )
        conn.commit()
        return True
    return False


def compute_trust_score(events: list[dict[str, object]]) -> tuple[int, str]:
    penalty = 0
    for event in events:
        if event.get("review") == "dismissed":
            continue
        signal = str(event.get("signal", ""))
        level = str(event.get("level", ""))
        serious = level in config.FLAG_LEVELS
        if signal in CRITICAL_SIGNALS:
            penalty += 25
        elif signal in MAJOR_SIGNALS:
            penalty += 15
        elif serious:
            penalty += 10
        elif level == "nudge":
            penalty += 3
    score = max(0, min(100, 100 - penalty))
    risk = "low" if score >= 80 else ("medium" if score >= 55 else "high")
    return score, risk


def build_answer_sheet(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    answers: dict[str, str],
    written_scores: dict[str, float],
) -> list[AnswerSheetItem]:
    if row["status"] == "in_progress":
        return []
    keys = row.keys()
    raw_order = row["question_order_json"] if "question_order_json" in keys else None
    ordered_ids: list[str] = []
    if raw_order:
        try:
            for item in json.loads(raw_order):
                if isinstance(item, dict) and item.get("id"):
                    ordered_ids.append(str(item["id"]))
        except Exception:
            ordered_ids = []

    if ordered_ids:
        placeholders = ", ".join("?" for _ in ordered_ids)
        q_rows = conn.execute(
            f"SELECT * FROM questions WHERE id IN ({placeholders})",
            tuple(ordered_ids),
        ).fetchall()
    else:
        skill_filter = questions.normalize_skill_filter(row["skill"] if "skill" in keys else None)
        if skill_filter:
            q_rows = conn.execute(
                "SELECT * FROM questions WHERE LOWER(skill) = LOWER(?) ORDER BY position, id",
                (skill_filter,),
            ).fetchall()
        else:
            q_rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
    by_id = {q["id"]: q for q in q_rows}
    ordered_rows: list[sqlite3.Row] = []
    for qid in ordered_ids:
        if qid in by_id:
            ordered_rows.append(by_id[qid])
    if not ordered_rows:
        ordered_rows = list(q_rows)

    sheet: list[AnswerSheetItem] = []
    for idx, q in enumerate(ordered_rows, start=1):
        q_keys = q.keys()
        skill_val = str(q["skill"]).strip() if "skill" in q_keys and q["skill"] else "General"
        qid = q["id"]
        kind = q["kind"]
        raw_ans = str(answers.get(qid, "")).strip()
        if kind == "choice":
            options = json.loads(q["options_json"] or "[]")
            opt_labels = {str(opt.get("id", "")): str(opt.get("label", "")) for opt in options}
            sel_id = raw_ans or None
            if sel_id:
                lbl = opt_labels.get(sel_id, "")
                sel_text = f"{sel_id.upper()}. {lbl}" if lbl else sel_id.upper()
            else:
                sel_text = "Not answered"
            corr_id = str(q["answer"] or "").strip() or None
            if corr_id:
                clbl = opt_labels.get(corr_id, "")
                corr_text = f"{corr_id.upper()}. {clbl}" if clbl else corr_id.upper()
            else:
                corr_text = "—"
            if not sel_id:
                res = "unanswered"
            elif corr_id and sel_id == corr_id:
                res = "correct"
            else:
                res = "wrong"
            sheet.append(
                AnswerSheetItem(
                    number=idx,
                    questionId=qid,
                    skill=skill_val,
                    kind=kind,
                    prompt=q["prompt"],
                    selectedId=sel_id,
                    selectedText=sel_text,
                    correctId=corr_id,
                    correctText=corr_text,
                    result=res,
                )
            )
        else:
            sel_text = raw_ans if raw_ans else "Not answered"
            w_score = written_scores.get(qid)
            sheet.append(
                AnswerSheetItem(
                    number=idx,
                    questionId=qid,
                    skill=skill_val,
                    kind="written",
                    prompt=q["prompt"],
                    selectedId=raw_ans or None,
                    selectedText=sel_text,
                    correctId=None,
                    correctText="Proctor review",
                    result="written",
                    writtenScore=float(w_score) if w_score is not None else None,
                )
            )
    return sheet


def close_if_expired(conn: sqlite3.Connection, attempt_id: str, row=None) -> bool:  # type: ignore[no-untyped-def]
    if row is None:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None or row["status"] != "in_progress":
        return False
    if "paused_at" in row.keys() and row["paused_at"]:
        return False
    if "heartbeat_lost_at" in row.keys() and row["heartbeat_lost_at"]:
        return False
    if config.now_utc() <= deadline_for(row):
        return False
    answers = json.loads(row["answers_json"] or "{}")
    q_order = row["question_order_json"] if "question_order_json" in row.keys() else None
    correct, choice_count = questions.score_answers(conn, answers, q_order)
    conn.execute(
        """
        UPDATE attempts
        SET status = 'expired', submitted_at = ?, correct = ?, choice_count = ?
        WHERE id = ?
        """,
        (config.now_iso(), correct, choice_count, attempt_id),
    )
    conn.commit()
    return True


def close_expired_in_progress(conn: sqlite3.Connection) -> None:
    active_rows = conn.execute(
        f"""
        SELECT {_ATTEMPT_META_COLS}
        FROM attempts
        WHERE status = 'in_progress' AND paused_at IS NULL AND heartbeat_lost_at IS NULL
        """
    ).fetchall()
    if not active_rows:
        return
    now = config.now_utc()
    expired_rows = [row for row in active_rows if now > deadline_for(row)]
    if not expired_rows:
        return
    key = questions.choice_key(conn)
    closed_at = config.now_iso()
    for row in expired_rows:
        answers = json.loads(row["answers_json"] or "{}")
        q_order = row["question_order_json"] if "question_order_json" in row.keys() else None
        allowed_ids: set[str] | None = None
        if q_order:
            try:
                items = json.loads(q_order)
                allowed_ids = {str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")}
            except Exception:
                allowed_ids = None
        scoped = {qid: expected for qid, expected in key.items() if allowed_ids is None or qid in allowed_ids}
        correct = sum(1 for qid, expected in scoped.items() if answers.get(qid) == expected)
        conn.execute(
            """
            UPDATE attempts
            SET status = 'expired', submitted_at = ?, correct = ?, choice_count = ?
            WHERE id = ?
            """,
            (closed_at, correct, len(scoped), row["id"]),
        )
    conn.commit()


def _attempt_counts(
    row,
    answers: dict[str, str],
    q_meta: dict[str, tuple[str, str, str]],
    q_by_skill: dict[str, list[str]],
    all_q_ids: list[str],
) -> tuple[int, int, int]:
    answered_count = sum(1 for val in answers.values() if str(val).strip())
    qids: list[str] = []
    raw_order = row["question_order_json"] if "question_order_json" in row.keys() else None
    if raw_order:
        try:
            for item in json.loads(raw_order):
                if isinstance(item, dict) and item.get("id"):
                    qid = str(item["id"])
                    if qid in q_meta:
                        qids.append(qid)
        except Exception:
            qids = []
    if not qids:
        skill_filter = questions.normalize_skill_filter(row["skill"] if "skill" in row.keys() else None)
        qids = q_by_skill.get(skill_filter.lower(), []) if skill_filter else all_q_ids
    written_count = sum(1 for qid in qids if q_meta[qid][0] == "written")
    wrong_count = 0
    if row["status"] != "in_progress":
        for qid in qids:
            kind, expected, _ = q_meta[qid]
            if kind != "choice":
                continue
            ans = str(answers.get(qid, "")).strip()
            if expected and ans != expected:
                wrong_count += 1
    return answered_count, wrong_count, written_count


def _list_attempt_summaries(conn: sqlite3.Connection, limit: int | None = 250) -> list[AttemptOut]:
    close_expired_in_progress(conn)
    if limit is not None:
        rows = conn.execute(
            f"""
            SELECT {_ATTEMPT_META_COLS}
            FROM attempts
            ORDER BY started_at DESC, id DESC
            LIMIT ?
            """,
            (max(1, min(limit, 1000)),),
        ).fetchall()
    else:
        rows = conn.execute(
            f"""
            SELECT {_ATTEMPT_META_COLS}
            FROM attempts
            ORDER BY started_at DESC, id DESC
            """
        ).fetchall()
    if not rows:
        return []

    attempt_ids = [str(r["id"]) for r in rows]
    placeholders = ", ".join("?" for _ in attempt_ids)
    ev_rows = conn.execute(
        f"SELECT attempt_id, signal, level, review FROM events WHERE attempt_id IN ({placeholders})",
        tuple(attempt_ids),
    ).fetchall()
    events_by_attempt: dict[str, list[dict[str, object]]] = defaultdict(list)
    for ev in ev_rows:
        events_by_attempt[str(ev["attempt_id"])].append(
            {
                "signal": ev["signal"],
                "level": ev["level"],
                "review": ev["review"],
            }
        )

    q_rows = conn.execute("SELECT id, kind, answer, skill FROM questions ORDER BY position, id").fetchall()
    q_meta: dict[str, tuple[str, str, str]] = {}
    q_by_skill: dict[str, list[str]] = defaultdict(list)
    all_q_ids: list[str] = []
    for qr in q_rows:
        qid = str(qr["id"])
        skill_key = str(qr["skill"] or "General").strip().lower()
        q_meta[qid] = (str(qr["kind"]), str(qr["answer"] or "").strip(), skill_key)
        q_by_skill[skill_key].append(qid)
        all_q_ids.append(qid)

    default_pass_pct, default_min_trust = hiring_service.get_cutoff_settings(conn)
    now = config.now_utc()
    server_now = now.isoformat()
    out: list[AttemptOut] = []
    percentile_inputs: list[tuple[str, str | None, str, float | None]] = []
    for row in rows:
        aid = str(row["id"])
        keys = row.keys()
        ev_list = events_by_attempt.get(aid, [])
        open_flags = sum(1 for ev in ev_list if ev["level"] in config.FLAG_LEVELS and not ev["review"])
        flag_count = sum(1 for ev in ev_list if ev["level"] in config.FLAG_LEVELS)
        left_count = sum(1 for ev in ev_list if ev["signal"] == "left_exam")
        trust_score, risk_level = compute_trust_score(ev_list)
        written_scores: dict[str, float] = (
            json.loads(row["written_scores_json"] or "{}") if "written_scores_json" in keys else {}
        )
        written_total = round(sum(float(v) for v in written_scores.values()), 2) if written_scores else None
        parsed_answers: dict[str, str] = json.loads(row["answers_json"] or "{}")
        answered_count, wrong_count, written_count = _attempt_counts(row, parsed_answers, q_meta, q_by_skill, all_q_ids)
        pass_pct = (
            float(row["pass_score_percent"])
            if "pass_score_percent" in keys and row["pass_score_percent"] is not None
            else default_pass_pct
        )
        min_trust = (
            int(row["min_trust_score"])
            if "min_trust_score" in keys and row["min_trust_score"] is not None
            else default_min_trust
        )
        outcome = hiring_service.evaluate_attempt_outcome(
            status=str(row["status"]),
            correct=row["correct"],
            choice_count=row["choice_count"],
            written_score=written_total,
            written_count=written_count,
            trust_score=trust_score,
            pass_score_percent=pass_pct,
            min_trust_score=min_trust,
        )
        skill_val = row["skill"] if "skill" in keys else None
        overall_pct = outcome["overallPercent"]
        percentile_inputs.append((aid, skill_val, str(row["status"]), float(overall_pct) if overall_pct is not None else None))
        deadline = deadline_for(row)
        out.append(
            AttemptOut(
                id=aid,
                candidateName=row["candidate_name"],
                profileId=row["profile_id"],
                skill=skill_val,
                examTitle=row["exam_title"],
                durationMs=row["duration_ms"],
                status=row["status"],
                startedAt=row["started_at"],
                submittedAt=row["submitted_at"],
                correct=row["correct"],
                choiceCount=row["choice_count"],
                writtenScore=written_total,
                writtenScores=written_scores,
                answeredCount=answered_count,
                wrongCount=wrong_count,
                writtenCount=written_count,
                overallPercent=overall_pct,  # type: ignore[arg-type]
                passScorePercent=float(outcome["passScorePercent"]),  # type: ignore[arg-type]
                minTrustScore=int(outcome["minTrustScore"]),  # type: ignore[arg-type]
                verdict=str(outcome["verdict"]),
                verdictLabel=str(outcome["verdictLabel"]),
                cohortPercentile=None,
                flagCount=flag_count,
                openFlagCount=open_flags,
                leftCount=left_count,
                eventCount=len(ev_list),
                trustScore=trust_score,
                riskLevel=risk_level,
                serverNow=server_now,
                deadlineAt=deadline.isoformat(),
                remainingMs=remaining_for_row(row, now),
                pausedByProctor=bool(row["paused_at"]) if "paused_at" in keys else False,
                pausedByHeartbeat=bool(row["heartbeat_lost_at"]) if "heartbeat_lost_at" in keys else False,
                extraMs=int(row["extra_ms"] or 0) if "extra_ms" in keys else 0,
                liveAt=row["live_at"] if "live_at" in keys else None,
                roomScanReady=bool(row["room_scan_path"]) if "room_scan_path" in keys else False,
                screenChunkCount=0,
                encryptedShotsLocked=False,
                proctorMessage=row["proctor_message"] if "proctor_message" in keys else None,
                proctorMessageAt=row["proctor_message_at"] if "proctor_message_at" in keys else None,
                terminatedReason=row["terminated_reason"] if "terminated_reason" in keys else None,
                idCheckId=row["id_check_id"] if "id_check_id" in keys else None,
                candidateToken=None,
                latestShot=None,
                answers={},
                answerSheet=[],
                events=[],
            )
        )
    percentiles = hiring_service.compute_cohort_percentiles(percentile_inputs)
    for item in out:
        item.cohortPercentile = percentiles.get(item.id)
    return out


def load_attempt(
    conn: sqlite3.Connection,
    attempt_id: str,
    include_shot: bool = False,
    include_token: bool = False,
    include_results: bool = False,
    pre_row=None,  # type: ignore[no-untyped-def]
    skip_events: bool = False,
    check_lifecycle: bool = True,
) -> AttemptOut:
    cols = "*" if include_shot else _ATTEMPT_META_COLS
    row = pre_row
    if row is None or (include_shot and "live_face_shot" not in row.keys()):
        row = conn.execute(f"SELECT {cols} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Attempt not found")
    if check_lifecycle:
        if apply_heartbeat_watch(conn, attempt_id, row=row):
            row = conn.execute(f"SELECT {cols} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if close_if_expired(conn, attempt_id, row=row):
            row = conn.execute(f"SELECT {cols} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Attempt not found")
    if skip_events:
        events = []
        event_rows: list[dict[str, object]] = []
    elif include_shot:
        events = conn.execute(
            """
            SELECT id, signal, level, message, detail, at_ms, wall, review, shot
            FROM events WHERE attempt_id = ? ORDER BY wall DESC
            """,
            (attempt_id,),
        ).fetchall()
        event_rows = [
            {
                "id": event["id"],
                "signal": event["signal"],
                "level": event["level"],
                "message": event["message"],
                "detail": event["detail"],
                "at": event["at_ms"],
                "wall": event["wall"],
                "review": event["review"],
                "shot": config.decrypt_shot(event["shot"]),
            }
            for event in events
        ]
    else:
        events = conn.execute(
            """
            SELECT id, signal, level, message, detail, at_ms, wall, review
            FROM events WHERE attempt_id = ? ORDER BY wall DESC
            """,
            (attempt_id,),
        ).fetchall()
        event_rows = [
            {
                "id": event["id"],
                "signal": event["signal"],
                "level": event["level"],
                "message": event["message"],
                "detail": event["detail"],
                "at": event["at_ms"],
                "wall": event["wall"],
                "review": event["review"],
                "shot": None,
            }
            for event in events
        ]
    open_flags = sum(1 for event in event_rows if event["level"] in config.FLAG_LEVELS and not event["review"])
    flag_count = sum(1 for event in event_rows if event["level"] in config.FLAG_LEVELS)
    left_count = sum(1 for event in event_rows if event["signal"] == "left_exam")
    trust_score, risk_level = compute_trust_score(event_rows)
    now = config.now_utc()
    deadline = deadline_for(row)
    latest = next((str(event["shot"]) for event in event_rows if event["shot"]), None) if include_shot else None
    keys = row.keys()
    raw_live_face = row["live_face_shot"] if include_shot and "live_face_shot" in keys else None
    raw_live_room = row["live_room_shot"] if include_shot and "live_room_shot" in keys else None
    raw_live_screen = row["live_screen_shot"] if include_shot and "live_screen_shot" in keys else None
    dec_live_face = config.decrypt_shot(raw_live_face) if raw_live_face else None
    dec_live_room = config.decrypt_shot(raw_live_room) if raw_live_room else None
    dec_live_screen = config.decrypt_shot(raw_live_screen) if raw_live_screen else None
    locked_shots = False
    if include_shot:
        for raw_val, dec_val in (
            (raw_live_face, dec_live_face),
            (raw_live_room, dec_live_room),
            (raw_live_screen, dec_live_screen),
        ):
            if isinstance(raw_val, str) and raw_val.startswith("enc:") and dec_val is None:
                locked_shots = True
                break
        if not locked_shots:
            for ev, raw_ev in zip(event_rows, events):
                raw_shot = raw_ev["shot"]
                if isinstance(raw_shot, str) and raw_shot.startswith("enc:") and ev["shot"] is None:
                    locked_shots = True
                    break
    written_scores: dict[str, float] = (
        json.loads(row["written_scores_json"] or "{}") if include_results and "written_scores_json" in keys else {}
    )
    written_total = round(sum(float(v) for v in written_scores.values()), 2) if (include_results and written_scores) else None
    parsed_answers: dict[str, str] = json.loads(row["answers_json"] or "{}") if include_results else {}
    sheet = build_answer_sheet(conn, row, parsed_answers, written_scores) if include_results else []
    answered_count = sum(1 for val in parsed_answers.values() if str(val).strip()) if include_results else 0
    wrong_count = sum(1 for item in sheet if item.result == "wrong")
    written_count = sum(1 for item in sheet if item.kind == "written")
    default_pass_pct, default_min_trust = hiring_service.get_cutoff_settings(conn)
    pass_pct = (
        float(row["pass_score_percent"])
        if "pass_score_percent" in keys and row["pass_score_percent"] is not None
        else default_pass_pct
    )
    min_trust = (
        int(row["min_trust_score"])
        if "min_trust_score" in keys and row["min_trust_score"] is not None
        else default_min_trust
    )
    if include_results:
        outcome = hiring_service.evaluate_attempt_outcome(
            status=str(row["status"]),
            correct=row["correct"],
            choice_count=row["choice_count"],
            written_score=written_total,
            written_count=written_count,
            trust_score=trust_score,
            pass_score_percent=pass_pct,
            min_trust_score=min_trust,
        )
        cohort_pct: float | None = None
        if row["status"] != "in_progress" and outcome["overallPercent"] is not None:
            skill_val_cur = row["skill"] if "skill" in keys else None
            if skill_val_cur:
                peer_rows = conn.execute(
                    "SELECT id, skill, status, correct, choice_count, written_scores_json, question_order_json FROM attempts WHERE status != 'in_progress' AND LOWER(skill) = LOWER(?)",
                    (skill_val_cur,),
                ).fetchall()
            else:
                peer_rows = conn.execute(
                    "SELECT id, skill, status, correct, choice_count, written_scores_json, question_order_json FROM attempts WHERE status != 'in_progress' AND skill IS NULL"
                ).fetchall()
            peer_entries: list[tuple[str, str | None, str, float | None]] = []
            q_written_ids = {
                str(r["id"])
                for r in conn.execute("SELECT id FROM questions WHERE kind = 'written'").fetchall()
            }
            for pr in peer_rows:
                p_keys = pr.keys()
                p_ws = json.loads(pr["written_scores_json"] or "{}") if "written_scores_json" in p_keys else {}
                p_wt = round(sum(float(v) for v in p_ws.values()), 2) if p_ws else None
                p_wc = 0
                if "question_order_json" in p_keys and pr["question_order_json"]:
                    try:
                        p_wc = sum(
                            1
                            for qi in json.loads(pr["question_order_json"])
                            if isinstance(qi, dict) and str(qi.get("id", "")) in q_written_ids
                        )
                    except Exception:
                        p_wc = 0
                p_pct = hiring_service.compute_overall_percent(pr["correct"], pr["choice_count"], p_wt, p_wc)
                peer_entries.append((str(pr["id"]), skill_val_cur, str(pr["status"]), p_pct))
            cohort_pct = hiring_service.compute_cohort_percentiles(peer_entries).get(str(row["id"]))
    else:
        outcome = {
            "overallPercent": None,
            "passScorePercent": pass_pct,
            "minTrustScore": min_trust,
            "verdict": "in_progress" if row["status"] == "in_progress" else str(row["status"]),
            "verdictLabel": status_label(str(row["status"])),
        }
        cohort_pct = None
    return AttemptOut(
        id=row["id"],
        candidateName=row["candidate_name"],
        profileId=row["profile_id"],
        skill=row["skill"] if "skill" in keys else None,
        examTitle=row["exam_title"],
        durationMs=row["duration_ms"],
        status=row["status"],
        startedAt=row["started_at"],
        submittedAt=row["submitted_at"],
        correct=row["correct"] if include_results else None,
        choiceCount=row["choice_count"] if include_results else None,
        writtenScore=written_total,
        writtenScores=written_scores,
        answeredCount=answered_count,
        wrongCount=wrong_count,
        writtenCount=written_count,
        overallPercent=outcome["overallPercent"],  # type: ignore[arg-type]
        passScorePercent=float(outcome["passScorePercent"]),  # type: ignore[arg-type]
        minTrustScore=int(outcome["minTrustScore"]),  # type: ignore[arg-type]
        verdict=str(outcome["verdict"]),
        verdictLabel=str(outcome["verdictLabel"]),
        cohortPercentile=cohort_pct,
        flagCount=flag_count,
        openFlagCount=open_flags,
        leftCount=left_count,
        eventCount=len(event_rows),
        trustScore=trust_score,
        riskLevel=risk_level,
        serverNow=now.isoformat(),
        deadlineAt=deadline.isoformat(),
        remainingMs=remaining_for_row(row, now),
        pausedByProctor=bool(row["paused_at"]) if "paused_at" in keys else False,
        pausedByHeartbeat=bool(row["heartbeat_lost_at"]) if "heartbeat_lost_at" in keys else False,
        extraMs=int(row["extra_ms"] or 0) if "extra_ms" in keys else 0,
        liveFaceShot=dec_live_face,
        liveRoomShot=dec_live_room,
        liveScreenShot=dec_live_screen,
        liveAt=row["live_at"] if include_shot and "live_at" in keys else None,
        roomScanReady=bool(row["room_scan_path"]) if "room_scan_path" in keys else False,
        screenChunkCount=int(
            conn.execute("SELECT COUNT(*) AS n FROM screen_chunks WHERE attempt_id = ?", (attempt_id,)).fetchone()["n"]
        )
        if include_shot
        else 0,
        encryptedShotsLocked=locked_shots,
        proctorMessage=row["proctor_message"] if "proctor_message" in keys else None,
        proctorMessageAt=row["proctor_message_at"] if "proctor_message_at" in keys else None,
        terminatedReason=row["terminated_reason"] if "terminated_reason" in keys else None,
        idCheckId=row["id_check_id"] if "id_check_id" in keys else None,
        candidateToken=row["candidate_token"] if include_token and "candidate_token" in keys else None,
        latestShot=latest,
        answers=parsed_answers,
        answerSheet=sheet,
        events=event_rows,
    )


def _consume_nonce(conn, nonce: str, kind: str) -> None:  # type: ignore[no-untyped-def]
    clean = nonce.strip()
    if not clean:
        raise HTTPException(status_code=403, detail="Invalid onboarding verification nonce")
    existing = conn.execute("SELECT 1 FROM used_nonces WHERE nonce = ?", (clean,)).fetchone()
    if existing is not None:
        raise HTTPException(status_code=409, detail="Onboarding verification token has already been used")
    cur = conn.execute(
        "INSERT INTO used_nonces (nonce, kind, used_at) VALUES (?, ?, ?) ON CONFLICT (nonce) DO NOTHING",
        (clean, kind, config.now_iso()),
    )
    if getattr(cur, "rowcount", 1) == 0:
        raise HTTPException(status_code=409, detail="Onboarding verification token has already been used")
