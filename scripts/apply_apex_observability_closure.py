#!/usr/bin/env python3
"""Integrate existing APEX v1 observability modules into app.py (no trade changes).

Dry-run by default. Against a working checkout of APEX (not a live Render shell).
Validate anchors, module presence, AST, and prior integrations before writing.
"""
from __future__ import annotations
import argparse
import ast
import difflib
import os
from pathlib import Path
import subprocess
import sys
import tempfile

IMPORT = 'from engine import web_request_memory_attribution as request_memory_attribution\n'
MEMORY_REF = '"web_request_memory_attribution"'
EXTENDED_REF = '"extended_market_session_compatibility"'

IMPORT_ANCHOR = 'from engine import health_response_memory_attribution as health_memory_attribution\n'
BEFORE_ANCHOR = '    g.apex_request_started = time.perf_counter()\n'
AFTER_ANCHOR = '    return response\n\n# APEX 40 — Institutional Workspace shell.'
HEALTH_MEMORY_ANCHOR = '    try:\n        _health_payload["web_process_allocation_retention_audit"] = web_allocation_retention_observe()'
EXTENDED_ANCHOR = '        "is_tradeable": s_session == "MARKET_OPEN",\n    }\n    try:\n        _health_payload.update({\n            "runtime_memory_investigation": runtime_memory_investigation(),'

BEFORE_REPLACE = '''    g.apex_request_started = time.perf_counter()
    # APEX Observability Closure: opt-in process-local request memory sampling.
    # No paths, bodies, or trading data are retained.
    try:
        g.apex_request_memory_token = request_memory_attribution.begin()
    except Exception:
        g.apex_request_memory_token = None
'''
AFTER_REPLACE = '''    # APEX Observability Closure: the existing response hook executes after
    # other app.py response hooks. Measurement must never alter the response.
    try:
        request_memory_attribution.complete(
            getattr(g, "apex_request_memory_token", None),
            endpoint=request.endpoint,
            status_code=response.status_code,
            elapsed_ms=(max(0.0, (time.perf_counter() - started) * 1000.0)
                        if started is not None else None),
        )
    except Exception:
        pass
    return response

# APEX 40 — Institutional Workspace shell.'''
MEMORY_HEALTH = '''    try:
        _health_payload["web_request_memory_attribution"] = request_memory_attribution.snapshot()
    except Exception:
        _health_payload["web_request_memory_attribution"] = {
            "schema": "apex.web_request_memory_attribution.v1", "status": "DIAGNOSTIC_UNAVAILABLE",
            "read_only": True, "execution_authority": False, "decision_authority": False}
'''
EXTENDED_HEALTH = '''    # Observational venue-specific context; never alters legacy session or
    # execution/tradeability fields. No provider-coverage claim is made.
    try:
        from engine.extended_market_session_compatibility import classify_all
        _health_payload["extended_market_session_compatibility"] = classify_all(generated_dt)
    except Exception as exc:
        _health_payload["extended_market_session_compatibility"] = {
            "schema": "extended-market-session-compatibility.v1", "status": "UNAVAILABLE",
            "error_type": type(exc).__name__, "read_only": True,
            "execution_authority": False, "decision_authority": False}
'''


def one_replace(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise ValueError(f'{label}: expected exactly one insertion anchor, found {count}')
    return text.replace(old, new, 1)


def patch(text: str) -> str:
    """Strictly fail closed if earlier release was only partially integrated."""
    tokens = [IMPORT, 'g.apex_request_memory_token', 'request_memory_attribution.complete(', MEMORY_REF]
    installed = [token in text for token in tokens]
    if any(installed) and not all(installed):
        raise ValueError('Partial web-memory integration detected; manual review required')
    memory_done = all(installed)
    extended_tokens = [EXTENDED_REF, 'classify_all(generated_dt)']
    ext_parts = [token in text for token in extended_tokens]
    if any(ext_parts) and not all(ext_parts):
        raise ValueError('Partial extended-session integration detected; manual review required')
    ext_done = all(ext_parts)
    if not memory_done:
        text = one_replace(text, IMPORT_ANCHOR, IMPORT_ANCHOR + IMPORT, 'memory import')
        text = one_replace(text, BEFORE_ANCHOR, BEFORE_REPLACE, 'before_request')
        text = one_replace(text, AFTER_ANCHOR, AFTER_REPLACE, 'after_request')
        text = one_replace(text, HEALTH_MEMORY_ANCHOR, MEMORY_HEALTH + HEALTH_MEMORY_ANCHOR, 'memory health')
    if not ext_done:
        head = EXTENDED_ANCHOR.split('    try:\n        _health_payload.update(', 1)[0]
        text = one_replace(text, EXTENDED_ANCHOR,
                           head + EXTENDED_HEALTH + '    try:\n        _health_payload.update({\n            "runtime_memory_investigation": runtime_memory_investigation(),',
                           'extended health')
    ast.parse(text, filename='app.py')
    return text


def assert_required_files(root: Path) -> None:
    for rel in ('engine/web_request_memory_attribution.py',
                'engine/extended_market_session_compatibility.py'):
        target = root / rel
        if not target.is_file():
            raise FileNotFoundError(f'{rel} missing: deploy the previously built module first')
        ast.parse(target.read_text(encoding='utf-8'), filename=rel)


def is_dirty_app(root: Path) -> bool:
    if not (root / '.git').exists():
        return False
    p = subprocess.run(['git', 'status', '--porcelain', '--', 'app.py'],
                       cwd=root, text=True, capture_output=True, check=True)
    return bool(p.stdout.strip())


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project', default='.', help='APEX source checkout root')
    p.add_argument('--apply', action='store_true', help='Apply after dry-run (default is no changes)')
    p.add_argument('--show-diff', action='store_true', help='Print bounded unified diff')
    args = p.parse_args(argv)
    root = Path(args.project).resolve()
    assert_required_files(root)
    path = root / 'app.py'
    original = path.read_text(encoding='utf-8')
    updated = patch(original)
    if updated == original:
        print('ALREADY_INTEGRATED: both diagnostics are present; no changes')
        return 0
    if args.show_diff:
        diff = difflib.unified_diff(original.splitlines(True), updated.splitlines(True),
                                    fromfile='app.py', tofile='app.py (closure)')
        print(''.join(diff))
    if not args.apply:
        print('DRY_RUN_PASS: both integration anchors validated, AST parses, app.py unchanged')
        return 0
    if is_dirty_app(root):
        raise RuntimeError('app.py already modified in Git checkout; commit/stash/review first')
    backup = root / 'app.py.pre_observability_closure.bak'
    if backup.exists():
        raise RuntimeError(f'Existing backup {backup}; refuse to overwrite')
    backup.write_text(original, encoding='utf-8')
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=root, prefix='.apex_observability_', delete=False) as tmp:
        tmp.write(updated)
        pending = Path(tmp.name)
    try:
        os.chmod(pending, path.stat().st_mode)
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)
    print(f'APPLIED: {path}; backup: {backup} (do not commit backup)')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError, SyntaxError, subprocess.CalledProcessError) as exc:
        print(f'BLOCKED: {exc}', file=sys.stderr)
        sys.exit(2)
