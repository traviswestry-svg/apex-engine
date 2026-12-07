# APEX Observability Integration Closure — deployment overlay

**Scope:** Close only the missing `app.py` integration for two already-deployed read-only modules:

1. `engine/web_request_memory_attribution.py`
2. `engine/extended_market_session_compatibility.py`

**Base inspected:** user archive `apex-engine-main(20261207-101449).zip`. **Current deployed commit reported by operator:** `470b8b3fe36f8046b14576ee025b2270204549b9`. This is a guarded integration overlay, **not** a verified snapshot of that commit. The installer refuses changed source anchors or partial integration.

## Included

- `apply_apex_observability_closure.py`: dry-run-by-default, AST-checked and idempotent installer; before writing checks the two modules exist, checks `app.py` is Git-clean, then saves a backup.
- `app.py.patch`: inspectable reference diff against the December 7 source archive. **Do not apply both the patch and installer.** Prefer the installer for your deployed checkout.
- `tests/test_observability_closure_integration.py`: standard-library source and installer regression tests, with December 7 reference fixture; this test should be run from the overlay folder or copied with its fixture into the repository tests.
- `SHA256_MANIFEST.json`: SHA-256 manifest.

## Controlled GitHub / staging integration (not in live Render shell)

1. Checkout your latest commit on a new branch. Confirm there is no uncommitted `app.py` change (`git status --short -- app.py`).
2. Confirm both preexisting modules exist at `engine/web_request_memory_attribution.py` and `engine/extended_market_session_compatibility.py`.
3. Copy `apply_apex_observability_closure.py` from this kit to repo root.
4. Dry-run: `python apply_apex_observability_closure.py --show-diff` (prints checked diff, does not write).
5. If it passes, apply: `python apply_apex_observability_closure.py --apply`.
6. Inspect: `git diff -- app.py`; do not commit `app.py.pre_observability_closure.bak` or the installer unless intentionally retaining release tooling.
7. Verify `python -m py_compile app.py` and run full CI with project dependencies. Run the existing module tests, `tests/test_web_request_memory_attribution.py` and `tests/test_extended_market_session_compatibility.py`, plus the closure tests included in this kit. Note local review cannot run full Flask/app integration; Flask is not installed in this review environment.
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
