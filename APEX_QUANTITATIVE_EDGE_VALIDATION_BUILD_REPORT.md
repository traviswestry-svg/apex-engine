# APEX Quantitative Edge Validation — v1.0.0 candidate

**Baseline:** `apex-engine-main(20261219-195100).zip`, archive commit `4fe8bb1b99790219b6d00e90a3cba5e6e150ab09`, release manifest APEX 69.10.47 (Paper Execution Lifecycle Validation).

**Classification:** SHADOW_RESEARCH_ONLY; read-only; no production certification, no deployment performed. The candidate retains baseline release identity rather than assigning a new production release number.

## Purpose

Measure the statistical characteristics of APEX's existing canonical SPX directional decisions in the five-minute research window. This is an independently reviewable diagnostic surface, not a second scoring or recommendation engine. No changes are made to the canonical Institutional Decision Object, scanner, decision grading, risk limits, contract selector, position sizing, calibration activation, execution boundary, or TradersPost dispatch.

## Measurement contract

The report reads the existing `decisions` and `grading_results` tables through the canonical SQLite read-only connection. It does not initialize or migrate the evidence database, heal corrupt files, write grades, backfill history, or request market data. Missing stores/tables return waiting states. Read errors return a degraded state with no partial results.

1. One canonical `decision_id`, with matching persisted snapshot identity, direction, action, session and timestamp.
2. SPX, explicitly `MARKET_OPEN`, weekdays, research start 09:35 ET inclusive, 11:30 ET exclusive. This is a study filter, not a change to entry policy.
3. Canonically `GRADED` and learning-eligible, exactly 300-second grade and outcome horizon, explicit bounded price-query window, matching start/end, at least two recorded price samples, terminal timestamp 240–300 seconds after the decision, grade at/after the end and not future-dated. Entry, calculated directional move, direction correctness, MFE and MAE must reconcile. Older grades without these proof fields are excluded; there is no synthetic recovery.
4. Separate `ACTIONABLE_DIRECTIONAL` and `OBSERVATIONAL_ABSTENTION` cohorts from captured flags. The latter is a directional counterfactual only and is not an executable or missed trade. Hold/exit/manage decisions are excluded.
5. Sort by timestamp and decision ID, and keep the earliest complete five-minute window in each decision class; overlapping windows in the same class are skipped. Cross-class observations are never pooled. This avoids treating frequent scanner observations as independent trades, though selection/availability and intraday dependence remain limitations.
6. Partition observed session dates into earlier and recent (last approximately 30% of distinct sessions, no date shared). No fitting, threshold search, or performance-driven selection is performed. This is a descriptive chronological comparison, not a prospective preregistered holdout.

## Research metrics

- Positive terminal directional movement and positive recorded favorable-excursion rates.
- Mean/median terminal SPX points, mean maximum favorable excursion, mean absolute maximum adverse excursion.
- Session-balanced positive rate and mean directional points; deterministic whole-session bootstrap interval for the latter when sample thresholds are met. The interval is descriptive and does not prove profitability or eliminate between-session dependence.
- Recent-period breakdowns by direction, setup, time of day, frozen gamma regime, market regime, ordinal confidence band, flow-independence bucket, and captured release. Missing/ambiguous context remains `UNKNOWN`; categories are bounded and ordered by sample count, not favorable results.
- Fixed higher/lower flow-independence comparison within direction × time × gamma × setup × release strata. Both groups need the same sample threshold. This is observational conditional association, not verified incremental predictive value, directional confirmation, or causal effect.
- A sample threshold of at least **30 non-overlapping observations and 10 distinct sessions** per cohort or stratum. These are conservative research defaults, not APEX decision thresholds. The report may show descriptive estimates below threshold, labelled insufficient sample.

Gamma categorization requires the exact frozen decision-time gamma snapshot ID to agree with the persisted grade, fresh and temporally valid provenance, a live/captured evidence class, and valid timestamps. No newest-gamma substitution is allowed. Flow requires captured available evidence, positive event count, and an in-range independence factor; the existing NO_FLOW fallback of 1.0 is rejected. Neither missing gamma nor missing flow is treated as negative or positive evidence.

### Option economics is intentionally unavailable

Underlying SPX point movement is not option P&L. The current evidence ledger does not include independently linked, exact same-contract SPXW entry and exit quotes, proven quote identity, and fees. The paper gateway quote rows are tied to a signal but do not independently identify the quoted contract. The candidate therefore reports `UNAVAILABLE_EXACT_CONTRACT_QUOTE_EVIDENCE` with null option P&L. Directional order-flow confirmation, executable fills, slippage, fees, option expectancy, and automatic calibration benefit are not claimed. A separately reviewed exact-contract quote-evidence capture project is required before measuring option expectancy.

