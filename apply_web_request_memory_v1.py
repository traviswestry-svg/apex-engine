#!/usr/bin/env python3
"""Apply only the APEX Web Request Memory Attribution v1 app.py hook edits.

Run in a CLEAN CHECKOUT/PR BRANCH, not Render's live shell. Strict anchors;
never rewrites an unexpected source file. Makes .bak only after validation.
"""
from __future__ import annotations
import argparse
import ast
from pathlib import Path
import shutil
import sys

REPLACEMENTS = [('from engine import health_response_memory_attribution as health_memory_attribution\n', 'from engine import health_response_memory_attribution as health_memory_attribution\nfrom engine import web_request_memory_attribution as request_memory_attribution\n'), ('    g.apex_request_started = time.perf_counter()\n\n@app.after_request\ndef apex65_request_observability(response):', '    g.apex_request_started = time.perf_counter()\n    # Observational, opt-in. Never retain request objects, paths, or bodies.\n    try:\n        g.apex_request_memory_token = request_memory_attribution.begin()\n    except Exception:\n        g.apex_request_memory_token = None\n\n@app.after_request\ndef apex65_request_observability(response):'), ('    return response\n\n# APEX 40 — Institutional Workspace shell.', '    # This existing after_request hook executes last among app.py\'s response hooks.\n    # Fail open: attribution must never change the HTTP response or trade authority.\n    try:\n        request_memory_attribution.complete(\n            getattr(g, "apex_request_memory_token", None),\n            endpoint=request.endpoint, status_code=response.status_code,\n            elapsed_ms=(max(0.0, (time.perf_counter() - started) * 1000.0)\n                        if started is not None else None),\n        )\n    except Exception:\n        pass\n    return response\n\n# APEX 40 — Institutional Workspace shell.'), ('    try:\n        _health_payload["web_process_allocation_retention_audit"] = web_allocation_retention_observe()', '    try:\n        _health_payload["web_request_memory_attribution"] = request_memory_attribution.snapshot()\n    except Exception:\n        _health_payload["web_request_memory_attribution"] = {"status": "DIAGNOSTIC_UNAVAILABLE"}\n    try:\n        _health_payload["web_process_allocation_retention_audit"] = web_allocation_retention_observe()')]

def patch(source: str) -> str:
    text = source
    if 'from engine import web_request_memory_attribution as request_memory_attribution' in text:
        if all(x in text for x in ('g.apex_request_memory_token', '"web_request_memory_attribution"')):
            return text
        raise ValueError('Partially installed patch; inspect app.py manually')
    for old, new in REPLACEMENTS:
        occurrences = text.count(old)
        if occurrences != 1:
            raise ValueError(f'Expected exactly one anchor, found {occurrences}: {old[:100]!r}')
        text = text.replace(old, new, 1)
    ast.parse(text, filename='app.py')
    return text

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', default='.', help='Repository root')
    parser.add_argument('--apply', action='store_true', help='Write patch; default is dry-run')
    args = parser.parse_args()
    source = Path(args.project) / 'app.py'
    original = source.read_text(encoding='utf-8')
    result = patch(original)
    if result == original:
        print('Already installed; no change')
        return
    if not args.apply:
        print('PASS: strict anchors found and patched source parses; rerun with --apply to write')
        return
    backup = source.with_name('app.py.pre_web_request_memory_v1.bak')
    if backup.exists():
        raise RuntimeError(f'Backup already exists: {backup}')
    shutil.copy2(source, backup)
    source.write_text(result, encoding='utf-8')
    print(f'Patched {source}; backup: {backup}')

if __name__ == '__main__':
    main()
