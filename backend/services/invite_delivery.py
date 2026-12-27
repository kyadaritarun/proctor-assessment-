"""One-click email and .ics calendar invite builder and SMTP dispatcher."""

from __future__ import annotations

import html
import re
import smtplib
import ssl
from datetime import timedelta
from email.message import EmailMessage

from fastapi import HTTPException

from core import config

SMTP_TRANSPORT = None  # Injectable callable (smtp_cfg, msg) for unit tests
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_email_address(raw: str | None) -> str | None:
    if raw is None:
        return None
    clean = raw.strip()
    if not clean:
        return None
    if not _EMAIL_RE.match(clean):
        raise HTTPException(status_code=400, detail=f"Invalid email address: {clean}")
    return clean


def load_smtp_settings(conn) -> dict[str, object]:  # type: ignore[no-untyped-def]
    rows = conn.execute("SELECT key, value FROM settings WHERE key LIKE ?", ("smtp_%",)).fetchall()
    ov = {str(r["key"]): str(r["value"]) for r in rows}
    host = (ov.get("smtp_host") or config.SMTP_HOST).strip()
    raw_port = ov.get("smtp_port", "").strip()
    try:
        port = max(1, min(65535, int(raw_port))) if raw_port else config.SMTP_PORT
    except ValueError:
        port = config.SMTP_PORT
    user = (ov.get("smtp_user") or config.SMTP_USER).strip()
    password = ov["smtp_password"] if "smtp_password" in ov else config.SMTP_PASSWORD
    sender = (ov.get("smtp_from") or config.SMTP_FROM or user).strip()
    if "smtp_use_tls" in ov:
        use_tls = ov["smtp_use_tls"].strip().lower() in {"1", "true", "yes", "on"}
    else:
        use_tls = config.SMTP_USE_TLS
    return {
        "configured": bool(host and sender),
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "sender": sender,
        "useTls": use_tls,
    }


def upsert_smtp_settings(conn, body) -> dict[str, object]:  # type: ignore[no-untyped-def]
    mapping = {
        "smtp_host": body.smtpHost,
        "smtp_port": str(body.smtpPort),
        "smtp_user": body.smtpUser,
        "smtp_password": body.smtpPassword,
        "smtp_from": body.smtpFrom,
        "smtp_use_tls": "true" if body.smtpUseTls else "false",
    }
    for key, raw in mapping.items():
        if raw is None:
            continue
        clean = str(raw).strip()
        if clean == "__CLEAR__":
            conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        elif clean or key in {"smtp_host", "smtp_user", "smtp_from"}:
            if not clean and key in {"smtp_host", "smtp_user", "smtp_from"}:
                conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                conn.execute(
                    """
                    INSERT INTO settings (key, value)
                    VALUES (?, ?)
                    ON CONFLICT (key) DO UPDATE SET value = excluded.value
                    """,
                    (key, clean),
                )
    return public_smtp_summary(conn)


def public_smtp_summary(conn) -> dict[str, object]:  # type: ignore[no-untyped-def]
    cfg = load_smtp_settings(conn)
    pw = str(cfg.get("password") or "")
    masked = f"...{pw[-4:]}" if len(pw) >= 4 else ("***" if pw else "")
    return {
        "configured": bool(cfg["configured"]),
        "host": cfg["host"],
        "port": cfg["port"],
        "user": cfg["user"],
        "sender": cfg["sender"],
        "useTls": cfg["useTls"],
        "hasPassword": bool(pw),
        "maskedPassword": masked,
    }


def _ics_escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _ics_utc(dt) -> str:  # type: ignore[no-untyped-def]
    return dt.astimezone(config.now_utc().tzinfo).strftime("%Y%m%dT%H%M%SZ")


