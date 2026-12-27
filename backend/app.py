"""FastAPI entrypoint assembling modular Proctor Assessment routers and shared runtime state."""

from __future__ import annotations

import sys
import types
from contextlib import asynccontextmanager
from threading import Thread

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from core import config, database
from routes import admin_reports, attempts, auth, id_checks, invites, questions, room_sessions, skills
from services import ai_agent, attempt_service, invite_delivery


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        import anyio.to_thread

        limiter = anyio.to_thread.current_default_thread_limiter()
        if limiter.total_tokens < 64:
            limiter.total_tokens = 64
    except Exception:
        pass
    database.init_db()
    if config.env_bool("PROCTOR_OCR_WARMUP", True) and not config.FORCE_SQLITE and "unittest" not in sys.modules:
        Thread(target=id_checks.id_proof.warmup_ocr_engine, daemon=True).start()
    yield
    database._close_pg_pool()


app = FastAPI(title="Proctor Assessment", lifespan=lifespan)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), payment=(), usb=()")
    if request.url.path.startswith("/api/") and not request.url.path.endswith("/stream"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, object]:
    with database.open_db() as conn:
        q_count = int(conn.execute("SELECT COUNT(*) AS n FROM questions WHERE assigned_to IS NULL").fetchone()["n"])
        total_count = int(conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"])
        per_sitting = questions.get_questions_per_sitting(conn)
        ai_ov = skills.load_ai_overrides(conn)
        skill_rows = conn.execute(
            """
            SELECT MIN(skill) AS skill,
                   COUNT(*) AS total_count,
                   SUM(CASE WHEN assigned_to IS NULL THEN 1 ELSE 0 END) AS available_count
            FROM questions
            GROUP BY LOWER(skill)
            ORDER BY MIN(skill)
            """
        ).fetchall()
    ai_summary = ai_agent.provider_public_summary(ai_ov)
    return {
        "ok": True,
        "appUrl": config.APP_URL,
        "snapshotDays": config.SNAPSHOT_DAYS,
        "requireInvite": config.REQUIRE_INVITE,
        "requireDesktop": config.REQUIRE_DESKTOP,
        "requireIdCheck": config.REQUIRE_ID_CHECK,
        "strictOnboarding": config.STRICT_ONBOARDING,
        "questionCount": q_count,
        "totalQuestionCount": total_count,
        "questionsPerSitting": per_sitting,
        "aiConfigured": bool(ai_summary["anyConfigured"]),
        "aiDefaultCount": int(ai_summary["defaultCount"]),
        "skills": [
            {
                "skill": row["skill"] or "General",
                "count": int(row["available_count"] or 0),
                "total": int(row["total_count"] or 0),
            }
            for row in skill_rows
        ],
    }


for topic_router in (
    auth.router,
    invites.router,
    questions.router,
    skills.router,
    id_checks.router,
    room_sessions.router,
    attempts.router,
    admin_reports.router,
):
    app.include_router(topic_router)


# Forward compatibility attributes to their owning module so external imports and test monkeypatches share live state.
_EXPORT_OWNERS: dict[str, types.ModuleType] = {
    "DB_PATH": config,
    "KEY_PATH": config,
    "FORCE_SQLITE": config,
    "RECORDINGS_DIR": config,
    "REQUIRE_ID_CHECK": config,
    "REQUIRE_INVITE": config,
    "REQUIRE_DESKTOP": config,
    "AUTO_REPLENISH_AI": config,
    "ENCRYPT_SNAPSHOTS": config,
    "STAFF_PASSWORD": config,
    "ADMIN_PASSWORD": config,
    "CONSOLE_PASSWORD": config,
    "DESKTOP_HMAC_SECRET": config,
    "HEARTBEAT_STALE_SEC": config,
    "MAX_OFFLINE_GRACE_MS": config,
    "STRICT_ONBOARDING": config,
    "SIGNING_SECRET": config,
    "_CIPHER": config,
    "_build_fernet": config,
    "encrypt_shot": config,
    "decrypt_shot": config,
    "load_env_files": config,
    "now_utc": config,
    "now_iso": config,
    "parse_time": config,
    "PgConnection": database,
    "psycopg2": database,
    "connect": database,
    "open_db": database,
    "init_db": database,
    "RATE_LIMITER": auth,
    "_login_attempts": auth,
    "AI_HTTP_POST": skills,
    "SMTP_TRANSPORT": invite_delivery,
    "_active_ai_threads": skills,
    "compute_trust_score": attempt_service,
    "remaining_ms": attempt_service,
    "id_proof": id_checks,
}


class _CompatAppModule(types.ModuleType):
    def __getattr__(self, name: str) -> object:
        owner = _EXPORT_OWNERS.get(name)
        if owner is not None:
            return getattr(owner, name)
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    def __setattr__(self, name: str, value: object) -> None:
        owner = _EXPORT_OWNERS.get(name)
        if owner is not None:
            setattr(owner, name, value)
            return
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _CompatAppModule


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=config.SERVER_HOST, port=config.SERVER_PORT)
