# Changed files — Extended Market Session Compatibility v1

| Path | Change | Authority impact |
|---|---|---|
| `engine/extended_market_session_compatibility.py` | New; informational venue/session classification and opt-in bar segregation | None |
| `tests/test_extended_market_session_compatibility.py` | New deterministic suite | None |
| `app.py` via `app.py.patch` | Add read-only `extended_market_session_compatibility` key to `/health` | None |

No changes to `engine/canonical_market_calendar.py`, `engine/execution/`, `session_status()`, any scanner loop, trading windows, order-routing configuration, or database. This is a separate release from Session Authority Hardening, Web Request Memory Attribution v1, and audit carryover.
