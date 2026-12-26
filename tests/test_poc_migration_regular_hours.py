"""POC migration must describe the regular session, not the opening gap."""
import datetime as dt
from zoneinfo import ZoneInfo

import pytest

import app

ET = ZoneInfo("America/New_York")
OVERNIGHT = 7396.0


def minutes(h, m=0):
    return h * 60 + m


def feed(monkeypatch, now, path, *, close=minutes(16), prior=None, spx=True, spy_ratio=10.0):
    """Polygon stand-in. ``path(minutes since open)`` is SPX in regular hours."""
    days = [(now.date(), path, close)] + ([prior] if prior else [])

    def bars(url):
        index = "I:SPX" in url
        if index and not spx:
            return []
        out = []
        for day, price, end in sorted(days, key=lambda d: d[0]):
            for minute in range(minutes(9, 30) if index else 0, end if index else minutes(20), 5):
                when = dt.datetime.combine(day, dt.time(), ET) + dt.timedelta(minutes=minute)
                if when >= now:
                    continue
                regular = minutes(9, 30) <= minute < end
                p = (price(minute - minutes(9, 30)) if regular else OVERNIGHT) / (1 if index else spy_ratio)
                out.append({"t": int(when.timestamp() * 1000), "o": p, "h": p, "l": p, "c": p,
                            "v": 0 if index else 1_000_000 if regular else 3_000})
        return out
    monkeypatch.setattr(app, "safe_get_json", lambda url, params=None, **k: {"results": bars(url)})


def at(h, m=0, day=(2026, 12, 22)):
    return dt.datetime(*day, h, m, tzinfo=ET)


def falling(m):
    return 7440 - m * 30 / 390


def rising(m):
    return 7410 + m * 30 / 390


@pytest.mark.parametrize("now", [at(11), at(11, 30), at(13), at(15), at(16), at(19)])
@pytest.mark.parametrize("path,expected", [(falling, "FALLING"), (rising, "RISING"), (lambda m: 7420.0, "STABLE")])
def test_direction_follows_the_session_despite_a_gap_up(monkeypatch, now, path, expected):
    feed(monkeypatch, now, path)
    bundle = app._volume_profile_bundle("SPX", 1, 5)
    assert bundle["auction"]["poc_migration"] == expected
    assert bundle["auction"]["poc_migration_status"] == "READY"
    halves = bundle["prior_profile"]["total_activity"], bundle["latest_profile"]["total_activity"]
    assert 0.8 < halves[0] / halves[1] <= 1.0


@pytest.mark.parametrize("now,ready", [(at(9, 35), False), (at(10, 25), False), (at(10, 30), True)])
def test_no_direction_before_an_hour_of_trading(monkeypatch, now, ready):
    feed(monkeypatch, now, falling, prior=(dt.date(2026, 12, 21), lambda m: 7300.0, minutes(16)))
    bundle = app._volume_profile_bundle("SPX", 1, 5)
    auction = bundle["auction"]
    assert (auction["poc_migration"] != "UNKNOWN") is ready
    if not ready:
        assert auction["poc_delta"] is None and "not available yet" in auction["narrative"]
        assert "EXTENDED_TO_PRIOR_DAY_EARLY_SESSION" in bundle["profile"]["quality_flags"]
        assert bundle["profile"]["levels"]["poc"] == 7300.0      # prior session still gives levels


@pytest.mark.parametrize("now", [at(8), at(12, 0, (2026, 12, 26))])
def test_premarket_and_weekend_show_the_last_full_session(monkeypatch, now):
    feed(monkeypatch, now, falling, prior=(dt.date(2026, 12, 21), falling, minutes(16)))
    bundle = app._volume_profile_bundle("SPX", 1, 5)
    assert bundle["session_date"] == "2026-12-21" and bundle["session_bar_count"] == 78
    assert bundle["auction"]["poc_migration"] == "FALLING"


def test_half_day_ends_at_one(monkeypatch):
    feed(monkeypatch, at(17, 0, (2026, 12, 24)), falling, close=minutes(13))
    bundle = app._volume_profile_bundle("SPX", 1, 5)
    assert bundle["session_bar_count"] == 42 and bundle["auction"]["poc_migration"] == "FALLING"


def test_overnight_prices_are_not_in_the_profile(monkeypatch):
    feed(monkeypatch, at(15), falling)
    rows = app._volume_profile_bundle("SPX", 1, 5)["profile"]["profile"]
    assert min(r["price"] for r in rows) > OVERNIGHT


def test_spy_is_scaled_by_the_same_minute_not_the_last_price(monkeypatch):
    # After the close SPY sits at 739.6; SPX last printed 7420.
    feed(monkeypatch, at(19), lambda m: 7420.0)
    bundle = app._volume_profile_bundle("SPX", 1, 5)
    assert bundle["profile"]["proxy_ratio"] == 10.0 and bundle["profile"]["levels"]["poc"] == 7420.0


def test_levels_cover_the_whole_session(monkeypatch):
    feed(monkeypatch, at(16), falling)
    bundle = app._volume_profile_bundle("SPX", 1, 5)
    for name in ("poc", "vah", "val"):
        assert bundle["auction"][name] == bundle["profile"]["levels"][name]


def test_spy_prices_are_never_served_as_spx_levels(monkeypatch):
    feed(monkeypatch, at(15), falling, spx=False)
    bundle = app._volume_profile_bundle("SPX", 1, 5)
    assert not bundle["profile"].get("available") and bundle["auction"]["poc_migration"] == "UNKNOWN"
    assert "SPX_INDEX_BARS_UNAVAILABLE" in bundle["profile"]["quality_flags"]


@pytest.mark.parametrize("multiplier", [1, 5, 15])
@pytest.mark.parametrize("days", [1, 2, 5])
def test_every_timeframe_and_other_tickers_work(monkeypatch, multiplier, days):
    feed(monkeypatch, at(15), falling, prior=(dt.date(2026, 12, 21), falling, minutes(16)))
    assert app._volume_profile_bundle("SPX", days, multiplier)["auction"]["poc_migration"] == "FALLING"
    assert app._volume_profile_bundle("SPY", days, multiplier)["profile"]["available"]


def test_auction_intelligence_agrees(monkeypatch):
    feed(monkeypatch, at(15), falling)
    b = app._volume_profile_bundle("SPX", 1, 5)
    intel = app.build_auction_intelligence(current_profile=b["profile"], prior_profile=b["prior_profile"],
                                           latest_profile=b["latest_profile"], earlier_poc=None, current_price=7415.0)
    assert intel["poc_migration"]["direction"] == "FALLING"


def test_same_number_of_provider_requests_as_before(monkeypatch):
    feed(monkeypatch, at(9, 40), falling, prior=(dt.date(2026, 12, 21), falling, minutes(16)))
    inner, urls = app.safe_get_json, []
    monkeypatch.setattr(app, "safe_get_json", lambda url, **k: urls.append(url) or inner(url, **k))
    app._volume_profile_bundle("SPX", 1, 5)
    assert len(urls) == 2
