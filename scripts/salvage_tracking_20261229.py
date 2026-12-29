#!/usr/bin/env python3
"""Copy every readable record out of the damaged tracking database of 2026-12-29.

Run once in the Render Shell while APEX keeps running:

    python scripts/salvage_tracking_20261229.py

It reads the set-aside copy, never changes it, and does not touch the database in use.
The result is a new file that APEX puts in place at its next start.
"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from urllib.parse import quote

COPY = "apex_tracking.db.corrupt-20261229150247.bak"
RESULT = "apex_tracking.db.salvaged-20261229"
BATCH = 2000


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _open_damaged(path: Path) -> sqlite3.Connection:
    # immutable: no lock, no log file, no write of any kind next to the original.
    conn = sqlite3.connect(f"file:{quote(str(path))}?immutable=1", uri=True)
    conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
    return conn


class _Table:
    def __init__(self, source: sqlite3.Connection, target: sqlite3.Connection, name: str, sql: str) -> None:
        self.source, self.target, self.name = source, target, name
        info = target.execute(f"PRAGMA table_info({_q(name)})").fetchall()
        keys = [c for c in info if c[5]]
        self.has_rowid = not re.search(r"WITHOUT\s+ROWID", sql, re.I)
        alias = len(keys) == 1 and keys[0][2].upper() == "INTEGER"
        names = [_q(c[1]) for c in info]
        self.read = (["rowid"] if self.has_rowid else []) + names
        write = (["rowid"] if self.has_rowid and not alias else []) + names
        self.skip = len(self.read) - len(write)
        self.insert = f"INSERT OR IGNORE INTO {_q(name)} ({','.join(write)}) VALUES ({','.join('?' * len(write))})"
        self.unreadable = 0

    def _copy(self, clause: str = "", values: tuple = ()) -> tuple[bool, object]:
        """Copy rows until the end or the first damaged spot. Returns (finished, last rowid)."""
        batch, last = [], None
        try:
            for row in self.source.execute(f"SELECT {','.join(self.read)} FROM {_q(self.name)} NOT INDEXED {clause}", values):
                batch.append(row[self.skip:]); last = row[0]
                if len(batch) >= BATCH:
                    self._write(batch); batch = []
            return True, last
        except sqlite3.DatabaseError:
            return False, last
        finally:
            self._write(batch)

    def _write(self, batch: list) -> None:
        try:
            self.target.executemany(self.insert, batch)
        except sqlite3.Error:
            for row in batch:           # one bad value must not cost the others
                try:
                    self.target.execute(self.insert, row)
                except sqlite3.Error:
                    self.unreadable += 1

    def _bounds(self) -> tuple[int, int]:
        ends = []
        for order in ("ASC", "DESC"):
            try:
                row = self.source.execute(f"SELECT rowid FROM {_q(self.name)} NOT INDEXED ORDER BY rowid {order} LIMIT 1").fetchone()
                ends.append(row[0] if row else 0)
            except sqlite3.DatabaseError:
                ends.append(None)
        try:
            counter = self.source.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (self.name,)).fetchone()
        except sqlite3.DatabaseError:
            counter = None
        known = self.target.execute(f"SELECT MAX(rowid) FROM {_q(self.name)}").fetchone()[0] or 0
        high = max(ends[1] or 0, counter[0] if counter else 0, known)
        return min(ends[0] if ends[0] is not None else 1, 1), high

    def copy(self) -> None:
        finished, _ = self._copy()
        if finished:
            return
        if not self.has_rowid:
            keys = ",".join(self.read)
            self._copy(f"ORDER BY {keys.split(',')[0]} DESC")
            self.unreadable += 1
            return
        # Work around the damage: halve the range until only the bad spot is left.
        low, high = self._bounds()
        ranges = [(low, high)]
        while ranges:
            low, high = ranges.pop()
            if low > high:
                continue
            finished, last = self._copy("WHERE rowid BETWEEN ? AND ? ORDER BY rowid", (low, high))
            if finished:
                continue
            start = max(low, last + 1) if isinstance(last, int) else low
            if start >= high:
                self.unreadable += 1
                continue
            middle = (start + high) // 2
            ranges += [(middle + 1, high), (start, middle)]


def _expected(source: sqlite3.Connection, target: sqlite3.Connection, name: str) -> int:
    """How many records the damaged file's own indexes list. 0 when they cannot tell."""
    best = 0
    for row in target.execute(f"PRAGMA index_list({_q(name)})").fetchall():
        if row[4]:
            continue                    # a partial index covers only some records
        try:
            best = max(best, source.execute(f"SELECT COUNT(*) FROM {_q(name)} INDEXED BY {_q(row[1])}").fetchone()[0])
        except sqlite3.DatabaseError:
            pass
    return best


