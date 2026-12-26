# APEX 69.10.50 — Execution Safety & Point-in-Time Integrity Closure

**Status: STAGING / SHADOW RESEARCH / OFFLINE REPLAY ONLY. Do not run live or send broker-connected paper orders.**

Built against apex-engine-main(20261226-203625).zip (reported commit 023a3106a306bf9594cf3ab973057c0d1436291c). This is a 30-file overlay, not a full codebase or production database migration. The hash manifest verifies each touched file against that exact snapshot. No orders, live broker requests, deployment or production changes were made.

## 1. Governed profile

| Parameter | 69.10.50 contract |
|---|---|
| Instruments | SPX five-minute closed-bar alerts; exact same-session long SPXW 0DTE OSI for option replay |
| Entry window | 09:35 ET inclusive; 11:30 ET exclusive; canonical RTH calendar required |
| Maximum trade debit | $1,500 outer ceiling |
| Maximum daily loss budget | $1,000, subtract negative realized P&L and reserved exposure |
| Size / positions / trades | One contract / one open position / three trades per day |
| Hold / cooldown | 300 seconds / at least 900 seconds |
| Broker-connected openings and order changes | Quarantined; existing TradersPost dispatch block retained |
| Broker exits | Not certified; watchdog is a pure decision helper, not an active broker process |
| Promotion | No automatic promotion; offline quote estimates are not real fills |

The $1,500 ceiling does not supersede the $1,000 daily budget. With $800 of daily realized losses and no reserved exposure, only $200 of proposed debit plus modeled fees fits the policy. This is a conservative risk budget, not a guarantee that realized loss can be capped.

## 2. Implementation map

| Area | Exact files and functions | Safety behavior |
|---|---|---|
| Opening authority | engine/execution/safety_policy_691050.py (SafetyPolicy.budget, exit_due); engine/execution/canonical_execution.py (_open_risk, execute_change); engine/execution/trade_routes.py (_entries_enabled); engine/brokers/etrade_adapter.py (place_order, place_complex_order, place_change_order) | Unconditional quarantine on opening and change paths; existing closing/cancel methods remain separate and are disabled by staging deployment config. Do not deploy over open or working positions. |
| Reconciliation | engine/execution/order_manager.py (_resolve, _limit_blockers, settle_unknown); engine/execution/safety_state.py (unresolved); engine/execution/trade_audit.py (_redact) | Missing order-list rows do not prove non-placement; no fuzzy automatic identity matching; unresolved exposure stays quarantined. Nested audit strings redacted. |
| Contract and governance | engine/execution/trade_risk_guard.py (RiskLimits.from_env, validate_entry, validate_complex_entry); engine/execution/canonical_governance.py (_parse_epoch, governance age) | Exact same-day SPXW identity, event-time quote age, bounded risk; future, naive, nonfinite decision clocks rejected. |
| Webhooks | engine/tv_webhook_guard.py (classify, event_key, WebhookEventStore); app.py (tv_signal, _process_tv_entry, _record_tv_management, signal_is_fresh) | Explicit action, closed-bar epoch/offset timestamp, registered strategy, five-minute SPX, calendar, exclusive cutoff and max 90-second age. Management cannot enter. Durable unique claim; no memory fallback, timeout reclaim or uncertain-result retry. Separate persistent non-healing claim DB. BPSPX bypass blocked pending its event-time contract. |
| Data freshness | engine/point_in_time_691050.py (completed_index_bars, forward_minute_window); app.py (get_live_intraday_bars); engine/options/options_data_bus.py (normalize_contract, _age_seconds) | Closed, contiguous current-session index bars; no warmup using prior-day data; no age-only option quotes or future/ambiguous quote times. Strict 90-second freshness can intentionally suppress signals between bars. |
| QuantData | engine/flow_classifier.py (_observable_facts); engine/flow_confirmation.py (market_snapshot, FlowConfirmationTracker.observe, _evaluate); engine/quantdata_runtime_context.py (build_runtime_context); engine/quantdata_confirmation_risk_policy.py (evaluate, _fresh) | Immutable cluster ID plus overlapping same-key dated-print campaign; no duplicate growth; 30/120-second confirmation from initial observed marks. Missing provider clocks or broker ledger block confirmation. |
| Point-in-time labels | engine/feature_store_db.py (load_training_pairs, load_similarity_candidates); signal_evaluator.py (mark_due_signals, _persist_outcome, sync_completed_to_learning, scorecard); engine/outcome_grader.py (run_grader) | Chronological sessions, 300-second embargo before first evaluation-day ET midnight, feature write and label settlement/write/revision checks. Five complete minute bars in next aligned window; incomplete windows excluded. Directional results no longer treated as realized P&L or synchronized to trade learning. |
| Opening range | engine/dual_horizon_forecast_integrity.py (opening_range_evidence) | Range window must have elapsed; observed time and same-session source date required. Legacy undated range objects unavailable. |
| Option replay | engine/execution/point_in_time_replay_691050.py (replay); engine/execution/traderspost_paper.py (grade) | Exact OSI, event and arrival clocks, positive displayed bid/ask and size, entry ask/exit bid, 100 multiplier, both sides' explicit fees. Reject quote gaps >15 seconds, out-of-order path, missing exit or excessive delayed exit. Unkeyed legacy quote grades quarantined. |
| Pine | docs/APEX_SPX_Execution_Trigger_v3.pine; docs/APEX_SPX_Trade_Director_v4.pine | Epoch-ms bar-open timestamp; confirmed prior 15-minute EMA; bar-close cutoff and day reset; conflicting entry prevented; director stop-first confirmed-bar management with one message, no add, one holding bar. Underlying observation only. |
| Release | config/apex_release_manifest.json; config/apex_capability_registry.yaml; engine/release_manager.py; render.yaml; app.py (execution_safety_integrity) | Canonical 69.10.50 version, no env relabeling, shadow-only read-only diagnostic endpoint, routing flags false. |

