"""The one definition of whether a five-minute SPX trade made money.

Every grader (alerts, decisions, Edge Statistics, Director entries) uses it:

* The trade ends at the target, at the stop, or at the end of the window,
  whichever comes first. If one bar touches both, the stop came first.
* A stop never fills better than the price that jumped past it.
* GRADE_COST_POINTS is then taken off for the option's spread and fees. The trade
  is a win only if something is left. There is no "scratch".
* Trades whose windows overlap are one trade, because APEX holds one position.

Results made under different rules carry a different ``RULES`` and are never mixed.
"""
from __future__ import annotations

import datetime as dt
import math
import os
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from engine.signal_integrity_guard import finite_number as number


def _setting(name: str, default: float, *, zero_ok: bool = False) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) and (value > 0 or (zero_ok and value == 0)) else default


TARGET_POINTS = _setting("SIGNAL_EVAL_WIN_PTS", 3.0)
STOP_POINTS = _setting("SIGNAL_EVAL_LOSS_PTS", 3.0)
# Round trip, in SPX points: a $0.40 spread plus $0.024 of fees on a 0.52-delta option.
COST_POINTS = _setting("GRADE_COST_POINTS", 0.8, zero_ok=True)
RULES = f"apex.trade_grade.v1:{TARGET_POINTS:g}/{STOP_POINTS:g}/{COST_POINTS:g}"

# An alert arrives just after the bar that made it closes. Up to this many seconds
# late, the minute it arrives in still counts as the first minute of the trade.
ALERT_DELAY_SECONDS = 10


def grade(entry: float, direction: str, path: Sequence[Union[float, Mapping[str, Any]]]) -> Dict[str, Any]:
    """Grade one trade. ``path`` is prices, or bars with o/h/l/c, in time order."""
    if str(direction).upper() not in ("CALL", "PUT", "BULLISH", "BEARISH"):
        raise ValueError("direction must be CALL/BULLISH or PUT/BEARISH")
    sign = 1 if str(direction).upper() in ("CALL", "BULLISH") else -1
    steps: List[Tuple[float, float, float, float]] = []       # open, best, worst, close
    for point in path:
        if isinstance(point, Mapping):
            high, low, close = (float(point[k]) for k in "hlc")
            opened = number(point.get("o"))
        else:
            high = low = close = opened = float(point)
        ends = [(high - entry) * sign, (low - entry) * sign]
        steps.append(((opened if opened is not None else entry - STOP_POINTS * sign) * sign - entry * sign,
                      max(ends), min(ends), (close - entry) * sign))
    if not steps:
        raise ValueError("no prices to grade")
    gross, reason = steps[-1][3], "TIME"
    for opened, best, worst, _ in steps:
        if worst <= -STOP_POINTS:
            gross, reason = min(-STOP_POINTS, opened), "STOP"
            break
        if best >= TARGET_POINTS:
            gross, reason = TARGET_POINTS, "TARGET"
            break
    net = round(gross - COST_POINTS, 4)
    return {"won": net > 0, "net_points": net, "gross_points": round(gross, 4), "exit_reason": reason,
            "mfe": round(max(0.0, *(s[1] for s in steps)), 4), "mae": round(min(0.0, *(s[2] for s in steps)), 4),
            "cost_points": COST_POINTS, "grade_rules": RULES}


def window_bars(start: dt.datetime, bars: Iterable[Mapping[str, Any]],
                minutes: int) -> Tuple[List[Mapping[str, Any]], dt.datetime]:
    """The 1-minute bars of the trade's window, in order, and when the window ends.

    A bar that opens as the window ends belongs to the next minute, so it is out.
    """
    first = start.replace(second=0, microsecond=0)
    if (start - first).total_seconds() > ALERT_DELAY_SECONDS:
        first += dt.timedelta(minutes=1)
    end = first + dt.timedelta(minutes=minutes)
    start_ms, end_ms = first.timestamp() * 1000, end.timestamp() * 1000
    by_minute = {}
    for bar in bars:
        t = number(bar.get("t"))
        if t is not None and start_ms <= t < end_ms and all(number(bar.get(k)) is not None for k in "hlc"):
            by_minute[int(t // 60000)] = bar
    return [by_minute[m] for m in sorted(by_minute)], end


def independent(starts: Sequence[Optional[float]], seconds: float) -> List[bool]:
    """Which trades count, given start times in order: one per window."""
    keep, free_at = [], -math.inf
    for start in starts:
        ok = start is not None and start >= free_at
        keep.append(ok)
        if ok:
            free_at = start + seconds
    return keep


def closed_bars_beyond(bars: Iterable[Mapping[str, Any]], level: float, above: bool, *,
                       now: dt.datetime, minutes: int = 5) -> int:
    """How many of today's most recent closed bars in a row closed beyond ``level``."""
    opened = now.replace(hour=9, minute=30, second=0, microsecond=0).timestamp()
    closes = {number(b.get("t")): number(b.get("c")) for b in bars}
    count = 0
    for t in sorted((t for t in closes if t is not None), reverse=True):
        if t / 1000 < opened:
            break
        if t / 1000 + minutes * 60 > now.timestamp():
            continue                                   # still forming
        close = closes[t]
        if close is None or not (close > level if above else close < level):
            break
        count += 1
    return count
