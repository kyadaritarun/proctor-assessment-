"""Skill catalog matching, AI agent configuration, background generation queue, and SSE stream."""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import timedelta
from threading import Condition, Lock, Thread

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import StreamingResponse

from core import config, database, security
from core.schemas import AdminAiGenerateIn, AiSettingsIn, QuestionIn, SkillPrepareIn
from routes import auth, invites, questions
from services import ai_agent

router = APIRouter()

_AI_THREAD_LOCK = Lock()
_AI_JOB_COND = Condition()
_AI_JOB_STATES: dict[str, tuple[int, dict[str, object]]] = {}
AI_HTTP_POST = None  # Injectable transport for unit tests
_active_ai_threads: list[Thread] = []

SKILL_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("sql", "mysql", "postgresql", "postgres", "psql", "tsql", "plsql"),
    ("python", "py"),
    ("javascript", "js", "ecmascript"),
    ("typescript", "ts"),
    ("node", "nodejs", "node.js"),
    ("react", "reactjs", "react.js"),
    ("express", "expressjs", "express.js"),
    ("next", "nextjs", "next.js"),
    ("vue", "vuejs", "vue.js"),
    ("angular", "angularjs"),
    ("nest", "nestjs", "nest.js"),
    ("mongo", "mongodb"),
    ("docker", "containers"),
    ("kubernetes", "k8s"),
    ("csharp", "c#", "dotnet", ".net"),
    ("cpp", "c++"),
    ("golang", "go"),
    ("aws", "amazon web services"),
    ("gcp", "google cloud"),
)


def _compact_skill(text: str) -> str:
    return re.sub(r"[^a-z0-9+#]", "", text.lower())


def _strip_js_suffix(token: str) -> str:
    return token[:-2] if len(token) > 3 and token.endswith("js") else token


def _alias_group_index(text: str) -> int:
    clean = text.strip().lower()
    squashed = _compact_skill(clean)
    base = _strip_js_suffix(squashed)
    for idx, grp in enumerate(SKILL_ALIAS_GROUPS):
        if any(item == clean or _compact_skill(item) in {squashed, base} for item in grp):
            return idx
    return -1


def _edit_distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ch_a in enumerate(a, start=1):
        curr = [i]
        for j, ch_b in enumerate(b, start=1):
            cost = 0 if ch_a == ch_b else 1
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _score_skill_match(query_raw: str, candidate_raw: str) -> int:
    q_lower = query_raw.strip().lower()
    c_lower = candidate_raw.strip().lower()
    if not q_lower or not c_lower or q_lower == c_lower:
        return 0
    q_cmp = _compact_skill(q_lower)
    c_cmp = _compact_skill(c_lower)
    if not q_cmp or not c_cmp:
        return 0
    if q_cmp == c_cmp:
        return 100
    if _strip_js_suffix(q_cmp) == _strip_js_suffix(c_cmp):
        return 92
    q_grp = _alias_group_index(q_lower)
    c_grp = _alias_group_index(c_lower)
    if q_grp != -1 and q_grp == c_grp:
        return 85
    if c_lower.startswith(q_lower) or c_cmp.startswith(q_cmp):
        return 75
    if q_lower.startswith(c_lower) or q_cmp.startswith(c_cmp):
        return 70
    if len(q_cmp) >= 2 and (q_cmp in c_cmp or c_cmp in q_cmp):
        return 60
    max_len = max(len(q_cmp), len(c_cmp))
    if len(q_cmp) >= 3 and max_len >= 3:
        dist = _edit_distance(q_cmp, c_cmp)
        if dist <= (1 if max_len <= 4 else 2):
            return 50 - dist * 8
    return 0


