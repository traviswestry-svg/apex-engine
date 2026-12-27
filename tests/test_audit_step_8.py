"""Step 8: grades, flow persistence, POC direction and entry score mean what they say."""
import datetime as dt
import importlib
import re
import sqlite3
from pathlib import Path

import pytest

from engine import evidence_pipeline as evidence
from engine import execution_intelligence as eie
from engine.auction import poc_direction
from engine.auction_intelligence import build_auction_intelligence
from engine.flow_classifier import classify_flow_events
from engine.flow_clusters import build_flow_clusters
from engine.flow_confirmation import FlowConfirmationTracker
from engine.outcome_grader import run_grader

ROOT = Path(__file__).resolve().parents[1]
UTC = dt.timezone.utc
T0 = dt.datetime(2026, 12, 22, 15, 0, 2, tzinfo=UTC)          # 10:00:02 ET


@pytest.fixture
def se(tmp_path, monkeypatch):
    monkeypatch.setenv("SIGNAL_EVAL_DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setenv("APEX_TRADE_LEARNING_DB", str(tmp_path / "l.db"))
    import signal_evaluator
    importlib.reload(signal_evaluator)
    yield signal_evaluator


def bar(minute, h=0.0, l=0.0, c=0.0, o=0.0, base=6900):
    at = T0.replace(second=0) + dt.timedelta(minutes=minute)
    return {"t": int(at.timestamp() * 1000), "o": base + o, "h": base + h, "l": base + l, "c": base + c}


def grade(se, bars, side="CALL", received=T0, now=None, price=6900):
    se.record_signal({"received_at": received.isoformat(), "ticker": "SPX", "signal": side, "price": price,
                      "system": "T", "score": 80})
    n = se.mark_due_signals(lambda *a: bars, now_utc=now or received + dt.timedelta(minutes=30))
    row = sqlite3.connect(se._db_path()).execute(
        "SELECT outcome, outcome_pnl, mfe_pts, mae_pts FROM pine_signals WHERE received_at=?",
        (received.isoformat(),)).fetchone()
    return n, row


# ── signal grades ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("side,s", [("CALL", 1), ("PUT", -1)])
@pytest.mark.parametrize("moves,label,pnl", [
    ({1: (9, -1, 8, 0)}, "WIN", 2.2),                 # ran to +9: the target pays 3, less 0.8 of costs
    ({1: (1, -4, -4, 0)}, "LOSS", -3.8),
    ({1: (-4, -8, -6, -5)}, "LOSS", -5.8),            # opened beyond the stop
    ({1: (5, -4, 0, 0)}, "LOSS", -3.8),               # both in one minute: assume the worst
    ({4: (2, 0, 1.5, 0)}, "WIN", 0.7),                # out at the last close
    ({4: (2, 0, 0.5, 0)}, "LOSS", -0.3),              # up half a point does not cover the spread
    ({}, "LOSS", -0.8),
])
def test_result_is_what_the_trade_could_book(se, side, s, moves, label, pnl):
    bars = []
    for m in range(5):
        fav, adv, c, o = moves.get(m, (0, 0, 0, 0))
        bars.append(bar(m, h=max(fav * s, adv * s), l=min(fav * s, adv * s), c=c * s, o=o * s))
    n, row = grade(se, bars, side)
    assert n == 1 and row[0] == label and row[1] == pnl


def test_bar_opening_as_the_window_ends_is_not_used(se):
    _, row = grade(se, [bar(m) for m in range(5)] + [bar(5, h=20)])
    assert row[:3] == ("LOSS", -0.8, 0.0)


@pytest.mark.parametrize("second,first", [(2, 0), (10, 0), (11, 1), (45, 1)])
def test_first_minute_counts_when_the_alert_is_prompt(se, second, first):
    received = T0.replace(second=second)
    bars = [bar(0, l=-5)] + [bar(m, h=2, c=2) for m in range(1, 7)]
    _, row = grade(se, bars, received=received)
    assert row[0] == ("LOSS" if first == 0 else "WIN")


@pytest.mark.parametrize("missing", range(5))
def test_missing_minute_waits_then_becomes_no_data(se, missing):
    bars = [bar(m, h=9 if m == 4 else 0) for m in range(5) if m != missing]
    n, row = grade(se, bars)
    assert n == 0 and row[0] is None
    n, row = grade(se, bars, now=T0 + dt.timedelta(days=2))
    assert n == 1 and row == ("NO_DATA", None, None, None)
    assert se.scorecard()["n"] == 0 and se.scorecard()["excluded"]["no_data"] == 1
    assert se.sync_completed_to_learning()["eligible"] == 0


def test_not_graded_before_the_window_is_over(se):
    bars = [bar(m, h=9) for m in range(5)]
    assert grade(se, bars, now=T0 + dt.timedelta(minutes=5))[0] == 0
    assert grade(se, bars, now=T0 + dt.timedelta(minutes=6))[0] == 1


def test_same_window_as_the_decision_grader(se):
    from engine.outcome_grader import DEFAULT_HORIZON
    assert se.SIGNAL_EVAL_WINDOW_MIN * 60 == DEFAULT_HORIZON == 300


def test_old_grades_are_kept_but_not_counted(se, tmp_path):
    import engine.trade_director_institutional_learning as learning
    path = se._db_path()
    with sqlite3.connect(path) as c:                    # the table as the last version left it
        c.execute("""CREATE TABLE pine_signals (received_at TEXT PRIMARY KEY, received_at_et TEXT, ticker TEXT,
            signal TEXT, direction TEXT, system TEXT, score REAL, entry_price REAL, apex_ici REAL, apex_decision TEXT,
            apex_auction TEXT, poc REAL, vah REAL, val REAL, outcome TEXT, mfe_pts REAL, mae_pts REAL,
            outcome_pnl REAL, outcome_notes TEXT, marked_at TEXT, learning_synced_at TEXT, learning_sync_error TEXT)""")
        c.execute("INSERT INTO pine_signals (received_at, ticker, signal, outcome, mfe_pts, outcome_pnl) "
                  "VALUES ('2026-12-21T15:00:00+00:00','SPX','CALL','WIN',11,11)")
    learning.archive_learning_record({}, {"trade_id": "PINE-OLD", "realized_pnl": 11, "r_multiple": 3.7,
                                          "source": "SIMULATED_TRIGGER_TRADE"})
    learning.archive_learning_record({}, {"trade_id": "MINE", "realized_pnl": -40})
    grade(se, [bar(m, h=9) for m in range(5)])
    assert se.sync_completed_to_learning() == {"eligible": 1, "synced": 1, "failed": 0}
    card = se.scorecard()
    assert card["n"] == 1 and card["avg_pnl_pts"] == 2.2 and card["excluded"]["older_rules_or_window"] == 1
    old = [r for r in se.recent_signals() if r["received_at"].startswith("2026-12-21")][0]
    assert old["outcome"] == "WIN" and old["outcome_pnl"] is None
    records = learning.learning_history()
    assert "PINE-OLD" not in {r["trade_id"] for r in records} and len(records) == 2
    assert learning.get_learning_record("PINE-OLD")                         # nothing deleted
    new = next(r for r in records if r["trade_id"].startswith("PINE-"))
    assert new["realized_pnl"] == 2.2 and new["r_multiple"] == pytest.approx(2.2 / 3, abs=1e-3) and new["duration_minutes"] == 5


# ── decision grades ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("seconds,complete", [
    (range(15, 301, 15), True), ([60, 180, 300], True), ([5], False), ([300], False), ([], False),
    (range(15, 200, 15), False), ([15, 30, 200, 300], False),
])
def test_decisions_need_prices_through_the_whole_window(tmp_path, seconds, complete):
    db = tmp_path / "e.db"
    start = dt.datetime.now(UTC) - dt.timedelta(minutes=30)
    snap = {"decision_id": "d", "timestamp": start.isoformat(), "ticker": "SPX", "session": "OPEN",
            "direction": "BULLISH", "action": "ENTER", "entry_reference": 6900.0, "confidence": 70.0,
            "learning_eligible": True, "execution_actionable": True}
    assert evidence.record_snapshot(snap, path=db)
    for s in seconds:
        evidence.record_price("SPX", 6905, (start + dt.timedelta(seconds=s)).isoformat(), db)
    out = run_grader(db)
    assert out["graded"] == int(complete) and out["excluded"] == int(not complete) and out["errors"] == 0
    with sqlite3.connect(db) as c:
        reason = c.execute("SELECT exclusion_reason FROM grading_results").fetchone()[0]
        status = c.execute("SELECT status FROM decision_effectiveness_attribution").fetchone()
    assert reason == (None if complete else "INCOMPLETE_PRICE_WINDOW" if list(seconds) else "MISSING_FORWARD_PRICE")
    assert status is None or status[0] == ("GRADED" if complete else "UNASSESSABLE")


