import datetime as dt
import sqlite3
from engine import scanner_coverage_authority as journal

def now_utc():
    """Resolve time at test execution, not at suite collection.

    Render's full suite can take longer than the journal's ten-minute
    recent/stale boundary.  A module-level timestamp therefore makes this test
    order- and machine-speed-dependent even though the production journal is
    behaving correctly.
    """
    return dt.datetime.now(dt.timezone.utc)


def setup(monkeypatch, tmp_path):
    monkeypatch.setenv('APEX_SCANNER_PROCESS', 'true')
    monkeypatch.setenv('APEX_SCANNER_COVERAGE_DB', str(tmp_path / 'journal.db'))
    return tmp_path / 'journal.db'


def test_correlated_lifecycle_and_duplicate_terminal_rejected(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    observed_at = now_utc()
    assert journal.record('ATTEMPT', attempt_id='cycle-1', occurred_at=observed_at)
    assert journal.record('COMPLETED', attempt_id='cycle-1', occurred_at=observed_at, duration=1.2)
    assert not journal.record('FAILED', attempt_id='cycle-1', occurred_at=observed_at)
    assert not journal.record('ATTEMPT', attempt_id='cycle-1', occurred_at=observed_at)
    r = journal.read_coverage(observed_at.astimezone(journal._ET).date().isoformat())
    assert r['attempt_reconciliation']['paired_terminal_events'] == 1
    assert r['attempt_reconciliation']['stale_open'] == 0
    assert r['failures'] == 0


def test_unpaired_old_attempt_is_diagnostic_not_failure(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    old = now_utc() - dt.timedelta(minutes=30)
    assert journal.record('ATTEMPT', attempt_id='old-cycle', occurred_at=old)
    r = journal.read_coverage(old.astimezone(journal._ET).date().isoformat())
    assert r['attempt_reconciliation']['stale_open'] == 1
    assert r['attempt_reconciliation']['stale_classification'] == 'UNCONFIRMED_NOT_A_FAILURE'
    assert r['failures'] == 0


def test_additive_legacy_schema_migration(monkeypatch, tmp_path):
    path = setup(monkeypatch, tmp_path)
    observed_at = now_utc()
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE scanner_events (id TEXT PRIMARY KEY, boot_id TEXT NOT NULL, pid INTEGER NOT NULL, session_date TEXT NOT NULL, occurred_at TEXT NOT NULL, event TEXT NOT NULL, duration REAL, reason TEXT)')
        db.execute('INSERT INTO scanner_events VALUES (?,?,?,?,?,?,?,?)', ('legacy', 'boot-old', 1, observed_at.astimezone(journal._ET).date().isoformat(), observed_at.isoformat(), 'ATTEMPT', None, None))
    assert journal.record('ATTEMPT', attempt_id='new', occurred_at=observed_at)
    r = journal.read_coverage(observed_at.astimezone(journal._ET).date().isoformat())
    assert r['attempt_reconciliation']['legacy_uncorrelated_attempts'] == 1
    assert r['attempt_reconciliation']['correlated_attempts'] == 1


def test_web_read_only_and_unpaired_terminal_rejected(monkeypatch, tmp_path):
    path = setup(monkeypatch, tmp_path)
    observed_at = now_utc()
    assert journal.record('ATTEMPT', attempt_id='live', occurred_at=observed_at)
    assert not journal.record('COMPLETED', attempt_id='missing', occurred_at=observed_at)
    monkeypatch.setenv('APEX_SCANNER_PROCESS', 'false')
    assert not journal.record('COMPLETED', attempt_id='live', occurred_at=observed_at)
    assert journal.read_coverage(observed_at.astimezone(journal._ET).date().isoformat())['attempt_reconciliation']['recent_open'] == 1
