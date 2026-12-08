"""Loads private keys from the environment or a git-ignored .env file, without ever printing them."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_key(name: str, env_file: Path = ROOT / ".env") -> str | None:
    """Returns the value of `name` from the process environment or, if unset there, from `.env`
    (simple KEY=VALUE lines). Returns None if it is in neither place."""
    value = os.environ.get(name)
    if value:
        return value.strip()
    if env_file.is_file():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip().removeprefix("export ").strip() == name:
                return v.strip().strip('"').strip("'") or None
    return None
