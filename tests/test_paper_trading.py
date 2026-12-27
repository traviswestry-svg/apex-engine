"""Paper broker, 2-minute entry limit, price and gamma age, exact symbols.

The paper tests use the real routes, risk gate, ledger and order manager; only the
option quotes and the clock are supplied."""
import datetime as dt
import threading
import time

import pytest

from engine.brokers.paper_adapter import PaperAdapter, results
from engine.execution import safety_state, trade_routes as routes
from engine.execution.broker_interface import OrderIntent
from engine.gamma_freshness import GammaFreshness
from fake_etrade import ET, Clock
from test_audit_steps_1_3 import app_module                      # noqa: F401
from test_audit_steps_5_7 import CALL, PUT, Desk, chain_row, desk, fill_entries  # noqa: F401


class PaperDesk(Desk):
    def __init__(self, monkeypatch, tmp_path):
        super().__init__(monkeypatch, tmp_path)
        for key, value in {"ETRADE_ENABLE_TRADING": "false", "APEX_LIVE_ORDER_ROUTING_ENABLED": "false",
                           "APEX_PAPER_TRADING": "true", "APEX_PAPER_DB": str(tmp_path / "paper.db"),
                           "APEX_PAPER_COST_PER_CONTRACT": "1.20", "TRADE_MAX_DAILY_LOSS": "1000",
                           "TRADE_MAX_RISK_PER_TRADE": "1000"}.items():
            monkeypatch.setenv(key, value)
        self.quote(8.9, 9.1)                                       # $910: inside the $1,000 daily limit
        self.restart()

    def restart(self):
        self.mp.setattr(routes, "_PAPER", None)
        super().restart()

    def quote(self, bid, ask, strike=6900, side="CALL", age=2.0):
        self.chain = [r for r in self.chain if (r["strike"], r["side"]) != (strike, side)]
        self.chain.append(chain_row(strike, side, bid, ask, age))

    def paper_orders(self):
        return routes._adapter().orders()

    def report(self):
        return self.http.get("/api/trade/spx/paper-results").get_json()["data"]


@pytest.fixture()
def paper(monkeypatch, tmp_path):
    return PaperDesk(monkeypatch, tmp_path)


def fills(desk):
    return [(leg["action"], leg["filled"], leg["avg_price"]) for o in desk.paper_orders() for leg in o["legs"] if leg["filled"]]


# ── the plan's proof: one full trade ──────────────────────────────────────
def test_full_paper_trade_fills_at_the_quote_and_never_reaches_etrade(paper):
    result = paper.enter(entry=9.2, stop=7.0)
    assert result["ok"] and result["mode"] == "paper"
    assert fills(paper) == [("BUY_OPEN", 1, 9.1)]                  # the ask, not the 9.2 limit or the mid
    assert [o["price_type"] for o in paper.paper_orders()] == ["LIMIT", "STOP"]
    paper.quote(12.0, 12.3)
    paper.ticks(105)                                               # past the 5-minute limit
    assert fills(paper)[-1] == ("SELL_CLOSE", 1, 12.0)             # the bid
    data = paper.report()
    trade = data["trades"][0]
    assert trade["pnl"] == pytest.approx((12.0 - 9.1) * 100 - 2.40) and trade["status"] == "CLOSED"
    assert 300 <= trade["held_seconds"] <= 312 and trade["closed_by"] == "EXIT"
    assert data["summary"]["wins"] == 1 and data["summary"]["sessions"] == 1
    assert paper.broker.orders == {} and paper.broker.calls == []
    assert any(a.startswith("PAPER ") for a in paper.alerts)


def test_stop_sells_at_the_bid_that_triggered_it_not_at_the_stop_price(paper):
    paper.enter(entry=9.2, stop=7.0)
    paper.quote(7.05, 7.3)
    paper.ticks(1)
    assert len(fills(paper)) == 1
    paper.quote(6.2, 6.6)                                          # price jumped over the stop
    paper.ticks(2)
    assert fills(paper)[-1] == ("SELL_CLOSE", 1, 6.2)
    trade = paper.report()["trades"][0]
    assert trade["closed_by"] == "STOP" and trade["pnl"] == pytest.approx(-292.4)


def test_limit_below_the_ask_waits_and_fills_only_when_the_ask_arrives(paper):
    paper.enter(entry=9.0)
    paper.ticks(3)
    assert fills(paper) == []
    paper.quote(8.6, 8.8)
    paper.ticks(1)
    assert fills(paper) == [("BUY_OPEN", 1, 8.8)]


