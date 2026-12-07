"""APEX Extended Market Session Compatibility v1 — observation-only classification.

No authorization, order routing, scanner scheduling, provider availability, or
indicator aggregation is changed by this module. Classification uses published
standard hours, not live halt/order-book status. Holidays and anomalous sessions
are conservatively marked closed/unverified; never use this as a trade permit.
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

from engine.canonical_market_calendar import session_schedule, rth_open

ET = ZoneInfo('America/New_York')
VERSION = 'extended-market-session-compatibility.v1'
LAUNCH = dt.date(2026, 12, 6)
_SUPPORTED = frozenset({'NASDAQ_EQUITY', 'NYSE_ARCA_EQUITY', 'SPX', 'SPXW', 'ES', 'MES'})


def _aware(value: Any) -> dt.datetime:
    if isinstance(value, dt.datetime):
        result = value
    elif isinstance(value, str):
        result = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    else:
        raise ValueError('explicit timezone-aware datetime required')
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError('ambiguous timezone — calendar classification refused')
    return result.astimezone(ET)


def _trading_day(day: dt.date) -> bool:
    at_noon = dt.datetime.combine(day, dt.time(12), tzinfo=ET)
    return bool(session_schedule(at_noon)['trading_day'])


def _minutes(t: dt.datetime) -> int:
    return 60*t.hour + t.minute


def classify_market(instrument: str, observed_at: Any) -> dict:
    """Describe a venue-specific session, never return an execution permission.

    SPX GTH holidays/early-close adjacency and ES holiday schedules are not
    independently maintained here; they remain unverified, even if trading
    actually takes place. Provider trade/quote coverage requires separate proof.
    """
    symbol = str(instrument).upper().strip()
    if symbol not in _SUPPORTED:
        raise ValueError('instrument/venue not supported; no inferred session')
    when = _aware(observed_at)
    day, minute = when.date(), _minutes(when)
    schedule = session_schedule(when)
    session = 'CLOSED'
    trade_date = day
    authority = 'SCHEDULE_ONLY_NOT_LIVE_EXCHANGE_STATUS'
    is_equity = symbol.endswith('_EQUITY')
    supported = schedule['calendar_supported']

    if not supported:
        session = 'CALENDAR_UNSUPPORTED'
    elif is_equity:
        if day < LAUNCH:
            # This release explicitly models the new hours only; prelaunch
            # equity extended sessions are left unchanged/unverified.
            session = 'PRELAUNCH_UNVERIFIED'
        elif minute >= 21*60:
            trade_date = day + dt.timedelta(days=1)
            if _trading_day(trade_date):
                session = 'EQUITY_OVERNIGHT'
        elif minute < 4*60:
            if _trading_day(day):
                session = 'EQUITY_OVERNIGHT'
        elif _trading_day(day):
            if 4*60 <= minute < 9*60+30:
                session = 'EQUITY_PREMARKET'
            elif 9*60+30 <= minute < 16*60:
                session = 'EQUITY_RTH' if rth_open(when) else 'EXCHANGE_SCHEDULE_UNVERIFIED'
            elif 16*60 <= minute < 20*60:
                # Holiday and half-day schedules vary; do not assert a late
                # session for days with an early RTH close.
                session = ('EQUITY_AFTER_HOURS' if not schedule['early_close']
                           else 'EXCHANGE_SCHEDULE_UNVERIFIED')
        # 20:00–21:00 is the maintenance gap; weekends naturally stay closed.
    elif symbol in ('SPX', 'SPXW'):
        # SPXW expiring series stops at 16:00 ET (13:00 on half days).
        # Do not conflate extended Cboe index-option hours with 0DTE entry.
        if rth_open(when):
            session = 'SPX_RTH'
        elif 9*60+25 <= minute < 9*60+30:
            session = 'SPX_SESSION_BREAK' if _trading_day(day) else 'CLOSED'
        elif minute >= 20*60+15:
            trade_date = day + dt.timedelta(days=1)
            if _trading_day(trade_date) and (_trading_day(day) or day.weekday() == 6):
                session = 'SPX_GTH_CONTEXT'
            elif _trading_day(trade_date):
                session = 'SPX_GTH_HOLIDAY_UNVERIFIED'
        elif minute < 9*60+25:
            if _trading_day(day) and (_trading_day(day - dt.timedelta(days=1)) or day.weekday() == 0):
                session = 'SPX_GTH_CONTEXT'
            elif _trading_day(day):
                # On Sundays, holiday evenings and other exceptions, Cboe GTH
                # exists but has nuanced holiday hours: no universal assertion.
                session = 'SPX_GTH_HOLIDAY_UNVERIFIED'
        elif _trading_day(day) and not schedule['early_close']:
            if 16*60 <= minute < 17*60:
                session = 'SPX_POST_RTH_CONTEXT_UNVERIFIED'
        elif schedule['early_close'] and minute >= 13*60:
            session = 'SPX_EARLY_CLOSED'
    else:
        # Globex weekly/daily template only. Holiday special sessions and
        # maintenance changes are not validated and must not authorize orders.
        if minute >= 18*60:
            trade_date = day + dt.timedelta(days=1)
        if (day.weekday() == 6 and minute >= 18*60 or
                day.weekday() in (0, 1, 2, 3) and (minute < 17*60 or minute >= 18*60) or
                day.weekday() == 4 and minute < 17*60):
            if _trading_day(trade_date) and (_trading_day(day) or (day.weekday() == 6 and minute >= 18*60)):
                session = 'FUTURES_GLOBEX_INDICATIVE'
            else:
                session = 'FUTURES_HOLIDAY_UNVERIFIED'
        elif day.weekday() == 6 and minute >= 18*60:
            session = 'FUTURES_HOLIDAY_UNVERIFIED'

    # No result from this module is an authorization, including RTH.
    return {
        'schema': VERSION, 'instrument': symbol,
        'observed_at_et': when.isoformat(),
        'trade_date_et': trade_date.isoformat(), 'session': session,
        'session_is_extended': session in ('EQUITY_OVERNIGHT', 'EQUITY_PREMARKET',
            'EQUITY_AFTER_HOURS', 'SPX_GTH_CONTEXT', 'SPX_POST_RTH_CONTEXT_UNVERIFIED',
            'FUTURES_GLOBEX_INDICATIVE'),
        'canonical_rth_open': bool(rth_open(when)) if symbol in ('SPX','SPXW') else None,
        'provider_coverage_verified': False, 'live_halt_status_verified': False,
        'execution_authority': False, 'decision_authority': False,
        'calendar_scope': schedule['calendar_scope'], 'authority': authority,
    }


def classify_all(observed_at: Any) -> dict:
    t = _aware(observed_at)
    return {'schema': VERSION, 'read_only': True, 'execution_authority': False,
            'observed_at_et': t.isoformat(),
            'markets': {name: classify_market(name, t) for name in
                        ('NASDAQ_EQUITY','NYSE_ARCA_EQUITY','SPXW','ES')},
            'limitations': ['Schedule templates are not live exchange status',
                'Holiday/special sessions require maintained exchange-specific calendars',
                'Provider coverage and overnight order flow are not verified',
                'Existing execution/strategy windows are unchanged']}


def partition_bars_by_session(bars: Iterable[Mapping], *, instrument: str,
                              timestamp_key: str = 'timestamp') -> dict:
    """Read-only explicit segregation for downstream VWAP/profile/CVD pipelines.

    Each bar must have an aware timestamp; do not silently coerce untagged data
    into RTH. The caller must opt in to consumption; no current indicators are
    modified by this utility. The returned bar copies include original fields.
    """
    partitions = defaultdict(list)
    for bar in bars:
        if not isinstance(bar, Mapping) or timestamp_key not in bar:
            raise ValueError('unattributed market bar rejected')
        context = classify_market(instrument, bar[timestamp_key])
        label = (context['trade_date_et'], context['session'])
        partitions[label].append({**bar, '_apex_session': context['session'],
                                  '_apex_trade_date_et': context['trade_date_et'],
                                  '_apex_session_authority': VERSION})
    return dict(partitions)
