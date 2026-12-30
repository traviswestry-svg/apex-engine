"""A busy database is not a corrupt one, and Tuesday's history can be put back."""
import os
import pathlib
import sqlite3
import subprocess
import sys

import pytest

from engine import db_resilience
from engine.canonical_persistence import connect

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(db_resilience, "_CHECKED", {})
    monkeypatch.setattr(db_resilience, "CONFIRM_PAUSE_SECONDS", 0)


def make(path, rows=500):
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL"); c.execute("CREATE TABLE t(x)")
    c.executemany("INSERT INTO t VALUES(?)", [(i,) for i in range(rows)]); c.commit(); c.close()


def rows(path):
    c = sqlite3.connect(path)
    try:
        return c.execute("SELECT COUNT(*) FROM t").fetchone()[0]
    finally:
        c.close()


def test_a_database_locked_by_another_process_is_left_alone(tmp_path):
    path = tmp_path / "live.db"; make(path)
    holder = subprocess.Popen([sys.executable, "-c", (
        "import sqlite3,sys\nc=sqlite3.connect(sys.argv[1],isolation_level=None)\n"
        "c.execute('PRAGMA locking_mode=EXCLUSIVE')\nc.execute('INSERT INTO t VALUES(1)')\nprint('held',flush=True)\nsys.stdin.read()"),
        str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        with pytest.raises(sqlite3.OperationalError):          # it really is locked
            c = sqlite3.connect(path, timeout=0.1); c.execute("SELECT * FROM t").fetchone()
        assert db_resilience.ensure_healthy_db(str(path))["healed"] is False
    finally:
        holder.communicate("")
    assert rows(path) == 501 and not list(tmp_path.glob("*.corrupt-*"))


@pytest.mark.parametrize("message,code", [("disk I/O error", 10), ("unable to open database file", 14), ("database is locked", 5)])
def test_other_database_errors_never_replace_it(tmp_path, monkeypatch, message, code):
    path = tmp_path / "live.db"; make(path)
    def fail(*a, **k):
        error = sqlite3.OperationalError(message); error.sqlite_errorcode = code; raise error
    with monkeypatch.context() as m:
        m.setattr(db_resilience.sqlite3, "connect", fail)
        assert db_resilience.ensure_healthy_db(str(path))["healed"] is False
    assert rows(path) == 500


def test_one_corrupt_reading_is_not_enough(tmp_path, monkeypatch):
    path = tmp_path / "live.db"; make(path)
    answers = iter(["malformed", None])
    monkeypatch.setattr(db_resilience, "_corruption", lambda p: next(answers))
    assert db_resilience.ensure_healthy_db(str(path))["healed"] is False


def test_a_corrupt_file_leaves_no_old_log_behind(tmp_path):
    path = tmp_path / "bad.db"
    path.write_bytes(b"garbage " * 999)
    for suffix in ("-wal", "-shm"):
        (tmp_path / f"bad.db{suffix}").write_bytes(b"old")
    result = db_resilience.ensure_healthy_db(str(path))
    assert result["healed"] and not list(tmp_path.glob("bad.db-*"))
    connect(path).close()


def test_a_healthy_file_is_checked_once_per_process(tmp_path, monkeypatch):
    path, seen = tmp_path / "live.db", []; make(path)
    real = db_resilience._corruption
    monkeypatch.setattr(db_resilience, "_corruption", lambda p: seen.append(p) or real(p))
    for _ in range(5):
        connect(path).close()
    assert len(seen) == 1


# ── putting the history back ─────────────────────────────────────────────
def script():
    from engine import database_restore_20261229
    return database_restore_20261229


def tuesday(root):
    make(root / "apex_tracking.db", 5)
    make(root / "apex_tracking.db.corrupt-20261229150247.bak", 9000)
    make(root / "apex_tracking.db.corrupt-20261229152221.bak", 50)
    make(root / "apex_evidence_pipeline.db", 5)
    make(root / "apex_evidence_pipeline.db.corrupt-20261229145248.bak", 9000)
    make(root / "apex_tracking.db.corrupt-20260802122530.bak", 20000)      # an older, unrelated copy


def test_the_largest_copy_from_tuesday_is_restored_and_nothing_is_deleted(tmp_path):
    tuesday(tmp_path); done = script().restore(tmp_path)
    assert all(v.startswith("restored") for v in done.values()) and len(done) == 2
    assert rows(tmp_path / "apex_tracking.db") == rows(tmp_path / "apex_evidence_pipeline.db") == 9000
    assert rows(tmp_path / "apex_tracking.db.replaced-20261229.bak") == 5
    assert rows(tmp_path / "apex_tracking.db.corrupt-20261229152221.bak") == 50
    c = sqlite3.connect(tmp_path / "apex_tracking.db"); c.execute("INSERT INTO t VALUES(1)"); c.commit(); c.close()
    script().restore(tmp_path)                                             # the next start changes nothing
    assert rows(tmp_path / "apex_tracking.db") == 9001


def test_a_damaged_copy_is_not_restored(tmp_path):
    make(tmp_path / "apex_tracking.db", 5)
    copy = tmp_path / "apex_tracking.db.corrupt-20261229150247.bak"; make(copy, 90000)
    data = bytearray(copy.read_bytes()); data[8192:200000] = os.urandom(200000 - 8192); copy.write_bytes(data)
    assert "NOT restored" in script().restore(tmp_path)["apex_tracking.db"]
    assert rows(tmp_path / "apex_tracking.db") == 5 and copy.exists()


def test_a_failed_check_is_not_repeated_on_every_restart(tmp_path, monkeypatch):
    tuesday(tmp_path); calls = []; module = script()
    monkeypatch.setattr(module, "_sound", lambda p: calls.append(p) or "interrupted")
    module.restore(tmp_path); module.restore(tmp_path)
    assert len(calls) == 2 and rows(tmp_path / "apex_tracking.db") == 5          # once per database


def test_a_restore_stopped_halfway_is_finished_by_the_next_start(tmp_path):
    tuesday(tmp_path)
    os.replace(tmp_path / "apex_tracking.db", tmp_path / "apex_tracking.db.replaced-20261229.bak")
    script().restore(tmp_path)
    assert rows(tmp_path / "apex_tracking.db") == 9000


def test_both_processes_starting_together_restore_once(tmp_path):
    tuesday(tmp_path)
    env = {**os.environ, "APEX_PERSISTENT_DISK_PATH": str(tmp_path)}
    run = [subprocess.Popen([sys.executable, "-c", "from engine.database_restore_20261229 import restore_once as r; r()"],
                            cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True) for _ in range(2)]
    text = "".join(p.communicate()[0] for p in run)
    assert text.count("restored from") == 2 and "failed" not in text
    assert rows(tmp_path / "apex_tracking.db") == 9000


@pytest.mark.parametrize("entry,first", [("wsgi.py", "from engine.web_application"), ("scanner_worker.py", "import write_scanner_heartbeat")])
def test_the_restore_comes_before_any_database_is_opened(entry, first):
    text = (ROOT / entry).read_text()
    assert text.index("\n_restore_databases()") < text.index(first)


def test_telegram_says_when_a_database_was_replaced(tmp_path, monkeypatch):
    from engine.execution import safety_state
    from tests.test_decision_and_session_monitor import World, at
    monkeypatch.setattr(safety_state, "_STORE", safety_state.SafetyStore(str(tmp_path / "safety.db")))
    w = World(); m = w.monitor(); w.run(m, "09:45")
    (tmp_path / "apex_tracking.db.corrupt-20261229150247.bak").write_bytes(b"x")
    w.run(m, "10:00")
    assert sum("set aside" in t for t in w.sent) == 1


def test_a_late_heartbeat_names_the_step_that_held_it_up(monkeypatch, capsys):
    monkeypatch.setenv("RUN_SCANNER_ON_IMPORT", "false"); monkeypatch.setenv("APEX_SCANNER_PROCESS", "true")
    import scanner_worker
    worst = scanner_worker._slowest_loop({}, [("start", 0.0), ("evidence_grade", 170.0), ("tick_feed", 171.0)])
    assert worst["seconds"] == 171.0 and worst["steps"] == {"evidence_grade": 170.0, "tick_feed": 1.0}
<<<<<<< Updated upstream
    assert "was late" in capsys.readouterr().out
=======
    assert "was slow" in capsys.readouterr().out
>>>>>>> Stashed changes
    assert scanner_worker._slowest_loop(worst, [("start", 0.0), ("tick_feed", 2.0)]) is worst
