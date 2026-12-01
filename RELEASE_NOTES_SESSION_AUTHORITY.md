# APEX Session Authority Hardening — Completion Candidate

**Baseline:** apex-engine-main(20261130-110813).zip (APEX 69.10.47)
**Decision:** SOURCE-LEVEL COMPLETE FOR DOCUMENTED 2026–2027 SPX REGULAR-SESSION SCHEDULE; NO_GO FOR PRODUCTION ORDER EXECUTION.

## Included new work (delta against Nov 30 baseline)
- `engine/execution/traderspost_paper.py`: Server-authoritative `rth_open` check in paper signal construction, including holidays, early closes, unsupported years, and timezone-aware timestamps. This is defense-in-depth, not dispatch authorization. Existing hardcoded `PAPER_EXECUTION_AUTHORITY_NOT_VERIFIED_69_10_40` rejection is unchanged.
- `engine/execution/paper_order_preflight.py`: Read-only entry window now requires `rth_open` and the pre-existing 09:35-to-11:30 ET time window. Existing non-overridable execution blockers remain in place.
- `tests/test_apex_session_authority_paper_closure.py`: Deterministic session and simulated no-network / no-broker-call regression tests.

## Already integrated in the Nov 30 baseline; DO NOT overwrite
- `engine/canonical_market_calendar.py`, `app.py`, `apex_engines.py`, `engine/live_operations.py`, `engine/execution/trade_routes.py`, `engine/execution/trade_risk_guard.py`, `tests/test_apex_session_authority_hardening.py`.
- The prior risk-guard timezone fix MUST remain; using the older candidate would regress it.

## Verified primary reference
- Cboe official US options hours & holiday schedule: https://www.cboe.com/about/hours/us-options
- 2026 Cboe RTH early closes: Nov 27 and Dec 24 at 13:00 ET; 2027: Nov 26 at 13:00 ET. Cboe lists Dec 24, 2027 as a full holiday.
- This implementation governs the **conservative APEX SPX/SPXW entry window**, NOT the entire Cboe extended-hours session, futures hours, or all ETF/stock option classes.
- Emergency exchange halts and unscheduled closures are not inferred by the bounded calendar. They require an independently sourced live market-state stop before production execution authorization. Unknown years fail closed.

## Test results in local extracted tree
- Focused suite: 79 passed, 15 unittest subtests passed (calendar, historical session, SPX contract integrity, E*TRADE fake broker and TradersPost gating).
- Additional broader modules: 47 passed, 1 skipped (Flask unavailable).
- Full repository suite: collection stopped due to missing `flask` import dependency (`tests/test_adaptive_confidence_calibration.py`). This is NOT a passed full regression.
- No network dispatch, broker submission, database mutation, production deploy, or live execution enabling performed.

## Release acceptance / safety gates
1. Merge ONLY the listed deltas into the Nov 30 baseline. Verify target file checksums before replacing files; do not apply to an unknown or newer working tree.
2. Install the full pinned runtime/test dependencies in a safe CI environment; rerun the entire suite including Flask route-level tests. Test candidate preview->place requests with forged `MARKET_OPEN`, market transitions, unknown years, early closes and confirmation governance.
3. Verify actual effective hosted commit SHA and deploy state; compare exposed `session`, `is_tradeable` at 2026-12-24 13:00 ET against the canonical exchange calendar (using deterministic injected-clock tests if not that date).
4. Keep `APEX_LIVE_ORDER_ROUTING_ENABLED=false`. Do not remove TradersPost dispatch's hardcoded authority denial until independently validated canonical decision, broker reconciliation, daily loss and position exit controls exist.
5. Add a release-manifest version bump, final CHANGED_FILES, signed review, rollback and CI evidence only upon explicit promotion. The existing 69.10.47 release version remains untouched in this candidate.
6. Keep carryover findings 69.10.14 F1/F2, 69.10.29 F2 and unrelated provenance work in separately controlled releases.

**Status:** Session-authority source hardening is complete for the reviewed baseline and selected scope; complete operational signoff remains NO_GO pending CI/host verification and emergency-market-state authority.
