"""Backend configuration, environment profile loading, time helpers, and snapshot encryption."""

from __future__ import annotations

import base64
import hashlib
import os
import re
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

from core import security

BASE_DIR = Path(__file__).resolve().parent.parent

try:
    from cryptography.fernet import Fernet, InvalidToken, MultiFernet
except ImportError:  # pragma: no cover - optional fallback if cryptography is absent
    Fernet = None  # type: ignore[assignment]
    MultiFernet = None  # type: ignore[assignment]
    InvalidToken = Exception  # type: ignore[assignment]


def load_env_files() -> None:
    """Loads backend/.env.<PROCTOR_ENV> (if active) and backend/.env without overriding existing vars."""
    env_mode = os.environ.get("PROCTOR_ENV", "").strip()
    names = [f".env.{env_mode}", ".env"] if env_mode else [".env"]
    for name in names:
        env_file = BASE_DIR / name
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
DB_PATH = _db_candidate if _db_candidate.is_absolute() else BASE_DIR / _raw_db
KEY_PATH = BASE_DIR / ".snapshot.key"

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
SIGNING_SECRET = security.load_signing_secret(BASE_DIR / ".signing.key")
DESKTOP_HMAC_SECRET = os.environ.get("PROCTOR_DESKTOP_SECRET", "").strip()
STRICT_SIGNED_INVITES = env_bool("PROCTOR_STRICT_SIGNED_INVITES", False)
STRICT_ONBOARDING = env_bool("PROCTOR_STRICT_ONBOARDING", False)
AUTO_LOCK_STRIKES = env_bool("PROCTOR_AUTO_LOCK_STRIKES", True)
MAX_OFFLINE_GRACE_MS = max(0, env_int("PROCTOR_MAX_OFFLINE_GRACE_MS", 20_000))
PROFILE_MAX_STRIKES = {"hiring": 5, "senior": 6, "licensure": 3}

REQUIRE_INVITE = env_bool("PROCTOR_REQUIRE_INVITE", False)
REQUIRE_DESKTOP = env_bool("PROCTOR_REQUIRE_DESKTOP", False)
REQUIRE_ID_CHECK = env_bool("PROCTOR_REQUIRE_ID_CHECK", True)
HEARTBEAT_STALE_SEC = max(8, env_int("PROCTOR_HEARTBEAT_STALE_SEC", 15))
MAX_CLIP_BYTES = env_int("PROCTOR_MAX_CLIP_BYTES", 8_000_000)
RECORDINGS_DIR = BASE_DIR / "recordings"
SESSION_TTL_HOURS = max(1, env_int("PROCTOR_SESSION_TTL_HOURS", 12))
LOGIN_MAX_ATTEMPTS = max(3, env_int("PROCTOR_LOGIN_MAX_ATTEMPTS", 10))
LOGIN_WINDOW_SEC = max(30, env_int("PROCTOR_LOGIN_WINDOW_SEC", 300))
INVITE_RATE_LIMIT = max(10, env_int("PROCTOR_INVITE_RATE_LIMIT", 20))
CANDIDATE_FLOW_RATE_LIMIT = max(20, env_int("PROCTOR_CANDIDATE_FLOW_RATE_LIMIT", 200))
ENCRYPT_SNAPSHOTS = env_bool("PROCTOR_ENCRYPT_SNAPSHOTS", True)
QUESTIONS_PER_ATTEMPT_DEFAULT = max(0, env_int("PROCTOR_QUESTIONS_PER_ATTEMPT", 30))
try:
    PASS_SCORE_PERCENT_DEFAULT = max(0.0, min(100.0, float(os.environ.get("PROCTOR_PASS_SCORE_PERCENT", "60").strip() or "60")))
except ValueError:
    PASS_SCORE_PERCENT_DEFAULT = 60.0
MIN_TRUST_SCORE_DEFAULT = max(0, min(100, env_int("PROCTOR_MIN_TRUST_SCORE", 70)))
SMTP_HOST = (os.environ.get("PROCTOR_SMTP_HOST") or os.environ.get("SMTP_HOST") or "").strip()
SMTP_PORT = env_int("PROCTOR_SMTP_PORT", env_int("SMTP_PORT", 587))
SMTP_USER = (os.environ.get("PROCTOR_SMTP_USER") or os.environ.get("SMTP_USER") or "").strip()
SMTP_PASSWORD = os.environ.get("PROCTOR_SMTP_PASSWORD") or os.environ.get("SMTP_PASS") or os.environ.get("SMTP_PASSWORD") or ""
SMTP_FROM = (os.environ.get("PROCTOR_SMTP_FROM") or os.environ.get("SMTP_FROM") or "").strip()
SMTP_USE_TLS = env_bool("PROCTOR_SMTP_TLS", env_bool("SMTP_TLS", True))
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

_DECRYPT_CACHE_LOCK = Lock()
_DECRYPT_CACHE: OrderedDict[tuple[int, str], str | None] = OrderedDict()
_DECRYPT_CACHE_MAX = 256

_ISO_LOCK = Lock()
_LAST_ISO_DT: datetime | None = None


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    global _LAST_ISO_DT
    current = now_utc()
    with _ISO_LOCK:
        # Advance 1us across coarse OS timer ticks (e.g. ~15.6ms on Windows) while resetting if clock jumps back > 1s.
        if _LAST_ISO_DT is not None and current <= _LAST_ISO_DT and (_LAST_ISO_DT - current) < timedelta(seconds=1):
            current = _LAST_ISO_DT + timedelta(microseconds=1)
        _LAST_ISO_DT = current
    return current.isoformat(timespec="microseconds")


def parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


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


def clip_shot(value: str | None) -> str | None:
    if not value or len(value) > MAX_SHOT_BYTES:
        return None
    return encrypt_shot(value)
