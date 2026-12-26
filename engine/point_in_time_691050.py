"""Strict point-in-time helpers; no provider calls or execution side effects."""
import datetime as dt
import math
from zoneinfo import ZoneInfo
from engine.canonical_market_calendar import rth_open
ET = ZoneInfo("America/New_York")

def timestamp(value):
    if isinstance(value, dt.datetime):
        result = value
    else:
        try:
            result = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
    return result.astimezone(dt.timezone.utc) if result.utcoffset() is not None else None

def finite(value):
    try:
        result = float(value)
        return result if not isinstance(value, bool) and math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None

def bar_valid(bar):
    vals = [finite(bar.get(k)) for k in ("o", "h", "l", "c")]
    if any(x is None or x <= 0 for x in vals):
        return False
    o,h,l,c = vals
    return l <= min(o,c) <= max(o,c) <= h

def completed_index_bars(bars, now, *, multiplier, max_age=90):
    """Require current RTH, latest expected close and contiguous today's bars."""
    now = timestamp(now)
    if now is None or not rth_open(now) or multiplier <= 0:
        return []
    local = now.astimezone(ET)
    start = local.replace(hour=9, minute=30, second=0, microsecond=0).timestamp()
    step = multiplier * 60
    done = {}
    for b in bars:
        t = finite(b.get("t"))
        if t is None or t/1000+step > now.timestamp() or not bar_valid(b):
            continue
        if t in done and done[t] != b:
            return []
        done[t] = b
    current = sorted(t for t in done if t/1000 >= start)
    if not current or current[0]/1000 != start or any(b-a != step*1000 for a,b in zip(current,current[1:])):
        return []
    age = now.timestamp() - current[-1]/1000 - step
    if not 0 <= age <= min(max_age, step+max_age):
        return []
    if math.floor((now.timestamp()-start)/step) != len(current):
        return []
    return [done[t] for t in sorted(done)]

def forward_minute_window(bars, received_at, now, *, minutes=5):
    """Delayed minute-aligned underlying window. No partial candle or duplicates."""
    recv, clock = timestamp(received_at), timestamp(now)
    if recv is None or clock is None or minutes != 5:
        return []
    start = math.ceil(recv.timestamp()/60)*60000
    expected = set(range(start, start+minutes*60000, 60000))
    if clock.timestamp()*1000 < start+minutes*60000:
        return []
    found = {}
    for row in bars:
        t = finite(row.get("t"))
        if t not in expected:
            continue
        if not bar_valid(row) or (t in found and found[t] != row):
            return []
        if not rth_open(dt.datetime.fromtimestamp(t/1000, dt.timezone.utc)):
            return []
        found[t] = row
    if set(found) != expected:
        return []
    return [found[t] for t in sorted(found)]

def label_available(decision, settled, written, updated, cutoff):
    d,s,w,c = [timestamp(x) for x in (decision,settled,written,cutoff)]
    u = timestamp(updated) if updated is not None else w
    return all(x is not None for x in (d,s,w,u,c)) and d < s <= w <= u <= c
