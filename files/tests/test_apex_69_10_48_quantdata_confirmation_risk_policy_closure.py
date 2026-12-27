import datetime as dt
import json
from zoneinfo import ZoneInfo

from flask import Flask

from engine.quantdata_confirmation_risk_policy import canonical_policy, evaluate
from engine.quantdata_confirmation_risk_routes import register_quantdata_confirmation_risk_routes
from engine.execution.trade_risk_guard import RiskLimits, validate_entry


ET = ZoneInfo("America/New_York")


def _now():
    return dt.datetime(2026, 12, 22, 10, 0, tzinfo=ET)


def _context(now=None):
    now = now or _now()
    stamp = now.isoformat()
    return {
        "direction": "BULLISH",
        "input_diagnostics": {
            "direction": {"available": True, "observed_at": stamp},
            "risk_session": {"available": True, "observed_at": stamp},
        },
        "flow_clusters": [{
            "cluster_id": "c1", "direction": "BULLISH",
            "number_of_prints": 3, "strikes": [6000, 6005, 6005],
            "duration_seconds": 80,
            "post_cluster_confirmation": {"observed_at": stamp, "confirmation": {
                "flow_persistence_2m": True,
                "price_response_after_cluster": True,
                "es_confirmation": True,
            }},
        }],
        "gamma": {"status": "AVAILABLE", "observed_at": stamp,
                  "call_wall": 6050, "put_wall": 5950},
        "volatility": {"status": "NORMAL", "observed_at": stamp},
        "tradingview": {"signal": "CALL", "observed_at": stamp},
        "risk_session": {"proposed_risk": 500, "daily_realized_pnl": -100,
                         "broker_verified": True, "reserved_exposure": 0, "open_positions": 0,
                         "trades_today": 1,
                         "last_trade_at": (now - dt.timedelta(minutes=20)).isoformat()},
    }


def test_canonical_policy_exact_limits(monkeypatch):
    for key in ("TRADE_ENTRY_START_ET", "TRADE_NO_NEW_AFTER_ET",
                "TRADE_MAX_RISK_PER_TRADE", "TRADE_MAX_DAILY_LOSS",
                "TRADE_MAX_TRADES_PER_DAY", "TRADE_COOLDOWN_SEC",
                "TRADE_MAX_HOLD_SEC"):
        monkeypatch.delenv(key, raising=False)
    policy = canonical_policy()
    assert policy["entry_window_start_et"] == "09:35"
    assert policy["entry_window_end_et"] == "11:30"
    assert policy["entry_window_end_exclusive"] is True
    assert policy["max_risk_per_trade"] == 1500
    assert policy["max_daily_loss"] == 1000
    assert policy["max_trades_per_day"] == 3
    assert policy["cooldown_seconds"] == 900
    assert policy["max_hold_seconds"] == 300


def test_happy_path_confirms_but_has_no_authority():
    result = evaluate(_context(), now=_now())
    assert result["state"] == "CONFIRMED"
    assert result["all_required_gates_passed"] is True
    assert result["creates_signal"] is False
    assert result["execution_authority"] is False
    assert result["may_send_order"] is False
    assert result["broker_mutation"] is False
    assert result["live_order_routing_enabled"] is False
    assert result["human_confirmation_required"] is True


def test_no_direction_cannot_be_created_from_flow():
    context = _context()
    context["direction"] = None
    result = evaluate(context, now=_now())
    assert result["state"] == "BLOCKED"
    assert "existing_direction" in result["blocking_reasons"]


def test_one_large_print_does_not_qualify():
    context = _context()
    context["flow_clusters"][0]["number_of_prints"] = 1
    context["flow_clusters"][0]["premium"] = 5_000_000
    result = evaluate(context, now=_now())
    assert "sweep_persistence" in result["blocking_reasons"]


def test_requires_several_strikes_and_post_flow_price_confirmation():
    context = _context()
    context["flow_clusters"][0]["strikes"] = [6000, 6000, 6000]
    result = evaluate(context, now=_now())
    assert "sweep_persistence" in result["blocking_reasons"]
    context = _context()
    context["flow_clusters"][0]["post_cluster_confirmation"]["confirmation"]["es_confirmation"] = False
    result = evaluate(context, now=_now())
    assert "spx_es_price_confirmation" in result["blocking_reasons"]


