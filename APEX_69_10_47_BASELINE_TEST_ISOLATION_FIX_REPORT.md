# APEX 69.10.47 Baseline Test-Isolation Fix

## Outcome

The repository baseline is clean after correcting test-environment leakage and
one empty-environment configuration bug.

- 3,370 tests passed
- 1 test skipped because its prior audit dependency was unavailable
- 30 subtests passed
- 0 failures
- Updated full-suite runtime: 126.21 seconds

## Changes

1. `engine/configuration_governance.py`
   - An explicitly supplied empty mapping now remains empty.
   - Only `env=None` falls back to `os.environ`.
   - This prevents Render variables from contaminating isolated diagnostics.

2. LTPE tests
   - Tests that validate snapshot or temporary-database precedence explicitly
     disable global Morning Brief and durable canonical-session readers.
   - The dedicated durable-context tests remain unchanged and continue to test
     production persistence behavior.

3. Stage 3B.3.10 deployment-origin audit test
   - The no-deployment-evidence scenario now supplies explicit missing evidence
     paths instead of inheriting real `/data` evidence on Render.

4. Stage 3B.3.11 semantic replay test
   - Offline replay remains prohibited on Render.
   - The test is skipped when the production safeguard makes replay unavailable.
   - The safeguard itself was not weakened or bypassed.

5. Operational-health test
   - Both process-local scanner dictionaries, scanner runtime, and persisted
     coverage readers are isolated for the timestamp-fallback scenario.
   - The scan-age/heartbeat separation scenario now uses the same isolation,
     preventing a live Render scanner from racing the fixture timestamp.

## Safety and scope

- No trading decisions changed.
- No risk limits changed.
- No broker or webhook behavior changed.
- No execution authority was added.
- No Render historical-replay protection was removed.
- Application version remains `69.10.47`.

## Validation commands

```bash
python -m pytest -q \
  tests/test_apex_50_6_0_level_transition_probability.py \
  tests/test_apex_50_6_1_ltpe_spot_context.py \
  tests/test_apex_50_6_2_ltpe_canonical_context.py \
  tests/test_apex_stage3b310_origin_population_audit.py \
  tests/test_apex_stage3b311_semantic_replay.py \
  tests/test_configuration_governance.py \
  tests/test_operational_health.py

python -m pytest -q
```

Targeted result: `51 passed, 15 subtests passed`.

Full result: `3370 passed, 1 skipped, 30 subtests passed`.

The operational-health module was also run five consecutive times after the
Render scanner-race isolation update: all five runs passed (`8 passed` each).
