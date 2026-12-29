"""Old quotes fail the chain check, and recommendations say why when there are none."""
import datetime as dt

import pytest
from flask import Flask

from engine.chain_quality import evaluate_chain_quality
from engine.execution import trade_routes
from engine.options.options_data_bus import OptionsDataBus
from engine.options.spx_quote import SpxQuote


def row(strike, delta, age=1.0, spread=0.02):
    mid = max(0.1, 40 * delta)
    return {"strike": strike, "side": "CALL", "bid": round(mid * (1 - spread / 2), 2), "ask": round(mid * (1 + spread / 2), 2),
            "spread_pct": spread * 100, "quote_age_seconds": age, "volume": 500, "open_interest": 500,
            "delta": delta, "gamma": .01, "iv": .1}


NEAR = [(6890, .7), (6895, .6), (6900, .5), (6905, .4), (6910, .3)]
FAR = [(6950 + 5 * i, .01) for i in range(20)]


def chain(near_age, far_age=None):
    return [row(s, d, near_age) for s, d in NEAR] + ([row(s, d, far_age) for s, d in FAR] if far_age else [])


@pytest.mark.parametrize("rows,passes", [
    (chain(1), True), (chain(15), True), (chain(16), False), (chain(900), False), (chain(230283), False),
    (chain(1, 300), True),                              # far strikes rarely update, even live
    (chain(900, 1), False),
    ([row(s, d, 1 if i < 3 else 60) for i, (s, d) in enumerate(NEAR)], True),       # 60% fresh
    ([row(s, d, 1 if i < 2 else 60) for i, (s, d) in enumerate(NEAR)], False),      # 40% fresh
    ([row(s, None or .5, None) for s, _ in NEAR], False),
])
def test_gate_needs_fresh_quotes(rows, passes):
    q = evaluate_chain_quality(rows)
    assert q["gate_passed"] is passes and bool(q["gate_failures"]) is not passes


def test_good_scores_no_longer_hide_stale_quotes():
    q = evaluate_chain_quality(chain(230283))
    assert q["score"] >= 70 and q["gate_passed"] is False and "stale" in q["gate_failures"][0]
    assert q["newest_quote_age_seconds"] == 230283


def test_a_contract_with_an_old_quote_is_not_recommended():
    rows = chain(1)
    rows[2]["quote_age_seconds"] = 25                   # the order check would refuse it
    picks = OptionsDataBus().recommend_contracts(rows, spot=6900, chain_quality=evaluate_chain_quality(rows))
    assert picks and 6900 not in {p["strike"] for p in picks}


# ── the page ────────────────────────────────────────────────────────────────
def page(monkeypatch, rows, quote):
    class Bus(OptionsDataBus):
        def get_chain(self, *a):
            return {"contracts": rows, "source": "polygon", "chain_quality": evaluate_chain_quality(rows)}
    monkeypatch.setattr(trade_routes, "_bus", Bus)
    monkeypatch.setattr(trade_routes, "audit", lambda *a, **k: None)
    app = Flask(__name__)
    trade_routes.register_trade_routes(app, spot_quote_provider=(lambda: quote) if quote is not None else None,
                                       spot_provider=lambda: 6900)
    return app.test_client().get("/api/trade/spx/recommended-contracts?expiration=2026-12-28&side=CALL").get_json()["data"]


LIVE = {"price": 6900.0, "age_seconds": 2.0, "source": "polygon_index_snapshot"}


def test_page_recommends_on_live_data(monkeypatch):
    for name in ("TRADE_MAX_RISK_PER_TRADE", "TRADE_MAX_DAILY_LOSS"):
        monkeypatch.setenv(name, "9000")                # these contracts cost more than $1,000
    data = page(monkeypatch, chain(1), LIVE)
    assert data["recommended"][0]["strike"] == 6900 and data["reasons"] == [] and data["spot"] == 6900


def test_page_says_when_everything_is_over_the_risk_limit(monkeypatch):
    monkeypatch.setenv("TRADE_MAX_RISK_PER_TRADE", "50")
    data = page(monkeypatch, chain(1), LIVE)
    assert data["recommended"] == [] and "$50 risk limit" in data["reasons"][0]


@pytest.mark.parametrize("rows,quote,words", [
    (chain(230283), LIVE, "64 hours old"), (chain(900), LIVE, "15 minutes old"), ([], LIVE, "No option contracts"),
    (chain(1), {}, "SPX price is unavailable"), (chain(1), {**LIVE, "age_seconds": 61}, "SPX price is 61 seconds old"),
    (chain(1), None, "unknown time"), ([row(s, d, 1, .14) for s, d in NEAR], LIVE, "narrow enough"),
])
def test_page_says_why_it_is_empty(monkeypatch, rows, quote, words):
    data = page(monkeypatch, rows, quote)
    assert data["recommended"] == [] and words in " ".join(data["reasons"])


# ── the SPX price ───────────────────────────────────────────────────────────
def snapshot(price, at):
    return {"results": [{"ticker": "I:SPX", "value": price, "last_updated": int(at * 1e9)}]}


def test_price_carries_its_own_age():
    now = [1000.0]
    q = SpxQuote(lambda *a, **k: snapshot(6900, 940), lambda: [], clock=lambda: now[0])
    assert q.get() == {"price": 6900.0, "age_seconds": 60.0, "source": "polygon_index_snapshot"}
    now[0] = 1004.0                                     # cached, and still ageing
    assert q.get()["age_seconds"] == 64.0


def test_requests_are_cached_and_a_dead_source_is_not_hammered():
    now, calls = [1000.0], []
    q = SpxQuote(lambda *a, **k: calls.append(1), lambda: [], clock=lambda: now[0])
    for t in (1000, 1001, 1010, 1029):
        now[0] = float(t)
        assert q.get(minute_bars=False) == {}
    assert len(calls) == 1
    now[0] = 1031.0
    q.get()
    assert len(calls) == 2


@pytest.mark.parametrize("answer", [None, {}, {"results": []}, {"results": [{"ticker": "I:SPX", "error": "NOT_ENTITLED"}]},
                                    {"results": [{"ticker": "I:SPX", "value": 6900}]}])
def test_minute_bars_stand_in(answer):
    bars = [{"c": 6890, "t": 880_000}, {"c": 6901, "t": 940_000}]
    q = SpxQuote(lambda *a, **k: answer, lambda: bars, clock=lambda: 1010.0)
    assert q.get(minute_bars=False) == {}
    assert q.get() == {"price": 6901.0, "age_seconds": 10.0, "source": "polygon_minute_bar"}


def test_failures_give_no_price():
    def boom(*a, **k):
        raise RuntimeError("down")
    assert SpxQuote(boom, boom).get() == {}


def test_a_restarted_worker_still_centres_the_chain(monkeypatch):
    """The dashboard result is empty after a restart; the strike window must not be."""
    import app
    windows = []

    def polygon(url, params=None, **k):
        if url.endswith("/v3/snapshot"):
            return snapshot(6900, dt.datetime.now().timestamp())
        windows.append((params or {}).get("strike_price.gte"))
        return {"results": []}
    monkeypatch.setattr(app, "safe_get_json", polygon)
    monkeypatch.setattr(app, "POLYGON_API_KEY", "x")
    monkeypatch.setitem(app.STATE, "last_result", None)
    app._SPX_QUOTE.__init__(app._SPX_QUOTE._get_json, lambda: [])
    app._poly_chain_fetcher("SPX", "2026-12-28", "CALL")
    assert windows == [int(6900 * .95)]
