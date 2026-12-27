"""Expirations and Greeks both work, whichever way the SPX symbol is configured."""
import pytest

from engine.options.options_data_bus import normalize_chain
from engine.options.polygon_chain import fetch_chain, fetch_expirations

EXP = "2099-12-28"


def polygon(url, params=None):
    """Answers as Polygon documents: the list knows only SPX, Greeks come only with I:SPX."""
    if "/reference/" in url:
        known = params["underlying_ticker"] in ("SPX", "SPY")
        return {"results": [{"expiration_date": EXP}] if known else []}
    symbol = url.rsplit("/", 1)[1]
    row = {"details": {"strike_price": 6900, "contract_type": params["contract_type"], "expiration_date": EXP,
                       "ticker": "O:SPXW991228C06900000"}, "last_quote": {"bid": 5, "ask": 5.2}}
    if symbol in ("I:SPX", "SPY"):
        row.update(greeks={"delta": 0.5, "gamma": 0.01}, implied_volatility=0.15)
    return {"results": [row]}


@pytest.mark.parametrize("configured", ["SPX", "I:SPX", "SPXW", "$SPX", "i:spx", " SPX ", "", "SPY"])
def test_expirations_and_greeks(configured):
    assert fetch_expirations(polygon, underlying=configured) == [EXP]
    rows = fetch_chain(polygon, EXP, "CALL", underlying=configured)
    assert rows[0]["greeks"]["delta"] == 0.5 and rows[0]["greeks"]["iv"] == 0.15
    contract = normalize_chain(rows, symbol="SPX", source="polygon")[0]
    assert (contract if isinstance(contract, dict) else vars(contract))["delta"] == 0.5


@pytest.mark.parametrize("configured,ref,snap", [
    ("NDX", "NDX", "I:NDX"), ("VIXW", "VIX", "I:VIX"), ("I:ABC", "ABC", "I:ABC"), ("QQQ", "QQQ", "QQQ")])
def test_other_symbols(configured, ref, snap):
    calls = []
    fetch_expirations(lambda u, p: calls.append(p["underlying_ticker"]), underlying=configured)
    fetch_chain(lambda u, p: calls.append(u.rsplit("/", 1)[1]), EXP, underlying=configured)
    assert calls == [ref, snap]


@pytest.mark.parametrize("ticker,snap", [("SPX", "I:SPX"), ("NVDA", "NVDA")])
def test_swing_contract_picker(monkeypatch, ticker, snap):
    import app
    urls = []
    monkeypatch.setattr(app, "safe_get_json", lambda url, **k: urls.append(url))
    app.pick_option_contract(ticker, "CALL", "SWING", 100.0)
    assert urls[0].rsplit("/", 1)[1] == snap
