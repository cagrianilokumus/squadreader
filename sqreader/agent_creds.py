"""Read/write the agent's enrollment credentials — the SECRET half of config.

`config.py` is load-once and read-only and its file (`sqreader.config.json`) is
world-readable; the enrollment secret must NOT live there. It lives here in a
`0600` `.env.agent` next to the config, written only by `sqreader enroll`.
On Windows, where chmod restricts nothing, its ACL is narrowed instead.

Absent file → not enrolled → push stays OFF (opt-in default). Environment
variables of the same name override the file (systemd-creds / container secrets).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# The only keys we persist. Secrets never go in sqreader.config.json.
FIELDS: tuple[str, ...] = (
    "SQREADER_CENTRAL_URL",
    "SQREADER_AGENT_ID",
    "SQREADER_AGENT_SECRET_HEX",
    "SQREADER_PUSH_URL",
    "SQREADER_COMMUNITY",
    "SQREADER_BOUND_HW",
)


def creds_path() -> Path:
    """`.env.agent` location: next to $SQREADER_CONFIG, else the CWD."""
    cfg = os.environ.get("SQREADER_CONFIG")
    base = Path(cfg).parent if cfg else Path.cwd()
    return base / ".env.agent"


def load(path: Path | None = None) -> dict[str, str] | None:
    """Parse `.env.agent` → dict, or None when unreadable. Missing file → {}
    (then env-var overrides may still populate it). Env overrides the file."""
    target = path or creds_path()
    out: dict[str, str] = {}
    try:
        text = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    except OSError:
        return None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key in FIELDS:
            out[key] = value.strip()
    for key in FIELDS:
        env = os.environ.get(key)
        if env:
            out[key] = env
    return out or None


def write(fields: dict[str, str], *, path: Path | None = None) -> Path:
    """Atomically write `.env.agent` (0600). Rejects unknown keys."""
    unknown = set(fields) - set(FIELDS)
    if unknown:
        raise ValueError(f"unknown credential fields: {sorted(unknown)}")
    target = path or creds_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f"{key}={fields[key]}\n" for key in FIELDS if key in fields)
    tmp = target.with_name(target.name + ".tmp")
    try:
        tmp.touch(mode=0o600)
    except PermissionError:
        # Windows' install.ps1 lets the reader's account write this one file,
        # not add files to a folder an administrator runs scripts from.
        if not target.exists():
            raise
        target.write_text(body, encoding="utf-8")
        return target
    _make_private(tmp)  # before the secret goes in; the rename keeps it
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, target)
    return target


def is_enrolled(path: Path | None = None) -> bool:
    creds = load(path)
    return bool(creds and creds.get("SQREADER_AGENT_ID")
               and creds.get("SQREADER_AGENT_SECRET_HEX"))


# Everyone, Authenticated Users, Users, Guests, INTERACTIVE, NETWORK, LOCAL
_BROAD_SIDS = ("S-1-1-0", "S-1-5-11", "S-1-5-32-545", "S-1-5-32-546",
               "S-1-5-4", "S-1-5-2", "S-1-2-0")


def _make_private(path: Path) -> None:
    if sys.platform == "win32":
        _drop_broad_access(path)
        return
    try:
        os.chmod(path, 0o600)
    except (OSError, NotImplementedError):
        pass  # filesystems without POSIX perms


def _drop_broad_access(path: Path) -> None:
    """Take `path` away from the groups every local user is in.

    A folder under C:\\ inherits read for Users and modify for Authenticated
    Users, so on a shared game host any other customer could read the secret.
    Accounts the folder names on their own keep their access: a hosting
    panel's file manager or FTP service is one, and re-enrolling a machine
    nobody can log on to means renaming this file through it.
    """
    if sys.platform != "win32":
        return
    icacls = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                          "System32", "icacls.exe")
    # OWNER RIGHTS (S-1-3-4) first: the writer may itself have had access only
    # through one of the groups.
    steps = (["/inheritance:d"], ["/grant", "*S-1-3-4:F"],
             ["/remove:g", *(f"*{sid}" for sid in _BROAD_SIDS)])
    try:
        for step in steps:
            subprocess.run([icacls, str(path), *step, "/Q"], check=True,
                           capture_output=True, timeout=30,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"warning: could not restrict who can read {path.name} "
              f"({e!r}); other users of this machine may be able to",
              file=sys.stderr)


__all__ = ["FIELDS", "creds_path", "load", "write", "is_enrolled"]