def analyze_skill_in_db(conn, raw_query: str) -> dict[str, object]:  # type: ignore[no-untyped-def]
    query = questions.normalize_skill_filter(raw_query) or ""
    rows = conn.execute(
        """
        SELECT MIN(skill) AS skill,
               COUNT(*) AS total_count,
               SUM(CASE WHEN assigned_to IS NULL THEN 1 ELSE 0 END) AS available_count
        FROM questions
        GROUP BY LOWER(skill)
        ORDER BY MIN(skill)
        """
    ).fetchall()
    catalog = [
        {
            "skill": str(r["skill"] or "General"),
            "count": int(r["available_count"] or 0),
            "total": int(r["total_count"] or 0),
        }
        for r in rows
    ]
    if not query:
        return {"query": "", "exists": False, "hasReadyQuestions": False, "exactMatch": None, "suggestions": []}

    q_lower = query.lower()
    q_cmp = _compact_skill(q_lower)
    exact = next((item for item in catalog if str(item["skill"]).strip().lower() == q_lower), None)
    compact_match = None
    if exact is None and q_cmp:
        compact_match = next((item for item in catalog if _compact_skill(str(item["skill"])) == q_cmp), None)

    scored: list[tuple[int, int, str, dict[str, object]]] = []
    for item in catalog:
        s = _score_skill_match(query, str(item["skill"]))
        if s > 0:
            boost = 5 if int(item["count"]) > 0 else 0
            scored.append((s + boost, int(item["count"]), str(item["skill"]), item))
    scored.sort(key=lambda tup: (-tup[0], -tup[1], tup[2].lower()))

    return {
        "query": query,
        "exists": exact is not None,
        "hasReadyQuestions": bool(exact and int(exact["count"]) > 0),
        "exactMatch": exact,
        "canonicalMatch": compact_match,
        "suggestions": [tup[3] for tup in scored[:5]],
    }


def load_ai_overrides(conn) -> dict[str, str]:  # type: ignore[no-untyped-def]
    rows = conn.execute("SELECT key, value FROM settings WHERE key LIKE ?", ("ai_%",)).fetchall()
    return {str(r["key"]): str(r["value"]) for r in rows}


