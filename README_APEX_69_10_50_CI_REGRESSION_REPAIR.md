# APEX 69.10.50 — CI Regression Repair (review candidate)

**Release disposition: DO NOT RUN / DO NOT MERGE AS RELEASE READY.**
This is a staged, hash-verified repair of the original 69.10.50 overlay, not a certified execution release. Opening risk remains disabled at the HTTP, canonical-boundary and broker-adapter layers. No broker, production service, GitHub branch or Render deployment was contacted or changed.

## Basis and scope
- Original repository: `apex-engine-main(20261226-203625).zip`.
- Exact original patch: `APEX_69_10_50_Execution_Safety_Deployment_Kit.zip` (30 original overlay files hash-verified).
- Local baseline reproduced: 157 failed, 3,484 passed, 1 skipped. The reported hosted CI result was 158 failed, 3,483 passed, 1 skipped. One failure differs; this is not evidence of hosted CI infrastructure failure.
- Final exact local suite: **3,602 passed, 43 failed, 1 skipped** (137.44 seconds); 114 fewer failures than the locally reproduced baseline, a reduction of 72.6%. All remaining failures are in legacy execution/governance/lifecycle tests.
- This delta overlays the **already-patched** 69.10.50 PR. Its 36 files are not a full repository replacement. The original repository and previously delivered patch remain unchanged.
- Instrument/workflow assumptions: SPXW same-day long options, five-minute SPX signals, Eastern session 09:35 inclusive to 11:30 exclusive, QuantData and Massive/Polygon data, authenticated TradingView alerts. Broker routing remains disabled, including unattended paper sends. Limits retained: 1 contract, 1 open position, $1,500 maximum trade debit outer ceiling, $1,000 daily loss cap (remaining daily debit budget can be smaller), 3 trades/day, 15-minute cooldown and max 5-minute hold policy. The time-exit helper is not an active verified watchdog. Limits are not guarantees of realized losses. Actual IBKR integration and live data contracts were not verified.

## Confirmed defects and repairs
Line numbers below refer to the original released PR where applicable.

| Severity | Area | File and line/function | Confirmed defect | Implemented change |
|---|---|---|---|---|
| High | Pricing | engine/options/options_data_bus.py:140 normalize_contract | Provider last_updated alias dropped; stale/fresh chains collapse to score 65. | Restore actual event timestamp alias; keep signed age; age-only input still cannot certify freshness. |
| High | Release | config/apex_release_manifest.json:712 | semantic_version remained 69.10.48 with 69.10.50 application version. | Set all three version fields to 69.10.50; no guardrail changes. |
| High | Runtime | engine/execution/point_in_time_replay_691050.py; engine/execution/trade_routes.py | New quote replay module was unreachable by runtime and architecture guard rejected it. | Authenticated POST /api/paper/traderspost/quote-replay; strict request shape and bounded inputs; simulation only, no broker mutation, no promotion authority. Capability registry includes route. |
| High | Feature storage | engine/feature_store_db.py:287 load_training_pairs; load_similarity_candidates | DB capture usually occurs after decision, yet original release rejected any such write; historical results empty. | Check source availability per feature, matching feature/label identity, actual capture from decision through settlement, label write/revision before evaluation cutoff or query, 300-second embargo. Internal naive clock documented as ET with DST ambiguity rejected; external timestamps still strict. |
| High | Flow | engine/flow_confirmation.py:137,152; engine/flow_tape.py:204 _normalize_row | Blocked flow returned partial schema, causing KeyErrors; normalized tape discarded provider event timestamps. | Preserve actual tradeTime/explicit event timestamp; blocked flow returns full null confirmation fields and zero directional confidence, no synthetic timestamps. |
| High | Risk diagnostics | engine/quantdata_confirmation_risk_policy.py:207,275 evaluate | Cached age fields could override event freshness; broker ledger missing. | Recompute freshness using actual observed_at; future/missing clocks fail closed. Runtime still explicitly broker-unverified. |
| Medium | Config | engine/configuration_governance.py; app.py:7060 | APEX_WEBHOOK_EVENT_DB read at runtime but omitted from registry. | Register optional database path so drift guard recognizes it. |
| Medium | Webhook | app.py:7064 _record_tv_management; 7194 _process_tv_entry | Strategy identifier case/format differed between classifier, event key and state. | Canonicalize stored strategy ID/bar time; preserve durable no-retry rule and closed-bar admission. |
| Medium | Grades | engine/outcome_grader.py:34 run_grader; signal_evaluator.py:395 sync_completed_to_learning, recent_signals | Grader sorted ISO strings rather than instants; quarantine returned a hardcoded count; legacy P&L shown as if verified. | Order candidates by SQLite Julian instant and revalidate with aware datetime; count actual quarantined outcomes; suppress P&L on hydrated signal log, mark legacy/unverified separately. |

