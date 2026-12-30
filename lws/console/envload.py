"""Load local .env files without overriding variables already in the process."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_local_env() -> None:
    if os.environ.get("LWS_SKIP_DOTENV", "").lower() in {"1", "true", "yes"}:
        return
    for name in (".env", ".env.local", ".env.saas"):
        path = ROOT / name
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if not key or key in os.environ:
                continue
            os.environ[key] = value.strip().strip('"').strip("'")