def salvage(root: Path, say=print) -> dict:
    copy, result, work = root / COPY, root / RESULT, root / (RESULT + ".working")
    if result.exists():
        say("Already done. Restart the service in Render to put it in place.")
        return {"status": "done"}
    if not copy.exists():
        say(f"{COPY} was not found in {root}. Nothing was changed.")
        return {"status": "missing"}
    if shutil.disk_usage(root).free < copy.stat().st_size * 1.3:
        say("Not enough free disk space. Nothing was changed.")
        return {"status": "no space"}
    for leftover in (work, Path(str(work) + "-journal")):
        leftover.unlink(missing_ok=True)
    source, target, counts, notes = _open_damaged(copy), sqlite3.connect(work), {}, []
    try:
        target.execute(f"PRAGMA page_size={source.execute('PRAGMA page_size').fetchone()[0]}")
        target.execute("PRAGMA journal_mode=OFF"); target.execute("PRAGMA synchronous=OFF")
        schema = source.execute("SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'").fetchall()
        tables = [(n, s) for kind, n, s in schema if kind == "table"]
        later = [(n, s) for kind, n, s in schema if kind != "table"]
        for _, sql in tables:
            target.execute(sql)
        unique = [(n, s) for n, s in later if re.match(r"CREATE\s+UNIQUE", s, re.I)]
        for _, sql in unique:
            target.execute(sql)
        for name, sql in tables:
            started, table = time.monotonic(), _Table(source, target, name, sql)
            table.copy(); target.commit()
            counts[name] = target.execute(f"SELECT COUNT(*) FROM {_q(name)}").fetchone()[0]
            expected = _expected(source, target, name)
            if expected > counts[name]:
                notes.append(f"{name}: about {expected - counts[name]:,} of {expected:,} records are lost")
            if table.unreadable:
                notes.append(f"{name}: {table.unreadable} damaged spot(s) skipped")
            say(f"{name}: {counts[name]:,} " + (f"of about {expected:,} " if expected > counts[name] else "") + f"records ({time.monotonic() - started:.0f} s)"
                + (f", {table.unreadable} damaged spot(s) skipped" if table.unreadable else ""))
        try:
            for name, seq in source.execute("SELECT name,seq FROM sqlite_sequence").fetchall():
                done = target.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name=?", (seq, name))
                if not done.rowcount:
                    target.execute("INSERT INTO sqlite_sequence(name,seq) VALUES(?,?)", (name, seq))
        except sqlite3.DatabaseError:
            pass                        # no AUTOINCREMENT tables
        for item in later:
            if item not in unique:
                target.execute(item[1])
        target.execute(f"PRAGMA user_version={int(source.execute('PRAGMA user_version').fetchone()[0])}")
        target.commit()
        say("Checking the new database from end to end...")
        verdict = target.execute("PRAGMA integrity_check(1)").fetchone()[0]
        target.execute("PRAGMA synchronous=FULL"); target.execute("PRAGMA journal_mode=WAL")    # as APEX uses it
    finally:
        target.close(); source.close()
    if verdict != "ok":
        say(f"The new database did not pass its check ({verdict}). Nothing was changed.")
        return {"status": "failed", "counts": counts}
    with open(work, "rb+") as handle:
        os.fsync(handle.fileno())
    os.replace(work, result)
    say(f"\nDONE: {sum(counts.values()):,} records recovered in {len(counts)} tables. "
        + ("Skipped: " + "; ".join(notes) if notes else "No unreadable spots."))
    say("Paste this output to Claude before you restart the service.")
    return {"status": "salvaged", "counts": counts, "notes": notes}


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from engine.operational_runtime import persistent_root
    outcome = salvage(persistent_root(), say=lambda text: print(text, flush=True))
    sys.exit(0 if outcome["status"] in ("salvaged", "done") else 1)
