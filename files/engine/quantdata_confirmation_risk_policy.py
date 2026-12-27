"""APEX 69.10.48.2 live-evidence schema alignment closure.

This module is deliberately pure and fail-closed.  It confirms (or rejects)
an already-existing SPX thesis; it never originates direction, submits an
order, changes a broker, or promotes research into production authority.
"""
from __future__ import annotations
from engine.canonical_market_calendar import rth_open
from engine.execution.safety_policy_691050 import SafetyPolicy

import datetime as dt
import math
import os
from typing import Any, Dict, Iterable, Mapping, Optional
from zoneinfo import ZoneInfo

VERSION = "69.10.50"
SCHEMA_VERSION = "apex.quantdata_confirmation_risk_policy.v3"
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


def _optional_f(value: Any) -> Optional[float]:
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _optional_i(value: Any) -> Optional[int]:
    parsed = _optional_f(value)
    return None if parsed is None or not parsed.is_integer() else int(parsed)


def _json_safe(value: Any) -> Any:
    """Remove non-standard NaN/Infinity values from the public response."""
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _envf(name: str, default: float) -> float:
    return _f(os.getenv(name), default)


def _envi(name: str, default: int) -> int:
    return _i(os.getenv(name), default)


def canonical_policy() -> Dict[str, Any]:
    """One bounded policy contract shared by confirmation and execution guard."""
    try:
        limits = SafetyPolicy.from_env()
    except ValueError:
        limits = None
    return _json_safe({
        "version": VERSION,
        "entry_window_start_et": os.getenv("TRADE_ENTRY_START_ET", "09:35"),
        "entry_window_end_et": os.getenv("TRADE_NO_NEW_AFTER_ET", "11:30"),
        "entry_window_end_exclusive": True,
        "max_risk_per_trade": float(limits.max_trade_debit) if limits else 0.0,
        "max_daily_loss": float(limits.max_daily_loss) if limits else 0.0,
        "max_trades_per_day": limits.max_daily_trades if limits else 0,
        "cooldown_seconds": limits.cooldown_seconds if limits else 86400,
        "max_hold_seconds": limits.max_hold_seconds if limits else 0,
        "poll_interval_seconds": _envi("QUANTDATA_POLL_INTERVAL_SEC", 30),
        "min_cluster_prints": _envi("QUANTDATA_MIN_CLUSTER_PRINTS", 3),
        "min_distinct_strikes": _envi("QUANTDATA_MIN_DISTINCT_STRIKES", 2),
        "max_cluster_duration_seconds": _envi("QUANTDATA_MAX_CLUSTER_DURATION_SEC", 300),
        "max_strike_span_points": _envf("QUANTDATA_MAX_STRIKE_SPAN_POINTS", 20.0),
        "max_evidence_age_seconds": max(0, min(90, _envi("QUANTDATA_MAX_EVIDENCE_AGE_SEC", 90))),
    })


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
    return None if result.tzinfo is None else result


def _fresh(record: Mapping[str, Any], now: dt.datetime, maximum: int) -> bool:
    explicit = record.get("fresh")
    if explicit is False or str(record.get("status", "")).upper() in {"STALE", "UNAVAILABLE", "ERROR", "UNKNOWN"}:
        return False
    stamp = next((record.get(k) for k in ("observed_at", "timestamp", "as_of") if record.get(k)), None)
    parsed = _when(stamp)
    if parsed is None:
        return False
    return 0 <= (now.astimezone(dt.timezone.utc) - parsed.astimezone(dt.timezone.utc)).total_seconds() <= maximum


def _gate(name: str, passed: Optional[bool], reason: str,
          evidence: Optional[Dict[str, Any]] = None, status: Optional[str] = None) -> Dict[str, Any]:
    resolved = status or ("PASS" if passed is True else "FAIL" if passed is False else "NOT_EVALUATED")
    return {"name": name, "status": resolved,
            "passed": True if resolved == "PASS" else False if resolved == "FAIL" else None,
            "reason": reason, "evidence": evidence or {}}


def _cluster_evidence(clusters: Iterable[Mapping[str, Any]], direction: str, policy: Mapping[str, Any], now: dt.datetime) -> Dict[str, Any]:
    best: Dict[str, Any] = {}
    for cluster in clusters or ():
        if _direction(cluster.get("direction") or cluster.get("directional_interpretation") or cluster.get("bias")) != direction:
            continue
        evidence = cluster.get("post_cluster_confirmation") or {}
        if not _fresh(evidence, now, policy["max_evidence_age_seconds"]):
            continue
        strikes = cluster.get("strikes") or []
        # The canonical flow-cluster schema publishes [low, high].  Earlier
        # closure builds only recognized an expanded strikes array or separate
        # min/max keys, producing distinct_strikes=0 for valid live clusters.
        if not strikes and isinstance(cluster.get("strike_range"), (list, tuple)):
            strikes = list(cluster.get("strike_range") or [])[:2]
        if not strikes:
            lo, hi = cluster.get("strike_min"), cluster.get("strike_max")
            strikes = [v for v in (lo, hi) if v is not None]
        numeric_strikes = [v for v in (_optional_f(x) for x in strikes) if v is not None]
        distinct = len(set(numeric_strikes))
        prints = _i(cluster.get("number_of_prints", cluster.get("print_count", cluster.get("count", 0))))
        span = _optional_f(cluster.get("strike_span"))
        if span is None and numeric_strikes:
            span = max(numeric_strikes) - min(numeric_strikes)
        span = span if span is not None else 0.0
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


