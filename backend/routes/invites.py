"""Signed assessment invite creation, bulk roster export, verification, and revocation."""

from __future__ import annotations

import secrets
import sqlite3
from datetime import timedelta

from fastapi import APIRouter, Header, HTTPException, Query, Request

from core import config, database, security
from core.schemas import BulkInviteItemIn, BulkInvitesIn, InviteIn, InviteVerifyIn
from routes import auth, questions

router = APIRouter()


def validate_invite_row(row: sqlite3.Row | None) -> sqlite3.Row:
    if row is None:
        raise HTTPException(status_code=404, detail="Invite code not found")
    keys = row.keys()
    if "revoked" in keys and int(row["revoked"] or 0):
        raise HTTPException(status_code=410, detail="Invite link has been revoked")
    if int(row["used_count"]) >= int(row["max_uses"]):
        raise HTTPException(status_code=409, detail="Invite code has already been used")
    if row["expires_at"] and config.now_utc() > config.parse_time(row["expires_at"]):
        raise HTTPException(status_code=410, detail="Invite code has expired")
    return row


def _resolve_invite_input(raw_code: str) -> str:
    clean = raw_code.strip()
    if clean.startswith("INV1."):
        try:
            payload = security.verify_token(config.SIGNING_SECRET, clean, "INV1")
        except ValueError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        code = str(payload.get("code") or "").strip().upper()
        if not code:
            raise HTTPException(status_code=403, detail="Invite link missing code")
        return code
    if config.STRICT_SIGNED_INVITES:
        raise HTTPException(status_code=403, detail="A signed assessment URL is required")
    return clean.upper()


def _sign_invite_row(code: str, expires_at: str | None) -> tuple[str, str]:
    payload: dict[str, object] = {"code": code}
    if expires_at:
        payload["exp"] = int(config.parse_time(expires_at).timestamp())
    tok = security.sign_token(config.SIGNING_SECRET, "INV1", payload)
    url = security.build_invite_url(config.APP_URL, tok)
    return tok, url


@router.post("/api/invites/verify")
def verify_invite(body: InviteVerifyIn, request: Request) -> dict[str, object]:
    client_ip = security.real_client_ip(request)
    auth.RATE_LIMITER.check(
        "invite_verify",
        client_ip,
        config.INVITE_RATE_LIMIT,
        300,
        "Too many invite verification attempts. Wait a few minutes and try again.",
    )
    code = _resolve_invite_input(body.code)
    with database.open_db() as conn:
        row = validate_invite_row(conn.execute("SELECT * FROM invites WHERE code = ?", (code,)).fetchone())
        ref_shot = config.decrypt_shot(row["ref_shot"])
    inv_token, inv_url = _sign_invite_row(row["code"], row["expires_at"])
    return {
        "valid": True,
        "code": row["code"],
        "inviteToken": inv_token,
        "inviteUrl": inv_url,
        "candidateName": row["candidate_name"],
        "profileId": row["profile_id"],
        "skill": row["skill"] if "skill" in row.keys() else None,
        "questionCount": row["question_count"] if "question_count" in row.keys() else None,
        "hasRefShot": bool(ref_shot),
        "refShot": ref_shot,
    }


