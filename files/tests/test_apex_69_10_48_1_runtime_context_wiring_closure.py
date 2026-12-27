import datetime as dt
import json
import math
from zoneinfo import ZoneInfo

from engine.quantdata_confirmation_risk_policy import evaluate
from engine.quantdata_runtime_context import build_runtime_context

ET = ZoneInfo("America/New_York")
NOW = dt.datetime(2026, 12, 23, 10, 0, tzinfo=ET)


def _cluster():
    return {"cluster_id": "cluster-1", "direction": "BULLISH",
            "number_of_prints": 3, "strikes": [6000, 6005], "duration_seconds": 70,
            "post_cluster_confirmation": {"observed_at": NOW.isoformat(), "confirmation": {
                "flow_persistence_2m": True, "price_response_after_cluster": True,
                "es_confirmation": True}}}


def test_runtime_adapter_wires_canonical_sources_and_diagnostics():
    stamp = NOW.astimezone(dt.timezone.utc).isoformat()
    context = build_runtime_context(
        last_result={"canonical_decision": {"direction": "BULLISH"}, "updated_at": stamp,
                     "volatility_regime": {"status": "NORMAL", "observed_at": stamp}},
        assistant_state={"last_signal": {"signal": "CALL", "received_at": stamp,
                         "proposed_risk": 1200, "daily_realized_pnl": -125,
                         "trades_today": 1,
                         "last_trade_at": (NOW - dt.timedelta(minutes=20)).isoformat()}},
        active_position={}, flow_clusters=[_cluster()],
        quantdata_snapshot={"call_wall": 6050, "put_wall": 5950, "zero_gamma": 6000},
        flow_observed_at=stamp, now=NOW,
    )
    assert context["direction"] == "BULLISH"
    assert context["risk_session"]["proposed_risk"] == 1200
    assert context["input_diagnostics"]["direction"]["source"] == "canonical_decision.direction"
    assert context["input_diagnostics"]["gamma"]["source"] == "quantdata_flow_snapshot"
    assert context["input_diagnostics"]["risk_session"]["available"] is False
    assert context["input_diagnostics"]["risk_session"]["reason"] == "BROKER_LEDGER_UNVERIFIED"
    result = evaluate(context, now=NOW)
    assert result["state"] == "BLOCKED"
    assert "risk_policy" in result["blocking_reasons"]
    assert result["execution_authority"] is False


def test_missing_risk_is_null_with_explicit_reason_and_valid_json():
    result = evaluate({"risk_session": {"proposed_risk": math.inf}}, now=NOW)
    risk = next(g for g in result["gates"] if g["name"] == "risk_policy")
    assert risk["evidence"]["proposed_risk"] is None
    assert "PROPOSED_RISK_UNAVAILABLE" in risk["evidence"]["unavailable_reasons"]
    encoded = json.dumps(result, allow_nan=False)
    assert "Infinity" not in encoded and "NaN" not in encoded


def test_after_hours_market_evidence_is_not_evaluated_but_state_is_blocked():
    after = NOW.replace(hour=18)
    result = evaluate({}, now=after)
    market = {g["name"]: g for g in result["gates"]}
    assert result["state"] == "BLOCKED"
    assert market["time_of_day"]["status"] == "FAIL"
    for name in ("existing_direction", "sweep_persistence", "spx_es_price_confirmation",
                 "gamma_key_levels", "volatility_filter", "tradingview_webhook"):
        assert market[name]["status"] == "NOT_EVALUATED"
        assert market[name]["passed"] is None


def test_phase9_risk_is_preferred_over_webhook_fallback():
    stamp = NOW.astimezone(dt.timezone.utc).isoformat()
    context = build_runtime_context(
        last_result={},
        assistant_state={"last_signal": {"proposed_risk": 1900,
                         "daily_realized_pnl": -900, "trades_today": 2,
                         "received_at": stamp}},
        active_position={"phase9_last_readiness": {"created_at": stamp, "risk": {
            "estimated_remaining_max_loss": 700, "daily_realized_pnl": -50,
            "trades_today": 0}}}, now=NOW,
    )
    assert context["risk_session"] == {"proposed_risk": 700.0,
                                        "daily_realized_pnl": -50.0,
                                        "trades_today": 0, "last_trade_at": None, "broker_verified": False}
    sources = context["input_diagnostics"]["risk_session"]["source"]["fields"]
    assert sources["proposed_risk"] == "phase9_risk.estimated_remaining_max_loss"


