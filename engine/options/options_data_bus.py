"""engine/options/options_data_bus.py — normalized SPX option chain with failover.

Pulls the SPX chain from the best available source (QuantData → Polygon/Massive →
E*TRADE market API), normalizes every contract to the APEX OptionContract model, and
derives mid / spread% / liquidity score / quote staleness. The concrete fetchers are
injected by app.py so this module stays testable and free of app-level imports.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Callable, Dict, List, Optional

from engine.execution.broker_interface import OptionContract
from engine.chain_quality import evaluate_chain_quality
from engine.options.spxo_contract_lifecycle import classify_contract


def _f(v: Any) -> Optional[float]:
    try:
        if v is None or v == "":
            return None
        return float(v)
    except Exception:
        return None


def _i(v: Any) -> Optional[int]:
    f = _f(v)
    return int(f) if f is not None else None



MAX_CLOCK_SKEW_SECONDS = 5.0


def _age_seconds(value: Any, *, now: Optional[dt.datetime] = None) -> Optional[float]:
    """Convert epoch/ISO quote timestamps to non-negative age in seconds.

    Polygon commonly supplies nanoseconds; other providers may use microseconds,
    milliseconds, seconds, or an ISO-8601 string.  Age is measured against the
    chain fetch time supplied by the caller so every contract shares one clock.
    """
    if value in (None, ""):
        return None
    ref = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    try:
        if isinstance(value, str) and not value.strip().replace(".", "", 1).isdigit():
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            ts = parsed.astimezone(dt.timezone.utc).timestamp()
        else:
            raw = float(value)
            magnitude = abs(raw)
            if magnitude >= 1e17:      # nanoseconds
                ts = raw / 1e9
            elif magnitude >= 1e14:    # microseconds
                ts = raw / 1e6
            elif magnitude >= 1e11:    # milliseconds
                ts = raw / 1e3
            else:                      # seconds
                ts = raw
        age = (ref - dt.datetime.fromtimestamp(ts, dt.timezone.utc)).total_seconds()
        # A quote from the future has no known age. Calling it 0 made it look perfect.
        return max(0.0, age) if age >= -MAX_CLOCK_SKEW_SECONDS else None
    except Exception:
        return None

def _quote_timestamp_iso(value: Any) -> Optional[str]:
    """Normalize the provider quote event timestamp (never use ingestion time)."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, str) and not value.strip().replace(".", "", 1).isdigit():
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                return None  # ambiguous timezone
        else:
            raw = float(value)
            magnitude = abs(raw)
            divisor = 1e9 if magnitude >= 1e17 else 1e6 if magnitude >= 1e14 else 1e3 if magnitude >= 1e11 else 1
            parsed = dt.datetime.fromtimestamp(raw / divisor, tz=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def compute_quote_metrics(bid: Optional[float], ask: Optional[float],
                          volume: Optional[int], open_interest: Optional[int],
                          quote_age_seconds: Optional[float]) -> Dict[str, Optional[float]]:
    """Derive mid, spread%, and a 0..100 liquidity score from raw quote fields."""
    mid = None
    spread_pct = None
    if bid is not None and ask is not None and ask >= bid >= 0:
        mid = round((bid + ask) / 2.0, 4)
        if mid and mid > 0:
            spread_pct = round((ask - bid) / mid * 100.0, 2)

    # Liquidity score: tighter spread + more volume/OI + fresher quote = higher.
    score = 100.0
    if spread_pct is not None:
        score -= min(60.0, spread_pct * 4.0)          # 15% spread wipes ~60 pts
    else:
        score -= 40.0
    vol = volume or 0
    oi = open_interest or 0
    if vol < 50:
        score -= 15.0
    if oi < 200:
        score -= 10.0
    if quote_age_seconds is not None and quote_age_seconds > 10:
        score -= min(20.0, (quote_age_seconds - 10))
    score = max(0.0, min(100.0, round(score, 1)))
    return {"mid": mid, "spread_pct": spread_pct, "liquidity_score": score}


def normalize_contract(raw: Dict[str, Any], *, symbol: str = "SPX",
                       source: str = "unknown",
                       now: Optional[dt.datetime] = None) -> Optional[OptionContract]:
    """Normalize one source-specific contract dict into an OptionContract.
    Accepts flexible key names so QuantData / Polygon / E*TRADE payloads all map."""
    def pick(*keys, cast=_f):
        for k in keys:
            if k in raw and raw[k] not in (None, ""):
                return cast(raw[k])
        return None

    strike = pick("strike", "strikePrice", "strike_price")
    side = str(raw.get("side") or raw.get("optionType") or raw.get("type") or "").upper()
    if side in ("C", "CALL"):
        side = "CALL"
    elif side in ("P", "PUT"):
        side = "PUT"
    if strike is None or side not in ("CALL", "PUT"):
        return None

    bid = pick("bid", "bidPrice")
    ask = pick("ask", "askPrice")
    volume = pick("volume", "totalVolume", cast=_i)
    oi = pick("open_interest", "openInterest", "oi", cast=_i)

    lq = raw.get("last_quote") or {}
    event_ts = (raw.get("quote_timestamp") or raw.get("last_updated") or raw.get("sip_timestamp")
                or lq.get("last_updated") or lq.get("sip_timestamp")
                or raw.get("quote_time") or raw.get("timeStamp") or raw.get("quoteTime"))
    quote_timestamp = _quote_timestamp_iso(event_ts)
    # The quote's own time decides its age. An age worked out earlier is used only
    # when the provider gave no time, because it does not grow while it waits.
    q_age = _age_seconds(event_ts, now=now) if event_ts else pick("quote_age_seconds", "quoteAge")
    if q_age is not None and q_age < 0:
        q_age = None

    metrics = compute_quote_metrics(bid, ask, volume, oi, q_age)
    exp = str(raw.get("expiration") or raw.get("expiryDate") or raw.get("expiration_date") or "")

    greeks = raw.get("greeks") or raw
    osi = str(raw.get("osi_key") or raw.get("osiKey") or raw.get("symbol") or "")

    lifecycle = classify_contract(raw)
    strike_i = int(strike) if float(strike).is_integer() else strike
    return OptionContract(
        symbol=symbol,
        osi_key=osi,
        display_symbol=raw.get("display_symbol") or f"{symbol} {exp} ${strike_i} {side}",
        expiration=exp, strike=strike, side=side,
        bid=bid, ask=ask, mid=metrics["mid"], last=pick("last", "lastPrice"),
        volume=volume, open_interest=oi,
        delta=_f(greeks.get("delta")), gamma=_f(greeks.get("gamma")),
        theta=_f(greeks.get("theta")), vega=_f(greeks.get("vega")),
        iv=_f(greeks.get("iv") or greeks.get("impliedVolatility") or greeks.get("volatility")),
        spread_pct=metrics["spread_pct"], liquidity_score=metrics["liquidity_score"],
        quote_age_seconds=q_age, quote_timestamp=quote_timestamp, source=source,
        contract_class=lifecycle["contract_class"], settlement_type=lifecycle["settlement_type"],
        settlement_reference=lifecycle["settlement_reference"],
        last_trading_timestamp=lifecycle["last_trading_timestamp"],
        lifecycle_status=lifecycle["lifecycle_status"],
    )


def normalize_chain(rows: List[Dict[str, Any]], *, symbol: str = "SPX",
                    source: str = "unknown",
                    now: Optional[dt.datetime] = None) -> List[OptionContract]:
    out: List[OptionContract] = []
    fetch_time = now or dt.datetime.now(dt.timezone.utc)
    for r in rows or []:
        c = normalize_contract(r, symbol=symbol, source=source, now=fetch_time)
        if c is not None:
            out.append(c)
    return out


class OptionsDataBus:
    """Orchestrates chain retrieval across sources with a fixed failover order.

    Each fetcher is a callable (symbol, expiration_iso, side) -> list[raw dict] | None.
    Register whichever are available; the bus tries them in priority order and returns
    the first non-empty normalized result, tagging each contract with its source.
    """

    def __init__(self) -> None:
        self._fetchers: List[tuple] = []   # (source_name, callable)

    def register(self, source_name: str, fetcher: Callable[[str, str, str], Optional[List[Dict[str, Any]]]]) -> None:
        self._fetchers.append((source_name, fetcher))

    @property
    def sources(self) -> List[str]:
        return [n for n, _ in self._fetchers]

    def get_chain(self, symbol: str, expiration: str, side: str = "CALL"
                  ) -> Dict[str, Any]:
        """Return {'contracts': [...], 'source': name, 'tried': [...], 'warnings': [...]}."""
        tried: List[str] = []
        warnings: List[str] = []
        for name, fetcher in self._fetchers:
            tried.append(name)
            try:
                raw = fetcher(symbol, expiration, side)
            except Exception as e:
                warnings.append(f"{name} fetch error: {e}")
                continue
            if not raw:
                warnings.append(f"{name} returned no rows")
                continue
            contracts = normalize_chain(raw, symbol=symbol, source=name)
            contracts = [c for c in contracts if c.side == side.upper()]
            if contracts:
                contracts.sort(key=lambda c: c.strike)
                payload_contracts = [c.to_dict() for c in contracts]
                quality = evaluate_chain_quality(payload_contracts)
                if not quality.get("gate_passed"):
                    warnings.append("option chain quality gate did not pass: "
                                    + " ".join(quality.get("gate_failures") or []))
                return {"contracts": payload_contracts, "source": name,
                        "tried": tried, "warnings": warnings, "chain_quality": quality}
        return {"contracts": [], "source": None, "tried": tried,
                "warnings": warnings or ["no source returned a usable chain"],
                "chain_quality": evaluate_chain_quality([])}

    def recommend_contracts(self, contracts: List[Dict[str, Any]], *, spot: float,
                            expected_path: Optional[float] = None, side: str = "CALL",
                            max_spread_pct: float = 12.0, min_volume: int = 25,
                            n: int = 3, chain_quality: Optional[Dict[str, Any]] = None,
                            max_quote_age_seconds: float = 20.0,
                            max_premium: Optional[float] = None
                            ) -> List[Dict[str, Any]]:
        """Pick near-the-money / slightly-OTM calls that pass liquidity screens.
        expected_path (a projected SPX level) nudges strike selection toward the move."""
        if not contracts or not spot:
            return []
        if chain_quality is not None:
            from engine.quality_gating import gate_decision
            qd = gate_decision(chain_quality)
            # Contract recommendations are execution-facing, so a failed or
            # unmeasurable gate is a hard stop rather than a cosmetic warning.
            if qd["action"] != "ALLOW":
                return []
        target = spot
        if expected_path and side == "CALL":
            target = max(spot, (spot + expected_path) / 2.0)
        elif expected_path and side == "PUT":
            target = min(spot, (spot + expected_path) / 2.0)

        def ok(c: Dict[str, Any]) -> bool:
            if c.get("side") != side:
                return False
            if c.get("bid") is None or c.get("ask") is None:
                return False
            if (c.get("spread_pct") or 999) > max_spread_pct:
                return False
            if (c.get("quote_age_seconds") or 0) > max_quote_age_seconds:
                return False        # an order on this quote would be refused
            if (c.get("volume") or 0) < min_volume:
                return False
            if max_premium is not None and c["ask"] > max_premium:
                return False        # one contract would already break the risk limit
            # slightly OTM bias for calls: strike >= spot - 1 tick
            if side == "CALL" and c["strike"] < spot - 5:
                return False
            if side == "PUT" and c["strike"] > spot + 5:
                return False
            return True

        cands = [c for c in contracts if ok(c)]
        cands.sort(key=lambda c: (abs(c["strike"] - target), -(c.get("liquidity_score") or 0)))
        picks = cands[:n]
        for i, c in enumerate(picks):
            c["apex_recommendation"] = "PRIMARY" if i == 0 else "ALT"
        return picks
