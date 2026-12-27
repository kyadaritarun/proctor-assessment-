"""Authentication, staff/candidate authorization guards, rate limiting, and desktop attestation checks."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import time
from collections import defaultdict
from datetime import timedelta
from threading import Lock

from fastapi import APIRouter, HTTPException, Request

from core import config, database, security
from core.schemas import LoginIn

RATE_LIMITER = security.SlidingRateLimiter()
_SESSION_CACHE_LOCK = Lock()
_SESSION_CACHE: dict[tuple[str, str], tuple[str, float, float]] = {}
_LAST_SESSION_PURGE_AT = 0.0
_LOGIN_LOCK = Lock()
_login_attempts: dict[str, list[float]] = defaultdict(list)

router = APIRouter()


def desktop_client(client_header: str | None) -> bool:
    return bool(client_header and client_header.strip().lower().startswith("desktop"))


def require_real_sitting_client(
    profile_id: str,
    client_header: str | None,
    request: Request | None = None,
) -> None:
    if not config.REQUIRE_DESKTOP or profile_id == "practice":
        return
    if request is not None and config.DESKTOP_HMAC_SECRET:
        ok = security.verify_desktop_attestation(
            config.DESKTOP_HMAC_SECRET,
            client_header,
            request.headers.get("x-proctor-client-ts"),
            request.headers.get("x-proctor-client-sig"),
            request.method,
            request.url.path,
        )
        if not ok:
            raise HTTPException(status_code=403, detail="This sitting must be taken in a verified Windows app")
        return
    if not desktop_client(client_header):
        raise HTTPException(status_code=403, detail="This sitting must be taken in the Windows app")


def _session_cache_scope() -> str:
    return (
        f"pg:{config.DB_HOST}:{config.DB_PORT}:{config.DB_NAME}:{config.DB_SCHEMA}"
        if database.use_postgres()
        else f"sqlite:{config.DB_PATH}"
    )


def require_staff(authorization: str | None) -> str:
    global _LAST_SESSION_PURGE_AT
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Staff sign-in required")
    token = authorization.split(" ", 1)[1].strip()
    scope = _session_cache_scope()
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    cache_key = (scope, digest)
    now_mono = time.monotonic()
    now_wall = time.time()
    with _SESSION_CACHE_LOCK:
        cached = _SESSION_CACHE.get(cache_key)
        if cached and now_mono < cached[2] and now_wall <= cached[1]:
            return cached[0]

    with database.open_db() as conn:
        if now_mono - _LAST_SESSION_PURGE_AT >= 60.0:
            database.purge_expired_sessions(conn)
            conn.commit()
            _LAST_SESSION_PURGE_AT = now_mono
        row = conn.execute("SELECT token, created_at, role FROM sessions WHERE token = ?", (token,)).fetchone()

    if row is None or not hmac.compare_digest(row["token"], token):
        with _SESSION_CACHE_LOCK:
            _SESSION_CACHE.pop(cache_key, None)
        raise HTTPException(status_code=401, detail="Staff sign-in required")
    expires_at = config.parse_time(row["created_at"]) + timedelta(hours=config.SESSION_TTL_HOURS)
    if config.now_utc() > expires_at:
        with _SESSION_CACHE_LOCK:
            _SESSION_CACHE.pop(cache_key, None)
        raise HTTPException(status_code=401, detail="Staff session expired")
    role = str(row["role"] or "staff")
    with _SESSION_CACHE_LOCK:
        _SESSION_CACHE[cache_key] = (role, expires_at.timestamp(), now_mono + 30.0)
        if len(_SESSION_CACHE) > 256:
            stale = [k for k, v in _SESSION_CACHE.items() if now_mono >= v[2] or now_wall > v[1]]
            for k in stale:
                _SESSION_CACHE.pop(k, None)
    return role


def require_proctor(authorization: str | None) -> str:
    role = require_staff(authorization)
    if role == "admin":
        raise HTTPException(status_code=403, detail="Only Proctor can access student exam results.")
    return role


def proctor_signed_in(authorization: str | None) -> bool:
    try:
        require_proctor(authorization)
    except HTTPException:
        return False
    return True


def staff_signed_in(authorization: str | None) -> bool:
    try:
        require_staff(authorization)
    except HTTPException:
        return False
    return True


def require_candidate(
    row: sqlite3.Row,
    candidate_token: str | None,
    request: Request | None = None,
) -> None:
    expected = row["candidate_token"] if "candidate_token" in row.keys() else None
    if not expected:
        return
    if not candidate_token or not hmac.compare_digest(expected, candidate_token.strip()):
        raise HTTPException(status_code=401, detail="Candidate sitting token required")
    bound_ua = row["candidate_ua_hash"] if "candidate_ua_hash" in row.keys() else None
    if bound_ua and request is not None:
        current_ua = security.fingerprint_user_agent(request)
        if current_ua and not hmac.compare_digest(str(bound_ua), current_ua):
            raise HTTPException(status_code=401, detail="Sitting token is bound to another browser or device")


def check_login_rate_limit(client_key: str) -> None:
    now = time.monotonic()
    with _LOGIN_LOCK:
        recent = [ts for ts in _login_attempts[client_key] if now - ts < config.LOGIN_WINDOW_SEC]
        _login_attempts[client_key] = recent
        if len(recent) >= config.LOGIN_MAX_ATTEMPTS:
            raise HTTPException(status_code=429, detail="Too many sign-in attempts. Wait a few minutes and try again.")
        recent.append(now)


@router.post("/api/auth/login")
def login(body: LoginIn, request: Request) -> dict[str, str]:
    client_key = security.real_client_ip(request)
    check_login_rate_limit(client_key)
    portal = (body.portal or "").strip().lower()
    role: str | None = None
    if portal == "proctor":
        if hmac.compare_digest(body.password, config.CONSOLE_PASSWORD):
            role = "proctor"
    elif portal == "admin":
        if hmac.compare_digest(body.password, config.ADMIN_PASSWORD):
            role = "admin"
    else:
        if hmac.compare_digest(body.password, config.CONSOLE_PASSWORD):
            role = "proctor"
        elif hmac.compare_digest(body.password, config.ADMIN_PASSWORD):
            role = "admin"
        elif hmac.compare_digest(body.password, config.STAFF_PASSWORD):
            role = "staff"
    if role is None:
        raise HTTPException(status_code=401, detail="The password is not correct")
    token = secrets.token_urlsafe(32)
    with database.open_db() as conn:
        database.purge_expired_sessions(conn)
        conn.execute("INSERT INTO sessions (token, created_at, role) VALUES (?, ?, ?)", (token, config.now_iso(), role))
        database.record_audit(conn, role, "staff_login", client_key, f"{role.title()} session opened.")
        conn.commit()
    return {"token": token, "role": role}
