"""Standard-library-only tests for observational attribution."""
import importlib.util
from pathlib import Path
import threading
import unittest
from unittest.mock import patch

MODULE = Path(__file__).resolve().parents[1] / 'engine' / 'web_request_memory_attribution.py'
spec = importlib.util.spec_from_file_location('attribution_under_test', MODULE)
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)


class AttributionTests(unittest.TestCase):
    def setUp(self):
        a._EVENTS.clear()
        a._IDENTITY = None
        a._ACTIVE = 0
        a._LAST_IDLE = None
        self.cfg = patch.dict('os.environ', {'APEX_WEB_REQUEST_MEMORY_ENABLED': 'true',
                                           'APEX_WEB_REQUEST_MEMORY_SAMPLE_EVERY': '1'})
        self.cfg.start()
        self.identity = patch.object(a, '_identity', return_value=(123, 456))
        self.identity.start()

    def tearDown(self):
        self.identity.stop()
        self.cfg.stop()

    def test_single_request_and_privacy(self):
        readings = iter([{'rss_kib': 100, 'private_dirty_kib': 20},
                         {'rss_kib': 150, 'private_dirty_kib': 35}])
        with patch.object(a, '_memory', side_effect=lambda: next(readings)):
            token = a.begin()
            a.complete(token, endpoint='api_market_snapshot', status_code=200, elapsed_ms=9.1)
        s = a.snapshot()
        self.assertEqual(s['counts']['completed'], 1)
        self.assertEqual(s['recent_samples'][0]['rss_kib_delta'], 50)
        self.assertEqual(s['recent_samples'][0]['private_dirty_kib_delta'], 15)
        self.assertEqual(s['recent_samples'][0]['endpoint'], 'api_market_snapshot')
        self.assertEqual(s['active_requests'], 0)
        self.assertNotIn('request_body', str(s))

    def test_concurrency_is_labeled_and_active_decrements(self):
        with patch.object(a, '_memory', return_value={'rss_kib': 100, 'private_dirty_kib': 50}):
            first = a.begin()
            second = a.begin()
            a.complete(first, endpoint='health', status_code=200)
            a.complete(second, endpoint='health', status_code=200)
        s = a.snapshot()
        self.assertEqual(s['counts']['overlapped'], 2)
        self.assertEqual(s['active_requests'], 0)
        self.assertEqual(s['counts']['completed'], 2)
        self.assertTrue(all(row['concurrent_requests_observed'] for row in s['recent_samples']))

    def test_bounded_history(self):
        with patch.object(a, '_memory', return_value={'rss_kib': 1, 'private_dirty_kib': 1}):
            for _ in range(40):
                a.complete(a.begin(), endpoint='health', status_code=200)
        self.assertEqual(len(a.snapshot()['recent_samples']), 32)

    def test_disabled_is_no_op(self):
        with patch.dict('os.environ', {'APEX_WEB_REQUEST_MEMORY_ENABLED': 'false'}):
            self.assertIsNone(a.begin())
            self.assertEqual(a.snapshot()['status'], 'DISABLED')

    def test_sanitizes_endpoint_and_ignores_response_paths(self):
        self.assertEqual(a._endpoint_name('/api/broker?token=secret'), 'UNRESOLVED')
        self.assertEqual(a._endpoint_name(''), 'UNRESOLVED')
        self.assertEqual(a._endpoint_name('api_v1.trade_preview'), 'api_v1.trade_preview')

    def test_sampling_rate(self):
        with patch.dict('os.environ', {'APEX_WEB_REQUEST_MEMORY_SAMPLE_EVERY': '3'}):
            with patch.object(a, '_memory', return_value={'rss_kib': 1, 'private_dirty_kib': 1}):
                for _ in range(7):
                    a.complete(a.begin(), endpoint='health', status_code=200)
        self.assertEqual(a.snapshot()['counts']['sampled'], 2)
        self.assertEqual(a.snapshot()['counts']['completed'], 2)
        self.assertEqual(a.snapshot()['counts']['requests_seen'], 7)

    def test_pid_change_resets_history(self):
        with patch.object(a, '_memory', return_value={'rss_kib': 1, 'private_dirty_kib': 1}):
            a.complete(a.begin(), endpoint='health', status_code=200)
        with patch.object(a, '_identity', return_value=(124, 789)):
            s = a.snapshot()
        self.assertEqual(s['counts']['completed'], 0)
        self.assertEqual(s['process_start_ticks'], 789)

    def test_no_file_or_database_side_effects(self):
        source = MODULE.read_text()
        self.assertNotIn('sqlite3', source)
        self.assertNotIn('gc.collect', source)
        self.assertNotIn('request.get_json', source)


if __name__ == '__main__':
    unittest.main()
