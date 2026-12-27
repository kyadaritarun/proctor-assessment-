"""Admin summary dashboard, sitting settings, audit logs, and CSV exports."""

from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Header
from fastapi.responses import Response

from core import database
from core.schemas import AdminCandidate, AdminSummary, SettingsIn
from routes import auth, questions
from services import attempt_service, hiring_service

router = APIRouter()


@router.get("/api/admin/settings")
def get_admin_settings(authorization: str | None = Header(default=None)) -> dict[str, object]:
    auth.require_staff(authorization)
    with database.open_db() as conn:
        per_sitting = questions.get_questions_per_sitting(conn)
        pass_pct, min_trust = hiring_service.get_cutoff_settings(conn)
    return {
        "questionsPerSitting": per_sitting,
        "passScorePercent": pass_pct,
        "minTrustScore": min_trust,
    }


@router.put("/api/admin/settings")
def update_admin_settings(body: SettingsIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = auth.require_staff(authorization)
    with database.open_db() as conn:
        if body.questionsPerSitting is not None:
            conn.execute(
                """
                INSERT INTO settings (key, value)
                VALUES ('questions_per_sitting', ?)
                ON CONFLICT (key) DO UPDATE SET value = excluded.value
                """,
                (str(body.questionsPerSitting),),
            )
        next_pass, next_trust = hiring_service.upsert_cutoff_settings(
            conn, body.passScorePercent, body.minTrustScore
        )
        per_sitting = questions.get_questions_per_sitting(conn)
        database.record_audit(
            conn,
            role,
            "settings_updated",
            "hiring_settings",
            f"questionsPerSitting={per_sitting}, passScorePercent={next_pass}%, minTrustScore={next_trust}%.",
        )
        conn.commit()
    return {
        "questionsPerSitting": per_sitting,
        "passScorePercent": next_pass,
        "minTrustScore": next_trust,
    }


@router.get("/api/admin/summary", response_model=AdminSummary)
def admin_summary(authorization: str | None = Header(default=None)) -> AdminSummary:
    auth.require_staff(authorization)
    with database.open_db() as conn:
        attempt_service.close_expired_in_progress(conn)
        rows = conn.execute(
            """
            SELECT id, candidate_name, exam_title, status, started_at, correct, choice_count
            FROM attempts
            ORDER BY started_at DESC, id DESC
            """
        ).fetchall()

    grouped: dict[str, AdminCandidate] = {}
    submitted_sittings = 0
    in_progress_sittings = 0
    for row in rows:
        if row["status"] == "in_progress":
            in_progress_sittings += 1
        else:
            submitted_sittings += 1
        key = row["candidate_name"].strip().casefold()
        current = grouped.get(key)
        closed = row["status"] != "in_progress"
        if current is None:
            grouped[key] = AdminCandidate(
                name=row["candidate_name"].strip(),
                sittings=1,
                submitted=1 if closed else 0,
                inProgress=0 if closed else 1,
                lastAttemptId=row["id"],
                lastExam=row["exam_title"],
                lastStatus=attempt_service.status_label(row["status"]),
                lastResult=None,
                lastStartedAt=row["started_at"],
            )
            continue
        current.sittings += 1
        if closed:
            current.submitted += 1
        else:
            current.inProgress += 1

    candidates = sorted(grouped.values(), key=lambda candidate: candidate.lastStartedAt, reverse=True)
    return AdminSummary(
        users=len(candidates),
        usersSubmitted=sum(1 for candidate in candidates if candidate.submitted > 0),
        sittings=len(rows),
        submittedSittings=submitted_sittings,
        inProgressSittings=in_progress_sittings,
        candidates=candidates,
    )


def csv_response(filename: str, header: list[str], rows: list[list[object]]) -> Response:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    for row in rows:
        writer.writerow(row)
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/api/admin/results.csv")
def export_results(authorization: str | None = Header(default=None)) -> Response:
    role = auth.require_proctor(authorization)
    with database.open_db() as conn:
        summaries = attempt_service._list_attempt_summaries(conn, limit=None)
        export_rows = [
            [
                attempt.id,
                attempt.candidateName,
                attempt.examTitle,
                attempt.profileId,
                attempt.status,
                attempt.startedAt,
                attempt.submittedAt or "",
                attempt.correct if attempt.correct is not None else "",
                attempt.choiceCount if attempt.choiceCount is not None else "",
                attempt.writtenScore if attempt.writtenScore is not None else "",
                attempt.overallPercent if attempt.overallPercent is not None else "",
                attempt.passScorePercent,
                attempt.trustScore,
                attempt.minTrustScore,
                attempt.verdictLabel,
                attempt.cohortPercentile if attempt.cohortPercentile is not None else "",
                attempt.riskLevel,
            ]
            for attempt in summaries
        ]
        database.record_audit(conn, role, "csv_exported", "results.csv", f"Exported {len(export_rows)} result rows.")
        conn.commit()
    return csv_response(
        "results.csv",
        [
            "Attempt",
            "Candidate",
            "Exam",
            "Profile",
            "Status",
            "Started",
            "Closed",
            "Correct",
            "Choices",
            "WrittenScore",
            "OverallPercent",
            "PassCutoff",
            "TrustScore",
            "MinTrust",
            "Verdict",
            "CohortPercentile",
            "Risk",
        ],
        export_rows,
    )


@router.get("/api/admin/events.csv")
def export_events(authorization: str | None = Header(default=None)) -> Response:
    role = auth.require_staff(authorization)
    with database.open_db() as conn:
        rows = conn.execute(
            """
            SELECT e.attempt_id, a.candidate_name, e.signal, e.level, e.message, e.detail, e.wall, e.review
            FROM events e
            JOIN attempts a ON a.id = e.attempt_id
            ORDER BY e.wall DESC
            """
        ).fetchall()
        database.record_audit(conn, role, "csv_exported", "events.csv", f"Exported {len(rows)} event rows.")
        conn.commit()
    return csv_response(
        "events.csv",
        ["Attempt", "Candidate", "Signal", "Level", "Message", "Detail", "Wall", "Review"],
        [
            [row["attempt_id"], row["candidate_name"], row["signal"], row["level"], row["message"], row["detail"], row["wall"], row["review"] or ""]
            for row in rows
        ],
    )


@router.get("/api/admin/audit")
def list_audit_logs(authorization: str | None = Header(default=None)) -> list[dict[str, object]]:
    auth.require_staff(authorization)
    with database.open_db() as conn:
        rows = conn.execute("SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT 120").fetchall()
    return [
        {
            "id": row["id"],
            "actor": row["actor"],
            "action": row["action"],
            "targetId": row["target_id"],
            "detail": row["detail"],
            "createdAt": row["created_at"],
        }
        for row in rows
    ]
