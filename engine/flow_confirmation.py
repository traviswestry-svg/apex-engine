"""Live post-cluster confirmation for the Flow Authenticity Layer.

The initial cluster decision remains immutable.  This module stores later market
observations separately and derives confirmation only after the configured 30s
and 120s horizons have elapsed.
"""
from __future__ import annotations

import bisect
import datetime as dt
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from .flow_authenticity import assess_cluster_authenticity

EASTERN = ZoneInfo("America/New_York")
CONFIRMATION_VERSION = "9.5.0_LIVE_FLOW_CONFIRMATION"


def _f(v: Any) -> Optional[float]:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def _secs(v: Any) -> Optional[int]:
    p = str(v or "").split(":")
    if len(p) < 2:
        return None
    try:
        return int(p[0]) * 3600 + int(p[1]) * 60 + (int(p[2]) if len(p) > 2 else 0)
    except (TypeError, ValueError):
        return None


def market_snapshot(last_result: Dict[str, Any], *, observed_at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """Extract SPX/ES marks and observable liquidity from the canonical bus."""
    lr = last_result or {}
    ms = lr.get("market_state") or {}
    instruments = ms.get("instruments") or {}
    spx = _f((instruments.get("SPX") or {}).get("price"))
    if spx is None:
        spx = _f(ms.get("price") or lr.get("price"))
    es = _f((instruments.get("ES") or {}).get("price"))
    if es is None:
        es = _f(ms.get("es_price") or lr.get("es_price"))

    # Liquidity is intentionally optional.  Prefer explicit market/chain metrics;
    # never manufacture a value from price movement.
    liq = None
    for obj in (ms, lr, ms.get("flow") or {}, ms.get("gamma") or {}):
        for key in ("liquidity_score", "market_liquidity_score", "chain_liquidity_score"):
            liq = _f(obj.get(key)) if isinstance(obj, dict) else None
            if liq is not None:
                break
        if liq is not None:
            break

    now = observed_at or dt.datetime.now(EASTERN)
    return {
        "observed_at": now.isoformat(),
        "observed_at_et_seconds": now.hour * 3600 + now.minute * 60 + now.second,
        "spx_price": spx,
        "es_price": es,
        "liquidity_score": liq,
    }


def signed_delta_total(events: Iterable[Dict[str, Any]]) -> Optional[float]:
    """Aggregate signed contract delta when the feed actually supplies delta.

    Sign comes only from observable execution aggression.  Missing delta remains
    unmeasurable; signed premium is not relabelled as delta.
    """
    total = 0.0
    measured = 0
    for ev in events:
        f = ev.get("observable_facts") or {}
        delta = _f(f.get("delta"))
        contracts = _f(f.get("contracts"))
        if delta is None or contracts is None:
            continue
        agg = str(ev.get("execution_aggression") or "")
        sign = 1.0 if agg in ("AGGRESSIVE_BUY", "BUY") else -1.0 if agg in ("AGGRESSIVE_SELL", "SELL") else 0.0
        if sign == 0:
            continue
        total += sign * delta * contracts * 100.0
        measured += 1
    return round(total, 4) if measured else None


def _same_direction(change: Optional[float], direction: str, *, threshold: float = 0.0) -> Optional[bool]:
    if change is None:
        return None
    d = str(direction or "").upper()
    if d == "BULLISH":
        return change > threshold
    if d == "BEARISH":
        return change < -threshold
    return None


# A price can stand for a moment only if it was seen close to it.
_BASELINE_TOLERANCE_S = 20
_HORIZON_TOLERANCE_S = 30
_MAX_SNAPSHOTS = 2000
_MAX_RECORDS = 5000


@dataclass
class _Record:
    """One campaign of prints. Its cluster id changes with every new print, so it is
    followed through shared prints, from the end of the cluster as first seen."""

    end: Optional[int]
    ticker: Any
    expiration: Any
    direction: Any
    members: Set[str]
    prints: int
    baseline: Dict[str, Any]
    # Later prints of the same ticker and expiration: event id -> (time, signed delta).
    later: Dict[str, Tuple[int, Optional[float]]] = field(default_factory=dict)
    tape_seen_to: int = -1


class FlowConfirmationTracker:
    """Thread-safe in-memory tracker; safe for repeated dashboard polling."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._reset(None)

    def _reset(self, day: Optional[str]) -> None:
        self._day = day
        self._records: List[_Record] = []
        self._by_event: Dict[str, _Record] = {}
        self._snapshots: List[Dict[str, Any]] = []

    def observe(self, clusters: List[Dict[str, Any]], events_by_id: Dict[str, Dict[str, Any]],
                snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        with self._lock:
            # Print times carry no date, so nothing may survive into the next session.
            day = str(snapshot.get("observed_at") or "")[:10]
            if day != self._day or len(self._records) > _MAX_RECORDS:
                self._reset(day)
            self._snapshots.append(dict(snapshot))
            self._snapshots.sort(key=lambda s: s.get("observed_at_et_seconds") or 0)
            del self._snapshots[:-_MAX_SNAPSHOTS]
            now = snapshot.get("observed_at_et_seconds") or 0
            tape = self._index(events_by_id)
            for original in clusters:
                cl = dict(original)
                if not cl.get("cluster_id"):
                    out.append(cl)
                    continue
                rec = self._record_for(cl, snapshot)
                self._collect(rec, tape, events_by_id)
                confirmation, metrics = self._evaluate(rec, now)
                cl["post_cluster_confirmation"] = metrics
                cl["flow_authenticity"] = assess_cluster_authenticity(cl, confirmation=confirmation)
                cl["directional_confidence_adjusted"] = round(
                    float(cl.get("confidence") or 0.0) * cl["flow_authenticity"]["directional_confidence_multiplier"], 3)
                out.append(cl)
        return out

    def _record_for(self, cl: Dict[str, Any], snapshot: Dict[str, Any]) -> _Record:
        members = {str(e) for e in cl.get("member_event_ids") or []}
        direction = cl.get("directional_interpretation")
        known = {id(r): r for r in (self._by_event.get(e) for e in members)
                 if r is not None and r.direction == direction}
        prints = int(cl.get("number_of_prints") or len(members))
        # Two campaigns can merge; the earlier one is the one being confirmed.
        rec = min(known.values(), key=lambda r: r.end if r.end is not None else -1, default=None)
        if rec is None or (rec.prints < 2 <= prints):
            # New, or a single print that has only now become a cluster.
            rec = _Record(_secs(cl.get("end_time")), cl.get("ticker"), cl.get("expiration") or None,
                          direction, set(members), prints, dict(snapshot))
            self._records.append(rec)
        rec.members |= members
        for e in members:
            self._by_event[e] = rec
        return rec

    @staticmethod
    def _index(events_by_id: Dict[str, Dict[str, Any]]) -> Dict[Any, List[Tuple[int, str]]]:
        """Prints in time order by (ticker, expiration), and the last time by ticker."""
        tape: Dict[Any, Any] = {}
        for eid, ev in events_by_id.items():
            facts = ev.get("observable_facts") or {}
            at, ticker = _secs(facts.get("time_et")), facts.get("ticker")
            if at is None:
                continue
            tape.setdefault((ticker, facts.get("expiration") or None), []).append((at, eid))
            tape[ticker] = max(tape.get(ticker, -1), at)
        for key, rows in tape.items():
            if isinstance(rows, list):
                rows.sort()
        return tape

    @staticmethod
    def _collect(rec: _Record, tape: Dict[Any, Any], events_by_id: Dict[str, Dict[str, Any]]) -> None:
        if rec.end is None:
            return
        rec.tape_seen_to = max(rec.tape_seen_to, tape.get(rec.ticker, -1))
        rows = tape.get((rec.ticker, rec.expiration)) or []
        for at, eid in rows[bisect.bisect_left(rows, (rec.end + 1, "")):]:
            if at > rec.end + 120:
                break
            rec.later[eid] = (at, signed_delta_total([events_by_id[eid]]))

    @staticmethod
    def _persistence(rec: _Record, now: int, seconds: int) -> Tuple[Optional[bool], Optional[float]]:
        """Did the prints that followed keep pushing in the cluster's direction?"""
        if rec.end is None or now < rec.end + seconds:
            return None, None
        window = [delta for at, delta in rec.later.values() if at <= rec.end + seconds]
        measured = [d for d in window if d is not None]
        if measured:
            net = round(sum(measured), 4)
            return _same_direction(net, rec.direction), net
        if not window and rec.tape_seen_to > rec.end + seconds:
            return _same_direction(0.0, rec.direction), 0.0     # the tape moved on without it
        return None, None

    def _snapshot_at(self, at: Optional[int], before: int, after: int) -> Optional[Dict[str, Any]]:
        if at is None:
            return None
        near = [s for s in self._snapshots if at - before <= (s.get("observed_at_et_seconds") or 0) <= at + after]
        return min(near, key=lambda s: abs(s["observed_at_et_seconds"] - at)) if near else None

    def _evaluate(self, rec: _Record, now: int) -> tuple[Dict[str, Optional[bool]], Dict[str, Any]]:
        direction = rec.direction
        base = self._snapshot_at(rec.end, _BASELINE_TOLERANCE_S, _BASELINE_TOLERANCE_S) or {}
        o30, o120 = (self._snapshot_at(None if rec.end is None else rec.end + h, 0, _HORIZON_TOLERANCE_S)
                     for h in (30, 120))

        def change(later: Optional[Dict[str, Any]], key: str) -> Optional[float]:
            if not later or later.get(key) is None or base.get(key) is None:
                return None
            return later[key] - base[key]

        spx30, spx120, es120 = change(o30, "spx_price"), change(o120, "spx_price"), change(o120, "es_price")
        flow30, d30 = self._persistence(rec, now, 30)
        flow120, d120 = self._persistence(rec, now, 120)
        liquidity = change(o120, "liquidity_score")

        confirmation = {
            "flow_persistence_30s": flow30,
            "flow_persistence_2m": flow120,
            "price_response_after_cluster": _same_direction(spx120 if spx120 is not None else spx30, direction),
            "es_confirmation": _same_direction(es120, direction),
            # Confirmation means liquidity did not deteriorate by more than 15 points.
            "liquidity_response": None if liquidity is None else liquidity >= -15.0,
        }
        return confirmation, {
            "version": CONFIRMATION_VERSION,
            "baseline": base or rec.baseline,
            "baseline_price_available": bool(base),
            "horizon_30s_observed": o30 is not None,
            "horizon_2m_observed": o120 is not None,
            "spx_change_30s": None if spx30 is None else round(spx30, 4),
            "spx_change_2m": None if spx120 is None else round(spx120, 4),
            "es_change_2m": None if es120 is None else round(es120, 4),
            "new_signed_delta_30s": d30,
            "new_signed_delta_2m": d120,
            "liquidity_baseline": base.get("liquidity_score"),
            "liquidity_2m": None if not o120 else o120.get("liquidity_score"),
            "confirmation": confirmation,
            "note": "Future observations are attached separately; the original decision-time feature vector is not rewritten.",
        }


TRACKER = FlowConfirmationTracker()