@pytest.mark.parametrize("change", [dict(age=25.0), dict(age=None), dict(bid=None), dict(ask=None), dict(bid=9.3)])
def test_no_fill_on_a_stale_one_sided_or_crossed_quote(paper, change):
    paper.enter(entry=9.0)
    paper.quote(**{**dict(bid=8.0, ask=8.2), **change})
    paper.ticks(3)
    assert fills(paper) == []


def test_exit_waits_when_nobody_is_bidding(paper):
    paper.enter(entry=9.2)
    paper.quote(0, 0.05)
    paper.ticks(110)
    assert len(fills(paper)) == 1 and paper.report()["summary"]["closed"] == 0
    paper.quote(0.1, 0.2)
    paper.ticks(10)
    assert fills(paper)[-1] == ("SELL_CLOSE", 1, 0.1)


# ── the same limits as real orders ────────────────────────────────────────
def test_paper_obeys_position_count_daily_loss_and_kill_switch(paper):
    paper.enter(entry=9.2)
    assert any("open position" in e for e in paper.enter(entry=9.2)["errors"])
    paper.quote(1.0, 1.1)
    paper.ticks(3)                                                 # stopped out: about -$812
    paper.quote(8.9, 9.1)
    assert any("left of today's" in e for e in paper.enter(entry=9.2)["errors"])
    safety_state.set_kill_switch(True)
    assert any("Kill switch" in e for e in paper.enter(entry=9.2)["errors"])


def test_paper_obeys_trade_count_governance_quantity_and_hours(paper, monkeypatch):
    monkeypatch.setenv("TRADE_MAX_TRADES_PER_DAY", "1")
    paper.enter(entry=9.2)
    assert paper.post("close-position", osi_key=CALL, confirmed=True)["ok"]
    paper.ticks(2)
    assert any("trade limit" in e for e in paper.enter(entry=9.2)["errors"])
    monkeypatch.setenv("TRADE_MAX_TRADES_PER_DAY", "3")
    assert not paper.enter(entry=9.2, qty=4)["ok"]
    paper.decision["actionable"] = False
    assert not paper.enter(entry=9.2)["ok"]
    paper.decision["actionable"] = True
    paper.clock.now = dt.datetime(2026, 12, 22, 11, 31, tzinfo=ET).timestamp()
    assert not paper.enter(entry=9.2)["ok"]


def test_flatten_and_close_sell_at_the_bid(paper):
    paper.enter(entry=9.2)
    done = paper.post("flatten", confirmed=True)
    assert done["ok"] and fills(paper)[-1] == ("SELL_CLOSE", 1, 8.9)
    assert not [o for o in paper.paper_orders() if o["status"] == "WORKING"]


def test_everything_survives_a_restart(paper):
    paper.enter(entry=9.2)
    paper.clock.sleep(200)
    paper.restart()
    paper.ticks(45)
    assert paper.report()["summary"]["closed"] == 1


def test_spread_opens_and_closes_at_both_quotes(paper):
    legs = [{"action": a, "osi_key": k, "side": "CALL", "strike": s, "expiration": "2026-12-22", "quantity": 1}
            for a, k, s in (("BUY_OPEN", CALL, 6900.0), ("SELL_OPEN", "SPXW--261222C06910000", 6910.0))]
    body = {"intent": {"symbol": "SPX", "strategy": "BULL_CALL_SPREAD", "legs": legs, "quantity": 1,
                       "price_effect": "NET_DEBIT", "limit_price": 4.1}, "ready_for_preview": True,
            "economics": {"direction": "BULLISH"}}
    preview = paper.post("preview-strategy", **body)
    assert preview["ok"], preview["errors"]
    placed = paper.post("place-strategy", **body, preview_id=preview["data"]["preview_id"], confirmed=True)
    assert placed["ok"], placed["errors"]
    assert fills(paper) == [("BUY_OPEN", 1, 9.1), ("SELL_OPEN", 1, 5.0)]
    paper.ticks(115)
    assert sorted(fills(paper)[2:]) == [("BUY_CLOSE", 1, 5.2), ("SELL_CLOSE", 1, 8.9)]
    assert paper.report()["trades"][0]["pnl"] == pytest.approx((-9.1 + 5.0 + 8.9 - 5.2) * 100 - 4.8)


