import hashlib
import hmac
import json
import os
import tempfile
from threading import Lock
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import httpx
from fastapi.testclient import TestClient

import app as backend_app
from services import ai_agent

backend_app.REQUIRE_DESKTOP = False
backend_app.REQUIRE_ID_CHECK = False


class ClockAndSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        backend_app._login_attempts.clear()

    def test_remaining_uses_the_server_start_and_extra_ms(self) -> None:
        started = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)
        now = started + timedelta(seconds=90)
        self.assertEqual(backend_app.remaining_ms(started, 20 * 60 * 1000, now), 20 * 60 * 1000 - 90_000)

        after = started + timedelta(minutes=21)
        self.assertEqual(backend_app.remaining_ms(started, 20 * 60 * 1000, after), 0)
        self.assertEqual(
            backend_app.remaining_ms(started, 20 * 60 * 1000, after, extra_ms=5 * 60 * 1000),
            4 * 60 * 1000,
        )

    def test_trust_score_ignores_dismissed_and_weights_severity(self) -> None:
        score, risk = backend_app.compute_trust_score(
            [
                {"signal": "look_away", "level": "nudge", "review": None},
                {"signal": "left_exam", "level": "flag", "review": None},
                {"signal": "identity_mismatch", "level": "flag", "review": None},
                {"signal": "second_face", "level": "flag", "review": "dismissed"},
            ]
        )
        self.assertEqual(score, 57)
        self.assertEqual(risk, "medium")

    def test_snapshot_encryption_roundtrip(self) -> None:
        sample = "data:image/jpeg;base64,/9j/4AAQSkZJRg=="
        encrypted = backend_app.encrypt_shot(sample)
        self.assertIsNotNone(encrypted)
        if backend_app._CIPHER is not None and encrypted is not None:
            self.assertTrue(encrypted.startswith("enc:"))
        self.assertEqual(backend_app.decrypt_shot(encrypted), sample)
        self.assertEqual(backend_app.decrypt_shot(sample), sample)

    def test_multifernet_and_locked_encrypted_shots(self) -> None:
        from cryptography.fernet import Fernet

        sample = "data:image/jpeg;base64,/9j/4AAQSkZJRg=="
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_key_path = backend_app.KEY_PATH
            old_cipher = backend_app._CIPHER
            old_enc = backend_app.ENCRYPT_SNAPSHOTS
            old_req_id = backend_app.REQUIRE_ID_CHECK
            old_rep = backend_app.AUTO_REPLENISH_AI
            old_env_key = os.environ.get("PROCTOR_STORAGE_ENCRYPTION_KEY")

            legacy_key = Fernet.generate_key()
            shared_key = Fernet.generate_key()
            foreign_key = Fernet.generate_key()
            key_file = Path(tmp) / ".snapshot.key"
            key_file.write_bytes(legacy_key)

            backend_app.DB_PATH = Path(tmp) / "enc.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.KEY_PATH = key_file
            backend_app.ENCRYPT_SNAPSHOTS = True
            backend_app.REQUIRE_ID_CHECK = False
            backend_app.AUTO_REPLENISH_AI = False
            os.environ["PROCTOR_STORAGE_ENCRYPTION_KEY"] = shared_key.decode("ascii")
            try:
                cipher = backend_app._build_fernet()
                self.assertIsNotNone(cipher)
                backend_app._CIPHER = cipher

                # Legacy .snapshot.key ciphertext still decrypts via MultiFernet fallback
                legacy_enc = "enc:" + Fernet(legacy_key).encrypt(sample.encode("utf-8")).decode("ascii")
                self.assertEqual(backend_app.decrypt_shot(legacy_enc), sample)

                # New cipher encrypts with the primary shared PROCTOR_STORAGE_ENCRYPTION_KEY
                fresh_enc = backend_app.encrypt_shot(sample)
                self.assertIsNotNone(fresh_enc)
                assert fresh_enc is not None
                self.assertTrue(fresh_enc.startswith("enc:"))
                self.assertEqual(Fernet(shared_key).decrypt(fresh_enc[4:].encode("ascii")).decode("utf-8"), sample)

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

                    client.put("/api/admin/settings", headers=admin_headers, json={"questionsPerSitting": 1})
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=admin_headers,
                        json={
                            "skill": "Security",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": "Key check?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                }
                            ],
                        },
                    )
                    created = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Cipher Tester",
                            "profileId": "hiring",
                            "skill": "Security",
                            "examTitle": "Security Check",
                            "durationMs": 600_000,
                        },
                    )
                    self.assertEqual(created.status_code, 200)
                    attempt_id = created.json()["id"]

                    conn = backend_app.connect()
                    conn.execute(
                        "UPDATE attempts SET live_face_shot = ?, live_room_shot = ?, live_at = ? WHERE id = ?",
                        (fresh_enc, legacy_enc, backend_app.now_utc().isoformat(), attempt_id),
                    )
                    conn.commit()
                    conn.close()

                    unlocked = client.get(f"/api/attempts/{attempt_id}", headers=proctor_headers)
                    self.assertEqual(unlocked.status_code, 200)
                    self.assertFalse(unlocked.json()["encryptedShotsLocked"])
                    self.assertEqual(unlocked.json()["liveFaceShot"], sample)
                    self.assertEqual(unlocked.json()["liveRoomShot"], sample)

                    foreign_enc = "enc:" + Fernet(foreign_key).encrypt(sample.encode("utf-8")).decode("ascii")
                    conn = backend_app.connect()
                    conn.execute("UPDATE attempts SET live_face_shot = ? WHERE id = ?", (foreign_enc, attempt_id))
                    conn.commit()
                    conn.close()

                    locked = client.get(f"/api/attempts/{attempt_id}", headers=proctor_headers)
                    self.assertEqual(locked.status_code, 200)
                    self.assertTrue(locked.json()["encryptedShotsLocked"])
                    self.assertIsNone(locked.json()["liveFaceShot"])
                    self.assertEqual(locked.json()["liveRoomShot"], sample)
            finally:
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force
                backend_app.KEY_PATH = old_key_path
                backend_app._CIPHER = old_cipher
                backend_app.ENCRYPT_SNAPSHOTS = old_enc
                backend_app.REQUIRE_ID_CHECK = old_req_id
                backend_app.AUTO_REPLENISH_AI = old_rep
                if old_env_key is None:
                    os.environ.pop("PROCTOR_STORAGE_ENCRYPTION_KEY", None)
                else:
                    os.environ["PROCTOR_STORAGE_ENCRYPTION_KEY"] = old_env_key

    def test_end_to_end_tokens_invites_commands_grading_and_audit(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            backend_app.DB_PATH = Path(tmp) / "test.sqlite"
            backend_app.FORCE_SQLITE = True
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    # Public questions route now requires staff auth
                    self.assertEqual(client.get("/api/questions").status_code, 401)

                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD})
                    self.assertEqual(login.status_code, 200)
                    staff_headers = {"Authorization": f"Bearer {login.json()['token']}"}

                    # Question bank starts empty (no static seed questions); populate dynamically.
                    self.assertEqual(client.get("/api/health").json()["questionCount"], 0)
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=staff_headers,
                        json={
                            "skill": "Operations",
                            "items": [
                                {
                                    "id": "ops-1",
                                    "kind": "choice",
                                    "prompt": "How to respond first to a delay?",
                                    "options": [
                                        {"id": "a", "label": "Inform customer immediately."},
                                        {"id": "b", "label": "Hide it."},
                                    ],
                                    "answer": "a",
                                },
                                {
                                    "id": "forty-eight",
                                    "kind": "written",
                                    "prompt": "Write a 48-hour update.",
                                },
                            ],
                        },
                    )

                    invite = client.post(
                        "/api/admin/invites",
                        headers=staff_headers,
                        json={"candidateName": "Ada", "profileId": "senior", "maxUses": 1, "expiresHours": 24},
                    )
                    self.assertEqual(invite.status_code, 200)
                    code = invite.json()["code"]

                    verified = client.post("/api/invites/verify", json={"code": code})
                    self.assertEqual(verified.status_code, 200)
                    self.assertEqual(verified.json()["profileId"], "senior")

                    created = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Ada",
                            "profileId": "hiring",
                            "examTitle": "Operations judgment",
                            "durationMs": 1_200_000,
                            "inviteCode": code,
                        },
                    )
                    self.assertEqual(created.status_code, 200)
                    attempt = created.json()
                    attempt_id = attempt["id"]
                    token = attempt["candidateToken"]
                    self.assertTrue(token)
                    self.assertEqual(attempt["profileId"], "senior")

                    # Candidate endpoints reject missing/wrong candidate token
                    self.assertEqual(client.get(f"/api/attempts/{attempt_id}/questions").status_code, 401)
                    cand_headers = {"X-Candidate-Token": token}
                    qs = client.get(f"/api/attempts/{attempt_id}/questions", headers=cand_headers)
                    self.assertEqual(qs.status_code, 200)
                    self.assertEqual(len(qs.json()), 2)

                    # Proctor commands: pause -> resume -> extend -> warn -> grade -> terminate
                    paused = client.post(f"/api/attempts/{attempt_id}/command", headers=staff_headers, json={"action": "pause"})
                    self.assertTrue(paused.json()["pausedByProctor"])

                    resumed = client.post(f"/api/attempts/{attempt_id}/command", headers=staff_headers, json={"action": "resume"})
                    self.assertFalse(resumed.json()["pausedByProctor"])

                    extended = client.post(
                        f"/api/attempts/{attempt_id}/command",
                        headers=staff_headers,
                        json={"action": "extend", "minutes": 5},
                    )
                    self.assertGreaterEqual(extended.json()["extraMs"], 300_000)

                    warned = client.post(
                        f"/api/attempts/{attempt_id}/command",
                        headers=staff_headers,
                        json={"action": "warn", "message": "Look at camera"},
                    )
                    self.assertEqual(warned.json()["proctorMessage"], "Look at camera")

                    graded = client.post(
                        f"/api/attempts/{attempt_id}/grade",
                        headers=staff_headers,
                        json={"writtenScores": {"forty-eight": 8.5}},
                    )
                    self.assertEqual(graded.json()["writtenScore"], 8.5)

                    terminated = client.post(
                        f"/api/attempts/{attempt_id}/command",
                        headers=staff_headers,
                        json={"action": "terminate", "message": "Policy breach"},
                    )
                    self.assertEqual(terminated.json()["status"], "terminated")

                    hb = client.post(f"/api/attempts/{attempt_id}/heartbeat", headers=cand_headers)
                    self.assertEqual(hb.json()["status"], "terminated")

                    audit = client.get("/api/admin/audit", headers=staff_headers)
                    self.assertEqual(audit.status_code, 200)
                    actions = {row["action"] for row in audit.json()}
                    self.assertIn("invite_created", actions)
                    self.assertIn("proctor_terminate", actions)
                    self.assertIn("attempt_graded", actions)
            finally:
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_bulk_upload_and_skill_scoped_delivery(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_replenish = backend_app.AUTO_REPLENISH_AI
            backend_app.DB_PATH = Path(tmp) / "skills.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.AUTO_REPLENISH_AI = False
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD})
                    staff_headers = {"Authorization": f"Bearer {login.json()['token']}"}

                    res_py = client.post(
                        "/api/admin/questions/bulk",
                        headers=staff_headers,
                        json={
                            "skill": "Python",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": "Which keyword defines a function in Python?",
                                    "options": [
                                        {"id": "a", "label": "func"},
                                        {"id": "b", "label": "def"},
                                        {"id": "c", "label": "fn"},
                                        {"id": "d", "label": "lambda"},
                                    ],
                                    "answer": "b",
                                },
                                {
                                    "kind": "choice",
                                    "prompt": "Which type stores key-value pairs in Python?",
                                    "options": [
                                        {"id": "a", "label": "list"},
                                        {"id": "b", "label": "dict"},
                                    ],
                                    "answer": "b",
                                },
                                {
                                    "kind": "written",
                                    "prompt": "Explain list comprehension vs generator expression.",
                                },
                            ],
                        },
                    )
                    self.assertEqual(res_py.status_code, 200)
                    self.assertEqual(res_py.json()["uploaded"], 3)

                    res_sql = client.post(
                        "/api/admin/questions/bulk",
                        headers=staff_headers,
                        json={
                            "skill": "SQL",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": "Which SQL clause filters grouped rows?",
                                    "options": [
                                        {"id": "a", "label": "WHERE"},
                                        {"id": "b", "label": "HAVING"},
                                    ],
                                    "answer": "b",
                                }
                            ],
                        },
                    )
                    self.assertEqual(res_sql.status_code, 200)

                    py_bank = client.get("/api/admin/questions?skill=Python", headers=staff_headers).json()
                    self.assertEqual(len(py_bank), 3)
                    self.assertTrue(all(item["skill"] == "Python" for item in py_bank))

                    health = client.get("/api/health").json()
                    skill_counts = {s["skill"]: s["count"] for s in health["skills"]}
                    self.assertEqual(skill_counts.get("Python"), 3)
                    self.assertEqual(skill_counts.get("SQL"), 1)

                    created = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Grace",
                            "profileId": "hiring",
                            "skill": "Python",
                            "examTitle": "Python Technical Check",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(created.status_code, 200)
                    attempt = created.json()
                    self.assertEqual(attempt["skill"], "Python")
                    cand_headers = {"X-Candidate-Token": attempt["candidateToken"]}
                    delivered = client.get(f"/api/attempts/{attempt['id']}/questions", headers=cand_headers).json()
                    self.assertEqual(len(delivered), 3)
                    self.assertTrue(all(q["skill"] == "Python" for q in delivered))

                    # Active attempts never expose the checked answer sheet yet.
                    active_state = client.get(f"/api/attempts/{attempt['id']}", headers=cand_headers).json()
                    self.assertEqual(active_state["answerSheet"], [])

                    # Answer first Python MCQ wrongly ("a") and second Python MCQ correctly ("b").
                    mcqs = [q for q in delivered if q["kind"] == "choice"]
                    sub = client.post(
                        f"/api/attempts/{attempt['id']}/submit",
                        headers=cand_headers,
                        json={"answers": {mcqs[0]["id"]: "a", mcqs[1]["id"]: "b"}},
                    )
                    self.assertEqual(sub.status_code, 200)
                    # Candidate NEVER receives scores or answer sheet (Proctor-only)
                    sub_json = sub.json()
                    self.assertIsNone(sub_json["correct"])
                    self.assertIsNone(sub_json["choiceCount"])
                    self.assertEqual(sub_json["answers"], {})
                    self.assertEqual(sub_json["answerSheet"], [])

                    # Admin portal login cannot access Proctor-only results or answer sheets
                    admin_login = client.post("/api/auth/login", json={"password": backend_app.ADMIN_PASSWORD, "portal": "admin"})
                    self.assertEqual(admin_login.status_code, 200)
                    admin_headers = {"Authorization": f"Bearer {admin_login.json()['token']}"}
                    self.assertEqual(client.get("/api/attempts", headers=admin_headers).status_code, 403)
                    self.assertEqual(client.get("/api/admin/results.csv", headers=admin_headers).status_code, 403)
                    summary = client.get("/api/admin/summary", headers=admin_headers).json()
                    self.assertIsNone(summary["candidates"][0]["lastResult"])

                    # Only Proctor portal receives checked scores & Checked Answer Sheet
                    proctor_login = client.post("/api/auth/login", json={"password": backend_app.CONSOLE_PASSWORD, "portal": "proctor"})
                    self.assertEqual(proctor_login.status_code, 200)
                    proctor_headers = {"Authorization": f"Bearer {proctor_login.json()['token']}"}

                    proctor_view = client.get(f"/api/attempts/{attempt['id']}", headers=proctor_headers)
                    self.assertEqual(proctor_view.status_code, 200)
                    p_json = proctor_view.json()
                    self.assertEqual(p_json["correct"], 1)
                    self.assertEqual(p_json["choiceCount"], 2)
                    sheet = p_json["answerSheet"]
                    self.assertEqual(len(sheet), 3)
                    by_qid = {item["questionId"]: item for item in sheet}
                    self.assertEqual(by_qid[mcqs[0]["id"]]["result"], "wrong")
                    self.assertEqual(by_qid[mcqs[0]["id"]]["correctId"], "b")
                    self.assertEqual(by_qid[mcqs[1]["id"]]["result"], "correct")
                    self.assertEqual(by_qid[mcqs[1]["id"]]["selectedId"], "b")

                    res_csv = client.get("/api/admin/results.csv", headers=proctor_headers)
                    self.assertEqual(res_csv.status_code, 200)
                    self.assertIn("Grace", res_csv.text)
            finally:
                backend_app.AUTO_REPLENISH_AI = old_replenish
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_no_question_repeats_across_different_students(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_replenish = backend_app.AUTO_REPLENISH_AI
            backend_app.DB_PATH = Path(tmp) / "unique.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.AUTO_REPLENISH_AI = False
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD})
                    staff_headers = {"Authorization": f"Bearer {login.json()['token']}"}

                    client.post(
                        "/api/admin/questions/bulk",
                        headers=staff_headers,
                        json={
                            "skill": "Java",
                            "items": [
                                {
                                    "id": f"java-{idx}",
                                    "kind": "choice",
                                    "prompt": f"Java question {idx}?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                }
                                for idx in range(1, 5)
                            ],
                        },
                    )
                    cfg = client.put("/api/admin/settings", headers=staff_headers, json={"questionsPerSitting": 2})
                    self.assertEqual(cfg.status_code, 200)
                    self.assertEqual(cfg.json()["questionsPerSitting"], 2)

                    # Student 1 takes 2 unique questions
                    s1 = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Student One",
                            "profileId": "hiring",
                            "skill": "Java",
                            "examTitle": "Java Check",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(s1.status_code, 200)
                    q1 = client.get(
                        f"/api/attempts/{s1.json()['id']}/questions",
                        headers={"X-Candidate-Token": s1.json()["candidateToken"]},
                    ).json()
                    ids1 = {item["id"] for item in q1}
                    self.assertEqual(len(ids1), 2)

                    # Student 2 gets the remaining 2 questions with zero overlap
                    s2 = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Student Two",
                            "profileId": "hiring",
                            "skill": "Java",
                            "examTitle": "Java Check",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(s2.status_code, 200)
                    q2 = client.get(
                        f"/api/attempts/{s2.json()['id']}/questions",
                        headers={"X-Candidate-Token": s2.json()["candidateToken"]},
                    ).json()
                    ids2 = {item["id"] for item in q2}
                    self.assertEqual(len(ids2), 2)
                    self.assertTrue(ids1.isdisjoint(ids2))

                    # Student 3 is blocked with 409 because no unused Java questions remain
                    s3 = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Student Three",
                            "profileId": "hiring",
                            "skill": "Java",
                            "examTitle": "Java Check",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(s3.status_code, 409)

                    # Admin releases assignments for Java -> Student 3 can now start cleanly
                    rel = client.post("/api/admin/questions/release", headers=staff_headers, json={"skill": "Java"})
                    self.assertEqual(rel.status_code, 200)
                    self.assertEqual(rel.json()["released"], 4)

                    s3_retry = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Student Three",
                            "profileId": "hiring",
                            "skill": "Java",
                            "examTitle": "Java Check",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(s3_retry.status_code, 200)
            finally:
                backend_app.AUTO_REPLENISH_AI = old_replenish
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_ai_agent_auto_generates_missing_skill_and_delivers_exam(self) -> None:
        class FakeResp:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return self._payload

        seen_urls: list[str] = []

        def fake_post(url: str, **_kwargs) -> FakeResp:
            seen_urls.append(url)
            if "groq.com" in url:
                # Simulated Groq failure so 'auto' falls back cleanly to Antigravity/Gemini
                raise RuntimeError("Groq transient 503")
            generated = [
                {
                    "kind": "choice",
                    "prompt": "Which SQL keyword groups identical rows before aggregation?",
                    "options": [
                        {"id": "a", "label": "ORDER BY"},
                        {"id": "b", "label": "GROUP BY"},
                        {"id": "c", "label": "DISTINCT"},
                        {"id": "d", "label": "HAVING"},
                    ],
                    "answer": "b",
                },
                {
                    "kind": "choice",
                    "prompt": "Which constraint enforces uniqueness and disallows NULL?",
                    "options": [
                        {"id": "a", "label": "FOREIGN KEY"},
                        {"id": "b", "label": "INDEX"},
                        {"id": "c", "label": "PRIMARY KEY"},
                        {"id": "d", "label": "DEFAULT"},
                    ],
                    "answer": "c",
                },
                {
                    "kind": "written",
                    "prompt": "Explain when a composite index improves SQL query performance.",
                },
            ]
            if "generativelanguage.googleapis.com" in url:
                return FakeResp(
                    {"candidates": [{"content": {"parts": [{"text": json.dumps(generated)}]}}]}
                )
            return FakeResp(
                {"choices": [{"message": {"content": json.dumps(generated)}}]}
            )

        ai_env_keys = (
            "PROCTOR_AI_PROVIDER",
            "ANTIGRAVITY_API_KEY",
            "GROQ_API_KEY",
            "OPENAI_API_KEY",
            "GEMINI_API_KEY",
            "AI_CUSTOM_API_KEY",
            "AI_CUSTOM_BASE_URL",
            "AI_CUSTOM_MODEL",
        )
        saved_env = {k: os.environ.pop(k, None) for k in ai_env_keys}

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_transport = backend_app.AI_HTTP_POST
            old_replenish = backend_app.AUTO_REPLENISH_AI
            backend_app.DB_PATH = Path(tmp) / "ai_test.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.AI_HTTP_POST = fake_post
            backend_app.AUTO_REPLENISH_AI = False
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    # Without any API keys, missing SQL returns clear 400 guidance
                    missing_no_key = client.post("/api/skills/prepare", json={"skill": "SQL"})
                    self.assertEqual(missing_no_key.status_code, 400)

                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD})
                    staff_headers = {"Authorization": f"Bearer {login.json()['token']}"}

                    # Configure Antigravity + Groq keys via Admin AI settings endpoint
                    saved_cfg = client.put(
                        "/api/admin/ai-settings",
                        headers=staff_headers,
                        json={
                            "preferredProvider": "auto",
                            "defaultCount": 3,
                            "antigravityApiKey": "AIza-test-antigravity-1234",
                            "groqApiKey": "gsk_test_groq_5678",
                        },
                    )
                    self.assertEqual(saved_cfg.status_code, 200)
                    self.assertTrue(saved_cfg.json()["anyConfigured"])

                    # Public/staff AI summary hides raw keys cleanly
                    info = client.get("/api/admin/ai-settings", headers=staff_headers).json()
                    anti = next(p for p in info["providers"] if p["id"] == "antigravity")
                    self.assertTrue(anti["configured"])
                    self.assertNotIn("AIza-test-antigravity-1234", json.dumps(info))
                    self.assertEqual(anti["maskedKey"], "AIza...1234")

                    # Candidate asks for missing skill "SQL" -> backend immediately starts background AI job
                    prep = client.post("/api/skills/prepare", json={"skill": "SQL"})
                    self.assertEqual(prep.status_code, 200)
                    prep_json = prep.json()
                    self.assertEqual(prep_json["status"], "processing")
                    job_id = prep_json["jobId"]
                    self.assertTrue(job_id)

                    # Poll job until background generation saves SQL questions into database
                    final_job = None
                    for _ in range(40):
                        polled = client.get(f"/api/skills/jobs/{job_id}")
                        self.assertEqual(polled.status_code, 200)
                        final_job = polled.json()
                        if final_job["status"] != "processing":
                            break
                        time.sleep(0.05)

                    self.assertIsNotNone(final_job)
                    self.assertEqual(final_job["status"], "completed")
                    self.assertEqual(final_job["generatedCount"], 3)
                    self.assertEqual(final_job["availableCount"], 3)

                    # Verify health and DB now show SQL skill with 3 unused questions
                    health = client.get("/api/health").json()
                    self.assertTrue(health["aiConfigured"])
                    self.assertEqual({s["skill"]: s["count"] for s in health["skills"]}.get("SQL"), 3)

                    # Second prepare call for SQL returns immediately ready (no duplicate generation)
                    prep2 = client.post("/api/skills/prepare", json={"skill": "SQL"})
                    self.assertEqual(prep2.json()["status"], "ready")

                    # Student starts SQL exam cleanly using the newly generated Q&As
                    created = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Linus",
                            "profileId": "hiring",
                            "skill": "SQL",
                            "examTitle": "SQL Assessment",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(created.status_code, 200)
                    delivered = client.get(
                        f"/api/attempts/{created.json()['id']}/questions",
                        headers={"X-Candidate-Token": created.json()["candidateToken"]},
                    ).json()
                    self.assertEqual(len(delivered), 3)
                    self.assertTrue(all(item["skill"] == "SQL" for item in delivered))
                    self.assertTrue(any("generativelanguage" in u for u in seen_urls))

                    # Verify audit log recorded AI job generation
                    audit_actions = {row["action"] for row in client.get("/api/admin/audit", headers=staff_headers).json()}
                    self.assertIn("ai_questions_generated", audit_actions)
            finally:
                for thread in list(backend_app._active_ai_threads):
                    thread.join(timeout=1.0)
                backend_app.AUTO_REPLENISH_AI = old_replenish
                backend_app.AI_HTTP_POST = old_transport
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force
                for k, v in saved_env.items():
                    if v is not None:
                        os.environ[k] = v

    def test_ai_agent_providers_and_fenced_json_parsing(self) -> None:
        class FakeResp:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return self._payload

        called: list[tuple[str, str]] = []

        def fake_post(url: str, headers: dict, json: dict, **_kwargs) -> FakeResp:
            called.append((url, headers.get("Authorization", "")))
            fenced = (
                "```json\n"
                '[{"kind":"choice","prompt":"What does Docker build use?","options":['
                '{"id":"a","label":"Dockerfile"},{"id":"b","label":"Makefile"}],'
                '"answer":"Dockerfile"}]\n'
                "```"
            )
            if "generativelanguage.googleapis.com" in url:
                return FakeResp({"candidates": [{"content": {"parts": [{"text": fenced}]}}]})
            return FakeResp({"choices": [{"message": {"content": fenced}}]})

        # Groq OpenAI-compatible path
        groq_res = ai_agent.generate_questions_with_ai(
            skill="Docker",
            count=1,
            overrides={"ai_provider": "groq", "ai_key_groq": "gsk_12345678"},
            http_post=fake_post,
        )
        self.assertEqual(groq_res["provider"], "groq")
        self.assertEqual(groq_res["items"][0]["answer"], "a")

        # OpenAI path
        openai_res = ai_agent.generate_questions_with_ai(
            skill="Docker",
            count=1,
            overrides={"ai_provider": "openai", "ai_key_openai": "sk-proj-9999"},
            http_post=fake_post,
        )
        self.assertEqual(openai_res["provider"], "openai")

        # Antigravity custom OpenAI gateway path
        anti_res = ai_agent.generate_questions_with_ai(
            skill="Docker",
            count=1,
            overrides={
                "ai_provider": "antigravity",
                "ai_key_antigravity": "ag-key-1234",
                "ai_antigravity_base_url": "https://gateway.example.com/v1",
            },
            http_post=fake_post,
        )
        self.assertEqual(anti_res["provider"], "antigravity")
        self.assertTrue(any("groq.com" in u for u, _ in called))
        self.assertTrue(any("openai.com" in u for u, _ in called))
        self.assertTrue(any("gateway.example.com/v1/chat/completions" in u for u, _ in called))

    def test_env_dev_loader_selects_domain_config(self) -> None:
        old_env = os.environ.get("PROCTOR_ENV")
        old_cors = os.environ.get("PROCTOR_CORS_ORIGINS")
        old_app = os.environ.get("PROCTOR_APP_URL")
        old_api = os.environ.get("PROCTOR_API_URL")
        try:
            os.environ["PROCTOR_ENV"] = "dev"
            os.environ.pop("PROCTOR_CORS_ORIGINS", None)
            os.environ.pop("PROCTOR_APP_URL", None)
            os.environ.pop("PROCTOR_API_URL", None)
            backend_app.load_env_files()
            self.assertEqual(os.environ.get("PROCTOR_APP_URL"), "https://assessment.adthentic.ai")
            self.assertEqual(os.environ.get("PROCTOR_API_URL"), "https://assessmentbackend.adthentic.ai")
            self.assertIn("https://assessment.adthentic.ai", os.environ.get("PROCTOR_CORS_ORIGINS", ""))
        finally:
            if old_env is None:
                os.environ.pop("PROCTOR_ENV", None)
            else:
                os.environ["PROCTOR_ENV"] = old_env
            if old_cors is None:
                os.environ.pop("PROCTOR_CORS_ORIGINS", None)
            else:
                os.environ["PROCTOR_CORS_ORIGINS"] = old_cors
            if old_app is None:
                os.environ.pop("PROCTOR_APP_URL", None)
            else:
                os.environ["PROCTOR_APP_URL"] = old_app
            if old_api is None:
                os.environ.pop("PROCTOR_API_URL", None)
            else:
                os.environ["PROCTOR_API_URL"] = old_api

    def test_thirty_question_batch_generation_and_delivery(self) -> None:
        class FakeResp:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return self._payload

        batch_calls = 0
        batch_lock = Lock()

        def fake_post(_url: str, **_kwargs) -> FakeResp:
            nonlocal batch_calls
            with batch_lock:
                batch_calls += 1
                call_num = batch_calls
            start_idx = (call_num - 1) * 10 + 1
            items = [
                {
                    "kind": "choice",
                    "prompt": f"SQL unique question #{idx} for 30-question pool?",
                    "options": [
                        {"id": "a", "label": "Option A"},
                        {"id": "b", "label": "Option B"},
                        {"id": "c", "label": "Option C"},
                        {"id": "d", "label": "Option D"},
                    ],
                    "answer": "a",
                }
                for idx in range(start_idx, start_idx + 10)
            ]
            return FakeResp({"choices": [{"message": {"content": json.dumps(items)}}]})

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_transport = backend_app.AI_HTTP_POST
            old_replenish = backend_app.AUTO_REPLENISH_AI
            backend_app.DB_PATH = Path(tmp) / "thirty.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.AI_HTTP_POST = fake_post
            backend_app.AUTO_REPLENISH_AI = False
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD, "portal": "admin"})
                    admin_headers = {"Authorization": f"Bearer {login.json()['token']}"}

                    res_cfg = client.put(
                        "/api/admin/ai-settings",
                        headers=admin_headers,
                        json={"preferredProvider": "groq", "defaultCount": 30, "groqApiKey": "gsk_test_thirty"},
                    )
                    self.assertEqual(res_cfg.status_code, 200)
                    self.assertEqual(res_cfg.json()["defaultCount"], 30)

                    res_limit = client.put(
                        "/api/admin/settings",
                        headers=admin_headers,
                        json={"questionsPerSitting": 30},
                    )
                    self.assertEqual(res_limit.status_code, 200)

                    prep = client.post("/api/skills/prepare", json={"skill": "SQL"})
                    self.assertEqual(prep.status_code, 200)
                    job_id = prep.json()["jobId"]
                    final_job = None
                    for _ in range(50):
                        polled = client.get(f"/api/skills/jobs/{job_id}").json()
                        if polled["status"] != "processing":
                            final_job = polled
                            break
                        time.sleep(0.05)

                    self.assertIsNotNone(final_job)
                    self.assertEqual(final_job["status"], "completed")
                    self.assertEqual(final_job["generatedCount"], 30)
                    self.assertEqual(batch_calls, 3)

                    attempt = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Thirty Tester",
                            "profileId": "hiring",
                            "skill": "SQL",
                            "examTitle": "SQL Full Test",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(attempt.status_code, 200)
                    delivered = client.get(
                        f"/api/attempts/{attempt.json()['id']}/questions",
                        headers={"X-Candidate-Token": attempt.json()["candidateToken"]},
                    ).json()
                    self.assertEqual(len(delivered), 30)
            finally:
                for thread in list(backend_app._active_ai_threads):
                    thread.join(timeout=1.0)
                backend_app.AUTO_REPLENISH_AI = old_replenish
                backend_app.AI_HTTP_POST = old_transport
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_gemini_503_retries_falls_back_and_uses_header_key(self) -> None:
        class FakeResp:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return self._payload

        seen_calls: list[tuple[str, str | None]] = []
        valid_payload = [
            {
                "kind": "choice",
                "prompt": "Which HTTP status code indicates temporary upstream overload?",
                "options": [
                    {"id": "a", "label": "200 OK"},
                    {"id": "b", "label": "503 Service Unavailable"},
                ],
                "answer": "b",
            }
        ]

        # 1) Transient 503 on first attempt -> succeeds on retry for the primary model
        attempts_retry = 0

        def fake_retry_post(url: str, headers: dict, **_kwargs) -> FakeResp:
            nonlocal attempts_retry
            attempts_retry += 1
            seen_calls.append((url, headers.get("x-goog-api-key")))
            if attempts_retry == 1:
                req = httpx.Request("POST", url)
                resp = httpx.Response(503, request=req)
                raise httpx.HTTPStatusError("Server error '503 Service Unavailable'", request=req, response=resp)
            return FakeResp({"candidates": [{"content": {"parts": [{"text": json.dumps(valid_payload)}]}}]})

        retried = ai_agent.generate_questions_with_ai(
            skill="HTTP",
            count=1,
            overrides={"ai_provider": "gemini", "ai_key_gemini": "AQ.secret-gemini-key-9999", "ai_gemini_model": "gemini-3.5-flash-lite"},
            http_post=fake_retry_post,
        )
        self.assertEqual(attempts_retry, 2)
        self.assertEqual(retried["model"], "gemini-3.5-flash-lite")
        self.assertTrue(all("?key=" not in url for url, _ in seen_calls))
        self.assertTrue(all(hdr == "AQ.secret-gemini-key-9999" for _, hdr in seen_calls))

        # 2) Persistent 503 on gemini-3.5-flash-lite -> automatic failover to fast gemini-flash-lite-latest
        fallback_urls: list[str] = []
        seen_thinking: list[dict | None] = []
        fallback_json = json.dumps(valid_payload)

        def fake_fallback_post(url: str, json: dict | None = None, **_kwargs) -> FakeResp:  # type: ignore[override]
            fallback_urls.append(url)
            seen_thinking.append((json or {}).get("generationConfig", {}).get("thinkingConfig"))
            if "gemini-3.5-flash-lite" in url:
                req = httpx.Request("POST", url)
                resp = httpx.Response(503, request=req)
                raise httpx.HTTPStatusError("Server error '503 Service Unavailable'", request=req, response=resp)
            return FakeResp({"candidates": [{"content": {"parts": [{"text": fallback_json}]}}]})

        res_fallback = ai_agent.generate_questions_with_ai(
            skill="HTTP",
            count=1,
            overrides={"ai_provider": "gemini", "ai_key_gemini": "AQ.secret-gemini-key-9999", "ai_gemini_model": "gemini-3.5-flash-lite"},
            http_post=fake_fallback_post,
        )
        self.assertEqual(res_fallback["provider"], "gemini")
        self.assertEqual(res_fallback["model"], "gemini-flash-lite-latest")
        self.assertEqual(len(res_fallback["items"]), 1)
        self.assertTrue(any("gemini-3.5-flash-lite" in u for u in fallback_urls))
        self.assertTrue(any("gemini-flash-lite-latest" in u for u in fallback_urls))
        self.assertTrue(any(tc == {"thinkingLevel": "minimal"} for tc in seen_thinking))

    def test_gemini_400_thinking_config_falls_back_cleanly(self) -> None:
        class FakeResp:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return self._payload

        payload_items = [
            {
                "kind": "choice",
                "prompt": "Which layer guarantees packet order in TCP/IP?",
                "options": [{"id": "a", "label": "Transport"}, {"id": "b", "label": "Link"}],
                "answer": "a",
            }
        ]
        saw_without_thinking = False
        ok_json = json.dumps(payload_items)

        def fake_400_then_ok(url: str, json: dict, **_kwargs) -> FakeResp:  # type: ignore[override]
            nonlocal saw_without_thinking
            gen_cfg = json.get("generationConfig", {})
            if "thinkingConfig" in gen_cfg:
                req = httpx.Request("POST", url)
                resp = httpx.Response(400, request=req)
                raise httpx.HTTPStatusError("400 Bad Request", request=req, response=resp)
            saw_without_thinking = True
            return FakeResp({"candidates": [{"content": {"parts": [{"text": ok_json}]}}]})

        res = ai_agent.generate_questions_with_ai(
            skill="Networking",
            count=1,
            overrides={"ai_provider": "gemini", "ai_key_gemini": "AQ.test-key-1234", "ai_gemini_model": "gemini-3.8-flash"},
            http_post=fake_400_then_ok,
        )
        self.assertTrue(saw_without_thinking)
        self.assertEqual(len(res["items"]), 1)

    def test_ai_generation_failure_never_exposes_api_key(self) -> None:
        secret = "AQ.TopSecretGeminiKey123456"

        def always_503(url: str, **_kwargs):
            req = httpx.Request("POST", f"{url}?key={secret}")
            resp = httpx.Response(503, request=req)
            raise httpx.HTTPStatusError(f"Server error '503 Service Unavailable' for url '{req.url}'", request=req, response=resp)

        with self.assertRaises(RuntimeError) as ctx:
            ai_agent.generate_questions_with_ai(
                skill="Kubernetes",
                count=1,
                overrides={"ai_provider": "gemini", "ai_key_gemini": secret, "ai_gemini_model": "gemini-3.5-flash-lite"},
                http_post=always_503,
            )
        msg = str(ctx.exception)
        self.assertNotIn(secret, msg)
        self.assertIn("503", msg)

    def test_skill_job_sse_stream_pushes_completion_in_single_connection(self) -> None:
        class FakeResp:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return self._payload

        def fake_delayed_post(_url: str, **_kwargs) -> FakeResp:
            time.sleep(0.08)
            items = [
                {
                    "kind": "choice",
                    "prompt": "What does SSE stand for in HTTP streaming?",
                    "options": [{"id": "a", "label": "Server-Sent Events"}, {"id": "b", "label": "Socket Stream Engine"}],
                    "answer": "a",
                }
            ]
            return FakeResp({"choices": [{"message": {"content": json.dumps(items)}}]})

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_transport = backend_app.AI_HTTP_POST
            backend_app.DB_PATH = Path(tmp) / "sse.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.AI_HTTP_POST = fake_delayed_post
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD, "portal": "admin"})
                    headers = {"Authorization": f"Bearer {login.json()['token']}"}
                    client.put(
                        "/api/admin/ai-settings",
                        headers=headers,
                        json={"preferredProvider": "groq", "defaultCount": 1, "groqApiKey": "gsk_sse_test"},
                    )
                    started = client.post(
                        "/api/admin/questions/ai-generate",
                        headers=headers,
                        json={"skill": "SSE", "count": 1},
                    )
                    self.assertEqual(started.status_code, 200)
                    job_id = started.json()["jobId"]

                    events: list[dict] = []
                    with client.stream("GET", f"/api/skills/jobs/{job_id}/stream") as stream_resp:
                        self.assertEqual(stream_resp.status_code, 200)
                        for line in stream_resp.iter_lines():
                            if line.startswith("data: "):
                                events.append(json.loads(line.removeprefix("data: ")))
                                if events[-1].get("status") in {"completed", "failed"}:
                                    break

                    self.assertGreaterEqual(len(events), 1)
                    self.assertEqual(events[-1]["status"], "completed")
                    self.assertEqual(events[-1]["generatedCount"], 1)
            finally:
                for thread in list(backend_app._active_ai_threads):
                    thread.join(timeout=1.0)
                backend_app.AI_HTTP_POST = old_transport
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_local_ollama_runs_sequential_5q_batches_with_180s_timeout(self) -> None:
        class FakeResp:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return self._payload

        seen_timeouts: list[float] = []
        active_calls = 0
        max_concurrent = 0
        next_idx = 0
        dumps_fn = json.dumps

        def fake_ollama_post(url: str, json: dict, timeout: float = 0.0, **_kwargs) -> FakeResp:  # type: ignore[override]
            nonlocal active_calls, max_concurrent, next_idx
            active_calls += 1
            max_concurrent = max(max_concurrent, active_calls)
            try:
                seen_timeouts.append(timeout)
                self.assertIn("/v1/chat/completions", url)
                self.assertEqual(json.get("model"), "qwen2.5:7b")
                items = [
                    {
                        "kind": "choice",
                        "prompt": f"Local Ollama question #{i}?",
                        "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                        "answer": "a",
                    }
                    for i in range(next_idx + 1, next_idx + 6)
                ]
                next_idx += 5
                return FakeResp({"choices": [{"message": {"content": dumps_fn(items)}}]})
            finally:
                active_calls -= 1

        progress_updates: list[tuple[int, int]] = []
        res = ai_agent.generate_questions_with_ai(
            skill="Linux",
            count=12,
            overrides={
                "ai_provider": "custom",
                "ai_custom_base_url": "http://localhost:11434/v1",
                "ai_key_custom": "ollama",
                "ai_custom_model": "qwen2.5:7b",
            },
            http_post=fake_ollama_post,
            on_progress=lambda done, total: progress_updates.append((done, total)),
        )
        self.assertEqual(max_concurrent, 1)
        self.assertEqual(len(seen_timeouts), 3)  # 5 + 5 + 2
        self.assertTrue(all(t == 180.0 for t in seen_timeouts))
        self.assertEqual(len(res["items"]), 12)
        self.assertEqual(progress_updates, [(5, 12), (10, 12), (12, 12)])

    def test_create_attempt_auto_replenishes_low_pool_in_background(self) -> None:
        class FakeResp:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return self._payload

        replenish_json = json.dumps(
            [
                {
                    "kind": "choice",
                    "prompt": f"Auto replenished SQL question #{i}?",
                    "options": [{"id": "a", "label": "Select"}, {"id": "b", "label": "Drop"}],
                    "answer": "a",
                }
                for i in range(1, 3)
            ]
        )

        def fake_post(_url: str, **_kwargs) -> FakeResp:
            return FakeResp({"choices": [{"message": {"content": replenish_json}}]})

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_transport = backend_app.AI_HTTP_POST
            old_replenish = backend_app.AUTO_REPLENISH_AI
            backend_app.DB_PATH = Path(tmp) / "replenish.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.AI_HTTP_POST = fake_post
            backend_app.AUTO_REPLENISH_AI = True
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD, "portal": "admin"})
                    headers = {"Authorization": f"Bearer {login.json()['token']}"}
                    client.put(
                        "/api/admin/settings",
                        headers=headers,
                        json={"questionsPerSitting": 2},
                    )
                    client.put(
                        "/api/admin/ai-settings",
                        headers=headers,
                        json={
                            "preferredProvider": "custom",
                            "defaultCount": 2,
                            "customBaseUrl": "http://localhost:11434/v1",
                            "customApiKey": "ollama",
                            "customModel": "qwen2.5:7b",
                        },
                    )
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=headers,
                        json={
                            "skill": "SQL",
                            "items": [
                                {
                                    "id": f"seed-{idx}",
                                    "kind": "choice",
                                    "prompt": f"Seed SQL question {idx}?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                }
                                for idx in range(1, 3)
                            ],
                        },
                    )

                    # Student 1 takes the 2 seeded questions; unused SQL drops to 0 -> triggers background replenish
                    s1 = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "First Student",
                            "profileId": "hiring",
                            "skill": "SQL",
                            "examTitle": "SQL Exam",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(s1.status_code, 200)

                    # Wait briefly for background auto_replenish job to save fresh questions
                    avail = 0
                    for _ in range(50):
                        h = client.get("/api/health").json()
                        avail = next((s["count"] for s in h["skills"] if s["skill"] == "SQL"), 0)
                        if avail >= 2:
                            break
                        time.sleep(0.05)
                    self.assertEqual(avail, 2)

                    # Student 2 starts immediately with zero overlap
                    s2 = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Second Student",
                            "profileId": "hiring",
                            "skill": "SQL",
                            "examTitle": "SQL Exam",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(s2.status_code, 200)
                    audit = client.get("/api/admin/audit", headers=headers).json()
                    self.assertTrue(any(r["actor"] == "auto_replenish" for r in audit))
            finally:
                for thread in list(backend_app._active_ai_threads):
                    thread.join(timeout=1.0)
                backend_app.AUTO_REPLENISH_AI = old_replenish
                backend_app.AI_HTTP_POST = old_transport
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_malformed_json_salvage_and_retry_on_ollama(self) -> None:
        # 1) Salvages valid objects when one item has malformed JSON or trailing comma
        dirty = (
            '[{"kind":"choice","prompt":"What does Node.js use for non-blocking I/O?",'
            '"options":[{"id":"a","label":"Event loop"},{"id":"b","label":"Thread per byte"}],'
            '"answer":"a"},'
            '{"kind":"choice","prompt":"Broken "unescaped" quote question?",'
            '"options":[{"id":"a","label":"X"}], "answer":"a"},'
            '{"kind":"choice","prompt":"Which built-in module handles file paths?",'
            '"options":[{"id":"a","label":"fs"},{"id":"b","label":"path"}],'
            '"answer":"b",},]'
        )
        salvaged = ai_agent.parse_generated_items(dirty, "Node", 5)
        self.assertEqual(len(salvaged), 2)
        self.assertEqual(salvaged[0]["answer"], "a")
        self.assertEqual(salvaged[1]["answer"], "b")

        # 2) Retries automatically if JSON parse fails on first attempt and enforces response_format=json_object
        class FakeResp:
            def __init__(self, payload: dict) -> None:
                self._payload = payload

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return self._payload

        calls = 0
        seen_formats: list[object] = []
        valid_obj = json.dumps(
            {
                "questions": [
                    {
                        "kind": "choice",
                        "prompt": "Which global exports functions in CommonJS?",
                        "options": [{"id": "a", "label": "module.exports"}, {"id": "b", "label": "require.main"}],
                        "answer": "a",
                    }
                ]
            }
        )

        def fake_retry_bad_json(_url: str, json: dict, **_kwargs) -> FakeResp:  # type: ignore[override]
            nonlocal calls
            calls += 1
            seen_formats.append(json.get("response_format"))
            if calls == 1:
                return FakeResp({"choices": [{"message": {"content": "invalid json {not valid"}}]})
            return FakeResp({"choices": [{"message": {"content": valid_obj}}]})

        res = ai_agent.generate_questions_with_ai(
            skill="Node",
            count=1,
            overrides={
                "ai_provider": "custom",
                "ai_custom_base_url": "http://localhost:11434/v1",
                "ai_key_custom": "ollama",
                "ai_custom_model": "qwen2.5:3b",
            },
            http_post=fake_retry_bad_json,
        )
        self.assertEqual(calls, 2)
        self.assertEqual(seen_formats, [{"type": "json_object"}, {"type": "json_object"}])
        self.assertEqual(len(res["items"]), 1)

    def test_skill_check_endpoint_and_canonical_resolution(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_replenish = backend_app.AUTO_REPLENISH_AI
            backend_app.DB_PATH = Path(tmp) / "skill_check.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.AUTO_REPLENISH_AI = False
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD, "portal": "admin"})
                    headers = {"Authorization": f"Bearer {login.json()['token']}"}
                    client.put("/api/admin/settings", headers=headers, json={"questionsPerSitting": 1})
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=headers,
                        json={
                            "skill": "node.js",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": "Which engine executes Node.js JavaScript?",
                                    "options": [{"id": "a", "label": "V8"}, {"id": "b", "label": "SpiderMonkey"}],
                                    "answer": "a",
                                }
                            ],
                        },
                    )
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=headers,
                        json={
                            "skill": "SQL",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": "Which command reads rows in SQL?",
                                    "options": [{"id": "a", "label": "SELECT"}, {"id": "b", "label": "INSERT"}],
                                    "answer": "a",
                                }
                            ],
                        },
                    )

                    exact = client.get("/api/skills/check", params={"q": "sql"}).json()
                    self.assertTrue(exact["exists"])
                    self.assertTrue(exact["hasReadyQuestions"])
                    self.assertEqual(exact["exactMatch"]["skill"], "SQL")

                    alias = client.get("/api/skills/check", params={"q": "node"}).json()
                    self.assertFalse(alias["exists"])
                    self.assertEqual(alias["suggestions"][0]["skill"], "node.js")

                    typo = client.get("/api/skills/check", params={"q": "sqll"}).json()
                    self.assertFalse(typo["exists"])
                    self.assertEqual(typo["suggestions"][0]["skill"], "SQL")

                    # Canonical separator-collapsed variant ("Node JS") resolves to existing "node.js" cleanly
                    prep = client.post("/api/skills/prepare", json={"skill": "Node JS", "needed": 1}).json()
                    self.assertEqual(prep["status"], "ready")
                    self.assertEqual(prep["skill"], "node.js")
            finally:
                backend_app.AUTO_REPLENISH_AI = old_replenish
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force


    def test_real_sitting_opens_in_the_browser_after_approved_id(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_desktop = backend_app.REQUIRE_DESKTOP
            old_id = backend_app.REQUIRE_ID_CHECK
            old_analyze = backend_app.id_proof.analyze_id_proof
            backend_app.DB_PATH = Path(tmp) / "gates.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.REQUIRE_DESKTOP = False
            backend_app.REQUIRE_ID_CHECK = True
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD, "portal": "admin"})
                    headers = {"Authorization": f"Bearer {login.json()['token']}"}
                    client.put("/api/admin/settings", headers=headers, json={"questionsPerSitting": 1})
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=headers,
                        json={
                            "skill": "Gates",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": "Gate question?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                },
                                {
                                    "kind": "choice",
                                    "prompt": "Second gate question?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                },
                            ],
                        },
                    )
                    blocked = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Browser User",
                            "profileId": "hiring",
                            "skill": "Gates",
                            "examTitle": "Gate",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(blocked.status_code, 403)
                    self.assertIn("PAN or Aadhaar", blocked.json()["detail"])

                    practice = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Practice User",
                            "profileId": "practice",
                            "skill": "Gates",
                            "examTitle": "Practice",
                            "durationMs": 600_000,
                        },
                    )
                    self.assertEqual(practice.status_code, 200)

                    shot = "data:image/jpeg;base64,/9j/4AAQSkZJRg=="
                    backend_app.id_proof.analyze_id_proof = lambda _shot, _overrides=None: {
                        "ok": False,
                        "documentType": "other",
                        "message": "This does not look like a PAN or Aadhaar card. Upload a clear photo of the card.",
                    }
                    rejected = client.post(
                        "/api/id-checks",
                        json={"candidateName": "Browser User", "idShot": shot},
                    )
                    self.assertEqual(rejected.status_code, 200)
                    self.assertEqual(rejected.json()["status"], "rejected")
                    blocked_rejected = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Browser User",
                            "profileId": "hiring",
                            "skill": "Gates",
                            "examTitle": "Gate",
                            "durationMs": 1_200_000,
                            "idCheckId": rejected.json()["id"],
                        },
                    )
                    self.assertEqual(blocked_rejected.status_code, 403)

                    backend_app.id_proof.analyze_id_proof = lambda _shot, _overrides=None: {
                        "ok": True,
                        "documentType": "pan",
                        "message": "PAN card accepted.",
                    }
                    created_id = client.post(
                        "/api/id-checks",
                        json={"candidateName": "Browser User", "idShot": shot},
                    )
                    self.assertEqual(created_id.status_code, 200)
                    self.assertEqual(created_id.json()["status"], "approved")
                    check_id = created_id.json()["id"]
                    opened = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Browser User",
                            "profileId": "hiring",
                            "skill": "Gates",
                            "examTitle": "Gate",
                            "durationMs": 1_200_000,
                            "idCheckId": check_id,
                        },
                    )
                    self.assertEqual(opened.status_code, 200)

                    backend_app.REQUIRE_DESKTOP = True
                    desktop_blocked = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Browser User",
                            "profileId": "hiring",
                            "skill": "Gates",
                            "examTitle": "Gate",
                            "durationMs": 1_200_000,
                            "idCheckId": check_id,
                        },
                    )
                    self.assertEqual(desktop_blocked.status_code, 403)
                    self.assertIn("Windows app", desktop_blocked.json()["detail"])
            finally:
                backend_app.id_proof.analyze_id_proof = old_analyze
                backend_app.REQUIRE_DESKTOP = old_desktop
                backend_app.REQUIRE_ID_CHECK = old_id
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_missed_heartbeat_pauses_the_server_clock(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_stale = backend_app.HEARTBEAT_STALE_SEC
            backend_app.DB_PATH = Path(tmp) / "heartbeat.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.HEARTBEAT_STALE_SEC = 1
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD, "portal": "admin"})
                    headers = {"Authorization": f"Bearer {login.json()['token']}"}
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=headers,
                        json={
                            "skill": "Pulse",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": "Pulse question?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                }
                            ],
                        },
                    )
                    created = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Pulse User",
                            "profileId": "practice",
                            "skill": "Pulse",
                            "examTitle": "Pulse",
                            "durationMs": 600_000,
                        },
                    )
                    self.assertEqual(created.status_code, 200)
                    attempt_id = created.json()["id"]
                    token = created.json()["candidateToken"]
                    conn = backend_app.connect()
                    old = (backend_app.now_utc() - timedelta(seconds=5)).isoformat()
                    conn.execute("UPDATE attempts SET last_heartbeat_at = ? WHERE id = ?", (old, attempt_id))
                    conn.commit()
                    conn.close()
                    seen = client.get(f"/api/attempts/{attempt_id}", headers={"X-Candidate-Token": token})
                    self.assertEqual(seen.status_code, 200)
                    self.assertTrue(seen.json()["pausedByHeartbeat"])
                    blocked = client.put(
                        f"/api/attempts/{attempt_id}/answers",
                        headers={"X-Candidate-Token": token},
                        json={"answers": {}},
                    )
                    self.assertEqual(blocked.status_code, 409)
                    resumed = client.post(f"/api/attempts/{attempt_id}/heartbeat", headers={"X-Candidate-Token": token})
                    self.assertEqual(resumed.status_code, 200)
                    self.assertFalse(resumed.json()["pausedByHeartbeat"])
            finally:
                backend_app.HEARTBEAT_STALE_SEC = old_stale
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force


class SecurityHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        backend_app._login_attempts.clear()
        backend_app.RATE_LIMITER._hits.clear()

    def test_signed_invite_verify_tamper_revoke_prepare_and_practice_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_req_inv = backend_app.REQUIRE_INVITE
            old_req_id = backend_app.REQUIRE_ID_CHECK
            old_rep = backend_app.AUTO_REPLENISH_AI
            backend_app.DB_PATH = Path(tmp) / "sec_inv.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.REQUIRE_INVITE = True
            backend_app.REQUIRE_ID_CHECK = False
            backend_app.AUTO_REPLENISH_AI = False
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD, "portal": "admin"})
                    admin_hdr = {"Authorization": f"Bearer {login.json()['token']}"}
                    client.put("/api/admin/settings", headers=admin_hdr, json={"questionsPerSitting": 1})
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=admin_hdr,
                        json={
                            "skill": "Security",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": "Signed link check?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                }
                            ],
                        },
                    )
                    inv1 = client.post(
                        "/api/admin/invites",
                        headers=admin_hdr,
                        json={"profileId": "hiring", "skill": "Security", "maxUses": 1, "expiresHours": 24},
                    )
                    self.assertEqual(inv1.status_code, 200)
                    data1 = inv1.json()
                    self.assertTrue(data1["code"].startswith("PA-"))
                    self.assertGreaterEqual(len(data1["code"]), 14)
                    self.assertTrue(data1["inviteToken"].startswith("INV1."))

                    verified = client.post("/api/invites/verify", json={"code": data1["inviteToken"]})
                    self.assertEqual(verified.status_code, 200)
                    self.assertEqual(verified.json()["code"], data1["code"])
                    self.assertEqual(verified.headers.get("x-frame-options"), "DENY")
                    self.assertEqual(verified.headers.get("referrer-policy"), "no-referrer")

                    tampered = data1["inviteToken"][:-1] + ("A" if data1["inviteToken"][-1] != "A" else "B")
                    self.assertEqual(client.post("/api/invites/verify", json={"code": tampered}).status_code, 403)

                    blocked_prep = client.post("/api/skills/prepare", json={"skill": "Security", "needed": 1})
                    self.assertEqual(blocked_prep.status_code, 403)
                    ok_prep = client.post(
                        "/api/skills/prepare",
                        json={"skill": "Security", "needed": 1, "inviteCode": data1["inviteToken"]},
                    )
                    self.assertEqual(ok_prep.status_code, 200)

                    practice_blocked = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Bypass Try",
                            "profileId": "practice",
                            "examTitle": "Security",
                            "durationMs": 600_000,
                            "inviteCode": data1["inviteToken"],
                        },
                    )
                    self.assertEqual(practice_blocked.status_code, 403)

                    started = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Honest Candidate",
                            "profileId": "hiring",
                            "examTitle": "Security",
                            "durationMs": 1_200_000,
                            "inviteCode": data1["inviteToken"],
                        },
                    )
                    self.assertEqual(started.status_code, 200)

                    reused = client.post("/api/invites/verify", json={"code": data1["inviteToken"]})
                    self.assertEqual(reused.status_code, 409)

                    inv2 = client.post(
                        "/api/admin/invites",
                        headers=admin_hdr,
                        json={"profileId": "hiring", "skill": "Security", "maxUses": 1, "expiresHours": 24},
                    ).json()
                    rev = client.post(f"/api/admin/invites/{inv2['code']}/revoke", headers=admin_hdr)
                    self.assertEqual(rev.status_code, 200)
                    self.assertTrue(rev.json()["revoked"])
                    self.assertEqual(client.post("/api/invites/verify", json={"code": inv2["inviteToken"]}).status_code, 410)
            finally:
                backend_app.AUTO_REPLENISH_AI = old_rep
                backend_app.REQUIRE_INVITE = old_req_inv
                backend_app.REQUIRE_ID_CHECK = old_req_id
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_invite_rate_limiter_blocks_brute_force_per_forwarded_ip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            backend_app.DB_PATH = Path(tmp) / "sec_rate.sqlite"
            backend_app.FORCE_SQLITE = True
            try:
                backend_app.init_db()
                async def loopback_app(scope, receive, send):  # type: ignore[no-untyped-def]
                    if scope.get("type") == "http":
                        scope = {**scope, "client": ("127.0.0.1", 50000)}
                    await backend_app.app(scope, receive, send)

                with TestClient(loopback_app) as client:  # type: ignore[arg-type]
                    for i in range(20):
                        res = client.post(
                            "/api/invites/verify",
                            json={"code": f"PA-0000-{i:04X}"},
                            headers={"X-Real-IP": "203.0.113.55"},
                        )
                        self.assertEqual(res.status_code, 404)
                    throttled = client.post(
                        "/api/invites/verify",
                        json={"code": "PA-0000-FFFF"},
                        headers={"X-Real-IP": "203.0.113.55"},
                    )
                    self.assertEqual(throttled.status_code, 429)
                    other_ip = client.post(
                        "/api/invites/verify",
                        json={"code": "PA-0000-FFFF"},
                        headers={"X-Real-IP": "203.0.113.56"},
                    )
                    self.assertEqual(other_ip.status_code, 404)

                # Untrusted direct internet peer cannot spoof X-Real-IP
                with TestClient(backend_app.app) as raw_client:
                    for i in range(20):
                        raw_client.post(
                            "/api/invites/verify",
                            json={"code": f"PA-9999-{i:04X}"},
                            headers={"X-Real-IP": f"198.51.100.{i + 1}"},
                        )
                    spoofed_limit = raw_client.post(
                        "/api/invites/verify",
                        json={"code": "PA-9999-FFFF"},
                        headers={"X-Real-IP": "198.51.100.250"},
                    )
                    self.assertEqual(spoofed_limit.status_code, 429)
            finally:
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_token_guards_and_strict_onboarding_prevent_skipping_and_replay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_req_id = backend_app.REQUIRE_ID_CHECK
            old_strict_onb = backend_app.STRICT_ONBOARDING
            old_rep = backend_app.AUTO_REPLENISH_AI
            old_analyze = backend_app.id_proof.analyze_id_proof
            backend_app.DB_PATH = Path(tmp) / "sec_onb.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.REQUIRE_ID_CHECK = True
            backend_app.STRICT_ONBOARDING = True
            backend_app.AUTO_REPLENISH_AI = False
            backend_app.id_proof.analyze_id_proof = lambda _shot, _overrides=None: {
                "ok": True,
                "documentType": "pan",
                "message": "PAN card accepted.",
            }
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD, "portal": "admin"})
                    admin_hdr = {"Authorization": f"Bearer {login.json()['token']}"}
                    client.put("/api/admin/settings", headers=admin_hdr, json={"questionsPerSitting": 1})
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=admin_hdr,
                        json={
                            "skill": "Onboarding",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": "Gate q1?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                },
                                {
                                    "kind": "choice",
                                    "prompt": "Gate q2?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                },
                            ],
                        },
                    )
                    id_res = client.post(
                        "/api/id-checks",
                        json={"candidateName": "Alice Gate", "idShot": "data:image/jpeg;base64,/9j/4AAQSkZJRg=="},
                    )
                    self.assertEqual(id_res.status_code, 200)
                    check_id = id_res.json()["id"]
                    check_tok = id_res.json()["checkToken"]

                    self.assertEqual(client.get(f"/api/id-checks/{check_id}").status_code, 401)
                    self.assertEqual(
                        client.get(f"/api/id-checks/{check_id}", headers={"X-Check-Token": check_tok}).status_code,
                        200,
                    )

                    room_res = client.post("/api/room-sessions").json()
                    room_id = room_res["id"]
                    room_tok = room_res["token"]
                    self.assertEqual(client.get(f"/api/room-sessions/{room_id}").status_code, 401)
                    self.assertEqual(
                        client.get(f"/api/room-sessions/{room_id}", headers={"X-Room-Token": room_tok}).status_code,
                        200,
                    )

                    skipped = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Alice Gate",
                            "profileId": "hiring",
                            "skill": "Onboarding",
                            "examTitle": "Gate",
                            "durationMs": 1_200_000,
                            "idCheckId": check_id,
                            "roomSessionId": room_id,
                        },
                    )
                    self.assertEqual(skipped.status_code, 403)

                    unmatched = client.post(
                        "/api/onboarding/attest",
                        json={
                            "candidateName": "Alice Gate",
                            "profileId": "hiring",
                            "idCheckId": check_id,
                            "checkToken": check_tok,
                            "roomSessionId": room_id,
                            "roomToken": room_tok,
                            "faceMatched": False,
                        },
                    )
                    self.assertEqual(unmatched.status_code, 403)

                    attested = client.post(
                        "/api/onboarding/attest",
                        json={
                            "candidateName": "Alice Gate",
                            "profileId": "hiring",
                            "idCheckId": check_id,
                            "checkToken": check_tok,
                            "roomSessionId": room_id,
                            "roomToken": room_tok,
                            "faceMatched": True,
                        },
                    )
                    self.assertEqual(attested.status_code, 200)
                    onb_tok = attested.json()["onboardingToken"]

                    created = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Alice Gate",
                            "profileId": "hiring",
                            "skill": "Onboarding",
                            "examTitle": "Gate",
                            "durationMs": 1_200_000,
                            "idCheckId": check_id,
                            "roomSessionId": room_id,
                            "onboardingToken": onb_tok,
                        },
                    )
                    self.assertEqual(created.status_code, 200)
                    self.assertEqual(created.json()["idCheckId"], check_id)

                    lookup = client.get(f"/api/staff/id-checks?q={check_id}", headers=admin_hdr)
                    self.assertEqual(lookup.status_code, 200)
                    self.assertEqual(len(lookup.json()), 1)
                    self.assertEqual(lookup.json()[0]["candidateName"], "Alice Gate")
                    self.assertEqual(lookup.json()[0]["attemptId"], created.json()["id"])

                    # Mismatched idCheckId with stolen ONB1 token returns 403
                    id_res2 = client.post(
                        "/api/id-checks",
                        json={"candidateName": "Alice Gate", "idShot": "data:image/jpeg;base64,/9j/4AAQSkZJRg=="},
                    ).json()
                    mismatched_onb = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Alice Gate",
                            "profileId": "hiring",
                            "skill": "Onboarding",
                            "examTitle": "Gate",
                            "durationMs": 1_200_000,
                            "idCheckId": id_res2["id"],
                            "onboardingToken": onb_tok,
                        },
                    )
                    self.assertEqual(mismatched_onb.status_code, 403)

                    # Reusing the same idCheckId fails with 409
                    reused_id = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Alice Gate",
                            "profileId": "hiring",
                            "skill": "Onboarding",
                            "examTitle": "Gate",
                            "durationMs": 1_200_000,
                            "idCheckId": check_id,
                            "onboardingToken": onb_tok,
                        },
                    )
                    self.assertEqual(reused_id.status_code, 409)

                    # Replaying a single-use ONB1 nonce twice fails with 409
                    backend_app.REQUIRE_ID_CHECK = False
                    onb_no_id = client.post(
                        "/api/onboarding/attest",
                        json={"candidateName": "Nonce User", "profileId": "hiring", "faceMatched": True},
                    ).json()["onboardingToken"]
                    first_use = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Nonce User",
                            "profileId": "hiring",
                            "skill": "Onboarding",
                            "examTitle": "Gate",
                            "durationMs": 1_200_000,
                            "onboardingToken": onb_no_id,
                        },
                    )
                    self.assertEqual(first_use.status_code, 200)
                    replay_onb = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Nonce User",
                            "profileId": "hiring",
                            "skill": "Onboarding",
                            "examTitle": "Gate",
                            "durationMs": 1_200_000,
                            "onboardingToken": onb_no_id,
                        },
                    )
                    self.assertEqual(replay_onb.status_code, 409)
            finally:
                backend_app.AUTO_REPLENISH_AI = old_rep
                backend_app.id_proof.analyze_id_proof = old_analyze
                backend_app.REQUIRE_ID_CHECK = old_req_id
                backend_app.STRICT_ONBOARDING = old_strict_onb
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_desktop_hmac_attestation_and_user_agent_binding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_req_desk = backend_app.REQUIRE_DESKTOP
            old_req_id = backend_app.REQUIRE_ID_CHECK
            old_secret = backend_app.DESKTOP_HMAC_SECRET
            old_rep = backend_app.AUTO_REPLENISH_AI
            backend_app.DB_PATH = Path(tmp) / "sec_hmac.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.REQUIRE_DESKTOP = True
            backend_app.REQUIRE_ID_CHECK = False
            backend_app.DESKTOP_HMAC_SECRET = "desktop-test-hmac-secret"
            backend_app.AUTO_REPLENISH_AI = False
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD, "portal": "admin"})
                    admin_hdr = {"Authorization": f"Bearer {login.json()['token']}"}
                    client.put("/api/admin/settings", headers=admin_hdr, json={"questionsPerSitting": 1})
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=admin_hdr,
                        json={
                            "skill": "Desktop",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": "Signed app?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                }
                            ],
                        },
                    )
                    spoofed = client.post(
                        "/api/attempts",
                        headers={"X-Proctor-Client": "desktop/1.0"},
                        json={
                            "candidateName": "Desktop Cand",
                            "profileId": "hiring",
                            "skill": "Desktop",
                            "examTitle": "Desk",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(spoofed.status_code, 403)

                    ts = str(int(time.time()))
                    client_hdr = "desktop/1.0.0"
                    msg = f"{client_hdr}|{ts}|POST|/api/attempts".encode("utf-8")
                    sig = hmac.new(backend_app.DESKTOP_HMAC_SECRET.encode("utf-8"), msg, hashlib.sha256).hexdigest()
                    created = client.post(
                        "/api/attempts",
                        headers={
                            "X-Proctor-Client": client_hdr,
                            "X-Proctor-Client-Ts": ts,
                            "X-Proctor-Client-Sig": sig,
                            "User-Agent": "ProctorApp/1.0",
                        },
                        json={
                            "candidateName": "Desktop Cand",
                            "profileId": "hiring",
                            "skill": "Desktop",
                            "examTitle": "Desk",
                            "durationMs": 1_200_000,
                        },
                    )
                    self.assertEqual(created.status_code, 200)
                    attempt_id = created.json()["id"]
                    cand_tok = created.json()["candidateToken"]

                    stolen = client.get(
                        f"/api/attempts/{attempt_id}",
                        headers={"X-Candidate-Token": cand_tok, "User-Agent": "EvilBrowser/99.0"},
                    )
                    self.assertEqual(stolen.status_code, 401)
                    legit = client.get(
                        f"/api/attempts/{attempt_id}",
                        headers={"X-Candidate-Token": cand_tok, "User-Agent": "ProctorApp/1.0"},
                    )
                    self.assertEqual(legit.status_code, 200)
            finally:
                backend_app.AUTO_REPLENISH_AI = old_rep
                backend_app.DESKTOP_HMAC_SECRET = old_secret
                backend_app.REQUIRE_DESKTOP = old_req_desk
                backend_app.REQUIRE_ID_CHECK = old_req_id
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_offline_grace_cap_and_server_strike_auto_pause(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_req_id = backend_app.REQUIRE_ID_CHECK
            old_stale = backend_app.HEARTBEAT_STALE_SEC
            old_grace = backend_app.MAX_OFFLINE_GRACE_MS
            old_rep = backend_app.AUTO_REPLENISH_AI
            backend_app.DB_PATH = Path(tmp) / "sec_grace.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.REQUIRE_ID_CHECK = False
            backend_app.HEARTBEAT_STALE_SEC = 1
            backend_app.MAX_OFFLINE_GRACE_MS = 3_000
            backend_app.AUTO_REPLENISH_AI = False
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.STAFF_PASSWORD, "portal": "admin"})
                    admin_hdr = {"Authorization": f"Bearer {login.json()['token']}"}
                    client.put("/api/admin/settings", headers=admin_hdr, json={"questionsPerSitting": 1})
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=admin_hdr,
                        json={
                            "skill": "Strikes",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": "Strike q?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                }
                            ],
                        },
                    )
                    created = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Strike User",
                            "profileId": "licensure",
                            "skill": "Strikes",
                            "examTitle": "Licensure",
                            "durationMs": 1_800_000,
                        },
                    )
                    self.assertEqual(created.status_code, 200)
                    attempt_id = created.json()["id"]
                    tok = created.json()["candidateToken"]

                    conn = backend_app.connect()
                    old_lost = (backend_app.now_utc() - timedelta(seconds=10)).isoformat()
                    conn.execute(
                        "UPDATE attempts SET heartbeat_lost_at = ? WHERE id = ?",
                        (old_lost, attempt_id),
                    )
                    conn.commit()
                    conn.close()

                    hb = client.post(f"/api/attempts/{attempt_id}/heartbeat", headers={"X-Candidate-Token": tok})
                    self.assertEqual(hb.status_code, 200)
                    self.assertLessEqual(hb.json()["extraMs"], 3_000)

                    for i in range(3):
                        ev = client.post(
                            f"/api/attempts/{attempt_id}/events",
                            headers={"X-Candidate-Token": tok},
                            json={
                                "id": f"flag-{i}",
                                "signal": "left_exam",
                                "level": "flag",
                                "message": "Left exam tab.",
                                "detail": "Candidate switched window.",
                                "at": float(i * 1000),
                                "wall": int(time.time() * 1000) + i,
                            },
                        )
                        self.assertEqual(ev.status_code, 200)
                    self.assertTrue(ev.json()["pausedByProctor"])

                    ans_blocked = client.put(
                        f"/api/attempts/{attempt_id}/answers",
                        headers={"X-Candidate-Token": tok},
                        json={"answers": {}},
                    )
                    self.assertEqual(ans_blocked.status_code, 409)
            finally:
                backend_app.AUTO_REPLENISH_AI = old_rep
                backend_app.MAX_OFFLINE_GRACE_MS = old_grace
                backend_app.HEARTBEAT_STALE_SEC = old_stale
                backend_app.REQUIRE_ID_CHECK = old_req_id
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_list_attempts_lightweight_summary_and_batch_expiry(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_req_id = backend_app.REQUIRE_ID_CHECK
            old_rep = backend_app.AUTO_REPLENISH_AI
            backend_app.DB_PATH = Path(tmp) / "summary_perf.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.REQUIRE_ID_CHECK = False
            backend_app.AUTO_REPLENISH_AI = False
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    admin_tok = client.post(
                        "/api/auth/login",
                        json={"password": backend_app.ADMIN_PASSWORD, "portal": "admin"},
                    ).json()["token"]
                    proctor_tok = client.post(
                        "/api/auth/login",
                        json={"password": backend_app.CONSOLE_PASSWORD, "portal": "proctor"},
                    ).json()["token"]
                    admin_hdr = {"Authorization": f"Bearer {admin_tok}"}
                    proctor_hdr = {"Authorization": f"Bearer {proctor_tok}"}

                    client.put("/api/admin/settings", headers=admin_hdr, json={"questionsPerSitting": 3})
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=admin_hdr,
                        json={
                            "skill": "Scale",
                            "items": [
                                {
                                    "id": "sc-1",
                                    "kind": "choice",
                                    "prompt": "One?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                },
                                {
                                    "id": "sc-2",
                                    "kind": "choice",
                                    "prompt": "Two?",
                                    "options": [{"id": "a", "label": "Right"}, {"id": "b", "label": "Wrong"}],
                                    "answer": "a",
                                },
                                {
                                    "id": "sc-3",
                                    "kind": "written",
                                    "prompt": "Explain scaling.",
                                },
                            ],
                        },
                    )
                    created = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Fast Reader",
                            "profileId": "hiring",
                            "skill": "Scale",
                            "examTitle": "Scale Test",
                            "durationMs": 600_000,
                        },
                    )
                    self.assertEqual(created.status_code, 200)
                    aid = created.json()["id"]
                    ctok = created.json()["candidateToken"]
                    chdr = {"X-Candidate-Token": ctok}

                    # Wrong answer on sc-2 ("b"), right on sc-1 ("a"), text on sc-3
                    client.post(
                        f"/api/attempts/{aid}/submit",
                        headers=chdr,
                        json={"answers": {"sc-1": "a", "sc-2": "b", "sc-3": "Use pooling"}},
                    )

                    # Lightweight summary list avoids giant answerSheet/events arrays while keeping counts accurate
                    listing = client.get("/api/attempts", headers=proctor_hdr)
                    self.assertEqual(listing.status_code, 200)
                    rows = listing.json()
                    self.assertEqual(len(rows), 1)
                    row = rows[0]
                    self.assertEqual(row["correct"], 1)
                    self.assertEqual(row["choiceCount"], 2)
                    self.assertEqual(row["wrongCount"], 1)
                    self.assertEqual(row["writtenCount"], 1)
                    self.assertEqual(row["answeredCount"], 3)
                    self.assertEqual(row["answerSheet"], [])
                    self.assertEqual(row["events"], [])

                    # Detail endpoint still loads full Checked Answer Sheet & events
                    detail = client.get(f"/api/attempts/{aid}", headers=proctor_hdr)
                    self.assertEqual(detail.status_code, 200)
                    self.assertEqual(len(detail.json()["answerSheet"]), 3)

                    # Expired sitting is auto-closed via batch close_expired_in_progress on admin summary
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=admin_hdr,
                        json={
                            "skill": "Scale",
                            "items": [
                                {
                                    "id": "sc-4",
                                    "kind": "choice",
                                    "prompt": "Three?",
                                    "options": [{"id": "a", "label": "Yes"}, {"id": "b", "label": "No"}],
                                    "answer": "a",
                                }
                            ],
                        },
                    )
                    expired_att = client.post(
                        "/api/attempts",
                        json={
                            "candidateName": "Expired User",
                            "profileId": "hiring",
                            "skill": "Scale",
                            "examTitle": "Scale Test",
                            "durationMs": 600_000,
                        },
                    ).json()
                    conn = backend_app.connect()
                    past = (backend_app.now_utc() - timedelta(hours=2)).isoformat()
                    conn.execute("UPDATE attempts SET started_at = ? WHERE id = ?", (past, expired_att["id"]))
                    conn.commit()
                    conn.close()

                    summary = client.get("/api/admin/summary", headers=admin_hdr)
                    self.assertEqual(summary.status_code, 200)
                    self.assertEqual(summary.json()["inProgressSittings"], 0)
                    self.assertEqual(summary.json()["submittedSittings"], 2)
            finally:
                backend_app.AUTO_REPLENISH_AI = old_rep
                backend_app.REQUIRE_ID_CHECK = old_req_id
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_pg_connection_pool_close_idempotent_and_safe(self) -> None:
        class FakeInfo:
            def __init__(self, status: int) -> None:
                self.transaction_status = status

        class FakeRaw:
            def __init__(self, tx_status: int, closed: int = 0) -> None:
                self.info = FakeInfo(tx_status)
                self.closed = closed
                self.rollbacks = 0

            def rollback(self) -> None:
                self.rollbacks += 1

        class FakePool:
            def __init__(self) -> None:
                self.returned: list[tuple[object, bool]] = []

            def putconn(self, conn, close=False) -> None:  # type: ignore[no-untyped-def]
                self.returned.append((conn, bool(close)))

        idle_status = getattr(getattr(backend_app.psycopg2, "extensions", None), "TRANSACTION_STATUS_IDLE", 0)
        pool = FakePool()
        idle_raw = FakeRaw(idle_status)
        wrapped = backend_app.PgConnection(idle_raw, pool=pool)
        wrapped.close()
        wrapped.close()
        self.assertEqual(idle_raw.rollbacks, 0)
        self.assertEqual(len(pool.returned), 1)
        self.assertFalse(pool.returned[0][1])

        in_tx_raw = FakeRaw(idle_status + 2)
        wrapped_tx = backend_app.PgConnection(in_tx_raw, pool=pool)
        wrapped_tx.close()
        if backend_app.psycopg2 is not None:
            self.assertEqual(in_tx_raw.rollbacks, 1)
        self.assertEqual(len(pool.returned), 2)
        self.assertFalse(pool.returned[1][1])

    def test_screen_chunk_streaming_limit_and_lightweight_heartbeat(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            old_req_id = backend_app.REQUIRE_ID_CHECK
            old_rep = backend_app.AUTO_REPLENISH_AI
            old_rec = backend_app.RECORDINGS_DIR
            backend_app.DB_PATH = Path(tmp) / "cohort.sqlite"
            backend_app.FORCE_SQLITE = True
            backend_app.REQUIRE_ID_CHECK = False
            backend_app.AUTO_REPLENISH_AI = False
            backend_app.RECORDINGS_DIR = Path(tmp) / "recordings"
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    admin_hdr = {
                        "Authorization": f"Bearer {client.post('/api/auth/login', json={'password': backend_app.ADMIN_PASSWORD, 'portal': 'admin'}).json()['token']}"
                    }
                    proctor_hdr = {
                        "Authorization": f"Bearer {client.post('/api/auth/login', json={'password': backend_app.CONSOLE_PASSWORD, 'portal': 'proctor'}).json()['token']}"
                    }
                    client.put("/api/admin/settings", headers=admin_hdr, json={"questionsPerSitting": 1})
                    client.post(
                        "/api/admin/questions/bulk",
                        headers=admin_hdr,
                        json={
                            "skill": "Cohort",
                            "items": [
                                {
                                    "kind": "choice",
                                    "prompt": f"Q{i}?",
                                    "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
                                    "answer": "a",
                                }
                                for i in range(1, 3)
                            ],
                        },
                    )
                    a1 = client.post(
                        "/api/attempts",
                        json={"candidateName": "User One", "profileId": "hiring", "skill": "Cohort", "examTitle": "Cohort", "durationMs": 600_000},
                    ).json()
                    a2 = client.post(
                        "/api/attempts",
                        json={"candidateName": "User Two", "profileId": "hiring", "skill": "Cohort", "examTitle": "Cohort", "durationMs": 600_000},
                    ).json()

                    # Heartbeat remains lightweight (no events scan/payload) after an event is recorded
                    client.post(
                        f"/api/attempts/{a1['id']}/events",
                        headers={"X-Candidate-Token": a1["candidateToken"]},
                        json={
                            "id": "ev-hb-1",
                            "signal": "look_away",
                            "level": "nudge",
                            "message": "Look at screen",
                            "detail": "Looked sideways",
                            "at": 1000,
                            "wall": int(time.time() * 1000),
                        },
                    )
                    hb = client.post(
                        f"/api/attempts/{a1['id']}/heartbeat",
                        headers={"X-Candidate-Token": a1["candidateToken"]},
                    )
                    self.assertEqual(hb.status_code, 200)
                    self.assertEqual(hb.json()["events"], [])
                    self.assertGreater(hb.json()["remainingMs"], 0)

                    # Threadpool binary upload & FileResponse streaming work cleanly
                    fake_webm = b"\x1a\x45\xdf\xa3mock-webm-bytes"
                    up = client.post(
                        f"/api/attempts/{a1['id']}/screen",
                        headers={"X-Candidate-Token": a1["candidateToken"], "Content-Type": "application/octet-stream"},
                        content=fake_webm,
                    )
                    self.assertEqual(up.status_code, 200)
                    self.assertEqual(up.json()["seq"], 1)
                    dl = client.get(f"/api/attempts/{a1['id']}/screen/1", headers=proctor_hdr)
                    self.assertEqual(dl.status_code, 200)
                    self.assertEqual(dl.content, fake_webm)

                    # Bounded list_attempts?limit=1 works accurately
                    limited = client.get("/api/attempts?limit=1", headers=proctor_hdr)
                    self.assertEqual(limited.status_code, 200)
                    self.assertEqual(len(limited.json()), 1)
                    self.assertEqual(limited.json()[0]["id"], a2["id"])
            finally:
                backend_app.RECORDINGS_DIR = old_rec
                backend_app.AUTO_REPLENISH_AI = old_rep
                backend_app.REQUIRE_ID_CHECK = old_req_id
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force

    def test_id_proof_fast_ocr_skips_rotations_when_text_is_clear(self) -> None:
        from PIL import Image

        calls: list[tuple[int, int]] = []
        old_ocr_once = backend_app.id_proof._ocr_once
        try:
            def fake_ocr_pan(img: Image.Image) -> str:
                calls.append(img.size)
                return "INCOME TAX DEPARTMENT ABCDE1234F"

            backend_app.id_proof._ocr_once = fake_ocr_pan
            res = backend_app.id_proof.classify_with_ocr(Image.new("RGB", (900, 600), "white"))
            self.assertIsNotNone(res)
            assert res is not None
            self.assertTrue(res["ok"])
            self.assertEqual(res["documentType"], "pan")
            # Approved on the very first upright pass without running 4 extra variants
            self.assertEqual(len(calls), 1)

            calls.clear()
            def fake_ocr_non_id(img: Image.Image) -> str:
                calls.append(img.size)
                return "This is clearly an upright software agreement with plenty of readable words."

            backend_app.id_proof._ocr_once = fake_ocr_non_id
            res2 = backend_app.id_proof.classify_with_ocr(Image.new("RGB", (900, 600), "white"))
            self.assertIsNotNone(res2)
            assert res2 is not None
            self.assertFalse(res2["ok"])
            # Stops after upright + autocontrast instead of spinning 3 extra rotations
            self.assertEqual(len(calls), 2)
        finally:
            backend_app.id_proof._ocr_once = old_ocr_once

    def test_id_proof_reports_ocr_unavailable_instead_of_false_card_rejection(self) -> None:
        import base64
        import io
        from PIL import Image, ImageDraw

        buf = io.BytesIO()
        img = Image.new("RGB", (400, 260), "white")
        draw = ImageDraw.Draw(img)
        for y in range(20, 240, 25):
            draw.line((20, y, 380, y), fill="black", width=3)
        img.save(buf, format="PNG")
        shot = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

        old_engine = backend_app.id_proof._OCR_ENGINE
        old_err = backend_app.id_proof._OCR_INIT_ERROR
        old_ocr_once = backend_app.id_proof._ocr_once
        old_vision = backend_app.id_proof._vision_providers
        try:
            backend_app.id_proof._OCR_ENGINE = None
            backend_app.id_proof._OCR_INIT_ERROR = "ImportError: libGL.so.1 missing"
            backend_app.id_proof._ocr_once = lambda _im: ""
            backend_app.id_proof._vision_providers = lambda _ov=None: []
            with self.assertRaises(ValueError) as ctx:
                backend_app.id_proof.analyze_id_proof(shot)
            self.assertIn("unavailable", str(ctx.exception).lower())
        finally:
            backend_app.id_proof._OCR_ENGINE = old_engine
            backend_app.id_proof._OCR_INIT_ERROR = old_err
            backend_app.id_proof._ocr_once = old_ocr_once
            backend_app.id_proof._vision_providers = old_vision

    def test_id_proof_supports_both_rapidocr_v3_and_legacy_tuple_outputs(self) -> None:
        from types import SimpleNamespace

        v3_out = SimpleNamespace(txts=("Government of India", "9791 8719 9558"))
        self.assertEqual(
            backend_app.id_proof._extract_ocr_lines(v3_out),
            ["Government of India", "9791 8719 9558"],
        )
        self.assertEqual(backend_app.id_proof._extract_ocr_lines(SimpleNamespace(txts=None)), [])

        legacy_out = ([[None, "INCOME TAX DEPARTMENT", 0.99], [None, "ABCDE1234F", 0.98]], [0.1, 0.2])
        self.assertEqual(
            backend_app.id_proof._extract_ocr_lines(legacy_out),
            ["INCOME TAX DEPARTMENT", "ABCDE1234F"],
        )

    def test_backend_run_launcher_selects_profile_without_renaming(self) -> None:
        import run as backend_run

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tmp_dir = Path(tmp)
            (tmp_dir / ".env").write_text("PROCTOR_PORT=8000\n", encoding="utf-8")
            (tmp_dir / ".env.dev").write_text("PROCTOR_PORT=8009\nPROCTOR_HOST=0.0.0.0\n", encoding="utf-8")

            local_env = backend_run.load_mode_env("local", tmp_dir)
            self.assertNotIn("PROCTOR_ENV", local_env)
            self.assertEqual(local_env["PROCTOR_PORT"], "8000")

            dev_env = backend_run.load_mode_env("dev", tmp_dir)
            self.assertEqual(dev_env["PROCTOR_ENV"], "dev")
            self.assertEqual(dev_env["PROCTOR_PORT"], "8009")

            # prod falls back seamlessly to .env.dev when .env.prod does not exist
            prod_env = backend_run.load_mode_env("prod", tmp_dir)
            self.assertEqual(prod_env["PROCTOR_ENV"], "dev")
            self.assertEqual(prod_env["PROCTOR_PORT"], "8009")

    def test_bulk_invite_generation_up_to_500_links(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            old_db = backend_app.DB_PATH
            old_force = backend_app.FORCE_SQLITE
            backend_app.DB_PATH = Path(tmp) / "bulk-invites.sqlite"
            backend_app.FORCE_SQLITE = True
            try:
                backend_app.init_db()
                with TestClient(backend_app.app) as client:
                    login = client.post("/api/auth/login", json={"password": backend_app.ADMIN_PASSWORD, "portal": "admin"})
                    self.assertEqual(login.status_code, 200)
                    hdr = {"Authorization": f"Bearer {login.json()['token']}"}

                    # 1. Roster-style items with per-row overrides
                    roster_res = client.post(
                        "/api/admin/invites/bulk",
                        headers=hdr,
                        json={
                            "profileId": "hiring",
                            "skill": "Python",
                            "questionCount": 30,
                            "maxUses": 1,
                            "expiresHours": 48,
                            "items": [
                                {"candidateName": "Asha Rao"},
                                {"candidateName": "Vikram Sen", "skill": "SQL", "questionCount": 25},
                            ],
                        },
                    )
                    self.assertEqual(roster_res.status_code, 200)
                    roster = roster_res.json()
                    self.assertEqual(roster["created"], 2)
                    self.assertEqual(len(roster["invites"]), 2)
                    first, second = roster["invites"]
                    self.assertEqual(first["candidateName"], "Asha Rao")
                    self.assertEqual(first["skill"], "Python")
                    self.assertEqual(first["questionCount"], 30)
                    self.assertIn("INV1.", first["inviteToken"])
                    self.assertIn("?invite=", first["inviteUrl"])
                    self.assertEqual(second["skill"], "SQL")
                    self.assertEqual(second["questionCount"], 25)

                    # Verify signed token is accepted cleanly by /api/invites/verify
                    verified = client.post("/api/invites/verify", json={"code": first["inviteToken"]})
                    self.assertEqual(verified.status_code, 200)
                    self.assertEqual(verified.json()["code"], first["code"])
                    self.assertEqual(verified.json()["candidateName"], "Asha Rao")

                    # 2. High-volume count batch (250 signed links in 1 atomic DB transaction)
                    batch_res = client.post(
                        "/api/admin/invites/bulk",
                        headers=hdr,
                        json={
                            "count": 250,
                            "prefix": "CampusDrive",
                            "profileId": "hiring",
                            "skill": "Java",
                            "questionCount": 30,
                            "expiresHours": 72,
                        },
                    )
                    self.assertEqual(batch_res.status_code, 200)
                    batch = batch_res.json()
                    self.assertEqual(batch["created"], 250)
                    codes = {item["code"] for item in batch["invites"]}
                    self.assertEqual(len(codes), 250)
                    self.assertEqual(batch["invites"][0]["candidateName"], "CampusDrive #1")
                    self.assertEqual(batch["invites"][249]["candidateName"], "CampusDrive #250")

                    # 3. Validation guards
                    bad = client.post("/api/admin/invites/bulk", headers=hdr, json={"profileId": "hiring"})
                    self.assertEqual(bad.status_code, 400)
                    too_many = client.post("/api/admin/invites/bulk", headers=hdr, json={"count": 501, "profileId": "hiring"})
                    self.assertEqual(too_many.status_code, 422)
            finally:
                backend_app.DB_PATH = old_db
                backend_app.FORCE_SQLITE = old_force


if __name__ == "__main__":
    unittest.main()
