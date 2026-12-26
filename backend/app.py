"""Session record for Proctor Assessment. The camera stays in the browser.
This service is the record of the sitting: who sat, what they answered, and
which integrity events the exam raised. The deadline is this server's clock."""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import os
import random
import re
import secrets
import sqlite3
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Condition, Lock, Thread

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

import ai_agent
import id_proof

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover - optional fallback if cryptography is absent
    Fernet = None  # type: ignore[assignment]
    InvalidToken = Exception  # type: ignore[assignment]

try:
    import psycopg2
    import psycopg2.extras
except ImportError:  # pragma: no cover - optional fallback for SQLite-only setups
    psycopg2 = None  # type: ignore[assignment]


def load_env_files() -> None:
    """Loads backend/.env.<PROCTOR_ENV> (if active) and backend/.env without overriding existing vars."""
    env_mode = os.environ.get("PROCTOR_ENV", "").strip()
    names = [f".env.{env_mode}", ".env"] if env_mode else [".env"]
    for name in names:
        env_file = Path(__file__).with_name(name)
        if not env_file.is_file():
            continue
        for raw_line in env_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, value)


def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


def env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


load_env_files()

_raw_db = os.environ.get("PROCTOR_DB_PATH", "proctor.sqlite").strip() or "proctor.sqlite"
_db_candidate = Path(_raw_db)
DB_PATH = _db_candidate if _db_candidate.is_absolute() else Path(__file__).with_name(_raw_db)
KEY_PATH = Path(__file__).with_name(".snapshot.key")

DB_HOST = os.environ.get("DB_HOST", "").strip()
DB_PORT = env_int("DB_PORT", 5432)
DB_NAME = os.environ.get("DB_NAME", "").strip()
DB_USER = os.environ.get("DB_USER", "").strip()
DB_PASSWORD = os.environ.get("DB_PASSWORD", "")
DB_SCHEMA = re.sub(r"[^a-zA-Z0-9_]", "", os.environ.get("DB_SCHEMA", "assessment").strip()) or "assessment"
FORCE_SQLITE = env_bool("PROCTOR_FORCE_SQLITE", False)

PROFILES = {"practice", "hiring", "senior", "licensure"}
PROFILE_DURATION_MS = {
    "practice": 10 * 60 * 1000,
    "hiring": 20 * 60 * 1000,
    "senior": 45 * 60 * 1000,
    "licensure": 30 * 60 * 1000,
}
FLAG_LEVELS = {"flag", "live"}
SNAPSHOT_DAYS = env_int("PROCTOR_SNAPSHOT_DAYS", 30)
MAX_SHOT_BYTES = env_int("PROCTOR_MAX_SHOT_BYTES", 180_000)
STAFF_PASSWORD = os.environ.get("PROCTOR_STAFF_PASSWORD", "centre-staff")
ADMIN_PASSWORD = os.environ.get("PROCTOR_ADMIN_PASSWORD", "").strip() or STAFF_PASSWORD
CONSOLE_PASSWORD = os.environ.get("PROCTOR_CONSOLE_PASSWORD", "").strip() or STAFF_PASSWORD
REQUIRE_INVITE = env_bool("PROCTOR_REQUIRE_INVITE", False)
REQUIRE_DESKTOP = env_bool("PROCTOR_REQUIRE_DESKTOP", False)
REQUIRE_ID_CHECK = env_bool("PROCTOR_REQUIRE_ID_CHECK", True)
HEARTBEAT_STALE_SEC = max(8, env_int("PROCTOR_HEARTBEAT_STALE_SEC", 15))
MAX_CLIP_BYTES = env_int("PROCTOR_MAX_CLIP_BYTES", 8_000_000)
RECORDINGS_DIR = Path(__file__).with_name("recordings")
SESSION_TTL_HOURS = max(1, env_int("PROCTOR_SESSION_TTL_HOURS", 12))
LOGIN_MAX_ATTEMPTS = max(3, env_int("PROCTOR_LOGIN_MAX_ATTEMPTS", 10))
LOGIN_WINDOW_SEC = max(30, env_int("PROCTOR_LOGIN_WINDOW_SEC", 300))
ENCRYPT_SNAPSHOTS = env_bool("PROCTOR_ENCRYPT_SNAPSHOTS", True)
QUESTIONS_PER_ATTEMPT_DEFAULT = max(0, env_int("PROCTOR_QUESTIONS_PER_ATTEMPT", 30))
AUTO_REPLENISH_AI = env_bool("PROCTOR_AI_AUTO_REPLENISH", True)
SERVER_HOST = os.environ.get("HOST") or os.environ.get("PROCTOR_HOST", "127.0.0.1")
SERVER_PORT = env_int("PORT", env_int("PROCTOR_PORT", 8000))
CORS_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("PROCTOR_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if origin.strip()
]

lock = Lock()
_login_attempts: dict[str, list[float]] = defaultdict(list)
AI_HTTP_POST = None  # Injectable transport for unit tests
_active_ai_threads: list[Thread] = []


def _build_fernet() -> Fernet | None:  # type: ignore[valid-type]
    if not ENCRYPT_SNAPSHOTS or Fernet is None:
        return None
    raw_key = os.environ.get("PROCTOR_STORAGE_ENCRYPTION_KEY", "").strip()
    if raw_key:
        try:
            return Fernet(raw_key.encode("utf-8"))
        except Exception:
            digest = hashlib.sha256(raw_key.encode("utf-8")).digest()
            return Fernet(base64.urlsafe_b64encode(digest))
    if KEY_PATH.is_file():
        saved = KEY_PATH.read_bytes().strip()
        if saved:
            return Fernet(saved)
    generated = Fernet.generate_key()
    KEY_PATH.write_bytes(generated)
    return Fernet(generated)


_CIPHER = _build_fernet()


def encrypt_shot(value: str | None) -> str | None:
    if not value:
        return None
    if _CIPHER is None or value.startswith("enc:"):
        return value
    token = _CIPHER.encrypt(value.encode("utf-8")).decode("ascii")
    return f"enc:{token}"


def decrypt_shot(value: str | None) -> str | None:
    if not value:
        return None
    if not value.startswith("enc:") or _CIPHER is None:
        return value
    try:
        return _CIPHER.decrypt(value[4:].encode("ascii")).decode("utf-8")
    except InvalidToken:
        return None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Proctor Assessment", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return now_utc().isoformat()


def use_postgres() -> bool:
    return bool(DB_HOST and DB_NAME and DB_USER and not FORCE_SQLITE and psycopg2 is not None)


class PgConnection:
    """Thin DB wrapper translating sqlite-style `?` placeholders for PostgreSQL."""

    def __init__(self, raw_conn) -> None:  # type: ignore[no-untyped-def]
        self._raw = raw_conn

    def execute(self, sql: str, params: tuple[object, ...] | list[object] = ()):
        cur = self._raw.cursor()
        translated = sql.replace("?", "%s")
        if params:
            cur.execute(translated, params)
        else:
            cur.execute(translated)
        return cur

    def executemany(self, sql: str, seq_of_params: list[tuple[object, ...]]) -> None:
        if not seq_of_params:
            return
        cur = self._raw.cursor()
        translated = sql.replace("?", "%s")
        psycopg2.extras.execute_batch(cur, translated, seq_of_params, page_size=100)

    def executescript(self, sql: str) -> None:
        cur = self._raw.cursor()
        cur.execute(sql)

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        self._raw.close()