def _upsert_setting(conn, key: str, value: str) -> None:  # type: ignore[no-untyped-def]
    conn.execute(
        """
        INSERT INTO settings (key, value)
        VALUES (?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def _ai_job_out(conn, job_id: str) -> dict[str, object]:  # type: ignore[no-untyped-def]
    row = conn.execute("SELECT * FROM ai_jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="AI generation job not found")
    avail = int(
        conn.execute(
            "SELECT COUNT(*) AS n FROM questions WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NULL",
            (row["skill"],),
        ).fetchone()["n"]
    )
    return {
        "jobId": row["id"],
        "skill": row["skill"],
        "status": row["status"],
        "provider": row["provider"],
        "model": row["model"],
        "requestedCount": int(row["requested_count"]),
        "generatedCount": int(row["generated_count"]),
        "availableCount": avail,
        "message": row["message"],
        "error": row["error"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _publish_ai_job(payload: dict[str, object]) -> None:
    job_id = str(payload.get("jobId") or "")
    if not job_id:
        return
    with _AI_JOB_COND:
        prev_ver = _AI_JOB_STATES[job_id][0] if job_id in _AI_JOB_STATES else 0
        _AI_JOB_STATES[job_id] = (prev_ver + 1, dict(payload))
        if len(_AI_JOB_STATES) > 200:
            oldest = next(iter(_AI_JOB_STATES))
            if oldest != job_id:
                _AI_JOB_STATES.pop(oldest, None)
        _AI_JOB_COND.notify_all()


def _update_ai_job_progress(job_id: str, message: str) -> None:
    with _AI_JOB_COND:
        entry = _AI_JOB_STATES.get(job_id)
        if not entry:
            return
        ver, snap = entry
        if snap.get("status") != "processing":
            return
        updated = dict(snap)
        updated["message"] = message
        updated["updatedAt"] = config.now_iso()
        _AI_JOB_STATES[job_id] = (ver + 1, updated)
        _AI_JOB_COND.notify_all()


def _run_ai_job(job_id: str, skill: str, requested_count: int, provider_override: str | None = None) -> None:
    overrides: dict[str, str] = {}
    try:
        with database.open_db() as conn:
            overrides = load_ai_overrides(conn)
            if provider_override and provider_override in {"auto", *ai_agent.PROVIDER_IDS}:
                overrides["ai_provider"] = provider_override
            prompt_rows = conn.execute(
                "SELECT prompt FROM questions WHERE LOWER(skill) = LOWER(?)",
                (skill,),
            ).fetchall()
            exclude_prompts = [str(r["prompt"]) for r in prompt_rows]

        result = ai_agent.generate_questions_with_ai(
            skill=skill,
            count=requested_count,
            exclude_prompts=exclude_prompts,
            overrides=overrides,
            http_post=AI_HTTP_POST,
            on_progress=lambda done, total: _update_ai_job_progress(
                job_id, f"Generating {skill} Q&As... ({done}/{total} ready)"
            ),
        )
        items: list[dict[str, object]] = result["items"]  # type: ignore[assignment]
        provider_used = str(result["provider"])
        model_used = str(result["model"])
        _update_ai_job_progress(job_id, f"Generated {len(items)} {skill} Q&As, saving to database...")

        with database.open_db() as conn:
            existing_ids = {str(r["id"]) for r in conn.execute("SELECT id FROM questions").fetchall()}
            next_pos = int(conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS n FROM questions").fetchone()["n"])
            rows_to_insert: list[tuple[object, ...]] = []
            for item in items:
                prompt = str(item["prompt"]).strip()
                kind = str(item["kind"])
                options = item.get("options") or []
                answer = item.get("answer")
                qid = questions.make_question_slug(skill, prompt, existing_ids)
                q_in = QuestionIn(
                    id=qid,
                    kind=kind,
                    skill=skill,
                    prompt=prompt,
                    options=options,  # type: ignore[arg-type]
                    answer=str(answer) if answer else None,
                    position=next_pos,
                )
                questions.check_question(q_in)
                rows_to_insert.append(
                    (
                        qid,
                        kind,
                        skill,
                        prompt,
                        json.dumps(options if kind == "choice" else []),
                        q_in.answer if kind == "choice" else None,
                        next_pos,
                    )
                )
                next_pos += 1

            conn.executemany(
                """
                INSERT INTO questions (id, kind, skill, prompt, options_json, answer, position)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
            saved = len(rows_to_insert)

            now_str = config.now_iso()
            conn.execute(
                """
                UPDATE ai_jobs
                SET status = 'completed', provider = ?, model = ?, generated_count = ?,
                    message = ?, error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (
                    provider_used,
                    model_used,
                    saved,
                    f"Prepared {saved} {skill} question(s) via {provider_used}.",
                    now_str,
                    job_id,
                ),
            )
            database.record_audit(
                conn,
                "ai_agent",
                "ai_questions_generated",
                skill,
                f"Generated and saved {saved} Q&As using {provider_used} ({model_used}).",
            )
            conn.commit()
            final_payload = _ai_job_out(conn, job_id)
        _publish_ai_job(final_payload)
    except Exception as exc:
        cfg_secrets = [
            info["apiKey"]
            for info in ai_agent.resolve_ai_config(overrides)["providers"].values()  # type: ignore[union-attr]
            if info.get("apiKey")
        ]
        safe_err = ai_agent.sanitize_error(exc, cfg_secrets)
        with database.open_db() as conn:
            conn.execute(
                """
                UPDATE ai_jobs
                SET status = 'failed', error = ?, message = ?, updated_at = ?
                WHERE id = ?
                """,
                (safe_err, f"Could not generate {skill} questions automatically.", config.now_iso(), job_id),
            )
            database.record_audit(conn, "ai_agent", "ai_generation_failed", skill, safe_err[:400])
            conn.commit()
            fail_payload = _ai_job_out(conn, job_id)
        _publish_ai_job(fail_payload)


def _enqueue_ai_job(
    skill: str,
    requested_count: int,
    actor: str = "system",
    provider_override: str | None = None,
    force_new: bool = False,
) -> dict[str, object]:
    clean_skill = questions.normalize_skill(skill)
    with database.open_db() as conn:
        overrides = load_ai_overrides(conn)
        if provider_override and provider_override in {"auto", *ai_agent.PROVIDER_IDS}:
            overrides["ai_provider"] = provider_override
        summary = ai_agent.provider_public_summary(overrides)
        if not summary["anyConfigured"]:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Skill '{clean_skill}' has no unused questions, and no AI agent key is configured "
                    "(Antigravity, Groq, OpenAI, or Gemini). Add a key in #/admin -> AI Agent or backend/.env."
                ),
            )

        if not force_new:
            existing = conn.execute(
                """
                SELECT * FROM ai_jobs
                WHERE LOWER(skill) = LOWER(?) AND status = 'processing'
                ORDER BY created_at DESC LIMIT 1
                """,
                (clean_skill,),
            ).fetchone()
            if existing and (config.now_utc() - config.parse_time(existing["created_at"])) < timedelta(minutes=10):
                return _ai_job_out(conn, existing["id"])

        job_id = f"AIJOB-{uuid.uuid4().hex[:8].upper()}"
        now_str = config.now_iso()
        msg = f"We are processing '{clean_skill}'. Creating Q&As in backend and saving to database..."
        conn.execute(
            """
            INSERT INTO ai_jobs (id, skill, status, provider, model, requested_count, generated_count, message, created_at, updated_at)
            VALUES (?, ?, 'processing', ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                job_id,
                clean_skill,
                provider_override or str(summary["preferredProvider"]),
                None,
                requested_count,
                msg,
                now_str,
                now_str,
            ),
        )
        database.record_audit(conn, actor, "ai_job_started", clean_skill, f"Started {job_id} for {requested_count} Q&As.")
        conn.commit()
        out = _ai_job_out(conn, job_id)
    _publish_ai_job(out)

    worker = Thread(target=_run_ai_job, args=(job_id, clean_skill, requested_count, provider_override), daemon=True)
    with _AI_THREAD_LOCK:
        _active_ai_threads[:] = [t for t in _active_ai_threads if t.is_alive()]
        _active_ai_threads.append(worker)
    worker.start()
    return out


def _maybe_replenish_skill(skill_val: str | None) -> None:
    if not config.AUTO_REPLENISH_AI or not skill_val:
        return
    try:
        with database.open_db() as conn:
            avail = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM questions WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NULL",
                    (skill_val,),
                ).fetchone()["n"]
            )
            per_sitting = questions.get_questions_per_sitting(conn)
            overrides = load_ai_overrides(conn)
            cfg = ai_agent.resolve_ai_config(overrides)
            summary = ai_agent.provider_public_summary(overrides)

        if not summary["anyConfigured"]:
            return
        ai_default = int(cfg["defaultCount"])
        threshold = min(per_sitting, ai_default) if per_sitting > 0 else ai_default
        if avail >= threshold:
            return
        batch_size = max(ai_default, threshold - avail, 1)
        _enqueue_ai_job(skill_val, batch_size, actor="auto_replenish")
    except Exception:
        return


