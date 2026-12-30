"""Counting decisions must not reread them all, and slow bookkeeping must not look like a dead scanner."""
import json
import sqlite3
import time

import pytest

from engine import evidence_pipeline as ep


def put(path, i, **snap):
    c = ep._connect(path)
    c.execute("INSERT INTO decisions(decision_id,observed_at,ticker,learning_eligible,snapshot_json,canonical_gamma_snapshot_id) VALUES(?,?,?,?,?,?)",
              (f"d{i}", f"2026-12-30T10:00:{i % 60:02d}", "SPX", i % 2, snap.pop("raw", None) or json.dumps(snap), "g" if i % 3 else None))
    c.commit(); c.close()


def fill(path):
    put(path, 0, eligibility_reason="A", execution_actionable=True, apex_release_version="1")
    put(path, 1, eligibility_reason="B", observational_learning_eligible=True, apex_release_version="2")
    put(path, 2, actionable=True, version="2")
    put(path, 3, raw="{broken")


def test_the_counts_are_right_and_new_decisions_are_added(tmp_path):
    path = tmp_path / "e.db"; fill(path); out = ep.readiness(path)
    assert out["decisions_recorded"] == 4 and out["grade_eligible_decisions"] == 2
    assert out["execution_actionable_decisions"] == 2 and out["observational_eligible_decisions"] == 1
    assert out["eligibility_reasons"] == {"A": 1, "B": 1, "LEGACY_UNSPECIFIED": 1, "UNREADABLE_SNAPSHOT": 1}
    assert out["gamma_release_linkage"]["by_release"] == {
        "1": {"decisions": 1, "gamma_linked": 0, "gamma_missing": 1}, "2": {"decisions": 2, "gamma_linked": 2, "gamma_missing": 0},
        "UNKNOWN": {"decisions": 1, "gamma_linked": 0, "gamma_missing": 1}}
    put(path, 4, eligibility_reason="A", apex_release_version="2")
    again = ep.readiness(path)
    assert again["decisions_recorded"] == 5 and again["eligibility_reasons"]["A"] == 2


def test_each_decision_is_read_only_once(tmp_path, monkeypatch):
    path = tmp_path / "e.db"; fill(path); ep.readiness(path)
    c = ep._connect(path); c.execute("UPDATE decisions SET snapshot_json='{}'"); c.commit()
    assert ep._update_decision_facts(c) == 0; c.close()
    assert ep.readiness(path)["eligibility_reasons"]["A"] == 1


def test_the_first_count_does_not_block_other_writers(tmp_path, monkeypatch):
    path = tmp_path / "e.db"
    for i in range(6):
        put(path, i, eligibility_reason="A")
    monkeypatch.setattr(ep, "FACTS_BATCH", 1); real, wrote = json.loads, []
    def loads(text, *a, **k):
        other = sqlite3.connect(path, timeout=0.2)
        other.execute("INSERT INTO price_samples(ticker,observed_at,price) VALUES('SPX','x',1)"); other.commit(); other.close()
        wrote.append(1); return real(text, *a, **k)
    c = ep._connect(path); c.commit()
    monkeypatch.setattr(ep.json, "loads", loads)
    assert ep._update_decision_facts(c) == 6 and len(wrote) == 6


def test_links_already_made_are_not_written_again(tmp_path):
    from engine import trigger_observatory as to
    evidence, triggers = tmp_path / "e.db", str(tmp_path / "t.db")
    put(evidence, 1)
    e = ep._connect(evidence)
    e.execute("INSERT INTO grading_results(decision_id,graded_at,status,horizon_seconds,outcome_json) VALUES('d1','t1','GRADED',300,?)", (json.dumps({"won": True}),))
    e.commit(); to.initialize_store(triggers)
    c = sqlite3.connect(triggers); c.row_factory = sqlite3.Row
    need = [r for r in c.execute("PRAGMA table_info(observed_trade_triggers)") if r["notnull"] and r["dflt_value"] is None and r["name"] not in ("trigger_id", "source", "source_event_key")]
    names = ["trigger_id", "source", "source_event_key"] + [r["name"] for r in need]
    c.execute(f"INSERT INTO observed_trade_triggers({','.join(names)}) VALUES({','.join('?' * len(names))})",
              ["x", "CANONICAL_DECISION", "d1"] + ["{}" if "json" in r["name"] else 0 if r["type"] in ("INTEGER", "REAL") else "v" for r in need])
    c.commit()
    row = lambda: dict(c.execute("SELECT * FROM observed_trade_triggers").fetchone())
    assert to.sync_canonical_outcomes(path=triggers, evidence_path=str(evidence))["linked"] == 1
    first = row(); assert first["canonical_grade_label"] == "WIN"
    time.sleep(1.1)
    assert to.sync_canonical_outcomes(path=triggers, evidence_path=str(evidence))["linked"] == 1
    assert row() == first                                              # not touched
    e.execute("UPDATE grading_results SET outcome_json=?", (json.dumps({"won": False}),)); e.commit()
    to.sync_canonical_outcomes(path=triggers, evidence_path=str(evidence))
    assert row()["canonical_grade_label"] == "LOSS"                   # a regrade still arrives


