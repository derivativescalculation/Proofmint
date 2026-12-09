"""Small safety helpers shared by the miner: private files (gas key, config) and RPC URL masking.

Nothing here ever prints or logs a key. File permissions are tightened on a best-effort basis: owner-only
mode 0o600 on POSIX, and on Windows an ACL without inheritance that grants only the current user.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

# -- RPC URLs --------------------------------------------------------------------------------------
# Provider URLs often carry an API key in the path or query (https://host/v3/<key>, ?apikey=...). They are
# never printed in full: only the scheme and host are shown.
_SECRET_URLS: set[str] = set()


def mask_url(url: str) -> str:
    """`https://user:pw@host:8545/v3/KEY?x=1` -> `https://host:8545/…`; a bare `https://host` stays as is."""
    try:
        p = urlsplit(str(url).strip())
    except ValueError:
        return "<rpc>"
    if not p.scheme or not p.hostname:
        return "<rpc>"
    host = p.hostname + (f":{p.port}" if p.port else "")
    hidden = (p.path not in ("", "/")) or p.query or p.fragment
    return f"{p.scheme}://{host}/…" if hidden else f"{p.scheme}://{host}"


def register_url(url: str) -> None:
    """Remembers an RPC URL so that `scrub` removes it (and its path) from error messages and logs."""
    if url:
        _SECRET_URLS.add(str(url).strip())


def scrub(text: str) -> str:
    """Replaces every registered URL, and its path and query on their own, with the masked form.
    Library errors quote the URL (web3) or only its path (`Max retries exceeded with url: /v3/KEY`)."""
    text = str(text)
    for url in sorted(_SECRET_URLS, key=len, reverse=True):
        if url in text:
            text = text.replace(url, mask_url(url))
        p = urlsplit(url)
        tail = p.path + (f"?{p.query}" if p.query else "")
        if len(tail) > 1:
            text = text.replace(tail, "/…")
        if p.username or p.password:
            text = text.replace(p.netloc, p.hostname or "")
    return text


# -- private files ---------------------------------------------------------------------------------
def restrict_windows_acl(path: Path) -> bool:
    """Removes inherited permissions and grants full control to the current user only (best effort).
    Runs icacls with an argument list, never through a shell."""
    user = os.environ.get("USERNAME")
    if sys.platform != "win32" or not user:
        return False
    try:
        r = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                           capture_output=True, text=True, timeout=30, check=False)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def write_private(path: Path, text: str, *, exclusive: bool = False) -> None:
    """Writes `text` to a file that only the current user can read. With `exclusive=True` the file must not
    exist yet (FileExistsError otherwise), so an existing file is never overwritten."""
    path = Path(path)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_EXCL if exclusive else os.O_TRUNC) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if sys.platform == "win32":
            restrict_windows_acl(path)
        elif hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)  # an existing file keeps its old mode with O_TRUNC
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)


def parse_env_value(text: str, name: str) -> str | None:
    """Value of `name` in KEY=VALUE text. Tolerates a UTF-8 BOM, `export ` prefixes, spaces around `=`,
    quotes, CRLF line ends and comments. Returns None if the name is absent or empty."""
    text = text.lstrip("﻿")
    for line in text.splitlines():
        line = line.strip().lstrip("﻿")
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k.startswith("export "):
            k = k[len("export "):].strip()
        if k == name:
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1].strip()
            return v or None
    return None
