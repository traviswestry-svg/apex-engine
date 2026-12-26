"""engine/flow_tape.py — APEX 6.3.2 Institutional Flow Tape Engine.

Fetches QuantData consolidated order-flow for multiple tickers, classifies
each row into tape labels (BUY_SWEEP / SELL_SWEEP / BUY_BLOCK / SELL_BLOCK /
BUY_SPLIT / SELL_SPLIT), computes importance scores, and returns a structured
tape payload suitable for the /api/flow_tape endpoint and dashboard panel.

Terminology used throughout:
  - Institutional Options Flow Tape
  - Sweep Tape / Block Tape / Premium Tape / Aggressive Flow

This module NEVER calls it a DOM or cumulative delta.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
from zoneinfo import ZoneInfo
from typing import Any, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None:
            return default
        f = float(v)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return default


def _now_et_str() -> str:
    try:
        tz = ZoneInfo("America/New_York")
    except Exception:
        tz = dt.timezone(dt.timedelta(hours=-4))
    return dt.datetime.now(tz).strftime("%H:%M:%S")


def _trade_event_at(value: Any) -> Optional[str]:
    """Preserve the provider event instant, not a scan or a time-of-day label."""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)) or str(value).strip().isdigit():
            raw = float(value)
            if raw > 10_000_000_000:
                raw /= 1000.0
            if raw <= 1_000_000_000:
                return None
            instant = dt.datetime.fromtimestamp(raw, tz=dt.timezone.utc)
        else:
            instant = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if instant.utcoffset() is None:
                return None
        return instant.astimezone(dt.timezone.utc).isoformat()
    except (ValueError, TypeError, OSError, OverflowError):
        return None


def _normalize_trade_time(value: Any) -> Optional[str]:
    """Normalize provider tradeTime to HH:MM:SS ET without inventing time.

    QuantData's consolidated order-flow contract returns ``tradeTime`` as an
    epoch-millisecond Long. Older APEX fixtures and replay artifacts also carry
    ISO timestamps or already-normalized ET clock strings, so all three shapes
    remain supported. Invalid values return None and are surfaced by lifecycle
    diagnostics rather than replaced with the current clock.
    """
    if value is None or value == "":
        return None
    try:
        # Provider canonical shape: Unix epoch milliseconds. Numeric strings are
        # accepted because JSON adapters can stringify scalar fields.
        if isinstance(value, (int, float)) or str(value).strip().isdigit():
            raw = float(value)
            if raw > 10_000_000_000:  # milliseconds, not seconds
                raw /= 1000.0
            if raw > 1_000_000_000:
                return dt.datetime.fromtimestamp(raw, tz=dt.timezone.utc).astimezone(
                    ZoneInfo("America/New_York")
                ).strftime("%H:%M:%S")
    except (ValueError, TypeError, OSError, OverflowError):
        return None

    text = str(value).strip()
    if not text:
        return None
    try:
        # ISO-8601, with or without Z/offset. Naive timestamps are treated as ET
        # because legacy APEX replay rows were stored as local session time.
        if "T" in text:
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=ZoneInfo("America/New_York"))
            else:
                parsed = parsed.astimezone(ZoneInfo("America/New_York"))
            return parsed.strftime("%H:%M:%S")
    except ValueError:
        return None

    # Already-normalized clock string. Validate it rather than truncating an
    # arbitrary long value into something that looks like a time.
    clock = text[:8]
    try:
        dt.datetime.strptime(clock, "%H:%M:%S")
        return clock
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

# trade_side_code values returned by QuantData consolidated order-flow:
#   ABOVE_ASK  → aggressive buy sweep / block
#   AT_ASK     → buy at ask (still bullish aggression)
#   AT_BID     → sell at bid (bearish aggression)
#   BELOW_BID  → aggressive sell sweep / block
#   MID        → neutral / passive fill

_SIDE_CODE_AGGRESSOR: Dict[str, str] = {
    # Current QuantData response vocabulary.
    "ABOVE_ASK":  "BUY",
    "ASK":        "BUY",
    "MID_MARKET": "NEUTRAL",
    "BID":        "SELL",
    "BELOW_BID":  "SELL",
    # Historical aliases retained for replay/backward compatibility.
    "AT_ASK":     "BUY",
    "MID":        "NEUTRAL",
    "AT_BID":     "SELL",
}

_CONSOLIDATION_SUFFIX: Dict[str, str] = {
    "SWEEP": "SWEEP",
    "BLOCK": "BLOCK",
    "SPLIT": "SPLIT",
}


def _classify_row(row: Dict[str, Any]) -> Tuple[str, str]:
    """Return (aggressor_side, tape_label) for a single QuantData order-flow row."""
    trade_side_code = str(row.get("tradeSideCode") or row.get("trade_side_code") or "").upper().strip()
    consolidation_type = str(row.get("tradeConsolidationType") or row.get("consolidation_type") or "").upper().strip()

    aggressor = _SIDE_CODE_AGGRESSOR.get(trade_side_code, "NEUTRAL")

    # Missing execution side is unresolved.  Contract type alone cannot tell us
    # whether a call/put was bought or sold.
    if not trade_side_code:
        aggressor = "NEUTRAL"

    suffix = _CONSOLIDATION_SUFFIX.get(consolidation_type, "")
    if suffix:
        label = f"{aggressor}_{suffix}" if aggressor in ("BUY", "SELL") else f"UNKNOWN_{suffix}"
    else:
        label = "UNKNOWN"

    return aggressor, label


# ---------------------------------------------------------------------------
# Importance scoring
# ---------------------------------------------------------------------------

def _importance_score(premium: float, aggressor: str, consolidation_type: str) -> int:
    """0–100 importance score based on premium size, aggression, and trade type."""
    base = 50.0
    # Premium tiers
    if premium >= 5_000_000:
        base += 30
    elif premium >= 2_000_000:
        base += 22
    elif premium >= 1_000_000:
        base += 15
    elif premium >= 500_000:
        base += 8
    elif premium >= 250_000:
        base += 2
    else:
        base -= 10

    # Aggression bonus
    if aggressor in ("BUY", "SELL"):
        base += 5

    # Trade type
    if consolidation_type == "SWEEP":
        base += 10
    elif consolidation_type == "BLOCK":
        base += 5

    return max(0, min(100, int(round(base))))


# ---------------------------------------------------------------------------
# Premium extraction (handles varied QuantData field names)
# ---------------------------------------------------------------------------

def _extract_premium(row: Dict[str, Any]) -> float:
    """Extract dollar premium from a QuantData row, trying all known field names."""
    for field in ("premium", "notional", "totalPremium", "tradePremium", "value"):
        val = _safe_float(row.get(field), 0.0)
        if val > 0:
            return val
    # Compute from price × contracts × 100
    price = _safe_float(row.get("price") or row.get("optionPrice") or row.get("tradePrice"), 0.0)
    contracts = _safe_float(row.get("size") or row.get("quantity") or row.get("contracts"), 0.0)
    if price > 0 and contracts > 0:
        return price * contracts * 100.0
    return 0.0


# ---------------------------------------------------------------------------
# Row normalization
# ---------------------------------------------------------------------------

def _normalize_row(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Convert a raw QuantData order-flow row into a normalized tape row.

    Returns None if the row lacks minimum required fields.
    """
    ticker = str(raw.get("ticker") or raw.get("symbol") or "").upper().strip()
    contract_type = str(raw.get("contractType") or raw.get("contract_type") or raw.get("optionType") or "").upper().strip()
    if not ticker or contract_type not in ("CALL", "PUT"):
        return None

    premium = _extract_premium(raw)
    strike = _safe_float(raw.get("strike") or raw.get("strikePrice"), 0.0)
    trade_price = _safe_float(raw.get("price") or raw.get("optionPrice") or raw.get("tradePrice"), 0.0)
    contracts = int(_safe_float(raw.get("size") or raw.get("quantity") or raw.get("contracts"), 0))
    trade_side_code = str(raw.get("tradeSideCode") or raw.get("trade_side_code") or "").upper().strip()
    consolidation_type = str(raw.get("tradeConsolidationType") or raw.get("consolidation_type") or "").upper().strip()

    # Expiration: try several field names, normalize to YYYY-MM-DD
    exp_raw = str(raw.get("expiration") or raw.get("expirationDate") or raw.get("exp") or "")
    if len(exp_raw) == 8 and exp_raw.isdigit():
        # YYYYMMDD → YYYY-MM-DD
        exp_raw = f"{exp_raw[:4]}-{exp_raw[4:6]}-{exp_raw[6:]}"
    expiration = exp_raw[:10] if exp_raw else ""

    # Time: QuantData returns tradeTime as epoch milliseconds. Preserve older
    # ISO / HH:MM:SS replay shapes, but never substitute "now" when the provider
    # timestamp is malformed because that would manufacture temporal proximity.
    event_value = next((raw[k] for k in ("tradeTime", "event_at", "timestamp", "time")
                        if raw.get(k) is not None), None)
    time_et = _normalize_trade_time(event_value)
    event_at = _trade_event_at(event_value)

    aggressor, tape_label = _classify_row(raw)
    importance = _importance_score(premium, aggressor, consolidation_type)

    # Direction is a function of both contract type and aggressor.  A CALL is
    # not automatically bullish and a PUT is not automatically bearish.
    if aggressor == "BUY":
        directional_bias = "BULLISH" if contract_type == "CALL" else "BEARISH"
    elif aggressor == "SELL":
        directional_bias = "BEARISH" if contract_type == "CALL" else "BULLISH"
    else:
        directional_bias = "UNRESOLVED"

    side_source = "PROVIDER_BID_ASK" if trade_side_code else "MISSING"
    side_confidence = "HIGH" if trade_side_code in ("ABOVE_ASK", "BELOW_BID") else \
        "MEDIUM" if trade_side_code in ("AT_ASK", "AT_BID") else "LOW"
    underlying_price = _safe_float(
        raw.get("stockPrice") or raw.get("underlyingPrice") or
        raw.get("underlying_price") or raw.get("spotPrice"), None
    )
    open_interest = int(_safe_float(raw.get("openInterest") or raw.get("open_interest"), 0)) or None
    volume = int(_safe_float(raw.get("volume") or raw.get("optionVolume"), 0)) or None
    opening_raw = raw.get("opening")
    opening_state = "OPENING" if opening_raw is True else "CLOSING" if opening_raw is False else "UNKNOWN"
    raw_id = str(raw.get("id") or raw.get("tradeId") or raw.get("orderId") or "")
    if not raw_id:
        fingerprint = f"{ticker}|{contract_type}|{strike}|{expiration}|{time_et}|{premium}|{contracts}"
        raw_id = hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:16]

    return {
        "time_et":           time_et,
        "event_at":          event_at,
        "ticker":            ticker,
        "contract_type":     contract_type,
        "strike":            round(strike, 2) if strike else None,
        "expiration":        expiration,
        "premium":           round(premium, 0),
        "trade_price":       round(trade_price, 4) if trade_price else None,
        "contracts":         contracts if contracts else None,
        "trade_side_code":   trade_side_code,
        "consolidation_type": consolidation_type,
        "aggressor_side":    aggressor,
        "tape_label":        tape_label,
        "importance_score":  importance,
        "order_id":          raw_id,
        "directional_bias":  directional_bias,
        "side_source":       side_source,
        "side_confidence":   side_confidence,
        "interpretation_status": "CONFIRMED_SIDE" if trade_side_code else "SIDE_UNKNOWN",
        "underlying_price_at_trade": round(underlying_price, 2) if underlying_price else None,
        "open_interest":     open_interest,
        "option_volume":     volume,
        "opening_state":     opening_state,
        # Preserve optional provider Greeks/quote context for later confirmation.
        # Missing values stay None; they are never inferred.
        "delta": _safe_float(raw.get("delta") or (raw.get("greeks") or {}).get("delta"), None),
        "gamma": _safe_float(raw.get("gamma") or (raw.get("greeks") or {}).get("gamma"), None),
        "implied_volatility": _safe_float(
            raw.get("implied_volatility") or raw.get("impliedVolatility") or
            (raw.get("greeks") or {}).get("iv") or (raw.get("greeks") or {}).get("implied_volatility"), None
        ),
        "bid": _safe_float(raw.get("bid") or raw.get("bidPrice"), None),
        "ask": _safe_float(raw.get("ask") or raw.get("askPrice"), None),
    }


