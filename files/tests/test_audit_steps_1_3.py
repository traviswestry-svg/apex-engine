"""Regression tests for audit steps 1-3: alert routing, flow direction, prices."""
import datetime as dt
import importlib
import sys
from zoneinfo import ZoneInfo

import pytest

ET = ZoneInfo("America/New_York")
SECRET = "unit-test-secret"


@pytest.fixture()
def app_module(monkeypatch, tmp_path):
    for key, value in {
        "RUN_SCANNER_ON_IMPORT": "false", "DISABLE_BACKGROUND_SCANNER": "true",
        "TV_WEBHOOK_SECRET": SECRET, "QUANTDATA_API_KEY": "x", "SEND_TELEGRAM": "false",
        "DB_PATH": str(tmp_path / "t.db"), "SIGNAL_EVAL_DB_PATH": str(tmp_path / "s.db"),
    }.items():
        monkeypatch.setenv(key, value)
    sys.modules.pop("app", None)
    module = importlib.import_module("app")

    def offline(*args, **kwargs):
        raise module.requests.exceptions.ConnectionError("network disabled in tests")
    monkeypatch.setattr(module.requests, "get", offline)
    monkeypatch.setattr(module.requests, "post", offline)
    module._sigeval._READY = False
    module.ACTIVE_POSITION.clear()
    yield module
    sys.modules.pop("app", None)


@pytest.fixture()
def hook(app_module, monkeypatch):
    """Post alerts in an open session with flow approving CALL."""
    sent = []
    flow = {"ticker": "SPX", "approved_side": "CALL", "decision_color": "GREEN",
            "institutional_alignment": 90, "flow_score": 80, "order_flow_score": 80, "stock_price": 6900}
    session = dict(app_module.market_session_context(), is_tradeable_session=True)
    monkeypatch.setattr(app_module, "quantdata_flow_snapshot", lambda t: dict(flow))
    monkeypatch.setattr(app_module, "market_session_context", lambda: dict(session))
    monkeypatch.setattr(app_module, "send_telegram", lambda text: sent.append(text) or True)
    client = app_module.app.test_client()
    # Fixed historical session, independent of CI timezone, weekend and run time.
    clock = [dt.datetime(2026, 12, 22, 10, 0, 10, tzinfo=ET)]
    class ClockDatetime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz) if tz else clock[0].replace(tzinfo=None)
    class ClockModule:
        datetime = ClockDatetime
        def __getattr__(self, name):
            return getattr(dt, name)
    monkeypatch.setattr(app_module, "dt", ClockModule())

    def post(bars_ago=1, **fields):
        body = {"secret": SECRET, "source": "TRADINGVIEW_PINE", "strategy_id": "SPX_TRADE_DIRECTOR_V4_1", "ticker": "SPX",
                "timeframe": "5", "price": 6900, "score": 80, **fields}
        if bars_ago is not None and "bar_time" not in body:
            opened = clock[0].replace(second=0, microsecond=0) - dt.timedelta(minutes=5 * bars_ago)
            body["bar_time"] = opened.isoformat()
        return client.post("/tv_signal", json=body)
    post.sent = sent
    post.app = app_module
    post.clock = clock
    return post


def scored_rows(module):
    return module._sigeval.recent_signals(100)


def test_full_v4_trade_sends_one_enter_alert_even_when_every_message_repeats(hook):
    bar = hook.clock[0].replace(second=0) - dt.timedelta(minutes=5)
    stamp = bar.isoformat()
    actions = ["ENTER_CALL", "ADD", "MOVE_STOP_BREAKEVEN", "TAKE_PROFIT_1", "TAKE_PROFIT_2", "TAKE_PROFIT_3", "EXIT"]
    for action in actions:
        first = hook(action=action, side="CALL", bar_time=stamp)
        again = hook(action=action, side="CALL", bar_time=stamp)
        assert first.status_code == again.status_code == 200
        assert not first.get_json().get("duplicate") and again.get_json()["duplicate"] is True
    assert [m.split("\n")[0] for m in hook.sent] == ["APEX OBSERVATION ONLY — CALL"]
    assert len(scored_rows(hook.app)) == 1


