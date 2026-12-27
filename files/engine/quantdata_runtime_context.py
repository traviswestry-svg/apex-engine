"""APEX 69.10.48.2 canonical live-evidence schema adapters.

The adapter only selects and describes already-observed state.  It does not
invent zeroes, infer a direction, fetch data, or acquire decision/execution
authority.  Missing inputs remain explicit ``None`` values and therefore fail
closed in the policy evaluator.
"""
from __future__ import annotations

import datetime as dt
import math
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple

VERSION = "69.10.50"
SCHEMA_VERSION = "apex.quantdata_runtime_context.v2"


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _get(root: Mapping[str, Any], path: str) -> Any:
    value: Any = root
    for part in path.split("."):
        if not isinstance(value, Mapping) or part not in value:
            return None
        value = value[part]
    return value


def _first(root: Mapping[str, Any], paths: Sequence[str]) -> Tuple[Any, Optional[str]]:
    for path in paths:
        value = _get(root, path)
        if value not in (None, "", [], {}):
            return value, path
    return None, None


def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _integer(value: Any) -> Optional[int]:
    parsed = _number(value)
    return None if parsed is None or not parsed.is_integer() else int(parsed)


def _timestamp(value: Any) -> Optional[dt.datetime]:
    if isinstance(value, dt.datetime):
        parsed = value
    elif value:
        try:
            parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return None if parsed.tzinfo is None else parsed.astimezone(dt.timezone.utc)


def _observed_at(record: Mapping[str, Any], fallback: Optional[Any] = None) -> Optional[str]:
    value, _ = _first(record, ("observed_at", "received_at", "updated_at", "generated_at", "as_of", "timestamp", "created_at"))
    parsed = _timestamp(value or fallback)
    return parsed.isoformat() if parsed else None


def _diag(source: Optional[str], observed_at: Optional[str], available: bool,
          now: dt.datetime, reason: Optional[str] = None) -> Dict[str, Any]:
    parsed = _timestamp(observed_at)
    age = None if parsed is None else (now - parsed).total_seconds()
    return {"available": bool(available), "source": source,
            "observed_at": observed_at, "age_seconds": None if age is None else round(age, 3),
            "reason": reason if not available else None}


def _direction(last_result: Mapping[str, Any]) -> Tuple[Any, Optional[str]]:
    return _first(last_result, (
        "canonical_decision.direction", "canonical_decision.dominant_direction",
        "institutional_decision.direction", "institutional_decision.dominant_direction",
        "institutional_decision_object.direction", "institutional_decision_object.dominant_direction",
        "decision.direction", "decision.dominant_direction", "direction", "bias",
    ))