def _gamma_level_evidence(gamma: Mapping[str, Any]) -> Dict[str, Any]:
    nested = gamma.get("gamma") if isinstance(gamma.get("gamma"), Mapping) else {}
    def number(*values: Any) -> Optional[float]:
        for value in values:
            parsed = _optional_f(value)
            if parsed is not None:
                return parsed
        return None
    call_wall = number(gamma.get("call_wall"), nested.get("call_wall"))
    put_wall = number(gamma.get("put_wall"), nested.get("put_wall"))
    zero_gamma = number(gamma.get("zero_gamma"), nested.get("zero_gamma"))
    spot = number(gamma.get("price"), gamma.get("spot"), gamma.get("stock_price"), nested.get("spot"))
    positive = [v for v in (call_wall, put_wall, zero_gamma) if v is not None and v > 0]
    walls_ordered = call_wall is not None and put_wall is not None and call_wall > put_wall > 0
    spot_bracketed = spot is None or (walls_ordered and put_wall <= spot <= call_wall)
    reasons = []
    if not walls_ordered: reasons.append("CALL_PUT_WALLS_UNAVAILABLE_OR_UNORDERED")
    if not spot_bracketed: reasons.append("SPOT_OUTSIDE_DECLARED_WALLS")
    if zero_gamma is None or zero_gamma <= 0: reasons.append("ZERO_GAMMA_UNAVAILABLE")
    return {"call_wall": call_wall, "put_wall": put_wall,
            "zero_gamma": zero_gamma if zero_gamma and zero_gamma > 0 else None,
            "spot": spot, "valid_distinct_key_levels": len(set(positive)),
            "walls_ordered": walls_ordered, "spot_bracketed": spot_bracketed,
            "validation_reasons": reasons,
            "valid": bool(walls_ordered and spot_bracketed and len(set(positive)) >= 2)}


