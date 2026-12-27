"""Is QuantData's gamma map current?

The response carries no time of its own, so two things stand in for one: how long
its content has not changed, and whether the SPX price it was built on is close to
the live one. Outside market hours an old map is normal and nothing is judged.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

MAX_UNCHANGED_SECONDS = 600.0
MAX_PRICE_GAP_PCT = 0.25
LIVE_PRICE_MAX_AGE = 60.0


class GammaFreshness:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock, self._lock = clock, threading.Lock()
        self._last: Tuple[str, float] = ("", 0.0)

    def check(self, data: Any, built_on: Optional[float], live: Mapping[str, Any], *, market_open: bool) -> Dict[str, Any]:
        digest = hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
        now = self._clock()
        with self._lock:
            if digest != self._last[0]:
                self._last = (digest, now)
            unchanged = max(0.0, now - self._last[1])
        reason = None
        price, age = live.get("price"), live.get("age_seconds")
        if market_open and unchanged > MAX_UNCHANGED_SECONDS:
            reason = f"The gamma map has not changed for {unchanged / 60:.0f} minutes; its walls are not used."
        elif market_open and built_on and price and age is not None and age <= LIVE_PRICE_MAX_AGE:
            gap = abs(built_on / price - 1) * 100
            if gap > MAX_PRICE_GAP_PCT:
                reason = (f"The gamma map was built on SPX {built_on:.2f}, but SPX is {price:.2f}; "
                          "its walls are not used.")
        return {"gex_unchanged_seconds": round(unchanged, 1), "stale_reason": reason}
