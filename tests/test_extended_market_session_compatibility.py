"""Observation-only 23/5 compatibility tests; broker integration unaffected."""
import datetime as dt
import unittest
from zoneinfo import ZoneInfo
from engine.extended_market_session_compatibility import (
    classify_market, classify_all, partition_bars_by_session,
)
from engine.canonical_market_calendar import rth_open
ET = ZoneInfo('America/New_York')


def at(value):
    return dt.datetime.fromisoformat(value).replace(tzinfo=ET)


class ExtendedSessionCompatibilityTests(unittest.TestCase):
    def check(self, product, timestamp, expected, date=None):
        x=classify_market(product, at(timestamp))
        self.assertEqual(x['session'], expected, x)
        if date:
            self.assertEqual(x['trade_date_et'], date)
        self.assertFalse(x['execution_authority'])
        self.assertFalse(x['provider_coverage_verified'])

    def test_nasdaq_23_5_launch_and_sunday_trade_date(self):
        self.check('NASDAQ_EQUITY','2026-12-06T20:59','CLOSED')
        self.check('NASDAQ_EQUITY','2026-12-06T21:00','EQUITY_OVERNIGHT','2026-12-07')
        self.check('NASDAQ_EQUITY','2026-12-07T03:59','EQUITY_OVERNIGHT')
        self.check('NASDAQ_EQUITY','2026-12-07T04:00','EQUITY_PREMARKET')
        self.check('NASDAQ_EQUITY','2026-12-07T09:29','EQUITY_PREMARKET')
        self.check('NASDAQ_EQUITY','2026-12-07T09:30','EQUITY_RTH')
        self.check('NASDAQ_EQUITY','2026-12-07T16:00','EQUITY_AFTER_HOURS')
        self.check('NASDAQ_EQUITY','2026-12-07T20:00','CLOSED')
        self.check('NASDAQ_EQUITY','2026-12-07T21:00','EQUITY_OVERNIGHT','2026-12-08')

    def test_nyse_arca_and_weekends(self):
        self.check('NYSE_ARCA_EQUITY','2026-12-06T21:00','EQUITY_OVERNIGHT','2026-12-07')
        self.check('NYSE_ARCA_EQUITY','2026-12-11T19:59','EQUITY_AFTER_HOURS')
        self.check('NYSE_ARCA_EQUITY','2026-12-11T21:00','CLOSED')
        self.check('NYSE_ARCA_EQUITY','2026-12-12T10:00','CLOSED')

    def test_holiday_and_half_day_boundaries(self):
        self.check('NASDAQ_EQUITY','2026-12-24T12:59','EQUITY_RTH')
        self.check('NASDAQ_EQUITY','2026-12-24T13:00','EXCHANGE_SCHEDULE_UNVERIFIED')
        self.check('NASDAQ_EQUITY','2026-12-24T21:30','CLOSED')
        self.check('NASDAQ_EQUITY','2026-12-25T10:00','CLOSED')
        self.check('NASDAQ_EQUITY','2026-12-27T21:30','EQUITY_OVERNIGHT','2026-12-28')
        self.check('NASDAQ_EQUITY','2027-12-24T10:00','CLOSED')

    def test_spx_gth_without_execution_authority(self):
        self.check('SPXW','2026-12-06T20:15','SPX_GTH_CONTEXT','2026-12-07')
        self.check('SPXW','2026-12-07T09:24','SPX_GTH_CONTEXT')
        self.check('SPXW','2026-12-07T09:25','SPX_SESSION_BREAK')
        self.check('SPXW','2026-12-07T09:30','SPX_RTH')
        self.check('SPXW','2026-11-27T12:59','SPX_RTH')
        self.check('SPXW','2026-11-27T13:00','SPX_EARLY_CLOSED')
        self.assertFalse(rth_open(at('2026-11-27T13:00')))

    def test_futures_indicative_and_maintenance(self):
        self.check('ES','2026-12-06T18:00','FUTURES_GLOBEX_INDICATIVE','2026-12-07')
        self.check('MES','2026-12-07T16:59','FUTURES_GLOBEX_INDICATIVE')
        self.check('ES','2026-12-07T17:00','CLOSED')
        self.check('ES','2026-12-07T18:00','FUTURES_GLOBEX_INDICATIVE','2026-12-08')
        self.check('ES','2026-12-11T17:00','CLOSED')

    def test_timezones_and_ambiguous_input(self):
        utc=at('2026-12-06T21:00').astimezone(dt.timezone.utc)
        self.assertEqual(classify_market('NASDAQ_EQUITY', utc)['session'], 'EQUITY_OVERNIGHT')
        for bad in (dt.datetime(2026,12,7,10), '2026-12-07T10:00', None):
            with self.assertRaises(ValueError):
                classify_market('NASDAQ_EQUITY', bad)
        with self.assertRaises(ValueError):
            classify_market('SPY', at('2026-12-07T10:00'))

    def test_dst_transition_and_unsupported_calendar(self):
        self.check('NASDAQ_EQUITY','2027-03-14T21:00','EQUITY_OVERNIGHT','2027-03-15')
        self.check('NASDAQ_EQUITY','2028-12-03T21:00','CALENDAR_UNSUPPORTED')

    def test_bar_partition_does_not_blend_sessions(self):
        rows=[{'timestamp':at('2026-12-06T21:30'),'volume':12},
              {'timestamp':at('2026-12-07T09:30'),'volume':100},
              {'timestamp':at('2026-12-07T16:01'),'volume':20}]
        bins=partition_bars_by_session(rows,instrument='NASDAQ_EQUITY')
        self.assertEqual(len(bins),3)
        self.assertEqual(rows[0].keys(), {'timestamp','volume'})
        self.assertEqual([key[1] for key in bins],
                         ['EQUITY_OVERNIGHT','EQUITY_RTH','EQUITY_AFTER_HOURS'])
        with self.assertRaises(ValueError):
            partition_bars_by_session([{'volume':1}],instrument='NASDAQ_EQUITY')

    def test_read_only_health_shape(self):
        result=classify_all(at('2026-12-07T10:00'))
        self.assertEqual(set(result['markets']),{'NASDAQ_EQUITY','NYSE_ARCA_EQUITY','SPXW','ES'})
        self.assertFalse(result['execution_authority'])

if __name__=='__main__': unittest.main()
