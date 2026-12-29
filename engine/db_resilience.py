"""APEX DB resilience — quarantine a corrupt SQLite file before it is used.

Interrupted writes (e.g. a deploy cancelled mid-flight while the mounted disk is
being written) can leave a database file whose header is invalid. SQLite then
raises ``file is not a database`` on every open, which silently disables tracking
and the signal evaluator. This helper detects that condition cheaply and moves
the bad file aside so the application can recreate a fresh one, turning a hard
brick into a self-healing event.

It is intentionally conservative: it only quarantines a file it can prove is
unreadable, it never deletes data, and any unexpected error leaves the file
untouched (the caller's own error handling still applies).
"""
from __future__ import annotations

import datetime as dt
import os
import sqlite3
import time
from typing import Any

# Skip healing for these pseudo-paths.
_SKIP = {"", ":memory:"}


CORRUPT_CODES = {11, 26}        # SQLITE_CORRUPT, SQLITE_NOTADB
CONFIRM_READS = 3
CONFIRM_PAUSE_SECONDS = 0.5

# Files already checked by this process: path -> (device, inode). A file in use by
# running processes is not re-examined on every connection, only once per process.
_CHECKED: dict[str, tuple[int, int]] = {}


def _corruption(path: str) -> str | None:
    """The error text when SQLite reports this file as corrupt, otherwise None.

    A busy, locked, unreadable or slow file is NOT corrupt. Treating a lock as
    corruption once replaced healthy, multi-gigabyte databases with empty ones.
    """
    conn = None
    try:
        conn = sqlite3.connect(path, timeout=5)
        conn.execute("PRAGMA schema_version;").fetchone()
        conn.execute("SELECT name FROM sqlite_master LIMIT 1;").fetchone()
        return None
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", None)
        return f"{type(exc).__name__}: {exc}" if code is not None and code & 0xFF in CORRUPT_CODES else None
    except Exception:
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _confirmed_corruption(path: str) -> str | None:
    """Corruption must be seen on every one of several reads before a file is moved."""
    reason = None
    for attempt in range(CONFIRM_READS):
        if attempt:
            time.sleep(CONFIRM_PAUSE_SECONDS)
        reason = _corruption(path)
        if reason is None:
            return None
    return reason


def ensure_healthy_db(path: str) -> dict[str, Any]:
    """Ensure the SQLite file at ``path`` is usable, quarantining it if not.

    Returns a small status dict. When a corrupt file is found it is renamed to
    ``<path>.corrupt-<UTC timestamp>.bak`` and ``healed`` is True; the caller's
    next connect then creates a fresh database.
    """
    if not path or path in _SKIP:
        return {"ok": True, "healed": False, "reason": "no-op path"}
    try:
        if not os.path.exists(path):
            return {"ok": True, "healed": False, "reason": "absent (will be created)"}
        if os.path.getsize(path) == 0:
            return {"ok": True, "healed": False, "reason": "empty (will be initialized)"}
        stat = os.stat(path)
        identity = (stat.st_dev, stat.st_ino)
        if _CHECKED.get(path) == identity:
            return {"ok": True, "healed": False, "reason": "already checked"}
        reason = _confirmed_corruption(path)
        if reason is None:
            _CHECKED[path] = identity
            return {"ok": True, "healed": False, "reason": "not corrupt"}

        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S")
        quarantine = f"{path}.corrupt-{stamp}.bak"
        os.replace(path, quarantine)
        # The write-ahead log belongs to the old file. Left behind, it would be applied
        # to the new database and damage it.
        for suffix in ("-wal", "-shm"):
            if os.path.exists(path + suffix):
                os.replace(path + suffix, quarantine + suffix)
        print(f"APEX db_resilience: quarantined corrupt DB '{path}' -> '{quarantine}' ({reason}). "
              f"A fresh database will be created.", flush=True)
        return {"ok": True, "healed": True, "quarantined_to": quarantine,
                "reason": "corrupt file quarantined"}
    except Exception as exc:  # never let healing itself crash startup
        print(f"APEX db_resilience: heal check failed for '{path}' (leaving as-is): {exc}",
              flush=True)
        return {"ok": False, "healed": False, "reason": str(exc)}
