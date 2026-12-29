"""The decision needs real evidence and both engines; the session monitor reports once."""
import datetime as dt
import json
import pathlib
import threading

import pytest

from engine.execution import safety_state, session_monitor
from engine.execution.canonical_governance import evaluate_open_risk, governance_snapshot_from_decision
from engine.execution.session_monitor import SessionMonitor
from engine.institutional_decision_engine import build_institutional_decision
from engine.institutional_decision_object import build_canonical_institutional_decision as decide
from tests.test_institutional_decision_engine import sample

REPLAY = json.loads((pathlib.Path(__file__).parent / "fixtures" / "decision_2026_12_28_1046.json").read_text())


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("APEX_PERSISTENT_DIR", str(tmp_path))
    monkeypatch.setattr("engine.thesis_lifecycle._db_path", lambda: tmp_path / "thesis.db")
    monkeypatch.setattr(safety_state, "_STORE", safety_state.SafetyStore(str(tmp_path / "safety.db")))
    monkeypatch.setenv("APEX_PAPER_TRADING", "true")


# ── decision ──────────────────────────────────────────────────────────────
def test_monday_false_signal_is_no_trade():
    out, page = decide(REPLAY, session_state="MARKET_OPEN"), build_institutional_decision(REPLAY)
    assert out["actionable"] is False and out["action"] == "NO_TRADE"
    assert {"FLOW_OR_DEALER_DATA_MISSING", "TRADE_ENGINE_NO_TRADE"} <= set(out["actionability_blockers"])
    assert out["raw_conviction"] < 55 and out["consensus"]["effective_consensus"] < 50     # was 77.4 and 83.9
    assert page["decision"] != "TRADE_CANDIDATE" and page["execution_eligible"] is False


def test_a_strong_morning_can_still_be_traded():
    out, page = decide(sample(), session_state="MARKET_OPEN"), build_institutional_decision(sample())
    assert out["actionable"] is True and out["actionability_blockers"] == []
    assert page["decision"] == "TRADE_CANDIDATE" and page["execution_eligible"] is True
    assert page["components"]["dealer"]["available"] and page["components"]["flow"]["available"]


@pytest.mark.parametrize("change,code", [
    ({"decision_state": "NO_TRADE"}, "TRADE_ENGINE_NO_TRADE"),
    ({"decision_state": "WATCH_CALLS"}, "TRADE_ENGINE_WATCH_CALLS"),
    ({"decision_state": None}, "TRADE_ENGINE_UNAVAILABLE"),
    ({"risk": {"approved_side": "PUT"}}, "TRADE_ENGINE_DISAGREES"),
    ({"risk": {}}, "TRADE_ENGINE_DISAGREES"),
    ({"flow_intelligence_2": {"available": False}}, "FLOW_OR_DEALER_DATA_MISSING"),
    ({"dealer_positioning": {}}, "FLOW_OR_DEALER_DATA_MISSING"),
    ({"execution_intelligence": {}}, "MISSING_EXECUTION"),
    ({"institutional_intelligence": {}}, "MISSING_CONFIDENCE"),
])
def test_anything_missing_or_disagreeing_blocks_the_order(change, code):
    out = decide({**sample(), **change}, session_state="MARKET_OPEN")
    assert out["actionable"] is False and code in out["actionability_blockers"]
    gate = evaluate_open_risk(governance_snapshot_from_decision({**out, "timestamp": 1000.0}), proposed_side="CALL",
                              now_epoch=1001.0, max_age_seconds=180)
    assert not gate.allow
    assert code.replace("_", " ").lower() in " ".join(b["detail"] for b in gate.blockers)


def test_reading_a_status_page_before_the_first_result_does_not_change_the_thesis():
    from engine.thesis_lifecycle import get_state
    live = {**sample(), "session_date": "2026-12-29"}
    decide(live, session_state="MARKET_OPEN")
    before = get_state("SPX", "2026-12-29")
    page = build_institutional_decision({})
    assert page["decision"] == "WARMING_UP" and page["blocking_reasons"] == ["WARMING_UP"]
    build_institutional_decision(live)
    after = get_state("SPX", "2026-12-29")
    assert (before["state"], before["dominant_direction"]) == (after["state"], after["dominant_direction"])


