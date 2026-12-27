"""Batch 3: daily budget, time exits, forced closes, spreads, same-day rule and clock checks."""
import datetime as dt
import sqlite3
from types import SimpleNamespace as NS

import pytest

from engine.execution import canonical_governance as gov, safety_state, trade_risk_guard as guard
from engine.options.options_data_bus import _age_seconds, normalize_contract
from fake_etrade import ET
from test_audit_steps_5_7 import (  # noqa: F401  (desk is a fixture)
    CALL, NOW, PUT, VERTICAL, chain_row, desk, fill_entries, fill_limits, leg, strategy)

SHORT = "SPXW--261222C06910000"
CHEAP = "SPXW--261222C06920000"


def store():
    return safety_state.store()


# ── daily budget ──────────────────────────────────────────────────────────
def test_a_trade_cannot_risk_more_than_what_is_left_today(desk, monkeypatch):
    monkeypatch.setenv("TRADE_MAX_DAILY_LOSS", "1000")
    desk.broker.add("BUY_OPEN", PUT, 1, 10.0, 40)
    desk.broker.add("SELL_CLOSE", PUT, 1, 1.0, 30)          # -$900
    refused = desk.enter()                                   # $1,000
    assert not refused["ok"] and any("only $100 is left" in e for e in refused["errors"])
    desk.chain.append(chain_row(6930, "CALL", 0.95, 1.0))
    assert desk.enter(key="SPXW--261222C06930000", entry=1.0, stop=0.5)["ok"]    # exactly $100


def test_profits_do_not_enlarge_the_budget_and_one_trade_is_capped_at_the_daily_limit(desk, monkeypatch):
    monkeypatch.setenv("TRADE_MAX_DAILY_LOSS", "1000")
    desk.broker.add("BUY_OPEN", PUT, 1, 1.0, 40)
    desk.broker.add("SELL_CLOSE", PUT, 1, 60.0, 30)         # +$5,900
    assert any("exceeds max $1,000" in e for e in desk.enter(entry=10.1)["errors"])
    assert desk.enter(entry=10.0)["ok"]


def test_spread_risk_counts_against_the_budget(desk, monkeypatch):
    monkeypatch.setenv("TRADE_MAX_DAILY_LOSS", "1000")
    desk.broker.add("BUY_OPEN", PUT, 1, 10.0, 40)
    desk.broker.add("SELL_CLOSE", PUT, 1, 4.0, 30)          # -$600, $400 left
    body = strategy(VERTICAL)                                # can lose $500
    preview = desk.post("preview-strategy", **body)["data"]["preview_id"]
    out = desk.post("place-strategy", **body, preview_id=preview, confirmed=True)
    assert any("only $400 is left" in e for e in out["errors"])


# ── one position ──────────────────────────────────────────────────────────
def test_position_opened_by_hand_counts_but_a_later_expiry_does_not(desk):
    desk.broker.carried["SPXW--270115C06900000"] = 1
    assert desk.enter()["ok"]
    desk.broker.orders.clear()
    desk.restart()


@pytest.mark.parametrize("held", [1, -1])
def test_manual_same_day_position_blocks_entry(desk, held):
    desk.broker.carried[PUT] = held
    assert any("already open" in e for e in desk.enter()["errors"])


def test_unreadable_positions_block_entry(desk):
    original = desk.broker._portfolio
    preview = desk.post("preview-entry", **desk.ticket())["data"]["preview_id"]
    desk.broker._portfolio = lambda: type("R", (), {"status_code": 500, "headers": {}, "text": "x"})()
    out = desk.post("place-entry", **desk.ticket(), preview_id=preview, confirmed=True)
    desk.broker._portfolio = original
    assert any("positions could not be read" in e for e in out["errors"])


# ── time exits ────────────────────────────────────────────────────────────
def test_position_is_closed_five_minutes_after_the_fill(desk):
    desk.broker.fill = fill_limits
    desk.enter(qty=2)
    desk.ticks(49, seconds=6)                                # 4:54
    assert desk.broker.held(CALL) == 2 and desk.protected()
    desk.ticks(4, seconds=6)                                 # 5:18
    assert desk.broker.held(CALL) == 0 and store().open_entries() == []
    assert any("5-minute limit" in a for a in desk.alerts)
    assert not [o for o in desk.broker.orders.values() if o["status"] == "OPEN"]


