"""Loads private keys from the environment or a git-ignored .env file, without ever printing them."""
from __future__ import annotations

import os
from pathlib import Path

from .safety import parse_env_value

ROOT = Path(__file__).resolve().parents[2]


def load_key(name: str, env_file: Path = ROOT / ".env") -> str | None:
    """Returns the value of `name` from the process environment or, if unset there, from `.env`
    (KEY=VALUE lines; a BOM, `export ` prefixes, spaces around `=` and quotes are accepted).
    Returns None if it is in neither place."""
    value = os.environ.get(name)
    if value:
        return value.strip()
    if env_file.is_file():
        return parse_env_value(env_file.read_text(encoding="utf-8-sig", errors="replace"), name)
    return None