def test_exit_clears_the_live_entry_state(hook):
    hook(action="ENTER_CALL", side="CALL", bars_ago=1)
    assert hook.app.TRADE_ASSISTANT_STATE["last_signal"]["signal"] == "CALL"
    hook.clock[0] += dt.timedelta(minutes=5)
    body = hook(action="EXIT", side="CALL", bars_ago=1).get_json()
    assert body["event"]["cleared_entry_signal"] is True
    assert hook.app.TRADE_ASSISTANT_STATE["last_signal"] is None


@pytest.mark.parametrize("exit_fields,status", [
    ({"action": "EXIT", "side": "PUT", "bars_ago": 1}, 200),
    ({"action": "EXIT", "side": "CALL", "bars_ago": 9}, 409),
    ({"action": "EXIT", "side": "CALL", "bars_ago": None}, 422),
    ({"action": "EXIT", "side": "CALL", "bars_ago": 1, "strategy_id": "SPX_EXECUTION_TRIGGER_V3"}, 200),
])
def test_unrelated_exit_does_not_clear_a_newer_entry(hook, exit_fields, status):
    hook(action="ENTER_CALL", side="CALL", bars_ago=1)
    hook.clock[0] += dt.timedelta(minutes=5)
    assert hook(**exit_fields).status_code == status
    assert hook.app.TRADE_ASSISTANT_STATE["last_signal"] is not None


@pytest.mark.parametrize("fields,error,status", [
    ({"action": "ENTER_CALL", "side": "PUT"}, "ACTION_SIDE_CONFLICT", 422),
    ({"action": "SELL_EVERYTHING", "side": "CALL"}, "UNKNOWN_ACTION", 422),
    ({"action": "ENTER", "side": "LONG"}, "SIDE_MUST_BE_CALL_OR_PUT", 422),
    ({"action": "ENTER_CALL", "side": "CALL", "price": None}, "PRICE_MISSING_OR_INVALID", 422),
    ({"action": "ENTER_CALL", "side": "CALL", "bars_ago": 4}, "STALE_BAR", 409),
    ({"action": "ENTER_CALL", "side": "CALL", "bars_ago": -4}, "BAR_NOT_CLOSED", 422),
    ({"action": "ENTER_CALL", "side": "CALL", "bar_time": "soon"}, "EXPLICIT_BAR_TIME_REQUIRED", 422),
])
def test_bad_entries_are_refused_without_alert_or_score(hook, fields, error, status):
    response = hook(**fields)
    assert (response.status_code, response.get_json()["error"]) == (status, error)
    assert not hook.sent and not scored_rows(hook.app)


def test_legacy_script_without_action_is_refused(hook):
    resp = hook(signal="CALL")
    assert resp.status_code == 422 and resp.get_json()["error"] == "ACTION_REQUIRED"
    assert not hook.sent and not scored_rows(hook.app)


def test_alert_without_bar_time_is_refused(hook):
    resp = hook(action="ENTER_CALL", side="CALL", bars_ago=None)
    assert resp.status_code == 422 and resp.get_json()["error"] == "EXPLICIT_BAR_TIME_REQUIRED"
    assert not hook.sent and not scored_rows(hook.app)


def test_failed_processing_quarantines_resend(hook, monkeypatch):
    good = hook.app.quantdata_flow_snapshot
    stamp = (hook.clock[0].replace(second=0) - dt.timedelta(minutes=5)).isoformat()
    monkeypatch.setattr(hook.app, "quantdata_flow_snapshot", lambda t: 1 / 0)
    assert hook(action="ENTER_CALL", side="CALL", bar_time=stamp).status_code == 500
    monkeypatch.setattr(hook.app, "quantdata_flow_snapshot", good)
    resp = hook(action="ENTER_CALL", side="CALL", bar_time=stamp)
    assert resp.status_code == 409
    assert resp.get_json()["duplicate"] and resp.get_json()["processing_status"] == "FAILED_UNCERTAIN"
    assert not hook.sent


def test_dedupe_survives_a_process_restart(hook):
    from engine import tv_webhook_guard as guard
    now = dt.datetime.now(dt.timezone.utc)
    item = guard.Classification("ENTRY", "ENTER_CALL", "CALL", bar_time=now)
    connect = lambda: hook.app.get_db_connection()
    assert guard.WebhookEventStore(connect).claim("k", item, ticker="SPX", now=now) is True
    assert guard.WebhookEventStore(connect).claim("k", item, ticker="SPX", now=now) is False