Historical results are retained, not silently overwritten or certified. Pine grading starts at the next minute boundary after receipt and is an underlying-direction label, not an exact five-minute fill-to-exit return. New Pine scorecards exclude legacy unverified rows. Complete model calibration, profitability after costs, and historical lineage are not proved by this change.

## 3. Installation — isolated staging only

The attached ZIP contains files/ (repository-relative changed and new files), PATCH_MANIFEST.json, verify_apex_patch.py, this README, and TEST_RESULTS.txt.

1. Unzip the kit separately. Check out the exact audited source in a separate staging repository. Verify no open positions, working orders, or protective orders are dependent on APEX before any future production change. Use broker-native controls for existing positions.
2. From the staging repository:

    KIT=/tmp/apex-691050-kit
    python "$KIT/verify_apex_patch.py" --repo . --phase base
    git switch -c apex-69.10.50-execution-safety
    cp -a "$KIT/files/." .
    python "$KIT/verify_apex_patch.py" --repo . --phase installed
    git diff --check
    python -m compileall -q engine app.py signal_evaluator.py
    python -m unittest discover -s tests -p test_apex_69_10_50_integrity.py -v

Replace KIT with the actual extracted kit directory. If any hash fails, STOP; the source may have changed. Do not overwrite a newer branch blindly.

3. In the project staging environment, with dependencies installed using your normal workflow, run the full existing suite:

    python -m pytest -q

The local workspace lacks Flask, Requests and pytest; full startup and baseline suite were not run. Legacy tests expecting permissive alerts, live openings, or economic results from unidentified quotes may intentionally fail and must be reviewed, not blindly skipped or made green by weakening safety. Use a copy of the DB, no live credentials.

4. Confirm these staged environment variables (no secrets in source):

    APEX_LIVE_ORDER_ROUTING_ENABLED=false
    ETRADE_ENABLE_TRADING=false
    APEX_TRADERSPOST_SEND_ENABLED=false
    APEX_WEBHOOK_EVENT_DB=/data/apex_tv_webhook_events.db
    TRADE_MAX_RISK_PER_TRADE=1500
    TRADE_MAX_DAILY_LOSS=1000
    TRADE_MAX_TRADES_PER_DAY=3
    TRADE_ENTRY_START_ET=09:35
    TRADE_NO_NEW_AFTER_ET=11:30
    TRADE_COOLDOWN_SEC=900
    TRADE_MAX_HOLD_SEC=300

Verify the dedicated claim ledger is on a persistent disk, including worker restarts. The connection has auto-healing disabled. Database loss remains a blocker.

5. Start a separate staging instance using the existing startup procedure. Read:

    curl -fsS http://localhost:8000/api/execution-safety-integrity