def test_clock_starts_at_the_first_fill_not_at_the_order(desk, monkeypatch):
    monkeypatch.setenv("TRADE_ENTRY_TTL_SEC", "3600")        # this test is about the hold clock
    desk.enter()
    desk.ticks(40, seconds=6)                                # rests unfilled for 4 minutes
    desk.broker.execute(desk.broker.of(action="BUY_OPEN")[0]["id"])
    desk.broker.fill = fill_limits
    desk.ticks(45, seconds=6)
    assert desk.broker.held(CALL) == 1
    desk.ticks(8, seconds=6)
    assert desk.broker.held(CALL) == 0


def test_time_exit_happens_after_a_restart_and_with_kill_switch_on(desk):
    desk.broker.fill = fill_limits
    desk.enter()
    safety_state.set_kill_switch(True)
    desk.clock.sleep(900)
    desk.restart()
    desk.ticks(3)
    assert desk.broker.held(CALL) == 0


def test_flat_by_1155_even_with_a_longer_hold(desk, monkeypatch):
    monkeypatch.setenv("TRADE_MAX_HOLD_SEC", "36000")
    desk.broker.fill = fill_limits
    desk.enter()
    desk.clock.now = dt.datetime(2026, 12, 22, 11, 54, tzinfo=ET).timestamp()
    desk.ticks(2)
    assert desk.broker.held(CALL) == 1
    desk.ticks(12, seconds=6)
    assert desk.broker.held(CALL) == 0 and any("11:55 ET" in a for a in desk.alerts)


@pytest.mark.parametrize("hold,flat", [("abc", "x"), ("0", "25:99"), ("-5", "")])
def test_unreadable_time_settings_keep_the_default_limits(desk, monkeypatch, hold, flat):
    monkeypatch.setenv("TRADE_MAX_HOLD_SEC", hold)
    monkeypatch.setenv("TRADE_FLAT_BY_ET", flat)
    desk.broker.fill = fill_limits
    desk.enter()
    desk.ticks(45, seconds=6)
    assert desk.broker.held(CALL) == 1
    desk.ticks(8, seconds=6)
    assert desk.broker.held(CALL) == 0