def _apply_price_confirmation(rows: List[Dict[str, Any]], current_prices: Dict[str, float]) -> None:
    """Annotate price response without pretending it proves order intent."""
    for row in rows:
        ticker = str(row.get("ticker") or "").upper()
        current = _safe_float(current_prices.get(ticker), 0.0)
        at_trade = _safe_float(row.get("underlying_price_at_trade"), 0.0)
        bias = row.get("directional_bias")
        row["current_underlying_price"] = round(current, 2) if current else None
        row["price_change_since_trade"] = round(current - at_trade, 2) if current and at_trade else None
        if not current or not at_trade or bias not in ("BULLISH", "BEARISH"):
            row["price_confirmation"] = "UNAVAILABLE"
        elif (current > at_trade and bias == "BULLISH") or (current < at_trade and bias == "BEARISH"):
            row["price_confirmation"] = "CONFIRMED"
        elif current == at_trade:
            row["price_confirmation"] = "PENDING"
        else:
            row["price_confirmation"] = "REJECTED"


def _build_strike_clusters(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    grouped: Dict[Tuple[str, str, float, str], List[Dict[str, Any]]] = {}
    for row in rows:
        strike = _safe_float(row.get("strike"), 0.0)
        if not strike:
            continue
        key = (str(row.get("ticker")), str(row.get("expiration")), strike,
               str(row.get("contract_type")))
        grouped.setdefault(key, []).append(row)
    clusters = []
    for (ticker, expiration, strike, contract_type), members in grouped.items():
        premium = sum(_safe_float(x.get("premium"), 0.0) for x in members)
        biases = {str(x.get("directional_bias")) for x in members}
        bias = biases.pop() if len(biases) == 1 else "MIXED"
        clusters.append({
            "ticker": ticker, "expiration": expiration, "strike": strike,
            "contract_type": contract_type, "order_count": len(members),
            "total_premium": round(premium, 0), "directional_bias": bias,
            "max_importance_score": max(int(x.get("importance_score") or 0) for x in members),
            "institutional_size": premium >= 1_000_000,
        })
    return sorted(clusters, key=lambda x: (-x["total_premium"], -x["order_count"]))[:25]


def _detect_spread_candidates(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flag plausible related legs; never claim a spread without an order id."""
    candidates = []
    ordered = sorted(rows, key=lambda x: str(x.get("time_et") or ""))
    for i, left in enumerate(ordered):
        for right in ordered[i + 1:i + 8]:
            if (left.get("ticker"), left.get("expiration"), left.get("contract_type")) != \
               (right.get("ticker"), right.get("expiration"), right.get("contract_type")):
                continue
            if left.get("strike") == right.get("strike"):
                continue
            try:
                t1 = dt.datetime.strptime(str(left.get("time_et"))[:8], "%H:%M:%S")
                t2 = dt.datetime.strptime(str(right.get("time_et"))[:8], "%H:%M:%S")
                seconds = abs((t2 - t1).total_seconds())
            except Exception:
                continue
            if seconds > 10:
                continue
            opposite = left.get("aggressor_side") != right.get("aggressor_side") and \
                       "NEUTRAL" not in (left.get("aggressor_side"), right.get("aggressor_side"))
            if opposite:
                candidates.append({
                    "ticker": left.get("ticker"), "expiration": left.get("expiration"),
                    "contract_type": left.get("contract_type"),
                    "strikes": sorted([left.get("strike"), right.get("strike")]),
                    "combined_premium": round(_safe_float(left.get("premium")) + _safe_float(right.get("premium")), 0),
                    "seconds_apart": int(seconds), "classification": "POSSIBLE_VERTICAL_SPREAD",
                    "confidence": "MEDIUM", "warning": "Candidate only; provider order linkage unavailable.",
                })
    return sorted(candidates, key=lambda x: -x["combined_premium"])[:20]


# ---------------------------------------------------------------------------
# Summary computation
# ---------------------------------------------------------------------------

def _build_summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    buy_premium = sell_premium = 0.0
    sweep_count = block_count = split_count = 0
    call_premium = put_premium = 0.0

    for r in rows:
        p = _safe_float(r.get("premium"), 0.0)
        agg = r.get("aggressor_side", "NEUTRAL")
        ct = r.get("consolidation_type", "")
        ctype = r.get("contract_type", "")

        if agg == "BUY":
            buy_premium += p
        elif agg == "SELL":
            sell_premium += p

        if ct == "SWEEP":
            sweep_count += 1
        elif ct == "BLOCK":
            block_count += 1
        elif ct == "SPLIT":
            split_count += 1

        if ctype == "CALL":
            call_premium += p
        elif ctype == "PUT":
            put_premium += p

    net_premium = buy_premium - sell_premium
    total = buy_premium + sell_premium or 1.0
    net_pct = round((net_premium / total) * 100, 1)

    if net_pct >= 25:
        tape_bias = "BULLISH"
    elif net_pct <= -25:
        tape_bias = "BEARISH"
    else:
        tape_bias = "MIXED"

    return {
        "buy_premium":   round(buy_premium, 0),
        "sell_premium":  round(sell_premium, 0),
        "net_premium":   round(net_premium, 0),
        "net_premium_pct": net_pct,
        "call_premium":  round(call_premium, 0),
        "put_premium":   round(put_premium, 0),
        "sweep_count":   sweep_count,
        "block_count":   block_count,
        "split_count":   split_count,
        "row_count":     len(rows),
        "tape_bias":     tape_bias,
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def build_flow_tape(
    raw_rows: List[Dict[str, Any]],
    tickers: List[str],
    *,
    min_premium: float = 0.0,
    current_prices: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """Build a structured institutional flow tape from raw QuantData rows.

    Args:
        raw_rows:    Raw rows from QuantData consolidated order-flow.
        tickers:     The list of tickers that were requested.
        min_premium: Minimum dollar premium filter (applied after normalization).

    Returns a dict with 'ok', 'tickers', 'rows', 'summary'.
    """
    if not raw_rows:
        return {
            "ok": True,
            "status": "NO_FLOW_ROWS",
            "tickers": tickers,
            "rows": [],
            "summary": _build_summary([]),
            "strike_clusters": [],
            "spread_candidates": [],
            "institutional_alerts": [],
            "message": "No institutional flow rows returned by QuantData.",
        }

    normalized: List[Dict[str, Any]] = []
    rejected_normalization = 0
    rejected_min_premium = 0
    invalid_trade_time = 0
    for raw in raw_rows:
        row = _normalize_row(raw)
        if row is None:
            rejected_normalization += 1
            continue
        if row.get("time_et") is None:
            invalid_trade_time += 1
        if min_premium > 0 and _safe_float(row.get("premium"), 0.0) < min_premium:
            rejected_min_premium += 1
            continue
        normalized.append(row)

    # Sort by importance descending, then by time descending
    _apply_price_confirmation(normalized, current_prices or {})
    normalized.sort(key=lambda r: (-r["importance_score"], r.get("time_et", "") or ""))

    clusters = _build_strike_clusters(normalized)
    spread_candidates = _detect_spread_candidates(normalized)

    return {
        "ok":      True,
        "status":  "OK",
        "tickers": tickers,
        "rows":    normalized,
        "summary": _build_summary(normalized),
        "strike_clusters": clusters,
        "spread_candidates": spread_candidates,
        "institutional_alerts": [x for x in clusters if x["institutional_size"]][:10],
        "normalization_diagnostics": {
            "raw_rows": len(raw_rows),
            "normalized_rows": len(normalized),
            "rejected_normalization": rejected_normalization,
            "rejected_min_premium": rejected_min_premium,
            "invalid_trade_time": invalid_trade_time,
            "trade_time_contract": "QUANTDATA_EPOCH_MILLISECONDS_TO_ET",
        },
        "methodology": {
            "direction_requires_execution_side": True,
            "missing_side_is_unresolved": True,
            "spread_detection_is_probabilistic": True,
            "price_confirmation_is_response_not_intent_proof": True,
            "invalid_trade_time_is_not_replaced_with_now": True,
        },
    }
