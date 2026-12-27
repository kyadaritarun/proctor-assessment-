"""Secondary room camera pairing sessions and live frame relay."""

from __future__ import annotations

import hmac
import secrets
import uuid

from fastapi import APIRouter, Header, HTTPException, Request

from core import config, database, security
from core.schemas import RoomFrameIn
from routes import auth

router = APIRouter()


@router.post("/api/room-sessions")
def create_room_session(request: Request) -> dict[str, str]:
    auth.RATE_LIMITER.check(
        "room_session",
        security.real_client_ip(request),
        config.CANDIDATE_FLOW_RATE_LIMIT,
        300,
        "Too many room session requests. Wait a few minutes and try again.",
    )
    session_id = f"RM-{uuid.uuid4().hex[:8].upper()}"
    token = secrets.token_urlsafe(18)
    with database.open_db() as conn:
        conn.execute(
            "INSERT INTO room_sessions (id, token, created_at) VALUES (?, ?, ?)",
            (session_id, token, config.now_iso()),
        )
        conn.commit()
    return {"id": session_id, "token": token}


@router.post("/api/room-sessions/{session_id}/frame")
def post_room_frame(
    session_id: str,
    body: RoomFrameIn,
    x_room_token: str | None = Header(default=None),
) -> dict[str, object]:
    shot = config.clip_shot(body.shot)
    if shot is None:
        raise HTTPException(status_code=400, detail="Room camera frame is missing or too large")
    now_str = config.now_iso()
    with database.open_db() as conn:
        row = conn.execute("SELECT id, token, attempt_id FROM room_sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None or not x_room_token or not hmac.compare_digest(row["token"], x_room_token):
            raise HTTPException(status_code=401, detail="Room camera session is not valid")
        conn.execute(
            "UPDATE room_sessions SET room_shot = ?, updated_at = ? WHERE id = ?",
            (shot, now_str, session_id),
        )
        if row["attempt_id"]:
            conn.execute(
                "UPDATE attempts SET live_room_shot = ?, live_at = ? WHERE id = ?",
                (shot, now_str, row["attempt_id"]),
            )
        conn.commit()
    return {"ok": True}


@router.get("/api/room-sessions/{session_id}")
def get_room_session(
    session_id: str,
    brief: bool = False,
    authorization: str | None = Header(default=None),
    x_room_token: str | None = Header(default=None),
) -> dict[str, object]:
    cols = "id, token, updated_at, attempt_id" if brief else "id, token, room_shot, updated_at, attempt_id"
    with database.open_db() as conn:
        row = conn.execute(f"SELECT {cols} FROM room_sessions WHERE id = ?", (session_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Room camera session not found")
    if not auth.staff_signed_in(authorization):
        if not x_room_token or not hmac.compare_digest(str(row["token"]), x_room_token.strip()):
            raise HTTPException(status_code=401, detail="Room camera session token required")
    fresh = False
    if row["updated_at"]:
        fresh = (config.now_utc() - config.parse_time(row["updated_at"])).total_seconds() < 8
    return {
        "id": row["id"],
        "live": fresh,
        "updatedAt": row["updated_at"],
        "attemptId": row["attempt_id"],
        "shot": (config.decrypt_shot(row["room_shot"]) if (fresh and not brief) else None),
    }