## Integration and access

No new environment variables, dependencies, database tables, scheduled jobs, or feature collectors. Existing APEX authentication applies; the API is GET-only.

| Surface | Path |
|---|---|
| Dashboard | `/apex_os/quantitative-edge-validation` (also linked from APEX OS) |
| Research JSON | `/api/research/quantitative-edge-validation` |
| Capability/guardrails | `/api/research/quantitative-edge-validation/capability` |

The default report examines the newest 10,000 SPX ledger rows ordered by stored observation time; `?limit=1000` can reduce the request and the maximum is 20,000. Truncation is disclosed and the report is not a complete historical inventory if truncated. It does not call the legacy grader or Trigger Observatory. The same canonical five-minute outcome contract underlies the study; the existing trigger-level reports remain unchanged.

## Validation performed

- Pinned APEX runtime dependencies from `requirements.txt` installed into a disposable test directory (not added to the deliverable).
- Focused test suite: 44 passed, including eight new QEV tests, architecture integrity, canonical evidence capture, five-minute trigger observation integrity, paper lifecycle validation, historical effectiveness, and confidence calibration audit. One unrelated dependency deprecation warning. All fixtures are synthetic/offline; no live trading performance was measured.
- New tests cover missing/corrupt/uninitialized stores with no writes/healing, canonical identity/grade integrity, late/early/future outcomes, no-flow and gamma provenance, sample-window overlaps, separate abstentions, deterministic chronological statistics, stratified flow comparison, bounded queries, GET-only route and dashboard rendering.
- Offline APEX application import succeeded, registering the three GET-only research routes. 958 distinct URL paths were observed; existing runtime route audit reported healthy. Architecture integrity reported HEALTHY, aligned release identity, zero missing modules and zero duplicate routes.
- Actual composed application smoke test: unauthenticated research API returned 401, authenticated research API and dashboard returned 200, and an authenticated POST to the report returned 405. Empty offline evidence correctly reported `COLLECTING_EVIDENCE`.
- Python syntax compilation of the new modules and canonical app passed. Full repository GitHub CI and deployed runtime monitoring remain required; neither was performed here.

## Deployment and rollback

1. Confirm the target branch matches the baseline archive/commit; create a candidate branch and inspect the working tree before applying the overlay. Do not overwrite uncommitted changes.
2. Extract only the included paths over that matching source tree. Review `git diff`; no decision/execution/risk modules or scanner changes should appear. The existing release identity is deliberately retained until an explicit release promotion.
3. Run `python -m pytest -q tests/test_quantitative_edge_validation.py`, the focused regression command below, and normal APEX GitHub CI before any merge. Do not enable live or paper order dispatch for this change.
4. After an independently approved deployment, use the existing authenticated APEX session to check the capability route (all authority flags false), the research JSON report, and the dashboard. `WAITING_FOR_EVIDENCE_DB`, `WAITING_FOR_CANONICAL_LEDGER_SCHEMA` or `COLLECTING_EVIDENCE` is acceptable until genuine evidence exists. `DEGRADED_EVIDENCE_READ` requires read-side investigation; it must not trigger data fabrication or write-side healing.
5. Rollback by reverting the candidate commit. No schema or configuration migration and no evidence deletion are required.

```bash
python -m pytest -q \
  tests/test_quantitative_edge_validation.py \
  tests/test_apex_67_2_architecture_integrity.py \
  tests/test_apex_69_0_unified_historical_evidence_lifecycle.py \
  tests/test_apex_69_9_5_five_minute_observation_integrity.py \
  tests/test_apex_69_10_47_paper_lifecycle_validation.py \
  tests/test_apex_66_7_historical_effectiveness.py \
  tests/test_apex_66_8_confidence_calibration_audit.py
```

## Changed-file manifest

- `engine/quantitative_edge_validation.py` — bounded canonical ledger research reader and descriptive statistics.
- `engine/quantitative_edge_validation_routes.py` — read-only capability, API and dashboard registration.
- `app.py` — optional import and route registration only.
- `templates/quantitative_edge_validation.html` — research dashboard.
- `templates/apex_os.html` — single navigation link.
- `config/apex_capability_registry.yaml` — capability entry with no decision authority.
- `config/apex_release_manifest.json` — research-only guardrails; baseline release identity preserved.
- `tests/test_quantitative_edge_validation.py` — offline regression suite.
- `APEX_QUANTITATIVE_EDGE_VALIDATION_BUILD_REPORT.md` — this build report.

No other source changes are included in the candidate ZIP.
