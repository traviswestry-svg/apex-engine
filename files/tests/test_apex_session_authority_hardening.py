"""Deterministic, broker-free regression tests for APEX session safety."""
import datetime as dt
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from engine.canonical_market_calendar import classify, rth_open, session_schedule
from engine.execution.trade_risk_guard import (
    RiskLimits, entry_window_policy_snapshot, validate_entry, validate_complex_entry,
)

ET = ZoneInfo('America/New_York')


def when(day, time):
    return dt.datetime.fromisoformat(f'{day}T{time}:00').replace(tzinfo=ET)


class TestSessionAuthorityHardening(unittest.TestCase):
    def test_early_close_boundary(self):
        self.assertTrue(rth_open(when('2026-11-27', '12:59')))
        self.assertFalse(rth_open(when('2026-11-27', '13:00')))
        self.assertFalse(rth_open(when('2026-11-27', '15:28')))
        self.assertEqual(session_schedule(when('2026-11-27', '15:28'))['close_et'], '13:00')
        self.assertEqual(classify(when('2026-11-27','15:28'))['reason'], 'EARLY_CLOSE')

    def test_normal_day_and_holidays(self):
        self.assertTrue(rth_open(when('2026-11-30','10:00')))
        self.assertTrue(rth_open(when('2026-11-30','15:59')))
        self.assertFalse(rth_open(when('2026-11-30','16:00')))
        self.assertFalse(rth_open(when('2026-11-26','10:00')))
        self.assertFalse(rth_open(when('2026-11-28','10:00')))
        self.assertFalse(rth_open(when('2028-11-27','10:00')))
        self.assertFalse(rth_open('not a timestamp'))

    def test_new_entry_forged_market_open_refused(self):
        params = dict(contract={'symbol':'SPX','side':'CALL','bid':2.0,'ask':2.1,'quote_age_seconds':1},
                      quantity=1,entry_premium=2.0,stop_premium=1.0)
        decision = validate_entry(**params, session_state='MARKET_OPEN',
                                  now=when('2026-11-27','13:00'))
        self.assertFalse(decision.allow)
        self.assertIn('Exchange calendar', ' '.join(decision.reasons))
        normal_params = {**params, 'contract': {**params['contract'], 'expiration':'2026-11-30',
                          'osi_key':'SPXW261130C06900000', 'strike':6900,
                          'quote_timestamp':'2026-11-30T09:59:59-05:00'}}
        normal = validate_entry(**normal_params, session_state='MARKET_OPEN',
                                now=when('2026-11-30','10:00'))
        self.assertTrue(normal.allow)
        missing = validate_entry(**params, now=when('2026-11-30','10:00'))
        self.assertFalse(missing.allow)

    def test_entry_policy_snapshot_requires_real_calendar(self):
        x = entry_window_policy_snapshot(now=when('2026-11-27','13:00'),
                                         session_state='MARKET_OPEN')
        self.assertFalse(x['calendar_authorized'])
        self.assertFalse(x['entry_window_authorized'])

    def test_complex_strategy_forged_market_open_refused(self):
        class Intent:
            symbol='SPX'
            quantity=1
            legs=()
        d=validate_complex_entry(intent=Intent(), economics={'max_loss':100},
                                 session_state='MARKET_OPEN',
                                 now=when('2026-11-27','13:00'))
        self.assertFalse(d.allow)
        self.assertIn('Exchange calendar', ' '.join(d.reasons))

    def test_entry_calendar_uses_eastern_for_naive_times(self):
        from types import SimpleNamespace

        def leg(action, strike, bid, ask):
            return SimpleNamespace(action=action, side='CALL', strike=strike, expiration='2026-11-30', quantity=1,
                                   osi_key=f'SPXW--261130C0{strike}000', bid=bid, ask=ask, quote_age_seconds=1)
        intent = SimpleNamespace(symbol='SPX', quantity=1, price_effect='NET_DEBIT', limit_price=1.0,
                                 legs=(leg('BUY_OPEN', 6900, 2.0, 2.1), leg('SELL_OPEN', 6910, 1.0, 1.1)))
        params = dict(contract={'symbol':'SPX','side':'CALL','bid':2.0,'ask':2.1,'quote_age_seconds':1},
                      quantity=1, entry_premium=2.0, stop_premium=1.0,
                      session_state='MARKET_OPEN')
        for naive, calendar_open in (
            (dt.datetime(2026, 7, 6, 9, 29), False),
            (dt.datetime(2026, 7, 6, 9, 30), True),
            (dt.datetime(2026, 7, 6, 10, 0), True),
            (dt.datetime(2026, 7, 3, 10, 0), False),
            (dt.datetime(2026, 11, 27, 13, 0), False),
        ):
            for now in (naive, naive.replace(tzinfo=ET),
                        naive.replace(tzinfo=ET).astimezone(dt.timezone.utc)):
                with self.subTest(now=now):
                    local = naive.replace(tzinfo=ET)
                    checked = {**params, 'contract': {**params['contract'], 'expiration':local.date().isoformat(),
                               'osi_key':f'SPXW{local:%y%m%d}C06900000', 'strike':6900,
                               'quote_timestamp':(local-dt.timedelta(seconds=1)).isoformat()}}
                    single = validate_entry(**checked, now=now)
                    complex_entry = validate_complex_entry(
                        intent=intent, economics={'max_loss':100},
                        session_state='MARKET_OPEN', now=now)
                    for decision in (single, complex_entry):
                        self.assertEqual(
                            any('Exchange calendar' in r for r in decision.reasons),
                            not calendar_open)
                        # Calendar authority and the strategy's narrower entry
                        # policy are separate gates.  A 09:30 calendar-open
                        # timestamp is correctly blocked until APEX's 09:35
                        # canonical entry window.
                        if calendar_open and naive.time() >= dt.time(9, 35) and decision is single:
                            self.assertTrue(decision.allow, decision.reasons)
                        if decision is complex_entry:
                            self.assertFalse(decision.allow)
                            self.assertIn("Complex opening risk quarantined", " ".join(decision.reasons))

    def test_app_session_classifier_uses_actual_early_close(self):
        import ast
        from pathlib import Path
        app = Path(__file__).resolve().parents[1] / 'app.py'
        tree = ast.parse(app.read_text())
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                    and n.name == 'session_status')
        env = {'dt':dt, 'now_et':lambda:when('2026-11-27','15:28'),
               'is_market_holiday':lambda n:False}
        exec(compile(ast.Module(body=[node],type_ignores=[]), str(app), 'exec'), env)
        self.assertEqual(env['session_status'](), 'AFTER_HOURS')
        env['now_et'] = lambda:when('2026-11-27','12:59')
        self.assertEqual(env['session_status'](), 'MARKET_OPEN')
        env['now_et'] = lambda:when('2026-11-27','13:00')
        self.assertEqual(env['session_status'](), 'AFTER_HOURS')

    def test_server_state_cannot_be_supplied_by_request(self):
        from pathlib import Path
        p=Path(__file__).resolve().parents[1]/'engine/execution/trade_routes.py'
        s=p.read_text()
        self.assertNotIn('body.get("session_state", "MARKET_OPEN")', s)
        self.assertIn('def _server_spx_session()', s)

    def test_read_only_no_routing_mutation(self):
        from pathlib import Path
        p=Path(__file__).resolve().parents[1]/'engine/execution/trade_routes.py'
        s=p.read_text()
        self.assertIn('APEX_LIVE_ORDER_ROUTING_ENABLED', s)
        self.assertIn('execute_single_leg(', s)
        self.assertIn('execute_complex(', s)

if __name__ == '__main__':
    unittest.main()