# ── flow persistence ────────────────────────────────────────────────────────
def clock(s):
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


TEN = 36000


def print_(i, at, right="CALL", buy=True, delta=0.5, strike=6900, exp="2026-12-22", ticker="SPX"):
    """A provider row, as the flow tape delivers it."""
    return {"ticker": ticker, "time_et": clock(TEN + at), "strike": strike, "expiration": exp, "contract_type": right,
            "premium": 5000 + i, "contracts": 10, "trade_price": 5, "trade_side_code": "AT_ASK" if buy else "AT_BID",
            "delta": None if delta is None else delta if right == "CALL" else -delta}


def poll(tracker, rows, at, spx=6900.0, es=6950.0, day="2026-12-22"):
    events = classify_flow_events(rows, spot=spx)["events"]
    clusters = tracker.observe(build_flow_clusters(events, min_prints=2)["clusters"],
                               {e["event_id"]: e for e in events},
                               {"observed_at": f"{day}T10:00", "observed_at_et_seconds": TEN + at,
                                "spx_price": spx, "es_price": es, "liquidity_score": None})
    return {(c["directional_interpretation"], c["expiration"]): c for c in clusters}


def result(clusters, key=("BULLISH", "2026-12-22")):
    return clusters[key]["post_cluster_confirmation"]["confirmation"]


