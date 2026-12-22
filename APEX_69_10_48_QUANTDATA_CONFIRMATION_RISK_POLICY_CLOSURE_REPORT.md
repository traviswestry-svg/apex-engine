# APEX 69.10.48 QuantData Confirmation and Risk Policy Closure

## Release outcome

APEX 69.10.48 adds a deterministic, fail-closed confirmation layer around the existing SPX thesis. It reuses the established QuantData tape/classifier/cluster path and TradingView webhook state. It does not create a direction, submit an order, mutate a broker, enable live routing, or acquire execution authority.

## Confirmation contract

A setup is `CONFIRMED` only when every gate passes:

1. An existing canonical SPX bullish or bearish direction is present.
2. Current time is inside 09:35–11:30 ET, with 11:30 excluded.
3. Same-direction flow persists across at least three prints and at least two distinct strikes.
4. The cluster lasts no more than five minutes and spans no more than 20 strike points.
5. Two-minute flow persistence, post-cluster SPX price response, and ES confirmation are all true.
6. QuantData gamma/key-level context and the volatility regime are present and fresh.
7. A fresh TradingView webhook agrees with the pre-existing direction.
8. The risk session remains within every canonical limit.

Missing, stale, malformed, opposing, or incomplete evidence produces `BLOCKED`. A single large print cannot qualify.

## Canonical risk policy

| Control | Limit |
|---|---:|
| Maximum risk per trade | $2,000 |
| Daily realized-loss lockout | $1,000 |
| Maximum trades per day | 3 |
| Cooldown | 900 seconds / 15 minutes |
| Maximum hold policy | 300 seconds / 5 minutes |
| Entry window | 09:35–11:30 ET, end exclusive |
| QuantData poll interval | 30 seconds |

The single-leg and complex-strategy execution guards now enforce the 09:35 start boundary. Render configuration declares the same limits.

## API

`GET /api/quantdata/confirmation-risk-closure`

The endpoint is read-only. `POST` is not registered. Its response explicitly reports `creates_signal=false`, `execution_authority=false`, `may_send_order=false`, `broker_mutation=false`, `live_order_routing_enabled=false`, and `human_confirmation_required=true`.

## Persistent pytest baseline fix

`pytest==9.2.0` is pinned in `requirements.txt`. Render's existing `pip install -r requirements.txt` build command will therefore reinstall pytest on each new instance. Installing pytest interactively in a Render shell is no longer required after deployment.

## Validation

- New closure suite: 11 passed.
- Closure plus session-authority suite: 20 passed, 15 subtests passed.
- Full repository suite: **3,381 passed, 1 skipped, 30 subtests passed**.
- Expected skip: prior Render evidence-collector audit dependency unavailable.
- Python compilation: passed for the new modules and `app.py`.
- No live provider credentials or broker calls were required for validation.

## Principal files

- `engine/quantdata_confirmation_risk_policy.py`
- `engine/quantdata_confirmation_risk_routes.py`
- `engine/execution/trade_risk_guard.py`
- `app.py`
- `render.yaml`
- `requirements.txt`
- `config/apex_release_manifest.json`
- `config/apex_capability_registry.yaml`
- `engine/configuration_governance.py`
- `tests/test_apex_69_10_48_quantdata_confirmation_risk_policy_closure.py`

## Deployment check

After deployment, run:

```bash
python -m pytest --version
python -m pytest -q --lf
python -m pytest -q
```

Then call the GET endpoint and confirm it returns `BLOCKED` until all fresh evidence and risk-session fields are present. That fail-closed response is the expected safe startup behavior.