def test_dedupe_fails_closed_when_the_database_is_down():
    from engine import tv_webhook_guard as guard

    def broken():
        raise OSError("disk")
    store, now = guard.WebhookEventStore(broken), dt.datetime.now(dt.timezone.utc)
    item = guard.Classification("ENTRY", "ENTER_CALL", "CALL", bar_time=now)
    with pytest.raises(guard.WebhookStoreUnavailable):
        store.claim("k", item, ticker="SPX", now=now)
    with pytest.raises(guard.WebhookStoreUnavailable):
        store.claim("k", item, ticker="SPX", now=now)


@pytest.mark.parametrize("value", ["2026-12-22T10:00:00-05:00", "2026-12-22T15:00:00Z", 1796421600, "1796421600000"])
def test_bar_time_formats(value):
    from engine.tv_webhook_guard import parse_bar_time
    parsed = parse_bar_time(value)
    assert parsed is not None and parsed.utcoffset() == dt.timedelta(0)


def test_naive_bar_time_is_refused_across_dst():
    from engine.tv_webhook_guard import parse_bar_time
    assert parse_bar_time("2026-12-22 10:00:00") is None
    assert parse_bar_time("2026-07-22 10:00:00") is None
    assert parse_bar_time("2026-12-22T10:00:00-05:00").hour == 15
    assert parse_bar_time("2026-07-22T10:00:00-04:00").hour == 14


# ── Step 2 ───────────────────────────────────────────────────────────────────

def now_ms(age=0):
    return int((dt.datetime.now(dt.timezone.utc).timestamp() - age) * 1000)


def provider(monkeypatch, module, *, call=50e6, put=50e6, tape=(("CALL", "ASK"),), age=20, status="MARKET_OPEN",
             refuse_date=False, stamped=True):
    """Fake QuantData using its documented response shapes. Premium: cents."""
    calls = []

    def post(url, payload, headers=None, timeout=None):
        calls.append((url, payload))
        if refuse_date and "sessionDate" in payload:
            return None
        if url.endswith("net-flow"):
            return {"data": {str(now_ms(age)) if stamped else "x": {"callSum": call * 100, "putSum": put * 100, "stockPrice": 6900}}}
        if url.endswith("consolidated"):
            return {"data": [{"premium": 1e6, "contractType": c, "tradeSideCode": s,
                              "tradeConsolidationType": "SWEEP", "tradeTime": now_ms(age)} for c, s in tape] * 30}
        return None
    monkeypatch.setattr(module, "safe_post_json", post)
    monkeypatch.setattr(module, "session_status", lambda: status)
    module.BREAKER.reset()
    return calls


@pytest.mark.parametrize("contract,side,direction", [
    ("CALL", "ASK", 1), ("CALL", "ABOVE_ASK", 1), ("PUT", "BID", 1), ("PUT", "BELOW_BID", 1),
    ("PUT", "ASK", -1), ("PUT", "ABOVE_ASK", -1), ("CALL", "BID", -1), ("CALL", "BELOW_BID", -1),
    ("CALL", "MID_MARKET", 0), ("PUT", "MID_MARKET", 0),
])
def test_order_flow_direction(app_module, monkeypatch, contract, side, direction):
    provider(monkeypatch, app_module, tape=[(contract, side)])
    score = app_module.quantdata_order_flow_layer("SPX")["order_flow_score"]
    assert {1: score >= 65, -1: score <= 35, 0: score == 50}[direction]


def test_flow_scores_are_symmetric_and_neutral_when_balanced(app_module, monkeypatch):
    def net(call, put):
        provider(monkeypatch, app_module, call=call, put=put)
        return app_module.quantdata_flow_layer("SPX")["flow_score"]
    assert net(500e6, 500e6) == 50
    assert net(700e6, 300e6) == pytest.approx(100 - net(300e6, 700e6))
    provider(monkeypatch, app_module, tape=[("CALL", "ASK"), ("PUT", "ASK")])
    assert app_module.quantdata_order_flow_layer("SPX")["order_flow_score"] == 50


@pytest.mark.parametrize("call,put,tape,side", [
    (70e6, 30e6, ("CALL", "ASK"), "CALL"), (30e6, 70e6, ("PUT", "ASK"), "PUT"),
    (30e6, 70e6, ("CALL", "ASK"), "WAIT"), (70e6, 30e6, ("PUT", "ASK"), "WAIT"),
    (50.1e6, 50e6, ("CALL", "ASK"), "NONE"),
])
def test_gate_needs_both_feeds_to_agree(app_module, monkeypatch, call, put, tape, side):
    provider(monkeypatch, app_module, call=call, put=put, tape=[tape])
    assert app_module.quantdata_flow_snapshot("SPX")["approved_side"] == side


