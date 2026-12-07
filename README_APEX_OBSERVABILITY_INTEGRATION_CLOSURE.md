# APEX Observability Integration Closure — deployment overlay

**Scope:** Close only the missing `app.py` integration for two already-deployed read-only modules:

1. `engine/web_request_memory_attribution.py`
2. `engine/extended_market_session_compatibility.py`

**Base inspected:** user archive `apex-engine-main(20261207-101449).zip`. **Current deployed commit reported by operator:** `470b8b3fe36f8046b14576ee025b2270204549b9`. This is a guarded integration overlay, **not** a verified snapshot of that commit. The installer refuses changed source anchors or partial integration.

## Included

- `scripts/apply_apex_observability_closure.py`: dry-run-by-default, AST-checked and idempotent installer; before writing checks the two modules exist, checks `app.py` is Git-clean, then saves a backup.
- `tests/test_observability_closure_integration.py`: standard-library source and installer regression tests, with the December 7 reference fixture in `tests/fixtures/observability_closure/app.py`.
- `SHA256_MANIFEST.json`: SHA-256 manifest.

## Controlled GitHub / staging integration (not in live Render shell)

1. Checkout your latest commit on a new branch. Confirm there is no uncommitted `app.py` change (`git status --short -- app.py`).
2. Confirm both preexisting modules exist at `engine/web_request_memory_attribution.py` and `engine/extended_market_session_compatibility.py`.
3. Ensure `scripts/apply_apex_observability_closure.py` is available in the checkout.
4. Dry-run: `python scripts/apply_apex_observability_closure.py --show-diff` (prints checked diff, does not write).
5. If it passes, apply: `python scripts/apply_apex_observability_closure.py --apply`.
6. Inspect: `git diff -- app.py`; do not commit `app.py.pre_observability_closure.bak` or the installer unless intentionally retaining release tooling.
7. Verify `python -m py_compile app.py` and run full CI with project dependencies. Run the existing module tests, `tests/test_web_request_memory_attribution.py` and `tests/test_extended_market_session_compatibility.py`, plus the closure tests.
8. Create reviewed commit and deploy through Render. Do **not** change broker routing or scanner controls.
9. Verify `/health` shows **both** `extended_market_session_compatibility` and `web_request_memory_attribution`. With profiler disabled, memory status should be `DISABLED`; extended market section should display `markets` for the supported instruments or a clearly marked `UNAVAILABLE` fallback.
10. Once status and isolation are verified, optionally enable low-rate request sampling in Render: `APEX_WEB_REQUEST_MEMORY_ENABLED=true`, `APEX_WEB_REQUEST_MEMORY_SAMPLE_EVERY=8`. Changing env variables may restart the service. Review memory load before enabling.

### Expected read-only output

`/health` contains two additional top-level fields (other existing fields unchanged):

- `extended_market_session_compatibility`: classification only, no trade authority; provider and live halt coverage unverified.
- `web_request_memory_attribution`: `DISABLED` until enabled; after sampling, bounded endpoint names, status/duration, PID/start identity, RSS/private dirty deltas, concurrency flags; no URL, bodies, query strings, or account identifiers.

### Rollback

Before committing, `cp app.py.pre_observability_closure.bak app.py` restores the original; or `git restore -- app.py` if you have no other uncommitted edits to preserve. For a deployed release, revert the integration commit and redeploy via normal CI; disabling `APEX_WEB_REQUEST_MEMORY_ENABLED` alone stops request sampling but does not remove the extra health fields.

### Non-goals and release gates

- No changes to session authority, live routing, paper dispatch, scanner cadence, VWAP/flow algorithms, or database writes.
- Keep live broker routing **disabled**. Do not authorize orders based on the extended-hours classifier.
- Full Flask/CI tests, provider schedule verification and runtime identity verification must happen before release promotion.
- `/health` is diagnostic and may be sensitive in your deployment; preserve your existing access controls.
- Per-request memory deltas indicate **correlation**, not proven allocation ownership or a leak. Gunicorn's worker recycling resets in-memory history.
