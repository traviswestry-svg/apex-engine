"""Regression tests for audit steps 5 (durable safety state), 6 (server-side risk)
and 7 (order state, stops, flatten). The broker is faked at the HTTP level."""
import datetime as dt
import time
from dataclasses import replace

import pytest
import requests
from flask import Flask

from engine.brokers import etrade_adapter
from engine.execution import canonical_execution, order_manager, osi, safety_state, trade_risk_guard as guard
from engine.execution import trade_routes as routes
from engine.execution.complex_options import ComplexLeg, ComplexOrderIntent
from engine.trade_director_execution_control import build_control_status, reconcile_position
from engine.trade_director_execution_readiness import build_execution_readiness
from fake_etrade import ET, Clock, FakeETrade

NOW = dt.datetime(2026, 12, 22, 10, 0, tzinfo=ET)
CALL = "SPXW--261222C06900000"
PUT = "SPXW--261222P06850000"


def chain_row(strike, side, bid, ask, age=2.0):
    return {"ticker": f"O:SPXW261222{side[0]}{int(strike * 1000):08d}", "symbol": f"O:SPXW261222{side[0]}{int(strike * 1000):08d}",
            "strike": strike, "side": side, "expiration": "2026-12-22", "bid": bid, "ask": ask, "quote_age_seconds": age,
            "volume": 500, "open_interest": 900}


