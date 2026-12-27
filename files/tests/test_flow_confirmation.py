import datetime as dt
from zoneinfo import ZoneInfo

from engine.flow_confirmation import FlowConfirmationTracker, market_snapshot, signed_delta_total

ET = ZoneInfo("America/New_York")


START = dt.datetime(2026, 7, 17, 10, 0, tzinfo=ET)

def _event(eid, delta=0.4, agg="BUY", offset=0):
    return {"event_id": eid, "execution_aggression": agg,
            "observable_facts": {"delta": delta, "contracts": 10, "event_at": (START + dt.timedelta(seconds=offset)).isoformat()}}


def _cluster(*ids):
    return {"cluster_id": "c1", "ticker": "SPX", "option_type": "CALL", "expiration": "2026-07-17",
            "member_event_ids": list(ids or ("e1",)), "end_time": "10:00:00",
            "start_time": "10:00:00", "number_of_prints": 2,
            "directional_interpretation": "BULLISH", "confidence": 80,
            "intent_summary": {"spread_leg_candidate": 2}}


def test_market_snapshot_extracts_instruments():
    s = market_snapshot({"market_state": {"instruments": {"SPX": {"price": 6000}, "ES": {"price": 6010}},
                                                  "liquidity_score": 88}},
                        observed_at=dt.datetime(2026, 7, 17, 10, 0, 0, tzinfo=ET))
    assert s["spx_price"] == 6000 and s["es_price"] == 6010 and s["liquidity_score"] == 88


def test_signed_delta_is_none_when_unmeasurable():
    assert signed_delta_total([{"execution_aggression": "BUY", "observable_facts": {"contracts": 2}}]) is None


def test_tracker_wires_30s_2m_price_es_delta_and_liquidity():
    tr = FlowConfirmationTracker()
    events = {"e1": _event("e1", .4)}
    b = {"observed_at": START.isoformat(), "observed_at_et_seconds": 36000, "spx_price": 6000,
         "es_price": 6010, "liquidity_score": 90}
    first = tr.observe([_cluster()], events, b)[0]
    assert first["flow_authenticity"]["state"].endswith("PENDING_CONFIRMATION")

    # New flow has more positive signed delta at 30 seconds.
    events["e2"] = _event("e2", .5, offset=25)
    tr.observe([_cluster("e1", "e2")], events, dict(b, observed_at=(START+dt.timedelta(seconds=31)).isoformat(), observed_at_et_seconds=36031, spx_price=6001))[0]
    events["e3"] = _event("e3", .6, offset=115)
    final = tr.observe([_cluster("e1", "e2", "e3")], events, dict(b, observed_at=(START+dt.timedelta(seconds=121)).isoformat(), observed_at_et_seconds=36121,
                       spx_price=6002, es_price=6012, liquidity_score=84))[0]
    c = final["post_cluster_confirmation"]["confirmation"]
    assert c == {"flow_persistence_30s": True, "flow_persistence_2m": True,
                 "price_response_after_cluster": True, "es_confirmation": True,
                 "liquidity_response": True}
    assert final["flow_authenticity"]["state"] == "SCHEDULED_FLOW_CONFIRMED_DIRECTIONAL"


def test_missing_delta_and_liquidity_remain_none():
    tr = FlowConfirmationTracker()
    events = {"e1": {"event_id": "e1", "execution_aggression": "BUY",
                     "observable_facts": {"contracts": 10}}}
    b = {"observed_at": "x", "observed_at_et_seconds": 36000, "spx_price": 6000,
         "es_price": None, "liquidity_score": None}
    tr.observe([_cluster()], events, b)
    out = tr.observe([_cluster()], events, dict(b, observed_at_et_seconds=36121, spx_price=6001))[0]
    c = out["post_cluster_confirmation"]["confirmation"]
    assert c["flow_persistence_30s"] is None
    assert c["flow_persistence_2m"] is None
    assert c["es_confirmation"] is None
    assert c["liquidity_response"] is None


def test_unverified_mark_preserves_downstream_schema_without_confirmation():
    result = FlowConfirmationTracker().observe([_cluster()], {}, {"spx_price": 6000, "es_price": 6001})[0]
    metrics = result["post_cluster_confirmation"]
    assert metrics["reason"] == "MARK_EVENT_TIME_UNVERIFIED"
    assert metrics["horizon_2m_observed"] is False
    assert all(v is None for v in metrics["confirmation"].values())
    assert "flow_authenticity" in result and "directional_confidence_adjusted" in result


def test_provider_trade_event_time_survives_normalization():
    from engine.flow_tape import _normalize_row
    from engine.flow_classifier import classify_flow_events
    row = _normalize_row({"ticker": "SPX", "contractType": "CALL", "tradeTime": int(START.timestamp()*1000),
                          "tradeSideCode": "ASK", "strike": 6000, "expiration": "2026-07-17",
                          "price": 5, "size": 10, "id": "event1"})
    assert row["event_at"] == START.astimezone(dt.timezone.utc).isoformat()
    events = classify_flow_events([row])["events"]
    assert events[0]["observable_facts"]["event_at"] == row["event_at"]
    assert _normalize_row({"ticker": "SPX", "contractType": "CALL", "time": "10:00:00"})["event_at"] is None