Use actual staging URL/port. Expected: version=69.10.50, mode=SHADOW_RESEARCH_ONLY, opening_authority=false, live_opening_orders=false, broker_connected_paper_orders=false, broker_ledger_verified=false, ibkr_adapter_verified=false, automated_exit_watchdog_active=false. This route is read-only and does not contact the broker.

6. TradingView: update the two included Pine scripts in staging, confirm compilation in TradingView, use SPX five-minute chart with bar-close alert, and recreate alerts (older alerts retain old script snapshots). Source TRADINGVIEW_PINE; registered strategy IDs SPX_EXECUTION_TRIGGER_V3 and SPX_TRADE_DIRECTOR_V4_1. Existing secret through private alert configuration, never GitHub or logs. Epoch ms or ISO with explicit timezone required. No ES/MES tick alerts or BPSPX on this SPX endpoint; they need separate audited contracts.

7. During a valid RTH window, send one test/recorded alert with valid current closed-bar event time and no order-capable credentials. Confirm the first claim is processed, duplicate returns original processing status, stale/future/holiday/conflicting alerts rejected, worker restart preserves the claim, and failed/uncertain events cannot automatically retry. No order dispatch must be possible even when a configuration is mistakenly armed.

## 4. Verification

Actual execution: 26/26 targeted standard-library regression tests passed. These include concurrent claims, restart persistence, SQLite training-label revision purging, persistent signal-label grading, DST and cutoff, risk budget, campaign growth, quote gaps, strict contract replay, legacy paper economic quarantine and pure opening/hold logic. Python compileall and JSON/YAML parsing passed. See TEST_RESULTS.txt.

## 5. Unverified gaps / release blockers

- Direct IBKR paper adapter is not implemented or certified. Prior read-only TWS handshake is not order/fill certification. TradersPost dispatch remains locked.
- Existing E*TRADE close/cancel/protect/flatten logic is not end-to-end certified. No running broker-fill watchdog, certified native OCO, persistent partial-fill reconciliation or verified broker daily risk ledger. Budget and watchdog helpers are not live enforcement. With staging flags false, manage existing positions manually in the broker.
- Actual QuantData response schema, per-print event timestamps, SPX/ES mark timestamps, gamma/volatility timestamp provenance, and persistent campaign storage not verified. Gates intentionally block timestamp-less sources. Campaigns are process-memory only; reset on restart. Provider mapping requires recorded payloads.
- Actual SPXW BBO, bid/ask size, latency, queue priority, partial fills, commissions and broker fees missing. Replay is a conservative approximation using recorded quotes, not a paper fill engine. The existing bounded 2026–27 exchange calendar requires independent validation and ongoing maintenance.
- Parallel attribution and replay paths, historical adaptive archives, feature transformations, scaler fitting, survivorship, cross-provider symbol mapping, walk-forward edge and calibrated after-cost expectancy not fully audited here. Do not promote/retrain from legacy economic labels until lineage is revalidated.
- Actual Flask routes/startup, TradingView compilation, Render environment and persistent disk, full legacy pytest suite, and authenticated broker integration not tested. Existing webhook shared-secret check is not a provider-signed payload; strict timestamps and durable dedup reduce replay risk but more ingress hardening and rate/size limits are still required.
- Existing manual/direct and exit paths require separate fault-injection testing. This patch deliberately blocks old alerts/legacy grade semantics. Reconcile compatibility before activation.

## 6. Next certification gate — controlled broker-connected paper

1. Confirm the approved IBKR paper account ID, read-only connection and no live fallback.
2. Implement and certify broker ledger + persistent client order IDs, exact-contract quote provenance, atomic risk reservations, first-fill-clock watchdog, partial-fill handling, broker-native protection, kill/manual flatten controls.
3. Test accepted-but-timeout, delayed ack, process restart, partial fill with failed stop, simultaneous exits, broker outage, and manual flatten. Confirm no orphan positions, duplicate entries or working orders left behind.
4. Require actual paper fills/fees, verified fresh data and time-ordered validation before separately approving paper opening authority. Live deployment is an independent later decision.

Rollback only while flat, with a data snapshot and operator review. Preserve claim, signal and learning databases; do not restore an earlier fail-open build blindly. Do not turn broker routing flags on during rollback.