def evaluate(context: Mapping[str, Any], *, now: Optional[dt.datetime] = None,
             policy: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    policy = dict(policy or canonical_policy())
    now = now or dt.datetime.now(EASTERN)
    now = now.replace(tzinfo=EASTERN) if now.tzinfo is None else now.astimezone(EASTERN)
    direction = _direction(context.get("direction"))
    diagnostics = context.get("input_diagnostics") if isinstance(context.get("input_diagnostics"), Mapping) else {}
    direction_diag = diagnostics.get("direction") if isinstance(diagnostics.get("direction"), Mapping) else {}
    direction_stamp = _when(direction_diag.get("observed_at"))
    direction_age = (now-direction_stamp).total_seconds() if direction_stamp is not None else None
    direction_fresh = (direction_diag.get("available") is True and
                       _fresh(direction_diag, now, policy["max_evidence_age_seconds"]))
    gates = []

    start_h, start_m = map(int, str(policy["entry_window_start_et"]).split(":"))
    end_h, end_m = map(int, str(policy["entry_window_end_et"]).split(":"))
    minute = now.hour * 60 + now.minute
    in_window = rth_open(now) and 9*60+35 <= minute < 11*60+30 and start_h * 60 + start_m <= minute < end_h * 60 + end_m
    gates.append(_gate("time_of_day", in_window,
                       "SPX opens at 09:30 ET; APEX entries begin at 09:35 after a five-minute warm-up and end at 11:30 ET.",
                       {"observed_at_et": now.isoformat(), "spx_market_open_et": "09:30",
                        "entry_warmup_seconds": 300}))

    def market_gate(name: str, passed: bool, reason: str, evidence: Optional[Dict[str, Any]] = None):
        if not in_window:
            return _gate(name, None, "Not evaluated outside the governed entry window.", evidence,
                         status="NOT_EVALUATED")
        return _gate(name, passed, reason, evidence)

    gates.insert(0, market_gate("existing_direction", direction is not None and direction_fresh,
                       "A fresh existing canonical SPX direction is required; this closure cannot originate one.",
                       {"direction": direction, "source": direction_diag.get("source"),
                        "age_seconds": direction_age}))

    cluster = _cluster_evidence(context.get("flow_clusters") or [], direction or "", policy, now)
    flow_ok = bool(cluster and cluster.get("prints", 0) >= policy["min_cluster_prints"] and
                   cluster.get("distinct_strikes", 0) >= policy["min_distinct_strikes"] and
                   cluster.get("strike_span_points", 0) <= policy["max_strike_span_points"] and
                   cluster.get("duration_seconds", 0) <= policy["max_cluster_duration_seconds"] and
                   cluster.get("flow_persistence_2m") is True)
    gates.append(market_gate("sweep_persistence", flow_ok,
                       "Requires persistent same-direction flow: at least three prints across at least two strikes.", cluster))
    price_ok = bool(cluster and cluster.get("price_response_after_cluster") is True and cluster.get("es_confirmation") is True)
    gates.append(market_gate("spx_es_price_confirmation", price_ok,
                       "SPX response and ES confirmation must occur after the flow cluster.", cluster))

    gamma = context.get("gamma") or {}
    gamma_levels = _gamma_level_evidence(gamma) if isinstance(gamma, Mapping) else {"valid": False}
    gamma_ok = (isinstance(gamma, Mapping) and bool(gamma) and
                _fresh(gamma, now, policy["max_evidence_age_seconds"]) and
                gamma_levels.get("valid") is True)
    gates.append(market_gate("gamma_key_levels", gamma_ok,
                       "Fresh, ordered QuantData call/put walls with at least two valid key levels are required.",
                       gamma_levels))

    volatility = context.get("volatility") or {}
    vol_ok = isinstance(volatility, Mapping) and bool(volatility) and _fresh(volatility, now, policy["max_evidence_age_seconds"])
    gates.append(market_gate("volatility_filter", vol_ok, "A fresh, known volatility regime is required.", dict(volatility) if isinstance(volatility, Mapping) else {}))

    tv = context.get("tradingview") or {}
    tv_direction = _direction(tv.get("direction") or tv.get("signal") or tv.get("action")) if isinstance(tv, Mapping) else None
    tv_ok = bool(direction and tv_direction == direction and _fresh(tv, now, policy["max_evidence_age_seconds"]))
    gates.append(market_gate("tradingview_webhook", tv_ok, "A fresh TradingView webhook must agree with the existing direction.", {"direction": tv_direction}))

    risk = context.get("risk_session") or {}
    proposed = _optional_f(risk.get("proposed_risk"))
    daily_pnl = _optional_f(risk.get("daily_realized_pnl"))
    trades = _optional_i(risk.get("trades_today"))
    last_trade = _when(risk.get("last_trade_at"))
    cooldown_ok = (trades == 0 and last_trade is None) or (last_trade is not None and
        (now.astimezone(dt.timezone.utc) - last_trade.astimezone(dt.timezone.utc)).total_seconds() >= policy["cooldown_seconds"])
    unavailable = []
    if proposed is None: unavailable.append("PROPOSED_RISK_UNAVAILABLE")
    if daily_pnl is None: unavailable.append("DAILY_REALIZED_PNL_UNAVAILABLE")
    if trades is None: unavailable.append("TRADES_TODAY_UNAVAILABLE")
    if trades not in (None, 0) and last_trade is None: unavailable.append("LAST_TRADE_AT_UNAVAILABLE")
    risk_diag = diagnostics.get("risk_session") if isinstance(diagnostics.get("risk_session"), Mapping) else {}
    if risk_diag and (risk_diag.get("available") is not True or
                      not _fresh(risk_diag, now, policy["max_evidence_age_seconds"])):
        unavailable.append("RISK_SESSION_STALE")
    if risk.get("broker_verified") is not True or not risk_diag:
        unavailable.append("BROKER_LEDGER_UNVERIFIED")
    try:
        unavailable.extend(SafetyPolicy.from_env().budget(
            proposed=proposed, daily_realized_pnl=daily_pnl,
            reserved_exposure=risk.get("reserved_exposure"), trades_today=risk.get("trades_today"),
            open_positions=risk.get("open_positions")))
    except ValueError:
        unavailable.append("INVALID_POLICY")
    risk_ok = not unavailable and cooldown_ok
    gates.append(market_gate("risk_policy", risk_ok,
                       "Risk must remain within $1,500/trade, $1,000 daily loss, three trades/day, and 15-minute cooldown.",
                       {"proposed_risk": proposed, "daily_realized_pnl": daily_pnl,
                        "trades_today": trades, "last_trade_at": risk.get("last_trade_at"),
                        "cooldown_clear": cooldown_ok, "unavailable_reasons": unavailable}))

    failed = [g["name"] for g in gates if g["status"] == "FAIL"]
    not_evaluated = [g["name"] for g in gates if g["status"] == "NOT_EVALUATED"]
    return _json_safe({
        "schema_version": SCHEMA_VERSION, "apex_version": VERSION,
        "state": "CONFIRMED" if not failed else "BLOCKED",
        "all_required_gates_passed": not failed, "direction": direction,
        "gates": gates, "blocking_reasons": failed, "not_evaluated": not_evaluated,
        "input_diagnostics": dict(diagnostics), "policy": policy,
        "mode": "SHADOW_RESEARCH_ONLY", "production_effect": "NONE",
        "creates_signal": False, "changes_trade_decisions": False,
        "execution_authority": False, "may_send_order": False,
        "broker_mutation": False, "live_order_routing_enabled": False,
        "human_confirmation_required": True,
    })

