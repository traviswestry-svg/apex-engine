"""The SPX index price with the provider's own time, straight from Polygon.

It does not depend on the dashboard having been opened, and its age is always the
age of the price itself, never of the request.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional

_URL = "https://api.polygon.io/v3/snapshot"


def _positive(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number < float("inf") else None


class SpxQuote:
    def __init__(self, get_json: Callable[..., Optional[dict]],
                 minute_bars: Callable[[], List[dict]], *, cache_seconds: float = 5.0,
                 clock: Callable[[], float] = time.time) -> None:
        self._get_json, self._minute_bars = get_json, minute_bars
        self._cache_seconds, self._clock = cache_seconds, clock
        self._lock = threading.Lock()
        self._cached: Dict[str, Any] = {}
        self._checked = float("-inf")
        self._snapshot_failed = float("-inf")

    def get(self, *, minute_bars: bool = True) -> Dict[str, Any]:
        """{"price", "age_seconds", "source"}; empty when Polygon has no SPX price.

        ``minute_bars=False`` skips the slower second source, for callers that load
        order quotes and cannot wait for it.
        """
        with self._lock:
            now = self._clock()
            if not self._cached or not 0 <= now - self._checked < self._cache_seconds:
                found = None
                if not 0 <= now - self._snapshot_failed < 30:
                    found = self._snapshot()
                    if found is None:
                        self._snapshot_failed = now
                if found is None and minute_bars:
                    found = self._last_bar(now)
                self._cached, self._checked = found or {}, now
            if not self._cached:
                return {}
            return {"price": self._cached["price"], "source": self._cached["source"],
                    "age_seconds": round(max(0.0, now - self._cached["at"]), 1)}

    def _snapshot(self) -> Optional[Dict[str, Any]]:
        try:
            data = self._get_json(_URL, {"ticker.any_of": "I:SPX"}, timeout=5) or {}
            for row in data.get("results") or []:
                price, at = _positive(row.get("value")), _positive(row.get("last_updated"))
                if row.get("ticker") == "I:SPX" and price and at:
                    return {"price": price, "at": at / 1e9, "source": "polygon_index_snapshot"}
        except Exception:
            pass
        return None

    def _last_bar(self, now: float) -> Optional[Dict[str, Any]]:
        """Some plans return no index snapshot; the last 1-minute close stands in."""
        try:
            for bar in reversed(self._minute_bars() or []):
                price, start = _positive(bar.get("c")), _positive(bar.get("t"))
                if price and start:
                    return {"price": price, "at": min(now, start / 1000 + 60), "source": "polygon_minute_bar"}
        except Exception:
            pass
        return None
