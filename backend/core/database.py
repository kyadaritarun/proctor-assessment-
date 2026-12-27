"""Database connection pool, SQLite/PostgreSQL schema initialization, retention cleanup, and audit log."""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from pathlib import Path
from threading import Lock

from core import config

try:
    import psycopg2
    import psycopg2.extensions
    import psycopg2.extras
    import psycopg2.pool
except ImportError:  # pragma: no cover - optional fallback for SQLite-only setups
    psycopg2 = None  # type: ignore[assignment]

_SQLITE_LOCK = Lock()
lock = _SQLITE_LOCK
_POOL_LOCK = Lock()
_PG_POOL = None
_PG_POOL_SIG: tuple[str, int, str, str, str, str] | None = None


def use_postgres() -> bool:
    return bool(config.DB_HOST and config.DB_NAME and config.DB_USER and not config.FORCE_SQLITE and psycopg2 is not None)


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
    sig = (config.DB_HOST, config.DB_PORT, config.DB_NAME, config.DB_USER, config.DB_PASSWORD, config.DB_SCHEMA)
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
            config.DB_POOL_MIN,
            config.DB_POOL_MAX,
            host=config.DB_HOST,
            port=config.DB_PORT,
            dbname=config.DB_NAME,
            user=config.DB_USER,
            password=config.DB_PASSWORD,
            options=f"-c search_path={config.DB_SCHEMA},public",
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
            host=config.DB_HOST,
            port=config.DB_PORT,
            dbname=config.DB_NAME,
            user=config.DB_USER,
            password=config.DB_PASSWORD,
            options=f"-c search_path={config.DB_SCHEMA},public",
            cursor_factory=psycopg2.extras.RealDictCursor,
            connect_timeout=8,
        )
        return PgConnection(raw)
    conn = sqlite3.connect(config.DB_PATH, timeout=5.0)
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
            (config.DB_SCHEMA, table),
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
                conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{config.DB_SCHEMA}"')
                conn.execute(f'SET search_path TO "{config.DB_SCHEMA}", public')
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
            ensure_column(conn, "invites", "candidate_email", "TEXT")
            ensure_column(conn, "invites", "pass_score_percent", "REAL")
            ensure_column(conn, "invites", "min_trust_score", "INTEGER")
            ensure_column(conn, "invites", "starts_at", "TEXT")
            ensure_column(conn, "invites", "emailed_at", "TEXT")
            ensure_column(conn, "attempts", "candidate_ua_hash", "TEXT")
            ensure_column(conn, "attempts", "offline_grace_ms", "BIGINT NOT NULL DEFAULT 0")
            ensure_column(conn, "attempts", "pass_score_percent", "REAL")
            ensure_column(conn, "attempts", "min_trust_score", "INTEGER")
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
            config.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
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
    cutoff = int((config.now_utc() - timedelta(days=config.SNAPSHOT_DAYS)).timestamp() * 1000)
    conn.execute("UPDATE events SET shot = NULL WHERE shot IS NOT NULL AND wall < ?", (cutoff,))
    conn.execute(
        "UPDATE attempts SET live_face_shot = NULL, live_room_shot = NULL, live_screen_shot = NULL WHERE live_at IS NOT NULL AND live_at < ?",
        ((config.now_utc() - timedelta(days=config.SNAPSHOT_DAYS)).isoformat(),),
    )


def purge_recordings(conn: sqlite3.Connection) -> None:
    cutoff = (config.now_utc() - timedelta(days=config.SNAPSHOT_DAYS)).isoformat()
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
    cutoff = (config.now_utc() - timedelta(hours=config.SESSION_TTL_HOURS)).isoformat()
    conn.execute("DELETE FROM sessions WHERE created_at < ?", (cutoff,))


def record_audit(conn: sqlite3.Connection, actor: str, action: str, target_id: str, detail: str) -> None:
    conn.execute(
        "INSERT INTO audit_logs (id, actor, action, target_id, detail, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (f"AUD-{uuid.uuid4().hex[:8].upper()}", actor, action, target_id, detail, config.now_iso()),
    )