# ── gamma levels ──────────────────────────────────────────────────────────
def test_walls_come_from_todays_expiration():
    from engine.gamma import build_gamma_from_quantdata_response
    today, later = dt.date(2026, 12, 29), "2027-03-19"
    def curve(peak_call, peak_put, size):
        return {str(k): {"callExposure": size * (20 if k == peak_call else 1),
                         "putExposure": -size * (20 if k == peak_put else 1)} for k in range(7000, 8001, 25)}
    payload = {"data": {"SPX": {"stockPrice": 7390, "exposureMap": {
        today.isoformat(): curve(7425, 7350, 1e6), later: curve(8000, 7000, 1e8)}}}}
    out = build_gamma_from_quantdata_response(payload, "SPX", as_of=today)
    assert (out["call_wall"], out["put_wall"]) == (7425, 7350)
    assert out["levels_expiration"] == "2026-12-29"


# ── session monitor ───────────────────────────────────────────────────────
class World:
    def __init__(self):
        self.now, self.sent, self.fail = at("09:20"), [], False
        self.option, self.spot, self.beat, self.refreshed = 1.0, 2.0, 5.0, 0
        self.scan, self.orders, self.trades, self.blockers, self.age = 60, [], [], [], None

    def send(self, text):
        if self.fail:
            return False
        self.sent.append(text)
        return True

    def heartbeat(self):
        done = dt.datetime.fromtimestamp(self.now - self.scan, dt.timezone.utc).isoformat()
        return {"available": True, "age_seconds": self.beat, "scan_completion_runtime": {"last_completed_at": done}}

    def refresh(self):
        self.refreshed += 1

    def monitor(self):
        return SessionMonitor(
            send=self.send, option_age=lambda day: self.option, spot_age=lambda: self.spot, heartbeat=self.heartbeat,
            blockers=lambda: self.blockers, snapshot=lambda: {"orders": self.orders, "unresolved": []},
            paper_results=lambda: {"trades": self.trades}, decision_age=lambda: self.age,
            refresh_decision=self.refresh, clock=lambda: self.now)

    def run(self, monitor, until, step=15):
        while self.now < at(until):
            monitor.tick()
            self.now += step


def at(clock, day="2026-12-29"):
    return dt.datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=safety_state.EASTERN).timestamp()


def test_a_quiet_day_sends_exactly_two_messages():
    w = World(); w.run(w.monitor(), "16:00")
    assert len(w.sent) == 2
    assert "READY" in w.sent[0] and "NOT READY" not in w.sent[0] and "PAPER" in w.sent[0]
    assert "No trades today" in w.sent[1]


def test_nothing_is_sent_or_refreshed_on_a_holiday_or_weekend():
    for day in ("2027-01-01", "2027-01-02"):
        w = World(); w.now = at("09:36", day); m = w.monitor()
        for _ in range(20):
            m.tick(); w.now += 600
        assert w.sent == [] and w.refreshed == 0


def test_an_outage_alerts_once_and_recovery_once():
    w = World(); m = w.monitor(); w.run(m, "09:45")
    w.option = 600; w.run(m, "10:05")
    assert sum("DATA PROBLEM" in t for t in w.sent) == 1
    m = w.monitor(); w.run(m, "10:15")                       # the worker restarted during the outage
    assert sum("DATA PROBLEM" in t for t in w.sent) == 1
    w.option = 1; w.run(m, "10:30")
    assert sum("are back" in t for t in w.sent) == 1
    w.option = None; w.run(m, "10:45")                       # a second outage is a new alert
    assert sum("DATA PROBLEM" in t for t in w.sent) == 2


def test_one_bad_reading_is_not_an_outage():
    w = World(); m = w.monitor(); w.run(m, "09:45")
    w.spot = 500; w.run(m, "09:45:40"); w.spot = 1; w.run(m, "10:00")
    assert not any("DATA PROBLEM" in t for t in w.sent)


