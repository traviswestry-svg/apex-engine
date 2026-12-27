"""TradingView webhook guard: action routing, bar freshness and idempotency.

Why this exists
---------------
/tv_signal used to read only ``side`` and ignore ``action``.  The Trade Director
Pine script sends EXIT, TAKE_PROFIT_n, MOVE_STOP_BREAKEVEN and ADD with the side
of the position being managed, so an EXIT for a call was treated as a new CALL
entry.  Re-sent alerts and alerts for old bars were also accepted as new.

Only an ENTRY classification may reach the entry pipeline.  This module holds no
execution authority and never raises for malformed payload content; it returns a
rejection instead.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Mapping, Optional
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

ENTRY = "ENTRY"
MANAGEMENT = "MANAGEMENT"
REJECT = "REJECT"

# Unknown actions are rejected, never guessed.
_ENTRY_ACTIONS = {"ENTER_CALL": "CALL", "ENTER_PUT": "PUT", "ENTER": None}
_MANAGEMENT_ACTIONS = frozenset({
    "EXIT", "EXIT_CALL", "EXIT_PUT", "ADD", "ADD_CALL", "ADD_PUT",
    "MOVE_STOP_BREAKEVEN", "TAKE_PROFIT_1", "TAKE_PROFIT_2", "TAKE_PROFIT_3",
})
EXIT_ACTIONS = frozenset({"EXIT", "EXIT_CALL", "EXIT_PUT"})
_SIDES = ("CALL", "PUT")

# Used when a script sends no usable timeframe.
UNKNOWN_BAR_SECONDS = 900
FUTURE_TOLERANCE_SECONDS = 10
# Longest chart bar an entry may come from. A daily bar "closes" at midnight, so
# hours-old alerts from a daily chart used to pass as fresh.
MAX_ENTRY_BAR_SECONDS = 900
# Without a bar time, identical payloads inside this window are one alert.
# TradingView re-sends a failed delivery within about 15 seconds.
NO_BAR_TIME_DEDUPE_SECONDS = 60
# A claim this old whose processing never finished may be taken over.
CLAIM_TIMEOUT_SECONDS = 120
RETENTION_DAYS = 30


@dataclass
class Classification:
    kind: str
    action: str = ""
    side: str = ""
    reason: str = ""
    http_status: int = 200
    bar_time: Optional[dt.datetime] = None
    bar_age_seconds: Optional[float] = None
    warnings: list = field(default_factory=list)


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def parse_bar_time(value: Any) -> Optional[dt.datetime]:
    """Parse epoch seconds/ms or ISO text to aware UTC. Naive text is ET."""
    raw = _text(value)
    if not raw:
        return None
    try:
        number = float(raw)
        if not math.isfinite(number) or number <= 0:
            return None
        if number >= 1e11:
            number /= 1000.0
        return dt.datetime.fromtimestamp(number, dt.timezone.utc)
    except ValueError:
        pass
    except (OverflowError, OSError):
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ET)
    return parsed.astimezone(dt.timezone.utc)


def timeframe_seconds(value: Any) -> Optional[int]:
    """TradingView timeframe.period to seconds ("5", "30S", "1T", "D", "1W")."""
    match = re.fullmatch(r"(\d*)([A-Z]?)", _text(value).upper())
    if not match or not (match.group(1) or match.group(2)):
        return None
    count = int(match.group(1) or 1)
    unit = {"": 60, "S": 1, "T": 0, "H": 3600, "D": 86400, "W": 604800, "M": 2678400}.get(match.group(2))
    return None if unit is None else count * unit


def classify(payload: Mapping[str, Any], *, now: dt.datetime,
             max_bar_age_seconds: float) -> Classification:
    """Decide whether an authenticated alert is an entry, management or invalid."""
    action = _text(payload.get("action")).upper()
    raw_side = _text(payload.get("signal") or payload.get("side")).upper()
    side = raw_side if raw_side in _SIDES else ""

    if not action:
        # Guessing "entry" is how exits once became entries.
        return Classification(REJECT, side=side, reason="ACTION_MISSING", http_status=422)
    elif action in _ENTRY_ACTIONS:
        implied = _ENTRY_ACTIONS[action]
        if raw_side and not side:
            return Classification(REJECT, action, reason="SIDE_MUST_BE_CALL_OR_PUT", http_status=422)
        if implied and side and implied != side:
            return Classification(REJECT, action, side, "ACTION_SIDE_CONFLICT", 422)
        side = side or implied or ""
        if not side:
            return Classification(REJECT, action, reason="SIDE_MUST_BE_CALL_OR_PUT", http_status=422)
        kind, warnings = ENTRY, []
    elif action in _MANAGEMENT_ACTIONS:
        implied = action.rsplit("_", 1)[-1]
        side = side or (implied if implied in _SIDES else "")
        kind, warnings = MANAGEMENT, []
    else:
        return Classification(REJECT, action, side, "UNKNOWN_ACTION", 422)

    result = Classification(kind, action, side, warnings=warnings)

    raw_bar = payload.get("bar_time")
    if _text(raw_bar):
        bar = parse_bar_time(raw_bar)
        if bar is None:
            result.kind, result.reason, result.http_status = REJECT, "BAR_TIME_UNPARSEABLE", 422
            return result
        now_utc = now.astimezone(dt.timezone.utc)
        duration = timeframe_seconds(payload.get("timeframe"))
        if kind == ENTRY and (duration is None or duration > MAX_ENTRY_BAR_SECONDS):
            result.kind, result.reason, result.http_status = REJECT, "TIMEFRAME_NOT_SUPPORTED", 422
            return result
        if duration is None:
            duration = UNKNOWN_BAR_SECONDS
            result.warnings.append("TIMEFRAME_UNKNOWN")
        result.bar_time = bar
        # Pine's ``time`` is the bar OPEN, so age runs from the bar close.
        age = (now_utc - bar).total_seconds() - duration
        result.bar_age_seconds = round(age, 1)
        if (bar - now_utc).total_seconds() > FUTURE_TOLERANCE_SECONDS:
            result.kind, result.reason, result.http_status = REJECT, "BAR_TIME_IN_FUTURE", 422
            return result
        # Late management messages are still logged; they cannot open risk.
        if kind == ENTRY and age > max_bar_age_seconds:
            result.kind, result.reason, result.http_status = REJECT, "STALE_BAR", 409
            return result
    elif kind == ENTRY:
        result.kind, result.reason, result.http_status = REJECT, "BAR_TIME_MISSING", 422
        return result
    else:
        result.warnings.append("BAR_TIME_MISSING_FRESHNESS_UNVERIFIED")

    if kind == ENTRY:
        try:
            price = float(payload.get("price") if payload.get("price") is not None else payload.get("close"))
        except (TypeError, ValueError):
            price = 0.0
        if not math.isfinite(price) or price <= 0:
            result.kind, result.reason, result.http_status = REJECT, "PRICE_MISSING_OR_INVALID", 422
    return result


def event_key(payload: Mapping[str, Any], item: Classification) -> str:
    """Stable identity for one alert. The webhook secret is never included."""
    if item.bar_time is not None:
        identity: Any = [
            _text(payload.get("strategy_id") or payload.get("source") or payload.get("system")).upper(),
            _text(payload.get("ticker")).upper(), _text(payload.get("timeframe")).upper(),
            item.bar_time.isoformat(), item.action, item.side,
        ]
    else:
        identity = {str(k): v for k, v in payload.items() if k != "secret"}
    body = json.dumps(identity, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class WebhookEventStore:
    """Durable claim table. Falls back to process memory if SQLite is down."""

    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect
        self._lock = threading.Lock()
        self._ready = False
        self._memory: Dict[str, float] = {}

    def _prepare(self, conn: Any) -> None:
        if self._ready:
            return
        conn.execute("""CREATE TABLE IF NOT EXISTS tv_webhook_events (
            event_key TEXT PRIMARY KEY, received_epoch REAL NOT NULL, received_at TEXT NOT NULL,
            kind TEXT NOT NULL, action TEXT, side TEXT, ticker TEXT, bar_time TEXT,
            has_bar_time INTEGER NOT NULL, status TEXT NOT NULL, duplicates INTEGER NOT NULL DEFAULT 0)""")
        conn.commit()
        self._ready = True

    def claim(self, key: str, item: Classification, *, ticker: str, now: dt.datetime) -> bool:
        """True when the caller owns this alert; False when it is a duplicate."""
        epoch = now.timestamp()
        with self._lock:
            try:
                conn = self._connect()
                try:
                    self._prepare(conn)
                    conn.execute("BEGIN IMMEDIATE")
                    row = conn.execute(
                        "SELECT received_epoch,status,has_bar_time FROM tv_webhook_events WHERE event_key=?",
                        (key,)).fetchone()
                    if row is not None:
                        age = epoch - float(row[0])
                        abandoned = row[1] == "PROCESSING" and age > CLAIM_TIMEOUT_SECONDS
                        expired = not row[2] and age > NO_BAR_TIME_DEDUPE_SECONDS
                        if not (abandoned or expired):
                            conn.execute("UPDATE tv_webhook_events SET duplicates=duplicates+1 WHERE event_key=?", (key,))
                            conn.commit()
                            return False
                    conn.execute(
                        "INSERT OR REPLACE INTO tv_webhook_events VALUES(?,?,?,?,?,?,?,?,?,?,0)",
                        (key, epoch, now.astimezone(dt.timezone.utc).isoformat(), item.kind, item.action,
                         item.side, ticker, item.bar_time.isoformat() if item.bar_time else None,
                         1 if item.bar_time else 0, "PROCESSING"))
                    conn.execute("DELETE FROM tv_webhook_events WHERE received_epoch<?",
                                 (epoch - RETENTION_DAYS * 86400,))
                    conn.commit()
                    return True
                finally:
                    conn.close()
            except Exception as exc:
                print(f"TV WEBHOOK dedupe store unavailable, using memory: {type(exc).__name__}", flush=True)
                self._memory = {k: v for k, v in self._memory.items() if epoch - v < 86400}
                seen = self._memory.get(key)
                if seen is not None and (item.bar_time or epoch - seen <= NO_BAR_TIME_DEDUPE_SECONDS):
                    return False
                self._memory[key] = epoch
                return True

    def finish(self, key: str) -> None:
        self._write("UPDATE tv_webhook_events SET status='DONE' WHERE event_key=?", key)

    def release(self, key: str) -> None:
        """Undo a claim after a processing failure so a re-send is accepted."""
        with self._lock:
            self._memory.pop(key, None)
        self._write("DELETE FROM tv_webhook_events WHERE event_key=?", key)

    def _write(self, sql: str, key: str) -> None:
        try:
            conn = self._connect()
            try:
                conn.execute(sql, (key,))
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            print(f"TV WEBHOOK dedupe store write failed: {type(exc).__name__}", flush=True)
