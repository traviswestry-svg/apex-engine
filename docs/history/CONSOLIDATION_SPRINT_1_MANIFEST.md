# Consolidation Sprint 1 — Dead Module Removal + Anti-Regrowth Guard

## Method
Static import graph over app.py, wsgi.py, scanner_worker.py, signal_evaluator.py,
flatfiles_*, engine/**, tests/**, templates/test_*. A module is DEAD only if it is
unreachable from every runtime root AND imported by no test. Every candidate was
additionally grep-verified against string/dynamic references before deletion.

## Deleted (16 files, ~61 KB)
Dead re-export shims (relics of the original apex_engines dedup):
  engine/confidence.py  engine/market_regime.py  engine/ribbon.py
  engine/risk.py        engine/structure.py      engine/trend.py
Dead utility modules (superseded, imported by nothing):
  engine/cache.py  engine/format.py  engine/logging.py  engine/math.py
  engine/scheduler.py  engine/types.py
Dead feature modules:
  engine/institutional_command_center_v245.py        (+ its routes file)
  engine/institutional_command_center_v245_routes.py
  engine/recommendation_ledger_routes.py             (ledger engine itself remains live)
Duplicate test (byte-identical to tests/ copy; never collected — testpaths=["tests"]):
  engine/director/test_active_trade_director.py

## Kept deliberately
Test-only modules (no runtime path, but tests exercise them — candidates for a
later sprint, not deletions): engine/canonical_decision.py,
engine/outcome_grader.py, engine/trade_director_decision_quality.py

## Guard added
tests/test_consolidation_guard.py
  1. Deleted modules stay deleted.
  2. Versioned filename FREEZE: no NEW engine/*_v<digits>*.py beyond the
     grandfathered inventory. Versioning belongs in git, not filenames.
  3. Dead-module detector: the same reachability analysis runs in CI; any
     future engine module imported by nothing fails the suite.

## Validation
Full suite green after removal (run pytest; see test count in ARCHITECTURE.md).

---

# Consolidation Sprint 2 — Decision Family (executed 2026-07-26)

## Deleted (7 files) / Created (2)
- engine/decision_routes.py                              → absorbed into engine/decision_intelligence.py
- engine/institutional_decision_engine_v20.py            ┐ merged into engine/institutional_decision_engine.py (NEW)
- engine/institutional_decision_engine_routes.py         ┘
- engine/trade_director_decision_intelligence.py         ┐
- engine/trade_director_institutional_decision_engine.py ├ merged into engine/trade_director_decision.py (NEW)
- engine/trade_director_decision_quality.py              ┘
- engine/decision_narrative.py                           → absorbed into engine/premium_discipline.py

## Renamed
- tests/test_institutional_decision_engine_v20.py → tests/test_institutional_decision_engine.py

## Repointed imports
app.py (3 blocks), 5 engine modules (workspace_v212, replay_lab_v202,
execution_optimizer_v201, strategy_intelligence_v203, trading_brain_v230),
premium_discipline_routes.py, 4 test files.

## Guard ratchet
FROZEN_MAX 49 → 48 (institutional_decision_engine_v20 unversioned).
TEST_ONLY_ALLOWLIST: trade_director_decision_quality removed (now runtime).

## Vetoes (see CONSOLIDATION_MERGE_MAP.md for detail)
decision_intelligence_center (circular import), decision_review (store
dependency on a contract module), v250/v252/v254 trio (v250 is a nine-importer
hub with dynamic string imports — rescoped to Sprint 3).

## Validation
Full suite 1,514 passed / 0 failed. Boot smoke: 812 routes; /api/decision and
/api/institutional-decision/* return 200 with unchanged payloads.

---

# Consolidation Sprint 3 — v25x Hub Cascade + Calibration Family (executed 2026-07-26)

## Merged / unversioned (5 new canonical modules replace 9 files)
- institutional_decision_integrity_v250 (+_routes) → institutional_decision_integrity.py
  THE nine-importer hub — every importer repointed incl. the dynamic string
  imports in command_center_v269 (_optional("institutional_decision_review")).
- decision_outcome_forecast_v252 (+_routes)       → decision_outcome_forecast.py
- institutional_decision_review_v254 (+_routes)   → institutional_decision_review.py
- adaptive_confidence_calibration_v253 (+_routes) → adaptive_confidence_calibration.py
- continuous_learning_calibration_v234 + continuous_learning_routes
                                                  → continuous_learning_calibration.py
Route paths, payloads, and semantic VERSION strings unchanged. SQLite table
names (decision_lifecycle_v254 etc.) deliberately untouched — renaming them
would orphan production data on the /data disk.

## Rescued
templates/test_continuous_learning_*.py were never collected (testpaths=tests).
Moved into tests/ — suite grew from 1,514 to 1,518.

## Hygiene
Removed a duplicate _now() introduced by the Sprint 2 trade_director_decision merge.

## Vetoes (recorded in CONSOLIDATION_MERGE_MAP.md)
- trade_director_performance_calibration → trade_director_decision: the former
  is a SQLite-backed store, the latter deliberately pure builders. Keeping the
  pure/stateful separation (same principle as trade_risk_guard).
- confidence_attribution ⇄ confidence_attribution_engine: same concept name,
  different subsystems (live bus explainability vs Sprint 10.2 record store).
  Both stay.
- prediction_confidence_calibration: kept — distinct 15.3 feature with its own
  dashboard template, wired via roadmap routes.

## Guard ratchet
FROZEN_MAX 48 → 39. Test files renamed to unversioned names (8) plus 2 rescued.

## Validation
Full suite 1,518 passed / 0 failed.

---

# Consolidation Sprint 4 — Learning Family (executed 2026-07-26)

## Merged (3 files removed)
- engine/learning_routes.py            → engine/learning_calibration.py (register fn absorbed)
- engine/adaptive_learning_engine_v2.py → engine/institutional_decision_engine.py
  (pure builder folded into its primary caller; NaN/inf-guarded numeric helper
  preserved verbatim as _f_finite; payload version string 12.5.0 unchanged as
  ALE2_VERSION)
- engine/market_replay_learning_lab_v202.py → engine/institutional_decision_suite_routes.py
  (sole consumer; folding into institutional_decision_engine was VETOED — the
  lab imports execution_optimizer_v201, which imports institutional_decision_engine:
  circular. Payload version 13.2.0 unchanged as REPLAY_LAB_VERSION.)

## Vetoes — the learning family is mostly legitimate distinct stores
- trade_director_learning ⇄ trade_director_institutional_learning: two separate
  SQLite stores with colliding function names (learning_db_path, _connect) and
  different schemas (Phase 6 trade archive vs Phase 22/23 institutional learning).
- institutional_learning_engine → learning_calibration: ALSO an independent
  SQLite store (LearningStore, 18.2.0) vs the feature-store calibration DB.
  Merging stores conflates schemas for zero behavioral benefit.
- adaptive_learning stays untouched as the 47.x evidence-stack anchor.

Finding recorded: the sprawl lived in the decision/confidence families; the
learning family is mostly real, separately-persisted subsystems.

## Guard ratchet
FROZEN_MAX 39 → 37.

## Validation
Full suite 1,518 passed / 0 failed.

## Later test-only allowance (2026-10-20)
- `engine.flow_learning_checkpoint` remains test-only while its checkpoint
  foundation awaits integration with the scanner and pipeline. Its tests cover
  persistence and compare-and-swap behavior; it is not runtime execution
  authority.

## Later test-only allowances (2026-10-29–2026-11-01)
- `engine.adaptive_morning_forecast_calibration` provides shadow-only
  walk-forward candidates and cannot change official forecasts.
- `engine.dual_horizon_forecast_integrity` provides read-only horizon and
  opening-range diagnostics without changing forecast or grading authority.
- `engine.execution.paper_lifecycle_validation` replays synthetic paper-trade
  scenarios offline and has no live execution or broker-outcome authority.
- `engine.learning_resource_admission` classifies resource pressure fail-closed
  pending reviewed scanner integration; it does not control scanner execution.
- `engine.morning_forecast_integrity` provides read-only snapshot and narrative
  consistency checks and does not produce or authorize forecasts.
- `engine.morning_forecast_shadow_calibration` supports shadow calibration and
  regime diagnostics; tests validate the analysis without invoking a live
  forecast or execution path.
- `engine.trigger_observatory_historical_query_audit` is an operator-invoked,
  read-only CLI audit and intentionally has no application or scanner runtime
  integration.
- `engine.flow_learning_deadline_audit` provides read-only diagnostics of
  scanner-owned learning admission; it does not schedule work, change
  admission, or participate in runtime execution.
- `engine.forward_provenance_verifier` is an operator-invoked offline verifier;
  it does not participate in application or scanner runtime execution.
- `engine.forward_provenance_external_authority` supports an offline,
  synthetic staging rehearsal; it must not run in application or scanner
  processes or confer production attestation authority.
- `engine.forward_provenance_operational` supports an operator-invoked,
  read-only staging report on audit copies; it does not participate in
  application or scanner runtime execution or confer promotion authority.
- `engine.forward_provenance_readiness` supports an operator-invoked, read-only
  research readiness assessment; it does not participate in application or
  scanner runtime execution or authorize production activation.

## Extended market session test-only allowance
- `engine.extended_market_session_compatibility` provides standalone,
  observation-only session classification and opt-in bar partitioning; it is
  not integrated into application or scanner runtime and grants no execution
  or decision authority.

## Phase 4A test-only allowance (2026-11-23)
- `engine.forward_provenance_render_observer` supports a read-only Render
  deployment observation; it does not participate in application or scanner
  runtime execution or establish production activation authority.

## Phase 4B test-only allowance (2026-11-23)
- `engine.forward_provenance_signer` is limited to isolated-staging
  deployment-observation attestations using caller-provided keys; it has no
  application or scanner runtime integration and grants no production signing
  or promotion authority.

## Phase 4C test-only allowance (2026-11-23)
- `engine.forward_provenance_checkpoint_store` exercises the Phase 4C
  checkpoint algorithm against disposable local SQLite staging state; it is
  not integrated into application or scanner runtime execution and does not
  establish off-host storage or production activation authority.

## Phase 4D test-only allowance (2026-11-23)
- `engine.forward_provenance_realworld_verifier` supports an operator-invoked,
  read-only staging evidence verifier; it has no application or scanner runtime
  integration and grants no production activation or promotion authority.

## Phase 4E test-only allowance (2026-11-23)
- `engine.forward_provenance_phase4e` supports a read-only research review of
  external infrastructure evidence; it has no application or scanner runtime
  integration and cannot authorize production activation.

## Web request memory test-only allowance (2026-12-01)
- `engine.web_request_memory_attribution` is an opt-in observational overlay;
  its installer requires review against the target checkout before runtime
  integration, and its tests exercise it in the meantime.

## Extended market session test-only allowance (2026-12-07)
- `engine.extended_market_session_compatibility` is a standalone,
  observation-only classifier and opt-in bar partitioner. Its intended health
  integration is not present in this checkout; tests exercise it pending
  reviewed runtime integration, without granting trading authority.