## Design decisions and regression-test migration
- A valid preview is not permission to send an order. The existing 69.10.50 opening and order-change quarantine remains in place.
- Quote replay returns **simulated** P&L only, from exact OSI and timestamped executable-side quotes. API output is caller-supplied evidence, not a broker fill or promotable result.
- No reinstatement of age-only quotes, unsourced time-of-day provider prints, naive webhook time, in-memory dedupe, resending uncertain events, assumed order absence, or synthetic P&L promotion.
- Changed older test fixtures to provide genuine timestamps, unique flow print identities, chronological write/settlement times and exact OSI values. Replaced tests explicitly expecting unsafe legacy behavior with tests expecting the new failure/absence contract. Existing assertions for separation, schema, safety, cost, and positive paths were retained where compatible. No pytest skip, xfail, or additions to ci/known_failures.txt were made.
- The read-only TradersPost auth check keeps the configured send_enabled field for compatibility and separately returns order_dispatch_enabled=false. A configured send flag is not authorization.

## Release-blocking gaps (not fixed/certified in this package)
1. **Opening/management lifecycle:** engine/execution/canonical_execution.py:133 _open_risk, :313 execute_change, engine/brokers/etrade_adapter.py:444 place_order. Quarantine prevents older fake-broker opening successes, so legacy lifecycle tests cannot seed working orders, stops or partial fills. The order lifecycle must be tested using a separately isolated fake transport/seeded ledger and explicit no-network safeguards, covering unknown requests, partial fills, rejected stops, kill-switch, flatten, and surviving restarts. Do not remove the quarantine merely to satisfy tests. Protective stop changes also require proven risk-reduction and broker readback.
2. **Broker identity and risk authority:** engine/execution/order_manager.py:196 _resolve, :256 _limit_blockers; engine/quantdata_runtime_context.py:197 broker_verified=False. Missing broker client IDs, position/ledger reconciliation, reservation of open/pending debit, and stale/missing broker state prevent unattended broker-connected paper operation. No IBKR adapter certification, order acknowledgments or account isolation proof in the supplied evidence. E*TRADE sandbox is not an acceptable substitute for certified IBKR paper.
3. **Scanner provenance:** scanner_worker.py:219 _hlce_snapshot_provider can return a cached last_result; :395 evidence_sample_price is called with price only, so historical_evidence_lifecycle.sample_price/ evidence_pipeline.record_price can timestamp a cached observation by write time. This is a remaining confirmed point-in-time risk; the provider's price event time must be propagated, duplicates rejected, and stale/undated price capture quarantined. The new grader checks path completeness but cannot establish that existing price_samples carry valid source event timestamps.
4. **Opening range:** engine/dual_horizon_forecast_integrity.py:28 requires source evidence; the supplied repository has no verified production call to opening_range_evidence. Actual daily key level source linkage is not certified.
5. **Other gaps:** broker token type/rotation, actual feed entitlements and latency, historical chain survivorship, real quote arrival-time quality, broker fill commissions/contract multipliers, partial fill and stop behavior, model probability calibration and walk-forward expectancy after costs were not certified from the repository. No profitability or production-readiness claim.

## Top failure sequences and proof required
1. Fresh and stale provider quotes lose last_updated -> quote ages become unknown -> equal chain ranking -> stale candidate ranks alongside fresh. Proof: tests/test_chain_quality_pricing.py and tests/test_chain_quality.py assert separation and age from source.
2. A legitimate pre-decision feature is written milliseconds after decision -> old query excludes it -> training/eval cohort silently collapses. Proof: tests/test_feature_store.py and tests/test_feature_store_writer.py check feature/label isolation, late source, capture, settlement and revision exclusion.
3. A time-undated flow print causes partial post_cluster_confirmation -> consumer accesses confirmation / flow_authenticity keys -> KeyError or misleading analytics. Proof: tests/test_flow_confirmation.py validates both verified campaign growth and complete unverified response; provider trade epoch survives tape/classifier.
4. An authenticated entry alert is accepted, processing fails after durable claim -> resent alert would be unsafe if reclaimed -> repeat entry or notification. Proof: tests/test_audit_steps_1_3.py sends deterministic RTH alerts and duplicates across failure; durable failure stays FAILED_UNCERTAIN; old/undated events rejected.
5. Opening order response lost, broker accepts part of order, stop rejected -> exposure without stop -> a repeated entry or incorrect flatten can increase exposure. Remaining proof: tests/test_audit_steps_5_7.py must exercise lifecycle with isolated fake broker; do not bypass authority for real E*TRADE/IBKR. Additional scanner replay must prove a cached quote cannot become a new market sample.

## Applying to an isolated checkout for review
1. Check out the existing 69.10.50 PR in a fresh local branch/worktree; do not deploy. This kit is **not** intended for an unpatched base.
2. Extract this ZIP outside your checkout. From the extracted directory:
```bash
python verify_apply.py --repo /path/to/apex-engine-main
# review only: after all hashes pass and you have a clean local branch
python verify_apply.py --repo /path/to/apex-engine-main --apply
cd /path/to/apex-engine-main
git diff --stat
git diff --check
```
3. Review the source and fixture changes; verify CI configuration, especially zero changes to known_failures. Run focused tests and then the full existing CI job. Do not merge until the entire suite is genuinely green and the gaps above are retired.
4. The patch helper checks all old/new hashes before changing files. It never commits, pushes, deploys or calls a broker. It refuses a conflicting base, and is idempotent when all target hashes already match. Operation is per-file atomic, not a repository-wide transaction; use a clean disposable checkout so recovery is straightforward.

## Test results
See TEST_RESULTS.txt for actual local runs and remaining failing node IDs. No full green claim, no live order or paper order evidence.
