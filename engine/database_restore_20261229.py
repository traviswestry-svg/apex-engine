"""Put back the databases that were wrongly set aside on 2026-12-29.

A database that was only busy was treated as corrupt and replaced with an empty one.
Runs first in both APEX processes, before either opens a database; the second one waits
for the first. For each affected
database it takes the largest copy set aside that day, checks it from end to end, and
swaps it in. Nothing is deleted: the database it replaces is kept beside it.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import time
from pathlib import Path

ASIDE = re.compile(r"^(?P<db>.+\.db)\.corrupt-20261229\d{6}\.bak$")
CHECK_LIMIT_SECONDS = 300.0
RESULT_FILE = "apex_restore_20261229.json"      # a verdict is final: no second attempt, no repeated long check


def _log(text: str) -> None:
    print(f"APEX restore: {text}", flush=True)


def _sound(path: Path) -> str:
    """'ok' when the whole file passes SQLite's own check, otherwise the reason."""
    started = time.monotonic()
    conn = sqlite3.connect(str(path), timeout=5)
    try:
        conn.set_progress_handler(lambda: time.monotonic() - started > CHECK_LIMIT_SECONDS, 100_000)
        return str(conn.execute("PRAGMA quick_check(1)").fetchone()[0])
    except sqlite3.Error as exc:
        return f"{type(exc).__name__}: {exc}"
    finally:
        conn.close()


def _move(source: Path, target: Path) -> None:
    for suffix in ("-wal", "-shm", ""):
        part = Path(str(source) + suffix)
        if part.exists():
            os.replace(part, str(target) + suffix)


def _place_salvaged(root: Path) -> None:
    """Put in the database that scripts/salvage_tracking_20261229.py rebuilt and checked."""
    salvaged, live = root / "apex_tracking.db.salvaged-20261229", root / "apex_tracking.db"
    if not salvaged.exists():
        return
    with open(root / (RESULT_FILE + ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not salvaged.exists():
            return                      # the other process did it while this one waited
        if live.exists():
            kept, number = root / "apex_tracking.db.replaced-20261229.bak", 1
            while kept.exists():
                number += 1
                kept = root / f"apex_tracking.db.replaced-20261229-{number}.bak"
            _move(live, kept)
        _move(salvaged, live)
        _log("apex_tracking.db: salvaged history is in place")


def restore(root: Path) -> dict[str, str]:
    _place_salvaged(root)
    copies: dict[str, list[Path]] = {}
    for path in root.glob("*.db.corrupt-20261229*.bak"):
        match = ASIDE.match(path.name)
        if match:
            copies.setdefault(match["db"], []).append(path)
    if not copies:
        return {}
    result = root / RESULT_FILE
    with open(root / (RESULT_FILE + ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            done = json.loads(result.read_text())
        except (OSError, ValueError):
            done = {}
        for name, found in sorted(copies.items()):
            if name not in done:
                done[name] = _restore_one(root, name, [p for p in found if p.exists()])
                _log(f"{name}: {done[name]}")
                partial = root / (RESULT_FILE + ".tmp")
                partial.write_text(json.dumps(done, indent=1))
                os.replace(partial, result)
    return done


def _restore_one(root: Path, name: str, found: list[Path]) -> str:
    live, kept = root / name, root / f"{name}.replaced-20261229.bak"
    if kept.exists() and live.exists():
        return "already restored"
    if not found:
        return "NOT restored: the copy is gone"
    best = max(found, key=lambda p: p.stat().st_size)
    if live.exists() and live.stat().st_size >= best.stat().st_size:
        return "left alone: the current database is larger"
    _log(f"checking {best.name} ({best.stat().st_size / 1e6:.0f} MB), this can take a few minutes")
    verdict = _sound(best)
    if verdict != "ok":
        if kept.exists() and not live.exists():
            _move(kept, live)
        return f"NOT restored, the copy did not pass its check: {verdict}"
    if live.exists():
        _move(live, kept)
    _move(best, live)       # stopped between these two moves, the next start finishes the job
    return f"restored from {best.name}"


def restore_once() -> None:
    """Never raises: a failed repair must not stop APEX from starting."""
    try:
        from engine.operational_runtime import persistent_root
        restore(persistent_root())
    except Exception as exc:
        _log(f"failed, continuing without it: {type(exc).__name__}: {exc}")