class Desk:
    """The Flask routes, the real boundary, manager and adapter, and a fake E*TRADE."""

    def __init__(self, monkeypatch, tmp_path):
        self.mp = monkeypatch
        self.clock = Clock(NOW)
        self.broker = FakeETrade(self.clock)
        self.alerts = []
        self.chain = [chain_row(6900, "CALL", 9.9, 10.1), chain_row(6910, "CALL", 5.0, 5.2),
                      chain_row(6920, "CALL", 2.0, 2.1), chain_row(6850, "PUT", 8.0, 8.2),
                      chain_row(6840, "PUT", 4.0, 4.1), chain_row(6950, "CALL", 0, 0)]
        for key, value in {
            "APEX_EXECUTION_SAFETY_DB": str(tmp_path / "safety.db"), "ETRADE_ENABLE_TRADING": "true",
            "APEX_LIVE_ORDER_ROUTING_ENABLED": "true", "ETRADE_REQUIRE_CONFIRMATION": "true",
            "ETRADE_CONSUMER_KEY": "k", "ETRADE_CONSUMER_SECRET": "s", "ETRADE_OAUTH_TOKEN": "t",
            "ETRADE_OAUTH_TOKEN_SECRET": "ts", "ETRADE_ACCOUNT_ID_KEY": "acct", "ETRADE_ENV": "sandbox",
            "TRADE_MAX_RISK_PER_TRADE": "2000", "TRADE_MAX_DAILY_LOSS": "5000", "TRADE_MAX_TRADES_PER_DAY": "3",
            "TRADE_COOLDOWN_SEC": "0", "TRADE_NO_NEW_AFTER_ET": "11:30", "TRADE_ENTRY_START_ET": "09:35",
            "APEX_EXECUTION_GOVERNANCE_ENABLED": "true",
        }.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(requests, "request", self.broker.request)

        def offline(*args, **kwargs):
            raise requests.exceptions.ConnectionError("tests are offline")
        monkeypatch.setattr(requests, "get", offline)
        monkeypatch.setattr(time, "time", self.clock)

        class FixedDateTime(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return dt.datetime.fromtimestamp(self.clock(), tz)
        monkeypatch.setattr(guard.dt, "datetime", FixedDateTime)
        safety_state._UNSAVED_KILL.clear()
        monkeypatch.setattr(order_manager, "_MANAGER", None)   # restored after the test
        self.decision = {"authoritative_contract": True, "actionable": True, "action": "ENTER", "direction": "BULLISH",
                         "thesis": {"state": "ACTIVE"}}
        self.restart()

    def restart(self):
        """A recycled web worker: every in-memory object is new, the disk is not."""
        self.mp.setattr(safety_state, "_STORE", safety_state.SafetyStore())
        self.mp.setattr(canonical_execution, "_BOUNDARY",
                        canonical_execution.CanonicalExecutionBoundary(safety=canonical_execution._order_safety))
        self.mp.setattr(routes, "_ADAPTER", None)
        self.mp.setattr(routes, "_BUS", None)
        app = Flask("desk", template_folder="../templates")
        routes.register_trade_routes(
            app, polygon_chain_fetcher=lambda s, e, side: [r for r in self.chain if r["side"] == side],
            decision_provider=lambda: {**self.decision, "timestamp": self.clock()},
            alert=lambda text: self.alerts.append(text) or True)
        self.orders = order_manager.manager()
        self.orders._clock, self.orders._sleep = self.clock, self.clock.sleep
        self.http = app.test_client()

    def post(self, name, **body):
        return self.http.post(f"/api/trade/spx/{name}", json=body).get_json()

    def ticket(self, key=CALL, qty=1, entry=10.0, stop=7.0, **extra):
        return {"contract": {"osi_key": key}, "quantity": qty, "entry_premium": entry, "stop_premium": stop, **extra}

    def enter(self, **kw):
        preview = self.post("preview-entry", **self.ticket(**kw))
        if not preview["ok"]:
            return preview
        return self.post("place-entry", **self.ticket(**kw), preview_id=preview["data"]["preview_id"], confirmed=True)

    def ticks(self, count=1, seconds=3.0):
        for _ in range(count):
            self.clock.sleep(seconds)
            self.orders.sync()

    def protected(self, key=CALL):
        return self.broker.stop_cover(key) == self.broker.held(key)


@pytest.fixture()
def desk(monkeypatch, tmp_path):
    return Desk(monkeypatch, tmp_path)


def fill_entries(count=99):
    return lambda order: count if order["legs"][0]["action"] == "BUY_OPEN" else 0


def fill_limits(order):
    return 99 if order["priceType"] != "STOP" else 0


# ── the plan's proof for step 7 ───────────────────────────────────────────
def test_proof_timeout_partial_fill_rejected_stop_ends_flat(desk, monkeypatch):
    monkeypatch.setenv("TRADE_MAX_RISK_PER_TRADE", "4000")
    b = desk.broker
    b.fill, b.fail_place = fill_entries(1), "timeout"      # accepted, 1 of 3 filled, reply lost
    b.reject_stops = True
    first = desk.enter(qty=3)
    assert not first["ok"] and first["data"]["outcome"] == "UNKNOWN" and "Do not send it again" in first["errors"][0]
    b.fail_place = None
    again = desk.enter(qty=3)                               # the user retries at once
    assert not again["ok"]
    assert len(b.of(action="BUY_OPEN")) == 1                # exactly one entry at the broker

    b.fill = lambda order: 0
    desk.ticks(2)
    assert b.held(CALL) == 1 and b.stop_cover(CALL) == 0
    assert any("closing SPXW" in a and "refused the stop" in a for a in desk.alerts)
    view = desk.http.get("/api/trade/spx/order-safety?check=1").get_json()["data"]
    assert list(view["forced"].values()) and any("no stop" in x for x in view["entry_blockers"])

    b.fill = fill_limits
    result = desk.post("flatten", confirmed=True)
    assert result["ok"] and result["data"]["status"] == "FLAT"
    assert b.held(CALL) == 0 and not [o for o in b.orders.values() if o["status"] == "OPEN"]
    assert safety_state.kill_switch()["active"] is True
    assert not desk.enter()["ok"]


# ── step 7: unknown outcomes ──────────────────────────────────────────────
@pytest.mark.parametrize("failure", ["timeout", "500", "no_id"])
def test_lost_reply_is_found_at_the_broker_and_protected(desk, failure):
    desk.broker.fill, desk.broker.fail_place = fill_entries(), failure
    assert desk.enter(qty=2)["data"]["outcome"] == "UNKNOWN"
    desk.broker.fail_place = None
    desk.ticks(2)
    assert len(desk.broker.of(action="BUY_OPEN")) == 1
    assert desk.broker.stop_cover(CALL) == 2
    row = safety_state.store().orders("kind='ENTRY'")[0]
    assert (row["status"], row["filled_qty"], row["protection"]) == ("FILLED", 2, "STOP_WORKING")


def test_order_that_never_arrived_unblocks_only_after_repeated_clean_reads(desk):
    desk.broker.fail_place = "lost"
    assert desk.enter()["data"]["outcome"] == "UNKNOWN"
    desk.broker.fail_place = None
    desk.ticks(5)
    assert not desk.enter()["ok"]
    desk.ticks(20)
    assert safety_state.store().orders()[0]["status"] == "NOT_FOUND"
    assert desk.enter()["ok"]


def test_unknown_order_survives_restart_and_still_blocks(desk):
    desk.broker.fail_place = "lost"
    desk.enter()
    desk.broker.fail_place = None
    desk.restart()
    assert any("earlier order is unknown" in e for e in desk.enter()["errors"])


def test_crash_between_ledger_write_and_reply_is_treated_as_unknown(desk):
    desk.enter()
    safety_state.store().update_order(safety_state.store().orders()[0]["client_order_id"], status="SENDING", order_id=None)
    desk.restart()
    assert not desk.enter()["ok"]
    desk.ticks(1)
    assert safety_state.store().orders()[0]["order_id"] in desk.broker.orders


def test_two_matching_orders_stay_blocked_until_user_settles(desk):
    desk.broker.fail_place = "timeout"
    sync, desk.orders.sync = desk.orders.sync, lambda: None
    desk.enter()
    desk.orders.sync = sync
    twin = desk.broker.add("BUY_OPEN", CALL, 1, 10.0, minutes_ago=0)
    desk.broker.fail_place = None
    desk.ticks(40)
    row = safety_state.store().orders()[0]
    assert row["status"] == "UNKNOWN" and any("cannot tell" in a for a in desk.alerts)
    assert not desk.post("settle-order", client_order_id=row["client_order_id"], not_placed=True, confirmed=True)["ok"]
    mine = next(i for i in desk.broker.orders if i != twin)
    assert desk.post("settle-order", client_order_id=row["client_order_id"], order_id=mine, confirmed=True)["ok"]
    assert not safety_state.store().unresolved()


def test_broker_rejection_is_not_unknown(desk):
    desk.broker.reject_all = True
    assert not desk.enter()["ok"]
    assert not safety_state.store().unresolved()


# ── step 7: stops ─────────────────────────────────────────────────────────
def test_stop_is_sent_as_soon_as_the_entry_fills(desk):
    desk.broker.fill = fill_entries()
    assert desk.enter(qty=2, stop=7.03)["ok"]
    stop = desk.broker.of("STOP")[0]                       # no worker pass needed
    assert (stop["stop"], stop["legs"][0]["quantity"], stop["legs"][0]["action"]) == (7.0, 2, "SELL_CLOSE")


def test_partial_fills_are_covered_as_they_arrive(desk, monkeypatch):
    monkeypatch.setenv("TRADE_MAX_RISK_PER_TRADE", "4000")
    desk.broker.fill = fill_entries(1)
    desk.enter(qty=3)
    entry = desk.broker.of(action="BUY_OPEN")[0]["id"]
    for held in (1, 2, 3):
        assert desk.broker.held(CALL) == held and desk.protected()
        if held < 3:
            desk.broker.execute(entry, 1)
            desk.ticks(1)
    desk.ticks(5)
    assert desk.broker.stop_cover(CALL) == 3


@pytest.mark.parametrize("where", ["reject_stop_preview", "reject_stops"])
def test_refused_stop_sells_at_once_without_waiting_for_the_user(desk, where):
    setattr(desk.broker, where, True)
    desk.broker.fill = fill_limits
    desk.enter(qty=2)
    assert desk.broker.held(CALL) == 0            # sold inside the entry request itself
    desk.ticks(2)
    assert len([a for a in desk.alerts if "closing SPXW" in a]) == 1
    assert safety_state.store().open_entries() == []
    assert desk.http.get("/api/trade/spx/order-safety").get_json()["data"]["prepared"] == []


def test_unanswered_stop_is_not_sent_twice(desk):
    b = desk.broker
    b.fill = fill_entries()
    preview = desk.post("preview-entry", **desk.ticket())
    original = b._place

    def lose_stop_reply(body):
        reply = original(body)
        if body["Order"][0]["priceType"] == "STOP":
            raise requests.exceptions.ReadTimeout("x")
        return reply
    b._place = lose_stop_reply
    desk.post("place-entry", **desk.ticket(), preview_id=preview["data"]["preview_id"], confirmed=True)
    b._place = original
    desk.ticks(4)
    assert len(b.of("STOP")) == 1 and desk.protected()


def test_stop_survives_position_report_lag(desk):
    desk.broker.fill, desk.broker.position_lag = fill_entries(), 60.0
    desk.enter()
    desk.ticks(25)
    assert len(desk.broker.of("STOP")) == 1 and desk.protected()


def test_filled_stop_closes_the_trade(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    desk.broker.execute(desk.broker.of("STOP")[0]["id"], price=6.9)
    desk.ticks(2)
    assert safety_state.store().open_entries() == []
    assert any("is closed (stop filled at $6.9)" in a for a in desk.alerts)


def test_orphan_stop_is_cancelled_when_position_closed_outside_apex(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    desk.broker.add("SELL_CLOSE", CALL, 1, 11.0, minutes_ago=0)
    desk.ticks(2)
    assert desk.broker.of("STOP")[0]["status"] == "CANCELLED"
    assert safety_state.store().open_entries() == []


def test_stop_cancelled_by_user_alerts_and_is_not_forced_back(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    desk.broker.of("STOP")[0]["status"] = "CANCELLED"
    desk.ticks(3)
    assert len(desk.broker.of("STOP")) == 1 and any("cancelled outside APEX" in a for a in desk.alerts)
    assert not desk.enter()["ok"]


def test_exit_releases_stop_and_trim_keeps_the_rest_covered(desk):
    desk.broker.fill = fill_entries()
    desk.enter(qty=2)
    result = desk.post("close-position", osi_key=CALL, quantity=1, confirmed=True)
    assert result["ok"] and result["data"]["limit"] == 9.9
    assert desk.broker.stop_cover(CALL) == 1               # while the trim is still working
    desk.broker.execute(result["data"]["order_id"])
    desk.ticks(2)
    assert desk.broker.held(CALL) == 1 and desk.protected()


def test_unfilled_exit_is_withdrawn_and_stop_restored(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    assert desk.post("close-position", osi_key=CALL, confirmed=True)["ok"]
    assert desk.broker.stop_cover(CALL) == 0
    desk.ticks(20)
    assert desk.protected() and desk.broker.held(CALL) == 1


def test_refused_exit_restores_the_stop_immediately(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    original = desk.broker._preview
    desk.broker._preview = lambda body: original(body) if body["Order"][0]["priceType"] == "STOP" else \
        type("R", (), {"status_code": 400, "headers": {"content-type": "application/json"}, "text": "",
                       "json": lambda self: {"Error": {"message": "no"}}})()
    assert not desk.post("close-position", osi_key=CALL, confirmed=True)["ok"]
    assert desk.protected()


def test_exit_sends_nothing_when_stop_cancel_is_not_confirmed(desk):
    desk.broker.fill, desk.broker.cancel_works = fill_entries(), False
    desk.enter()
    result = desk.post("close-position", osi_key=CALL, confirmed=True)
    assert not result["ok"] and len(desk.broker.of("LIMIT", "SELL_CLOSE")) == 0 and desk.protected()


def test_move_stop_and_restore_when_refused(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    change = dict(line="STOP", osi_key=CALL, confirmed=True)
    assert desk.post("place-change", **change, new_price=8.0)["ok"]
    assert [o["stop"] for o in desk.broker.of("STOP") if o["status"] == "OPEN"] == [8.0]
    assert not desk.post("place-change", **change, new_price=6.0)["ok"]        # loosening needs allow_lower
    assert not desk.post("place-change", **change, new_price=10.0)["ok"]       # above the bid
    original = desk.broker._place
    desk.broker._place = lambda body: original(body) if body["Order"][0].get("stopPrice") != 9.0 else \
        type("R", (), {"status_code": 400, "headers": {"content-type": "application/json"}, "text": "",
                       "json": lambda self: {"Error": {"message": "no"}}})()
    moved = desk.post("place-change", **change, new_price=9.0)
    assert not moved["ok"] and "restored" in moved["errors"][0] and desk.protected()


def test_unfilled_entry_is_withdrawn_at_cutoff_and_on_kill_switch(desk):
    desk.enter()
    desk.ticks(1)
    assert desk.broker.of()[0]["status"] == "OPEN"
    safety_state.set_kill_switch(True)
    desk.ticks(1)
    assert desk.broker.of()[0]["status"] == "CANCELLED"


def test_worker_reads_nothing_when_idle(desk):
    assert desk.orders.pending() is False and desk.broker.calls == []


def test_only_one_position_at_a_time(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    desk.decision["direction"] = "BEARISH"
    refused = desk.enter(key=PUT, entry=8.0, stop=5.0)
    assert not refused["ok"] and any("one at a time" in e for e in refused["errors"])
    desk.broker.fill = fill_limits
    desk.post("close-position", osi_key=CALL, confirmed=True)
    desk.ticks(1)
    assert desk.enter(key=PUT, entry=8.0, stop=5.0)["ok"]


def test_late_arrival_is_adopted_and_protected(desk):
    b = desk.broker
    b.fail_place = "lost"
    desk.enter()
    b.fail_place = None
    desk.ticks(30)
    row = safety_state.store().orders()[0]
    assert row["status"] == "NOT_FOUND" and desk.orders.watching()
    oid = b.add("BUY_OPEN", CALL, 1, 10.0, minutes_ago=0)
    b.orders[oid]["placed"] = row["created_epoch"]
    desk.ticks(2)
    assert desk.protected() and b.held(CALL) == 1


# ── step 7: flatten ───────────────────────────────────────────────────────
def test_flatten_covers_manual_positions_shorts_before_longs(desk):
    b = desk.broker
    b.fill = fill_limits
    b.add("BUY_OPEN", CALL, 2, 10.0)
    b.add("SELL_OPEN", "SPXW--261222C06910000", 2, 5.0)
    later = "SPXW--270115C06900000"
    b.add("BUY_OPEN", later, 1, 50.0)
    assert desk.post("flatten", confirmed=True)["ok"]
    assert b.held(CALL) == 0 and b.held("SPXW--261222C06910000") == 0 and b.held(later) == 1
    sent = [b.orders[i]["legs"][0]["action"] for i in b.sent_after]
    assert sent == ["BUY_CLOSE", "SELL_CLOSE"]


def test_flatten_never_reports_flat_early_and_worker_finishes_it(desk):
    b = desk.broker
    b.fill = fill_entries()
    desk.enter(qty=2, entry=9.9)
    result = desk.post("flatten", confirmed=True)          # sells rest unfilled
    assert not result["ok"] and result["data"]["flat"] is False and b.held(CALL) == 2
    b.fill = fill_limits
    desk.restart()
    desk.ticks(6)
    assert b.held(CALL) == 0 and safety_state.store().get("flatten")["active"] is False


def test_flatten_when_broker_is_down_says_so(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    desk.broker.down = True
    result = desk.post("flatten", confirmed=True)
    assert not result["ok"] and result["data"]["flat"] is False and "timeout" in result["errors"][0].lower()


def test_flatten_without_broker_trading_is_not_reported_as_done(desk, monkeypatch):
    monkeypatch.setenv("ETRADE_ENABLE_TRADING", "false")
    desk.restart()
    result = desk.post("flatten", confirmed=True)
    assert not result["ok"] and "Power E*TRADE" in result["errors"][0]


# ── step 5 ────────────────────────────────────────────────────────────────
def test_kill_switch_survives_restarts_blocks_entry_allows_exit(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    safety_state.set_kill_switch(True, "manual")
    for _ in range(3):
        desk.restart()
    refused = desk.enter()
    assert not refused["ok"] and any("Kill switch is on" in e for e in refused["errors"])
    desk.broker.fill = fill_limits
    assert desk.post("close-position", osi_key=CALL, confirmed=True)["ok"] and desk.broker.held(CALL) == 0


@pytest.mark.parametrize("sale,allowed", [(3.0, False), (0.05, False), (9.0, True)])
def test_daily_loss_counts_manual_trades_and_blocks_only_entries(desk, monkeypatch, sale, allowed):
    monkeypatch.setenv("TRADE_MAX_DAILY_LOSS", "1000")
    # bought 1 at 13.00, sold at `sale`; $1,000.00 is the limit
    desk.broker.add("BUY_OPEN", PUT, 1, 13.0, 40)
    desk.broker.add("SELL_CLOSE", PUT, 1, sale, 30)
    desk.restart()
    result = desk.enter(key="SPXW--261222C06920000", entry=2.0, stop=1.5)
    assert result["ok"] is allowed
    if not allowed:
        assert any("Daily loss limit reached" in e for e in result["errors"])
        desk.broker.carried[CALL] = 1
        desk.broker.fill = fill_limits
        assert desk.post("close-position", osi_key=CALL, confirmed=True)["ok"]


def test_trade_count_blocks_the_fourth(desk):
    for _ in range(3):
        desk.broker.add("BUY_OPEN", PUT, 1, 5.0)
        desk.broker.add("SELL_CLOSE", PUT, 1, 5.0, 20)
    assert any("Daily trade limit reached: 3 of 3" in e for e in desk.enter()["errors"])


def test_unreadable_orders_or_unknown_cost_block_entry(desk):
    desk.broker.add("SELL_CLOSE", PUT, 1, 5.0)              # opened before today
    assert any("no opening price" in e for e in desk.enter()["errors"])
    preview = desk.post("preview-entry", **desk.ticket())["data"]["preview_id"]
    desk.broker.down = True
    assert any("could not be read" in e for e in
               desk.post("place-entry", **desk.ticket(), preview_id=preview, confirmed=True)["errors"])


def test_unwritable_safety_file_blocks_entry_but_not_kill_or_exit_path(desk, monkeypatch, tmp_path):
    preview = desk.post("preview-entry", **desk.ticket())["data"]["preview_id"]
    broken = tmp_path / "safety.db"
    for extra in ("-wal", "-shm"):
        (tmp_path / f"safety.db{extra}").unlink(missing_ok=True)
    broken.write_bytes(b"not a database" * 100)
    assert safety_state.kill_switch()["active"] is True
    with pytest.raises(Exception):
        safety_state.store().last_entry_epoch()
    boundary = canonical_execution.get_execution_boundary()
    rec = boundary._previews[str(preview)]
    out = boundary.execute_single_leg(
        adapter=routes._adapter(), preview_id=str(preview), intent=rec.intent, contract=rec.contract, quantity=1,
        entry_premium=10.0, stop_premium=7.0, session_state="MARKET_OPEN", last_order_epoch=None)
    assert not out.ok and not desk.broker.of(action="BUY_OPEN")
    # The exit executor still sends when it cannot journal.
    desk.broker.carried[CALL] = 1
    exit_intent = replace(rec.intent, action="SELL_CLOSE", tag="EXIT", client_order_id="abc123")
    pid = routes._adapter().preview_order(exit_intent).data["preview_id"]
    boundary.register_management_preview(pid, intent=exit_intent, held_quantity=1)
    assert boundary.execute_management_exit(adapter=routes._adapter(), preview_id=pid, intent=exit_intent,
                                            held_quantity=1, confirmed=True).ok


def test_kill_switch_that_cannot_be_saved_still_applies_and_says_so(desk, monkeypatch):
    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(safety_state.SafetyStore, "put", fail)
    assert safety_state.set_kill_switch(True)["persisted"] is False
    assert safety_state.kill_switch()["active"] is True
    safety_state._UNSAVED_KILL.clear()


def test_stale_decision_blocks_entry(desk):
    preview = desk.post("preview-entry", **desk.ticket())["data"]["preview_id"]
    record = canonical_execution.get_execution_boundary()._previews[str(preview)]
    record.governance["generated_at"] = desk.clock() - 200
    out = desk.post("place-entry", **desk.ticket(), preview_id=preview, confirmed=True)
    assert any("CANONICAL_DECISION_STALE" in e for e in out["errors"])


def test_active_position_round_trip_and_expiry(desk):
    pos = {"status": "OPEN", "option_symbol": CALL, "quantity": 2, "phase14_last_orchestration": {"x": 1},
           "phase9_last_readiness": {"preview_id": "a"}}
    assert safety_state.save_position(pos)
    desk.restart()
    loaded = safety_state.load_position("2026-12-22")
    assert loaded["quantity"] == 2 and loaded["phase9_last_readiness"] and "phase14_last_orchestration" not in loaded
    assert safety_state.load_position("2026-12-23") == {}


def test_production_boundary_always_has_the_safety_gate():
    from engine.execution.canonical_execution import _order_safety, get_execution_boundary
    from pathlib import Path
    assert get_execution_boundary()._safety is _order_safety
    built = [p for p in [Path("app.py"), *Path("engine").rglob("*.py")]
             if "CanonicalExecutionBoundary(" in p.read_text(encoding="utf-8")]
    assert [p.name for p in built] == ["canonical_execution.py"]


# ── step 6 ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("change,reason", [
    (dict(qty=50), "exceeds max"), (dict(qty=3), "full premium"), (dict(qty=4, key="SPXW--261222C06920000", entry=2.0, stop=1.5), "Quantity 4 exceeds max"), (dict(entry=21.0, stop=20.0), "full premium"),
    (dict(entry=14.0), "far above the ask"), (dict(key="SPXW--261222C06950000", entry=1.0, stop=0.5), "not a tradable market"),
    (dict(key="SPXW--261222C09999000"), "No live server quote"), (dict(key="SPX"), "not a full option symbol"),
    (dict(key="SPX---261222C06900000"), "No live server quote"), (dict(entry="nan"), "must be numbers"),
])
def test_unsafe_single_orders_are_refused_before_the_broker(desk, change, reason):
    out = desk.post("preview-entry", **desk.ticket(**change))
    assert not out["ok"] and any(reason in e for e in out["errors"]), out["errors"]
    assert desk.broker.calls == []


@pytest.mark.parametrize("bid,ask,age,reason", [
    (0, 0, 1, "not a tradable"), (10.2, 9.9, 1, "crossed"), (8.0, 10.0, 1, "spread"), (9.9, 10.1, 21, "stale"),
    (9.9, 10.1, None, "no age"), (None, 10.1, 1, "bid/ask"),
])
def test_bad_server_quote_refused_even_if_browser_claims_a_good_one(desk, bid, ask, age, reason):
    desk.chain[0] = chain_row(6900, "CALL", bid, ask, age)
    ticket = desk.ticket()
    ticket["contract"].update(bid=9.9, ask=10.1, quote_age_seconds=0, spread_pct=1)
    assert any(reason in e for e in desk.post("preview-entry", **ticket)["errors"])


@pytest.mark.parametrize("change", [dict(qty=2), dict(entry=9.0), dict(stop=1.0), dict(key=PUT, entry=8.0)])
def test_order_changed_after_preview_is_refused(desk, change):
    preview = desk.post("preview-entry", **desk.ticket())["data"]["preview_id"]
    out = desk.post("place-entry", **desk.ticket(**change), preview_id=preview, confirmed=True)
    assert not out["ok"] and any("changed after preview" in e for e in out["errors"])
    assert desk.broker.orders == {}


def leg(action, side, strike, qty=1):
    return {"action": action, "side": side, "strike": strike, "expiration": "2026-12-22", "quantity": qty,
            "osi_key": f"O:SPXW261222{side[0]}{int(strike * 1000):08d}"}


def strategy(legs, effect="NET_DEBIT", limit=5.0, qty=1, max_loss=100, name="CALL_DEBIT_SPREAD"):
    return {"intent": {"symbol": "SPX", "strategy": name, "legs": legs, "quantity": qty, "price_effect": effect,
                       "limit_price": limit}, "economics": {"max_loss": max_loss}}


VERTICAL = [leg("BUY_OPEN", "CALL", 6900), leg("SELL_OPEN", "CALL", 6910)]


def test_valid_vertical_previews_with_server_computed_loss_and_places(desk):
    body = strategy(VERTICAL, max_loss=1)
    out = desk.post("preview-strategy", **body)
    assert out["errors"] == []
    assert out["data"]["economics"]["max_loss"] == 500.0
    placed = desk.post("place-strategy", **body, preview_id=out["data"]["preview_id"], confirmed=True)
    assert placed["ok"], placed["errors"]
    sent = [c for c in desk.broker.calls if c[1].endswith("place.json")][0][2]["PlaceOrderRequest"]
    assert sent["orderType"] == "SPREADS" and len(sent["Order"][0]["Instrument"]) == 2


@pytest.mark.parametrize("body,reason", [
    (strategy([leg("SELL_OPEN", "CALL", 6900), leg("SELL_OPEN", "CALL", 6910)], "NET_CREDIT"), "Uncovered short call"),
    (strategy([leg("SELL_OPEN", "PUT", 6850), leg("BUY_OPEN", "CALL", 6910)], "NET_CREDIT"), "Uncovered short put"),
    (strategy([leg("BUY_OPEN", "CALL", 6900), leg("SELL_OPEN", "CALL", 6910, 3)]), "same quantity"),
    (strategy([leg("BUY_OPEN", "CALL", 6900, 50), leg("SELL_OPEN", "CALL", 6910, 50)], qty=50), "quantity must be"),
    (strategy([leg("BUY_OPEN", "CALL", 6900, 5), leg("SELL_OPEN", "CALL", 6910, 5)], qty=5), "between 1 and 3"),
    (strategy([leg("BUY_OPEN", "CALL", 6900), leg("SELL_OPEN", "CALL", 6950)]), "not a tradable market"),
    (strategy(VERTICAL, limit=9.0), "gives away more"),
    (strategy(VERTICAL, "NET_CREDIT", 12.0), "show no risk"),
    (strategy([leg("BUY_OPEN", "CALL", 6900)]), "exactly 2 or 4"),
])
def test_unsafe_strategies_are_refused_before_the_broker(desk, body, reason):
    out = desk.post("preview-strategy", **body)
    assert not out["ok"] and any(reason in e for e in out["errors"]), out["errors"]
    assert desk.broker.calls == []


def test_strategy_max_loss_iron_condor_and_put_ratio():
    def intent(legs, effect, limit):
        return ComplexOrderIntent("SPX", "X", tuple(ComplexLeg(a, s, k, "2026-12-22", 1) for a, s, k in legs), 1, effect, limit)
    condor = [("BUY_OPEN", "PUT", 6840), ("SELL_OPEN", "PUT", 6850), ("SELL_OPEN", "CALL", 6910), ("BUY_OPEN", "CALL", 6930)]
    assert guard.strategy_max_loss(intent(condor, "NET_CREDIT", 3.0)) == (1700.0, [])
    straddle = [("BUY_OPEN", "PUT", 6850), ("BUY_OPEN", "CALL", 6910)]
    assert guard.strategy_max_loss(intent(straddle, "NET_DEBIT", 4.0)) == (400.0, [])


# ── contract keys, Phase 9 and Phase 10 ───────────────────────────────────
@pytest.mark.parametrize("text", ["O:SPXW261222C06900000", "SPXW  261222C06900000", "SPXW--261222C06900000", "spxw261222c06900000"])
def test_every_osi_spelling_is_one_contract(text):
    assert osi.canonical(text) == CALL and osi.parse(text).strike == 6900


def test_prices_round_to_the_spx_increment():
    assert [osi.round_down(x) for x in (2.97, 3.0, 3.19, 0.04)] == [2.95, 3.0, 3.1, 0.0]
    assert [osi.round_up(x) for x in (2.97, 3.01, 3.1)] == [3.0, 3.1, 3.1]


def test_limits_never_block_a_phase9_exit():
    out = build_execution_readiness(
        {"quantity": 4, "option_entry_price": 30, "option_symbol": CALL, "side": "CALL"}, {"policy_action": "EXIT"}, {}, {},
        {"max_contracts": 3, "max_trade_risk": 2000, "max_daily_loss": 1000, "max_daily_trades": 3},
        {"daily_realized_pnl": -5000, "trades_today": 9})
    assert out["gate"] == "READY_FOR_USER_CONFIRMATION" and out["blockers"] == [] and len(out["warnings"]) >= 3


@pytest.mark.parametrize("state,blocked", [("AWAITING_CONFIRMATION", False), ("RECONCILIATION_REQUIRED", False),
                                           ("REJECTED", False), ("ACCEPTED", True), ("UNKNOWN", True)])
def test_only_an_order_in_flight_holds_up_the_next_exit(monkeypatch, state, blocked):
    monkeypatch.setenv("APEX_TD10_MODE", "SANDBOX")
    readiness = {"preview_id": "p", "gate": "READY_FOR_USER_CONFIRMATION", "order_intent": {"quantity": 1, "symbol": CALL}}
    status = build_control_status(readiness, {"decision": "ACKNOWLEDGE_PREVIEW", "preview_id": "p"}, {"active_order": {"state": state}})
    assert (status["gate"] == "BLOCKED") is blocked


def test_reconcile_does_not_match_while_contracts_are_still_held():
    record = {"intent": {"osi_key": "O:SPXW261222C06900000", "quantity": 2}, "broker_quantity_before": 2}
    held = [{"osi_key": CALL, "quantity": 2, "security_type": "OPTN"}]
    assert reconcile_position(record, held)["matched"] is False
    assert reconcile_position(record, [])["matched"] is True
    assert reconcile_position({**record, "intent": {"osi_key": "6900C", "quantity": 2}}, [])["matched"] is False


# ── adapter reading ───────────────────────────────────────────────────────
@pytest.mark.parametrize("error,outcome", [
    (requests.exceptions.ConnectTimeout("x"), "NOT_SENT"), (requests.exceptions.ReadTimeout("x"), "UNKNOWN"),
    (requests.exceptions.ConnectionError("reset by peer"), "UNKNOWN"),
])
def test_network_errors_say_whether_the_order_may_exist(desk, monkeypatch, error, outcome):
    def boom(*a, **k):
        raise error
    monkeypatch.setattr(requests, "request", boom)
    assert routes._adapter()._request("POST", "/x").outcome == outcome


def test_paused_token_is_renewed_once(desk, monkeypatch):
    seen = []

    def server(method, url, **k):
        seen.append(url)
        ok = "renew" in url or len(seen) > 2
        return type("R", (), {"status_code": 200 if ok else 401, "headers": {}, "text": "x"})()
    monkeypatch.setattr(requests, "request", server)
    assert routes._adapter()._request("GET", "/v1/a").ok and len(seen) == 3


def test_unreadable_lists_are_failures_not_empty_accounts(desk, monkeypatch):
    monkeypatch.setattr(requests, "request", lambda *a, **k: type("R", (), {
        "status_code": 200, "headers": {"content-type": "text/html"}, "text": "<html>maintenance"})())
    adapter = etrade_adapter.ETradeAdapter()
    assert not adapter.get_positions("").ok
    assert not adapter.list_orders(dt.date(2026, 12, 22), dt.date(2026, 12, 22)).ok


# ── through the real application ──────────────────────────────────────────
@pytest.fixture(scope="module")
def web():
    import app as module
    return module


def test_kill_switch_api_accepts_only_booleans(web):
    client = web.app.test_client()
    url = "/api/execution-certification/kill-switch"
    try:
        assert client.post(url, json={"active": True}).status_code == 200
        for bad in ("false", 0, None, "off"):
            assert client.post(url, json={"active": bad}).status_code == 400
        assert safety_state.SafetyStore().get("kill_switch")["active"] is True   # a new process sees it
    finally:
        assert client.post(url, json={"active": False}).get_json()["kill_switch"]["active"] is False


def test_phase10_exit_through_the_real_app(web, desk, monkeypatch):
    """Acknowledge, prepare, confirm: the stop is released, contracts sold, state read back."""
    monkeypatch.setenv("APEX_TD10_MODE", "SANDBOX")
    desk.broker.fill = fill_entries()
    desk.enter(qty=2)
    safety_state.set_kill_switch(True)
    readiness = build_execution_readiness(
        {"quantity": 9, "option_entry_price": 10, "option_symbol": "O:SPXW261222C06900000", "side": "CALL", "ticker": "SPX"},
        {"policy_action": "EXIT"}, {}, {}, {}, {})
    web.ACTIVE_POSITION.clear()
    web.ACTIVE_POSITION.update(status="OPEN", phase9_last_readiness=readiness,
                               phase9_last_decision={"decision": "ACKNOWLEDGE_PREVIEW", "preview_id": readiness["preview_id"]})
    client, base = web.app.test_client(), "/api/position/execution-control"
    try:
        order = client.post(base + "/prepare", json={}).get_json()["order"]
        assert desk.broker.stop_cover(CALL) == 2 and order["broker_preview"]["live_bid"] == 9.9
        desk.broker.fill = fill_limits
        done = client.post(base + "/confirm", json={
            "control_id": order["control_id"], "confirmation_token": order["confirmation_token"],
            "confirmation_text": "CONFIRM ORDER"})
        assert done.status_code == 200 and desk.broker.held(CALL) == 0   # typed 9, broker held 2, sold 2
        desk.clock.sleep(20)
        checked = client.post(base + "/reconcile", json={}).get_json()
        assert checked["order"]["state"] == "FILLED" and checked["reconciliation"]["matched"] is True
    finally:
        web.ACTIVE_POSITION.clear()


def test_monitored_position_is_saved_by_the_web_app(web):
    client = web.app.test_client()
    assert client.post("/api/position", json={
        "ticker": "SPX", "side": "CALL", "entry_price": 6900, "stop": 6890, "target1": 6910, "target2": 6920,
        "quantity": 2, "option_symbol": "SPXW--991222C06900000", "option_entry_price": 5}).get_json()["ok"]
    assert safety_state.SafetyStore().get("active_position")["quantity"] == 2
    client.post("/api/position/clear")
    assert safety_state.SafetyStore().get("active_position") == {}


def test_old_result_is_no_longer_stamped_as_new(web, monkeypatch):
    monkeypatch.setattr("engine.institutional_decision_object.build_canonical_institutional_decision",
                        lambda last, **k: {"timestamp": "2099-01-01T00:00:00+00:00"})
    provider = next(c.cell_contents for f in web.app.view_functions.values() for c in (f.__closure__ or ())
                    if getattr(c.cell_contents, "__name__", "") == "_governance_snapshot")
    old = web.STATE.get("last_result")
    try:
        web.STATE["last_result"] = {"composed_at_epoch": 1000.0}
        seen = provider()
        web.STATE["last_result"] = {"no": "stamp"}
        assert provider()["generated_at"] is None
    finally:
        web.STATE["last_result"] = old
    assert seen["generated_at"] == 1000.0