def test_stale_gamma_volatility_and_tv_mismatch_fail_closed():
    context = _context()
    old = (_now() - dt.timedelta(minutes=10)).isoformat()
    context["gamma"]["observed_at"] = old
    context["volatility"]["observed_at"] = old
    context["tradingview"]["signal"] = "PUT"
    result = evaluate(context, now=_now())
    assert {"gamma_key_levels", "volatility_filter", "tradingview_webhook"}.issubset(result["blocking_reasons"])


def test_time_window_is_start_inclusive_end_exclusive():
    assert evaluate(_context(dt.datetime(2026, 12, 22, 9, 35, tzinfo=ET)),
                    now=dt.datetime(2026, 12, 22, 9, 35, tzinfo=ET))["all_required_gates_passed"]
    end = dt.datetime(2026, 12, 22, 11, 30, tzinfo=ET)
    result = evaluate(_context(end), now=end)
    assert "time_of_day" in result["blocking_reasons"]
    assert {"existing_direction", "sweep_persistence", "spx_es_price_confirmation",
            "gamma_key_levels", "volatility_filter", "tradingview_webhook"}.issubset(result["not_evaluated"])


def test_all_risk_lockouts_are_enforced():
    for update in ({"proposed_risk": 1500.01}, {"daily_realized_pnl": -1000},
                   {"trades_today": 3},
                   {"last_trade_at": (_now() - dt.timedelta(seconds=899)).isoformat()}):
        context = _context()
        context["risk_session"].update(update)
        assert "risk_policy" in evaluate(context, now=_now())["blocking_reasons"]


def test_route_is_get_only_and_fail_closed_without_context():
    app = Flask(__name__)
    register_quantdata_confirmation_risk_routes(app, context_provider=lambda: {})
    client = app.test_client()
    payload = client.get("/api/quantdata/confirmation-risk-closure").get_json()
    assert payload["ok"] is True
    assert payload["closure"]["state"] == "BLOCKED"
    assert client.post("/api/quantdata/confirmation-risk-closure").status_code == 405


def test_primary_execution_guard_uses_canonical_window_and_limits(monkeypatch):
    for key in ("TRADE_ENTRY_START_ET", "TRADE_MAX_RISK_PER_TRADE",
                "TRADE_MAX_DAILY_LOSS", "TRADE_COOLDOWN_SEC"):
        monkeypatch.delenv(key, raising=False)
    limits = RiskLimits.from_env()
    assert (limits.session_open_et, limits.max_risk_per_trade,
            limits.max_daily_loss, limits.cooldown_seconds) == ("09:35", 1500, 1000, 900)
    decision = validate_entry(
        contract={"symbol": "SPX", "side": "CALL", "expiration": "2026-12-22",
                  "bid": 10, "ask": 10.2, "spread_pct": 2, "quote_age_seconds": 1},
        quantity=1, entry_premium=10, stop_premium=5,
        limits=limits, session_state="MARKET_OPEN",
        now=dt.datetime(2026, 12, 22, 9, 34, tzinfo=ET),
    )
    assert not decision.allow
    assert any("Before the entry window" in reason for reason in decision.reasons)


def test_release_identity_and_capability_registry():
    manifest = json.load(open("config/apex_release_manifest.json", encoding="utf-8"))
    from release_truth import CURRENT_APEX_VERSION
    assert manifest["apex_version"] == manifest["semantic_version"] == manifest["application_version"] == CURRENT_APEX_VERSION
    registry = open("config/apex_capability_registry.yaml", encoding="utf-8").read()
    assert f"apex_version: {CURRENT_APEX_VERSION}" in registry
    assert "quantdata_confirmation_and_risk_policy_closure:" in registry

def test_diagnostic_age_cannot_override_future_or_stale_event():
    ctx = _context()
    ctx["input_diagnostics"]["risk_session"].update(observed_at=(_now()+dt.timedelta(seconds=1)).isoformat(), age_seconds=0)
    ctx["input_diagnostics"]["direction"].update(observed_at=(_now()-dt.timedelta(minutes=5)).isoformat(), age_seconds=0)
    assert {"existing_direction", "risk_policy"}.issubset(evaluate(ctx, now=_now())["blocking_reasons"])
