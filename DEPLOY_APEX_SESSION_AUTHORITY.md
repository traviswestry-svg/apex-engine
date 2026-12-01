# APEX Session Authority Hardening — Deploy the completion delta

Baseline archive: `apex-engine-main(20261130-110813).zip` (APEX 69.10.47). This is a **three-Python-file delta** only. The main calendar, E*TRADE risk guards, dashboard, and existing test module are **already present in the baseline**. Never overwrite them using the older `Review_Candidate.zip`.

## Contents

- `engine/execution/traderspost_paper.py` — canonical regular-session checks for paper signal construction; retains its existing dispatch authorization block.
- `engine/execution/paper_order_preflight.py` — independent read-only calendar check, retaining the established 09:35–11:30 ET entry window and disabled execution authority.
- `tests/test_apex_session_authority_paper_closure.py` — deterministic paper-session tests.
- `CHANGED_FILES_SESSION_AUTHORITY.md`, `RELEASE_NOTES_SESSION_AUTHORITY.md`, `SHA256_MANIFEST_SESSION_AUTHORITY.json`.

## Important: check deployed source before changing anything

The observed deployed commit on December 1 was `b0dbe7ec4f6556571c94076e560cdd2d461330ae`. Its `engine/execution/traderspost_paper.py` **already contained** a canonical calendar import and `rth_open(when)` at line 76. Consequently, some or all of this delta may already be deployed. **Do not blindly upload or overwrite files**. Compare the current SHA-256 hashes of all three target files against the expected hashes below. If identical, the delta is already in the current tree and there is nothing to apply. If different from both the baseline and target hashes, stop and reconcile the newer changes.

Expected baseline SHA-256 (Nov 30 archive):

```
engine/execution/traderspost_paper.py     41b06be8831ac6d71d87aea6bcea862219804ccfb12ecf2102bfe30f47cedc3a
engine/execution/paper_order_preflight.py 4f19180a58eccc5c404227377d52e6a7cde23dc5a5ae52fb2d92e1a79227094b
```

Expected completed-delta SHA-256:

```
engine/execution/traderspost_paper.py                f0d8ec3762602fac6aa32a1dd5fca615759464f1cfd2c7a808ba85ba20f453b9
engine/execution/paper_order_preflight.py            043d94d8068a8194e7181ecb28bbbc32f67bdf631af15893f4b7f54ce48fc7a5
tests/test_apex_session_authority_paper_closure.py    032204dfa31b163d70975b6aed0346b76ad3cbf637a46da745d379a54c1b4364
```

Read-only check on the intended Git checkout:

```bash
cd ~/project/src
git rev-parse HEAD
git status --short
sha256sum engine/execution/traderspost_paper.py engine/execution/paper_order_preflight.py
if test -f tests/test_apex_session_authority_paper_closure.py; then sha256sum tests/test_apex_session_authority_paper_closure.py; fi
```

## Safely applying an outstanding delta

1. Use a separate working branch or staging checkout of the **same** source commit. Do not modify a running production container.
2. Download and unzip `APEX_Session_Authority_Hardening_Completion_Delta_Nov30.zip` into a temporary directory.
3. Verify both target implementation files match the **baseline hashes** above before copying. If a file already matches its **completed-delta hash**, leave it unchanged. If neither hash matches, **stop**—the checkout differs from the audited baseline.
4. Copy **only the files that are actually missing the delta**, preserving relative paths. Do not deploy any unrelated audit carryovers.
5. Keep `APEX_LIVE_ORDER_ROUTING_ENABLED=false`; do not bypass the paper gateway's hardcoded dispatch denial or change broker settings.
6. Run tests in isolated CI/staging with pinned dependencies, not in a live Render Shell. The production virtual environment previously reported `No module named pytest`.

Suggested focused CI command:

```bash
python -m pytest -q \
  tests/test_apex_session_authority_hardening.py \
  tests/test_apex_session_authority_paper_closure.py \
  tests/test_apex_69_10_39_traderspost_paper.py \
  tests/test_apex_69_10_39_traderspost_auth_check.py
```

Then run the project's **full** CI suite with Flask and other pinned test dependencies. Confirm zero broker calls for rejected preview-to-place requests and fail-closed behavior on early closes, unknown dates, and forged client session labels.

## Promotion and rollback

- Approve a Git commit and release manifest entry only for the exact promoted files. Record commit SHA, CI output, approver, and source-file hashes.
- Deploy through the project's normal source-controlled Render pipeline. Verify the actual deployed source SHA and repeat calendar checks.
- If health checks or regressions fail, roll back the **specific promotion commit** using normal source-control/Render rollback procedure; do not manually restore unknown older code onto newer code.
- Even with passing code tests, live execution remains **NO_GO** until independent emergency exchange-halt/unscheduled closure authority, broker reconciliation, daily-loss enforcement, and operational sign-off are completed.

This package does not itself deploy any code or grant execution authority.