# ── separation from real money ────────────────────────────────────────────
@pytest.mark.parametrize("switch", ["ETRADE_ENABLE_TRADING", "APEX_LIVE_ORDER_ROUTING_ENABLED"])
def test_paper_is_off_while_any_real_switch_is_on(paper, monkeypatch, switch):
    monkeypatch.setenv(switch, "true")
    assert not safety_state.paper_trading_enabled()
    assert routes._adapter().name != "paper" and not paper.enter(entry=9.2)["ok"]


def test_paper_orders_never_enter_the_real_ledger_and_the_kill_switch_is_shared(paper, monkeypatch):
    paper.enter(entry=9.2)
    assert safety_state.store().orders() == [] and len(safety_state.ledger().orders()) == 2
    safety_state.set_kill_switch(True)
    monkeypatch.setenv("APEX_PAPER_TRADING", "false")
    assert safety_state.kill_switch()["active"] and safety_state.ledger().orders() == []


def test_without_paper_mode_entries_stay_refused(paper, monkeypatch):
    monkeypatch.setenv("APEX_PAPER_TRADING", "false")
    reply = paper.http.post("/api/trade/spx/place-entry", json={"confirmed": True})
    assert reply.status_code == 403 and "APEX_PAPER_TRADING" in reply.get_json()["errors"][0]


# ── the paper broker itself ───────────────────────────────────────────────
def broker(monkeypatch, tmp_path, quote):
    clock = Clock(dt.datetime(2026, 12, 22, 10, 0, tzinfo=ET))
    monkeypatch.setenv("APEX_PAPER_DB", str(tmp_path / "p.db"))
    monkeypatch.setattr(time, "time", clock)
    return PaperAdapter(lambda key: dict(quote)), clock


def send(adapter, action, quantity=1, kind="MARKET", cid="", **price):
    intent = OrderIntent("SPX", CALL, "CALL", action, quantity, kind, client_order_id=cid or action + kind, **price)
    preview = adapter.preview_order(intent)
    return adapter.place_order(preview.data.get("preview_id", ""), intent) if preview.ok else preview


def test_cannot_sell_more_than_held_or_twice(monkeypatch, tmp_path):
    adapter, _ = broker(monkeypatch, tmp_path, {"bid": 5, "ask": 5.2, "quote_age_seconds": 1})
    assert send(adapter, "SELL_CLOSE").outcome == "REJECTED"
    send(adapter, "BUY_OPEN", 2)
    assert send(adapter, "SELL_CLOSE", 2, "STOP", stop_price=3.0).ok
    assert send(adapter, "SELL_CLOSE", 1).outcome == "REJECTED"         # the stop holds both


def test_working_orders_expire_after_the_close(monkeypatch, tmp_path):
    quote = {"bid": 5, "ask": 5.2, "quote_age_seconds": 1}
    adapter, clock = broker(monkeypatch, tmp_path, quote)
    send(adapter, "BUY_OPEN", kind="LIMIT", limit_price=4.0)
    clock.now = dt.datetime(2026, 12, 22, 16, 5, tzinfo=ET).timestamp()
    quote["ask"] = 3.0
    adapter.list_orders(dt.date(2026, 12, 22), dt.date(2026, 12, 22))
    assert adapter.orders()[0]["status"] == "EXPIRED"


def test_parallel_looks_fill_an_order_once(monkeypatch, tmp_path):
    quote = {"bid": 5, "ask": 5.2, "quote_age_seconds": 1}
    adapter, clock = broker(monkeypatch, tmp_path, quote)
    send(adapter, "BUY_OPEN", kind="LIMIT", limit_price=4.0)
    quote.update(bid=3.8, ask=3.9)
    clock.sleep(2)
    day = dt.date(2026, 12, 22)
    twins = [PaperAdapter(lambda key: dict(quote)) for _ in range(4)]   # overlapping workers
    threads = [threading.Thread(target=t.list_orders, args=(day, day)) for t in twins]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert adapter.get_positions().data["positions"][0]["quantity"] == 1


