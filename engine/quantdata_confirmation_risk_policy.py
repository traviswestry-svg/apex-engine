"""APEX 69.10.48 QuantData confirmation and canonical risk-policy closure.

This module is deliberately pure and fail-closed.  It confirms (or rejects)
an already-existing SPX thesis; it never originates direction, submits an
order, changes a broker, or promotes research into production authority.
"""
from __future__ import annotations

import datetime as dt
import os
from typing import Any, Dict, Iterable, Mapping, Optional
from zoneinfo import ZoneInfo

VERSION = "69.10.48"
SCHEMA_VERSION = "apex.quantdata_confirmation_risk_policy.v1"
EASTERN = ZoneInfo("America/New_York")


def _f(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _i(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _envf(name: str, default: float) -> float:
    return _f(os.getenv(name), default)


def _envi(name: str, default: int) -> int:
    return _i(os.getenv(name), default)


def canonical_policy() -> Dict[str, Any]:
    """One bounded policy contract shared by confirmation and execution guard."""
    return {
        "version": VERSION,
        "entry_window_start_et": os.getenv("TRADE_ENTRY_START_ET", "09:35"),
        "entry_window_end_et": os.getenv("TRADE_NO_NEW_AFTER_ET", "11:30"),
        "entry_window_end_exclusive": True,
        "max_risk_per_trade": _envf("TRADE_MAX_RISK_PER_TRADE", 2000.0),
        "max_daily_loss": _envf("TRADE_MAX_DAILY_LOSS", 1000.0),
        "max_trades_per_day": _envi("TRADE_MAX_TRADES_PER_DAY", 3),
        "cooldown_seconds": _envi("TRADE_COOLDOWN_SEC", 900),
        "max_hold_seconds": _envi("TRADE_MAX_HOLD_SEC", 300),
        "poll_interval_seconds": _envi("QUANTDATA_POLL_INTERVAL_SEC", 30),
        "min_cluster_prints": _envi("QUANTDATA_MIN_CLUSTER_PRINTS", 3),
        "min_distinct_strikes": _envi("QUANTDATA_MIN_DISTINCT_STRIKES", 2),
        "max_cluster_duration_seconds": _envi("QUANTDATA_MAX_CLUSTER_DURATION_SEC", 300),
        "max_strike_span_points": _envf("QUANTDATA_MAX_STRIKE_SPAN_POINTS", 20.0),
        "max_evidence_age_seconds": _envi("QUANTDATA_MAX_EVIDENCE_AGE_SEC", 90),
    }


def _direction(value: Any) -> Optional[str]:
    s = str(value or "").strip().upper()
    if s in {"BULLISH", "BULL", "BUY", "CALL", "LONG", "UP"}:
        return "BULLISH"
    if s in {"BEARISH", "BEAR", "SELL", "PUT", "SHORT", "DOWN"}:
        return "BEARISH"
    return None


def _when(value: Any) -> Optional[dt.datetime]:
    if isinstance(value, dt.datetime):
        result = value
    elif value:
        try:
            result = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return result.replace(tzinfo=dt.timezone.utc) if result.tzinfo is None else result


def _fresh(record: Mapping[str, Any], now: dt.datetime, maximum: int) -> bool:
    explicit = record.get("fresh")
    if explicit is False or str(record.get("status", "")).upper() in {"STALE", "UNAVAILABLE", "ERROR", "UNKNOWN"}:
        return False
    stamp = next((record.get(k) for k in ("observed_at", "timestamp", "as_of", "received_at") if record.get(k)), None)
    parsed = _when(stamp)
    if parsed is None:
        return explicit is True
    return -5 <= (now.astimezone(dt.timezone.utc) - parsed.astimezone(dt.timezone.utc)).total_seconds() <= maximum


def _gate(name: str, passed: bool, reason: str, evidence: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {"name": name, "passed": bool(passed), "reason": reason, "evidence": evidence or {}}


def _cluster_evidence(clusters: Iterable[Mapping[str, Any]], direction: str, policy: Mapping[str, Any]) -> Dict[str, Any]:
    best: Dict[str, Any] = {}
    for cluster in clusters or ():
        if _direction(cluster.get("direction") or cluster.get("directional_interpretation") or cluster.get("bias")) != direction:
            continue
        strikes = cluster.get("strikes") or []
        if not strikes:
            lo, hi = cluster.get("strike_min"), cluster.get("strike_max")
            strikes = [v for v in (lo, hi) if v is not None]
        distinct = len({_f(v) for v in strikes})
        prints = _i(cluster.get("number_of_prints", cluster.get("print_count", cluster.get("count", 0))))
        span = _f(cluster.get("strike_span", cluster.get("strike_range", 0)))
        if not span and strikes:
            span = max(map(_f, strikes)) - min(map(_f, strikes))
        duration = _f(cluster.get("duration_seconds", cluster.get("cluster_duration_seconds", 0)))
        confirmation = ((cluster.get("post_cluster_confirmation") or {}).get("confirmation") or cluster.get("confirmation") or {})
        persistence = confirmation.get("flow_persistence_2m") is True
        price = confirmation.get("price_response_after_cluster") is True
        es = confirmation.get("es_confirmation") is True
        candidate = {"cluster_id": cluster.get("cluster_id"), "prints": prints,
                     "distinct_strikes": distinct, "strike_span_points": span,
                     "duration_seconds": duration, "flow_persistence_2m": persistence,
                     "price_response_after_cluster": price, "es_confirmation": es}
        if not best or prints > best.get("prints", 0):
            best = candidate
    return best


def evaluate(context: Mapping[str, Any], *, now: Optional[dt.datetime] = None,
             policy: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    policy = dict(policy or canonical_policy())
    now = now or dt.datetime.now(EASTERN)
    now = now.replace(tzinfo=EASTERN) if now.tzinfo is None else now.astimezone(EASTERN)
    direction = _direction(context.get("direction"))
    gates = []

    gates.append(_gate("existing_direction", direction is not None,
                       "An existing canonical SPX direction is required; this closure cannot originate one.",
                       {"direction": direction}))

    start_h, start_m = map(int, str(policy["entry_window_start_et"]).split(":"))
    end_h, end_m = map(int, str(policy["entry_window_end_et"]).split(":"))
    minute = now.hour * 60 + now.minute
    in_window = start_h * 60 + start_m <= minute < end_h * 60 + end_m
    gates.append(_gate("time_of_day", in_window, "Entry window is 09:35–11:30 ET, end exclusive.", {"observed_at_et": now.isoformat()}))

    cluster = _cluster_evidence(context.get("flow_clusters") or [], direction or "", policy)
    flow_ok = bool(cluster and cluster.get("prints", 0) >= policy["min_cluster_prints"] and
                   cluster.get("distinct_strikes", 0) >= policy["min_distinct_strikes"] and
                   cluster.get("strike_span_points", 0) <= policy["max_strike_span_points"] and
                   cluster.get("duration_seconds", 0) <= policy["max_cluster_duration_seconds"] and
                   cluster.get("flow_persistence_2m") is True)
    gates.append(_gate("sweep_persistence", flow_ok,
                       "Requires persistent same-direction flow: at least three prints across at least two strikes.", cluster))
    price_ok = bool(cluster and cluster.get("price_response_after_cluster") is True and cluster.get("es_confirmation") is True)
    gates.append(_gate("spx_es_price_confirmation", price_ok,
                       "SPX response and ES confirmation must occur after the flow cluster.", cluster))

    gamma = context.get("gamma") or {}
    gamma_ok = isinstance(gamma, Mapping) and bool(gamma) and _fresh(gamma, now, policy["max_evidence_age_seconds"])
    gates.append(_gate("gamma_key_levels", gamma_ok, "Fresh QuantData gamma/key-level context is required.", dict(gamma) if isinstance(gamma, Mapping) else {}))

    volatility = context.get("volatility") or {}
    vol_ok = isinstance(volatility, Mapping) and bool(volatility) and _fresh(volatility, now, policy["max_evidence_age_seconds"])
    gates.append(_gate("volatility_filter", vol_ok, "A fresh, known volatility regime is required.", dict(volatility) if isinstance(volatility, Mapping) else {}))

    tv = context.get("tradingview") or {}
    tv_direction = _direction(tv.get("direction") or tv.get("signal") or tv.get("action")) if isinstance(tv, Mapping) else None
    tv_ok = bool(direction and tv_direction == direction and _fresh(tv, now, policy["max_evidence_age_seconds"]))
    gates.append(_gate("tradingview_webhook", tv_ok, "A fresh TradingView webhook must agree with the existing direction.", {"direction": tv_direction}))

    risk = context.get("risk_session") or {}
    proposed = _f(risk.get("proposed_risk"), float("inf"))
    daily_pnl = _f(risk.get("daily_realized_pnl"), 0.0)
    trades = _i(risk.get("trades_today"), 0)
    last_trade = _when(risk.get("last_trade_at"))
    cooldown_ok = last_trade is None or (now.astimezone(dt.timezone.utc) - last_trade.astimezone(dt.timezone.utc)).total_seconds() >= policy["cooldown_seconds"]
    risk_ok = proposed <= policy["max_risk_per_trade"] and daily_pnl > -abs(policy["max_daily_loss"]) and trades < policy["max_trades_per_day"] and cooldown_ok
    gates.append(_gate("risk_policy", risk_ok,
                       "Risk must remain within $2,000/trade, $1,000 daily loss, three trades/day, and 15-minute cooldown.",
                       {"proposed_risk": proposed, "daily_realized_pnl": daily_pnl, "trades_today": trades, "cooldown_clear": cooldown_ok}))

    failed = [g["name"] for g in gates if not g["passed"]]
    return {
        "schema_version": SCHEMA_VERSION, "apex_version": VERSION,
        "state": "CONFIRMED" if not failed else "BLOCKED",
        "all_required_gates_passed": not failed, "direction": direction,
        "gates": gates, "blocking_reasons": failed, "policy": policy,
        "mode": "SHADOW_RESEARCH_ONLY", "production_effect": "NONE",
        "creates_signal": False, "changes_trade_decisions": False,
        "execution_authority": False, "may_send_order": False,
        "broker_mutation": False, "live_order_routing_enabled": False,
        "human_confirmation_required": True,
    }

