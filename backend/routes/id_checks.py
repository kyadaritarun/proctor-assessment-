"""Candidate PAN/Aadhaar ID card verification and staff review queue."""

from __future__ import annotations

import hmac
import secrets
import sqlite3
import uuid

from fastapi import APIRouter, Header, HTTPException, Request

from core import config, database, security
from core.schemas import IdCheckIn, IdReviewIn
from routes import auth, invites
from services import id_proof

router = APIRouter()


def require_approved_id_check(
    conn: sqlite3.Connection,
    profile_id: str,
    id_check_id: str | None,
    candidate_name: str | None = None,
) -> None:
    if not config.REQUIRE_ID_CHECK or profile_id == "practice":
        return
    if not id_check_id:
        raise HTTPException(status_code=403, detail="Upload a PAN or Aadhaar card before this sitting")
    row = conn.execute("SELECT * FROM id_checks WHERE id = ?", (id_check_id,)).fetchone()
    if row is None or row["status"] != "approved":
        raise HTTPException(status_code=403, detail="The centre has not approved this ID check")
    reused = conn.execute("SELECT id FROM attempts WHERE id_check_id = ? LIMIT 1", (id_check_id,)).fetchone()
    if reused is not None:
        raise HTTPException(status_code=409, detail="This ID check was already used for another sitting")
    if candidate_name and row["candidate_name"]:
        if row["candidate_name"].strip().lower() != candidate_name.strip().lower():
            raise HTTPException(status_code=403, detail="Candidate name does not match the verified ID check")


@router.post("/api/id-checks")
def create_id_check(body: IdCheckIn, request: Request) -> dict[str, object]:
    auth.RATE_LIMITER.check(
        "id_check",
        security.real_client_ip(request),
        config.CANDIDATE_FLOW_RATE_LIMIT,
        600,
        "Too many ID verification attempts. Wait a few minutes and try again.",
    )
    if not body.idShot or len(body.idShot) > config.MAX_SHOT_BYTES * 2:
        raise HTTPException(status_code=400, detail="Upload a clear photo of the PAN or Aadhaar card")
    try:
        analysis = id_proof.analyze_id_proof(body.idShot)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    status = "approved" if analysis.get("ok") else "rejected"
    document_type = str(analysis.get("documentType") or "other")
    message = str(analysis.get("message") or "")
    check_id = f"ID-{uuid.uuid4().hex[:8].upper()}"
    check_token = secrets.token_urlsafe(18)
    reviewed_at = config.now_iso()
    invite_code = invites._resolve_invite_input(body.inviteCode) if body.inviteCode else None
    with database.open_db() as conn:
        conn.execute(
            """
            INSERT INTO id_checks (
              id, candidate_name, invite_code, id_shot, status, created_at,
              reviewed_at, reviewer, document_type, detect_reason, check_token
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'auto', ?, ?, ?)
            """,
            (
                check_id,
                body.candidateName.strip(),
                invite_code,
                config.encrypt_shot(body.idShot),
                status,
                config.now_iso(),
                reviewed_at,
                document_type,
                message,
                check_token,
            ),
        )
        conn.commit()
    return {
        "id": check_id,
        "status": status,
        "checkToken": check_token,
        "documentType": document_type,
        "message": message,
    }


@router.get("/api/id-checks/{check_id}")
def get_id_check(
    check_id: str,
    authorization: str | None = Header(default=None),
    x_check_token: str | None = Header(default=None),
) -> dict[str, object]:
    with database.open_db() as conn:
        row = conn.execute(
            "SELECT id, candidate_name, status, created_at, reviewed_at, document_type, detect_reason, check_token FROM id_checks WHERE id = ?",
            (check_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="ID check not found")
    keys = row.keys()
    if not auth.staff_signed_in(authorization):
        expected = row["check_token"] if "check_token" in keys else None
        if not expected or not x_check_token or not hmac.compare_digest(str(expected), x_check_token.strip()):
            raise HTTPException(status_code=401, detail="ID check access token required")
    return {
        "id": row["id"],
        "candidateName": row["candidate_name"],
        "status": row["status"],
        "createdAt": row["created_at"],
        "reviewedAt": row["reviewed_at"],
        "documentType": row["document_type"] if "document_type" in keys else None,
        "message": row["detect_reason"] if "detect_reason" in keys else None,
    }


@router.get("/api/staff/id-checks")
def list_id_checks(
    q: str | None = None,
    limit: int = 120,
    authorization: str | None = Header(default=None),
) -> list[dict[str, object]]:
    auth.require_staff(authorization)
    needle = (q or "").strip().lower()
    capped = max(1, min(limit, 500))
    with database.open_db() as conn:
        if needle:
            rows = conn.execute("SELECT * FROM id_checks ORDER BY created_at DESC").fetchall()
        else:
            rows = conn.execute("SELECT * FROM id_checks ORDER BY created_at DESC LIMIT ?", (capped,)).fetchall()
        att_rows = conn.execute(
            """
            SELECT id, id_check_id, status, skill, profile_id, started_at
            FROM attempts
            WHERE id_check_id IS NOT NULL
            ORDER BY started_at DESC, id DESC
            """
        ).fetchall()
    by_check: dict[str, object] = {}
    for att in att_rows:
        cid = str(att["id_check_id"] or "")
        if cid and cid not in by_check:
            by_check[cid] = att
    out: list[dict[str, object]] = []
    for row in rows:
        att = by_check.get(str(row["id"]))
        if needle:
            hay = " ".join(
                str(v or "")
                for v in (
                    row["id"],
                    row["candidate_name"],
                    row["invite_code"],
                    att["id"] if att is not None else None,
                    row["document_type"] if "document_type" in row.keys() else None,
                )
            ).lower()
            if needle not in hay:
                continue
        item: dict[str, object] = {
            "id": row["id"],
            "candidateName": row["candidate_name"],
            "inviteCode": row["invite_code"],
            "status": row["status"],
            "createdAt": row["created_at"],
            "reviewedAt": row["reviewed_at"],
            "documentType": row["document_type"] if "document_type" in row.keys() else None,
            "message": row["detect_reason"] if "detect_reason" in row.keys() else None,
            "idShot": config.decrypt_shot(row["id_shot"]),
            "attemptId": att["id"] if att is not None else None,
            "attemptStatus": att["status"] if att is not None else None,
            "attemptSkill": att["skill"] if att is not None else None,
            "attemptProfile": att["profile_id"] if att is not None else None,
            "attemptStartedAt": att["started_at"] if att is not None else None,
        }
        out.append(item)
        if len(out) >= capped:
            break
    return out


@router.post("/api/staff/id-checks/{check_id}/review")
def review_id_check(
    check_id: str,
    body: IdReviewIn,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    role = auth.require_staff(authorization)
    status = body.status.strip().lower()
    if status not in {"approved", "rejected"}:
        raise HTTPException(status_code=400, detail="Status must be approved or rejected")
    with database.open_db() as conn:
        row = conn.execute("SELECT id FROM id_checks WHERE id = ?", (check_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="ID check not found")
        conn.execute(
            "UPDATE id_checks SET status = ?, reviewed_at = ?, reviewer = ? WHERE id = ?",
            (status, config.now_iso(), role, check_id),
        )
        database.record_audit(conn, role, "id_check_review", check_id, f"ID check {status}.")
        conn.commit()
    return {"id": check_id, "status": status}