def test_forced_close_reprices_until_filled_and_survives_restart(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    desk.ticks(55, seconds=6)
    limits = [o["limit"] for o in desk.broker.of("LIMIT", "SELL_CLOSE")]
    assert len(limits) >= 2 and limits == sorted(limits, reverse=True) and limits[-1] < limits[0]
    desk.restart()
    desk.broker.fill = fill_limits
    desk.ticks(4, seconds=6)
    assert desk.broker.held(CALL) == 0 and store().open_entries() == []


def test_forced_close_keeps_trying_and_shouts_when_everything_is_refused(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    desk.broker.reject_all = True
    desk.ticks(60, seconds=6)
    assert len([a for a in desk.alerts if "CLOSE IT IN POWER E*TRADE NOW" in a]) == 1
    assert not desk.enter()["ok"]
    desk.broker.reject_all, desk.broker.fill = False, fill_limits
    desk.ticks(4, seconds=6)
    assert desk.broker.held(CALL) == 0


def test_time_exit_replaces_a_closing_order_placed_by_hand(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    for stop in desk.broker.of("STOP"):
        stop["status"] = "CANCELLED"
    oid = desk.broker.add("SELL_CLOSE", CALL, 1, 50.0, minutes_ago=0)
    desk.broker.orders[oid].update(status="OPEN", executed=None)
    desk.broker.orders[oid]["legs"][0].update(filled=0, avg=None)
    desk.ticks(2)
    desk.broker.fill = fill_limits
    desk.ticks(56, seconds=6)
    assert desk.broker.orders[oid]["status"] == "CANCELLED" and desk.broker.held(CALL) == 0


def test_manual_positions_are_left_alone_by_the_time_limit(desk):
    desk.broker.fill = fill_limits
    desk.enter()
    desk.broker.add("BUY_OPEN", CALL, 2, 10.0, minutes_ago=0)
    desk.ticks(60, seconds=6)
    assert desk.broker.held(CALL) == 2


def test_rest_of_a_partly_filled_entry_is_withdrawn_at_the_limit(desk, monkeypatch):
    monkeypatch.setenv("TRADE_MAX_RISK_PER_TRADE", "4000")
    desk.broker.fill = fill_entries(1)
    desk.enter(qty=3)
    desk.broker.fill = fill_limits
    desk.ticks(60, seconds=6)
    assert desk.broker.held(CALL) == 0 and desk.broker.of(action="BUY_OPEN")[0]["status"] == "CANCELLED"


def test_moving_a_stop_to_a_refused_price_and_losing_the_old_one_closes_the_trade(desk):
    desk.broker.fill = fill_entries()
    desk.enter()
    desk.broker.reject_stops, desk.broker.fill = True, fill_limits
    assert not desk.post("place-change", line="STOP", osi_key=CALL, new_price=8.0, confirmed=True)["ok"]
    desk.ticks(2)
    assert desk.broker.held(CALL) == 0


# ── spreads ───────────────────────────────────────────────────────────────
def open_spread(desk, qty=1):
    desk.broker.fill = fill_limits
    legs = [{**x, "quantity": qty} for x in VERTICAL]
    body = strategy(legs, qty=qty)
    preview = desk.post("preview-strategy", **body)
    out = desk.post("place-strategy", **body, preview_id=preview["data"]["preview_id"], confirmed=True)
    assert out["ok"], out["errors"]


def closing_actions(desk):
    return [desk.broker.orders[i]["legs"][0]["action"] for i in desk.broker.sent_after
            if len(desk.broker.orders[i]["legs"]) == 1]


def test_filled_spread_is_tracked_and_closed_on_time_short_leg_first(desk):
    open_spread(desk, 2)
    desk.ticks(2)
    trade = store().open_strategies()[0]
    assert trade["protection"] == "DEFINED_RISK" and [x["filled"] for x in trade["legs"]] == [2, 2]
    assert any("one at a time" in e for e in desk.enter()["errors"])
    desk.ticks(60, seconds=6)
    assert desk.broker.held(CALL) == 0 == desk.broker.held(SHORT)
    assert closing_actions(desk) == ["BUY_CLOSE", "SELL_CLOSE"] and store().open_strategies() == []


def test_unevenly_filled_spread_is_closed_at_once(desk):
    open_spread(desk)
    order = next(o for o in desk.broker.orders.values() if len(o["legs"]) == 2)
    order["legs"][0]["filled"] = 0                          # long leg missing: naked short
    desk.ticks(5)
    assert desk.broker.held(SHORT) == 0 and any("legs of the spread do not match" in a for a in desk.alerts)


def test_selling_one_leg_by_hand_makes_apex_close_the_other(desk):
    open_spread(desk)
    desk.ticks(1)
    desk.broker.add("SELL_CLOSE", CALL, 1, 10.0, minutes_ago=0)
    desk.ticks(5)
    assert desk.broker.held(SHORT) == 0 == desk.broker.held(CALL)


def test_close_button_on_a_spread_closes_every_leg(desk):
    open_spread(desk)
    assert desk.post("close-position", osi_key=CALL, confirmed=True)["data"]["status"] == "CLOSING"
    desk.ticks(4)
    assert desk.broker.held(CALL) == 0 == desk.broker.held(SHORT)
    assert closing_actions(desk)[0] == "BUY_CLOSE"


def test_spread_direction_comes_from_the_legs(desk):
    desk.decision["direction"] = "BEARISH"
    body = strategy(VERTICAL)                                # a bullish call spread
    body["economics"]["direction"] = "BEARISH"               # the request lies about it
    preview = desk.post("preview-strategy", **body)["data"]["preview_id"]
    out = desk.post("place-strategy", **body, preview_id=preview, confirmed=True)
    assert any("DIRECTION_MISMATCH" in e for e in out["errors"])


@pytest.mark.parametrize("legs,expected", [
    ([("BUY_OPEN", "CALL", 6900), ("SELL_OPEN", "CALL", 6910)], "BULLISH"),
    ([("SELL_OPEN", "CALL", 6900), ("BUY_OPEN", "CALL", 6910)], "BEARISH"),
    ([("BUY_OPEN", "PUT", 6900), ("SELL_OPEN", "PUT", 6890)], "BEARISH"),
    ([("SELL_OPEN", "PUT", 6900), ("BUY_OPEN", "PUT", 6890)], "BULLISH"),
    ([("BUY_OPEN", "PUT", 6840), ("SELL_OPEN", "PUT", 6850), ("SELL_OPEN", "CALL", 6910), ("BUY_OPEN", "CALL", 6930)], "NEUTRAL"),
    ([("BUY_OPEN", "PUT", 6900), ("BUY_OPEN", "CALL", 6900)], "NEUTRAL"),
])
def test_strategy_direction(legs, expected):
    assert guard.strategy_direction(NS(legs=[NS(action=a, side=s, strike=k) for a, s, k in legs])) == expected


# ── decision, contract and clock checks ───────────────────────────────────
def test_decision_that_turned_to_no_trade_after_preview_blocks_placement(desk):
    preview = desk.post("preview-entry", **desk.ticket())["data"]["preview_id"]
    desk.decision.update(action="NO_TRADE", actionable=False)
    out = desk.post("place-entry", **desk.ticket(), preview_id=preview, confirmed=True)
    assert not out["ok"] and desk.broker.orders == {}


@pytest.mark.parametrize("ahead,allowed", [(3, True), (60, False), (3600, False)])
def test_future_dated_decision_is_refused(ahead, allowed):
    snap = {"available": True, "authoritative": True, "actionable": True, "action": "ENTER",
            "direction": "BULLISH", "thesis_state": "ACTIVE", "generated_at": NOW.timestamp() + ahead}
    assert gov.evaluate_open_risk(snap, proposed_side="CALL", now_epoch=NOW.timestamp(), max_age_seconds=180).allow is allowed


def test_future_dated_quote_has_no_age():
    at = lambda s: (NOW + dt.timedelta(seconds=s)).isoformat()  # noqa: E731
    assert _age_seconds(at(300), now=NOW) is None
    assert _age_seconds(at(2), now=NOW) == 0 and _age_seconds(at(-9), now=NOW) == 9


def test_quote_time_beats_an_age_worked_out_earlier():
    row = {"symbol": "O:SPXW261222C06900000", "strike": 6900, "type": "call", "expiration": "2026-12-22", "bid": 1,
           "ask": 1.1, "quote_age_seconds": 1, "last_updated": (NOW - dt.timedelta(seconds=90)).timestamp()}
    assert normalize_contract(row, now=NOW).to_dict()["quote_age_seconds"] == pytest.approx(90)


@pytest.mark.parametrize("change,reason", [
    (dict(expiration="2026-12-23", osi_key="SPXW--261223C06900000"), "expiring today"),
    (dict(expiration="2026-12-21", osi_key="SPXW--261221C06900000"), "expired"),
    (dict(osi_key="SPX---261222C06900000"), "Only SPXW"),
    (dict(expiration=None, osi_key=None), "missing or unreadable"),
])
def test_only_todays_spxw_contracts(change, reason):
    contract = {"symbol": "SPX", "side": "CALL", "strike": 6900, "expiration": "2026-12-22", "osi_key": CALL,
                "bid": 1.9, "ask": 2.0, "quote_age_seconds": 1}
    ask = dict(quantity=1, entry_premium=2.0, stop_premium=1.0, session_state="MARKET_OPEN", now=NOW)
    assert guard.validate_entry(contract=contract, **ask).allow
    out = guard.validate_entry(contract={**contract, **change}, **ask)
    assert not out.allow and any(reason in r for r in out.reasons), out.reasons


def test_contract_limit_defaults_to_three(monkeypatch):
    monkeypatch.delenv("TRADE_MAX_CONTRACTS", raising=False)
    assert guard.RiskLimits.from_env().max_contracts == 3 == guard.RiskLimits().max_contracts


@pytest.mark.parametrize("risk,when,ok", [
    ({}, NOW, True), ({"proposed_risk": -5}, NOW, False), ({"proposed_risk": 0}, NOW, False),
    ({"proposed_risk": 950}, NOW, False), ({"trades_today": -1}, NOW, False),
    ({}, dt.datetime(2026, 12, 26, 10, 0, tzinfo=ET), False), ({}, dt.datetime(2026, 12, 25, 10, 0, tzinfo=ET), False),
])
def test_research_risk_gate(risk, when, ok):
    from test_apex_69_10_48_quantdata_confirmation_risk_policy_closure import _context
    from engine.quantdata_confirmation_risk_policy import evaluate
    context = _context(when)
    context["risk_session"].update(risk)
    assert (evaluate(context, now=when)["state"] == "CONFIRMED") is ok


# ── upgrade of the file already on the server ─────────────────────────────
def test_existing_safety_file_is_upgraded_in_place(monkeypatch, tmp_path):
    path = tmp_path / "old.db"
    old = safety_state._SCHEMA
    conn = sqlite3.connect(path)
    conn.executescript(old)
    conn.execute("INSERT INTO safety_kv VALUES('kill_switch','{\"active\": true, \"reason\": \"MANUAL\"}',1)")
    conn.commit()
    assert "filled_epoch" not in [r[1] for r in conn.execute("PRAGMA table_info(execution_orders)")]
    conn.close()
    monkeypatch.setenv("APEX_EXECUTION_SAFETY_DB", str(path))
    for _ in range(2):
        monkeypatch.setattr(safety_state, "_STORE", safety_state.SafetyStore())
        assert safety_state.kill_switch()["active"] is True
        assert store().open_entries() == []
    store().begin_order(client_order_id="a", kind="ENTRY", quantity=1, legs=[])
    store().update_order("a", filled_epoch=5.0, legs=[{"osi": CALL}])
    assert store().order("a")["filled_epoch"] == 5.0