def test_results_state_the_win_rate_needed_to_break_even(monkeypatch, tmp_path):
    monkeypatch.setenv("APEX_PAPER_DB", str(tmp_path / "p.db"))
    ledger, orders = safety_state.paper_ledger(), []

    def trade(n, sold):
        ledger.begin_order(client_order_id=f"e{n}", kind="ENTRY", quantity=1, osi=CALL, legs=[{"osi": CALL}])
        ledger.update_order(f"e{n}", status="FILLED", filled_qty=1, avg_price=10.0, order_id=f"{n}1", filled_epoch=1.0)
        ledger.begin_order(client_order_id=f"x{n}", kind="EXIT", quantity=1, osi=CALL, parent_id=f"e{n}", legs=[{"osi": CALL}])
        ledger.update_order(f"x{n}", status="FILLED", filled_qty=1, avg_price=sold, order_id=f"{n}2")
        for i, (action, price) in enumerate((("BUY_OPEN", 10.0), ("SELL_CLOSE", sold)), 1):
            orders.append({"order_id": f"{n}{i}", "executed_epoch": 1.0 + i, "legs": [
                {"osi": CALL, "action": action, "filled": 1, "avg_price": price, "costs": 1.0}]})
    trade(1, 12.02)
    trade(2, 6.02)
    s = results(ledger, orders)["summary"]
    assert (s["average_win"], s["average_loss"], s["win_rate_pct"], s["breakeven_win_rate_pct"]) == (200.0, 400.0, 50.0, 66.7)


# ── fix 1: unfilled entries ───────────────────────────────────────────────
def test_unfilled_entry_is_cancelled_after_two_minutes(desk):
    desk.enter()
    desk.ticks(38)                                                 # 1:54
    entry = desk.broker.of(action="BUY_OPEN")[0]
    assert entry["status"] == "OPEN"
    desk.ticks(4)
    assert entry["status"] != "OPEN" and not desk.orders.pending()


def test_partial_fill_keeps_its_stop_when_the_rest_is_cancelled(desk, monkeypatch):
    monkeypatch.setenv("TRADE_MAX_RISK_PER_TRADE", "4000")
    desk.broker.fill = fill_entries(1)
    desk.enter(qty=3)
    desk.broker.fill = lambda order: 0
    desk.ticks(45)
    assert desk.broker.of(action="BUY_OPEN")[0]["status"] != "OPEN"
    assert desk.broker.held(CALL) == 1 and desk.protected()


@pytest.mark.parametrize("value", ["0", "-5", "abc", "inf", "nan"])
def test_unusable_wait_setting_falls_back_to_two_minutes(monkeypatch, value):
    from engine.execution.order_manager import _entry_ttl_seconds
    monkeypatch.setenv("TRADE_ENTRY_TTL_SEC", value)
    assert _entry_ttl_seconds() == 120.0


# ── fix 3: price and gamma age ────────────────────────────────────────────
@pytest.mark.parametrize("quote,expected", [({"price": 7430.0, "age_seconds": 20}, 7430.0),
                                            ({"price": 7430.0, "age_seconds": 900}, None),
                                            ({"price": 7430.0, "age_seconds": None}, None), ({}, None)])
def test_scanner_records_only_a_current_spx_price(app_module, monkeypatch, quote, expected):
    for name in ("APEX_SCANNER_PROCESS", "RUN_SCANNER_ON_IMPORT"):  # importing the scanner sets these
        monkeypatch.setenv(name, "")
    import scanner_worker
    monkeypatch.setattr(scanner_worker.apex_app, "_SPX_QUOTE", type("Q", (), {"get": lambda self: quote})())
    monkeypatch.setattr(scanner_worker, "_HLCE_PROVIDER_CACHE", {})
    assert scanner_worker._live_spx_snapshot_price() == expected
    if expected is None:
        assert scanner_worker._hlce_snapshot_provider() == {}
        assert scanner_worker._HLCE_RUNTIME["provider_ok"] is False


def test_first_two_minutes_only_may_lack_a_bar(app_module, monkeypatch):
    old = [{"t": dt.datetime(2026, 12, 21, 15, 55, tzinfo=ET).timestamp() * 1000, "c": 1}]
    monkeypatch.setattr(app_module, "session_status", lambda: "MARKET_OPEN")
    monkeypatch.setattr(app_module, "get_intraday_bars", lambda *a, **k: old)
    for minute, kept in ((31, True), (33, False)):
        monkeypatch.setattr(app_module, "now_et", lambda m=minute: dt.datetime(2026, 12, 22, 9, m, tzinfo=ET))
        assert bool(app_module.get_live_intraday_bars("SPX", 5, 3)) is kept


