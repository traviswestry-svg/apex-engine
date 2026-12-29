"""The damaged tracking history is copied out row by row and put in place at the next start."""
import hashlib
import importlib.util
import json
import pathlib
import sqlite3
import struct
import subprocess
import sys
import os

import pytest

from engine import database_restore_20261229 as restore

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("salvage", ROOT / "scripts" / "salvage_tracking_20261229.py")
tool = importlib.util.module_from_spec(spec); spec.loader.exec_module(tool)
N = 20000


def build(root):
    path = root / tool.COPY
    c = sqlite3.connect(path)
    c.executescript("""CREATE TABLE signals(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, x REAL);
        CREATE TABLE notes(k TEXT PRIMARY KEY, v TEXT); CREATE TABLE plain(a, b);
        CREATE UNIQUE INDEX u ON signals(name); CREATE INDEX ix ON signals(x);
        CREATE VIEW big AS SELECT * FROM signals WHERE x>5; PRAGMA user_version=7;""")
    c.executemany("INSERT INTO signals(name,x) VALUES(?,?)", ((f"s{i}", i / 3) for i in range(N)))
    c.executemany("INSERT INTO notes VALUES(?,?)", ((f"k{i}", "é" * 9) for i in range(500)))
    c.executemany("INSERT INTO plain VALUES(?,?)", ((i, b"\x00\xff") for i in range(500)))
    c.commit(); c.execute("PRAGMA journal_mode=WAL"); c.close()
    return path


def leaves(data):
    """Table leaf pages (type 0x0d) with many cells."""
    size = struct.unpack(">H", data[16:18])[0]
    return size, [p for p in range(size, len(data), size) if data[p] == 0x0D and struct.unpack(">H", data[p + 3:p + 5])[0] > 50]


def damage(path, kind):
    data = bytearray(path.read_bytes()); size, pages = leaves(data); page = pages[len(pages) // 2]
    if kind == "order":                                  # two entries swapped: the fault in the real file
        a, b = page + 8 + 20, page + 8 + 60
        data[a:a + 2], data[b:b + 2] = data[b:b + 2], data[a:a + 2]
    elif kind == "zeroed":
        data[page:page + size] = bytes(size)
    elif kind == "several":
        for p in pages[5:len(pages):len(pages) // 4]:
            data[p:p + size] = os.urandom(size)
    path.write_bytes(data)
    c = sqlite3.connect(f"file:{path}?immutable=1", uri=True)
    try:
        assert c.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok"
    except sqlite3.DatabaseError:
        pass
    c.close()


@pytest.mark.parametrize("kind,at_least", [("order", N), ("zeroed", N - 400), ("several", N - 1600)])
def test_everything_readable_comes_back_and_the_original_is_untouched(tmp_path, kind, at_least):
    path = build(tmp_path); damage(path, kind); before = hashlib.sha256(path.read_bytes()).hexdigest()
    said = []; out = tool.salvage(tmp_path, said.append)
    assert out["status"] == "salvaged", said
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    c = sqlite3.connect(tmp_path / tool.RESULT)
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert c.execute("SELECT COUNT(*) FROM signals").fetchone()[0] >= at_least
    assert c.execute("SELECT COUNT(*) FROM signals WHERE name='s'||(id-1) AND abs(x-(id-1)/3.0)<1e-9").fetchone()[0] >= at_least
    lost = N - c.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    if kind == "zeroed":
        assert lost > 0 and any(f"about {lost:,} of {N:,} records are lost" in n for n in out["notes"])
    assert c.execute("SELECT v FROM notes WHERE k='k7'").fetchone()[0] == "é" * 9
    assert c.execute("SELECT b FROM plain WHERE rowid=9").fetchone()[0] == b"\x00\xff"
    assert c.execute("PRAGMA user_version").fetchone()[0] == 7
    assert {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type IN ('index','view') AND sql NOT NULL")} == {"u", "ix", "big"}
    assert c.execute("INSERT INTO signals(name) VALUES('next')").lastrowid == N + 1
    c.close()


def test_the_next_start_puts_it_in_place_once_and_keeps_the_old_one(tmp_path):
    damage(build(tmp_path), "order")
    live = tmp_path / "apex_tracking.db"
    c = sqlite3.connect(live); c.execute("CREATE TABLE today(x)"); c.commit(); c.close()
    (tmp_path / restore.RESULT_FILE).write_text(json.dumps({"apex_tracking.db": "NOT restored"}))
    restore.restore(tmp_path)                            # not salvaged yet: nothing changes
    assert sqlite3.connect(live).execute("SELECT name FROM sqlite_master").fetchall() == [("today",)]
    tool.salvage(tmp_path, lambda t: None)
    restore.restore(tmp_path); restore.restore(tmp_path)
    assert sqlite3.connect(live).execute("SELECT COUNT(*) FROM signals").fetchone()[0] == N
    kept = tmp_path / "apex_tracking.db.replaced-20261229.bak"
    assert sqlite3.connect(kept).execute("SELECT name FROM sqlite_master").fetchall() == [("today",)]
    assert (tmp_path / tool.COPY).exists() and not (tmp_path / tool.RESULT).exists()


def test_the_command_i_give_the_user_works(tmp_path):
    damage(build(tmp_path), "zeroed")
    env = {**os.environ, "APEX_PERSISTENT_DISK_PATH": str(tmp_path)}
    run = lambda: subprocess.run([sys.executable, "scripts/salvage_tracking_20261229.py"], cwd=ROOT, env=env, capture_output=True, text=True)
    first = run()
    assert first.returncode == 0 and "DONE:" in first.stdout, first.stderr
    assert "Already done" in run().stdout


def test_a_missing_copy_changes_nothing(tmp_path):
    assert tool.salvage(tmp_path, lambda t: None)["status"] == "missing" and not list(tmp_path.iterdir())