def test_a_dead_scanner_is_noticed():
    w = World(); m = w.monitor(); w.run(m, "09:45"); w.beat = 900; w.run(m, "09:50")
    assert "stopped reporting" in w.sent[-1]
    w.beat = 5; w.run(m, "09:55"); w.scan = 5000; w.run(m, "10:00")
    assert "last scan" in w.sent[-1] and "DATA PROBLEM" in w.sent[-1]


def test_a_failed_send_is_retried_and_then_not_repeated():
    w = World(); m = w.monitor(); w.fail = True; w.run(m, "09:38"); assert w.sent == []
    w.fail = False; w.run(m, "09:50"); assert len(w.sent) == 1


def test_overlapping_workers_send_one_report():
    w = World(); w.now = at("09:36"); gate = threading.Barrier(4)
    def work(m):
        gate.wait(); m.tick()
    threads = [threading.Thread(target=work, args=(w.monitor(),)) for _ in range(4)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert len(w.sent) == 1


def test_no_lock_is_held_while_sending():
    w = World(); w.now = at("09:36"); free = []
    def send(text):
        other = safety_state.SafetyStore(safety_state.store().path)
        def probe():
            with other.exclusive():
                free.append(True)
        t = threading.Thread(target=probe, daemon=True); t.start(); t.join(3)
        return True
    w.send = send; w.monitor().tick()
    assert free == [True]


def entry(**kw):
    return {"kind": "ENTRY", "filled_qty": 1, "closed": 0, "status": "FILLED", "protection": "", "label": "7400 CALL", **kw}


def test_closing_report_waits_for_the_last_trade():
    w = World(); w.now = at("11:50"); w.orders = [entry(protection="STOP_WORKING")]; m = w.monitor()
    w.run(m, "11:58"); assert w.sent == []
    w.orders = [entry(closed=1), entry(filled_qty=0, status="CANCELED")]
    w.trades = [{"day": "2026-12-29", "contract": "7400 CALL", "quantity": 1, "status": "CLOSED", "entry": 5.0,
                 "exit": 6.0, "fees": 2.4, "pnl": 97.6}]
    w.run(m, "13:00")
    assert len(w.sent) == 1 and "+$97.60" in w.sent[0] and "never filled: 1" in w.sent[0]


def test_a_position_that_never_closed_is_reported_with_its_missing_stop():
    w = World(); w.now = at("11:56"); w.orders = [entry()]; w.run(w.monitor(), "13:00")
    assert len(w.sent) == 1 and "STILL OPEN with NO STOP: 7400 CALL" in w.sent[0]


def test_morning_report_lists_what_blocks_an_entry():
    w = World(); w.blockers = ["Flatten is in progress."]; safety_state.set_kill_switch(True, "TEST")
    text = w.monitor().morning_text("2026-12-29")
    assert "NOT READY" in text and "Kill switch: ON" in text and "Flatten is in progress." in text


def test_decision_is_refreshed_only_when_old_and_only_in_the_window(monkeypatch):
    monkeypatch.setenv("APEX_SESSION_REPORTS", "false")
    w = World(); m = w.monitor(); w.now = at("09:00"); m.tick(); assert w.refreshed == 0
    w.now = at("09:40"); w.age = 10; m.tick(); assert w.refreshed == 0
    w.age = 50; m.tick(); assert w.refreshed == 1
    w.age = None; m.tick(); assert w.refreshed == 2
    w.now = at("12:30"); m.tick(); assert w.refreshed == 2 and w.sent == []


def test_the_watcher_starts_once_per_process(monkeypatch):
    started = []
    monkeypatch.setattr(session_monitor, "_PID", None)
    monkeypatch.setattr(session_monitor, "_MONITOR", object())
    monkeypatch.setattr(session_monitor.threading, "Thread",
                        lambda **kw: type("T", (), {"start": lambda self: started.append(kw["target"])})())
    assert session_monitor.ensure_monitor() is True and session_monitor.ensure_monitor() is False
    assert started == [session_monitor._run]


_WIRING = """
import time, wsgi, app
from engine.execution import session_monitor as sm
from tests.test_decision_and_session_monitor import at, sample
m, calls = sm._MONITOR, []
assert m._send is app.send_telegram
app._schedule_ios_refresh = calls.append
m._clock = lambda: at("09:27")
view = next(app.app.view_functions[r.endpoint] for r in app.app.url_map.iter_rules() if r.rule == "/api/trade/spx/order-safety")
def shown():
    with app.app.test_request_context("/api/trade/spx/order-safety"):
        return view().get_json()["data"]["decision"]
app.STATE["last_result"] = {}
assert shown()["warming"] is True and shown()["trade"] is None
m.tick(); assert calls == ["SPX"], calls
app.STATE["last_result"] = {**sample(), "composed_at_epoch": time.time()}
m.tick(); assert calls == ["SPX"], calls
assert shown()["trade"] == "CALL", shown()
app.STATE["last_result"] = {**sample(), "decision_state": "NO_TRADE", "composed_at_epoch": time.time()}
assert shown()["trade"] is None and "trade engine no trade" in shown()["why_not"], shown()
app.STATE["last_result"] = {**sample(), "composed_at_epoch": time.time() - 900}
assert shown()["trade"] is None and shown()["why_not"], shown()
print("WIRED")
"""


def test_the_real_app_connects_the_monitor(tmp_path):
    import os, subprocess, sys
    root = pathlib.Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root), "APEX_PERSISTENT_DIR": str(tmp_path), "APEX_SESSION_REPORTS": "false",
           "APEX_EXECUTION_SAFETY_DB": str(tmp_path / "s.db"), "APEX_PAPER_TRADING": "true", "RUN_SCANNER_ON_IMPORT": "false",
           "APEX_SCANNER_MANAGED_EXTERNALLY": "true"}
    done = subprocess.run([sys.executable, "-c", _WIRING], cwd=root, env=env, capture_output=True, text=True, timeout=120)
    assert "WIRED" in done.stdout, done.stderr[-1500:]


