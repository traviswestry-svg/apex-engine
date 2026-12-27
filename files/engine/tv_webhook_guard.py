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

from engine.canonical_market_calendar import rth_open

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
FUTURE_TOLERANCE_SECONDS = 60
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
    """Parse epoch seconds/ms or offset-aware ISO text; reject ambiguous wall time."""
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
        return None  # ambiguous wall time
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
        return Classification(REJECT, reason="ACTION_REQUIRED", http_status=422)
    elif action in _ENTRY_ACTIONS:
        implied = _ENTRY_ACTIONS[action]
        if raw_side and not side:
            return Classification(REJECT, action, reason="SIDE_MUST_BE_CALL_OR_PUT", http_status=422)
        if implied and side and implied != side:
            return Classification(REJECT, action, side, "ACTION_SIDE_CONFLICT", 422)
        side = side or implied or ""
        if not side:
            return Classification(REJECT, action, reason="SIDE_MUST_BE_CALL_OR_PUT", http_status=422)
        action = f"ENTER_{side}"
        kind, warnings = ENTRY, []
    elif action in _MANAGEMENT_ACTIONS:
        implied = action.rsplit("_", 1)[-1]
        if (raw_side and not side) or (implied in _SIDES and side and implied != side):
            return Classification(REJECT, action, side, "ACTION_SIDE_CONFLICT", 422)
        side = side or (implied if implied in _SIDES else "")
        if not side:
            return Classification(REJECT, action, reason="SIDE_REQUIRED", http_status=422)
        kind, warnings = MANAGEMENT, []
    else:
        return Classification(REJECT, action, side, "UNKNOWN_ACTION", 422)

    result = Classification(kind, action, side, warnings=warnings)

    def reject(reason, status=422):
        result.kind, result.reason, result.http_status = REJECT, reason, status
        return result

    if now.utcoffset() is None:
        return reject("CLOCK_UNVERIFIED")
    bar = parse_bar_time(payload.get("bar_time"))
    if bar is None:
        return reject("EXPLICIT_BAR_TIME_REQUIRED")
    duration = timeframe_seconds(payload.get("timeframe"))
    if not duration or duration != 300:
        return reject("ONLY_FIVE_MINUTE_ALERTS")
    if bar.timestamp() % duration != 0:
        return reject("BAR_TIME_NOT_ALIGNED")
    if canonical_ticker(payload.get("ticker")) != "SPX":
        return reject("UNREGISTERED_TICKER")
    if _text(payload.get("strategy_id")).upper() not in {"SPX_EXECUTION_TRIGGER_V3", "SPX_TRADE_DIRECTOR_V4_1"}:
        return reject("UNREGISTERED_STRATEGY")
    if _text(payload.get("source")).upper() != "TRADINGVIEW_PINE":
        return reject("UNREGISTERED_SOURCE")
    close = bar + dt.timedelta(seconds=duration)
    supplied_close = payload.get("bar_close_time")
    if supplied_close is not None and parse_bar_time(supplied_close) != close:
        return reject("BAR_CLOSE_MISMATCH")
    result.bar_time = bar
    age = (now - close).total_seconds()
    result.bar_age_seconds = round(age, 1)
    if age < 0:
        return reject("BAR_NOT_CLOSED")
    if not math.isfinite(max_bar_age_seconds) or max_bar_age_seconds <= 0:
        return reject("INVALID_FRESHNESS_CONFIG", 503)
    if age > min(max_bar_age_seconds, 90):
        return reject("STALE_BAR", 409)
    if kind == ENTRY:
        local = close.astimezone(ET)
        current = now.astimezone(ET)
        if (not rth_open(close) or not rth_open(now)
            or local.date() != current.date()
            or not (9*60+35 <= local.hour*60+local.minute < 11*60+30)
            or not (9*60+35 <= current.hour*60+current.minute < 11*60+30)):
            return reject("ENTRY_WINDOW_CLOSED", 409)
    if kind == ENTRY:
        try:
            raw_price = payload.get("price") if payload.get("price") is not None else payload.get("close")
            price = 0 if isinstance(raw_price, bool) else float(raw_price)
        except (TypeError, ValueError):
            price = 0.0
        if not math.isfinite(price) or price <= 0:
            result.kind, result.reason, result.http_status = REJECT, "PRICE_MISSING_OR_INVALID", 422
    return result