def test_stale_wired_direction_and_risk_fail_closed():
    context = {
        "direction": "BULLISH", "flow_clusters": [_cluster()],
        "gamma": {"status": "AVAILABLE", "observed_at": NOW.isoformat()},
        "volatility": {"status": "NORMAL", "observed_at": NOW.isoformat()},
        "tradingview": {"signal": "CALL", "observed_at": NOW.isoformat()},
        "risk_session": {"proposed_risk": 500, "daily_realized_pnl": 0,
                         "trades_today": 0},
        "input_diagnostics": {
            "direction": {"available": True, "source": "canonical_decision.direction",
                          "age_seconds": 120},
            "risk_session": {"available": True, "source": {}, "age_seconds": 120},
        },
    }
    result = evaluate(context, now=NOW)
    assert "existing_direction" in result["blocking_reasons"]
    assert "risk_policy" in result["blocking_reasons"]
    risk = next(g for g in result["gates"] if g["name"] == "risk_policy")
    assert "RISK_SESSION_STALE" in risk["evidence"]["unavailable_reasons"]


def test_canonical_strike_range_is_aligned_to_distinct_strikes():
    context = {
        "direction": "BULLISH",
        "flow_clusters": [{**_cluster(), "strikes": [], "strike_range": [7315.0, 7320.0]}],
        "gamma": {"status": "AVAILABLE", "observed_at": NOW.isoformat(),
                  "call_wall": 7400, "put_wall": 7200, "price": 7317},
        "volatility": {"status": "NORMAL", "observed_at": NOW.isoformat()},
        "tradingview": {"signal": "CALL", "observed_at": NOW.isoformat()},
        "risk_session": {"proposed_risk": 500, "daily_realized_pnl": 0,
                         "trades_today": 0},
    }
    result = evaluate(context, now=NOW)
    sweep = next(g for g in result["gates"] if g["name"] == "sweep_persistence")
    assert sweep["evidence"]["distinct_strikes"] == 2
    assert sweep["evidence"]["strike_span_points"] == 5.0
    assert sweep["passed"] is True


def test_gamma_requires_valid_ordered_key_levels_not_just_fresh_payload():
    context = {
        "direction": "BULLISH", "flow_clusters": [_cluster()],
        "gamma": {"status": "AVAILABLE", "observed_at": NOW.isoformat(),
                  "gamma": {"call_wall": 0, "put_wall": 0, "zero_gamma": 0},
                  "price": 7317},
        "volatility": {"status": "NORMAL", "observed_at": NOW.isoformat()},
        "tradingview": {"signal": "CALL", "observed_at": NOW.isoformat()},
        "risk_session": {"proposed_risk": 500, "daily_realized_pnl": 0,
                         "trades_today": 0},
    }
    result = evaluate(context, now=NOW)
    gamma = next(g for g in result["gates"] if g["name"] == "gamma_key_levels")
    assert gamma["passed"] is False
    assert "CALL_PUT_WALLS_UNAVAILABLE_OR_UNORDERED" in gamma["evidence"]["validation_reasons"]


def test_canonical_portfolio_risk_fields_are_aligned_without_zero_inference():
    stamp = NOW.astimezone(dt.timezone.utc).isoformat()
    context = build_runtime_context(
        last_result={"updated_at": stamp,
                     "portfolio_risk_intelligence": {
                         "observed_at": stamp, "realized_pnl_today": -75,
                         "trades_today": 1, "last_trade_at": (NOW-dt.timedelta(minutes=20)).isoformat()},
                     "portfolio_allocation": {"requested_risk_dollars": 850}},
        assistant_state={}, active_position={}, now=NOW,
    )
    assert context["risk_session"] == {
        "proposed_risk": 850.0, "daily_realized_pnl": -75.0,
        "trades_today": 1, "last_trade_at": (NOW-dt.timedelta(minutes=20)).astimezone(dt.timezone.utc).isoformat(), "broker_verified": False,
    }
    assert context["input_diagnostics"]["risk_session"]["available"] is False
    assert context["input_diagnostics"]["risk_session"]["reason"] == "BROKER_LEDGER_UNVERIFIED"
