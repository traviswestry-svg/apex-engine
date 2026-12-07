"""Standard-library unit tests for deployment closure, independent of Flask."""
from __future__ import annotations
import ast
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch as mock_patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('closure', ROOT / 'scripts' / 'apply_apex_observability_closure.py')
closure = importlib.util.module_from_spec(spec)
spec.loader.exec_module(closure)
SOURCE = ROOT / 'tests' / 'fixtures' / 'observability_closure' / 'app.py'


class ClosureTests(unittest.TestCase):
    def setUp(self):
        self.original = SOURCE.read_text(encoding='utf-8')

    def test_both_installed_once(self):
        result = closure.patch(self.original)
        self.assertEqual(result.count('request_memory_attribution.begin()'), 1)
        self.assertEqual(result.count('request_memory_attribution.complete('), 1)
        self.assertEqual(result.count('request_memory_attribution.snapshot()'), 1)
        self.assertEqual(result.count('classify_all(generated_dt)'), 1)
        ast.parse(result)

    def test_idempotent(self):
        result = closure.patch(self.original)
        self.assertEqual(closure.patch(result), result)

    def test_trading_and_scanner_unchanged(self):
        result = closure.patch(self.original)
        for sentinel in ('"is_tradeable": s_session == "MARKET_OPEN"',
                         'rth_open(', 'scanner_thread_alive'):
            self.assertEqual(result.count(sentinel), self.original.count(sentinel))
        self.assertEqual(result.count('@app.before_request'), self.original.count('@app.before_request'))
        self.assertEqual(result.count('@app.after_request'), self.original.count('@app.after_request'))

    def test_partial_install_rejected(self):
        text = self.original.replace(closure.IMPORT_ANCHOR,
                                     closure.IMPORT_ANCHOR + closure.IMPORT)
        with self.assertRaisesRegex(ValueError, 'Partial'):
            closure.patch(text)

    def test_unrecognized_anchor_rejected(self):
        text = self.original.replace('    g.apex_request_started = time.perf_counter()',
                                     '    g.apex_request_started = another_clock()')
        with self.assertRaisesRegex(ValueError, 'before_request'):
            closure.patch(text)

    def test_dry_run_does_not_write(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            (root/'app.py').write_text(self.original)
            for rel in ('engine/web_request_memory_attribution.py',
                        'engine/extended_market_session_compatibility.py'):
                dest = root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text('"""test module"""\n')
            self.assertEqual(closure.main(['--project', str(root)]), 0)
            self.assertEqual((root/'app.py').read_text(), self.original)
            self.assertFalse((root/'app.py.pre_observability_closure.bak').exists())

    def test_apply_with_backup_and_reapply(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            (root/'app.py').write_text(self.original)
            for rel in ('engine/web_request_memory_attribution.py',
                        'engine/extended_market_session_compatibility.py'):
                dest = root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text('"""test module"""\n')
            self.assertEqual(closure.main(['--project', str(root), '--apply']), 0)
            updated = (root/'app.py').read_text()
            self.assertEqual(updated, closure.patch(self.original))
            self.assertEqual((root/'app.py.pre_observability_closure.bak').read_text(), self.original)
            self.assertEqual(closure.main(['--project', str(root), '--apply']), 0)

    def test_missing_module_rejected(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            (root/'app.py').write_text(self.original)
            with self.assertRaises(FileNotFoundError):
                closure.assert_required_files(root)

    def test_privacy_and_diagnostics_only(self):
        updated = closure.patch(self.original)
        added = updated.replace(self.original, '') if self.original in updated else updated
        self.assertNotIn('request.get_json', closure.MEMORY_HEALTH + closure.EXTENDED_HEALTH)
        self.assertNotIn('traderspost_paper', closure.MEMORY_HEALTH + closure.EXTENDED_HEALTH)
        self.assertIn('execution_authority": False', closure.EXTENDED_HEALTH)
        self.assertIn('request.endpoint', updated)
        self.assertNotIn('endpoint=request.path', updated)


if __name__ == '__main__':
    unittest.main()