def build_runtime_context(
    *, last_result: Optional[Mapping[str, Any]] = None,
    assistant_state: Optional[Mapping[str, Any]] = None,
    active_position: Optional[Mapping[str, Any]] = None,
    flow_clusters: Optional[Iterable[Mapping[str, Any]]] = None,
    quantdata_snapshot: Optional[Mapping[str, Any]] = None,
    flow_observed_at: Optional[Any] = None,
    now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    lr = _mapping(last_result)
    assistant = _mapping(assistant_state)
    active = _mapping(active_position)
    qd = _mapping(quantdata_snapshot)
    last_signal = _mapping(assistant.get("last_signal"))
    last_decision = _mapping(assistant.get("last_decision"))
    scan_stamp, _ = _first(lr, ("observed_at", "updated_at", "generated_at", "timestamp"))

    direction, direction_path = _direction(lr)
    if direction is None:
        direction, direction_path = _first(last_decision, ("direction", "dominant_direction", "approved_side"))
        direction_path = f"assistant_state.last_decision.{direction_path}" if direction_path else None
    direction_stamp = _observed_at(last_decision if direction_path and direction_path.startswith("assistant_state") else lr, scan_stamp)

    gamma, gamma_path = _first(lr, (
        "gamma_context", "gamma_levels", "dealer_positioning", "institutional_dealer_positioning",
        "gamma_exposure", "gamma",
    ))
    if not isinstance(gamma, Mapping) or not gamma:
        gamma = qd if any(qd.get(k) is not None for k in ("call_wall", "put_wall", "zero_gamma", "net_gex")) else {}
        gamma_path = "quantdata_flow_snapshot" if gamma else None
    gamma = dict(_mapping(gamma))
    gamma_stamp = _observed_at({k: gamma.get(k) for k in ("observed_at", "as_of", "timestamp")})
    if gamma and gamma_stamp:
        gamma.setdefault("observed_at", gamma_stamp)

    volatility, volatility_path = _first(lr, ("volatility", "volatility_regime", "market_state.volatility", "regime.volatility"))
    if isinstance(volatility, str):
        volatility = {"status": volatility}
    if not isinstance(volatility, Mapping) or not volatility:
        # ``volatility_trigger`` is a price level, not a volatility regime.
        # Only consume an explicitly named regime from this provider snapshot.
        qd_vol = qd.get("volatility_regime")
        volatility = {"status": qd_vol} if qd_vol not in (None, "", "UNKNOWN") else {}
        volatility_path = "quantdata_flow_snapshot.volatility" if volatility else None
    volatility = dict(_mapping(volatility))
    vol_stamp = _observed_at({k: volatility.get(k) for k in ("observed_at", "as_of", "timestamp")})
    if volatility and vol_stamp:
        volatility.setdefault("observed_at", vol_stamp)

    tv = dict(last_signal)
    tv_stamp = _observed_at(tv)

    phase9 = _mapping(active.get("phase9_last_readiness"))
    phase9_risk = _mapping(phase9.get("risk"))
    phase9_session = _mapping(active.get("phase9_session"))
    portfolio_risk, portfolio_path = _first(lr, (
        "portfolio_risk_intelligence", "portfolio_risk", "institutional_portfolio_risk.assessment",
        "institutional_portfolio_risk", "risk_session",
    ))
    portfolio_risk = _mapping(portfolio_risk)
    execution_risk, execution_path = _first(lr, (
        "execution_readiness.risk", "trade_director.execution_readiness.risk",
        "position_monitor.execution_readiness.risk",
    ))
    execution_risk = _mapping(execution_risk)
    risk_roots = {"phase9_risk": phase9_risk, "phase9_session": phase9_session,
                  "portfolio_risk": portfolio_risk, "execution_risk": execution_risk,
                  "last_result": lr, "signal": last_signal, "active": active,
                  "decision": last_decision}

    def risk_value(paths: Sequence[Tuple[str, str]], converter):
        for root_name, path in paths:
            raw = _get(risk_roots[root_name], path)
            value = converter(raw)
            if value is not None:
                return value, f"{root_name}.{path}"
        return None, None

    proposed, proposed_source = risk_value((
        ("phase9_risk", "estimated_remaining_max_loss"),
        ("execution_risk", "estimated_remaining_max_loss"),
        ("phase9_session", "proposed_risk"), ("signal", "proposed_risk"),
        ("portfolio_risk", "proposed_risk"),
        ("last_result", "portfolio_allocation.requested_risk_dollars"),
        ("decision", "proposed_risk"), ("decision", "trade_plan.proposed_risk"),
    ), _number)
    daily_pnl, pnl_source = risk_value((
        ("phase9_session", "daily_realized_pnl"), ("phase9_risk", "daily_realized_pnl"),
        ("execution_risk", "daily_realized_pnl"),
        ("portfolio_risk", "realized_pnl_today"), ("portfolio_risk", "daily_realized_pnl"),
        ("signal", "daily_realized_pnl"), ("active", "daily_realized_pnl"),
    ), _number)
    trades, trades_source = risk_value((
        ("phase9_session", "trades_today"), ("phase9_risk", "trades_today"),
        ("execution_risk", "trades_today"), ("portfolio_risk", "trades_today"),
        ("signal", "trades_today"), ("signal", "trade_count"),
    ), _integer)
    last_trade, last_trade_source = risk_value((
        ("phase9_session", "last_trade_at"), ("signal", "last_trade_at"),
        ("portfolio_risk", "last_trade_at"),
        ("active", "entry_time"), ("active", "opened_at"),
    ), lambda v: _timestamp(v).isoformat() if _timestamp(v) else None)
    risk = {"proposed_risk": proposed, "daily_realized_pnl": daily_pnl,
            "trades_today": trades, "last_trade_at": last_trade}
    risk["broker_verified"] = False  # no reconciled broker risk ledger in this release
    risk_available = False  # "available" means usable for the verified risk gate, not merely present
    risk_source = {"proposed_risk": proposed_source, "daily_realized_pnl": pnl_source,
                   "trades_today": trades_source, "last_trade_at": last_trade_source}

    clusters = [dict(x) for x in (flow_clusters or ()) if isinstance(x, Mapping)]
    risk_observed_at = (_observed_at(phase9) or _observed_at(portfolio_risk) or
                        _observed_at(execution_risk) or tv_stamp)
    diagnostics = {
        "direction": _diag(direction_path, direction_stamp, direction is not None, now, "CANONICAL_DIRECTION_UNAVAILABLE"),
        "flow_clusters": _diag("quantdata_tape.classifier.cluster_tracker", _timestamp(flow_observed_at).isoformat() if _timestamp(flow_observed_at) else None,
                               bool(clusters), now, "PERSISTENT_FLOW_CLUSTER_UNAVAILABLE"),
        "gamma": _diag(gamma_path, gamma_stamp, bool(gamma), now, "GAMMA_CONTEXT_UNAVAILABLE"),
        "volatility": _diag(volatility_path, vol_stamp, bool(volatility), now, "VOLATILITY_CONTEXT_UNAVAILABLE"),
        "tradingview": _diag("assistant_state.last_signal", tv_stamp, bool(tv), now, "TRADINGVIEW_SIGNAL_UNAVAILABLE"),
        "risk_session": _diag({"fields": risk_source,
                               "portfolio_path": portfolio_path,
                               "execution_path": execution_path},
                              risk_observed_at, risk_available, now, "BROKER_LEDGER_UNVERIFIED"),
    }
    return {
        "schema_version": SCHEMA_VERSION, "version": VERSION,
        "direction": direction, "flow_clusters": clusters, "gamma": gamma,
        "volatility": volatility, "tradingview": tv, "risk_session": risk,
        "input_diagnostics": diagnostics, "assembled_at": now.isoformat(),
        "production_effect": "NONE", "execution_authority": False,
        "broker_mutation": False,
    }
