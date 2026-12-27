import csv
import io
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fastapi.testclient import TestClient

import app as backend_app
from core import config as backend_config


class HiringCutoffsPdfAndDeliveryTests(unittest.TestCase):
    def setUp(self) -> None:
        backend_app._login_attempts.clear()

    def test_cutoffs_percentiles_verdicts_role_separation_and_pdf_scorecard(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_rep = backend_app.AUTO_REPLENISH_AI
            old_id = backend_app.REQUIRE_ID_CHECK
            old_inv = backend_app.REQUIRE_INVITE
            backend_app.DB_PATH = Path(tmp) / "hiring.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.AUTO_REPLENISH_AI = False
            backend_app.REQUIRE_ID_CHECK = False
            backend_app.REQUIRE_INVITE = False
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    admin_login = client.post(
                        "/api/auth/login",
                        json={"password": backend_app.ADMIN_PASSWORD, "portal": "admin"},
                    )
                    self.assertEqual(admin_login.status_code, 200)
                    admin_headers = {"Authorization": f"Bearer {admin_login.json()['token']}"}

                    proctor_login = client.post(
                        "/api/auth/login",
                        json={"password": backend_app.CONSOLE_PASSWORD, "portal": "proctor"},
                    )
                    self.assertEqual(proctor_login.status_code, 200)
                    proctor_headers = {"Authorization": f"Bearer {proctor_login.json()['token']}"}

                    # Configure global cutoffs & questionsPerSitting
                    updated = client.put(
                        "/api/admin/settings",
                        headers=admin_headers,
                        json={"questionsPerSitting": 4, "passScorePercent": 70.0, "minTrustScore": 75},
                    )
                    self.assertEqual(updated.status_code, 200)
                    self.assertEqual(updated.json()["questionsPerSitting"], 4)
                    self.assertEqual(updated.json()["passScorePercent"], 70.0)
                    self.assertEqual(updated.json()["minTrustScore"], 75)

                    # Seed enough Python questions for 3 candidates (4 questions each: 2 MCQ + 2 MCQ, and 1 written for pending test)
                    py_items = []
                    for idx in range(1, 13):
                        py_items.append(
                            {
                                "id": f"py-q-{idx}",
                                "kind": "choice",
                                "prompt": f"Python concept check {idx}?",
                                "options": [{"id": "a", "label": "Right"}, {"id": "b", "label": "Wrong"}],
                                "answer": "a",
                            }
                        )
                    self.assertEqual(
                        client.post(
                            "/api/admin/questions/bulk",
                            headers=admin_headers,
                            json={"skill": "Python", "items": py_items},
                        ).status_code,
                        200,
                    )

                    # Also seed SQL with a written question to test pending_review -> passed after grading
                    self.assertEqual(
                        client.post(
                            "/api/admin/questions/bulk",
                            headers=admin_headers,
                            json={
                                "skill": "SQL",
                                "items": [
                                    {
                                        "id": "sql-1",
                                        "kind": "choice",
                                        "prompt": "Select rows filter keyword?",
                                        "options": [{"id": "a", "label": "WHERE"}, {"id": "b", "label": "SORT"}],
                                        "answer": "a",
                                    },
                                    {
                                        "id": "sql-w1",
                                        "kind": "written",
                                        "prompt": "Explain INNER JOIN vs LEFT JOIN.",
                                    },
                                ],
                            },
                        ).status_code,
                        200,
                    )

                    # Create an invite with custom higher cutoff (80% pass, 85 min trust) for Candidate C
                    custom_inv = client.post(
                        "/api/admin/invites",
                        headers=admin_headers,
                        json={
                            "candidateName": "Charlie",
                            "profileId": "hiring",
                            "skill": "Python",
                            "passScorePercent": 80.0,
                            "minTrustScore": 85,
                            "maxUses": 1,
                        },
                    )
                    self.assertEqual(custom_inv.status_code, 200)

                    def run_mcq_candidate(name: str, skill: str, correct_count: int, invite_code: str | None = None, inject_flag: bool = False) -> str:
                        res = client.post(
                            "/api/attempts",
                            json={
                                "candidateName": name,
                                "profileId": "hiring",
                                "skill": skill,
                                "examTitle": f"{skill} Assessment",
                                "durationMs": 1_200_000,
                                "inviteCode": invite_code,
                            },
                        )
                        self.assertEqual(res.status_code, 200, res.text)
                        aid = res.json()["id"]
                        tok = res.json()["candidateToken"]
                        ch = {"X-Candidate-Token": tok}
                        qs = client.get(f"/api/attempts/{aid}/questions", headers=ch).json()
                        if inject_flag:
                            for idx in range(3):
                                client.post(
                                    f"/api/attempts/{aid}/events",
                                    headers=ch,
                                    json={
                                        "id": f"ev-{aid}-{idx}",
                                        "signal": "left_exam",
                                        "level": "flag",
                                        "message": "Tab switch",
                                        "detail": "Left tab",
                                        "at": idx * 1.5,
                                        "wall": 1_700_000_000_000 + idx,
                                    },
                                )
                        choice_qs = [q for q in qs if q["kind"] == "choice"]
                        answers = {
                            q["id"]: ("a" if i < correct_count else "b")
                            for i, q in enumerate(choice_qs)
                        }
                        for q in qs:
                            if q["kind"] == "written":
                                answers[q["id"]] = "INNER JOIN matches common keys."
                        sub = client.post(f"/api/attempts/{aid}/submit", headers=ch, json={"answers": answers})
                        self.assertEqual(sub.status_code, 200)
                        # Candidate response remains shielded
                        self.assertIsNone(sub.json()["overallPercent"])
                        return aid

                    # Alice: 4/4 (100%, clean) -> passed / Shortlisted, percentile 100
                    alice_id = run_mcq_candidate("Alice", "Python", 4)
                    # Bob: 1/4 (25%, clean) -> failed / Did not pass, percentile 0
                    bob_id = run_mcq_candidate("Bob", "Python", 1)
                    # Charlie: 3/4 (75%) -> with 80% invite override -> failed; PLUS 3 flags drops trust below 85 -> flagged!
                    charlie_id = run_mcq_candidate("Charlie", "Python", 3, invite_code=custom_inv.json()["code"], inject_flag=True)
                    # Dana (SQL cohort): written pending first -> pending_review -> grade 9/10 -> passed (95%)
                    dana_id = run_mcq_candidate("Dana", "SQL", 1)

                    dana_before = client.get(f"/api/attempts/{dana_id}", headers=proctor_headers).json()
                    self.assertEqual(dana_before["verdict"], "pending_review")
                    self.assertEqual(dana_before["verdictLabel"], "Pending grading")

                    client.post(
                        f"/api/attempts/{dana_id}/grade",
                        headers=proctor_headers,
                        json={"writtenScores": {"sql-w1": 9.0}},
                    )

                    # Admin portal STILL cannot view attempts, scorecard PDFs, or results CSV
                    self.assertEqual(client.get(f"/api/attempts/{alice_id}/scorecard.pdf", headers=admin_headers).status_code, 403)
                    self.assertEqual(client.get("/api/attempts", headers=admin_headers).status_code, 403)
                    self.assertEqual(client.get("/api/admin/results.csv", headers=admin_headers).status_code, 403)
                    self.assertEqual(client.get(f"/api/attempts/{alice_id}/scorecard.pdf").status_code, 401)
                    summary = client.get("/api/admin/summary", headers=admin_headers).json()
                    self.assertTrue(all(c["lastResult"] is None for c in summary["candidates"]))

                    # Proctor sees verdicts, cutoffs, and cohort percentiles
                    listed = client.get("/api/attempts", headers=proctor_headers).json()
                    by_id = {row["id"]: row for row in listed}
                    self.assertEqual(by_id[alice_id]["verdict"], "passed")
                    self.assertEqual(by_id[alice_id]["verdictLabel"], "Shortlisted")
                    self.assertEqual(by_id[alice_id]["overallPercent"], 100.0)
                    self.assertEqual(by_id[alice_id]["cohortPercentile"], 100.0)

                    self.assertEqual(by_id[charlie_id]["passScorePercent"], 80.0)
                    self.assertEqual(by_id[charlie_id]["minTrustScore"], 85)
                    self.assertEqual(by_id[charlie_id]["verdict"], "flagged")
                    self.assertEqual(by_id[charlie_id]["verdictLabel"], "Flagged · Integrity")
                    self.assertEqual(by_id[charlie_id]["cohortPercentile"], 50.0)

                    self.assertEqual(by_id[bob_id]["verdict"], "failed")
                    self.assertEqual(by_id[bob_id]["cohortPercentile"], 0.0)

                    self.assertEqual(by_id[dana_id]["verdict"], "passed")
                    self.assertEqual(by_id[dana_id]["overallPercent"], 95.0)
                    self.assertEqual(by_id[dana_id]["cohortPercentile"], 100.0)

                    # PDF Scorecard download for Proctor
                    pdf_res = client.get(f"/api/attempts/{alice_id}/scorecard.pdf", headers=proctor_headers)
                    self.assertEqual(pdf_res.status_code, 200)
                    self.assertIn("application/pdf", pdf_res.headers.get("content-type", ""))
                    self.assertTrue(pdf_res.content.startswith(b"%PDF-1.4"))
                    self.assertIn(b"Alice", pdf_res.content)
                    self.assertIn(alice_id.encode("ascii"), pdf_res.content)
                    self.assertIn(b"SHORTLISTED", pdf_res.content)

                    # Results CSV includes cutoffs, verdict & percentile columns
                    csv_res = client.get("/api/admin/results.csv", headers=proctor_headers)
                    self.assertEqual(csv_res.status_code, 200)
                    rows = list(csv.DictReader(io.StringIO(csv_res.text.lstrip("\ufeff"))))
                    alice_row = next(r for r in rows if r["Attempt"] == alice_id)
                    self.assertEqual(alice_row["OverallPercent"], "100.0")
                    self.assertEqual(alice_row["PassCutoff"], "70.0")
                    self.assertEqual(alice_row["Verdict"], "Shortlisted")
                    self.assertEqual(alice_row["CohortPercentile"], "100.0")

                    audit = client.get("/api/admin/audit", headers=proctor_headers).json()
                    self.assertIn("scorecard_exported", {a["action"] for a in audit})
            finally:
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force
                backend_app.AUTO_REPLENISH_AI = old_rep
                backend_app.REQUIRE_ID_CHECK = old_id
                backend_app.REQUIRE_INVITE = old_inv

    def test_scheduled_invites_calendar_ics_and_one_click_email_delivery(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_rep = backend_app.AUTO_REPLENISH_AI
            old_smtp = backend_app.SMTP_TRANSPORT
            old_smtp_env = (
                backend_config.SMTP_HOST,
                backend_config.SMTP_USER,
                backend_config.SMTP_PASSWORD,
                backend_config.SMTP_FROM,
            )
            sent_messages: list[tuple[dict[str, object], object]] = []
            backend_app.DB_PATH = Path(tmp) / "delivery.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.AUTO_REPLENISH_AI = False
            backend_app.SMTP_TRANSPORT = lambda cfg, msg: sent_messages.append((cfg, msg))
            backend_config.SMTP_HOST = ""
            backend_config.SMTP_USER = ""
            backend_config.SMTP_PASSWORD = ""
            backend_config.SMTP_FROM = ""
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    admin_login = client.post(
                        "/api/auth/login",
                        json={"password": backend_app.ADMIN_PASSWORD, "portal": "admin"},
                    )
                    admin_headers = {"Authorization": f"Bearer {admin_login.json()['token']}"}

                    # 1. Configure SMTP email settings & verify password masking + __CLEAR__
                    smtp_save = client.put(
                        "/api/admin/email-settings",
                        headers=admin_headers,
                        json={
                            "smtpHost": "smtp.example.com",
                            "smtpPort": 587,
                            "smtpUser": "talent@example.com",
                            "smtpPassword": "super-secret-smtp-key",
                            "smtpFrom": "Assessment Team <talent@example.com>",
                            "smtpUseTls": True,
                        },
                    )
                    self.assertEqual(smtp_save.status_code, 200)
                    self.assertTrue(smtp_save.json()["configured"])
                    self.assertEqual(smtp_save.json()["maskedPassword"], "...-key")
                    self.assertNotIn("super-secret-smtp-key", smtp_save.text)

                    # 2. Scheduled invite opening 1 hour in the future blocks early verification
                    future_start = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
                    early_inv = client.post(
                        "/api/admin/invites",
                        headers=admin_headers,
                        json={
                            "candidateName": "Early Bird",
                            "candidateEmail": "early@example.com",
                            "profileId": "hiring",
                            "skill": "React",
                            "passScorePercent": 75.0,
                            "minTrustScore": 80,
                            "startsAt": future_start,
                        },
                    )
                    self.assertEqual(early_inv.status_code, 200)
                    early_code = early_inv.json()["code"]
                    early_check = client.post("/api/invites/verify", json={"code": early_code})
                    self.assertEqual(early_check.status_code, 403)
                    self.assertIn("scheduled to open", early_check.json()["detail"])

                    # 3. Bulk CSV-style invites with candidateEmail & cutoffs
                    past_start = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
                    bulk_res = client.post(
                        "/api/admin/invites/bulk",
                        headers=admin_headers,
                        json={
                            "profileId": "senior",
                            "skill": "Node",
                            "expiresHours": 48,
                            "items": [
                                {
                                    "candidateName": "Maya Lin",
                                    "candidateEmail": "maya@example.com",
                                    "passScorePercent": 72.0,
                                    "minTrustScore": 78,
                                    "startsAt": past_start,
                                },
                                {
                                    "candidateName": "No Email User",
                                },
                            ],
                        },
                    )
                    self.assertEqual(bulk_res.status_code, 200)
                    self.assertEqual(bulk_res.json()["created"], 2)
                    bulk_invites = bulk_res.json()["invites"]
                    maya_code = bulk_invites[0]["code"]
                    no_email_code = bulk_invites[1]["code"]
                    self.assertEqual(bulk_invites[0]["candidateEmail"], "maya@example.com")

                    # Open window allows verify cleanly
                    self.assertEqual(client.post("/api/invites/verify", json={"code": maya_code}).status_code, 200)

                    # 4. Download .ics calendar file
                    ics_res = client.get(f"/api/admin/invites/{maya_code}/calendar.ics", headers=admin_headers)
                    self.assertEqual(ics_res.status_code, 200)
                    self.assertIn("text/calendar", ics_res.headers.get("content-type", ""))
                    ics_text = ics_res.text
                    self.assertIn("BEGIN:VCALENDAR", ics_text)
                    self.assertIn("BEGIN:VEVENT", ics_text)
                    self.assertIn(f"UID:{maya_code}@proctor-assessment", ics_text)
                    self.assertIn("ATTENDEE;CN=Maya Lin", ics_text)

                    # 5. Send invite emails via API (1 sent, 1 missing email cleanly reported)
                    send_res = client.post(
                        "/api/admin/invites/send",
                        headers=admin_headers,
                        json={
                            "codes": [maya_code, no_email_code],
                            "subject": "Node.js Assessment Slot",
                            "note": "Use Google Chrome and keep your Aadhaar handy.",
                        },
                    )
                    self.assertEqual(send_res.status_code, 200)
                    payload = send_res.json()
                    self.assertEqual(payload["sentCount"], 1)
                    self.assertEqual(payload["failedCount"], 1)
                    self.assertEqual(payload["sent"][0]["code"], maya_code)
                    self.assertEqual(payload["failed"][0]["code"], no_email_code)

                    self.assertEqual(len(sent_messages), 1)
                    _cfg, msg = sent_messages[0]
                    self.assertEqual(msg["To"], "maya@example.com")
                    self.assertEqual(msg["Subject"], "Node.js Assessment Slot")
                    attachments = list(msg.iter_attachments())
                    self.assertEqual(len(attachments), 1)
                    self.assertEqual(attachments[0].get_filename(), "assessment-invite.ics")

                    # emailedAt timestamp saved on invite list
                    inv_list = client.get("/api/admin/invites", headers=admin_headers).json()
                    maya_row = next(r for r in inv_list if r["code"] == maya_code)
                    self.assertIsNotNone(maya_row["emailedAt"])

                    # Clear password preserves/resets cleanly
                    cleared = client.put(
                        "/api/admin/email-settings",
                        headers=admin_headers,
                        json={"smtpHost": "", "smtpPort": 587, "smtpUser": "", "smtpPassword": "__CLEAR__", "smtpFrom": "", "smtpUseTls": True},
                    )
                    self.assertEqual(cleared.status_code, 200)
                    self.assertFalse(cleared.json()["configured"])
            finally:
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force
                backend_app.AUTO_REPLENISH_AI = old_rep
                backend_app.SMTP_TRANSPORT = old_smtp
                (
                    backend_config.SMTP_HOST,
                    backend_config.SMTP_USER,
                    backend_config.SMTP_PASSWORD,
                    backend_config.SMTP_FROM,
                ) = old_smtp_env


if __name__ == "__main__":
    unittest.main()
