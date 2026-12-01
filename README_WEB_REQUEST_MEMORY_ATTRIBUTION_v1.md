# APEX Web Request Memory Attribution v1 — Review Candidate

**Scope:** observational, opt-in request memory sampling only. Separate from Session Authority Hardening and audit carryovers. NO order-routing modifications. No version bump or deployment performed.

## Baseline and source safety

Built against the user-provided **November 30, 2026** archive with previously integrated session hardening. Render subsequently showed commit `6b9647bb3f25b67c6bc6b95c332560d50dd9f406`; that newer commit was not available as a complete source archive. For this reason, **the deployment ZIP does not contain a replacement `app.py`**. It ships a strict-anchor installer instead. The installer must be tested in a clone of the exact current Git commit, reviewed as a diff, and promoted through normal CI/Render deployment. Never execute patching against a live Render instance.

## Changes

- `engine/web_request_memory_attribution.py`: process-local bounded deque (32), endpoint name sanitizer, sampled `/proc/self/status` RSS and `/proc/self/smaps_rollup` private dirty; process PID and start ticks; concurrency correlation flags; opt-in read-only.
- `apply_web_request_memory_v1.py`: minimal, strict-anchor edit of the *existing* before/after hooks and one `/health` JSON field; dry run by default and pre-edit backup.
- `tests/test_web_request_memory_attribution.py`: stdlib unit tests; no Flask test dependency needed for pure module tests.

## Install in a development checkout or PR branch, NOT the running Render shell

```bash
unzip APEX_Web_Request_Memory_Attribution_v1_Deployment_Overlay.zip -d /tmp/apex_web_memory_overlay
cd /path/to/current/apex-git-checkout
cp /tmp/apex_web_memory_overlay/engine/web_request_memory_attribution.py engine/
cp /tmp/apex_web_memory_overlay/tests/test_web_request_memory_attribution.py tests/
python /tmp/apex_web_memory_overlay/apply_web_request_memory_v1.py --project .
python /tmp/apex_web_memory_overlay/apply_web_request_memory_v1.py --project . --apply
python -m unittest discover -s tests -p test_web_request_memory_attribution.py -v
python -m py_compile app.py engine/web_request_memory_attribution.py
git diff -- app.py
```

Then run repository CI (including Flask integration / existing session authority tests), review output, commit, and deploy through Git/Render as usual. Avoid accidentally staging the `app.py.pre_web_request_memory_v1.bak` backup. Remove the backup only when a safe copy is retained elsewhere. No manual production-file edits.

## Configuration

Disabled by default. Explicitly enable for a limited observation window in Render environment:

- `APEX_WEB_REQUEST_MEMORY_ENABLED=true`
- `APEX_WEB_REQUEST_MEMORY_SAMPLE_EVERY=8` (allowed 1..1000; default 8)

`/health` gains `web_request_memory_attribution` with `status`, PID/start ticks, recent sampled route endpoint IDs, request status/duration, before/after RSS and private dirty, concurrency labels, and sample counters. No request IDs, URLs, paths, headers, tokens, payloads or response buffers retained. For immediate rollback set `APEX_WEB_REQUEST_MEMORY_ENABLED=false`, then redeploy prior commit for code rollback.

## Interpretation

Flask `after_request` is **before response transmission** and any final teardown. Four Gunicorn threads and background work can change process RSS concurrently. Even a single-threaded window can include allocations outside that request. Private dirty may represent copy-on-write after fork. These are **correlations, not causal ownership or confirmed memory leaks**. Hook-exit `latest_idle_hook_sample` is not a timer-based true idle baseline.

Sampling `/proc/self/smaps_rollup` is more expensive than reading RSS. Enabled sampling is therefore opt-in and bounded. Probe in staging first, observe overhead and endpoint behavior, and avoid using this for hard real-time execution decisions. On unsupported platforms, metrics may be null; the hooks swallow failures without changing responses. All data are process-local and reset on worker recycle.

## Gates (NO_GO until completed)

- Apply strictly against exact production source commit and inspect diff (stop on anchor conflicts).
- Verify full CI with Flask and existing request-hook behavior, especially HTML injection and authentication.
- Test `GET /health` shows disabled/observing appropriately; confirm no sensitive URLs in output.
- Confirm existing session calendar/TradersPost guard and dispatch blocker unchanged.
- Monitor CPU/request latency while profiling; leave execution controls disabled.
- Rollback on request errors, response changes, material latency or memory-pressure regression.
