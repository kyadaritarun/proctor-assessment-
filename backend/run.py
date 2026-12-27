"""Launch the backend using .env (local) or .env.dev (live/prod) without renaming files.

Usage:
  python run.py           # loads backend/.env (local testing)
  python run.py dev       # loads backend/.env.dev (live/prod domain)
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
VALID_MODES = {"local", "dev", "prod"}


def load_mode_env(mode: str, base_dir: Path = BASE_DIR) -> dict[str, str]:
    clean = (mode or "local").strip().lower()
    if clean not in VALID_MODES:
        raise SystemExit(f"Unknown backend mode {mode!r}. Use local or dev.")
    if clean == "prod" and not (base_dir / ".env.prod").is_file():
        clean = "dev"
    target = ".env" if clean == "local" else f".env.{clean}"
    target_path = base_dir / target
    if clean != "local" and not target_path.is_file():
        raise SystemExit(f"Missing {target_path.name} in backend/. Create it first or use 'local'.")

    out: dict[str, str] = {}
    if clean != "local":
        out["PROCTOR_ENV"] = clean
    if target_path.is_file():
        for raw_line in target_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    mode = "local"
    extra_uvicorn: list[str] = []
    if args and not args[0].startswith("-"):
        mode = args[0]
        extra_uvicorn = args[1:]
    else:
        extra_uvicorn = args

    env_values = load_mode_env(mode)
    proc_env = {**os.environ, **env_values}
    if mode == "local":
        proc_env.pop("PROCTOR_ENV", None)
    host = proc_env.get("PROCTOR_HOST", "127.0.0.1") or "127.0.0.1"
    port = proc_env.get("PROCTOR_PORT", "8000") or "8000"

    env_label = ".env" if mode == "local" else f".env.{env_values.get('PROCTOR_ENV', mode)}"
    cmd = [sys.executable, "-m", "uvicorn", "app:app", "--host", host, "--port", port, *extra_uvicorn]
    print(f"[run.py] Starting backend ({env_label}) on {host}:{port}")
    proc = subprocess.Popen(cmd, cwd=str(BASE_DIR), env=proc_env)
    try:
        return proc.wait()
    except KeyboardInterrupt:
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.terminate()
        print("\n[run.py] Backend stopped.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