@router.get("/api/skills/check")
def check_skill_status(q: str = "") -> dict[str, object]:
    """Checks if a skill exists in DB and returns close matching skill suggestions."""
    with database.open_db() as conn:
        return analyze_skill_in_db(conn, q)


@router.post("/api/skills/prepare")
def prepare_skill_questions(
    body: SkillPrepareIn,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    """Ensures unused Q&As exist for a skill; starts background AI creation if missing/exhausted."""
    client_ip = security.real_client_ip(request)
    auth.RATE_LIMITER.check(
        "skills_prepare",
        client_ip,
        config.CANDIDATE_FLOW_RATE_LIMIT,
        300,
        "Too many skill preparation requests. Wait a moment and try again.",
    )
    skill_val = questions.normalize_skill_filter(body.skill)
    if not skill_val:
        raise HTTPException(status_code=400, detail="Skill name is required")
    is_staff = auth.staff_signed_in(authorization)
    with database.open_db() as conn:
        if config.REQUIRE_INVITE and not is_staff:
            if not body.inviteCode:
                raise HTTPException(status_code=403, detail="A valid invite link or code is required")
            inv_code = invites._resolve_invite_input(body.inviteCode)
            inv_row = invites.validate_invite_row(conn.execute("SELECT * FROM invites WHERE code = ?", (inv_code,)).fetchone())
            if "skill" in inv_row.keys() and inv_row["skill"]:
                skill_val = str(inv_row["skill"])
        check_info = analyze_skill_in_db(conn, skill_val)
        exact = check_info.get("exactMatch")
        canonical = check_info.get("canonicalMatch")
        if exact and isinstance(exact, dict):
            skill_val = str(exact["skill"])
        elif canonical and isinstance(canonical, dict):
            skill_val = str(canonical["skill"])
        available = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM questions WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NULL",
                (skill_val,),
            ).fetchone()["n"]
        )
        per_sitting = questions.get_questions_per_sitting(conn)
        overrides = load_ai_overrides(conn)
        cfg = ai_agent.resolve_ai_config(overrides)

    ai_default = int(cfg["defaultCount"])
    effective_target = min(per_sitting, ai_default) if per_sitting > 0 else ai_default
    target_needed = max(body.needed, effective_target)
    if available >= target_needed:
        return {
            "status": "ready",
            "skill": skill_val,
            "availableCount": available,
            "jobId": None,
            "message": f"{available} unused question(s) ready for {skill_val}.",
        }

    batch_size = max(ai_default, target_needed - available, 1)
    return _enqueue_ai_job(skill_val, batch_size, actor="candidate_auto")


