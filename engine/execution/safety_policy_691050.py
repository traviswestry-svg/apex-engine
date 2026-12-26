"""One conservative, read-only safety profile for APEX 69.10.50.

This release has no broker-connected opening authority. The budget is a
worst-case debit reservation, not a promise that realized losses are capped.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from datetime import datetime
from zoneinfo import ZoneInfo
import os

VERSION = "69.10.50"
OPENING_AUTHORITY = False
LOCK_REASON = "APEX_69_10_50_OPENING_AUTHORITY_QUARANTINED"
ET = ZoneInfo("America/New_York")

def number(value):
    if isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None

def _bounded(name, default, maximum):
    value = number(os.getenv(name, str(default)))
    if value is None or not 0 < value <= Decimal(str(maximum)):
        raise ValueError("INVALID_POLICY:" + name)
    return value

@dataclass(frozen=True)
class SafetyPolicy:
    max_trade_debit: Decimal
    max_daily_loss: Decimal
    max_contracts: int = 1
    max_open_positions: int = 1
    max_daily_trades: int = 3
    max_hold_seconds: int = 300
    cooldown_seconds: int = 900

    @classmethod
    def from_env(cls):
        # Existing $2,000 configuration is an outer ceiling; the supervised
        # $1,500 profile is tighter. A smaller explicitly configured cap wins.
        trade = min(_bounded("TRADE_MAX_RISK_PER_TRADE", 2000, 2000), Decimal("1500"))
        day = _bounded("TRADE_MAX_DAILY_LOSS", 1000, 1000)
        count = _bounded("TRADE_MAX_TRADES_PER_DAY", 3, 3)
        hold = _bounded("TRADE_MAX_HOLD_SEC", 300, 300)
        cooldown = _bounded("TRADE_COOLDOWN_SEC", 900, 86400)
        if any(x != x.to_integral_value() for x in (count, hold, cooldown)) or cooldown < 900:
            raise ValueError("INVALID_INTEGER_OR_COOLDOWN_POLICY")
        return cls(trade, day, max_daily_trades=int(count), max_hold_seconds=int(hold),
                   cooldown_seconds=int(cooldown))

    def budget(self, *, proposed, daily_realized_pnl, reserved_exposure, trades_today, open_positions):
        vals = [number(x) for x in (proposed, daily_realized_pnl, reserved_exposure, trades_today, open_positions)]
        if any(x is None for x in vals):
            return ("UNVERIFIED_RISK_INPUT",)
        risk, pnl, reserve, trades, positions = vals
        if (risk <= 0 or reserve < 0 or trades < 0 or positions < 0
                or trades != trades.to_integral_value() or positions != positions.to_integral_value()):
            return ("INVALID_RISK_INPUT",)
        remaining = max(Decimal(0), self.max_daily_loss - max(Decimal(0), -pnl) - reserve)
        reasons = []
        if risk > min(self.max_trade_debit, remaining): reasons.append("REMAINING_DAILY_RISK_EXCEEDED")
        if trades >= self.max_daily_trades: reasons.append("DAILY_TRADE_LIMIT")
        if positions >= self.max_open_positions: reasons.append("OPEN_POSITION_LIMIT")
        return tuple(reasons)

def exit_due(first_fill_at, now, max_hold_seconds=300):
    """Pure watchdog decision (does not place orders). Unknown fill time escalates."""
    if not isinstance(now, datetime) or now.utcoffset() is None:
        return "CLOCK_UNVERIFIED"
    if not isinstance(first_fill_at, datetime) or first_fill_at.utcoffset() is None or first_fill_at > now:
        return "FILL_TIME_UNVERIFIED"
    local = now.astimezone(ET)
    if (local.hour, local.minute) >= (11, 55) or local.date() != first_fill_at.astimezone(ET).date():
        return "SESSION_FLATTEN_DUE"
    if (now.timestamp() - first_fill_at.timestamp()) >= max_hold_seconds:
        return "MAX_HOLD_DUE"
    return None