def connect():  # type: ignore[no-untyped-def]
    if use_postgres():
        raw = psycopg2.connect(
            host=DB_HOST,
            port=DB_PORT,
            dbname=DB_NAME,
            user=DB_USER,
            password=DB_PASSWORD,
            options=f"-c search_path={DB_SCHEMA},public",
            cursor_factory=psycopg2.extras.RealDictCursor,
            connect_timeout=8,
        )
        return PgConnection(raw)
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def ensure_column(conn, table: str, column: str, definition: str) -> None:  # type: ignore[no-untyped-def]
    if isinstance(conn, PgConnection):
        rows = conn.execute(
            """
            SELECT column_name AS name
            FROM information_schema.columns
            WHERE table_schema = ? AND table_name = ?
            """,
            (DB_SCHEMA, table),
        ).fetchall()
        have = {row["name"] for row in rows}
        if column not in have:
            conn.execute(f'ALTER TABLE "{table}" ADD COLUMN IF NOT EXISTS "{column}" {definition}')
        return
    have = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in have:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db() -> None:
    with lock:
        conn = connect()
        if isinstance(conn, PgConnection):
            conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{DB_SCHEMA}"')
            conn.execute(f'SET search_path TO "{DB_SCHEMA}", public')
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS attempts (
              id TEXT PRIMARY KEY,
              candidate_name TEXT NOT NULL,
              profile_id TEXT NOT NULL,
              exam_title TEXT NOT NULL,
              duration_ms BIGINT NOT NULL,
              status TEXT NOT NULL,
              started_at TEXT NOT NULL,
              submitted_at TEXT,
              correct INTEGER,
              choice_count INTEGER,
              answers_json TEXT NOT NULL DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS events (
              id TEXT PRIMARY KEY,
              attempt_id TEXT NOT NULL,
              signal TEXT NOT NULL,
              level TEXT NOT NULL,
              message TEXT NOT NULL,
              detail TEXT NOT NULL,
              at_ms REAL NOT NULL,
              wall BIGINT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS questions (
              id TEXT PRIMARY KEY,
              kind TEXT NOT NULL,
              prompt TEXT NOT NULL,
              options_json TEXT NOT NULL,
              answer TEXT,
              position INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
              token TEXT PRIMARY KEY,
              created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS invites (
              code TEXT PRIMARY KEY,
              candidate_name TEXT,
              profile_id TEXT NOT NULL,
              ref_shot TEXT,
              max_uses INTEGER NOT NULL DEFAULT 1,
              used_count INTEGER NOT NULL DEFAULT 0,
              created_at TEXT NOT NULL,
              expires_at TEXT
            );
            CREATE TABLE IF NOT EXISTS audit_logs (
              id TEXT PRIMARY KEY,
              actor TEXT NOT NULL,
              action TEXT NOT NULL,
              target_id TEXT NOT NULL,
              detail TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
              key TEXT PRIMARY KEY,
              value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS id_checks (
              id TEXT PRIMARY KEY,
              candidate_name TEXT NOT NULL,
              invite_code TEXT,
              id_shot TEXT NOT NULL,
              status TEXT NOT NULL,
              created_at TEXT NOT NULL,
              reviewed_at TEXT,
              reviewer TEXT,
              document_type TEXT,
              detect_reason TEXT
            );
            CREATE TABLE IF NOT EXISTS room_sessions (
              id TEXT PRIMARY KEY,
              token TEXT NOT NULL,
              attempt_id TEXT,
              room_shot TEXT,
              updated_at TEXT,
              created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS screen_chunks (
              attempt_id TEXT NOT NULL,
              seq INTEGER NOT NULL,
              path TEXT NOT NULL,
              created_at TEXT NOT NULL,
              PRIMARY KEY (attempt_id, seq)
            );
            CREATE TABLE IF NOT EXISTS ai_jobs (
              id TEXT PRIMARY KEY,
              skill TEXT NOT NULL,
              status TEXT NOT NULL,
              provider TEXT,
              model TEXT,
              requested_count INTEGER NOT NULL DEFAULT 5,
              generated_count INTEGER NOT NULL DEFAULT 0,
              message TEXT NOT NULL DEFAULT '',
              error TEXT,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_events_attempt_wall ON events(attempt_id, wall DESC);
            CREATE INDEX IF NOT EXISTS idx_attempts_started ON attempts(started_at DESC);
            """
        )
        ensure_column(conn, "events", "shot", "TEXT")
        ensure_column(conn, "events", "review", "TEXT")
        ensure_column(conn, "sessions", "role", "TEXT NOT NULL DEFAULT 'staff'")
        ensure_column(conn, "attempts", "candidate_token", "TEXT")
        ensure_column(conn, "attempts", "invite_code", "TEXT")
        ensure_column(conn, "attempts", "question_order_json", "TEXT")
        ensure_column(conn, "attempts", "paused_at", "TEXT")
        ensure_column(conn, "attempts", "extra_ms", "BIGINT NOT NULL DEFAULT 0")
        ensure_column(conn, "attempts", "proctor_message", "TEXT")
        ensure_column(conn, "attempts", "proctor_message_at", "TEXT")
        ensure_column(conn, "attempts", "terminated_reason", "TEXT")
        ensure_column(conn, "attempts", "last_heartbeat_at", "TEXT")
        ensure_column(conn, "attempts", "written_scores_json", "TEXT NOT NULL DEFAULT '{}'")
        ensure_column(conn, "questions", "skill", "TEXT NOT NULL DEFAULT 'General'")
        ensure_column(conn, "questions", "assigned_to", "TEXT")
        ensure_column(conn, "questions", "assigned_attempt_id", "TEXT")
        ensure_column(conn, "questions", "assigned_at", "TEXT")
        ensure_column(conn, "invites", "skill", "TEXT")
        ensure_column(conn, "invites", "question_count", "INTEGER")
        ensure_column(conn, "attempts", "skill", "TEXT")
        ensure_column(conn, "attempts", "heartbeat_lost_at", "TEXT")
        ensure_column(conn, "attempts", "live_face_shot", "TEXT")
        ensure_column(conn, "attempts", "live_room_shot", "TEXT")
        ensure_column(conn, "attempts", "live_screen_shot", "TEXT")
        ensure_column(conn, "attempts", "live_at", "TEXT")
        ensure_column(conn, "attempts", "id_check_id", "TEXT")
        ensure_column(conn, "attempts", "room_session_id", "TEXT")
        ensure_column(conn, "attempts", "room_scan_path", "TEXT")
        ensure_column(conn, "id_checks", "document_type", "TEXT")
        ensure_column(conn, "id_checks", "detect_reason", "TEXT")
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        purge_snapshots(conn)
        purge_recordings(conn)
        purge_expired_sessions(conn)
        conn.commit()
        conn.close()


def purge_snapshots(conn: sqlite3.Connection) -> None:
    cutoff = int((now_utc() - timedelta(days=SNAPSHOT_DAYS)).timestamp() * 1000)
    conn.execute("UPDATE events SET shot = NULL WHERE shot IS NOT NULL AND wall < ?", (cutoff,))
    conn.execute(
        "UPDATE attempts SET live_face_shot = NULL, live_room_shot = NULL, live_screen_shot = NULL WHERE live_at IS NOT NULL AND live_at < ?",
        ((now_utc() - timedelta(days=SNAPSHOT_DAYS)).isoformat(),),
    )


def purge_recordings(conn: sqlite3.Connection) -> None:
    cutoff = (now_utc() - timedelta(days=SNAPSHOT_DAYS)).isoformat()
    rows = conn.execute("SELECT attempt_id, seq, path FROM screen_chunks WHERE created_at < ?", (cutoff,)).fetchall()
    for row in rows:
        path = Path(row["path"])
        if path.is_file():
            path.unlink(missing_ok=True)
    conn.execute("DELETE FROM screen_chunks WHERE created_at < ?", (cutoff,))
    stale = conn.execute(
        "SELECT id, room_scan_path FROM attempts WHERE room_scan_path IS NOT NULL AND started_at < ?",
        (cutoff,),
    ).fetchall()
    for row in stale:
        path = Path(row["room_scan_path"])
        if path.is_file():
            path.unlink(missing_ok=True)
        conn.execute("UPDATE attempts SET room_scan_path = NULL WHERE id = ?", (row["id"],))


def purge_expired_sessions(conn: sqlite3.Connection) -> None:
    cutoff = (now_utc() - timedelta(hours=SESSION_TTL_HOURS)).isoformat()
    conn.execute("DELETE FROM sessions WHERE created_at < ?", (cutoff,))


def record_audit(conn: sqlite3.Connection, actor: str, action: str, target_id: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO audit_logs (id, actor, action, target_id, detail, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (f"AUD-{uuid.uuid4().hex[:8].upper()}", actor, action, target_id, detail, now_iso()),
    )


def parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def remaining_ms(started: datetime, duration_ms: int, now: datetime, extra_ms: int = 0) -> int:
    deadline = started + timedelta(milliseconds=duration_ms + extra_ms)
    return max(0, int((deadline - now).total_seconds() * 1000))


def deadline_for(row: sqlite3.Row) -> datetime:
    extra = int(row["extra_ms"] or 0) if "extra_ms" in row.keys() else 0
    return parse_time(row["started_at"]) + timedelta(milliseconds=int(row["duration_ms"]) + extra)


def remaining_for_row(row: sqlite3.Row, now: datetime) -> int:
    if row["status"] != "in_progress":
        return 0
    keys = row.keys()
    extra = int(row["extra_ms"] or 0) if "extra_ms" in keys else 0
    paused_at = row["paused_at"] if "paused_at" in keys else None
    lost_at = row["heartbeat_lost_at"] if "heartbeat_lost_at" in keys else None
    freeze_at = paused_at or lost_at
    effective_now = parse_time(freeze_at) if freeze_at else now
    return remaining_ms(parse_time(row["started_at"]), int(row["duration_ms"]), effective_now, extra)


def desktop_client(client_header: str | None) -> bool:
    return bool(client_header and client_header.strip().lower().startswith("desktop"))


def require_real_sitting_client(profile_id: str, client_header: str | None) -> None:
    if not REQUIRE_DESKTOP or profile_id == "practice":
        return
    if not desktop_client(client_header):
        raise HTTPException(status_code=403, detail="This sitting must be taken in the Windows app")


def require_approved_id_check(conn: sqlite3.Connection, profile_id: str, id_check_id: str | None) -> None:
    if not REQUIRE_ID_CHECK or profile_id == "practice":
        return
    if not id_check_id:
        raise HTTPException(status_code=403, detail="Upload a PAN or Aadhaar card before this sitting")
    row = conn.execute("SELECT * FROM id_checks WHERE id = ?", (id_check_id,)).fetchone()
    if row is None or row["status"] != "approved":
        raise HTTPException(status_code=403, detail="The centre has not approved this ID check")


def apply_heartbeat_watch(conn: sqlite3.Connection, attempt_id: str) -> None:
    row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None or row["status"] != "in_progress":
        return
    keys = row.keys()
    if "paused_at" in keys and row["paused_at"]:
        return
    last = row["last_heartbeat_at"] if "last_heartbeat_at" in keys and row["last_heartbeat_at"] else row["started_at"]
    age = (now_utc() - parse_time(last)).total_seconds()
    lost = row["heartbeat_lost_at"] if "heartbeat_lost_at" in keys else None
    if age >= HEARTBEAT_STALE_SEC and not lost:
        conn.execute("UPDATE attempts SET heartbeat_lost_at = ? WHERE id = ?", (now_iso(), attempt_id))
        conn.commit()
        return
    if age < HEARTBEAT_STALE_SEC and lost:
        lost_ms = max(0, int((now_utc() - parse_time(lost)).total_seconds() * 1000))
        conn.execute(
            "UPDATE attempts SET heartbeat_lost_at = NULL, extra_ms = COALESCE(extra_ms, 0) + ? WHERE id = ?",
            (lost_ms, attempt_id),
        )
        conn.commit()


def choice_key(conn: sqlite3.Connection, allowed_ids: set[str] | None = None) -> dict[str, str]:
    rows = conn.execute(
        "SELECT id, answer FROM questions WHERE kind = 'choice' AND answer IS NOT NULL AND answer != ''"
    ).fetchall()
    if allowed_ids is not None:
        return {row["id"]: row["answer"] for row in rows if row["id"] in allowed_ids}
    return {row["id"]: row["answer"] for row in rows}


def score_answers(
    conn: sqlite3.Connection,
    answers: dict[str, str],
    question_order_json: str | None = None,
) -> tuple[int, int]:
    allowed_ids: set[str] | None = None
    if question_order_json:
        try:
            items = json.loads(question_order_json)
            allowed_ids = {str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")}
        except Exception:
            allowed_ids = None
    key = choice_key(conn, allowed_ids)
    correct = sum(1 for question_id, expected in key.items() if answers.get(question_id) == expected)
    return correct, len(key)


def normalize_skill(raw: str | None, default: str = "General") -> str:
    clean = " ".join((raw or "").strip().split())
    return clean[:60] if clean else default


def normalize_skill_filter(raw: str | None) -> str | None:
    clean = " ".join((raw or "").strip().split())
    if not clean or clean.lower() == "all":
        return None
    return clean[:60]


SKILL_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("sql", "mysql", "postgresql", "postgres", "psql", "tsql", "plsql"),
    ("python", "py"),
    ("javascript", "js", "ecmascript"),
    ("typescript", "ts"),
    ("node", "nodejs", "node.js"),
    ("react", "reactjs", "react.js"),
    ("express", "expressjs", "express.js"),
    ("next", "nextjs", "next.js"),
    ("vue", "vuejs", "vue.js"),
    ("angular", "angularjs"),
    ("nest", "nestjs", "nest.js"),
    ("mongo", "mongodb"),
    ("docker", "containers"),
    ("kubernetes", "k8s"),
    ("csharp", "c#", "dotnet", ".net"),
    ("cpp", "c++"),
    ("golang", "go"),
    ("aws", "amazon web services"),
    ("gcp", "google cloud"),
)


def _compact_skill(text: str) -> str:
    return re.sub(r"[^a-z0-9+#]", "", text.lower())


def _strip_js_suffix(token: str) -> str:
    return token[:-2] if len(token) > 3 and token.endswith("js") else token


def _alias_group_index(text: str) -> int:
    clean = text.strip().lower()
    squashed = _compact_skill(clean)
    base = _strip_js_suffix(squashed)
    for idx, grp in enumerate(SKILL_ALIAS_GROUPS):
        if any(item == clean or _compact_skill(item) in {squashed, base} for item in grp):
            return idx
    return -1


def _edit_distance(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ch_a in enumerate(a, start=1):
        curr = [i]
        for j, ch_b in enumerate(b, start=1):
            cost = 0 if ch_a == ch_b else 1
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _score_skill_match(query_raw: str, candidate_raw: str) -> int:
    q_lower = query_raw.strip().lower()
    c_lower = candidate_raw.strip().lower()
    if not q_lower or not c_lower or q_lower == c_lower:
        return 0
    q_cmp = _compact_skill(q_lower)
    c_cmp = _compact_skill(c_lower)
    if not q_cmp or not c_cmp:
        return 0
    if q_cmp == c_cmp:
        return 100
    if _strip_js_suffix(q_cmp) == _strip_js_suffix(c_cmp):
        return 92
    q_grp = _alias_group_index(q_lower)
    c_grp = _alias_group_index(c_lower)
    if q_grp != -1 and q_grp == c_grp:
        return 85
    if c_lower.startswith(q_lower) or c_cmp.startswith(q_cmp):
        return 75
    if q_lower.startswith(c_lower) or q_cmp.startswith(c_cmp):
        return 70
    if len(q_cmp) >= 2 and (q_cmp in c_cmp or c_cmp in q_cmp):
        return 60
    max_len = max(len(q_cmp), len(c_cmp))
    if len(q_cmp) >= 3 and max_len >= 3:
        dist = _edit_distance(q_cmp, c_cmp)
        if dist <= (1 if max_len <= 4 else 2):
            return 50 - dist * 8
    return 0


def analyze_skill_in_db(conn, raw_query: str) -> dict[str, object]:  # type: ignore[no-untyped-def]
    query = normalize_skill_filter(raw_query) or ""
    rows = conn.execute(
        """
        SELECT MIN(skill) AS skill,
               COUNT(*) AS total_count,
               SUM(CASE WHEN assigned_to IS NULL THEN 1 ELSE 0 END) AS available_count
        FROM questions
        GROUP BY LOWER(skill)
        ORDER BY MIN(skill)
        """
    ).fetchall()
    catalog = [
        {
            "skill": str(r["skill"] or "General"),
            "count": int(r["available_count"] or 0),
            "total": int(r["total_count"] or 0),
        }
        for r in rows
    ]
    if not query:
        return {"query": "", "exists": False, "hasReadyQuestions": False, "exactMatch": None, "suggestions": []}

    q_lower = query.lower()
    q_cmp = _compact_skill(q_lower)
    exact = next((item for item in catalog if str(item["skill"]).strip().lower() == q_lower), None)
    compact_match = None
    if exact is None and q_cmp:
        compact_match = next((item for item in catalog if _compact_skill(str(item["skill"])) == q_cmp), None)

    scored: list[tuple[int, int, str, dict[str, object]]] = []
    for item in catalog:
        s = _score_skill_match(query, str(item["skill"]))
        if s > 0:
            boost = 5 if int(item["count"]) > 0 else 0
            scored.append((s + boost, int(item["count"]), str(item["skill"]), item))
    scored.sort(key=lambda tup: (-tup[0], -tup[1], tup[2].lower()))

    return {
        "query": query,
        "exists": exact is not None,
        "hasReadyQuestions": bool(exact and int(exact["count"]) > 0),
        "exactMatch": exact,
        "canonicalMatch": compact_match,
        "suggestions": [tup[3] for tup in scored[:5]],
    }


def make_question_slug(skill: str, prompt: str, existing_ids: set[str]) -> str:
    base_parts = re.findall(r"[a-z0-9]+", f"{skill} {prompt}".lower())[:4]
    stem = "-".join(base_parts) or "item"
    stem = stem[:32].strip("-") or "item"
    candidate = stem
    seq = 2
    while candidate in existing_ids:
        candidate = f"{stem[:26]}-{seq}"
        seq += 1
    existing_ids.add(candidate)
    return candidate


def require_staff(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Staff sign-in required")
    token = authorization.split(" ", 1)[1].strip()
    conn = connect()
    purge_expired_sessions(conn)
    row = conn.execute("SELECT token, created_at, role FROM sessions WHERE token = ?", (token,)).fetchone()
    conn.commit()
    conn.close()
    if row is None or not hmac.compare_digest(row["token"], token):
        raise HTTPException(status_code=401, detail="Staff sign-in required")
    if now_utc() - parse_time(row["created_at"]) > timedelta(hours=SESSION_TTL_HOURS):
        raise HTTPException(status_code=401, detail="Staff session expired")
    return str(row["role"] or "staff")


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


def require_candidate(row: sqlite3.Row, candidate_token: str | None) -> None:
    expected = row["candidate_token"] if "candidate_token" in row.keys() else None
    if not expected:
        return
    if not candidate_token or not hmac.compare_digest(expected, candidate_token.strip()):
        raise HTTPException(status_code=401, detail="Candidate sitting token required")


def check_login_rate_limit(client_key: str) -> None:
    now = time.monotonic()
    recent = [ts for ts in _login_attempts[client_key] if now - ts < LOGIN_WINDOW_SEC]
    _login_attempts[client_key] = recent
    if len(recent) >= LOGIN_MAX_ATTEMPTS:
        raise HTTPException(status_code=429, detail="Too many sign-in attempts. Wait a few minutes and try again.")
    recent.append(now)


def get_questions_per_sitting(conn) -> int:  # type: ignore[no-untyped-def]
    row = conn.execute("SELECT value FROM settings WHERE key = 'questions_per_sitting'").fetchone()
    if row and row["value"]:
        try:
            return max(0, int(row["value"]))
        except ValueError:
            pass
    return QUESTIONS_PER_ATTEMPT_DEFAULT


def build_question_order(
    conn,  # type: ignore[no-untyped-def]
    attempt_id: str,
    candidate_name: str,
    skill: str | None = None,
    limit_count: int | None = None,
) -> list[dict[str, object]]:
    """Assigns strictly unassigned questions to a sitting so no two students share the same question."""
    skill_filter = normalize_skill_filter(skill)
    if skill_filter:
        total_rows = int(
            conn.execute("SELECT COUNT(*) AS n FROM questions WHERE LOWER(skill) = LOWER(?)", (skill_filter,)).fetchone()["n"]
        )
        rows = conn.execute(
            """
            SELECT id, kind, options_json
            FROM questions
            WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NULL
            ORDER BY position, id
            """,
            (skill_filter,),
        ).fetchall()
    else:
        total_rows = int(conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"])
        rows = conn.execute(
            """
            SELECT id, kind, options_json
            FROM questions
            WHERE assigned_to IS NULL
            ORDER BY position, id
            """
        ).fetchall()

    if total_rows == 0:
        raise HTTPException(
            status_code=400,
            detail=f"No questions found for skill '{skill_filter}'" if skill_filter else "Question bank is empty.",
        )
    if not rows:
        target = f"for skill '{skill_filter}'" if skill_filter else "in the Question Bank"
        raise HTTPException(
            status_code=409,
            detail=f"All questions {target} have already been assigned to other students. Upload new Q&As or reset assignments in #/admin.",
        )

    rng = random.Random(attempt_id)
    shuffled_rows = list(rows)
    rng.shuffle(shuffled_rows)

    effective_limit = limit_count if (limit_count is not None and limit_count > 0) else get_questions_per_sitting(conn)
    pool_limit = effective_limit if effective_limit > 0 else len(shuffled_rows)

    assigned_at = now_iso()
    order: list[dict[str, object]] = []
    for row in shuffled_rows:
        if len(order) >= pool_limit:
            break
        cur = conn.execute(
            """
            UPDATE questions
            SET assigned_to = ?, assigned_attempt_id = ?, assigned_at = ?
            WHERE id = ? AND assigned_to IS NULL
            """,
            (candidate_name, attempt_id, assigned_at, row["id"]),
        )
        if getattr(cur, "rowcount", 1) == 0:
            continue
        opt_ids = [opt["id"] for opt in json.loads(row["options_json"] or "[]")]
        if row["kind"] == "choice":
            rng.shuffle(opt_ids)
        order.append({"id": row["id"], "options": opt_ids})

    if not order:
        raise HTTPException(
            status_code=409,
            detail="No unassigned questions remained while starting your exam. Please try again or contact Admin.",
        )
    return order


class AttemptIn(BaseModel):
    candidateName: str = Field(min_length=1, max_length=80)
    profileId: str = "hiring"
    examTitle: str = Field(min_length=1, max_length=120)
    durationMs: int = Field(gt=0)
    inviteCode: str | None = None
    skill: str | None = None
    idCheckId: str | None = None
    roomSessionId: str | None = None


class AnswersIn(BaseModel):
    answers: dict[str, str]


class LiveIn(BaseModel):
    faceShot: str | None = None
    roomShot: str | None = None
    screenShot: str | None = None


class IdCheckIn(BaseModel):
    candidateName: str = Field(min_length=1, max_length=80)
    inviteCode: str | None = None
    idShot: str


class IdReviewIn(BaseModel):
    status: str


class RoomFrameIn(BaseModel):
    shot: str


class EventIn(BaseModel):
    id: str
    signal: str
    level: str
    message: str
    detail: str
    at: float
    wall: int
    shot: str | None = None


class ReviewIn(BaseModel):
    status: str


class LoginIn(BaseModel):
    password: str
    portal: str | None = None


class QuestionIn(BaseModel):
    id: str = Field(default="", max_length=60)
    kind: str
    skill: str = Field(default="General", max_length=60)
    prompt: str = Field(min_length=1, max_length=800)
    options: list[dict[str, str]] = Field(default_factory=list)
    answer: str | None = None
    position: int = 0


class BulkQuestionItem(BaseModel):
    id: str = ""
    kind: str = "choice"
    skill: str | None = None
    prompt: str = Field(min_length=1, max_length=800)
    options: list[dict[str, str]] = Field(default_factory=list)
    answer: str | None = None
    position: int | None = None


class BulkQuestionsIn(BaseModel):
    skill: str = Field(min_length=1, max_length=60)
    replaceSkill: bool = False
    items: list[BulkQuestionItem] = Field(min_length=1, max_length=500)


class InviteIn(BaseModel):
    candidateName: str | None = None
    profileId: str = "hiring"
    skill: str | None = None
    questionCount: int | None = Field(default=None, ge=1, le=200)
    refShot: str | None = None
    maxUses: int = Field(default=1, ge=1, le=100)
    expiresHours: int = Field(default=72, ge=1, le=720)


class SettingsIn(BaseModel):
    questionsPerSitting: int = Field(default=0, ge=0, le=200)


class ReleaseQuestionsIn(BaseModel):
    skill: str | None = None
    questionId: str | None = None


class SkillPrepareIn(BaseModel):
    skill: str = Field(min_length=1, max_length=60)
    needed: int = Field(default=1, ge=1, le=50)


class AdminAiGenerateIn(BaseModel):
    skill: str = Field(min_length=1, max_length=60)
    count: int = Field(default=30, ge=1, le=50)
    provider: str | None = None


class AiSettingsIn(BaseModel):
    preferredProvider: str = "auto"
    defaultCount: int = Field(default=30, ge=1, le=50)
    antigravityApiKey: str | None = None
    antigravityBaseUrl: str | None = None
    antigravityModel: str | None = None
    groqApiKey: str | None = None
    groqModel: str | None = None
    openaiApiKey: str | None = None
    openaiBaseUrl: str | None = None
    openaiModel: str | None = None
    geminiApiKey: str | None = None
    geminiModel: str | None = None
    customApiKey: str | None = None
    customBaseUrl: str | None = None
    customModel: str | None = None


class InviteVerifyIn(BaseModel):
    code: str = Field(min_length=3, max_length=32)


class CommandIn(BaseModel):
    action: str
    message: str | None = None
    minutes: int = Field(default=5, ge=1, le=60)


class GradeIn(BaseModel):
    writtenScores: dict[str, float]


class AnswerSheetItem(BaseModel):
    number: int
    questionId: str
    skill: str = "General"
    kind: str
    prompt: str
    selectedId: str | None = None
    selectedText: str
    correctId: str | None = None
    correctText: str
    result: str
    writtenScore: float | None = None


class AttemptOut(BaseModel):
    id: str
    candidateName: str
    profileId: str
    skill: str | None = None
    examTitle: str
    durationMs: int
    status: str
    startedAt: str
    submittedAt: str | None
    correct: int | None
    choiceCount: int | None
    writtenScore: float | None = None
    writtenScores: dict[str, float] = Field(default_factory=dict)
    flagCount: int
    openFlagCount: int
    leftCount: int
    eventCount: int
    trustScore: int
    riskLevel: str
    serverNow: str
    deadlineAt: str
    remainingMs: int
    pausedByProctor: bool = False
    pausedByHeartbeat: bool = False
    extraMs: int = 0
    liveFaceShot: str | None = None
    liveRoomShot: str | None = None
    liveScreenShot: str | None = None
    liveAt: str | None = None
    roomScanReady: bool = False
    screenChunkCount: int = 0
    proctorMessage: str | None = None
    proctorMessageAt: str | None = None
    terminatedReason: str | None = None
    candidateToken: str | None = None
    latestShot: str | None = None
    answers: dict[str, str]
    answerSheet: list[AnswerSheetItem] = Field(default_factory=list)
    events: list[dict[str, object]]


CRITICAL_SIGNALS = {
    "identity_mismatch",
    "second_face",
    "virtual_camera",
    "exam_locked",
    "background_app",
    "prohibited_object",
    "devtools_open",
}
MAJOR_SIGNALS = {"left_exam", "camera_off", "microphone_off", "fullscreen_exit", "proctor_terminated"}


def compute_trust_score(events: list[dict[str, object]]) -> tuple[int, str]:
    penalty = 0
    for event in events:
        if event.get("review") == "dismissed":
            continue
        signal = str(event.get("signal", ""))
        level = str(event.get("level", ""))
        serious = level in FLAG_LEVELS
        if signal in CRITICAL_SIGNALS:
            penalty += 25
        elif signal in MAJOR_SIGNALS:
            penalty += 15
        elif serious:
            penalty += 10
        elif level == "nudge":
            penalty += 3
    score = max(0, min(100, 100 - penalty))
    risk = "low" if score >= 80 else ("medium" if score >= 55 else "high")
    return score, risk


def build_answer_sheet(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    answers: dict[str, str],
    written_scores: dict[str, float],
) -> list[AnswerSheetItem]:
    if row["status"] == "in_progress":
        return []
    keys = row.keys()
    skill_filter = normalize_skill_filter(row["skill"] if "skill" in keys else None)
    if skill_filter:
        q_rows = conn.execute(
            "SELECT * FROM questions WHERE LOWER(skill) = LOWER(?) ORDER BY position, id",
            (skill_filter,),
        ).fetchall()
    else:
        q_rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
    by_id = {q["id"]: q for q in q_rows}
    ordered_rows: list[sqlite3.Row] = []
    raw_order = row["question_order_json"] if "question_order_json" in keys else None
    if raw_order:
        try:
            for item in json.loads(raw_order):
                qid = item.get("id") if isinstance(item, dict) else None
                if qid and qid in by_id:
                    ordered_rows.append(by_id[qid])
        except Exception:
            ordered_rows = []
    if not ordered_rows:
        ordered_rows = list(q_rows)

    sheet: list[AnswerSheetItem] = []
    for idx, q in enumerate(ordered_rows, start=1):
        q_keys = q.keys()
        skill_val = str(q["skill"]).strip() if "skill" in q_keys and q["skill"] else "General"
        qid = q["id"]
        kind = q["kind"]
        raw_ans = str(answers.get(qid, "")).strip()
        if kind == "choice":
            options = json.loads(q["options_json"] or "[]")
            opt_labels = {str(opt.get("id", "")): str(opt.get("label", "")) for opt in options}
            sel_id = raw_ans or None
            if sel_id:
                lbl = opt_labels.get(sel_id, "")
                sel_text = f"{sel_id.upper()}. {lbl}" if lbl else sel_id.upper()
            else:
                sel_text = "Not answered"
            corr_id = str(q["answer"] or "").strip() or None
            if corr_id:
                clbl = opt_labels.get(corr_id, "")
                corr_text = f"{corr_id.upper()}. {clbl}" if clbl else corr_id.upper()
            else:
                corr_text = "—"
            if not sel_id:
                res = "unanswered"
            elif corr_id and sel_id == corr_id:
                res = "correct"
            else:
                res = "wrong"
            sheet.append(
                AnswerSheetItem(
                    number=idx,
                    questionId=qid,
                    skill=skill_val,
                    kind=kind,
                    prompt=q["prompt"],
                    selectedId=sel_id,
                    selectedText=sel_text,
                    correctId=corr_id,
                    correctText=corr_text,
                    result=res,
                )
            )
        else:
            sel_text = raw_ans if raw_ans else "Not answered"
            w_score = written_scores.get(qid)
            sheet.append(
                AnswerSheetItem(
                    number=idx,
                    questionId=qid,
                    skill=skill_val,
                    kind="written",
                    prompt=q["prompt"],
                    selectedId=raw_ans or None,
                    selectedText=sel_text,
                    correctId=None,
                    correctText="Proctor review",
                    result="written",
                    writtenScore=float(w_score) if w_score is not None else None,
                )
            )
    return sheet


def close_if_expired(conn: sqlite3.Connection, attempt_id: str) -> None:
    row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None or row["status"] != "in_progress":
        return
    if "paused_at" in row.keys() and row["paused_at"]:
        return
    if "heartbeat_lost_at" in row.keys() and row["heartbeat_lost_at"]:
        return
    if now_utc() <= deadline_for(row):
        return
    answers = json.loads(row["answers_json"] or "{}")
    q_order = row["question_order_json"] if "question_order_json" in row.keys() else None
    correct, choice_count = score_answers(conn, answers, q_order)
    conn.execute(
        """
        UPDATE attempts
        SET status = 'expired', submitted_at = ?, correct = ?, choice_count = ?
        WHERE id = ?
        """,
        (now_iso(), correct, choice_count, attempt_id),
    )
    conn.commit()


def load_attempt(
    conn: sqlite3.Connection,
    attempt_id: str,
    include_shot: bool = False,
    include_token: bool = False,
    include_results: bool = False,
) -> AttemptOut:
    apply_heartbeat_watch(conn, attempt_id)
    close_if_expired(conn, attempt_id)
    row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Attempt not found")
    events = conn.execute(
        """
        SELECT id, signal, level, message, detail, at_ms, wall, review, shot
        FROM events WHERE attempt_id = ? ORDER BY wall DESC
        """,
        (attempt_id,),
    ).fetchall()
    event_rows = [
        {
            "id": event["id"],
            "signal": event["signal"],
            "level": event["level"],
            "message": event["message"],
            "detail": event["detail"],
            "at": event["at_ms"],
            "wall": event["wall"],
            "review": event["review"],
            "shot": decrypt_shot(event["shot"]) if include_shot else None,
        }
        for event in events
    ]
    open_flags = sum(1 for event in event_rows if event["level"] in FLAG_LEVELS and not event["review"])
    flag_count = sum(1 for event in event_rows if event["level"] in FLAG_LEVELS)
    left_count = sum(1 for event in event_rows if event["signal"] == "left_exam")
    trust_score, risk_level = compute_trust_score(event_rows)
    now = now_utc()
    deadline = deadline_for(row)
    latest = next((str(event["shot"]) for event in event_rows if event["shot"]), None) if include_shot else None
    keys = row.keys()
    written_scores: dict[str, float] = (
        json.loads(row["written_scores_json"] or "{}") if include_results and "written_scores_json" in keys else {}
    )
    written_total = round(sum(float(v) for v in written_scores.values()), 2) if (include_results and written_scores) else None
    parsed_answers: dict[str, str] = json.loads(row["answers_json"] or "{}") if include_results else {}
    sheet = build_answer_sheet(conn, row, parsed_answers, written_scores) if include_results else []
    return AttemptOut(
        id=row["id"],
        candidateName=row["candidate_name"],
        profileId=row["profile_id"],
        skill=row["skill"] if "skill" in keys else None,
        examTitle=row["exam_title"],
        durationMs=row["duration_ms"],
        status=row["status"],
        startedAt=row["started_at"],
        submittedAt=row["submitted_at"],
        correct=row["correct"] if include_results else None,
        choiceCount=row["choice_count"] if include_results else None,
        writtenScore=written_total,
        writtenScores=written_scores,
        flagCount=flag_count,
        openFlagCount=open_flags,
        leftCount=left_count,
        eventCount=len(event_rows),
        trustScore=trust_score,
        riskLevel=risk_level,
        serverNow=now.isoformat(),
        deadlineAt=deadline.isoformat(),
        remainingMs=remaining_for_row(row, now),
        pausedByProctor=bool(row["paused_at"]) if "paused_at" in keys else False,
        pausedByHeartbeat=bool(row["heartbeat_lost_at"]) if "heartbeat_lost_at" in keys else False,
        extraMs=int(row["extra_ms"] or 0) if "extra_ms" in keys else 0,
        liveFaceShot=decrypt_shot(row["live_face_shot"]) if include_shot and "live_face_shot" in keys else None,
        liveRoomShot=decrypt_shot(row["live_room_shot"]) if include_shot and "live_room_shot" in keys else None,
        liveScreenShot=decrypt_shot(row["live_screen_shot"]) if include_shot and "live_screen_shot" in keys else None,
        liveAt=row["live_at"] if include_shot and "live_at" in keys else None,
        roomScanReady=bool(row["room_scan_path"]) if "room_scan_path" in keys else False,
        screenChunkCount=int(
            conn.execute("SELECT COUNT(*) AS n FROM screen_chunks WHERE attempt_id = ?", (attempt_id,)).fetchone()["n"]
        )
        if include_shot
        else 0,
        proctorMessage=row["proctor_message"] if "proctor_message" in keys else None,
        proctorMessageAt=row["proctor_message_at"] if "proctor_message_at" in keys else None,
        terminatedReason=row["terminated_reason"] if "terminated_reason" in keys else None,
        candidateToken=row["candidate_token"] if include_token and "candidate_token" in keys else None,
        latestShot=latest,
        answers=parsed_answers,
        answerSheet=sheet,
        events=event_rows,
    )


class AdminCandidate(BaseModel):
    name: str
    sittings: int
    submitted: int
    inProgress: int
    lastAttemptId: str
    lastExam: str
    lastStatus: str
    lastResult: str | None
    lastStartedAt: str


class AdminSummary(BaseModel):
    users: int
    usersSubmitted: int
    sittings: int
    submittedSittings: int
    inProgressSittings: int
    candidates: list[AdminCandidate]


class QuestionOut(BaseModel):
    id: str
    kind: str
    skill: str = "General"
    prompt: str
    options: list[dict[str, str]]
    position: int
    answer: str | None = None
    assignedTo: str | None = None
    assignedAttemptId: str | None = None
    assignedAt: str | None = None


def question_out(row, include_answer: bool, option_order: list[str] | None = None) -> QuestionOut:  # type: ignore[no-untyped-def]
    options = json.loads(row["options_json"] or "[]")
    if option_order and row["kind"] == "choice":
        by_id = {opt["id"]: opt for opt in options}
        ordered = [by_id[oid] for oid in option_order if oid in by_id]
        for opt in options:
            if opt["id"] not in option_order:
                ordered.append(opt)
        options = ordered
    keys = row.keys()
    skill = str(row["skill"]).strip() if "skill" in keys and row["skill"] else "General"
    return QuestionOut(
        id=row["id"],
        kind=row["kind"],
        skill=skill,
        prompt=row["prompt"],
        options=options,
        position=row["position"],
        answer=row["answer"] if include_answer else None,
        assignedTo=row["assigned_to"] if include_answer and "assigned_to" in keys else None,
        assignedAttemptId=row["assigned_attempt_id"] if include_answer and "assigned_attempt_id" in keys else None,
        assignedAt=row["assigned_at"] if include_answer and "assigned_at" in keys else None,
    )


def check_question(body: QuestionIn) -> None:
    if body.kind not in {"choice", "written"}:
        raise HTTPException(status_code=400, detail="Question kind must be choice or written")
    if body.kind == "written":
        return
    if len(body.options) < 2:
        raise HTTPException(status_code=400, detail="A choice question needs at least two options")
    ids = {option.get("id", "") for option in body.options}
    if not body.answer or body.answer not in ids:
        raise HTTPException(status_code=400, detail="The answer must match an option")


def status_label(status: str) -> str:
    if status == "submitted":
        return "Submitted"
    if status == "expired":
        return "Time expired"
    if status == "terminated":
        return "Terminated"
    return "In progress"


def validate_invite_row(row: sqlite3.Row | None) -> sqlite3.Row:
    if row is None:
        raise HTTPException(status_code=404, detail="Invite code not found")
    if int(row["used_count"]) >= int(row["max_uses"]):
        raise HTTPException(status_code=409, detail="Invite code has already been used")
    if row["expires_at"] and now_utc() > parse_time(row["expires_at"]):
        raise HTTPException(status_code=410, detail="Invite code has expired")
    return row


@app.get("/api/health")
def health() -> dict[str, object]:
    with lock:
        conn = connect()
        q_count = int(conn.execute("SELECT COUNT(*) AS n FROM questions WHERE assigned_to IS NULL").fetchone()["n"])
        total_count = int(conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"])
        per_sitting = get_questions_per_sitting(conn)
        ai_ov = load_ai_overrides(conn)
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
        conn.close()
    ai_summary = ai_agent.provider_public_summary(ai_ov)
    return {
        "ok": True,
        "snapshotDays": SNAPSHOT_DAYS,
        "requireInvite": REQUIRE_INVITE,
        "requireDesktop": REQUIRE_DESKTOP,
        "requireIdCheck": REQUIRE_ID_CHECK,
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


@app.post("/api/auth/login")
def login(body: LoginIn, request: Request) -> dict[str, str]:
    client_key = request.client.host if request.client else "local"
    check_login_rate_limit(client_key)
    portal = (body.portal or "").strip().lower()
    role: str | None = None
    if portal == "proctor":
        if hmac.compare_digest(body.password, CONSOLE_PASSWORD):
            role = "proctor"
    elif portal == "admin":
        if hmac.compare_digest(body.password, ADMIN_PASSWORD):
            role = "admin"
    else:
        if hmac.compare_digest(body.password, CONSOLE_PASSWORD):
            role = "proctor"
        elif hmac.compare_digest(body.password, ADMIN_PASSWORD):
            role = "admin"
        elif hmac.compare_digest(body.password, STAFF_PASSWORD):
            role = "staff"
    if role is None:
        raise HTTPException(status_code=401, detail="The password is not correct")
    token = secrets.token_urlsafe(32)
    with lock:
        conn = connect()
        purge_expired_sessions(conn)
        conn.execute("INSERT INTO sessions (token, created_at, role) VALUES (?, ?, ?)", (token, now_iso(), role))
        record_audit(conn, role, "staff_login", client_key, f"{role.title()} session opened.")
        conn.commit()
        conn.close()
    return {"token": token, "role": role}


@app.post("/api/invites/verify")
def verify_invite(body: InviteVerifyIn) -> dict[str, object]:
    code = body.code.strip().upper()
    with lock:
        conn = connect()
        row = validate_invite_row(conn.execute("SELECT * FROM invites WHERE code = ?", (code,)).fetchone())
        ref_shot = decrypt_shot(row["ref_shot"])
        conn.close()
    return {
        "valid": True,
        "code": row["code"],
        "candidateName": row["candidate_name"],
        "profileId": row["profile_id"],
        "skill": row["skill"] if "skill" in row.keys() else None,
        "questionCount": row["question_count"] if "question_count" in row.keys() else None,
        "hasRefShot": bool(ref_shot),
        "refShot": ref_shot,
    }


@app.get("/api/admin/invites")
def list_invites(authorization: str | None = Header(default=None)) -> list[dict[str, object]]:
    require_staff(authorization)
    with lock:
        conn = connect()
        rows = conn.execute("SELECT * FROM invites ORDER BY created_at DESC").fetchall()
        conn.close()
    return [
        {
            "code": row["code"],
            "candidateName": row["candidate_name"],
            "profileId": row["profile_id"],
            "skill": row["skill"] if "skill" in row.keys() else None,
            "questionCount": row["question_count"] if "question_count" in row.keys() else None,
            "hasRefShot": bool(row["ref_shot"]),
            "maxUses": row["max_uses"],
            "usedCount": row["used_count"],
            "createdAt": row["created_at"],
            "expiresAt": row["expires_at"],
        }
        for row in rows
    ]


@app.post("/api/admin/invites")
def create_invite(body: InviteIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = require_staff(authorization)
    if body.profileId not in PROFILES:
        raise HTTPException(status_code=400, detail="Unknown security profile")
    skill_val = normalize_skill_filter(body.skill)
    raw_shot = body.refShot if body.refShot and len(body.refShot) <= MAX_SHOT_BYTES * 2 else None
    code = f"PA-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
    expires_at = (now_utc() + timedelta(hours=body.expiresHours)).isoformat()
    with lock:
        conn = connect()
        conn.execute(
            """
            INSERT INTO invites (code, candidate_name, profile_id, skill, question_count, ref_shot, max_uses, used_count, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                code,
                body.candidateName.strip() if body.candidateName else None,
                body.profileId,
                skill_val,
                body.questionCount,
                encrypt_shot(raw_shot),
                body.maxUses,
                now_iso(),
                expires_at,
            ),
        )
        record_audit(conn, role, "invite_created", code, f"Profile {body.profileId}, skill {skill_val or 'All'}, count {body.questionCount or 'auto'}, max uses {body.maxUses}.")
        conn.commit()
        conn.close()
    return {
        "code": code,
        "candidateName": body.candidateName.strip() if body.candidateName else None,
        "profileId": body.profileId,
        "skill": skill_val,
        "questionCount": body.questionCount,
        "hasRefShot": bool(raw_shot),
        "maxUses": body.maxUses,
        "usedCount": 0,
        "expiresAt": expires_at,
    }


@app.get("/api/admin/settings")
def get_admin_settings(authorization: str | None = Header(default=None)) -> dict[str, int]:
    require_staff(authorization)
    with lock:
        conn = connect()
        per_sitting = get_questions_per_sitting(conn)
        conn.close()
    return {"questionsPerSitting": per_sitting}


@app.put("/api/admin/settings")
def update_admin_settings(body: SettingsIn, authorization: str | None = Header(default=None)) -> dict[str, int]:
    role = require_staff(authorization)
    with lock:
        conn = connect()
        conn.execute(
            """
            INSERT INTO settings (key, value)
            VALUES ('questions_per_sitting', ?)
            ON CONFLICT (key) DO UPDATE SET value = excluded.value
            """,
            (str(body.questionsPerSitting),),
        )
        record_audit(
            conn,
            role,
            "settings_updated",
            "questions_per_sitting",
            f"Set questions per student sitting to {body.questionsPerSitting} (0 = all unused).",
        )
        conn.commit()
        conn.close()
    return {"questionsPerSitting": body.questionsPerSitting}


def load_ai_overrides(conn) -> dict[str, str]:  # type: ignore[no-untyped-def]
    rows = conn.execute("SELECT key, value FROM settings WHERE key LIKE ?", ("ai_%",)).fetchall()
    return {str(r["key"]): str(r["value"]) for r in rows}


def _upsert_setting(conn, key: str, value: str) -> None:  # type: ignore[no-untyped-def]
    conn.execute(
        """
        INSERT INTO settings (key, value)
        VALUES (?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def _ai_job_out(conn, job_id: str) -> dict[str, object]:  # type: ignore[no-untyped-def]
    row = conn.execute("SELECT * FROM ai_jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="AI generation job not found")
    avail = int(
        conn.execute(
            "SELECT COUNT(*) AS n FROM questions WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NULL",
            (row["skill"],),
        ).fetchone()["n"]
    )
    return {
        "jobId": row["id"],
        "skill": row["skill"],
        "status": row["status"],
        "provider": row["provider"],
        "model": row["model"],
        "requestedCount": int(row["requested_count"]),
        "generatedCount": int(row["generated_count"]),
        "availableCount": avail,
        "message": row["message"],
        "error": row["error"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


_AI_JOB_COND = Condition()
_AI_JOB_STATES: dict[str, tuple[int, dict[str, object]]] = {}


def _publish_ai_job(payload: dict[str, object]) -> None:
    job_id = str(payload.get("jobId") or "")
    if not job_id:
        return
    with _AI_JOB_COND:
        prev_ver = _AI_JOB_STATES[job_id][0] if job_id in _AI_JOB_STATES else 0
        _AI_JOB_STATES[job_id] = (prev_ver + 1, dict(payload))
        if len(_AI_JOB_STATES) > 200:
            oldest = next(iter(_AI_JOB_STATES))
            if oldest != job_id:
                _AI_JOB_STATES.pop(oldest, None)
        _AI_JOB_COND.notify_all()


def _update_ai_job_progress(job_id: str, message: str) -> None:
    with _AI_JOB_COND:
        entry = _AI_JOB_STATES.get(job_id)
        if not entry:
            return
        ver, snap = entry
        if snap.get("status") != "processing":
            return
        updated = dict(snap)
        updated["message"] = message
        updated["updatedAt"] = now_iso()
        _AI_JOB_STATES[job_id] = (ver + 1, updated)
        _AI_JOB_COND.notify_all()


def _run_ai_job(job_id: str, skill: str, requested_count: int, provider_override: str | None = None) -> None:
    overrides: dict[str, str] = {}
    try:
        with lock:
            conn = connect()
            overrides = load_ai_overrides(conn)
            if provider_override and provider_override in {"auto", *ai_agent.PROVIDER_IDS}:
                overrides["ai_provider"] = provider_override
            prompt_rows = conn.execute(
                "SELECT prompt FROM questions WHERE LOWER(skill) = LOWER(?)",
                (skill,),
            ).fetchall()
            exclude_prompts = [str(r["prompt"]) for r in prompt_rows]
            conn.close()

        result = ai_agent.generate_questions_with_ai(
            skill=skill,
            count=requested_count,
            exclude_prompts=exclude_prompts,
            overrides=overrides,
            http_post=AI_HTTP_POST,
            on_progress=lambda done, total: _update_ai_job_progress(
                job_id, f"Generating {skill} Q&As... ({done}/{total} ready)"
            ),
        )
        items: list[dict[str, object]] = result["items"]  # type: ignore[assignment]
        provider_used = str(result["provider"])
        model_used = str(result["model"])
        _update_ai_job_progress(job_id, f"Generated {len(items)} {skill} Q&As, saving to database...")

        with lock:
            conn = connect()
            existing_ids = {str(r["id"]) for r in conn.execute("SELECT id FROM questions").fetchall()}
            next_pos = int(conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS n FROM questions").fetchone()["n"])
            rows_to_insert: list[tuple[object, ...]] = []
            for item in items:
                prompt = str(item["prompt"]).strip()
                kind = str(item["kind"])
                options = item.get("options") or []
                answer = item.get("answer")
                qid = make_question_slug(skill, prompt, existing_ids)
                q_in = QuestionIn(
                    id=qid,
                    kind=kind,
                    skill=skill,
                    prompt=prompt,
                    options=options,  # type: ignore[arg-type]
                    answer=str(answer) if answer else None,
                    position=next_pos,
                )
                check_question(q_in)
                rows_to_insert.append(
                    (
                        qid,
                        kind,
                        skill,
                        prompt,
                        json.dumps(options if kind == "choice" else []),
                        q_in.answer if kind == "choice" else None,
                        next_pos,
                    )
                )
                next_pos += 1

            conn.executemany(
                """
                INSERT INTO questions (id, kind, skill, prompt, options_json, answer, position)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                rows_to_insert,
            )
            saved = len(rows_to_insert)

            now_str = now_iso()
            conn.execute(
                """
                UPDATE ai_jobs
                SET status = 'completed', provider = ?, model = ?, generated_count = ?,
                    message = ?, error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (
                    provider_used,
                    model_used,
                    saved,
                    f"Prepared {saved} {skill} question(s) via {provider_used}.",
                    now_str,
                    job_id,
                ),
            )
            record_audit(
                conn,
                "ai_agent",
                "ai_questions_generated",
                skill,
                f"Generated and saved {saved} Q&As using {provider_used} ({model_used}).",
            )
            conn.commit()
            final_payload = _ai_job_out(conn, job_id)
            conn.close()
        _publish_ai_job(final_payload)
    except Exception as exc:
        cfg_secrets = [
            info["apiKey"]
            for info in ai_agent.resolve_ai_config(overrides)["providers"].values()  # type: ignore[union-attr]
            if info.get("apiKey")
        ]
        safe_err = ai_agent.sanitize_error(exc, cfg_secrets)
        with lock:
            conn = connect()
            conn.execute(
                """
                UPDATE ai_jobs
                SET status = 'failed', error = ?, message = ?, updated_at = ?
                WHERE id = ?
                """,
                (safe_err, f"Could not generate {skill} questions automatically.", now_iso(), job_id),
            )
            record_audit(conn, "ai_agent", "ai_generation_failed", skill, safe_err[:400])
            conn.commit()
            fail_payload = _ai_job_out(conn, job_id)
            conn.close()
        _publish_ai_job(fail_payload)


def _enqueue_ai_job(
    skill: str,
    requested_count: int,
    actor: str = "system",
    provider_override: str | None = None,
    force_new: bool = False,
) -> dict[str, object]:
    clean_skill = normalize_skill(skill)
    with lock:
        conn = connect()
        overrides = load_ai_overrides(conn)
        if provider_override and provider_override in {"auto", *ai_agent.PROVIDER_IDS}:
            overrides["ai_provider"] = provider_override
        summary = ai_agent.provider_public_summary(overrides)
        if not summary["anyConfigured"]:
            conn.close()
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Skill '{clean_skill}' has no unused questions, and no AI agent key is configured "
                    "(Antigravity, Groq, OpenAI, or Gemini). Add a key in #/admin -> AI Agent or backend/.env."
                ),
            )

        if not force_new:
            existing = conn.execute(
                """
                SELECT * FROM ai_jobs
                WHERE LOWER(skill) = LOWER(?) AND status = 'processing'
                ORDER BY created_at DESC LIMIT 1
                """,
                (clean_skill,),
            ).fetchone()
            if existing and (now_utc() - parse_time(existing["created_at"])) < timedelta(minutes=10):
                out = _ai_job_out(conn, existing["id"])
                conn.close()
                return out

        job_id = f"AIJOB-{uuid.uuid4().hex[:8].upper()}"
        now_str = now_iso()
        msg = f"We are processing '{clean_skill}'. Creating Q&As in backend and saving to database..."
        conn.execute(
            """
            INSERT INTO ai_jobs (id, skill, status, provider, model, requested_count, generated_count, message, created_at, updated_at)
            VALUES (?, ?, 'processing', ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                job_id,
                clean_skill,
                provider_override or str(summary["preferredProvider"]),
                None,
                requested_count,
                msg,
                now_str,
                now_str,
            ),
        )
        record_audit(conn, actor, "ai_job_started", clean_skill, f"Started {job_id} for {requested_count} Q&As.")
        conn.commit()
        out = _ai_job_out(conn, job_id)
        conn.close()
    _publish_ai_job(out)

    worker = Thread(target=_run_ai_job, args=(job_id, clean_skill, requested_count, provider_override), daemon=True)
    _active_ai_threads.append(worker)
    worker.start()
    return out


@app.get("/api/skills/check")
def check_skill_status(q: str = "") -> dict[str, object]:
    """Checks if a skill exists in DB and returns close matching skill suggestions."""
    with lock:
        conn = connect()
        res = analyze_skill_in_db(conn, q)
        conn.close()
    return res


@app.post("/api/skills/prepare")
def prepare_skill_questions(body: SkillPrepareIn) -> dict[str, object]:
    """Ensures unused Q&As exist for a skill; starts background AI creation if missing/exhausted."""
    skill_val = normalize_skill_filter(body.skill)
    if not skill_val:
        raise HTTPException(status_code=400, detail="Skill name is required")
    with lock:
        conn = connect()
        check_info = analyze_skill_in_db(conn, skill_val)
        exact = check_info.get("exactMatch")
        canonical = check_info.get("canonicalMatch")
        if exact and isinstance(exact, dict):
            skill_val = str(exact["skill"])
        elif canonical and isinstance(canonical, dict):
            skill_val = str(canonical["skill"])
        available = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM questions WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NULL",
                (skill_val,),
            ).fetchone()["n"]
        )
        per_sitting = get_questions_per_sitting(conn)
        overrides = load_ai_overrides(conn)
        cfg = ai_agent.resolve_ai_config(overrides)
        conn.close()

    ai_default = int(cfg["defaultCount"])
    effective_target = min(per_sitting, ai_default) if per_sitting > 0 else ai_default
    target_needed = max(body.needed, effective_target)
    if available >= target_needed:
        return {
            "status": "ready",
            "skill": skill_val,
            "availableCount": available,
            "jobId": None,
            "message": f"{available} unused question(s) ready for {skill_val}.",
        }

    batch_size = max(ai_default, target_needed - available, 1)
    return _enqueue_ai_job(skill_val, batch_size, actor="candidate_auto")


@app.get("/api/skills/jobs/{job_id}")
def get_skill_job_status(job_id: str) -> dict[str, object]:
    with _AI_JOB_COND:
        entry = _AI_JOB_STATES.get(job_id)
        if entry:
            return dict(entry[1])
    with lock:
        conn = connect()
        out = _ai_job_out(conn, job_id)
        conn.close()
    _publish_ai_job(out)
    return out


@app.get("/api/skills/jobs/{job_id}/stream")
def stream_skill_job_status(job_id: str) -> StreamingResponse:
    def _current() -> tuple[int, dict[str, object]]:
        with _AI_JOB_COND:
            entry = _AI_JOB_STATES.get(job_id)
            if entry:
                return entry[0], dict(entry[1])
        with lock:
            conn = connect()
            snap = _ai_job_out(conn, job_id)
            conn.close()
        _publish_ai_job(snap)
        with _AI_JOB_COND:
            entry2 = _AI_JOB_STATES[job_id]
            return entry2[0], dict(entry2[1])

    initial_ver, initial_snap = _current()

    def event_stream():
        ver = initial_ver
        snap = initial_snap
        yield f"data: {json.dumps(snap)}\n\n"
        if snap.get("status") in {"completed", "failed"}:
            return
        deadline = time.monotonic() + 420.0
        while time.monotonic() < deadline:
            changed = False
            with _AI_JOB_COND:
                entry = _AI_JOB_STATES.get(job_id)
                if entry and entry[0] != ver:
                    ver, snap = entry[0], dict(entry[1])
                    changed = True
                else:
                    _AI_JOB_COND.wait(timeout=10.0)
                    entry = _AI_JOB_STATES.get(job_id)
                    if entry and entry[0] != ver:
                        ver, snap = entry[0], dict(entry[1])
                        changed = True
            if changed:
                yield f"data: {json.dumps(snap)}\n\n"
                if snap.get("status") in {"completed", "failed"}:
                    return
            else:
                yield ": keepalive\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/admin/ai-settings")
def get_ai_settings(authorization: str | None = Header(default=None)) -> dict[str, object]:
    require_staff(authorization)
    with lock:
        conn = connect()
        overrides = load_ai_overrides(conn)
        jobs = conn.execute("SELECT * FROM ai_jobs ORDER BY created_at DESC LIMIT 15").fetchall()
        conn.close()
    out = ai_agent.provider_public_summary(overrides)
    out["recentJobs"] = [
        {
            "jobId": r["id"],
            "skill": r["skill"],
            "status": r["status"],
            "provider": r["provider"],
            "model": r["model"],
            "requestedCount": int(r["requested_count"]),
            "generatedCount": int(r["generated_count"]),
            "message": r["message"],
            "error": r["error"],
            "createdAt": r["created_at"],
        }
        for r in jobs
    ]
    return out


@app.put("/api/admin/ai-settings")
def update_ai_settings(body: AiSettingsIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = require_staff(authorization)
    pref = body.preferredProvider.strip().lower()
    if pref not in {"auto", *ai_agent.PROVIDER_IDS}:
        raise HTTPException(status_code=400, detail="Unsupported AI provider")

    optional_fields = {
        "ai_key_antigravity": body.antigravityApiKey,
        "ai_antigravity_base_url": body.antigravityBaseUrl,
        "ai_antigravity_model": body.antigravityModel,
        "ai_key_groq": body.groqApiKey,
        "ai_groq_model": body.groqModel,
        "ai_key_openai": body.openaiApiKey,
        "ai_openai_base_url": body.openaiBaseUrl,
        "ai_openai_model": body.openaiModel,
        "ai_key_gemini": body.geminiApiKey,
        "ai_gemini_model": body.geminiModel,
        "ai_key_custom": body.customApiKey,
        "ai_custom_base_url": body.customBaseUrl,
        "ai_custom_model": body.customModel,
    }
    with lock:
        conn = connect()
        _upsert_setting(conn, "ai_provider", pref)
        _upsert_setting(conn, "ai_question_count", str(body.defaultCount))
        for k, raw in optional_fields.items():
            if raw is None:
                continue
            clean = raw.strip()
            if clean == "__CLEAR__":
                conn.execute("DELETE FROM settings WHERE key = ?", (k,))
            elif clean:
                _upsert_setting(conn, k, clean)
        record_audit(conn, role, "ai_settings_updated", pref, f"Updated AI agent provider={pref}, defaultCount={body.defaultCount}.")
        conn.commit()
        overrides = load_ai_overrides(conn)
        conn.close()
    return ai_agent.provider_public_summary(overrides)


@app.post("/api/admin/questions/ai-generate")
def admin_generate_questions(body: AdminAiGenerateIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = require_staff(authorization)
    skill_val = normalize_skill_filter(body.skill)
    if not skill_val:
        raise HTTPException(status_code=400, detail="Skill name is required")
    return _enqueue_ai_job(
        skill_val,
        body.count,
        actor=role,
        provider_override=body.provider.strip().lower() if body.provider else None,
        force_new=True,
    )


@app.post("/api/admin/questions/release")
def release_assigned_questions(
    body: ReleaseQuestionsIn,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    role = require_staff(authorization)
    qid = body.questionId.strip() if body.questionId else None
    skill_filter = normalize_skill_filter(body.skill)
    with lock:
        conn = connect()
        if qid:
            cur = conn.execute(
                "UPDATE questions SET assigned_to = NULL, assigned_attempt_id = NULL, assigned_at = NULL WHERE id = ? AND assigned_to IS NOT NULL",
                (qid,),
            )
            target = qid
        elif skill_filter:
            cur = conn.execute(
                "UPDATE questions SET assigned_to = NULL, assigned_attempt_id = NULL, assigned_at = NULL WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NOT NULL",
                (skill_filter,),
            )
            target = skill_filter
        else:
            cur = conn.execute(
                "UPDATE questions SET assigned_to = NULL, assigned_attempt_id = NULL, assigned_at = NULL WHERE assigned_to IS NOT NULL"
            )
            target = "All skills"
        released = int(getattr(cur, "rowcount", 0) or 0)
        record_audit(conn, role, "questions_released", target, f"Released {released} assigned question(s).")
        conn.commit()
        rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
        conn.close()
    return {"released": released, "questions": [question_out(row, True) for row in rows]}


@app.get("/api/admin/audit")
def list_audit_logs(authorization: str | None = Header(default=None)) -> list[dict[str, object]]:
    require_staff(authorization)
    with lock:
        conn = connect()
        rows = conn.execute("SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT 120").fetchall()
        conn.close()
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


@app.get("/api/questions", response_model=list[QuestionOut])
def list_questions(
    skill: str | None = None,
    authorization: str | None = Header(default=None),
) -> list[QuestionOut]:
    require_staff(authorization)
    skill_filter = normalize_skill_filter(skill)
    with lock:
        conn = connect()
        if skill_filter:
            rows = conn.execute(
                "SELECT * FROM questions WHERE LOWER(skill) = LOWER(?) ORDER BY position, id",
                (skill_filter,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
        conn.close()
    return [question_out(row, False) for row in rows]


@app.get("/api/admin/questions", response_model=list[QuestionOut])
def list_questions_staff(
    skill: str | None = None,
    authorization: str | None = Header(default=None),
) -> list[QuestionOut]:
    require_staff(authorization)
    skill_filter = normalize_skill_filter(skill)
    with lock:
        conn = connect()
        if skill_filter:
            rows = conn.execute(
                "SELECT * FROM questions WHERE LOWER(skill) = LOWER(?) ORDER BY position, id",
                (skill_filter,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
        conn.close()
    return [question_out(row, True) for row in rows]


@app.post("/api/admin/questions", response_model=QuestionOut)
def create_question(body: QuestionIn, authorization: str | None = Header(default=None)) -> QuestionOut:
    role = require_staff(authorization)
    check_question(body)
    skill_val = normalize_skill(body.skill)
    with lock:
        conn = connect()
        existing_ids = {r["id"] for r in conn.execute("SELECT id FROM questions").fetchall()}
        qid = body.id.strip() or make_question_slug(skill_val, body.prompt, existing_ids)
        if conn.execute("SELECT id FROM questions WHERE id = ?", (qid,)).fetchone():
            conn.close()
            raise HTTPException(status_code=409, detail="A question with that id already exists")
        position = body.position or int(conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS n FROM questions").fetchone()["n"])
        conn.execute(
            """
            INSERT INTO questions (id, kind, skill, prompt, options_json, answer, position)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (qid, body.kind, skill_val, body.prompt.strip(), json.dumps(body.options), body.answer, position),
        )
        record_audit(conn, role, "question_created", qid, f"Skill {skill_val}, kind {body.kind}.")
        conn.commit()
        row = conn.execute("SELECT * FROM questions WHERE id = ?", (qid,)).fetchone()
        conn.close()
    return question_out(row, True)


@app.put("/api/admin/questions/{question_id}", response_model=QuestionOut)
def update_question(question_id: str, body: QuestionIn, authorization: str | None = Header(default=None)) -> QuestionOut:
    role = require_staff(authorization)
    check_question(body)
    skill_val = normalize_skill(body.skill)
    with lock:
        conn = connect()
        if conn.execute("SELECT id FROM questions WHERE id = ?", (question_id,)).fetchone() is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Question not found")
        conn.execute(
            """
            UPDATE questions
            SET kind = ?, skill = ?, prompt = ?, options_json = ?, answer = ?, position = ?
            WHERE id = ?
            """,
            (body.kind, skill_val, body.prompt.strip(), json.dumps(body.options), body.answer, body.position, question_id),
        )
        record_audit(conn, role, "question_updated", question_id, f"Skill {skill_val}, kind {body.kind}.")
        conn.commit()
        row = conn.execute("SELECT * FROM questions WHERE id = ?", (question_id,)).fetchone()
        conn.close()
    return question_out(row, True)


@app.delete("/api/admin/questions/{question_id}")
def delete_question(question_id: str, authorization: str | None = Header(default=None)) -> dict[str, str]:
    role = require_staff(authorization)
    with lock:
        conn = connect()
        row = conn.execute("SELECT id, skill FROM questions WHERE id = ?", (question_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Question not found")
        conn.execute("DELETE FROM questions WHERE id = ?", (question_id,))
        record_audit(conn, role, "question_deleted", question_id, f"Deleted from skill {row['skill']}.")
        conn.commit()
        conn.close()
    return {"deleted": question_id}


@app.post("/api/admin/questions/bulk")
def bulk_upload_questions(body: BulkQuestionsIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = require_staff(authorization)
    default_skill = normalize_skill(body.skill)
    prepared: list[tuple[str, str, str, str, list[dict[str, str]], str | None, int | None]] = []

    with lock:
        conn = connect()
        if body.replaceSkill and default_skill.lower() != "all":
            conn.execute("DELETE FROM questions WHERE LOWER(skill) = LOWER(?)", (default_skill,))
        existing_rows = conn.execute("SELECT id FROM questions").fetchall()
        existing_ids = {r["id"] for r in existing_rows}
        next_pos = int(conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS n FROM questions").fetchone()["n"])

        for idx, item in enumerate(body.items, start=1):
            item_skill = (
                normalize_skill(item.skill, default_skill)
                if default_skill.lower() == "all" or not default_skill
                else default_skill
            )
            kind = item.kind.strip().lower()
            q_check = QuestionIn(
                id=item.id.strip() or f"tmp-{idx}",
                kind=kind,
                skill=item_skill,
                prompt=item.prompt.strip(),
                options=item.options,
                answer=item.answer,
                position=item.position or next_pos,
            )
            try:
                check_question(q_check)
            except HTTPException as exc:
                conn.rollback()
                conn.close()
                raise HTTPException(status_code=400, detail=f"Row {idx}: {exc.detail}") from exc

            raw_id = item.id.strip()
            qid = raw_id if raw_id else make_question_slug(item_skill, item.prompt, existing_ids)
            pos = item.position if item.position and item.position > 0 else next_pos
            next_pos = max(next_pos + 1, pos + 1)
            prepared.append(
                (
                    qid,
                    kind,
                    item_skill,
                    item.prompt.strip(),
                    item.options if kind == "choice" else [],
                    item.answer if kind == "choice" else None,
                    pos,
                )
            )

        initial_db_ids = set(existing_ids)
        created = 0
        updated = 0
        upsert_rows: list[tuple[object, ...]] = []
        for qid, kind, item_skill, prompt, options, answer, pos in prepared:
            if qid in initial_db_ids:
                updated += 1
            else:
                created += 1
                initial_db_ids.add(qid)
            upsert_rows.append((qid, kind, item_skill, prompt, json.dumps(options), answer, pos))

        conn.executemany(
            """
            INSERT INTO questions (id, kind, skill, prompt, options_json, answer, position)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              kind = excluded.kind,
              skill = excluded.skill,
              prompt = excluded.prompt,
              options_json = excluded.options_json,
              answer = excluded.answer,
              position = excluded.position
            """,
            upsert_rows,
        )

        record_audit(
            conn,
            role,
            "questions_bulk_uploaded",
            default_skill,
            f"Uploaded {len(prepared)} Q&As ({created} new, {updated} updated; replaceSkill={body.replaceSkill}).",
        )
        conn.commit()
        rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
        conn.close()

    return {
        "skill": default_skill,
        "uploaded": len(prepared),
        "created": created,
        "updated": updated,
        "questions": [question_out(row, True) for row in rows],
    }


@app.get("/api/admin/summary", response_model=AdminSummary)
def admin_summary(authorization: str | None = Header(default=None)) -> AdminSummary:
    require_staff(authorization)
    with lock:
        conn = connect()
        ids = [row["id"] for row in conn.execute("SELECT id FROM attempts").fetchall()]
        for attempt_id in ids:
            close_if_expired(conn, attempt_id)
        rows = conn.execute(
            """
            SELECT id, candidate_name, exam_title, status, started_at, correct, choice_count
            FROM attempts
            ORDER BY started_at DESC
            """
        ).fetchall()
        conn.close()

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
                lastStatus=status_label(row["status"]),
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


@app.get("/api/admin/results.csv")
def export_results(authorization: str | None = Header(default=None)) -> Response:
    role = require_proctor(authorization)
    with lock:
        conn = connect()
        ids = [row["id"] for row in conn.execute("SELECT id FROM attempts").fetchall()]
        for attempt_id in ids:
            close_if_expired(conn, attempt_id)
        rows = conn.execute(
            """
            SELECT id, candidate_name, exam_title, profile_id, status, started_at, submitted_at, correct, choice_count, written_scores_json
            FROM attempts ORDER BY started_at DESC
            """
        ).fetchall()
        export_rows: list[list[object]] = []
        for row in rows:
            attempt = load_attempt(conn, row["id"], include_results=True)
            export_rows.append(
                [
                    row["id"],
                    row["candidate_name"],
                    row["exam_title"],
                    row["profile_id"],
                    row["status"],
                    row["started_at"],
                    row["submitted_at"] or "",
                    row["correct"] if row["correct"] is not None else "",
                    row["choice_count"] if row["choice_count"] is not None else "",
                    attempt.writtenScore if attempt.writtenScore is not None else "",
                    attempt.trustScore,
                    attempt.riskLevel,
                ]
            )
        record_audit(conn, role, "csv_exported", "results.csv", f"Exported {len(export_rows)} result rows.")
        conn.commit()
        conn.close()
    return csv_response(
        "results.csv",
        ["Attempt", "Candidate", "Exam", "Profile", "Status", "Started", "Closed", "Correct", "Choices", "WrittenScore", "TrustScore", "Risk"],
        export_rows,
    )


@app.get("/api/admin/events.csv")
def export_events(authorization: str | None = Header(default=None)) -> Response:
    role = require_staff(authorization)
    with lock:
        conn = connect()
        rows = conn.execute(
            """
            SELECT e.attempt_id, a.candidate_name, e.signal, e.level, e.message, e.detail, e.wall, e.review
            FROM events e
            JOIN attempts a ON a.id = e.attempt_id
            ORDER BY e.wall DESC
            """
        ).fetchall()
        record_audit(conn, role, "csv_exported", "events.csv", f"Exported {len(rows)} event rows.")
        conn.commit()
        conn.close()
    return csv_response(
        "events.csv",
        ["Attempt", "Candidate", "Signal", "Level", "Message", "Detail", "Wall", "Review"],
        [
            [row["attempt_id"], row["candidate_name"], row["signal"], row["level"], row["message"], row["detail"], row["wall"], row["review"] or ""]
            for row in rows
        ],
    )


def _maybe_replenish_skill(skill_val: str | None) -> None:
    if not AUTO_REPLENISH_AI or not skill_val:
        return
    try:
        with lock:
            conn = connect()
            avail = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM questions WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NULL",
                    (skill_val,),
                ).fetchone()["n"]
            )
            per_sitting = get_questions_per_sitting(conn)
            overrides = load_ai_overrides(conn)
            cfg = ai_agent.resolve_ai_config(overrides)
            summary = ai_agent.provider_public_summary(overrides)
            conn.close()

        if not summary["anyConfigured"]:
            return
        ai_default = int(cfg["defaultCount"])
        threshold = min(per_sitting, ai_default) if per_sitting > 0 else ai_default
        if avail >= threshold:
            return
        batch_size = max(ai_default, threshold - avail, 1)
        _enqueue_ai_job(skill_val, batch_size, actor="auto_replenish")
    except Exception:
        return


@app.post("/api/attempts", response_model=AttemptOut)
def create_attempt(
    body: AttemptIn,
    x_proctor_client: str | None = Header(default=None),
) -> AttemptOut:
    invite_code = body.inviteCode.strip().upper() if body.inviteCode else None
    if REQUIRE_INVITE and not invite_code:
        raise HTTPException(status_code=403, detail="An invite code is required to start this assessment")
    attempt_id = f"PA-{uuid.uuid4().hex[:8].upper()}"
    candidate_token = secrets.token_urlsafe(24)
    profile_id = body.profileId
    skill_val = normalize_skill_filter(body.skill)
    limit_count: int | None = None
    candidate_name = body.candidateName.strip()
    with lock:
        conn = connect()
        try:
            if invite_code:
                invite = validate_invite_row(conn.execute("SELECT * FROM invites WHERE code = ?", (invite_code,)).fetchone())
                profile_id = invite["profile_id"]
                if "skill" in invite.keys() and invite["skill"]:
                    skill_val = invite["skill"]
                if "question_count" in invite.keys() and invite["question_count"]:
                    limit_count = int(invite["question_count"])
                if invite["candidate_name"]:
                    candidate_name = invite["candidate_name"]
            if profile_id not in PROFILES:
                raise HTTPException(status_code=400, detail="Unknown security level")
            require_real_sitting_client(profile_id, x_proctor_client)
            require_approved_id_check(conn, profile_id, body.idCheckId)
            if invite_code:
                conn.execute("UPDATE invites SET used_count = used_count + 1 WHERE code = ?", (invite_code,))
            if skill_val:
                check_info = analyze_skill_in_db(conn, skill_val)
                exact = check_info.get("exactMatch")
                canonical = check_info.get("canonicalMatch")
                if exact and isinstance(exact, dict):
                    skill_val = str(exact["skill"])
                elif canonical and isinstance(canonical, dict):
                    skill_val = str(canonical["skill"])
            duration_ms = PROFILE_DURATION_MS[profile_id]
            question_order = build_question_order(conn, attempt_id, candidate_name, skill_val, limit_count)
            conn.execute(
                """
                INSERT INTO attempts (
                  id, candidate_name, profile_id, skill, exam_title, duration_ms,
                  status, started_at, candidate_token, invite_code, question_order_json, last_heartbeat_at,
                  id_check_id, room_session_id
                )
                VALUES (?, ?, ?, ?, ?, ?, 'in_progress', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt_id,
                    candidate_name,
                    profile_id,
                    skill_val,
                    body.examTitle.strip(),
                    duration_ms,
                    now_iso(),
                    candidate_token,
                    invite_code,
                    json.dumps(question_order),
                    now_iso(),
                    body.idCheckId,
                    body.roomSessionId,
                ),
            )
            if body.roomSessionId:
                conn.execute(
                    "UPDATE room_sessions SET attempt_id = ? WHERE id = ?",
                    (attempt_id, body.roomSessionId),
                )
            conn.commit()
            attempt = load_attempt(conn, attempt_id, include_token=True)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    _maybe_replenish_skill(skill_val)
    return attempt


@app.get("/api/attempts/{attempt_id}/questions", response_model=list[QuestionOut])
def attempt_questions(
    attempt_id: str,
    authorization: str | None = Header(default=None),
    x_candidate_token: str | None = Header(default=None),
) -> list[QuestionOut]:
    is_staff = staff_signed_in(authorization)
    with lock:
        conn = connect()
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Attempt not found")
        if not is_staff:
            require_candidate(row, x_candidate_token)
        skill_filter = normalize_skill_filter(row["skill"] if "skill" in row.keys() else None)
        if skill_filter:
            q_rows = conn.execute(
                "SELECT * FROM questions WHERE LOWER(skill) = LOWER(?) ORDER BY position, id",
                (skill_filter,),
            ).fetchall()
        else:
            q_rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
        conn.close()
    by_id = {q["id"]: q for q in q_rows}
    raw_order = row["question_order_json"] if "question_order_json" in row.keys() else None
    if not raw_order:
        return [question_out(q, is_staff) for q in q_rows]
    order_items = json.loads(raw_order)
    ordered: list[QuestionOut] = []
    for item in order_items:
        qid = item.get("id")
        if qid in by_id:
            ordered.append(question_out(by_id[qid], is_staff, item.get("options")))
    return ordered


@app.get("/api/attempts", response_model=list[AttemptOut])
def list_attempts(authorization: str | None = Header(default=None)) -> list[AttemptOut]:
    require_proctor(authorization)
    with lock:
        conn = connect()
        ids = [row["id"] for row in conn.execute("SELECT id FROM attempts ORDER BY started_at DESC").fetchall()]
        attempts = [load_attempt(conn, attempt_id, include_results=True) for attempt_id in ids]
        conn.close()
    return attempts


@app.get("/api/attempts/{attempt_id}", response_model=AttemptOut)
def get_attempt(
    attempt_id: str,
    authorization: str | None = Header(default=None),
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    is_proctor = proctor_signed_in(authorization)
    with lock:
        conn = connect()
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Attempt not found")
        if not is_proctor:
            require_candidate(row, x_candidate_token)
        attempt = load_attempt(conn, attempt_id, include_shot=is_proctor, include_results=is_proctor)
        conn.close()
    return attempt


@app.post("/api/attempts/{attempt_id}/heartbeat", response_model=AttemptOut)
def heartbeat_attempt(
    attempt_id: str,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    with lock:
        conn = connect()
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token)
        if row["status"] == "in_progress":
            conn.execute("UPDATE attempts SET last_heartbeat_at = ? WHERE id = ?", (now_iso(), attempt_id))
            conn.commit()
            apply_heartbeat_watch(conn, attempt_id)
        attempt = load_attempt(conn, attempt_id)
        conn.close()
    return attempt


def _clip_shot(value: str | None) -> str | None:
    if not value or len(value) > MAX_SHOT_BYTES:
        return None
    return encrypt_shot(value)


@app.post("/api/id-checks")
def create_id_check(body: IdCheckIn) -> dict[str, object]:
    if not body.idShot or len(body.idShot) > MAX_SHOT_BYTES * 2:
        raise HTTPException(status_code=400, detail="Upload a clear photo of the PAN or Aadhaar card")
    overrides: dict[str, str] = {}
    with lock:
        conn = connect()
        overrides = load_ai_overrides(conn)
        conn.close()
    try:
        analysis = id_proof.analyze_id_proof(body.idShot, overrides)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    status = "approved" if analysis.get("ok") else "rejected"
    document_type = str(analysis.get("documentType") or "other")
    message = str(analysis.get("message") or "")
    check_id = f"ID-{uuid.uuid4().hex[:8].upper()}"
    reviewed_at = now_iso()
    with lock:
        conn = connect()
        conn.execute(
            """
            INSERT INTO id_checks (
              id, candidate_name, invite_code, id_shot, status, created_at,
              reviewed_at, reviewer, document_type, detect_reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'auto', ?, ?)
            """,
            (
                check_id,
                body.candidateName.strip(),
                body.inviteCode.strip().upper() if body.inviteCode else None,
                encrypt_shot(body.idShot),
                status,
                now_iso(),
                reviewed_at,
                document_type,
                message,
            ),
        )
        conn.commit()
        conn.close()
    return {
        "id": check_id,
        "status": status,
        "documentType": document_type,
        "message": message,
    }


@app.get("/api/id-checks/{check_id}")
def get_id_check(check_id: str) -> dict[str, object]:
    with lock:
        conn = connect()
        row = conn.execute("SELECT * FROM id_checks WHERE id = ?", (check_id,)).fetchone()
        conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail="ID check not found")
    keys = row.keys()
    return {
        "id": row["id"],
        "candidateName": row["candidate_name"],
        "status": row["status"],
        "createdAt": row["created_at"],
        "reviewedAt": row["reviewed_at"],
        "documentType": row["document_type"] if "document_type" in keys else None,
        "message": row["detect_reason"] if "detect_reason" in keys else None,
    }


@app.get("/api/staff/id-checks")
def list_id_checks(authorization: str | None = Header(default=None)) -> list[dict[str, object]]:
    require_staff(authorization)
    with lock:
        conn = connect()
        rows = conn.execute("SELECT * FROM id_checks ORDER BY created_at DESC").fetchall()
        conn.close()
    return [
        {
            "id": row["id"],
            "candidateName": row["candidate_name"],
            "inviteCode": row["invite_code"],
            "status": row["status"],
            "createdAt": row["created_at"],
            "reviewedAt": row["reviewed_at"],
            "documentType": row["document_type"] if "document_type" in row.keys() else None,
            "message": row["detect_reason"] if "detect_reason" in row.keys() else None,
            "idShot": decrypt_shot(row["id_shot"]),
        }
        for row in rows
    ]


@app.post("/api/staff/id-checks/{check_id}/review")
def review_id_check(
    check_id: str,
    body: IdReviewIn,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    role = require_staff(authorization)
    status = body.status.strip().lower()
    if status not in {"approved", "rejected"}:
        raise HTTPException(status_code=400, detail="Status must be approved or rejected")
    with lock:
        conn = connect()
        row = conn.execute("SELECT * FROM id_checks WHERE id = ?", (check_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="ID check not found")
        conn.execute(
            "UPDATE id_checks SET status = ?, reviewed_at = ?, reviewer = ? WHERE id = ?",
            (status, now_iso(), role, check_id),
        )
        record_audit(conn, role, "id_check_review", check_id, f"ID check {status}.")
        conn.commit()
        conn.close()
    return {"id": check_id, "status": status}


@app.post("/api/room-sessions")
def create_room_session() -> dict[str, str]:
    session_id = f"RM-{uuid.uuid4().hex[:8].upper()}"
    token = secrets.token_urlsafe(18)
    with lock:
        conn = connect()
        conn.execute(
            "INSERT INTO room_sessions (id, token, created_at) VALUES (?, ?, ?)",
            (session_id, token, now_iso()),
        )
        conn.commit()
        conn.close()
    return {"id": session_id, "token": token}


@app.post("/api/room-sessions/{session_id}/frame")
def post_room_frame(
    session_id: str,
    body: RoomFrameIn,
    x_room_token: str | None = Header(default=None),
) -> dict[str, object]:
    shot = _clip_shot(body.shot)
    if shot is None:
        raise HTTPException(status_code=400, detail="Room camera frame is missing or too large")
    with lock:
        conn = connect()
        row = conn.execute("SELECT * FROM room_sessions WHERE id = ?", (session_id,)).fetchone()
        if row is None or not x_room_token or not hmac.compare_digest(row["token"], x_room_token):
            conn.close()
            raise HTTPException(status_code=401, detail="Room camera session is not valid")
        conn.execute(
            "UPDATE room_sessions SET room_shot = ?, updated_at = ? WHERE id = ?",
            (shot, now_iso(), session_id),
        )
        if row["attempt_id"]:
            conn.execute(
                "UPDATE attempts SET live_room_shot = ?, live_at = ? WHERE id = ?",
                (shot, now_iso(), row["attempt_id"]),
            )
        conn.commit()
        conn.close()
    return {"ok": True}


@app.get("/api/room-sessions/{session_id}")
def get_room_session(session_id: str) -> dict[str, object]:
    with lock:
        conn = connect()
        row = conn.execute("SELECT id, room_shot, updated_at, attempt_id FROM room_sessions WHERE id = ?", (session_id,)).fetchone()
        conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail="Room camera session not found")
    fresh = False
    if row["updated_at"]:
        fresh = (now_utc() - parse_time(row["updated_at"])).total_seconds() < 8
    return {
        "id": row["id"],
        "live": fresh,
        "updatedAt": row["updated_at"],
        "attemptId": row["attempt_id"],
        "shot": decrypt_shot(row["room_shot"]) if fresh else None,
    }


@app.post("/api/attempts/{attempt_id}/live", response_model=AttemptOut)
def post_live_view(
    attempt_id: str,
    body: LiveIn,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    with lock:
        conn = connect()
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token)
        face = _clip_shot(body.faceShot)
        room = _clip_shot(body.roomShot)
        screen = _clip_shot(body.screenShot)
        conn.execute(
            """
            UPDATE attempts
            SET live_face_shot = COALESCE(?, live_face_shot),
                live_room_shot = COALESCE(?, live_room_shot),
                live_screen_shot = COALESCE(?, live_screen_shot),
                live_at = ?
            WHERE id = ?
            """,
            (face, room, screen, now_iso(), attempt_id),
        )
        conn.commit()
        attempt = load_attempt(conn, attempt_id)
        conn.close()
    return attempt


@app.post("/api/attempts/{attempt_id}/screen")
async def post_screen_chunk(
    attempt_id: str,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> dict[str, object]:
    payload = await request.body()
    if not payload or len(payload) > MAX_CLIP_BYTES:
        raise HTTPException(status_code=400, detail="Screen recording chunk is missing or too large")
    with lock:
        conn = connect()
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token)
        seq_row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS n FROM screen_chunks WHERE attempt_id = ?",
            (attempt_id,),
        ).fetchone()
        seq = int(seq_row["n"]) + 1
        folder = RECORDINGS_DIR / attempt_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"screen-{seq:04d}.webm"
        path.write_bytes(payload)
        conn.execute(
            "INSERT INTO screen_chunks (attempt_id, seq, path, created_at) VALUES (?, ?, ?, ?)",
            (attempt_id, seq, str(path), now_iso()),
        )
        conn.commit()
        conn.close()
    return {"seq": seq}


@app.post("/api/attempts/{attempt_id}/room-scan")
async def post_room_scan(
    attempt_id: str,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> dict[str, object]:
    payload = await request.body()
    if not payload or len(payload) > MAX_CLIP_BYTES:
        raise HTTPException(status_code=400, detail="Room scan is missing or too large")
    with lock:
        conn = connect()
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token)
        folder = RECORDINGS_DIR / attempt_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "room-scan.webm"
        path.write_bytes(payload)
        conn.execute("UPDATE attempts SET room_scan_path = ? WHERE id = ?", (str(path), attempt_id))
        conn.commit()
        conn.close()
    return {"ok": True}


@app.get("/api/attempts/{attempt_id}/screen/{seq}")
def get_screen_chunk(
    attempt_id: str,
    seq: int,
    authorization: str | None = Header(default=None),
) -> Response:
    require_proctor(authorization)
    with lock:
        conn = connect()
        row = conn.execute(
            "SELECT path FROM screen_chunks WHERE attempt_id = ? AND seq = ?",
            (attempt_id, seq),
        ).fetchone()
        conn.close()
    if row is None or not Path(row["path"]).is_file():
        raise HTTPException(status_code=404, detail="Screen recording chunk not found")
    return Response(Path(row["path"]).read_bytes(), media_type="video/webm")


@app.get("/api/attempts/{attempt_id}/room-scan")
def get_room_scan(attempt_id: str, authorization: str | None = Header(default=None)) -> Response:
    require_proctor(authorization)
    with lock:
        conn = connect()
        row = conn.execute("SELECT room_scan_path FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        conn.close()
    if row is None or not row["room_scan_path"] or not Path(row["room_scan_path"]).is_file():
        raise HTTPException(status_code=404, detail="Room scan not found")
    return Response(Path(row["room_scan_path"]).read_bytes(), media_type="video/webm")


@app.put("/api/attempts/{attempt_id}/answers", response_model=AttemptOut)
def save_answers(
    attempt_id: str,
    body: AnswersIn,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    with lock:
        conn = connect()
        close_if_expired(conn, attempt_id)
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token)
        if row["status"] != "in_progress":
            conn.close()
            raise HTTPException(status_code=409, detail="Attempt is already closed")
        apply_heartbeat_watch(conn, attempt_id)
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if "paused_at" in row.keys() and row["paused_at"]:
            conn.close()
            raise HTTPException(status_code=409, detail="Exam is currently paused by the proctor")
        if "heartbeat_lost_at" in row.keys() and row["heartbeat_lost_at"]:
            conn.close()
            raise HTTPException(status_code=409, detail="Exam is paused because the session server lost contact")
        if now_utc() > deadline_for(row):
            conn.close()
            raise HTTPException(status_code=409, detail="The server deadline has passed")
        conn.execute("UPDATE attempts SET answers_json = ? WHERE id = ?", (json.dumps(body.answers), attempt_id))
        conn.commit()
        attempt = load_attempt(conn, attempt_id)
        conn.close()
    return attempt


@app.post("/api/attempts/{attempt_id}/events", response_model=AttemptOut)
def add_event(
    attempt_id: str,
    body: EventIn,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    if not body.id.strip() or not body.signal.strip() or not body.level.strip():
        raise HTTPException(status_code=400, detail="Event id, signal, and level are required")
    raw_shot = body.shot if body.shot and len(body.shot) <= MAX_SHOT_BYTES else None
    stored_shot = encrypt_shot(raw_shot)
    with lock:
        conn = connect()
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token)
        conn.execute(
            """
            INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall, shot)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (id) DO NOTHING
            """,
            (body.id, attempt_id, body.signal, body.level, body.message, body.detail, body.at, body.wall, stored_shot),
        )
        conn.commit()
        attempt = load_attempt(conn, attempt_id)
        conn.close()
    return attempt


@app.post("/api/attempts/{attempt_id}/events/{event_id}/review", response_model=AttemptOut)
def review_event(
    attempt_id: str,
    event_id: str,
    body: ReviewIn,
    authorization: str | None = Header(default=None),
) -> AttemptOut:
    role = require_proctor(authorization)
    if body.status not in {"reviewed", "dismissed"}:
        raise HTTPException(status_code=400, detail="Review must be reviewed or dismissed")
    with lock:
        conn = connect()
        row = conn.execute(
            "SELECT id, signal FROM events WHERE id = ? AND attempt_id = ?",
            (event_id, attempt_id),
        ).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Event not found")
        conn.execute("UPDATE events SET review = ? WHERE id = ?", (body.status, event_id))
        record_audit(conn, role, f"event_{body.status}", attempt_id, f"Event {row['signal']} ({event_id}) marked {body.status}.")
        conn.commit()
        attempt = load_attempt(conn, attempt_id, include_shot=True, include_results=True)
        conn.close()
    return attempt


@app.post("/api/attempts/{attempt_id}/command", response_model=AttemptOut)
def proctor_command(
    attempt_id: str,
    body: CommandIn,
    authorization: str | None = Header(default=None),
) -> AttemptOut:
    role = require_proctor(authorization)
    action = body.action.strip().lower()
    if action not in {"warn", "pause", "resume", "extend", "terminate"}:
        raise HTTPException(status_code=400, detail="Unsupported proctor command")
    with lock:
        conn = connect()
        close_if_expired(conn, attempt_id)
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Attempt not found")
        if row["status"] != "in_progress":
            conn.close()
            raise HTTPException(status_code=409, detail="Attempt is already closed")

        now = now_utc()
        now_str = now.isoformat()
        wall_ms = int(now.timestamp() * 1000)

        if action == "warn":
            msg = (body.message or "Please focus strictly on the exam screen.").strip()
            conn.execute(
                "UPDATE attempts SET proctor_message = ?, proctor_message_at = ? WHERE id = ?",
                (msg, now_str, attempt_id),
            )
            conn.execute(
                "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (f"proctor_warning-{wall_ms}", attempt_id, "proctor_warning", "nudge", msg, f"Proctor notice: {msg}", wall_ms),
            )
            record_audit(conn, role, "proctor_warn", attempt_id, msg)
        elif action == "pause":
            if not row["paused_at"]:
                conn.execute("UPDATE attempts SET paused_at = ? WHERE id = ?", (now_str, attempt_id))
                conn.execute(
                    "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                    (f"proctor_paused-{wall_ms}", attempt_id, "proctor_paused", "log", "Exam paused by proctor.", "Sitting paused by live proctor.", wall_ms),
                )
                record_audit(conn, role, "proctor_pause", attempt_id, "Paused candidate sitting.")
        elif action == "resume":
            if row["paused_at"]:
                paused_ms = max(0, int((now - parse_time(row["paused_at"])).total_seconds() * 1000))
                conn.execute(
                    "UPDATE attempts SET paused_at = NULL, extra_ms = COALESCE(extra_ms, 0) + ? WHERE id = ?",
                    (paused_ms, attempt_id),
                )
                conn.execute(
                    "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                    (f"proctor_resumed-{wall_ms}", attempt_id, "proctor_resumed", "log", "Exam resumed by proctor.", f"Sitting resumed (+{round(paused_ms / 1000)}s pause restored).", wall_ms),
                )
                record_audit(conn, role, "proctor_resume", attempt_id, f"Resumed after {round(paused_ms / 1000)}s.")
        elif action == "extend":
            added_ms = body.minutes * 60 * 1000
            conn.execute(
                "UPDATE attempts SET extra_ms = COALESCE(extra_ms, 0) + ? WHERE id = ?",
                (added_ms, attempt_id),
            )
            conn.execute(
                "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (f"proctor_extended-{wall_ms}", attempt_id, "proctor_extended", "log", f"Proctor added {body.minutes} min.", f"Granted {body.minutes} extra minutes.", wall_ms),
            )
            record_audit(conn, role, "proctor_extend", attempt_id, f"Added {body.minutes} minutes.")
        elif action == "terminate":
            reason = (body.message or "Terminated by proctor review.").strip()
            answers = json.loads(row["answers_json"] or "{}")
            q_order = row["question_order_json"] if "question_order_json" in row.keys() else None
            correct, choice_count = score_answers(conn, answers, q_order)
            conn.execute(
                """
                UPDATE attempts
                SET status = 'terminated', submitted_at = ?, paused_at = NULL,
                    terminated_reason = ?, correct = ?, choice_count = ?
                WHERE id = ?
                """,
                (now_str, reason, correct, choice_count, attempt_id),
            )
            conn.execute(
                "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (f"proctor_terminated-{wall_ms}", attempt_id, "proctor_terminated", "flag", "Sitting terminated by proctor.", reason, wall_ms),
            )
            record_audit(conn, role, "proctor_terminate", attempt_id, reason)

        conn.commit()
        attempt = load_attempt(conn, attempt_id, include_shot=True, include_results=True)
        conn.close()
    return attempt


@app.post("/api/attempts/{attempt_id}/grade", response_model=AttemptOut)
def grade_attempt(
    attempt_id: str,
    body: GradeIn,
    authorization: str | None = Header(default=None),
) -> AttemptOut:
    role = require_proctor(authorization)
    cleaned: dict[str, float] = {}
    for qid, score in body.writtenScores.items():
        if score < 0 or score > 10:
            raise HTTPException(status_code=400, detail="Written score must be between 0 and 10")
        cleaned[qid] = round(float(score), 2)
    with lock:
        conn = connect()
        row = conn.execute("SELECT id FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Attempt not found")
        conn.execute(
            "UPDATE attempts SET written_scores_json = ? WHERE id = ?",
            (json.dumps(cleaned), attempt_id),
        )
        record_audit(conn, role, "attempt_graded", attempt_id, f"Written scores updated: {cleaned}")
        conn.commit()
        attempt = load_attempt(conn, attempt_id, include_shot=True, include_results=True)
        conn.close()
    return attempt


@app.post("/api/attempts/{attempt_id}/submit", response_model=AttemptOut)
def submit_attempt(
    attempt_id: str,
    body: AnswersIn,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    with lock:
        conn = connect()
        close_if_expired(conn, attempt_id)
        row = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token)
        if row["status"] != "in_progress":
            attempt = load_attempt(conn, attempt_id)
            conn.close()
            return attempt
        late = now_utc() > deadline_for(row)
        answers = json.loads(row["answers_json"] or "{}") if late else body.answers
        q_order = row["question_order_json"] if "question_order_json" in row.keys() else None
        correct, choice_count = score_answers(conn, answers, q_order)
        conn.execute(
            """
            UPDATE attempts
            SET answers_json = ?, status = ?, submitted_at = ?, paused_at = NULL, correct = ?, choice_count = ?
            WHERE id = ?
            """,
            (json.dumps(answers), "expired" if late else "submitted", now_iso(), correct, choice_count, attempt_id),
        )
        conn.commit()
        attempt = load_attempt(conn, attempt_id)
        conn.close()
    return attempt


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=SERVER_HOST, port=SERVER_PORT)