FIRST = [print_(1, 0), print_(2, 1)]


def test_persistence_survives_the_cluster_id_changing():
    tr = FlowConfirmationTracker()
    a = poll(tr, FIRST, 5)
    more = FIRST + [print_(3, 20)]
    poll(tr, more, 35, spx=6901)
    more = more + [print_(4, 90)]
    b = poll(tr, more, 125, spx=6904, es=6953)
    ids = [next(iter(x.values()))["cluster_id"] for x in (a, b)]
    assert ids[0] != ids[1]
    assert result(b) == {"flow_persistence_30s": True, "flow_persistence_2m": True, "price_response_after_cluster": True,
                         "es_confirmation": True, "liquidity_response": None}


@pytest.mark.parametrize("later,thirty,two", [
    ([], None, None),                                                       # nothing after: the feed may be down
    ([print_(9, 200, exp="2026-12-23")], False, False),                     # the tape moved on without it
    ([print_(3, 20)], True, True),
    ([print_(3, 60), print_(9, 200, exp="2026-12-23")], False, True),
    ([print_(3, 20, buy=False), print_(4, 21, buy=False)], False, False),   # calls sold
    ([print_(3, 20, "PUT", buy=False)], True, True),                        # puts sold: still bullish
    ([print_(3, 20), print_(4, 25, "PUT"), print_(5, 26, "PUT")], False, False),
    ([print_(3, 20, delta=None)], None, None),                              # delta not supplied
    ([print_(3, 20, ticker="SPY")], None, None),
])
def test_persistence_reads_the_prints_that_followed(later, thirty, two):
    tr = FlowConfirmationTracker()
    poll(tr, FIRST, 5)
    r = result(poll(tr, FIRST + later, 210))
    assert (r["flow_persistence_30s"], r["flow_persistence_2m"]) == (thirty, two)


def test_bearish_flow_is_the_mirror():
    tr = FlowConfirmationTracker()
    puts = [print_(1, 0, "PUT"), print_(2, 1, "PUT")]
    poll(tr, puts, 5)
    r = result(poll(tr, puts + [print_(3, 20, "PUT")], 125, spx=6896), ("BEARISH", "2026-12-22"))
    assert r["flow_persistence_30s"] is True and r["price_response_after_cluster"] is True


def test_no_answer_before_the_time_is_up():
    tr = FlowConfirmationTracker()
    r = result(poll(tr, FIRST + [print_(3, 20)], 25))
    assert r["flow_persistence_30s"] is None and r["flow_persistence_2m"] is None


def test_price_response_needs_prices_from_those_moments():
    tr = FlowConfirmationTracker()
    r = result(poll(tr, FIRST, 600))                    # first look ten minutes later, e.g. after a restart
    assert r["price_response_after_cluster"] is None and r["es_confirmation"] is None
    r = result(poll(tr, FIRST, 660, spx=6950))
    assert r["price_response_after_cluster"] is None


def test_yesterday_does_not_leak_into_today():
    tr = FlowConfirmationTracker()
    poll(tr, FIRST, 1, spx=6000)
    r = result(poll(tr, FIRST, 121, spx=6900, day="2026-12-23"))
    assert r["price_response_after_cluster"] is None


# ── POC direction ───────────────────────────────────────────────────────────
def levels(poc, half=5):
    return {"poc": poc, "vah": poc + half, "val": poc - half}


@pytest.mark.parametrize("old,new,tick,expected", [
    (levels(6900), levels(6904), 1, "STABLE"),          # inside the value area: the old rule said RISING
    (levels(6900), levels(6906), 1, "RISING"),
    (levels(6900), levels(6894), 1, "FALLING"),
    (levels(6900, 1), levels(6908, 20), 1, "STABLE"),   # the new half still trades around the old POC
    (levels(6900, 20), levels(6908, 1), 1, "STABLE"),
    (levels(6900, 0), levels(6901, 0), 1, "STABLE"),    # one profile step
    (levels(690, .2), levels(690.5, .2), .05, "RISING"),
    ({"poc": 6900}, {"poc": 6902}, 1, "RISING"),
    ({}, levels(6900), 1, "UNKNOWN"), (None, None, None, "UNKNOWN"),
])
def test_poc_direction(old, new, tick, expected):
    assert poc_direction(old, new, tick) == expected


