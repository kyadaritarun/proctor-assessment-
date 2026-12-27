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
import sys
import time
import uuid
from collections import OrderedDict, defaultdict
from contextlib import asynccontextmanager, contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Condition, Lock, Thread

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

import ai_agent
import id_proof
import security

try:
    from cryptography.fernet import Fernet, InvalidToken, MultiFernet
except ImportError:  # pragma: no cover - optional fallback if cryptography is absent
    Fernet = None  # type: ignore[assignment]
    MultiFernet = None  # type: ignore[assignment]
    InvalidToken = Exception  # type: ignore[assignment]

try:
    import psycopg2
    import psycopg2.extensions
    import psycopg2.extras
    import psycopg2.pool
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
APP_URL = os.environ.get("PROCTOR_APP_URL", "").strip()
SIGNING_SECRET = security.load_signing_secret(Path(__file__).with_name(".signing.key"))
DESKTOP_HMAC_SECRET = os.environ.get("PROCTOR_DESKTOP_SECRET", "").strip()
STRICT_SIGNED_INVITES = env_bool("PROCTOR_STRICT_SIGNED_INVITES", False)
STRICT_ONBOARDING = env_bool("PROCTOR_STRICT_ONBOARDING", False)
AUTO_LOCK_STRIKES = env_bool("PROCTOR_AUTO_LOCK_STRIKES", True)
MAX_OFFLINE_GRACE_MS = max(0, env_int("PROCTOR_MAX_OFFLINE_GRACE_MS", 20_000))
PROFILE_MAX_STRIKES = {"hiring": 5, "senior": 6, "licensure": 3}
RATE_LIMITER = security.SlidingRateLimiter()

REQUIRE_INVITE = env_bool("PROCTOR_REQUIRE_INVITE", False)
REQUIRE_DESKTOP = env_bool("PROCTOR_REQUIRE_DESKTOP", False)
REQUIRE_ID_CHECK = env_bool("PROCTOR_REQUIRE_ID_CHECK", True)
HEARTBEAT_STALE_SEC = max(8, env_int("PROCTOR_HEARTBEAT_STALE_SEC", 15))
MAX_CLIP_BYTES = env_int("PROCTOR_MAX_CLIP_BYTES", 8_000_000)
RECORDINGS_DIR = Path(__file__).with_name("recordings")
SESSION_TTL_HOURS = max(1, env_int("PROCTOR_SESSION_TTL_HOURS", 12))
LOGIN_MAX_ATTEMPTS = max(3, env_int("PROCTOR_LOGIN_MAX_ATTEMPTS", 10))
LOGIN_WINDOW_SEC = max(30, env_int("PROCTOR_LOGIN_WINDOW_SEC", 300))
INVITE_RATE_LIMIT = max(10, env_int("PROCTOR_INVITE_RATE_LIMIT", 20))
CANDIDATE_FLOW_RATE_LIMIT = max(20, env_int("PROCTOR_CANDIDATE_FLOW_RATE_LIMIT", 200))
ENCRYPT_SNAPSHOTS = env_bool("PROCTOR_ENCRYPT_SNAPSHOTS", True)
QUESTIONS_PER_ATTEMPT_DEFAULT = max(0, env_int("PROCTOR_QUESTIONS_PER_ATTEMPT", 30))
AUTO_REPLENISH_AI = env_bool("PROCTOR_AI_AUTO_REPLENISH", True)
SERVER_HOST = os.environ.get("HOST") or os.environ.get("PROCTOR_HOST", "127.0.0.1")
SERVER_PORT = env_int("PORT", env_int("PROCTOR_PORT", 8000))
DB_POOL_MIN = max(1, env_int("PROCTOR_DB_POOL_MIN", 2))
DB_POOL_MAX = max(DB_POOL_MIN, env_int("PROCTOR_DB_POOL_MAX", 32))
CORS_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("PROCTOR_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if origin.strip()
]

_SQLITE_LOCK = Lock()
lock = _SQLITE_LOCK
_LOGIN_LOCK = Lock()
_POOL_LOCK = Lock()
_SESSION_CACHE_LOCK = Lock()
_DECRYPT_CACHE_LOCK = Lock()
_AI_THREAD_LOCK = Lock()
_PG_POOL = None
_PG_POOL_SIG: tuple[str, int, str, str, str, str] | None = None
_SESSION_CACHE: dict[tuple[str, str], tuple[str, float, float]] = {}
_LAST_SESSION_PURGE_AT = 0.0
_DECRYPT_CACHE: OrderedDict[tuple[int, str], str | None] = OrderedDict()
_DECRYPT_CACHE_MAX = 256
_login_attempts: dict[str, list[float]] = defaultdict(list)
AI_HTTP_POST = None  # Injectable transport for unit tests
_active_ai_threads: list[Thread] = []


def _fernet_from_secret(raw_key: str) -> Fernet:  # type: ignore[valid-type]
    try:
        return Fernet(raw_key.encode("utf-8"))
    except Exception:
        digest = hashlib.sha256(raw_key.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))


def _build_fernet():  # type: ignore[no-untyped-def]
    if not ENCRYPT_SNAPSHOTS or Fernet is None:
        return None
    raw_key = os.environ.get("PROCTOR_STORAGE_ENCRYPTION_KEY", "").strip()
    ciphers: list[Fernet] = []  # type: ignore[valid-type]
    if raw_key:
        ciphers.append(_fernet_from_secret(raw_key))
    if KEY_PATH.is_file():
        saved = KEY_PATH.read_bytes().strip()
        if saved and saved.decode("ascii", errors="ignore") != raw_key:
            try:
                ciphers.append(Fernet(saved))
            except Exception:
                pass
    if len(ciphers) == 1:
        return ciphers[0]
    if len(ciphers) > 1 and MultiFernet is not None:
        return MultiFernet(ciphers)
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
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    cache_key = (id(_CIPHER), digest)
    with _DECRYPT_CACHE_LOCK:
        if cache_key in _DECRYPT_CACHE:
            _DECRYPT_CACHE.move_to_end(cache_key)
            return _DECRYPT_CACHE[cache_key]
    try:
        plain: str | None = _CIPHER.decrypt(value[4:].encode("ascii")).decode("utf-8")
    except InvalidToken:
        plain = None
    with _DECRYPT_CACHE_LOCK:
        _DECRYPT_CACHE[cache_key] = plain
        _DECRYPT_CACHE.move_to_end(cache_key)
        while len(_DECRYPT_CACHE) > _DECRYPT_CACHE_MAX:
            _DECRYPT_CACHE.popitem(last=False)
    return plain


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        import anyio.to_thread

        limiter = anyio.to_thread.current_default_thread_limiter()
        if limiter.total_tokens < 64:
            limiter.total_tokens = 64
    except Exception:
        pass
    init_db()
    if env_bool("PROCTOR_OCR_WARMUP", True) and not FORCE_SQLITE and "unittest" not in sys.modules:
        Thread(target=id_proof.warmup_ocr_engine, daemon=True).start()
    yield
    _close_pg_pool()