def canonical_ticker(value: Any) -> str:
    symbol = _text(value).upper()
    return "SPX" if symbol in {"SPX", "I:SPX", "SP:SPX", "TVC:SPX", "CBOE:SPX"} else symbol


def event_key(payload: Mapping[str, Any], item: Classification) -> str:
    """Stable identity for one alert. The webhook secret is never included."""
    if item.bar_time is not None:
        identity: Any = [
            _text(payload.get("strategy_id") or payload.get("source") or payload.get("system")).upper(),
            canonical_ticker(payload.get("ticker")), timeframe_seconds(payload.get("timeframe")),
            item.bar_time.isoformat(), item.action, item.side,
        ]
    else:
        identity = {str(k): v for k, v in payload.items() if k != "secret"}
    body = json.dumps(identity, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class WebhookStoreUnavailable(RuntimeError):
    pass


class WebhookEventStore:
    """Durable claim table. Storage failure and uncertain processing fail closed."""

    def __init__(self, connect: Callable[[], Any]) -> None:
        self._connect = connect
        self._lock = threading.Lock()

    def _prepare(self, conn: Any) -> None:
        conn.execute("""CREATE TABLE IF NOT EXISTS tv_webhook_events (
            event_key TEXT PRIMARY KEY, received_epoch REAL NOT NULL, received_at TEXT NOT NULL,
            kind TEXT NOT NULL, action TEXT, side TEXT, ticker TEXT, bar_time TEXT,
            has_bar_time INTEGER NOT NULL, status TEXT NOT NULL, duplicates INTEGER NOT NULL DEFAULT 0)""")
        conn.commit()

    def claim(self, key: str, item: Classification, *, ticker: str, now: dt.datetime) -> bool:
        """True when the caller owns this alert; False when it is a duplicate."""
        epoch = now.timestamp()
        with self._lock:
            try:
                conn = self._connect()
                try:
                    conn.execute("PRAGMA synchronous=FULL")
                    self._prepare(conn)
                    conn.execute("BEGIN IMMEDIATE")
                    row = conn.execute(
                        "SELECT received_epoch,status,has_bar_time FROM tv_webhook_events WHERE event_key=?",
                        (key,)).fetchone()
                    if row is not None:
                        conn.execute("UPDATE tv_webhook_events SET duplicates=duplicates+1 WHERE event_key=?", (key,))
                        conn.commit()
                        return False
                    conn.execute(
                        "INSERT INTO tv_webhook_events VALUES(?,?,?,?,?,?,?,?,?,?,0)",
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
                raise WebhookStoreUnavailable("DURABLE_CLAIM_UNAVAILABLE") from exc

    def finish(self, key: str) -> None:
        self._write("UPDATE tv_webhook_events SET status='DONE' WHERE event_key=?", key)

    def release(self, key: str) -> None:
        """Quarantine ambiguous results; never release for automatic replay."""
        self._write("UPDATE tv_webhook_events SET status='FAILED_UNCERTAIN' WHERE event_key=?", key)

    def _write(self, sql: str, key: str) -> None:
        try:
            conn = self._connect()
            try:
                conn.execute("PRAGMA synchronous=FULL")
                cursor = conn.execute(sql, (key,))
                if cursor.rowcount != 1:
                    raise WebhookStoreUnavailable("CLAIM_MISSING")
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            raise WebhookStoreUnavailable("DURABLE_STATUS_UNAVAILABLE") from exc

    def status(self, key: str) -> str:
        try:
            conn = self._connect()
            try:
                row = conn.execute("SELECT status FROM tv_webhook_events WHERE event_key=?", (key,)).fetchone()
                if row is None:
                    raise WebhookStoreUnavailable("CLAIM_MISSING")
                return str(row[0])
            finally:
                conn.close()
        except Exception as exc:
            raise WebhookStoreUnavailable("DURABLE_STATUS_UNAVAILABLE") from exc
