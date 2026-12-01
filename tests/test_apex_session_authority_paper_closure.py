"""Broker-free tests of the future TradersPost opening path and read-only preflight."""
from datetime import datetime
from zoneinfo import ZoneInfo
import pytest

from engine.canonical_market_calendar import rth_open, session_schedule
from engine.execution import traderspost_paper as tp
from engine.execution.paper_order_preflight import inspect

ET = ZoneInfo('America/New_York')

DATA = dict(signal_id='session-test-0001', ticker='SPX', option_type='call',
            action='open', decision_id='decision-1', governance_approved=True,
            human_approved=True, contract_class='SPXW', settlement_type='PM',
            expiration='2026-11-27', strike=5900, ask=3.0, bid=2.9, quantity=1)

def at(day, hhmm):
    return datetime.fromisoformat(f'{day}T{hhmm}:00').replace(tzinfo=ET)

@pytest.mark.parametrize('day,tm', [
    ('2026-11-26','10:00'), ('2026-07-03','10:00'),
    ('2026-11-28','10:00'), ('2027-12-24','10:00'),
    ('2028-11-27','10:00'), ('2026-12-24','13:00'),
    ('2027-11-26','13:00'),
])
def test_holidays_unsupported_and_early_close_do_not_make_paper_signals(day,tm):
    with pytest.raises(ValueError,match='SPX_EXCHANGE_SESSION_CLOSED'):
        tp.make_signal({**DATA,'expiration':'2028-11-27'},clock=at(day,tm))

@pytest.mark.parametrize('day', ['2026-11-27','2026-12-24','2027-11-26'])
def test_verified_halfday_open_until_close(day):
    assert rth_open(at(day,'12:59'))
    assert not rth_open(at(day,'13:00'))
    assert session_schedule(at(day,'11:00'))['close_et'] == '13:00'

def test_calendar_preflight_refuses_holiday_even_if_clock_in_entry_window():
    denied = inspect(clock=at('2026-11-26','10:00'))
    assert denied['checks']['within_entry_window'] is False
    assert 'WITHIN_ENTRY_WINDOW' in denied['blockers']
    permitted = inspect(clock=at('2026-11-27','10:00'))
    assert permitted['checks']['within_entry_window'] is True
    assert permitted['may_send_order'] is False

def test_no_ambiguous_signal_timestamp():
    with pytest.raises(ValueError,match='timezone-aware'):
        tp.make_signal(DATA,clock=datetime(2026,11,27,10,0))

def test_paper_dispatch_stays_blocked_before_sender(monkeypatch,tmp_path):
    monkeypatch.setenv('APEX_TRADERSPOST_MODE','paper')
    monkeypatch.setenv('APEX_TRADERSPOST_PAPER_CONFIRMED','true')
    monkeypatch.setenv('APEX_TRADERSPOST_SEND_ENABLED','true')
    monkeypatch.setenv('APEX_TRADERSPOST_WEBHOOK_URL','https://webhooks.traderspost.io/trading/webhook/uuid/password')
    monkeypatch.setenv('APEX_LIVE_ORDER_ROUTING_ENABLED','false')
    with pytest.raises(ValueError,match='PAPER_EXECUTION_AUTHORITY_NOT_VERIFIED'):
        tp.dispatch(DATA,db_path=tmp_path/'ledger.sqlite',
                    clock=at('2026-11-27','10:00'),
                    sender=lambda req: (_ for _ in ()).throw(AssertionError('network attempted')))
    assert not (tmp_path/'ledger.sqlite').exists()

def test_single_leg_fake_broker_never_called_on_calendar_denial(monkeypatch):
    from unittest.mock import Mock
    from engine.execution.canonical_execution import CanonicalExecutionBoundary
    from engine.execution.broker_interface import OrderIntent
    from engine.execution import trade_risk_guard
    monkeypatch.setattr(trade_risk_guard, 'rth_open', lambda _: False)
    boundary = CanonicalExecutionBoundary()
    broker = Mock(mode='sandbox', trading_enabled=False)
    contract = dict(symbol='SPX',side='CALL',bid=1.0,ask=1.1,quote_age_seconds=1)
    intent = OrderIntent(symbol='SPX',osi_key='SPXW SAMPLE',side='CALL',action='BUY_OPEN',quantity=1,limit_price=1.1,tag='ENTRY')
    boundary.register_preview('held-preview',contract=contract,quantity=1,entry_premium=1.1,stop_premium=0.5,session_state='MARKET_OPEN',intent=intent)
    result = boundary.execute_single_leg(adapter=broker,preview_id='held-preview',intent=intent,contract=contract,quantity=1,entry_premium=1.1,stop_premium=0.5,session_state='MARKET_OPEN',last_order_epoch=None)
    assert result.ok is False
    assert 'Exchange calendar' in ' '.join(result.errors)
    broker.place_order.assert_not_called()

def test_complex_fake_broker_never_called_on_calendar_denial(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from engine.execution.canonical_execution import CanonicalExecutionBoundary
    from engine.execution import trade_risk_guard
    monkeypatch.setattr(trade_risk_guard, 'rth_open', lambda _: False)
    boundary = CanonicalExecutionBoundary()
    broker = Mock(mode='sandbox', trading_enabled=False)
    leg = SimpleNamespace(osi_key='SPXW SAMPLE',bid=1.0,ask=1.1,quote_age_seconds=1)
    intent = SimpleNamespace(symbol='SPX',quantity=1,legs=(leg,leg))
    boundary.register_complex_preview('complex-held',intent=intent,economics={'max_loss':80},session_state='MARKET_OPEN')
    result = boundary.execute_complex(adapter=broker,preview_id='complex-held',intent=intent,economics={'max_loss':80},session_state='MARKET_OPEN',last_order_epoch=None)
    assert result.ok is False
    assert 'Exchange calendar' in ' '.join(result.errors)
    broker.place_complex_order.assert_not_called()