# ── the rest ──────────────────────────────────────────────────────────────
def test_recommendations_stay_inside_the_risk_limit():
    from engine.options.options_data_bus import OptionsDataBus
    row = lambda strike, ask: {"strike": strike, "side": "CALL", "bid": ask - .1, "ask": ask, "spread_pct": 1.0,
                               "volume": 500, "quote_age_seconds": 1}
    rows = [row(7390, 14.4), row(7395, 11.8), row(7400, 10.0), row(7405, 5.0)]
    picks = OptionsDataBus().recommend_contracts(rows, spot=7390, max_premium=10.0)
    assert [p["strike"] for p in picks] == [7400, 7405]


def test_a_delayed_futures_feed_is_not_downloaded_every_minute(tmp_path):
    from engine.tick_momentum_feed import poll_futures_trades
    from engine.tick_momentum_store import TickMomentumStore
    store, limits, lag = TickMomentumStore(str(tmp_path / "t.db")), [], [600]
    def get(url, params=None, timeout=None):
        limits.append(params["limit"])
        ns = int((dt.datetime.now(dt.timezone.utc).timestamp() - lag[0]) * 1e9)
        return {"results": [{"price": 7400, "size": 1, "timestamp": ns, "sequence_number": len(limits)}]}
    poll = lambda: poll_futures_trades(get, base_url="https://x.test", api_key="k", ticker="ESH7", store=store)
    assert poll()["status"] == "STALE_TRANSACTION_FEED"
    assert poll()["skipped"] == "DELAYED_FEED_BACKOFF" and len(limits) == 1
    state = store.load_state("ES")
    state["feed"]["last_success_at"] = "2026-01-01T00:00:00+00:00"; store.save(state, [])
    lag[0] = 1
    assert poll()["status"] == "OBSERVING" and limits[-1] == 1
    poll(); assert limits[-1] > 1