app = FastAPI(title="Proctor Assessment", lifespan=lifespan)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), payment=(), usb=()")
    if request.url.path.startswith("/api/") and not request.url.path.endswith("/stream"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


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

    def __init__(self, raw_conn, pool=None) -> None:  # type: ignore[no-untyped-def]
        self._raw = raw_conn
        self._pool = pool
        self._closed = False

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
        if self._closed:
            return
        self._closed = True
        if self._pool is None:
            self._raw.close()
            return
        broken = bool(getattr(self._raw, "closed", 0))
        if not broken:
            try:
                info = getattr(self._raw, "info", None)
                tx = info.transaction_status if info is not None else None
                if tx is not None and psycopg2 is not None and tx != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
                    self._raw.rollback()
            except Exception:
                broken = True
        try:
            self._pool.putconn(self._raw, close=broken)
        except Exception:
            try:
                self._raw.close()
            except Exception:
                pass


def _close_pg_pool() -> None:
    global _PG_POOL, _PG_POOL_SIG
    with _POOL_LOCK:
        if _PG_POOL is not None:
            try:
                _PG_POOL.closeall()
            except Exception:
                pass
            _PG_POOL = None
            _PG_POOL_SIG = None


def _get_pg_pool():  # type: ignore[no-untyped-def]
    global _PG_POOL, _PG_POOL_SIG
    sig = (DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD, DB_SCHEMA)
    with _POOL_LOCK:
        if _PG_POOL is not None and _PG_POOL_SIG == sig:
            return _PG_POOL
        if _PG_POOL is not None:
            try:
                _PG_POOL.closeall()
            except Exception:
                pass
            _PG_POOL = None
        pool_cls = getattr(psycopg2, "pool", None)
        if pool_cls is None:
            return None
        _PG_POOL = pool_cls.ThreadedConnectionPool(
            DB_POOL_MIN,
            DB_POOL_MAX,
            host=DB_HOST,
            port=DB_PORT,
            dbname=DB_NAME,
            user=DB_USER,
            password=DB_PASSWORD,
            options=f"-c search_path={DB_SCHEMA},public",
            cursor_factory=psycopg2.extras.RealDictCursor,
            connect_timeout=8,
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=3,
        )
        _PG_POOL_SIG = sig
        return _PG_POOL


def db_guard():  # type: ignore[no-untyped-def]
    # PostgreSQL handles concurrent reads/writes via MVCC; only SQLite needs a Python mutex.
    return nullcontext() if use_postgres() else _SQLITE_LOCK


def connect():  # type: ignore[no-untyped-def]
    if use_postgres():
        pool = _get_pg_pool()
        if pool is not None:
            raw = pool.getconn()
            if getattr(raw, "closed", 0):
                try:
                    pool.putconn(raw, close=True)
                except Exception:
                    pass
                raw = pool.getconn()
            return PgConnection(raw, pool=pool)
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


@contextmanager
def open_db():  # type: ignore[no-untyped-def]
    with db_guard():
        conn = connect()
        try:
            yield conn
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()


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
    with open_db() as conn:
        is_pg = isinstance(conn, PgConnection)
        if is_pg:
            conn.execute("SELECT pg_advisory_lock(7249101)")
        try:
            if is_pg:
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
                CREATE TABLE IF NOT EXISTS used_nonces (
                  nonce TEXT PRIMARY KEY,
                  kind TEXT NOT NULL,
                  used_at TEXT NOT NULL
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
            ensure_column(conn, "id_checks", "check_token", "TEXT")
            ensure_column(conn, "invites", "revoked", "INTEGER NOT NULL DEFAULT 0")
            ensure_column(conn, "attempts", "candidate_ua_hash", "TEXT")
            ensure_column(conn, "attempts", "offline_grace_ms", "BIGINT NOT NULL DEFAULT 0")
            conn.executescript(
                """
                CREATE INDEX IF NOT EXISTS idx_attempts_status_started ON attempts(status, started_at DESC);
                CREATE INDEX IF NOT EXISTS idx_attempts_id_check ON attempts(id_check_id);
                CREATE INDEX IF NOT EXISTS idx_questions_lower_skill_pos ON questions(LOWER(skill), position, id);
                CREATE INDEX IF NOT EXISTS idx_questions_assigned_skill ON questions(assigned_to, LOWER(skill));
                CREATE INDEX IF NOT EXISTS idx_events_attempt_level ON events(attempt_id, level, review);
                CREATE INDEX IF NOT EXISTS idx_sessions_created ON sessions(created_at);
                CREATE INDEX IF NOT EXISTS idx_id_checks_created ON id_checks(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_ai_jobs_created ON ai_jobs(created_at DESC);
                """
            )
            RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
            purge_snapshots(conn)
            purge_recordings(conn)
            purge_expired_sessions(conn)
            conn.commit()
        finally:
            if is_pg:
                try:
                    conn.execute("SELECT pg_advisory_unlock(7249101)")
                except Exception:
                    pass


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


def require_real_sitting_client(
    profile_id: str,
    client_header: str | None,
    request: Request | None = None,
) -> None:
    if not REQUIRE_DESKTOP or profile_id == "practice":
        return
    if request is not None and DESKTOP_HMAC_SECRET:
        ok = security.verify_desktop_attestation(
            DESKTOP_HMAC_SECRET,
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


def require_approved_id_check(
    conn: sqlite3.Connection,
    profile_id: str,
    id_check_id: str | None,
    candidate_name: str | None = None,
) -> None:
    if not REQUIRE_ID_CHECK or profile_id == "practice":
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


_ATTEMPT_META_COLS = (
    "id, candidate_name, profile_id, skill, exam_title, duration_ms, status, started_at, "
    "submitted_at, correct, choice_count, answers_json, written_scores_json, candidate_token, "
    "invite_code, question_order_json, paused_at, extra_ms, proctor_message, proctor_message_at, "
    "terminated_reason, last_heartbeat_at, heartbeat_lost_at, live_at, id_check_id, "
    "room_session_id, room_scan_path, candidate_ua_hash, offline_grace_ms"
)


def apply_heartbeat_watch(conn: sqlite3.Connection, attempt_id: str, row=None) -> bool:  # type: ignore[no-untyped-def]
    if row is None:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None or row["status"] != "in_progress":
        return False
    keys = row.keys()
    if "paused_at" in keys and row["paused_at"]:
        return False
    last = row["last_heartbeat_at"] if "last_heartbeat_at" in keys and row["last_heartbeat_at"] else row["started_at"]
    age = (now_utc() - parse_time(last)).total_seconds()
    lost = row["heartbeat_lost_at"] if "heartbeat_lost_at" in keys else None
    if age >= HEARTBEAT_STALE_SEC and not lost:
        now_dt = now_utc()
        conn.execute("UPDATE attempts SET heartbeat_lost_at = ? WHERE id = ?", (now_dt.isoformat(), attempt_id))
        wall_ms = int(now_dt.timestamp() * 1000)
        conn.execute(
            "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?) ON CONFLICT (id) DO NOTHING",
            (f"network_disconnect-{wall_ms}", attempt_id, "network_disconnect", "nudge", "Session heartbeat interrupted.", "Browser lost connection to session server.", wall_ms),
        )
        conn.commit()
        return True
    if age < HEARTBEAT_STALE_SEC and lost:
        raw_lost_ms = max(0, int((now_utc() - parse_time(lost)).total_seconds() * 1000))
        used_grace = int(row["offline_grace_ms"] or 0) if "offline_grace_ms" in keys else 0
        allowed_extra = max(0, min(raw_lost_ms, MAX_OFFLINE_GRACE_MS - used_grace))
        conn.execute(
            "UPDATE attempts SET heartbeat_lost_at = NULL, extra_ms = COALESCE(extra_ms, 0) + ?, offline_grace_ms = COALESCE(offline_grace_ms, 0) + ? WHERE id = ?",
            (allowed_extra, allowed_extra, attempt_id),
        )
        conn.commit()
        return True
    return False


def choice_key(conn: sqlite3.Connection, allowed_ids: set[str] | None = None) -> dict[str, str]:
    if allowed_ids is not None:
        if not allowed_ids:
            return {}
        ids = list(allowed_ids)
        placeholders = ", ".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT id, answer FROM questions WHERE kind = 'choice' AND answer IS NOT NULL AND answer != '' AND id IN ({placeholders})",
            tuple(ids),
        ).fetchall()
        return {row["id"]: row["answer"] for row in rows}
    rows = conn.execute(
        "SELECT id, answer FROM questions WHERE kind = 'choice' AND answer IS NOT NULL AND answer != ''"
    ).fetchall()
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


def _session_cache_scope() -> str:
    return f"pg:{DB_HOST}:{DB_PORT}:{DB_NAME}:{DB_SCHEMA}" if use_postgres() else f"sqlite:{DB_PATH}"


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

    with open_db() as conn:
        if now_mono - _LAST_SESSION_PURGE_AT >= 60.0:
            purge_expired_sessions(conn)
            conn.commit()
            _LAST_SESSION_PURGE_AT = now_mono
        row = conn.execute("SELECT token, created_at, role FROM sessions WHERE token = ?", (token,)).fetchone()

    if row is None or not hmac.compare_digest(row["token"], token):
        with _SESSION_CACHE_LOCK:
            _SESSION_CACHE.pop(cache_key, None)
        raise HTTPException(status_code=401, detail="Staff sign-in required")
    expires_at = parse_time(row["created_at"]) + timedelta(hours=SESSION_TTL_HOURS)
    if now_utc() > expires_at:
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
    effective_limit = limit_count if (limit_count is not None and limit_count > 0) else get_questions_per_sitting(conn)
    rng = random.Random(attempt_id)
    assigned_at = now_iso()

    if isinstance(conn, PgConnection):
        limit_clause = "LIMIT ?" if effective_limit > 0 else ""
        if skill_filter:
            params: list[object] = [skill_filter]
            if effective_limit > 0:
                params.append(effective_limit)
            params.extend([candidate_name, attempt_id, assigned_at])
            claimed = conn.execute(
                f"""
                WITH picked AS (
                    SELECT id
                    FROM questions
                    WHERE LOWER(skill) = LOWER(?) AND assigned_to IS NULL
                    ORDER BY RANDOM()
                    {limit_clause}
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE questions AS q
                SET assigned_to = ?, assigned_attempt_id = ?, assigned_at = ?
                FROM picked
                WHERE q.id = picked.id
                RETURNING q.id, q.kind, q.options_json
                """,
                tuple(params),
            ).fetchall()
        else:
            params = []
            if effective_limit > 0:
                params.append(effective_limit)
            params.extend([candidate_name, attempt_id, assigned_at])
            claimed = conn.execute(
                f"""
                WITH picked AS (
                    SELECT id
                    FROM questions
                    WHERE assigned_to IS NULL
                    ORDER BY RANDOM()
                    {limit_clause}
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE questions AS q
                SET assigned_to = ?, assigned_attempt_id = ?, assigned_at = ?
                FROM picked
                WHERE q.id = picked.id
                RETURNING q.id, q.kind, q.options_json
                """,
                tuple(params),
            ).fetchall()

        if not claimed:
            if skill_filter:
                total_rows = int(
                    conn.execute("SELECT COUNT(*) AS n FROM questions WHERE LOWER(skill) = LOWER(?)", (skill_filter,)).fetchone()["n"]
                )
            else:
                total_rows = int(conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"])
            if total_rows == 0:
                raise HTTPException(
                    status_code=400,
                    detail=f"No questions found for skill '{skill_filter}'" if skill_filter else "Question bank is empty.",
                )
            target = f"for skill '{skill_filter}'" if skill_filter else "in the Question Bank"
            raise HTTPException(
                status_code=409,
                detail=f"All questions {target} have already been assigned to other students. Upload new Q&As or reset assignments in #/admin.",
            )

        order: list[dict[str, object]] = []
        for row in claimed:
            opt_ids = [opt["id"] for opt in json.loads(row["options_json"] or "[]")]
            if row["kind"] == "choice":
                rng.shuffle(opt_ids)
            order.append({"id": row["id"], "options": opt_ids})
        return order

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

    shuffled_rows = list(rows)
    rng.shuffle(shuffled_rows)
    pool_limit = effective_limit if effective_limit > 0 else len(shuffled_rows)

    order = []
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
    onboardingToken: str | None = None


class OnboardingAttestIn(BaseModel):
    candidateName: str = Field(min_length=1, max_length=80)
    profileId: str = "hiring"
    inviteCode: str | None = None
    skill: str | None = None
    idCheckId: str | None = None
    checkToken: str | None = None
    roomSessionId: str | None = None
    roomToken: str | None = None
    faceMatched: bool = False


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


class BulkInviteItemIn(BaseModel):
    candidateName: str | None = None
    profileId: str | None = None
    skill: str | None = None
    questionCount: int | None = Field(default=None, ge=1, le=200)
    maxUses: int | None = Field(default=None, ge=1, le=100)
    expiresHours: int | None = Field(default=None, ge=1, le=720)


class BulkInvitesIn(BaseModel):
    count: int | None = Field(default=None, ge=1, le=500)
    prefix: str | None = Field(default=None, max_length=60)
    profileId: str = "hiring"
    skill: str | None = None
    questionCount: int | None = Field(default=None, ge=1, le=200)
    maxUses: int = Field(default=1, ge=1, le=100)
    expiresHours: int = Field(default=72, ge=1, le=720)
    items: list[BulkInviteItemIn] = Field(default_factory=list, max_length=500)


class SettingsIn(BaseModel):
    questionsPerSitting: int = Field(default=0, ge=0, le=200)


class ReleaseQuestionsIn(BaseModel):
    skill: str | None = None
    questionId: str | None = None


class SkillPrepareIn(BaseModel):
    skill: str = Field(min_length=1, max_length=60)
    needed: int = Field(default=1, ge=1, le=50)
    inviteCode: str | None = None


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
    code: str = Field(min_length=3, max_length=512)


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
    idCheckId: str | None = None
    examTitle: str
    durationMs: int
    status: str
    startedAt: str
    submittedAt: str | None
    correct: int | None
    choiceCount: int | None
    writtenScore: float | None = None
    writtenScores: dict[str, float] = Field(default_factory=dict)
    answeredCount: int = 0
    wrongCount: int = 0
    writtenCount: int = 0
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
    encryptedShotsLocked: bool = False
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
    raw_order = row["question_order_json"] if "question_order_json" in keys else None
    ordered_ids: list[str] = []
    if raw_order:
        try:
            for item in json.loads(raw_order):
                if isinstance(item, dict) and item.get("id"):
                    ordered_ids.append(str(item["id"]))
        except Exception:
            ordered_ids = []

    if ordered_ids:
        placeholders = ", ".join("?" for _ in ordered_ids)
        q_rows = conn.execute(
            f"SELECT * FROM questions WHERE id IN ({placeholders})",
            tuple(ordered_ids),
        ).fetchall()
    else:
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
    for qid in ordered_ids:
        if qid in by_id:
            ordered_rows.append(by_id[qid])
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


def close_if_expired(conn: sqlite3.Connection, attempt_id: str, row=None) -> bool:  # type: ignore[no-untyped-def]
    if row is None:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None or row["status"] != "in_progress":
        return False
    if "paused_at" in row.keys() and row["paused_at"]:
        return False
    if "heartbeat_lost_at" in row.keys() and row["heartbeat_lost_at"]:
        return False
    if now_utc() <= deadline_for(row):
        return False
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
    return True


def close_expired_in_progress(conn: sqlite3.Connection) -> None:
    active_rows = conn.execute(
        f"""
        SELECT {_ATTEMPT_META_COLS}
        FROM attempts
        WHERE status = 'in_progress' AND paused_at IS NULL AND heartbeat_lost_at IS NULL
        """
    ).fetchall()
    if not active_rows:
        return
    now = now_utc()
    expired_rows = [row for row in active_rows if now > deadline_for(row)]
    if not expired_rows:
        return
    key = choice_key(conn)
    closed_at = now_iso()
    for row in expired_rows:
        answers = json.loads(row["answers_json"] or "{}")
        q_order = row["question_order_json"] if "question_order_json" in row.keys() else None
        allowed_ids: set[str] | None = None
        if q_order:
            try:
                items = json.loads(q_order)
                allowed_ids = {str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")}
            except Exception:
                allowed_ids = None
        scoped = {qid: expected for qid, expected in key.items() if allowed_ids is None or qid in allowed_ids}
        correct = sum(1 for qid, expected in scoped.items() if answers.get(qid) == expected)
        conn.execute(
            """
            UPDATE attempts
            SET status = 'expired', submitted_at = ?, correct = ?, choice_count = ?
            WHERE id = ?
            """,
            (closed_at, correct, len(scoped), row["id"]),
        )
    conn.commit()


def _attempt_counts(
    row,
    answers: dict[str, str],
    q_meta: dict[str, tuple[str, str, str]],
    q_by_skill: dict[str, list[str]],
    all_q_ids: list[str],
) -> tuple[int, int, int]:
    answered_count = sum(1 for val in answers.values() if str(val).strip())
    qids: list[str] = []
    raw_order = row["question_order_json"] if "question_order_json" in row.keys() else None
    if raw_order:
        try:
            for item in json.loads(raw_order):
                if isinstance(item, dict) and item.get("id"):
                    qid = str(item["id"])
                    if qid in q_meta:
                        qids.append(qid)
        except Exception:
            qids = []
    if not qids:
        skill_filter = normalize_skill_filter(row["skill"] if "skill" in row.keys() else None)
        qids = q_by_skill.get(skill_filter.lower(), []) if skill_filter else all_q_ids
    written_count = sum(1 for qid in qids if q_meta[qid][0] == "written")
    wrong_count = 0
    if row["status"] != "in_progress":
        for qid in qids:
            kind, expected, _ = q_meta[qid]
            if kind != "choice":
                continue
            given = str(answers.get(qid, "")).strip()
            if given and expected and given != expected:
                wrong_count += 1
    return answered_count, wrong_count, written_count


def _list_attempt_summaries(conn: sqlite3.Connection, limit: int | None = 250) -> list[AttemptOut]:
    close_expired_in_progress(conn)
    if limit is not None:
        rows = conn.execute(
            f"""
            SELECT {_ATTEMPT_META_COLS}
            FROM attempts
            ORDER BY started_at DESC
            LIMIT ?
            """,
            (max(1, min(limit, 1000)),),
        ).fetchall()
    else:
        rows = conn.execute(
            f"""
            SELECT {_ATTEMPT_META_COLS}
            FROM attempts
            ORDER BY started_at DESC
            """
        ).fetchall()
    if not rows:
        return []

    attempt_ids = [str(r["id"]) for r in rows]
    placeholders = ", ".join("?" for _ in attempt_ids)
    ev_rows = conn.execute(
        f"SELECT attempt_id, signal, level, review FROM events WHERE attempt_id IN ({placeholders})",
        tuple(attempt_ids),
    ).fetchall()
    events_by_attempt: dict[str, list[dict[str, object]]] = defaultdict(list)
    for ev in ev_rows:
        events_by_attempt[str(ev["attempt_id"])].append(
            {
                "signal": ev["signal"],
                "level": ev["level"],
                "review": ev["review"],
            }
        )

    q_rows = conn.execute("SELECT id, kind, answer, skill FROM questions ORDER BY position, id").fetchall()
    q_meta: dict[str, tuple[str, str, str]] = {}
    q_by_skill: dict[str, list[str]] = defaultdict(list)
    all_q_ids: list[str] = []
    for qr in q_rows:
        qid = str(qr["id"])
        skill_key = str(qr["skill"] or "General").strip().lower()
        q_meta[qid] = (str(qr["kind"]), str(qr["answer"] or "").strip(), skill_key)
        q_by_skill[skill_key].append(qid)
        all_q_ids.append(qid)

    now = now_utc()
    server_now = now.isoformat()
    out: list[AttemptOut] = []
    for row in rows:
        aid = str(row["id"])
        keys = row.keys()
        ev_list = events_by_attempt.get(aid, [])
        open_flags = sum(1 for ev in ev_list if ev["level"] in FLAG_LEVELS and not ev["review"])
        flag_count = sum(1 for ev in ev_list if ev["level"] in FLAG_LEVELS)
        left_count = sum(1 for ev in ev_list if ev["signal"] == "left_exam")
        trust_score, risk_level = compute_trust_score(ev_list)
        written_scores: dict[str, float] = (
            json.loads(row["written_scores_json"] or "{}") if "written_scores_json" in keys else {}
        )
        written_total = round(sum(float(v) for v in written_scores.values()), 2) if written_scores else None
        parsed_answers: dict[str, str] = json.loads(row["answers_json"] or "{}")
        answered_count, wrong_count, written_count = _attempt_counts(row, parsed_answers, q_meta, q_by_skill, all_q_ids)
        deadline = deadline_for(row)
        out.append(
            AttemptOut(
                id=aid,
                candidateName=row["candidate_name"],
                profileId=row["profile_id"],
                skill=row["skill"] if "skill" in keys else None,
                examTitle=row["exam_title"],
                durationMs=row["duration_ms"],
                status=row["status"],
                startedAt=row["started_at"],
                submittedAt=row["submitted_at"],
                correct=row["correct"],
                choiceCount=row["choice_count"],
                writtenScore=written_total,
                writtenScores=written_scores,
                answeredCount=answered_count,
                wrongCount=wrong_count,
                writtenCount=written_count,
                flagCount=flag_count,
                openFlagCount=open_flags,
                leftCount=left_count,
                eventCount=len(ev_list),
                trustScore=trust_score,
                riskLevel=risk_level,
                serverNow=server_now,
                deadlineAt=deadline.isoformat(),
                remainingMs=remaining_for_row(row, now),
                pausedByProctor=bool(row["paused_at"]) if "paused_at" in keys else False,
                pausedByHeartbeat=bool(row["heartbeat_lost_at"]) if "heartbeat_lost_at" in keys else False,
                extraMs=int(row["extra_ms"] or 0) if "extra_ms" in keys else 0,
                liveAt=row["live_at"] if "live_at" in keys else None,
                roomScanReady=bool(row["room_scan_path"]) if "room_scan_path" in keys else False,
                screenChunkCount=0,
                encryptedShotsLocked=False,
                proctorMessage=row["proctor_message"] if "proctor_message" in keys else None,
                proctorMessageAt=row["proctor_message_at"] if "proctor_message_at" in keys else None,
                terminatedReason=row["terminated_reason"] if "terminated_reason" in keys else None,
                idCheckId=row["id_check_id"] if "id_check_id" in keys else None,
                candidateToken=None,
                latestShot=None,
                answers={},
                answerSheet=[],
                events=[],
            )
        )
    return out


def load_attempt(
    conn: sqlite3.Connection,
    attempt_id: str,
    include_shot: bool = False,
    include_token: bool = False,
    include_results: bool = False,
    pre_row=None,  # type: ignore[no-untyped-def]
    skip_events: bool = False,
    check_lifecycle: bool = True,
) -> AttemptOut:
    cols = "*" if include_shot else _ATTEMPT_META_COLS
    row = pre_row
    if row is None or (include_shot and "live_face_shot" not in row.keys()):
        row = conn.execute(f"SELECT {cols} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Attempt not found")
    if check_lifecycle:
        if apply_heartbeat_watch(conn, attempt_id, row=row):
            row = conn.execute(f"SELECT {cols} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if close_if_expired(conn, attempt_id, row=row):
            row = conn.execute(f"SELECT {cols} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Attempt not found")
    if skip_events:
        events = []
        event_rows: list[dict[str, object]] = []
    elif include_shot:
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
                "shot": decrypt_shot(event["shot"]),
            }
            for event in events
        ]
    else:
        events = conn.execute(
            """
            SELECT id, signal, level, message, detail, at_ms, wall, review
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
                "shot": None,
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
    raw_live_face = row["live_face_shot"] if include_shot and "live_face_shot" in keys else None
    raw_live_room = row["live_room_shot"] if include_shot and "live_room_shot" in keys else None
    raw_live_screen = row["live_screen_shot"] if include_shot and "live_screen_shot" in keys else None
    dec_live_face = decrypt_shot(raw_live_face) if raw_live_face else None
    dec_live_room = decrypt_shot(raw_live_room) if raw_live_room else None
    dec_live_screen = decrypt_shot(raw_live_screen) if raw_live_screen else None
    locked_shots = False
    if include_shot:
        for raw_val, dec_val in (
            (raw_live_face, dec_live_face),
            (raw_live_room, dec_live_room),
            (raw_live_screen, dec_live_screen),
        ):
            if isinstance(raw_val, str) and raw_val.startswith("enc:") and dec_val is None:
                locked_shots = True
                break
        if not locked_shots:
            for ev, raw_ev in zip(event_rows, events):
                raw_shot = raw_ev["shot"]
                if isinstance(raw_shot, str) and raw_shot.startswith("enc:") and ev["shot"] is None:
                    locked_shots = True
                    break
    written_scores: dict[str, float] = (
        json.loads(row["written_scores_json"] or "{}") if include_results and "written_scores_json" in keys else {}
    )
    written_total = round(sum(float(v) for v in written_scores.values()), 2) if (include_results and written_scores) else None
    parsed_answers: dict[str, str] = json.loads(row["answers_json"] or "{}") if include_results else {}
    sheet = build_answer_sheet(conn, row, parsed_answers, written_scores) if include_results else []
    answered_count = sum(1 for val in parsed_answers.values() if str(val).strip()) if include_results else 0
    wrong_count = sum(1 for item in sheet if item.result == "wrong")
    written_count = sum(1 for item in sheet if item.kind == "written")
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
        answeredCount=answered_count,
        wrongCount=wrong_count,
        writtenCount=written_count,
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
        liveFaceShot=dec_live_face,
        liveRoomShot=dec_live_room,
        liveScreenShot=dec_live_screen,
        liveAt=row["live_at"] if include_shot and "live_at" in keys else None,
        roomScanReady=bool(row["room_scan_path"]) if "room_scan_path" in keys else False,
        screenChunkCount=int(
            conn.execute("SELECT COUNT(*) AS n FROM screen_chunks WHERE attempt_id = ?", (attempt_id,)).fetchone()["n"]
        )
        if include_shot
        else 0,
        encryptedShotsLocked=locked_shots,
        proctorMessage=row["proctor_message"] if "proctor_message" in keys else None,
        proctorMessageAt=row["proctor_message_at"] if "proctor_message_at" in keys else None,
        terminatedReason=row["terminated_reason"] if "terminated_reason" in keys else None,
        idCheckId=row["id_check_id"] if "id_check_id" in keys else None,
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
    keys = row.keys()
    if "revoked" in keys and int(row["revoked"] or 0):
        raise HTTPException(status_code=410, detail="Invite link has been revoked")
    if int(row["used_count"]) >= int(row["max_uses"]):
        raise HTTPException(status_code=409, detail="Invite code has already been used")
    if row["expires_at"] and now_utc() > parse_time(row["expires_at"]):
        raise HTTPException(status_code=410, detail="Invite code has expired")
    return row


def _resolve_invite_input(raw_code: str) -> str:
    clean = raw_code.strip()
    if clean.startswith("INV1."):
        try:
            payload = security.verify_token(SIGNING_SECRET, clean, "INV1")
        except ValueError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        code = str(payload.get("code") or "").strip().upper()
        if not code:
            raise HTTPException(status_code=403, detail="Invite link missing code")
        return code
    if STRICT_SIGNED_INVITES:
        raise HTTPException(status_code=403, detail="A signed assessment URL is required")
    return clean.upper()


def _sign_invite_row(code: str, expires_at: str | None) -> tuple[str, str]:
    payload: dict[str, object] = {"code": code}
    if expires_at:
        payload["exp"] = int(parse_time(expires_at).timestamp())
    tok = security.sign_token(SIGNING_SECRET, "INV1", payload)
    url = security.build_invite_url(APP_URL, tok)
    return tok, url


@app.get("/api/health")
def health() -> dict[str, object]:
    with open_db() as conn:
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
    ai_summary = ai_agent.provider_public_summary(ai_ov)
    return {
        "ok": True,
        "appUrl": APP_URL,
        "snapshotDays": SNAPSHOT_DAYS,
        "requireInvite": REQUIRE_INVITE,
        "requireDesktop": REQUIRE_DESKTOP,
        "requireIdCheck": REQUIRE_ID_CHECK,
        "strictOnboarding": STRICT_ONBOARDING,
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
    client_key = security.real_client_ip(request)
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
    with open_db() as conn:
        purge_expired_sessions(conn)
        conn.execute("INSERT INTO sessions (token, created_at, role) VALUES (?, ?, ?)", (token, now_iso(), role))
        record_audit(conn, role, "staff_login", client_key, f"{role.title()} session opened.")
        conn.commit()
    return {"token": token, "role": role}


@app.post("/api/invites/verify")
def verify_invite(body: InviteVerifyIn, request: Request) -> dict[str, object]:
    client_ip = security.real_client_ip(request)
    RATE_LIMITER.check(
        "invite_verify",
        client_ip,
        INVITE_RATE_LIMIT,
        300,
        "Too many invite verification attempts. Wait a few minutes and try again.",
    )
    code = _resolve_invite_input(body.code)
    with open_db() as conn:
        row = validate_invite_row(conn.execute("SELECT * FROM invites WHERE code = ?", (code,)).fetchone())
        ref_shot = decrypt_shot(row["ref_shot"])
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


@app.get("/api/admin/invites")
def list_invites(
    limit: int = Query(default=500, ge=1, le=2000),
    authorization: str | None = Header(default=None),
) -> list[dict[str, object]]:
    require_staff(authorization)
    with open_db() as conn:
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


@app.post("/api/admin/invites")
def create_invite(body: InviteIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = require_staff(authorization)
    if body.profileId not in PROFILES:
        raise HTTPException(status_code=400, detail="Unknown security profile")
    skill_val = normalize_skill_filter(body.skill)
    raw_shot = body.refShot if body.refShot and len(body.refShot) <= MAX_SHOT_BYTES * 2 else None
    code = f"PA-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"
    expires_at = (now_utc() + timedelta(hours=body.expiresHours)).isoformat()
    with open_db() as conn:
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
                encrypt_shot(raw_shot),
                body.maxUses,
                now_iso(),
                expires_at,
            ),
        )
        record_audit(conn, role, "invite_created", code, f"Profile {body.profileId}, skill {skill_val or 'All'}, count {body.questionCount or 'auto'}, max uses {body.maxUses}.")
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


@app.post("/api/admin/invites/bulk")
def create_invites_bulk(body: BulkInvitesIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = require_staff(authorization)
    if body.profileId not in PROFILES:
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

    base_skill = normalize_skill_filter(body.skill)
    base_time = now_utc()
    created_iso = base_time.isoformat()
    seen_codes: set[str] = set()
    db_rows: list[tuple[object, ...]] = []
    created: list[dict[str, object]] = []

    for item in raw_items:
        profile_id = (item.profileId or body.profileId).strip()
        if profile_id not in PROFILES:
            raise HTTPException(status_code=400, detail=f"Unknown security profile: {profile_id}")
        skill_val = normalize_skill_filter(item.skill) if item.skill is not None else base_skill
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

    with open_db() as conn:
        conn.executemany(
            """
            INSERT INTO invites (code, candidate_name, profile_id, skill, question_count, ref_shot, max_uses, used_count, revoked, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
            """,
            db_rows,
        )
        record_audit(
            conn,
            role,
            "invites_bulk_created",
            f"{len(created)} invites",
            f"Default profile {body.profileId}, skill {base_skill or 'All'}, count {body.questionCount or 'auto'}.",
        )
        conn.commit()

    return {"created": len(created), "invites": created}


@app.post("/api/admin/invites/{code}/revoke")
def revoke_invite(code: str, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = require_staff(authorization)
    clean_code = code.strip().upper()
    with open_db() as conn:
        row = conn.execute("SELECT code FROM invites WHERE code = ?", (clean_code,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Invite code not found")
        conn.execute("UPDATE invites SET revoked = 1 WHERE code = ?", (clean_code,))
        record_audit(conn, role, "invite_revoked", clean_code, "Invite link revoked by staff.")
        conn.commit()
    return {"code": clean_code, "revoked": True}


@app.get("/api/admin/settings")
def get_admin_settings(authorization: str | None = Header(default=None)) -> dict[str, int]:
    require_staff(authorization)
    with open_db() as conn:
        per_sitting = get_questions_per_sitting(conn)
    return {"questionsPerSitting": per_sitting}


@app.put("/api/admin/settings")
def update_admin_settings(body: SettingsIn, authorization: str | None = Header(default=None)) -> dict[str, int]:
    role = require_staff(authorization)
    with open_db() as conn:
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
        with open_db() as conn:
            overrides = load_ai_overrides(conn)
            if provider_override and provider_override in {"auto", *ai_agent.PROVIDER_IDS}:
                overrides["ai_provider"] = provider_override
            prompt_rows = conn.execute(
                "SELECT prompt FROM questions WHERE LOWER(skill) = LOWER(?)",
                (skill,),
            ).fetchall()
            exclude_prompts = [str(r["prompt"]) for r in prompt_rows]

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

        with open_db() as conn:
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
        _publish_ai_job(final_payload)
    except Exception as exc:
        cfg_secrets = [
            info["apiKey"]
            for info in ai_agent.resolve_ai_config(overrides)["providers"].values()  # type: ignore[union-attr]
            if info.get("apiKey")
        ]
        safe_err = ai_agent.sanitize_error(exc, cfg_secrets)
        with open_db() as conn:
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
        _publish_ai_job(fail_payload)


def _enqueue_ai_job(
    skill: str,
    requested_count: int,
    actor: str = "system",
    provider_override: str | None = None,
    force_new: bool = False,
) -> dict[str, object]:
    clean_skill = normalize_skill(skill)
    with open_db() as conn:
        overrides = load_ai_overrides(conn)
        if provider_override and provider_override in {"auto", *ai_agent.PROVIDER_IDS}:
            overrides["ai_provider"] = provider_override
        summary = ai_agent.provider_public_summary(overrides)
        if not summary["anyConfigured"]:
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
                return _ai_job_out(conn, existing["id"])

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
    _publish_ai_job(out)

    worker = Thread(target=_run_ai_job, args=(job_id, clean_skill, requested_count, provider_override), daemon=True)
    with _AI_THREAD_LOCK:
        _active_ai_threads[:] = [t for t in _active_ai_threads if t.is_alive()]
        _active_ai_threads.append(worker)
    worker.start()
    return out


@app.get("/api/skills/check")
def check_skill_status(q: str = "") -> dict[str, object]:
    """Checks if a skill exists in DB and returns close matching skill suggestions."""
    with open_db() as conn:
        return analyze_skill_in_db(conn, q)


@app.post("/api/skills/prepare")
def prepare_skill_questions(
    body: SkillPrepareIn,
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, object]:
    """Ensures unused Q&As exist for a skill; starts background AI creation if missing/exhausted."""
    client_ip = security.real_client_ip(request)
    RATE_LIMITER.check(
        "skills_prepare",
        client_ip,
        CANDIDATE_FLOW_RATE_LIMIT,
        300,
        "Too many skill preparation requests. Wait a moment and try again.",
    )
    skill_val = normalize_skill_filter(body.skill)
    if not skill_val:
        raise HTTPException(status_code=400, detail="Skill name is required")
    is_staff = staff_signed_in(authorization)
    with open_db() as conn:
        if REQUIRE_INVITE and not is_staff:
            if not body.inviteCode:
                raise HTTPException(status_code=403, detail="A valid invite link or code is required")
            inv_code = _resolve_invite_input(body.inviteCode)
            inv_row = validate_invite_row(conn.execute("SELECT * FROM invites WHERE code = ?", (inv_code,)).fetchone())
            if "skill" in inv_row.keys() and inv_row["skill"]:
                skill_val = str(inv_row["skill"])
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
        if entry and entry[1].get("status") in {"completed", "failed"}:
            return dict(entry[1])
    with open_db() as conn:
        out = _ai_job_out(conn, job_id)
    _publish_ai_job(out)
    return out


@app.get("/api/skills/jobs/{job_id}/stream")
def stream_skill_job_status(job_id: str) -> StreamingResponse:
    def _current() -> tuple[int, dict[str, object]]:
        with _AI_JOB_COND:
            entry = _AI_JOB_STATES.get(job_id)
            if entry and entry[1].get("status") in {"completed", "failed"}:
                return entry[0], dict(entry[1])
        with open_db() as conn:
            snap = _ai_job_out(conn, job_id)
        _publish_ai_job(snap)
        with _AI_JOB_COND:
            entry2 = _AI_JOB_STATES[job_id]
            return entry2[0], dict(entry2[1])

    initial_ver, initial_snap = _current()

    def event_stream():
        ver = initial_ver
        snap = initial_snap
        last_sig = (snap.get("status"), snap.get("message"), snap.get("generatedCount"), snap.get("error"))
        yield f"data: {json.dumps(snap)}\n\n"
        if snap.get("status") in {"completed", "failed"}:
            return
        deadline = time.monotonic() + 420.0
        idle_ticks = 0
        while time.monotonic() < deadline:
            changed = False
            with _AI_JOB_COND:
                entry = _AI_JOB_STATES.get(job_id)
                if entry and entry[0] != ver:
                    ver, snap = entry[0], dict(entry[1])
                    changed = True
                else:
                    _AI_JOB_COND.wait(timeout=1.5)
                    entry = _AI_JOB_STATES.get(job_id)
                    if entry and entry[0] != ver:
                        ver, snap = entry[0], dict(entry[1])
                        changed = True
            if not changed:
                try:
                    with open_db() as conn:
                        db_snap = _ai_job_out(conn, job_id)
                    sig = (db_snap.get("status"), db_snap.get("message"), db_snap.get("generatedCount"), db_snap.get("error"))
                    if sig != last_sig:
                        snap = db_snap
                        _publish_ai_job(snap)
                        changed = True
                except Exception:
                    pass
            if changed:
                last_sig = (snap.get("status"), snap.get("message"), snap.get("generatedCount"), snap.get("error"))
                yield f"data: {json.dumps(snap)}\n\n"
                if snap.get("status") in {"completed", "failed"}:
                    return
                idle_ticks = 0
            else:
                idle_ticks += 1
                if idle_ticks >= 6:
                    idle_ticks = 0
                    yield ": keepalive\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/admin/ai-settings")
def get_ai_settings(authorization: str | None = Header(default=None)) -> dict[str, object]:
    require_staff(authorization)
    with open_db() as conn:
        overrides = load_ai_overrides(conn)
        jobs = conn.execute("SELECT * FROM ai_jobs ORDER BY created_at DESC LIMIT 15").fetchall()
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
    with open_db() as conn:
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
    with open_db() as conn:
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
    return {"released": released, "questions": [question_out(row, True) for row in rows]}


@app.get("/api/admin/audit")
def list_audit_logs(authorization: str | None = Header(default=None)) -> list[dict[str, object]]:
    require_staff(authorization)
    with open_db() as conn:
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


@app.get("/api/questions", response_model=list[QuestionOut])
def list_questions(
    skill: str | None = None,
    authorization: str | None = Header(default=None),
) -> list[QuestionOut]:
    require_staff(authorization)
    skill_filter = normalize_skill_filter(skill)
    with open_db() as conn:
        if skill_filter:
            rows = conn.execute(
                "SELECT * FROM questions WHERE LOWER(skill) = LOWER(?) ORDER BY position, id",
                (skill_filter,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
    return [question_out(row, False) for row in rows]


@app.get("/api/admin/questions", response_model=list[QuestionOut])
def list_questions_staff(
    skill: str | None = None,
    authorization: str | None = Header(default=None),
) -> list[QuestionOut]:
    require_staff(authorization)
    skill_filter = normalize_skill_filter(skill)
    with open_db() as conn:
        if skill_filter:
            rows = conn.execute(
                "SELECT * FROM questions WHERE LOWER(skill) = LOWER(?) ORDER BY position, id",
                (skill_filter,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
    return [question_out(row, True) for row in rows]


@app.post("/api/admin/questions", response_model=QuestionOut)
def create_question(body: QuestionIn, authorization: str | None = Header(default=None)) -> QuestionOut:
    role = require_staff(authorization)
    check_question(body)
    skill_val = normalize_skill(body.skill)
    with open_db() as conn:
        existing_ids = {r["id"] for r in conn.execute("SELECT id FROM questions").fetchall()}
        qid = body.id.strip() or make_question_slug(skill_val, body.prompt, existing_ids)
        if conn.execute("SELECT id FROM questions WHERE id = ?", (qid,)).fetchone():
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
    return question_out(row, True)


@app.put("/api/admin/questions/{question_id}", response_model=QuestionOut)
def update_question(question_id: str, body: QuestionIn, authorization: str | None = Header(default=None)) -> QuestionOut:
    role = require_staff(authorization)
    check_question(body)
    skill_val = normalize_skill(body.skill)
    with open_db() as conn:
        if conn.execute("SELECT id FROM questions WHERE id = ?", (question_id,)).fetchone() is None:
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
    return question_out(row, True)


@app.delete("/api/admin/questions/{question_id}")
def delete_question(question_id: str, authorization: str | None = Header(default=None)) -> dict[str, str]:
    role = require_staff(authorization)
    with open_db() as conn:
        row = conn.execute("SELECT id, skill FROM questions WHERE id = ?", (question_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Question not found")
        conn.execute("DELETE FROM questions WHERE id = ?", (question_id,))
        record_audit(conn, role, "question_deleted", question_id, f"Deleted from skill {row['skill']}.")
        conn.commit()
    return {"deleted": question_id}


@app.post("/api/admin/questions/bulk")
def bulk_upload_questions(body: BulkQuestionsIn, authorization: str | None = Header(default=None)) -> dict[str, object]:
    role = require_staff(authorization)
    default_skill = normalize_skill(body.skill)
    prepared: list[tuple[str, str, str, str, list[dict[str, str]], str | None, int | None]] = []

    with open_db() as conn:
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
    with open_db() as conn:
        close_expired_in_progress(conn)
        rows = conn.execute(
            """
            SELECT id, candidate_name, exam_title, status, started_at, correct, choice_count
            FROM attempts
            ORDER BY started_at DESC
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
    with open_db() as conn:
        summaries = _list_attempt_summaries(conn, limit=None)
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
                attempt.trustScore,
                attempt.riskLevel,
            ]
            for attempt in summaries
        ]
        record_audit(conn, role, "csv_exported", "results.csv", f"Exported {len(export_rows)} result rows.")
        conn.commit()
    return csv_response(
        "results.csv",
        ["Attempt", "Candidate", "Exam", "Profile", "Status", "Started", "Closed", "Correct", "Choices", "WrittenScore", "TrustScore", "Risk"],
        export_rows,
    )


@app.get("/api/admin/events.csv")
def export_events(authorization: str | None = Header(default=None)) -> Response:
    role = require_staff(authorization)
    with open_db() as conn:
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
        with open_db() as conn:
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


def _consume_nonce(conn, nonce: str, kind: str) -> None:  # type: ignore[no-untyped-def]
    clean = nonce.strip()
    if not clean:
        raise HTTPException(status_code=403, detail="Invalid onboarding verification nonce")
    existing = conn.execute("SELECT 1 FROM used_nonces WHERE nonce = ?", (clean,)).fetchone()
    if existing is not None:
        raise HTTPException(status_code=409, detail="Onboarding verification token has already been used")
    cur = conn.execute(
        "INSERT INTO used_nonces (nonce, kind, used_at) VALUES (?, ?, ?) ON CONFLICT (nonce) DO NOTHING",
        (clean, kind, now_iso()),
    )
    if getattr(cur, "rowcount", 1) == 0:
        raise HTTPException(status_code=409, detail="Onboarding verification token has already been used")


@app.post("/api/onboarding/attest")
def attest_onboarding(body: OnboardingAttestIn, request: Request) -> dict[str, object]:
    RATE_LIMITER.check(
        "onboarding_attest",
        security.real_client_ip(request),
        CANDIDATE_FLOW_RATE_LIMIT,
        300,
        "Too many onboarding verification attempts. Wait a few minutes and try again.",
    )
    raw_invite = body.inviteCode.strip() if body.inviteCode else None
    invite_code = _resolve_invite_input(raw_invite) if raw_invite else None
    if REQUIRE_INVITE and not invite_code:
        raise HTTPException(status_code=403, detail="An invite code is required to start this assessment")
    candidate_name = body.candidateName.strip()
    profile_id = body.profileId
    with open_db() as conn:
        if invite_code:
            invite = validate_invite_row(conn.execute("SELECT * FROM invites WHERE code = ?", (invite_code,)).fetchone())
            profile_id = invite["profile_id"]
            if invite["candidate_name"]:
                candidate_name = str(invite["candidate_name"])
        if profile_id not in PROFILES:
            raise HTTPException(status_code=400, detail="Unknown security level")
        if (REQUIRE_INVITE or invite_code) and (profile_id == "practice" or body.profileId == "practice"):
            raise HTTPException(status_code=403, detail="Practice mode is disabled for invited or protected assessments")
        if profile_id != "practice":
            if not body.faceMatched:
                raise HTTPException(status_code=403, detail="Complete identity face matching before starting the assessment")
            if REQUIRE_ID_CHECK and not body.idCheckId:
                raise HTTPException(status_code=403, detail="Upload a PAN or Aadhaar card before this sitting")
            if body.idCheckId:
                id_row = conn.execute("SELECT * FROM id_checks WHERE id = ?", (body.idCheckId,)).fetchone()
                if id_row is None or id_row["status"] != "approved":
                    raise HTTPException(status_code=403, detail="The centre has not approved this ID check")
                reused = conn.execute("SELECT id FROM attempts WHERE id_check_id = ? LIMIT 1", (body.idCheckId,)).fetchone()
                if reused is not None:
                    raise HTTPException(status_code=409, detail="This ID check was already used for another sitting")
                expected_check_tok = id_row["check_token"] if "check_token" in id_row.keys() else None
                if not expected_check_tok or not body.checkToken or not hmac.compare_digest(str(expected_check_tok), body.checkToken.strip()):
                    raise HTTPException(status_code=403, detail="ID check verification token is missing or invalid")
                if id_row["candidate_name"] and id_row["candidate_name"].strip().lower() != candidate_name.lower():
                    raise HTTPException(status_code=403, detail="Candidate name does not match the verified ID check")
            if body.roomSessionId:
                rm_row = conn.execute("SELECT id, token FROM room_sessions WHERE id = ?", (body.roomSessionId,)).fetchone()
                if rm_row is None:
                    raise HTTPException(status_code=403, detail="Room camera session was not found")
                if not body.roomToken or not hmac.compare_digest(str(rm_row["token"]), body.roomToken.strip()):
                    raise HTTPException(status_code=403, detail="Room camera verification token is missing or invalid")
    nonce = secrets.token_hex(12)
    payload = {
        "nonce": nonce,
        "sub": candidate_name.lower(),
        "profile": profile_id,
        "invite": invite_code or "",
        "idCheckId": body.idCheckId or "",
        "exp": int(time.time()) + 600,
    }
    tok = security.sign_token(SIGNING_SECRET, "ONB1", payload)
    return {"onboardingToken": tok, "expiresInSec": 600}


@app.post("/api/attempts", response_model=AttemptOut)
def create_attempt(
    body: AttemptIn,
    request: Request,
    x_proctor_client: str | None = Header(default=None),
) -> AttemptOut:
    raw_invite = body.inviteCode.strip() if body.inviteCode else None
    invite_code = _resolve_invite_input(raw_invite) if raw_invite else None
    if REQUIRE_INVITE and not invite_code:
        raise HTTPException(status_code=403, detail="An invite code is required to start this assessment")
    attempt_id = f"PA-{uuid.uuid4().hex[:8].upper()}"
    candidate_token = secrets.token_urlsafe(24)
    profile_id = body.profileId
    skill_val = normalize_skill_filter(body.skill)
    limit_count: int | None = None
    candidate_name = body.candidateName.strip()
    ua_hash = security.fingerprint_user_agent(request)
    with open_db() as conn:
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
        if (REQUIRE_INVITE or invite_code) and (profile_id == "practice" or body.profileId == "practice"):
            raise HTTPException(status_code=403, detail="Practice mode is disabled for invited or protected assessments")
        require_real_sitting_client(profile_id, x_proctor_client, request=request)
        require_approved_id_check(conn, profile_id, body.idCheckId, candidate_name=candidate_name)
        if STRICT_ONBOARDING and profile_id != "practice":
            if not body.onboardingToken:
                raise HTTPException(status_code=403, detail="Complete pre-exam onboarding verification before starting")
            try:
                onb = security.verify_token(SIGNING_SECRET, body.onboardingToken, "ONB1")
            except ValueError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            if (
                str(onb.get("sub") or "") != candidate_name.strip().lower()
                or str(onb.get("profile") or "") != profile_id
                or str(onb.get("invite") or "") != (invite_code or "")
                or ((REQUIRE_ID_CHECK or body.idCheckId) and str(onb.get("idCheckId") or "") != (body.idCheckId or ""))
            ):
                raise HTTPException(status_code=403, detail="Onboarding verification token does not match this candidate sitting")
            _consume_nonce(conn, str(onb.get("nonce") or ""), "onboarding")
        if invite_code:
            cur = conn.execute(
                "UPDATE invites SET used_count = used_count + 1 WHERE code = ? AND used_count < max_uses AND (revoked IS NULL OR revoked = 0)",
                (invite_code,),
            )
            if getattr(cur, "rowcount", 1) == 0:
                raise HTTPException(status_code=409, detail="Invite code has already been used")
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
        initial_room_shot: str | None = None
        initial_live_at: str | None = None
        if body.roomSessionId:
            rm_initial = conn.execute(
                "SELECT room_shot, updated_at FROM room_sessions WHERE id = ?",
                (body.roomSessionId,),
            ).fetchone()
            if rm_initial is not None and rm_initial["room_shot"]:
                initial_room_shot = rm_initial["room_shot"]
                initial_live_at = rm_initial["updated_at"] or now_iso()
        started_str = now_iso()
        conn.execute(
            """
            INSERT INTO attempts (
              id, candidate_name, profile_id, skill, exam_title, duration_ms,
              status, started_at, candidate_token, invite_code, question_order_json, last_heartbeat_at,
              id_check_id, room_session_id, live_room_shot, live_at, candidate_ua_hash
            )
            VALUES (?, ?, ?, ?, ?, ?, 'in_progress', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                attempt_id,
                candidate_name,
                profile_id,
                skill_val,
                body.examTitle.strip(),
                duration_ms,
                started_str,
                candidate_token,
                invite_code,
                json.dumps(question_order),
                started_str,
                body.idCheckId,
                body.roomSessionId,
                initial_room_shot,
                initial_live_at,
                ua_hash,
            ),
        )
        if body.roomSessionId:
            conn.execute(
                "UPDATE room_sessions SET attempt_id = ? WHERE id = ?",
                (attempt_id, body.roomSessionId),
            )
        conn.commit()
        attempt = load_attempt(conn, attempt_id, include_token=True)
    _maybe_replenish_skill(skill_val)
    return attempt


@app.get("/api/attempts/{attempt_id}/questions", response_model=list[QuestionOut])
def attempt_questions(
    attempt_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
    x_candidate_token: str | None = Header(default=None),
) -> list[QuestionOut]:
    is_staff = staff_signed_in(authorization)
    with open_db() as conn:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        if not is_staff:
            require_candidate(row, x_candidate_token, request=request)
        raw_order = row["question_order_json"] if "question_order_json" in row.keys() else None
        if raw_order:
            order_items = json.loads(raw_order)
            qids = [str(item["id"]) for item in order_items if isinstance(item, dict) and item.get("id")]
            if qids:
                placeholders = ", ".join("?" for _ in qids)
                q_rows = conn.execute(f"SELECT * FROM questions WHERE id IN ({placeholders})", tuple(qids)).fetchall()
            else:
                q_rows = []
        else:
            skill_filter = normalize_skill_filter(row["skill"] if "skill" in row.keys() else None)
            if skill_filter:
                q_rows = conn.execute(
                    "SELECT * FROM questions WHERE LOWER(skill) = LOWER(?) ORDER BY position, id",
                    (skill_filter,),
                ).fetchall()
            else:
                q_rows = conn.execute("SELECT * FROM questions ORDER BY position, id").fetchall()
    by_id = {q["id"]: q for q in q_rows}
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
def list_attempts(
    limit: int = 250,
    authorization: str | None = Header(default=None),
) -> list[AttemptOut]:
    require_proctor(authorization)
    with open_db() as conn:
        return _list_attempt_summaries(conn, limit=limit)


@app.get("/api/attempts/{attempt_id}", response_model=AttemptOut)
def get_attempt(
    attempt_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    is_proctor = proctor_signed_in(authorization)
    cols = "*" if is_proctor else _ATTEMPT_META_COLS
    with open_db() as conn:
        row = conn.execute(f"SELECT {cols} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        if not is_proctor:
            require_candidate(row, x_candidate_token, request=request)
        return load_attempt(
            conn,
            attempt_id,
            include_shot=is_proctor,
            include_results=is_proctor,
            pre_row=row,
        )


@app.post("/api/attempts/{attempt_id}/heartbeat", response_model=AttemptOut)
def heartbeat_attempt(
    attempt_id: str,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    with open_db() as conn:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token, request=request)
        if row["status"] == "in_progress":
            now_str = now_iso()
            conn.execute("UPDATE attempts SET last_heartbeat_at = ? WHERE id = ?", (now_str, attempt_id))
            conn.commit()
            row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
            if apply_heartbeat_watch(conn, attempt_id, row=row):
                row = None
        return load_attempt(conn, attempt_id, pre_row=row, skip_events=True)


def _clip_shot(value: str | None) -> str | None:
    if not value or len(value) > MAX_SHOT_BYTES:
        return None
    return encrypt_shot(value)


@app.post("/api/id-checks")
def create_id_check(body: IdCheckIn, request: Request) -> dict[str, object]:
    RATE_LIMITER.check(
        "id_check",
        security.real_client_ip(request),
        CANDIDATE_FLOW_RATE_LIMIT,
        600,
        "Too many ID verification attempts. Wait a few minutes and try again.",
    )
    if not body.idShot or len(body.idShot) > MAX_SHOT_BYTES * 2:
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
    reviewed_at = now_iso()
    invite_code = _resolve_invite_input(body.inviteCode) if body.inviteCode else None
    with open_db() as conn:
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
                encrypt_shot(body.idShot),
                status,
                now_iso(),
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


@app.get("/api/id-checks/{check_id}")
def get_id_check(
    check_id: str,
    authorization: str | None = Header(default=None),
    x_check_token: str | None = Header(default=None),
) -> dict[str, object]:
    with open_db() as conn:
        row = conn.execute(
            "SELECT id, candidate_name, status, created_at, reviewed_at, document_type, detect_reason, check_token FROM id_checks WHERE id = ?",
            (check_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="ID check not found")
    keys = row.keys()
    if not staff_signed_in(authorization):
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


@app.get("/api/staff/id-checks")
def list_id_checks(
    q: str | None = None,
    limit: int = 120,
    authorization: str | None = Header(default=None),
) -> list[dict[str, object]]:
    require_staff(authorization)
    needle = (q or "").strip().lower()
    capped = max(1, min(limit, 500))
    with open_db() as conn:
        if needle:
            rows = conn.execute("SELECT * FROM id_checks ORDER BY created_at DESC").fetchall()
        else:
            rows = conn.execute("SELECT * FROM id_checks ORDER BY created_at DESC LIMIT ?", (capped,)).fetchall()
        att_rows = conn.execute(
            """
            SELECT id, id_check_id, status, skill, profile_id, started_at
            FROM attempts
            WHERE id_check_id IS NOT NULL
            ORDER BY started_at DESC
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
            "idShot": decrypt_shot(row["id_shot"]),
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
    with open_db() as conn:
        row = conn.execute("SELECT id FROM id_checks WHERE id = ?", (check_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="ID check not found")
        conn.execute(
            "UPDATE id_checks SET status = ?, reviewed_at = ?, reviewer = ? WHERE id = ?",
            (status, now_iso(), role, check_id),
        )
        record_audit(conn, role, "id_check_review", check_id, f"ID check {status}.")
        conn.commit()
    return {"id": check_id, "status": status}


@app.post("/api/room-sessions")
def create_room_session(request: Request) -> dict[str, str]:
    RATE_LIMITER.check(
        "room_session",
        security.real_client_ip(request),
        CANDIDATE_FLOW_RATE_LIMIT,
        300,
        "Too many room session requests. Wait a few minutes and try again.",
    )
    session_id = f"RM-{uuid.uuid4().hex[:8].upper()}"
    token = secrets.token_urlsafe(18)
    with open_db() as conn:
        conn.execute(
            "INSERT INTO room_sessions (id, token, created_at) VALUES (?, ?, ?)",
            (session_id, token, now_iso()),
        )
        conn.commit()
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
    now_str = now_iso()
    with open_db() as conn:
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


@app.get("/api/room-sessions/{session_id}")
def get_room_session(
    session_id: str,
    brief: bool = False,
    authorization: str | None = Header(default=None),
    x_room_token: str | None = Header(default=None),
) -> dict[str, object]:
    cols = "id, token, updated_at, attempt_id" if brief else "id, token, room_shot, updated_at, attempt_id"
    with open_db() as conn:
        row = conn.execute(f"SELECT {cols} FROM room_sessions WHERE id = ?", (session_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Room camera session not found")
    if not staff_signed_in(authorization):
        if not x_room_token or not hmac.compare_digest(str(row["token"]), x_room_token.strip()):
            raise HTTPException(status_code=401, detail="Room camera session token required")
    fresh = False
    if row["updated_at"]:
        fresh = (now_utc() - parse_time(row["updated_at"])).total_seconds() < 8
    return {
        "id": row["id"],
        "live": fresh,
        "updatedAt": row["updated_at"],
        "attemptId": row["attempt_id"],
        "shot": (decrypt_shot(row["room_shot"]) if (fresh and not brief) else None),
    }


@app.post("/api/attempts/{attempt_id}/live", response_model=AttemptOut)
def post_live_view(
    attempt_id: str,
    body: LiveIn,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    face = _clip_shot(body.faceShot)
    room = _clip_shot(body.roomShot)
    screen = _clip_shot(body.screenShot)
    with open_db() as conn:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token, request=request)
        now_str = now_iso()
        conn.execute(
            """
            UPDATE attempts
            SET live_face_shot = COALESCE(?, live_face_shot),
                live_room_shot = COALESCE(?, live_room_shot),
                live_screen_shot = COALESCE(?, live_screen_shot),
                live_at = ?
            WHERE id = ?
            """,
            (face, room, screen, now_str, attempt_id),
        )
        conn.commit()
        return load_attempt(conn, attempt_id, pre_row=row, skip_events=True, check_lifecycle=False)


def _save_screen_chunk_sync(
    attempt_id: str,
    payload: bytes,
    request: Request,
    x_candidate_token: str | None,
) -> dict[str, object]:
    with open_db() as conn:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token, request=request)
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
    return {"seq": seq}


@app.post("/api/attempts/{attempt_id}/screen")
async def post_screen_chunk(
    attempt_id: str,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> dict[str, object]:
    payload = await request.body()
    if not payload or len(payload) > MAX_CLIP_BYTES:
        raise HTTPException(status_code=400, detail="Screen recording chunk is missing or too large")
    return await run_in_threadpool(_save_screen_chunk_sync, attempt_id, payload, request, x_candidate_token)


def _save_room_scan_sync(
    attempt_id: str,
    payload: bytes,
    request: Request,
    x_candidate_token: str | None,
) -> dict[str, object]:
    with open_db() as conn:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token, request=request)
        folder = RECORDINGS_DIR / attempt_id
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "room-scan.webm"
        path.write_bytes(payload)
        conn.execute("UPDATE attempts SET room_scan_path = ? WHERE id = ?", (str(path), attempt_id))
        conn.commit()
    return {"ok": True}


@app.post("/api/attempts/{attempt_id}/room-scan")
async def post_room_scan(
    attempt_id: str,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> dict[str, object]:
    payload = await request.body()
    if not payload or len(payload) > MAX_CLIP_BYTES:
        raise HTTPException(status_code=400, detail="Room scan is missing or too large")
    return await run_in_threadpool(_save_room_scan_sync, attempt_id, payload, request, x_candidate_token)


@app.get("/api/attempts/{attempt_id}/screen/{seq}")
def get_screen_chunk(
    attempt_id: str,
    seq: int,
    authorization: str | None = Header(default=None),
) -> FileResponse:
    require_proctor(authorization)
    with open_db() as conn:
        row = conn.execute(
            "SELECT path FROM screen_chunks WHERE attempt_id = ? AND seq = ?",
            (attempt_id, seq),
        ).fetchone()
    if row is None or not Path(row["path"]).is_file():
        raise HTTPException(status_code=404, detail="Screen recording chunk not found")
    return FileResponse(Path(row["path"]), media_type="video/webm")


@app.get("/api/attempts/{attempt_id}/room-scan")
def get_room_scan(attempt_id: str, authorization: str | None = Header(default=None)) -> FileResponse:
    require_proctor(authorization)
    with open_db() as conn:
        row = conn.execute("SELECT room_scan_path FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
    if row is None or not row["room_scan_path"] or not Path(row["room_scan_path"]).is_file():
        raise HTTPException(status_code=404, detail="Room scan not found")
    return FileResponse(Path(row["room_scan_path"]), media_type="video/webm")


@app.put("/api/attempts/{attempt_id}/answers", response_model=AttemptOut)
def save_answers(
    attempt_id: str,
    body: AnswersIn,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    with open_db() as conn:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token, request=request)
        if close_if_expired(conn, attempt_id, row=row):
            raise HTTPException(status_code=409, detail="Attempt is already closed")
        if row["status"] != "in_progress":
            raise HTTPException(status_code=409, detail="Attempt is already closed")
        if apply_heartbeat_watch(conn, attempt_id, row=row):
            row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if "paused_at" in row.keys() and row["paused_at"]:
            raise HTTPException(status_code=409, detail="Exam is currently paused by the proctor")
        if "heartbeat_lost_at" in row.keys() and row["heartbeat_lost_at"]:
            raise HTTPException(status_code=409, detail="Exam is paused because the session server lost contact")
        if now_utc() > deadline_for(row):
            raise HTTPException(status_code=409, detail="The server deadline has passed")
        answers_str = json.dumps(body.answers)
        conn.execute("UPDATE attempts SET answers_json = ? WHERE id = ?", (answers_str, attempt_id))
        conn.commit()
        return load_attempt(conn, attempt_id, skip_events=True, check_lifecycle=False)


@app.post("/api/attempts/{attempt_id}/events", response_model=AttemptOut)
def add_event(
    attempt_id: str,
    body: EventIn,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    if not body.id.strip() or not body.signal.strip() or not body.level.strip():
        raise HTTPException(status_code=400, detail="Event id, signal, and level are required")
    raw_shot = body.shot if body.shot and len(body.shot) <= MAX_SHOT_BYTES else None
    stored_shot = encrypt_shot(raw_shot)
    with open_db() as conn:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token, request=request)
        conn.execute(
            """
            INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall, shot)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (id) DO NOTHING
            """,
            (body.id, attempt_id, body.signal, body.level, body.message, body.detail, body.at, body.wall, stored_shot),
        )
        if AUTO_LOCK_STRIKES and row["status"] == "in_progress" and body.level in FLAG_LEVELS:
            max_strikes = PROFILE_MAX_STRIKES.get(row["profile_id"])
            paused_now = row["paused_at"] if "paused_at" in row.keys() else None
            if max_strikes and not paused_now:
                open_row = conn.execute(
                    "SELECT COUNT(*) AS n FROM events WHERE attempt_id = ? AND level IN ('flag', 'live') AND (review IS NULL OR review = '')",
                    (attempt_id,),
                ).fetchone()
                open_count = int(open_row["n"]) if open_row is not None else 0
                if open_count >= max_strikes:
                    now = now_utc()
                    now_str = now.isoformat()
                    wall_ms = int(now.timestamp() * 1000)
                    msg = f"Exam auto-paused: {open_count} integrity flags reached the {max_strikes}-strike limit."
                    conn.execute(
                        "UPDATE attempts SET paused_at = ?, proctor_message = ?, proctor_message_at = ? WHERE id = ?",
                        (now_str, msg, now_str, attempt_id),
                    )
                    conn.execute(
                        "INSERT INTO events (id, attempt_id, signal, level, message, detail, at_ms, wall) VALUES (?, ?, ?, ?, ?, ?, 0, ?) ON CONFLICT (id) DO NOTHING",
                        (f"auto_paused-{wall_ms}", attempt_id, "auto_paused", "log", "Exam auto-paused after maximum strikes.", msg, wall_ms),
                    )
                    record_audit(conn, "system", "auto_pause", attempt_id, msg)
        conn.commit()
        return load_attempt(conn, attempt_id)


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
    with open_db() as conn:
        row = conn.execute(
            "SELECT id, signal FROM events WHERE id = ? AND attempt_id = ?",
            (event_id, attempt_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Event not found")
        conn.execute("UPDATE events SET review = ? WHERE id = ?", (body.status, event_id))
        record_audit(conn, role, f"event_{body.status}", attempt_id, f"Event {row['signal']} ({event_id}) marked {body.status}.")
        conn.commit()
        return load_attempt(conn, attempt_id, include_shot=True, include_results=True)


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
    with open_db() as conn:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        if close_if_expired(conn, attempt_id, row=row):
            raise HTTPException(status_code=409, detail="Attempt is already closed")
        if row["status"] != "in_progress":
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
        return load_attempt(conn, attempt_id, include_shot=True, include_results=True)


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
    with open_db() as conn:
        row = conn.execute("SELECT id FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        conn.execute(
            "UPDATE attempts SET written_scores_json = ? WHERE id = ?",
            (json.dumps(cleaned), attempt_id),
        )
        record_audit(conn, role, "attempt_graded", attempt_id, f"Written scores updated: {cleaned}")
        conn.commit()
        return load_attempt(conn, attempt_id, include_shot=True, include_results=True)


@app.post("/api/attempts/{attempt_id}/submit", response_model=AttemptOut)
def submit_attempt(
    attempt_id: str,
    body: AnswersIn,
    request: Request,
    x_candidate_token: str | None = Header(default=None),
) -> AttemptOut:
    with open_db() as conn:
        row = conn.execute(f"SELECT {_ATTEMPT_META_COLS} FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Attempt not found")
        require_candidate(row, x_candidate_token, request=request)
        if close_if_expired(conn, attempt_id, row=row):
            return load_attempt(conn, attempt_id)
        if row["status"] != "in_progress":
            return load_attempt(conn, attempt_id, pre_row=row, skip_events=True)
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
        return load_attempt(conn, attempt_id)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=SERVER_HOST, port=SERVER_PORT)
