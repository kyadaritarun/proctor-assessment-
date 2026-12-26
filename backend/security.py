"""Cryptographic invite links, desktop attestation, proxy-aware rate limiting, and token verification."""

from __future__ import annotations

import base64
from collections import defaultdict
import hashlib
import hmac
import json
import os
from pathlib import Path
from threading import Lock
import time
import secrets
from typing import Any
from urllib.parse import quote

from fastapi import HTTPException, Request


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


def load_signing_secret(key_path: Path, env_var: str = "PROCTOR_SIGNING_SECRET") -> bytes:
    raw = os.environ.get(env_var, "").strip()
    if raw:
        return hashlib.sha256(raw.encode("utf-8")).digest()
    if key_path.is_file():
        saved = key_path.read_bytes().strip()
        if saved:
            return hashlib.sha256(saved).digest()
    generated = secrets.token_urlsafe(32).encode("ascii")
    try:
        key_path.write_bytes(generated)
    except OSError:
        pass
    return hashlib.sha256(generated).digest()


def sign_token(secret: bytes, prefix: str, payload: dict[str, Any]) -> str:
    body_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body_b64 = _b64u_encode(body_bytes)
    signing_input = f"{prefix}.{body_b64}".encode("ascii")
    sig_b64 = _b64u_encode(hmac.new(secret, signing_input, hashlib.sha256).digest())
    return f"{prefix}.{body_b64}.{sig_b64}"


def verify_token(secret: bytes, token: str, expected_prefix: str) -> dict[str, Any]:
    parts = token.strip().split(".")
    if len(parts) != 3 or parts[0] != expected_prefix:
        raise ValueError("Invalid signed token format")
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    expected_sig = _b64u_encode(hmac.new(secret, signing_input, hashlib.sha256).digest())
    if not hmac.compare_digest(expected_sig, parts[2]):
        raise ValueError("Invalid token signature")
    try:
        payload = json.loads(_b64u_decode(parts[1]).decode("utf-8"))
    except Exception as exc:
        raise ValueError("Malformed token payload") from exc
    if not isinstance(payload, dict):
        raise ValueError("Invalid token payload")
    exp = payload.get("exp")
    if isinstance(exp, (int, float)) and time.time() > float(exp):
        raise ValueError("Signed link has expired")
    return payload


def build_invite_url(app_url: str, signed_token: str) -> str:
    base = app_url.strip().rstrip("/")
    if not base:
        return f"/?invite={quote(signed_token, safe='.-_')}"
    return f"{base}/?invite={quote(signed_token, safe='.-_')}"


def real_client_ip(request: Request) -> str:
    direct = request.client.host if request.client and request.client.host else "local"
    if direct in {"127.0.0.1", "::1", "localhost"}:
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            return real_ip[:64]
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first[:64]
    return direct[:64]


def fingerprint_user_agent(request: Request) -> str:
    ua = (request.headers.get("user-agent") or "").strip()
    if not ua:
        return ""
    return hashlib.sha256(ua.encode("utf-8")).hexdigest()[:32]


def verify_desktop_attestation(
    secret: str,
    client_hdr: str | None,
    ts_hdr: str | None,
    sig_hdr: str | None,
    method: str,
    path: str,
    max_skew_sec: int = 120,
) -> bool:
    if not client_hdr or not client_hdr.strip().lower().startswith("desktop"):
        return False
    clean_secret = secret.strip()
    if not clean_secret:
        return True
    if not ts_hdr or not sig_hdr:
        return False
    try:
        ts_val = int(ts_hdr.strip())
    except ValueError:
        return False
    if abs(int(time.time()) - ts_val) > max_skew_sec:
        return False
    msg = f"{client_hdr.strip()}|{ts_val}|{method.upper()}|{path}".encode("utf-8")
    expected = hmac.new(clean_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig_hdr.strip().lower())


class SlidingRateLimiter:
    """Thread-safe per-IP sliding-window rate limiter."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._hits: dict[tuple[str, str], list[float]] = defaultdict(list)

    def check(self, bucket: str, client_key: str, max_hits: int, window_sec: int, detail: str) -> None:
        now = time.monotonic()
        k = (bucket, client_key)
        with self._lock:
            recent = [ts for ts in self._hits[k] if now - ts < window_sec]
            if len(recent) >= max_hits:
                self._hits[k] = recent
                raise HTTPException(status_code=429, detail=detail)
            recent.append(now)
            self._hits[k] = recent
            if len(self._hits) > 2000:
                stale = [key for key, arr in self._hits.items() if not arr or now - arr[-1] >= window_sec]
                for key in stale[:500]:
                    self._hits.pop(key, None)