@pytest.mark.parametrize("shift,expected", [(4, "FLAT"), (12, "RISING"), (-12, "FALLING")])
def test_every_panel_uses_the_same_direction(shift, expected):
    from engine.auction import build_auction_state
    from engine.institutional_market_structure_engine import build_poc_value_migration

    def profile(poc):
        return {"available": True, "tick_size": 1.0, "levels": levels(poc), "profile": [{"price": poc, "activity": 1}]}
    args = {"current_profile": profile(6900 + shift), "prior_profile": profile(6900), "current_price": 6900 + shift}
    simple = build_auction_state(**args)["poc_migration"]
    full = build_auction_intelligence(earlier_poc=None, minutes_open=90, **args)
    days = build_poc_value_migration({"volume_profile": profile(6900 + shift), "previous_day_profile": profile(6900)})
    assert simple == expected.replace("FLAT", "STABLE") and full["poc_migration"]["direction"] == expected
    if days.get("poc_delta") is not None:
        assert days["poc_direction"] == expected
    if expected == "FLAT":
        assert full["auction_state"]["state"] == "BALANCED_AUCTION"
        assert "inside the value area" in full["poc_migration"]["narrative"]


# ── entry score ─────────────────────────────────────────────────────────────
def acceptance(poc, decision, pva="IN_VALUE", bias="MIXED", would_trade=False):
    ai = {"acceptance": {"primary_status": "ACCEPTING"}, "auction_state": {"would_trade": would_trade}}
    return eie._auction_acceptance(ai, {"poc_migration": poc, "price_vs_va": pva}, eie._trade_direction(decision, bias))


@pytest.mark.parametrize("poc,decision,score", [
    ("RISING", "ENTER_CALLS", 82), ("FALLING", "ENTER_PUTS", 82),
    ("FALLING", "ENTER_CALLS", 45), ("RISING", "WATCH_PUTS", 45),
    ("STABLE", "ENTER_CALLS", 68), ("UNKNOWN", "ENTER_PUTS", 68), ("RISING", "NO_TRADE", 68),
])
def test_poc_only_helps_a_trade_it_agrees_with(poc, decision, score):
    assert acceptance(poc, decision)["score"] == score


def test_bonuses_need_agreement_too():
    assert acceptance("RISING", "ENTER_CALLS", "ABOVE_VAH", would_trade=True)["score"] == 100
    assert acceptance("RISING", "ENTER_CALLS", "BELOW_VAL")["score"] == 82
    assert acceptance("RISING", "ENTER_PUTS", "ABOVE_VAH", would_trade=True)["score"] == 45
    assert acceptance("FALLING", "NO_TRADE", bias="BEARISH")["score"] == 82


def test_opposing_poc_lowers_the_execution_score():
    def score(poc):
        out = eie.build_execution_intelligence(
            institutional_intelligence={"decision_state": "ENTER_CALLS", "overall_score": 70},
            auction_intel={"acceptance": {"primary_status": "ACCEPTING"}}, dealer_positioning={},
            flow_snapshot={"bias": "BULLISH"}, market_state={"price": 6900, "poc_migration": poc, "is_tradeable": True})
        ok = next(b["ok"] for b in out["why_bullets"] if b["label"].startswith("POC"))
        return out["exec_probability"], ok
    up, flat, down = score("RISING"), score("STABLE"), score("FALLING")
    assert up[0] > flat[0] > down[0] and (up[1], flat[1], down[1]) == (True, False, False)


# ── TradingView scripts ─────────────────────────────────────────────────────
@pytest.mark.parametrize("name", ["APEX_SPX_Execution_Trigger_v3", "APEX_SPX_Trade_Director_v4"])
def test_scripts_read_only_closed_higher_timeframe_bars(name):
    calls = re.findall(r"request\.security\(.*", (ROOT / f"docs/{name}.pine").read_text())
    assert len(calls) == 2
    assert all(")[1], lookahead=barmerge.lookahead_on)" in c for c in calls)


def test_director_checks_the_stop_before_targets_and_trailing():
    text = (ROOT / "docs/APEX_SPX_Trade_Director_v4.pine").read_text()
    for side, best in (("call", "math.max"), ("put", "math.min")):
        stop = text.index(f"if {side}StopHit")
        assert stop < text.index(f"bestPrice := {best}(") and f"and not {side}StopHit" in text
    assert "bestPrice := high" not in text and "bestPrice := low" not in text
    assert "low <= stopPrice or" not in text and "high >= stopPrice or" not in text