def build_invite_ics(
    code: str,
    invite_url: str,
    candidate_name: str | None = None,
    candidate_email: str | None = None,
    skill: str | None = None,
    profile_id: str = "hiring",
    starts_at: str | None = None,
    expires_at: str | None = None,
    created_at: str | None = None,
) -> bytes:
    duration_min = max(10, int(config.PROFILE_DURATION_MS.get(profile_id, 20 * 60 * 1000) / 60_000))
    now_dt = config.now_utc()
    start_dt = config.parse_time(starts_at) if starts_at else (config.parse_time(created_at) if created_at else now_dt)
    end_dt = start_dt + timedelta(minutes=duration_min)
    if expires_at:
        exp_dt = config.parse_time(expires_at)
        if not starts_at and exp_dt > start_dt and exp_dt < end_dt:
            end_dt = exp_dt

    subject = f"Proctor Assessment{f' ({skill})' if skill else ''}"
    desc_lines = [
        f"Candidate: {candidate_name or 'Invited Candidate'}",
        f"Skill Focus: {skill or 'General'}",
        f"Profile: {profile_id} ({duration_min} minutes)",
        f"Invite Code: {code}",
        f"Join Assessment Link: {invite_url}",
    ]
    if expires_at:
        desc_lines.append(f"Link Expires At: {expires_at}")

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Proctor Assessment//Invite Delivery//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:REQUEST",
        "BEGIN:VEVENT",
        f"UID:{code}@proctor-assessment",
        f"DTSTAMP:{_ics_utc(now_dt)}",
        f"DTSTART:{_ics_utc(start_dt)}",
        f"DTEND:{_ics_utc(end_dt)}",
        f"SUMMARY:{_ics_escape(subject)}",
        f"LOCATION:{_ics_escape(invite_url)}",
        f"URL:{invite_url}",
        f"DESCRIPTION:{_ics_escape(chr(10).join(desc_lines))}",
        "STATUS:CONFIRMED",
    ]
    if candidate_email:
        cn = _ics_escape(candidate_name or candidate_email)
        lines.append(f"ATTENDEE;CN={cn};RSVP=TRUE:mailto:{candidate_email}")
    lines.extend(["END:VEVENT", "END:VCALENDAR"])
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def send_invite_email(
    smtp_cfg: dict[str, object],
    recipient_email: str,
    candidate_name: str | None,
    code: str,
    invite_url: str,
    skill: str | None,
    profile_id: str,
    pass_score_percent: float | None,
    min_trust_score: int | None,
    starts_at: str | None,
    expires_at: str | None,
    ics_bytes: bytes,
    custom_subject: str | None = None,
    custom_note: str | None = None,
) -> None:
    if not smtp_cfg.get("configured"):
        raise HTTPException(
            status_code=400,
            detail="SMTP email settings are not configured yet. Configure SMTP in #/admin -> Email & Calendar or backend/.env.",
        )

    duration_min = max(10, int(config.PROFILE_DURATION_MS.get(profile_id, 20 * 60 * 1000) / 60_000))
    display_name = candidate_name or "Candidate"
    skill_label = skill or "General Assessment"
    subject = (custom_subject or "").strip() or f"Your Proctor Assessment Invitation · {skill_label}"

    text_parts = [
        f"Hello {display_name},",
        "",
        f"You are invited to complete your {skill_label} assessment ({duration_min} minutes, {profile_id} profile).",
    ]
    if starts_at:
        text_parts.append(f"Scheduled start window: {starts_at}")
    if expires_at:
        text_parts.append(f"Valid until: {expires_at}")
    if pass_score_percent is not None or min_trust_score is not None:
        text_parts.append(
            f"Passing criteria: Score >= {pass_score_percent if pass_score_percent is not None else config.PASS_SCORE_PERCENT_DEFAULT:.0f}%"
            f" and Integrity Trust >= {min_trust_score if min_trust_score is not None else config.MIN_TRUST_SCORE_DEFAULT}%"
        )
    if custom_note and custom_note.strip():
        text_parts.extend(["", custom_note.strip()])
    text_parts.extend(
        [
            "",
            f"Open your assessment link: {invite_url}",
            f"Backup invite code: {code}",
            "",
            "Requirements: working webcam, microphone, full-screen share, PAN/Aadhaar ID check, and secondary phone/USB room camera.",
            "A calendar invite (.ics) is attached so you can add this slot to Google Calendar or Outlook.",
        ]
    )

    safe_name = html.escape(display_name)
    safe_skill = html.escape(skill_label)
    safe_url = html.escape(invite_url, quote=True)
    safe_code = html.escape(code)
    safe_note = f"<p style='margin:12px 0;padding:10px 12px;background:#f8fafc;border-left:3px solid #0e2744;'>{html.escape(custom_note.strip())}</p>" if (custom_note and custom_note.strip()) else ""
    window_html = (
        f"<tr><td style='padding:4px 0;color:#64748b;'>Opens at</td><td style='padding:4px 0;font-weight:600;'>{html.escape(starts_at)}</td></tr>"
        if starts_at
        else ""
    )
    exp_html = (
        f"<tr><td style='padding:4px 0;color:#64748b;'>Expires</td><td style='padding:4px 0;font-weight:600;'>{html.escape(expires_at)}</td></tr>"
        if expires_at
        else ""
    )
    html_body = f"""<!doctype html>
<html>
  <body style="margin:0;padding:24px;background:#f1f5f9;font-family:Segoe UI,Arial,sans-serif;color:#0f172a;">
    <div style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #cbd5e1;border-radius:12px;overflow:hidden;">
      <div style="background:#0e2744;color:#ffffff;padding:18px 22px;">
        <div style="font-size:11px;letter-spacing:1px;text-transform:uppercase;color:#93c5fd;font-weight:700;">Proctor Assessment</div>
        <h2 style="margin:4px 0 0;font-size:18px;">Assessment Invitation &middot; {safe_skill}</h2>
      </div>
      <div style="padding:22px;">
        <p style="margin:0 0 12px;">Hello <strong>{safe_name}</strong>,</p>
        <p style="margin:0 0 14px;color:#334155;">You have been invited to take a proctored online assessment. Use the signed button below to begin check-in.</p>
        {safe_note}
        <table style="width:100%;font-size:13px;border-collapse:collapse;margin:12px 0;">
          <tr><td style="padding:4px 0;color:#64748b;">Skill</td><td style="padding:4px 0;font-weight:600;">{safe_skill}</td></tr>
          <tr><td style="padding:4px 0;color:#64748b;">Duration</td><td style="padding:4px 0;font-weight:600;">{duration_min} minutes ({html.escape(profile_id)})</td></tr>
          {window_html}
          {exp_html}
          <tr><td style="padding:4px 0;color:#64748b;">Invite Code</td><td style="padding:4px 0;font-family:monospace;font-weight:700;">{safe_code}</td></tr>
        </table>
        <div style="margin:20px 0;">
          <a href="{safe_url}" style="display:inline-block;background:#0e2744;color:#ffffff;text-decoration:none;padding:11px 20px;border-radius:8px;font-weight:600;font-size:14px;">Start Assessment &rarr;</a>
        </div>
        <p style="margin:0;font-size:12px;color:#64748b;word-break:break-all;">Direct link: {safe_url}</p>
        <p style="margin:12px 0 0;font-size:12px;color:#64748b;">A calendar event (<code>assessment-invite.ics</code>) is attached to add this exam to your calendar.</p>
      </div>
    </div>
  </body>
</html>"""

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = str(smtp_cfg["sender"])
    msg["To"] = recipient_email
    msg.set_content("\n".join(text_parts))
    msg.add_alternative(html_body, subtype="html")
    msg.add_attachment(
        ics_bytes,
        maintype="text",
        subtype="calendar",
        filename="assessment-invite.ics",
        params={"method": "REQUEST"},
    )

    if SMTP_TRANSPORT is not None:
        SMTP_TRANSPORT(smtp_cfg, msg)
        return

    host = str(smtp_cfg["host"])
    port = int(smtp_cfg["port"])
    user = str(smtp_cfg.get("user") or "")
    password = str(smtp_cfg.get("password") or "")
    use_tls = bool(smtp_cfg.get("useTls", True))
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=15, context=ctx) as server:
            if user and password:
                server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            if use_tls:
                server.starttls(context=ctx)
                server.ehlo()
            if user and password:
                server.login(user, password)
            server.send_message(msg)