@router.get("/api/skills/jobs/{job_id}")
def get_skill_job_status(job_id: str) -> dict[str, object]:
    with _AI_JOB_COND:
        entry = _AI_JOB_STATES.get(job_id)
        if entry and entry[1].get("status") in {"completed", "failed"}:
            return dict(entry[1])
    with database.open_db() as conn:
        out = _ai_job_out(conn, job_id)
    _publish_ai_job(out)
    return out


@router.get("/api/skills/jobs/{job_id}/stream")
def stream_skill_job_status(job_id: str) -> StreamingResponse:
    def _current() -> tuple[int, dict[str, object]]:
        with _AI_JOB_COND:
            entry = _AI_JOB_STATES.get(job_id)
            if entry and entry[1].get("status") in {"completed", "failed"}:
                return entry[0], dict(entry[1])
        with database.open_db() as conn:
            snap = _ai_job_out(conn, job_id)
        _publish_ai_job(snap)
        with _AI_JOB_COND:
            entry2 = _AI_JOB_STATES[job_id]
            return entry2[0], dict(entry2[1])

    initial_ver, initial_snap = _current()

    def event_stream():
        ver = initial_ver
        snap = initial_snap
        last_sig = (snap.get("status"), snap.get("message"), snap.get("generatedCount"), snap.get("error"))
        yield f"data: {json.dumps(snap)}\n\n"
        if snap.get("status") in {"completed", "failed"}:
            return
        deadline = time.monotonic() + 420.0
        idle_ticks = 0
        while time.monotonic() < deadline:
            changed = False
            with _AI_JOB_COND:
                entry = _AI_JOB_STATES.get(job_id)
                if entry and entry[0] != ver:
                    ver, snap = entry[0], dict(entry[1])
                    changed = True
                else:
                    _AI_JOB_COND.wait(timeout=1.5)
                    entry = _AI_JOB_STATES.get(job_id)
                    if entry and entry[0] != ver:
                        ver, snap = entry[0], dict(entry[1])
                        changed = True
            if not changed:
                try:
                    with database.open_db() as conn:
                        db_snap = _ai_job_out(conn, job_id)
                    sig = (db_snap.get("status"), db_snap.get("message"), db_snap.get("generatedCount"), db_snap.get("error"))
                    if sig != last_sig:
                        snap = db_snap
                        _publish_ai_job(snap)
                        changed = True
                except Exception:
                    pass
            if changed:
                last_sig = (snap.get("status"), snap.get("message"), snap.get("generatedCount"), snap.get("error"))
                yield f"data: {json.dumps(snap)}\n\n"
                if snap.get("status") in {"completed", "failed"}:
                    return
                idle_ticks = 0
            else:
                idle_ticks += 1
                if idle_ticks >= 6:
                    idle_ticks = 0
                    yield ": keepalive\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/admin/ai-settings")