def test_only_triggers_that_can_still_change_are_recalculated(tmp_path):
    from engine import trigger_observatory as to
    path = str(tmp_path / "t.db"); to.initialize_store(path)
    c = sqlite3.connect(path); c.row_factory = sqlite3.Row
    info = [r for r in c.execute("PRAGMA table_info(observed_trade_triggers)")]
    def add(tid, at, direction="BULLISH"):
        base = {r["name"]: "{}" if "json" in r["name"] else 0 if r["type"] in ("INTEGER", "REAL") else tid for r in info if r["notnull"] and r["dflt_value"] is None}
        base.update(trigger_id=tid, triggered_at=at, direction=direction, entry_reference=7400.0, status="OBSERVING")
        c.execute(f"INSERT INTO observed_trade_triggers({','.join(base)}) VALUES({','.join('?' * len(base))})", list(base.values())); c.commit()
    now = to._iso()
    add("old", "2026-12-01T15:00:00+00:00"); add("new", now); add("flat", now, "NEUTRAL")
    got = lambda: {r["trigger_id"]: (r["status"], r["window_integrity_status"], r["updated_at"]) for r in c.execute("SELECT * FROM observed_trade_triggers")}
    first = to.initialize_store(path, reconcile="open")["observation_window_integrity"]
    assert first["reconciled"] == 3 and got()["old"][:2] == ("OBSERVATION_WINDOW_INCOMPLETE", "WINDOW_MISSED")
    settled = got()
    assert to.initialize_store(path, reconcile="open")["observation_window_integrity"]["reconciled"] == 1     # "new" is still open
    assert got()["old"] == settled["old"] and got()["flat"] == settled["flat"]
    to._reconcile_window_integrity_conn(c, now="2030-01-01T00:00:00+00:00", only_open=True); c.commit()
    assert got()["new"][:2] == ("OBSERVATION_WINDOW_INCOMPLETE", "WINDOW_MISSED")                           # and is settled in time
    assert to.reconcile_historical_observation_windows(path=path)["ok"]                                     # the full repair still exists


@pytest.fixture
def worker(monkeypatch, tmp_path):
    monkeypatch.setenv("RUN_SCANNER_ON_IMPORT", "false"); monkeypatch.setenv("APEX_SCANNER_PROCESS", "true")
    import scanner_worker
    beats = []
    monkeypatch.setattr(scanner_worker, "write_scanner_heartbeat", lambda body: beats.append(body))
    monkeypatch.setattr(scanner_worker, "_LAST_DETAILS", {})
    return scanner_worker, beats


def test_the_scanner_stays_alive_and_samples_prices_during_slow_bookkeeping(worker, monkeypatch):
    w, beats = worker; prices = []
    monkeypatch.setattr(w, "_hlce_snapshot_provider", lambda: {"spot": 7400.0})
    monkeypatch.setattr(w, "evidence_sample_price", lambda ticker, spot: prices.append((ticker, spot)) or {"ok": True})
    w._beat(); assert beats == []                                      # nothing to report before the first status
    w._write_details({"phase": "RUNNING", "hlce_counts": {"x": 1}})
    monkeypatch.setitem(w.apex_app.STATE, "last_error", "boom")
    w._beat(); w._beat()
    assert len(prices) == 3 and len(beats) == 3
    assert beats[-1]["hlce_counts"] == {"x": 1} and beats[-1]["last_error"] == "boom"
    assert beats[-1]["details_updated_at"] == beats[0]["details_updated_at"]


def test_a_price_problem_does_not_stop_the_signal(worker, monkeypatch):
    w, beats = worker
    def fail(): raise RuntimeError("no price")
    monkeypatch.setattr(w, "_hlce_snapshot_provider", fail)
    w._write_details({"phase": "RUNNING"}); w._beat()
    assert len(beats) == 2