def test_gamma_map_age_and_price_gap():
    clock = Clock(dt.datetime(2026, 12, 22, 10, 0, tzinfo=ET))
    check = GammaFreshness(clock).check
    live = {"price": 7430.0, "age_seconds": 3}
    assert check({"a": 1}, 7431.0, live, market_open=True)["stale_reason"] is None
    clock.sleep(660)
    assert "not changed for 11 minutes" in check({"a": 1}, 7431.0, live, market_open=True)["stale_reason"]
    assert check({"a": 1}, 7431.0, live, market_open=False)["stale_reason"] is None
    assert check({"a": 2}, 7431.0, live, market_open=True)["stale_reason"] is None
    assert "7400.00" in check({"a": 3}, 7400.0, live, market_open=True)["stale_reason"]
    assert check({"a": 4}, 7400.0, {"price": 7430.0, "age_seconds": 900}, market_open=True)["stale_reason"] is None


@pytest.mark.parametrize("spot,walls", [(7430.0, True), (7380.0, False)])
def test_stale_gamma_walls_are_not_used(app_module, monkeypatch, spot, walls):
    strikes = {str(k): {"callExposure": 5.0 if k > 7430 else 1.0, "putExposure": -5.0 if k < 7430 else -1.0} for k in range(7380, 7485, 5)}
    built = {"call_wall": 7450.0, "put_wall": 7400.0, "stock_price": spot, "gex_score": 60, "quality_flags": []}
    monkeypatch.setattr(app_module, "QUANTDATA_API_KEY", "k")
    monkeypatch.setattr(app_module, "GEX_ENABLED", True)
    monkeypatch.setattr(app_module, "BREAKER", type("B", (), {"is_open": lambda s, n: False, "record_success": lambda s, n: None})())
    monkeypatch.setattr(app_module, "safe_post_json", lambda *a, **k: {"spot": spot, "map": strikes})
    monkeypatch.setattr(app_module, "build_gamma_from_quantdata_response", lambda d, t: dict(built))
    monkeypatch.setattr(app_module, "session_status", lambda: "MARKET_OPEN")
    monkeypatch.setattr(app_module, "_SPX_QUOTE", type("Q", (), {"get": lambda s, **k: {"price": 7430.0, "age_seconds": 2}})())
    out = app_module.quantdata_gex_layer("SPX")
    assert (out["call_wall"] is not None) is walls
    assert ("STALE_GEX" in out["quality_flags"]) is not walls


# ── fix 4: exact symbols ──────────────────────────────────────────────────
@pytest.mark.parametrize("raw,expected", [("SPX", "SPX"), ("SP:SPX", "SPX"), ("$SPX", "SPX"), ("I:SPX", "SPX"), ("SPXW", "SPX"),
                                          ("SPXL", "SPXL"), ("AMEX:SPXS", "SPXS"), ("SPXU", "SPXU"), ("SPYU", "SPYU"), ("SPY", "SPY")])
def test_symbols_match_exactly(app_module, raw, expected):
    assert app_module.normalize_signal_ticker(raw) == expected


@pytest.mark.parametrize("ticker,status", [("SPXS", 422), ("AMEX:SPXU", 422), ("SPXL", 422), ("ES1!", 422), ("SPX", None)])
def test_alert_from_another_chart_is_rejected(app_module, monkeypatch, ticker, status):
    monkeypatch.setattr(app_module, "WEBHOOK_SECRET", "s3")
    monkeypatch.setattr(app_module, "_process_tv_entry", lambda payload, t, item: app_module.jsonify({"ok": True, "took": t}))
    now = time.time()
    body = {"secret": "s3", "ticker": ticker, "action": "ENTER_CALL", "signal": "CALL", "timeframe": "1",
            "bar_time": int((now // 60 * 60 - 60) * 1000), "price": 7430, "id": ticker + str(now)}
    reply = app_module.app.test_client().post("/tv_signal", json=body)
    if status:
        assert reply.status_code == status and reply.get_json()["error"] == "unsupported_ticker"
    else:
        assert reply.status_code == 200 and reply.get_json()["took"] == "SPX", reply.get_json()


# ── Trade Director closing control in paper mode ──────────────────────────
def test_trade_director_paper_mode_must_match_the_broker_in_use(app_module, monkeypatch):
    for name in ("ETRADE_ENABLE_TRADING", "APEX_LIVE_ORDER_ROUTING_ENABLED", "APEX_PAPER_TRADING"):
        monkeypatch.delenv(name, raising=False)
    assert "APEX_PAPER_TRADING=true" in app_module._td10_paper_mismatch("PAPER")
    assert app_module._td10_paper_mismatch("SANDBOX") == ""
    monkeypatch.setenv("APEX_PAPER_TRADING", "true")
    assert app_module._td10_paper_mismatch("PAPER") == "" and app_module._td10_paper_mismatch("SANDBOX")