def get_ai_settings(authorization: str | None = Header(default=None)) -> dict[str, object]:
    auth.require_staff(authorization)
    with database.open_db() as conn:
        overrides = load_ai_overrides(conn)
        jobs = conn.execute("SELECT * FROM ai_jobs ORDER BY created_at DESC LIMIT 15").fetchall()
    out = ai_agent.provider_public_summary(overrides)
    out["recentJobs"] = [
        {
            "jobId": r["id"],
            "skill": r["skill"],
            "status": r["status"],
            "provider": r["provider"],
            "model": r["model"],
            "requestedCount": int(r["requested_count"]),
            "generatedCount": int(r["generated_count"]),
            "message": r["message"],
            "error": r["error"],
            "createdAt": r["created_at"],
        }
        for r in jobs
    ]
    return out


@router.put("/api/admin/ai-settings")
def update_ai_settings(body: AiSettingsIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = auth.require_staff(authorization)
    pref = body.preferredProvider.strip().lower()
    if pref not in {"auto", *ai_agent.PROVIDER_IDS}:
        raise HTTPException(status_code=400, detail="Unsupported AI provider")

    optional_fields = {
        "ai_key_antigravity": body.antigravityApiKey,
        "ai_antigravity_base_url": body.antigravityBaseUrl,
        "ai_antigravity_model": body.antigravityModel,
        "ai_key_groq": body.groqApiKey,
        "ai_groq_model": body.groqModel,
        "ai_key_openai": body.openaiApiKey,
        "ai_openai_base_url": body.openaiBaseUrl,
        "ai_openai_model": body.openaiModel,
        "ai_key_gemini": body.geminiApiKey,
        "ai_gemini_model": body.geminiModel,
        "ai_key_custom": body.customApiKey,
        "ai_custom_base_url": body.customBaseUrl,
        "ai_custom_model": body.customModel,
    }
    with database.open_db() as conn:
        _upsert_setting(conn, "ai_provider", pref)
        _upsert_setting(conn, "ai_question_count", str(body.defaultCount))
        for k, raw in optional_fields.items():
            if raw is None:
                continue
            clean = raw.strip()
            if clean == "__CLEAR__":
                conn.execute("DELETE FROM settings WHERE key = ?", (k,))
            elif clean:
                _upsert_setting(conn, k, clean)
        database.record_audit(conn, role, "ai_settings_updated", pref, f"Updated AI agent provider={pref}, defaultCount={body.defaultCount}.")
        conn.commit()
        overrides = load_ai_overrides(conn)
    return ai_agent.provider_public_summary(overrides)


@router.post("/api/admin/questions/ai-generate")
def admin_generate_questions(body: AdminAiGenerateIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = auth.require_staff(authorization)
    skill_val = questions.normalize_skill_filter(body.skill)
    if not skill_val:
        raise HTTPException(status_code=400, detail="Skill name is required")
    return _enqueue_ai_job(
        skill_val,
        body.count,
        actor=role,
        provider_override=body.provider.strip().lower() if body.provider else None,
        force_new=True,
    )
