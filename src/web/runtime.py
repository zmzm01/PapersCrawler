"""Compare the WebUI startup source snapshot with the current checkout."""

import hashlib
import os
import subprocess
from datetime import datetime
from pathlib import Path

_SOURCE = Path(__file__).resolve().parents[1]
_STARTED = datetime.now().astimezone().isoformat(timespec="seconds")


def _commit() -> str | None:
    root = _SOURCE.parent
    if not (root / ".git").exists():
        return None
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD"], cwd=root,
            stderr=subprocess.DEVNULL, timeout=2, text=True,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _raise_walk_error(error: OSError) -> None:
    raise error


def _fingerprint() -> str | None:
    """Hash paths and contents, including uncommitted Python changes."""
    digest = hashlib.sha256()
    try:
        for directory, folders, files in os.walk(_SOURCE, onerror=_raise_walk_error):
            folders.sort()
            for name in sorted(files):
                if name.endswith(".py"):
                    path = Path(directory) / name
                    digest.update(os.fsencode(path.relative_to(_SOURCE)) + b"\0")
                    digest.update(hashlib.sha256(path.read_bytes()).digest())
    except OSError:
        return None
    return digest.hexdigest()


_STARTUP_SOURCE = _fingerprint()
_STARTUP_COMMIT = _commit()


def runtime_status() -> dict:
    """Return the startup revision and current Python source check.

    Returns
    -------
    dict
        Source state is current, stale or unknown if a snapshot failed.
    """
    current = _fingerprint()
    if not current or not _STARTUP_SOURCE:
        state = "unknown"
    else:
        state = "current" if current == _STARTUP_SOURCE else "stale"
    return {"commit": _STARTUP_COMMIT, "started_at": _STARTED, "state": state}