def test_mirrored_tapes_give_equal_alignment_and_checklist(app_module, monkeypatch):
    out = {}
    for side, call, put in (("CALL", 75e6, 25e6), ("PUT", 25e6, 75e6)):
        provider(monkeypatch, app_module, call=call, put=put, tape=[(side, "ASK")])
        snap = app_module.quantdata_flow_snapshot("SPX")
        plan = app_module.build_assistant_trade_plan(snap, None, side, "X")
        checks = {c["label"]: c["ok"] for c in plan["checklist"]}
        assert checks["Order flow confirms"] and checks["Flow score <= 30" if side == "PUT" else "Flow score >= 70"]
        out[side] = snap["institutional_alignment"]
    assert out["CALL"] == out["PUT"]


@pytest.mark.parametrize("kwargs", [{"age": 86400}, {"age": 400}, {"stamped": False}])
def test_old_or_undated_flow_blocks_in_rth(app_module, monkeypatch, kwargs):
    provider(monkeypatch, app_module, call=80e6, put=20e6, **kwargs)
    snap = app_module.quantdata_flow_snapshot("SPX")
    assert (snap["decision_color"], snap["approved_side"], snap["flow_data_fresh"]) == ("RED", "NONE", False)
    assert "not current" in snap["decision_reasons"][0]


def test_session_date_is_sent_in_rth_only_and_refusal_falls_back(app_module, monkeypatch):
    today = dt.datetime.now(ET).date().isoformat()
    calls = provider(monkeypatch, app_module)
    app_module.quantdata_flow_layer("SPX")
    assert [p.get("sessionDate") for _, p in calls] == [today]
    calls = provider(monkeypatch, app_module, status="AFTER_HOURS")
    app_module.quantdata_flow_layer("SPX")
    assert "sessionDate" not in calls[0][1]
    calls = provider(monkeypatch, app_module, call=70e6, put=30e6, refuse_date=True)
    assert app_module.quantdata_flow_snapshot("SPX")["approved_side"] == "CALL"


def test_flow_intelligence_confirms_bearish_flow_symmetrically():
    from engine.flow_intelligence import build_flow_intelligence_2 as build

    def run(bias, score, order, call, put):
        snap = {"bias": bias, "flow_score": score, "order_flow_score": order, "call_premium": call, "put_premium": put,
                "net_premium": call - put, "call_ratio_pct": 100 * call / (call + put), "sweep_count": 5}
        return build(flow_snapshot=snap, tape_rows=[], tape_summary={})
    bull, bear = run("BULLISH", 85, 90, 8e7, 2e7), run("BEARISH", 15, 10, 2e7, 8e7)
    assert (bull["flow_intent"], bear["flow_intent"]) == ("BULLISH_ACCUMULATION", "BEARISH_DISTRIBUTION")


# ── Step 3 ───────────────────────────────────────────────────────────────────

def position(module, **over):
    body = {"ticker": "SPX", "side": "CALL", "entry_price": 6900, "stop": 6890, "target1": 6915,
            "target2": 6930, "option_symbol": "x", "option_entry_price": 20, **over}
    return module.app.test_client().post("/api/position", json=body)


def monitor(module, monkeypatch, **flow):
    base = {"ticker": "SPX", "approved_side": "CALL", "decision_color": "GREEN", "institutional_alignment": 90,
            "flow_score": 80, "order_flow_score": 80, "gex_score": 60, "stock_price": 6900, "zero_gamma": 6850}
    monkeypatch.setattr(module, "quantdata_flow_snapshot", lambda t: {**base, **flow})
    return module.monitor_active_position()


@pytest.mark.parametrize("missing", [None, 0, "", "nan"])
def test_missing_price_reports_no_price_never_exit(app_module, monkeypatch, missing):
    assert position(app_module).status_code == 200
    result = monitor(app_module, monkeypatch, stock_price=missing)
    assert result["recommendation"] == "NO_PRICE" and result["current_price"] is None
    monkeypatch.setattr(app_module, "monitor_active_position", lambda: result)
    assert app_module.app.test_client().get("/api/position").status_code == 200


