"""Signed assessment invite creation, bulk roster export, verification, and revocation."""

from __future__ import annotations

import secrets
import sqlite3
from datetime import timedelta

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import Response

from core import config, database, security
from core.schemas import BulkInviteItemIn, BulkInvitesIn, EmailSettingsIn, InviteIn, InviteVerifyIn, SendInviteEmailsIn
from routes import auth, questions
from services import invite_delivery

router = APIRouter()


def _normalize_starts_at(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    try:
        return config.parse_time(raw.strip()).isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid scheduled start time: {raw}") from exc


def validate_invite_row(row: sqlite3.Row | None) -> sqlite3.Row:
    if row is None:
        raise HTTPException(status_code=404, detail="Invite code not found")
    keys = row.keys()
    if "revoked" in keys and int(row["revoked"] or 0):
        raise HTTPException(status_code=410, detail="Invite link has been revoked")
    if int(row["used_count"]) >= int(row["max_uses"]):
        raise HTTPException(status_code=409, detail="Invite code has already been used")
    if "starts_at" in keys and row["starts_at"] and config.now_utc() < config.parse_time(row["starts_at"]):
        raise HTTPException(status_code=403, detail=f"This assessment is scheduled to open at {row['starts_at']}")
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
        "candidateEmail": row["candidate_email"] if "candidate_email" in row.keys() else None,
        "profileId": row["profile_id"],
        "skill": row["skill"] if "skill" in row.keys() else None,
        "questionCount": row["question_count"] if "question_count" in row.keys() else None,
        "passScorePercent": row["pass_score_percent"] if "pass_score_percent" in row.keys() else None,
        "minTrustScore": row["min_trust_score"] if "min_trust_score" in row.keys() else None,
        "startsAt": row["starts_at"] if "starts_at" in row.keys() else None,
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
        keys = row.keys()
        inv_token, inv_url = _sign_invite_row(row["code"], row["expires_at"])
        out.append(
            {
                "code": row["code"],
                "inviteToken": inv_token,
                "inviteUrl": inv_url,
                "candidateName": row["candidate_name"],
                "candidateEmail": row["candidate_email"] if "candidate_email" in keys else None,
                "profileId": row["profile_id"],
                "skill": row["skill"] if "skill" in keys else None,
                "questionCount": row["question_count"] if "question_count" in keys else None,
                "passScorePercent": row["pass_score_percent"] if "pass_score_percent" in keys else None,
                "minTrustScore": row["min_trust_score"] if "min_trust_score" in keys else None,
                "startsAt": row["starts_at"] if "starts_at" in keys else None,
                "emailedAt": row["emailed_at"] if "emailed_at" in keys else None,
                "hasRefShot": bool(row["ref_shot"]),
                "maxUses": row["max_uses"],
                "usedCount": row["used_count"],
                "revoked": bool(row["revoked"]) if "revoked" in keys else False,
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
    email_val = invite_delivery.validate_email_address(body.candidateEmail)
    starts_at_iso = _normalize_starts_at(body.startsAt)
    raw_shot = body.refShot if body.refShot and len(body.refShot) <= config.MAX_SHOT_BYTES * 2 else None
    code = f"PA-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
    base_time = config.now_utc()
    start_anchor = config.parse_time(starts_at_iso) if starts_at_iso and config.parse_time(starts_at_iso) > base_time else base_time
    expires_at = (start_anchor + timedelta(hours=body.expiresHours)).isoformat()
    with database.open_db() as conn:
        conn.execute(
            """
            INSERT INTO invites (
              code, candidate_name, candidate_email, profile_id, skill, question_count,
              pass_score_percent, min_trust_score, starts_at, ref_shot, max_uses, used_count, revoked, created_at, expires_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
            """,
            (
                code,
                body.candidateName.strip() if body.candidateName else None,
                email_val,
                body.profileId,
                skill_val,
                body.questionCount,
                body.passScorePercent,
                body.minTrustScore,
                starts_at_iso,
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
        "candidateEmail": email_val,
        "profileId": body.profileId,
        "skill": skill_val,
        "questionCount": body.questionCount,
        "passScorePercent": body.passScorePercent,
        "minTrustScore": body.minTrustScore,
        "startsAt": starts_at_iso,
        "emailedAt": None,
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
    default_starts_at = _normalize_starts_at(body.startsAt)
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
        pass_pct = item.passScorePercent if item.passScorePercent is not None else body.passScorePercent
        min_trust = item.minTrustScore if item.minTrustScore is not None else body.minTrustScore
        starts_at_iso = _normalize_starts_at(item.startsAt) if item.startsAt else default_starts_at
        max_uses = item.maxUses if item.maxUses is not None else body.maxUses
        exp_hours = item.expiresHours if item.expiresHours is not None else body.expiresHours
        candidate_name = item.candidateName.strip() if item.candidateName and item.candidateName.strip() else None
        candidate_email = invite_delivery.validate_email_address(item.candidateEmail)

        code = f"PA-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        while code in seen_codes:
            code = f"PA-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
        seen_codes.add(code)

        start_anchor = config.parse_time(starts_at_iso) if starts_at_iso and config.parse_time(starts_at_iso) > base_time else base_time
        expires_at = (start_anchor + timedelta(hours=exp_hours)).isoformat()
        inv_token, inv_url = _sign_invite_row(code, expires_at)

        db_rows.append(
            (
                code,
                candidate_name,
                candidate_email,
                profile_id,
                skill_val,
                q_count,
                pass_pct,
                min_trust,
                starts_at_iso,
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
                "candidateEmail": candidate_email,
                "profileId": profile_id,
                "skill": skill_val,
                "questionCount": q_count,
                "passScorePercent": pass_pct,
                "minTrustScore": min_trust,
                "startsAt": starts_at_iso,
                "emailedAt": None,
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
            INSERT INTO invites (
              code, candidate_name, candidate_email, profile_id, skill, question_count,
              pass_score_percent, min_trust_score, starts_at, ref_shot, max_uses, used_count, revoked, created_at, expires_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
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


@router.get("/api/admin/invites/{code}/calendar.ics")
def download_invite_calendar(code: str, authorization: str | None = Header(default=None)) -> Response:
    auth.require_staff(authorization)
    clean_code = code.strip().upper()
    with database.open_db() as conn:
        row = conn.execute("SELECT * FROM invites WHERE code = ?", (clean_code,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Invite code not found")
    keys = row.keys()
    _, inv_url = _sign_invite_row(row["code"], row["expires_at"])
    ics_bytes = invite_delivery.build_invite_ics(
        code=row["code"],
        invite_url=inv_url,
        candidate_name=row["candidate_name"],
        candidate_email=row["candidate_email"] if "candidate_email" in keys else None,
        skill=row["skill"] if "skill" in keys else None,
        profile_id=row["profile_id"],
        starts_at=row["starts_at"] if "starts_at" in keys else None,
        expires_at=row["expires_at"],
        created_at=row["created_at"],
    )
    return Response(
        content=ics_bytes,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{clean_code}-invite.ics"'},
    )


@router.get("/api/admin/email-settings")
def get_email_settings(authorization: str | None = Header(default=None)) -> dict[str, object]:
    auth.require_staff(authorization)
    with database.open_db() as conn:
        return invite_delivery.public_smtp_summary(conn)


@router.put("/api/admin/email-settings")
def update_email_settings(body: EmailSettingsIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = auth.require_staff(authorization)
    with database.open_db() as conn:
        summary = invite_delivery.upsert_smtp_settings(conn, body)
        database.record_audit(
            conn,
            role,
            "email_settings_updated",
            "smtp",
            f"Updated SMTP delivery host={summary['host'] or '(cleared)'}, port={summary['port']}.",
        )
        conn.commit()
    return summary


@router.post("/api/admin/invites/send")
def send_invite_emails(body: SendInviteEmailsIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = auth.require_staff(authorization)
    clean_codes = [c.strip().upper() for c in body.codes if c.strip()]
    if not clean_codes:
        raise HTTPException(status_code=400, detail="Select at least one invite to send")
    sent: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []

    with database.open_db() as conn:
        smtp_cfg = invite_delivery.load_smtp_settings(conn)
        if not smtp_cfg.get("configured"):
            raise HTTPException(
                status_code=400,
                detail="SMTP email settings are not configured yet. Set SMTP host & sender in #/admin -> Invites or backend/.env.",
            )
        for code in clean_codes:
            row = conn.execute("SELECT * FROM invites WHERE code = ?", (code,)).fetchone()
            if row is None:
                failed.append({"code": code, "error": "Invite not found"})
                continue
            keys = row.keys()
            override_raw = body.recipients.get(code) or body.recipients.get(code.lower())
            recipient = invite_delivery.validate_email_address(
                override_raw if override_raw is not None else (row["candidate_email"] if "candidate_email" in keys else None)
            )
            if not recipient:
                failed.append({"code": code, "error": "Missing candidate email address"})
                continue
            _, inv_url = _sign_invite_row(row["code"], row["expires_at"])
            ics_bytes = invite_delivery.build_invite_ics(
                code=row["code"],
                invite_url=inv_url,
                candidate_name=row["candidate_name"],
                candidate_email=recipient,
                skill=row["skill"] if "skill" in keys else None,
                profile_id=row["profile_id"],
                starts_at=row["starts_at"] if "starts_at" in keys else None,
                expires_at=row["expires_at"],
                created_at=row["created_at"],
            )
            try:
                invite_delivery.send_invite_email(
                    smtp_cfg=smtp_cfg,
                    recipient_email=recipient,
                    candidate_name=row["candidate_name"],
                    code=row["code"],
                    invite_url=inv_url,
                    skill=row["skill"] if "skill" in keys else None,
                    profile_id=row["profile_id"],
                    pass_score_percent=row["pass_score_percent"] if "pass_score_percent" in keys else None,
                    min_trust_score=row["min_trust_score"] if "min_trust_score" in keys else None,
                    starts_at=row["starts_at"] if "starts_at" in keys else None,
                    expires_at=row["expires_at"],
                    ics_bytes=ics_bytes,
                    custom_subject=body.subject,
                    custom_note=body.note,
                )
                now_str = config.now_iso()
                conn.execute(
                    "UPDATE invites SET candidate_email = ?, emailed_at = ? WHERE code = ?",
                    (recipient, now_str, code),
                )
                database.record_audit(conn, role, "invite_emailed", code, f"Sent invite email + .ics to {recipient}.")
                sent.append({"code": code, "email": recipient})
            except HTTPException:
                raise
            except Exception as exc:
                failed.append({"code": code, "error": str(exc)[:200]})
        conn.commit()
    return {"sentCount": len(sent), "failedCount": len(failed), "sent": sent, "failed": failed}