@router.get("/api/admin/invites")
def list_invites(
    limit: int = Query(default=500, ge=1, le=2000),
    authorization: str | None = Header(default=None),
) -> list[dict[str, object]]:
    auth.require_staff(authorization)
    with database.open_db() as conn:
        rows = conn.execute(
            "SELECT * FROM invites ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    out: list[dict[str, object]] = []
    for row in rows:
        inv_token, inv_url = _sign_invite_row(row["code"], row["expires_at"])
        out.append(
            {
                "code": row["code"],
                "inviteToken": inv_token,
                "inviteUrl": inv_url,
                "candidateName": row["candidate_name"],
                "profileId": row["profile_id"],
                "skill": row["skill"] if "skill" in row.keys() else None,
                "questionCount": row["question_count"] if "question_count" in row.keys() else None,
                "hasRefShot": bool(row["ref_shot"]),
                "maxUses": row["max_uses"],
                "usedCount": row["used_count"],
                "revoked": bool(row["revoked"]) if "revoked" in row.keys() else False,
                "createdAt": row["created_at"],
                "expiresAt": row["expires_at"],
            }
        )
    return out


@router.post("/api/admin/invites")
def create_invite(body: InviteIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = auth.require_staff(authorization)
    if body.profileId not in config.PROFILES:
        raise HTTPException(status_code=400, detail="Unknown security profile")
    skill_val = questions.normalize_skill_filter(body.skill)
    raw_shot = body.refShot if body.refShot and len(body.refShot) <= config.MAX_SHOT_BYTES * 2 else None
    code = f"PA-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
    expires_at = (config.now_utc() + timedelta(hours=body.expiresHours)).isoformat()
    with database.open_db() as conn:
        conn.execute(
            """
            INSERT INTO invites (code, candidate_name, profile_id, skill, question_count, ref_shot, max_uses, used_count, revoked, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
            """,
            (
                code,
                body.candidateName.strip() if body.candidateName else None,
                body.profileId,
                skill_val,
                body.questionCount,
                config.encrypt_shot(raw_shot),
                body.maxUses,
                config.now_iso(),
                expires_at,
            ),
        )
        database.record_audit(conn, role, "invite_created", code, f"Profile {body.profileId}, skill {skill_val or 'All'}, count {body.questionCount or 'auto'}, max uses {body.maxUses}.")
        conn.commit()
    inv_token, inv_url = _sign_invite_row(code, expires_at)
    return {
        "code": code,
        "inviteToken": inv_token,
        "inviteUrl": inv_url,
        "candidateName": body.candidateName.strip() if body.candidateName else None,
        "profileId": body.profileId,
        "skill": skill_val,
        "questionCount": body.questionCount,
        "hasRefShot": bool(raw_shot),
        "maxUses": body.maxUses,
        "usedCount": 0,
        "revoked": False,
        "expiresAt": expires_at,
    }


@router.post("/api/admin/invites/bulk")
def create_invites_bulk(body: BulkInvitesIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = auth.require_staff(authorization)
    if body.profileId not in config.PROFILES:
        raise HTTPException(status_code=400, detail="Unknown security profile")

    raw_items: list[BulkInviteItemIn] = list(body.items)
    if not raw_items:
        if not body.count:
            raise HTTPException(status_code=400, detail="Provide CSV rows or a count between 1 and 500.")
        prefix = (body.prefix or "").strip()
        raw_items = [
            BulkInviteItemIn(candidateName=f"{prefix} #{idx}" if prefix else None)
            for idx in range(1, body.count + 1)
        ]

    if len(raw_items) > 500:
        raise HTTPException(status_code=400, detail="At most 500 invites can be generated per batch.")

    base_skill = questions.normalize_skill_filter(body.skill)
    base_time = config.now_utc()
    created_iso = base_time.isoformat()
    seen_codes: set[str] = set()
    db_rows: list[tuple[object, ...]] = []
    created: list[dict[str, object]] = []

    for item in raw_items:
        profile_id = (item.profileId or body.profileId).strip()
        if profile_id not in config.PROFILES:
            raise HTTPException(status_code=400, detail=f"Unknown security profile: {profile_id}")
        skill_val = questions.normalize_skill_filter(item.skill) if item.skill is not None else base_skill
        q_count = item.questionCount if item.questionCount is not None else body.questionCount
        max_uses = item.maxUses if item.maxUses is not None else body.maxUses
        exp_hours = item.expiresHours if item.expiresHours is not None else body.expiresHours
        candidate_name = item.candidateName.strip() if item.candidateName and item.candidateName.strip() else None

        code = f"PA-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        while code in seen_codes:
            code = f"PA-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        seen_codes.add(code)

        expires_at = (base_time + timedelta(hours=exp_hours)).isoformat()
        inv_token, inv_url = _sign_invite_row(code, expires_at)

        db_rows.append(
            (
                code,
                candidate_name,
                profile_id,
                skill_val,
                q_count,
                None,
                max_uses,
                created_iso,
                expires_at,
            )
        )
        created.append(
            {
                "code": code,
                "inviteToken": inv_token,
                "inviteUrl": inv_url,
                "candidateName": candidate_name,
                "profileId": profile_id,
                "skill": skill_val,
                "questionCount": q_count,
                "hasRefShot": False,
                "maxUses": max_uses,
                "usedCount": 0,
                "revoked": False,
                "createdAt": created_iso,
                "expiresAt": expires_at,
            }
        )

    with database.open_db() as conn:
        conn.executemany(
            """
            INSERT INTO invites (code, candidate_name, profile_id, skill, question_count, ref_shot, max_uses, used_count, revoked, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
            """,
            db_rows,
        )
        database.record_audit(
            conn,
            role,
            "invites_bulk_created",
            f"{len(created)} invites",
            f"Default profile {body.profileId}, skill {base_skill or 'All'}, count {body.questionCount or 'auto'}.",
        )
        conn.commit()

    return {"created": len(created), "invites": created}


@router.post("/api/admin/invites/{code}/revoke")
def revoke_invite(code: str, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = auth.require_staff(authorization)
    clean_code = code.strip().upper()
    with database.open_db() as conn:
        row = conn.execute("SELECT code FROM invites WHERE code = ?", (clean_code,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Invite code not found")
        conn.execute("UPDATE invites SET revoked = 1 WHERE code = ?", (clean_code,))
        database.record_audit(conn, role, "invite_revoked", clean_code, "Invite link revoked by staff.")
        conn.commit()
    return {"code": clean_code, "revoked": True}
