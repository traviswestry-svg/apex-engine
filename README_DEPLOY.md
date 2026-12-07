# APEX Extended Market Session Compatibility v1

**Source baseline:** user-supplied `apex-engine-main(20261207-101449).zip` (December 7, 2026). **Package type:** changed-files-only overlay. **Trading authority:** NONE. **Status:** source implementation tested locally; deploy only after GitHub CI review.

## Intent and scope

- Add venue-specific, **observation-only** session labels for `NASDAQ_EQUITY` and `NYSE_ARCA_EQUITY` under the new 23/5 schedule; `SPX`/`SPXW` extended Cboe context; and indicative `ES`/`MES` Globex template.
- New equities night session starts Sunday 9:00 p.m. ET (December 6, 2026); 9 p.m.–midnight belongs to **next** trading day. Overnight and regular-session data are explicitly partitionable by session and trade date.
- Preserve canonical SPX RTH authority, the existing 9:30–11:30 strategy window, E*TRADE and TradersPost guards, paper dispatch block, and production live-order disabled state.
- Add `/health.extended_market_session_compatibility` to report schedule-derived labels. **This endpoint does not confirm that a broker or feed supports a venue's night trading.**
- Add opt-in `partition_bars_by_session` to avoid silently blending night, premarket, RTH, and after-hours data. **It is not wired into APEX VWAP, CVD, or profile engines** in this initial compatibility overlay, avoiding unreviewed changes to trading decisions.

## Package contents

- `engine/extended_market_session_compatibility.py` — standalone classifier and opt-in bar partitioner.
- `tests/test_extended_market_session_compatibility.py` — deterministic regression tests.
- `app.py.patch` — additive `/health` integration only; NO full `app.py` replacement.
- `SHA256_MANIFEST.json` — hashes of package payload.

## Integration instructions (GitHub checkout, not live Render Shell)

1. Create a new branch from the **actual latest APEX repository HEAD**, and review changed-files-only patch. Do not upload or overwrite full `app.py` from the archive.
2. Copy `engine/extended_market_session_compatibility.py` to `engine/` and `tests/test_extended_market_session_compatibility.py` to `tests/`.
3. With `app.py.patch` at repository root, run `git apply --check app.py.patch`. **Stop if this fails**. Review the current hook and manually reconcile the nine-line addition rather than using `git apply --reject` or overwriting source.
4. Run `git apply app.py.patch`, then `git diff --check` and `git diff -- app.py`. Check that no execution/calendar/strategy module is modified.
5. Run `python -m pytest -q tests/test_extended_market_session_compatibility.py tests/test_apex_session_authority_hardening.py tests/test_apex_session_authority_paper_closure.py tests/test_apex_69_10_32_1_session_calendar_integrity_closure.py tests/test_premarket_es_session_integrity.py tests/test_premarket_future_session_integrity.py tests/test_apex_69_10_39_traderspost_paper.py tests/test_apex_69_10_39_traderspost_auth_check.py`.
6. Run the GitHub CI boot smoke and full ratcheted suite with pinned application dependencies. Compare against baseline and do not promote if CI fails.
7. Deploy commit through normal Render pipeline, leaving `APEX_LIVE_ORDER_ROUTING_ENABLED=false` and the TradersPost dispatch blocker unchanged. Verify `/health.extended_market_session_compatibility` and the actual Git SHA. Monitor memory limits separately.

## Rollback

Revert the single addition to `app.py`, remove the new module and test, and redeploy the previous known-good commit. No database migrations or env changes are included.

## Operational guardrails

- This is **NOT** an exchange-calendar oracle. It does not independently certify broker order acceptance, live trading halts, instrument-specific special hours, futures holiday adjustments, or data-feed completeness.
- Holiday/early-close cross-sessions are conservatively marked **unverified** or closed, particularly Cboe GTH and futures. ES regular hours are a template only.
- `SPX_RTH` is intentionally limited to existing APEX canonical cash RTH (09:30–16:00 ET, or 13:00 early-close); Cboe offers other sessions and durations that **do not change the 0DTE entry authority**.
- NYSE Arca and Nasdaq 23/5 support does not mean every broker, route, or vendor provides overnight trading or order flow. Separate feed qualification is necessary before extending analysis models.
- `partition_bars_by_session` copies bars but does not calculate VWAP/CVD/profile values. Treat its output as provenance tags until your pipeline adopts it in a separately tested change.
- Supported calendar table covers **2026–2027 only**; new years are unsupported until reviewed. Emergency halts remain out of scope.

## Authoritative schedule references (checked Dec 7, 2026)

- Nasdaq Equity Trader Alert #2026-46: https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2026-46
- NYSE Arca Regulatory Memo RM-26-08 (Nov 10 2026): https://www.nyse.com/publicdocs/nyse/markets/nyse-arca/rule-interpretations/2026/Extended_Hours_Trading_%28Arca_Equities%29_%2811.10.2026%29.pdf
- Cboe options schedule and holidays: https://www.cboe.com/about/hours/us-options