def test_every_position_route_survives_no_price(app_module, monkeypatch):
    client = app_module.app.test_client()
    rules = [r.rule for r in app_module.app.url_map.iter_rules()
             if r.rule.startswith("/api/position") and "GET" in r.methods and not r.arguments]
    assert len(rules) > 15
    before = {rule: client.get(rule).status_code for rule in rules}
    assert position(app_module).status_code == 200
    monitor(app_module, monkeypatch, stock_price=None)
    after = {rule: client.get(rule).status_code for rule in rules}
    assert not {k: v for k, v in after.items() if v >= 500 and before[k] < 500}


@pytest.mark.parametrize("side", ["CALL", "PUT"])
def test_blank_targets_and_stop_are_not_reached(app_module, monkeypatch, side):
    assert position(app_module, side=side, stop=0, target1=0, target2=0).status_code == 200
    result = monitor(app_module, monkeypatch, approved_side=side)
    text = " ".join(result["reasons"])
    assert "reached" not in text and "has hit stop" not in text and "No stop level" in text


@pytest.mark.parametrize("side,price,expected", [
    ("CALL", 6889, "has hit stop"), ("CALL", 6931, "Target 2"), ("PUT", 6911, "has hit stop"), ("PUT", 6869, "Target 2"),
])
def test_real_levels_still_trigger(app_module, monkeypatch, side, price, expected):
    levels = {} if side == "CALL" else {"stop": 6910, "target1": 6885, "target2": 6870}
    assert position(app_module, side=side, **levels).status_code == 200
    result = monitor(app_module, monkeypatch, approved_side=side, stock_price=price)
    assert result["recommendation"] == "EXIT" and expected in " ".join(result["reasons"])


def test_stale_flow_does_not_force_a_trim(app_module, monkeypatch):
    position(app_module)
    result = monitor(app_module, monkeypatch, flow_data_fresh=False, flow_data_status="STALE",
                     approved_side="NONE", institutional_alignment=0)
    text = " ".join(result["reasons"])
    assert "alignment dropped" not in text and "price levels only" in text


@pytest.mark.parametrize("bad", [{"entry_price": 0}, {"stop": 6910}, {"target1": 6890}, {"target2": 6910}, {"stop": -1}])
def test_nonsense_levels_are_rejected(app_module, bad):
    assert position(app_module, **bad).status_code == 400


def test_trade_plan_never_prices_from_gamma_levels(app_module):
    price = app_module.assistant_price_from_signal_or_flow
    levels = {"zero_gamma": 6850, "call_wall": 7000, "put_wall": 6800}
    assert price(levels, None) == 0.0
    assert price({**levels, "stock_price": 6900}, None) == 6900


def test_intraday_request_is_not_truncated(app_module, monkeypatch):
    seen = {}
    monkeypatch.setattr(app_module, "safe_get_json", lambda url, params=None, timeout=None: seen.update(params) or {})
    app_module.get_intraday_bars("SPY", 5, 1)
    assert seen["limit"] == 50000


@pytest.mark.parametrize("ticker,age,kept", [("SPX", 0, True), ("SPX", 300, False), ("SPX", 1200, False), ("SPY", 1200, True), ("SPY", 2400, False)])
def test_stale_bars_are_dropped_in_rth(app_module, monkeypatch, ticker, age, kept):
    clock = dt.datetime(2026, 12, 22, 11, 0, tzinfo=ET)
    if ticker == "SPX":
        start = clock.replace(hour=9, minute=30)
        bars = [{"t": t * 1000, "o": 1, "h": 1, "l": 1, "c": 1}
                for t in range(int(start.timestamp()), int(clock.timestamp()-age), 300)]
    else:
        bars = [{"t": (clock.timestamp() - 300 - age) * 1000, "c": 1}]
    monkeypatch.setattr(app_module, "now_et", lambda: clock)
    monkeypatch.setattr(app_module, "session_status", lambda: "MARKET_OPEN")
    monkeypatch.setattr(app_module, "get_intraday_bars", lambda *a, **k: bars)
    assert app_module.get_live_intraday_bars(ticker, 5, 3) == (bars if kept else [])


def test_vix_is_unavailable_rather_than_vixy(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "safe_get_json",
                        lambda url, **k: {"ticker": {"day": {"c": 45.0}}} if "VIXY" in url else None)
    assert app_module.get_vix_price() is None
