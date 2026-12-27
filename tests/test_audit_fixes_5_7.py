"""Audit fixes 5-7: one grading method after costs, direction-aware scores, the Low items."""
import datetime as dt
import json
import sqlite3

import pytest

from engine import trade_grading as tg
from engine import evidence_pipeline as evidence
from engine.outcome_grader import run_grader
from test_audit_steps_1_3 import app_module                      # noqa: F401

UTC, ET = dt.timezone.utc, __import__("zoneinfo").ZoneInfo("America/New_York")
T = dt.datetime(2026, 12, 22, 9, 40, 20, tzinfo=ET)


# ── fix 5: the shared rules ───────────────────────────────────────────────
@pytest.mark.parametrize("path,reason,net", [
    ([1, 3.5, -9], "TARGET", 2.2), ([-1, -4.5, 9], "STOP", -5.3), ([1, 2, 0.9], "TIME", 0.1), ([0.8], "TIME", 0.0),
    ([{"o": 0, "h": 5, "l": -5, "c": 0}], "STOP", -3.8), ([{"h": 1, "l": -9, "c": -8}], "STOP", -3.8)])
def test_one_grade_mirrored_for_puts(path, reason, net):
    flip = lambda p: -p if not isinstance(p, dict) else {**{k: -v for k, v in p.items()}, "h": -p["l"], "l": -p["h"]}
    shift = lambda p: 6900 + p if not isinstance(p, dict) else {k: 6900 + v for k, v in p.items()}
    call, put = tg.grade(6900, "CALL", [shift(p) for p in path]), tg.grade(6900, "BEARISH", [shift(flip(p)) for p in path])
    assert call == put
    assert (call["exit_reason"], call["net_points"], call["won"]) == (reason, pytest.approx(net), net > 0)


def test_unknown_direction_is_an_error_not_a_put():
    with pytest.raises(ValueError):
        tg.grade(6900, "NEUTRAL", [6901])


def test_overlapping_trades_count_once():
    assert tg.independent([0, 60, 299, 300, 400, None, 601], 300) == [True, False, False, True, False, False, True]


def decisions(db, count, every, price, start_ago=3600, **snap):
    start = dt.datetime.now(UTC) - dt.timedelta(seconds=start_ago)
    for i in range(count):
        at = (start + dt.timedelta(seconds=i * every)).isoformat()
        evidence.record_snapshot({"decision_id": f"d{i}", "timestamp": at, "ticker": "SPX", "session": "OPEN",
                                  "direction": "BULLISH", "action": "ENTER", "entry_reference": price(i * every),
                                  "confidence": 70.0, "learning_eligible": True, "execution_actionable": True, **snap}, path=db)
    for s in range(0, count * every + 330, 15):
        evidence.record_price("SPX", price(s), (start + dt.timedelta(seconds=s)).isoformat(), db)


def grades(db):
    with sqlite3.connect(db) as c:
        return [(s, r, json.loads(o)) for s, r, o in c.execute("SELECT status,exclusion_reason,outcome_json FROM grading_results ORDER BY id")]


def test_a_25_minute_setup_is_five_results_not_fifty(tmp_path, monkeypatch):
    monkeypatch.setenv("APEX_ADAPTIVE_DB", str(tmp_path / "a.db"))
    db = tmp_path / "e.db"
    decisions(db, 50, 30, lambda s: 6900 + s / 60)
    out = run_grader(db)
    assert out["graded"] == 5 and out["excluded"] == 45 and out["errors"] == 0
    assert {r for s, r, _ in grades(db) if s == "EXCLUDED"} == {"OVERLAPPING_SETUP"}


def test_half_a_point_up_is_a_correct_direction_but_not_a_win(tmp_path):
    db = tmp_path / "e.db"
    decisions(db, 1, 30, lambda s: 6900 + s / 600)
    run_grader(db)
    status, _, g = grades(db)[0]
    assert status == "GRADED" and g["direction_correct"] is True and g["won"] is False and g["opposite_won"] is False


def test_grades_made_by_older_rules_are_redone_or_dropped(tmp_path):
    db = tmp_path / "e.db"
    decisions(db, 1, 30, lambda s: 6900 + s / 600)
    decisions(db, 1, 30, lambda s: 6900, start_ago=90000)            # same id is ignored; prices only
    run_grader(db)
    with sqlite3.connect(db) as c:
        c.execute("UPDATE grading_results SET outcome_json=?", (json.dumps({"won": True, "directional_move": 0.5}),))
        c.execute("INSERT INTO decisions(decision_id,observed_at,ticker,session,direction,action,entry_price,confidence,"
                  "learning_eligible,snapshot_json,status) VALUES('old','2026-01-05T15:00:00+00:00','SPX','OPEN','BULLISH',"
                  "'ENTER',6900,70,1,'{}','GRADED')")
        c.execute("INSERT INTO grading_results(decision_id,graded_at,status,horizon_seconds,outcome_json) "
                  "VALUES('old','2026-01-05T15:06:00+00:00','GRADED',300,?)", (json.dumps({"won": True}),))
    assert run_grader(db)["regraded"] == 2
    kept, dropped = grades(db)
    assert kept[0] == "GRADED" and kept[2]["won"] is False
    assert dropped[:2] == ("EXCLUDED", "SUPERSEDED_GRADING_RULES")
    assert run_grader(db)["regraded"] == 0


def test_a_losing_trade_is_not_read_as_a_win_for_its_direction():
    from engine.confidence_calibration_audit import _horizon_rows
    from engine.historical_effectiveness_observatory import _record
    rec = _record({"direction": "BULLISH", "confidence": 60}, {"outcome_json": json.dumps(
        {"won": False, "direction_correct": True, "opposite_won": False})})
    assert rec["won"] is False
    rec["horizons"] = {"SCALP": {"direction": "BEARISH", "confidence": 60}}
    assert _horizon_rows(rec)[0]["won"] is False                      # both sides lose to the spread


def test_adaptive_learning_ignores_the_graders_old_results(tmp_path):
    from engine.adaptive_learning import recalibrate, record_outcome
    db = tmp_path / "a.db"
    base = {"direction": "BULLISH", "confidence": 60, "won": True}
    record_outcome({**base, "metadata": {"source": "APEX_47_AUTO_GRADER"}}, db)
    record_outcome({**base, "metadata": {"source": "APEX_47_AUTO_GRADER", "grade_rules": tg.RULES}}, db)
    record_outcome({**base, "metadata": {"source": "MANUAL"}}, db)
    assert recalibrate(db)["diagnostics"]["samples"] == 2


# ── fix 5: Edge Statistics ────────────────────────────────────────────────
@pytest.fixture()
def spine(app_module, monkeypatch):
    app_module.init_signal_spine()
    clock = {"now": T}
    monkeypatch.setattr(app_module, "now_et", lambda: clock["now"])

    def result(side="CALL", price=6900.0):
        s = 1 if side == "CALL" else -1
        return {"risk": {"approved_side": side, "stop": price - 3 * s, "target1": price + 3 * s},
                "market_state": {"price": price}, "execution_intelligence": {"stage": "EXECUTE"}}

    def bars(moves):
        start = T.replace(second=0) + dt.timedelta(minutes=1)
        monkeypatch.setattr(app_module, "get_intraday_bars", lambda *a, **k: [
            {"t": (start + dt.timedelta(minutes=i)).timestamp() * 1000, "o": 6900, "h": 6900 + h, "l": 6900 + l, "c": 6900 + c}
            for i, (h, l, c) in enumerate(moves)])
        app_module._SPINE_BARS_TRIED.clear()

    def at(minutes):
        clock["now"] = T + dt.timedelta(minutes=minutes)
        app_module._SPINE_BARS_TRIED.clear()
    return type("S", (), {"app": app_module, "result": staticmethod(result), "bars": staticmethod(bars), "at": staticmethod(at)})


def test_a_stopped_trade_is_a_loss_even_if_the_dashboard_was_closed(spine):
    """The audit's case: stopped at 9:43, dashboard opened at 11:30 with price above target."""
    spine.app.log_apex_signal("SPX", spine.result(), "MARKET_OPEN")
    spine.bars([(1, 0, 0), (0, -4, -3), (9, 0, 9), (12, 5, 12), (12, 5, 12)])
    spine.at(110)
    assert spine.app.update_open_signals("SPX", 6930, "MARKET_OPEN") == 1
    row = spine.app.get_apex_signals()[0]
    assert (row["status"], row["exit_reason"], row["hold_seconds"]) == ("LOSS", "STOP", 300)
    stats = spine.app.signal_spine_stats()
    assert stats["win_rate"] == 0.0 and stats["avg_outcome_r"] == pytest.approx(-3.8 / 3, abs=.001)


def test_signal_waits_for_its_window_and_its_bars(spine):
    spine.app.log_apex_signal("SPX", spine.result("PUT"), "MARKET_OPEN")
    spine.bars([(0, -1, -1)] * 5)
    spine.at(5)
    assert spine.app.update_open_signals("SPX", None, "MARKET_OPEN") == 0
    spine.bars([(0, -1, -1)] * 4)
    spine.at(10)
    assert spine.app.update_open_signals("SPX", None, "MARKET_OPEN") == 0
    spine.bars([(0, -1, -1)] * 5)
    assert spine.app.update_open_signals("SPX", None, "MARKET_OPEN") == 1
    assert spine.app.get_apex_signals()[0]["status"] == "WIN"          # +1.0 less 0.8


def test_signal_without_bars_becomes_no_data(spine):
    spine.app.log_apex_signal("SPX", spine.result(), "MARKET_OPEN")
    spine.bars([])
    spine.at(60 * 25)
    assert spine.app.update_open_signals("SPX", None, "CLOSED") == 1
    stats = spine.app.signal_spine_stats()
    assert stats["no_data"] == 1 and stats["n_resolved"] == 0 and stats["win_rate"] is None


def test_one_signal_per_five_minutes_whatever_its_direction(spine):
    log = lambda side: spine.app.log_apex_signal("SPX", spine.result(side), "MARKET_OPEN")
    assert log("CALL")
    spine.at(2)
    assert log("PUT") is None and log("CALL") is None
    spine.at(5)
    assert log("PUT")


def test_old_edge_statistics_and_spread_rows_are_left_out(spine):
    with sqlite3.connect(spine.app.SPINE_DB_PATH) as c:
        for sid, status, ctx in (("a", "WIN", "{}"), ("b", "EXPIRED", "{}"), ("c", "OPEN", '{"source": "recommendation_ledger"}')):
            c.execute("INSERT INTO apex_signals(signal_id,ticker,direction,session_date,created_at,status,context_json) "
                      "VALUES(?,'SPX','CALL','2026-12-01','2026-12-01T10:00:00-05:00',?,?)", (sid, status, ctx))
    stats = spine.app.signal_spine_stats()
    assert stats["n_older_rules"] == 2 and stats["n_resolved"] == 0 and stats["n_open"] == 0
    spine.bars([])
    assert spine.app.update_open_signals("SPX", None, "MARKET_OPEN") == 0     # the ledger settles its own


def test_table_from_the_live_version_gains_the_new_column(app_module):
    with sqlite3.connect(app_module.SPINE_DB_PATH) as c:
        c.execute("ALTER TABLE apex_signals DROP COLUMN grade_rules")
    app_module.init_signal_spine()
    assert app_module.SPINE_AVAILABLE and app_module.signal_spine_stats()["n_total"] == 0


def test_repeated_alerts_are_one_trade(tmp_path, monkeypatch):
    import importlib
    import signal_evaluator as se
    monkeypatch.setenv("SIGNAL_EVAL_DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setenv("APEX_TRADE_LEARNING_DB", str(tmp_path / "l.db"))
    importlib.reload(se)
    start = T.replace(second=2).astimezone(UTC)
    for m in range(12):
        se.record_signal({"received_at": (start + dt.timedelta(minutes=m)).isoformat(), "ticker": "SPX", "signal": "CALL", "price": 6900})
    bars = [{"t": (start.replace(second=0) + dt.timedelta(minutes=m)).timestamp() * 1000, "o": 6900, "h": 6904, "l": 6900, "c": 6903} for m in range(20)]
    assert se.mark_due_signals(lambda *a: bars, now_utc=start + dt.timedelta(hours=1)) == 12
    card = se.scorecard()
    assert card["n"] == 3 and card["excluded"]["overlapping"] == 9 and card["avg_pnl_pts"] == 2.2
    assert se.sync_completed_to_learning()["synced"] == 3 and se.sync_completed_to_learning()["eligible"] == 0


# ── fix 6 ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("gex", [20, 60])
@pytest.mark.parametrize("offset", [-2, 1, 40])                       # just short of the wall, past it, mid-range
def test_walls_score_calls_and_puts_alike(gex, offset):
    from engine.execution_intelligence import _gamma_wall_interaction as wall
    up = {d: wall(7000 + offset if offset < 40 else 6950, 7000, 6900, 0, gex, d)["score"] for d in ("BULLISH", "BEARISH", "UNKNOWN")}
    down = {d: wall(6900 - offset if offset < 40 else 6950, 7000, 6900, 0, gex, d)["score"] for d in ("BULLISH", "BEARISH", "UNKNOWN")}
    assert (up["BULLISH"], up["BEARISH"], up["UNKNOWN"]) == (down["BEARISH"], down["BULLISH"], down["UNKNOWN"])


def test_breaking_the_put_wall_helps_the_put():
    from engine.execution_intelligence import _gamma_wall_interaction as wall
    assert wall(6895, 7000, 6900, 0, 20, "BEARISH")["score"] == 80 and wall(6895, 7000, 6900, 0, 20, "BULLISH")["score"] == 25


def test_poc_against_the_flow_lowers_momentum():
    from engine.dealer_positioning import build_momentum_probability as build
    p = lambda poc, flow: build(dealer_gamma_regime="MIXED", dealer_delta_bias="NEUTRAL", dealer_delta_confidence=0,
                                dealer_charm="NEUTRAL", hedging_pressure_level="LOW", poc_migration=poc, flow_bias=flow,
                                auction_state="UNKNOWN", gex_score=50)["probability"]
    assert p("RISING", "BULLISH") == p("FALLING", "BEARISH") > p("STABLE", "BULLISH") > p("FALLING", "BULLISH") == p("RISING", "BEARISH")


def test_acceptance_counts_closed_bars():
    now = dt.datetime(2026, 12, 22, 10, 7, tzinfo=ET)
    at = lambda h, m, c, d=22: {"t": dt.datetime(2026, 12, d, h, m, tzinfo=ET).timestamp() * 1000, "c": c}
    count = lambda bars, above=True: tg.closed_bars_beyond(bars, 6900, above, now=now)
    run = [at(9, 30, 6890), at(9, 45, 6905), at(9, 50, 6906), at(9, 55, 6907), at(10, 0, 6908)]
    assert count(run) == 4 and count(run + [at(10, 5, 6850)]) == 4     # 10:05 has not closed
    assert count(run + [at(10, 0, 6899)]) == 0
    assert count([at(15, 55, 6950, 21), at(9, 30, 6905)]) == 1         # yesterday does not count
    assert count(run, above=False) == 0 and count([]) == 0


def test_refreshing_the_page_cannot_build_acceptance(app_module):
    source = open(app_module.__file__).read()
    assert "SCANNER_STATE[\"bars_above" not in source and "poc_history_" not in source


def test_just_past_the_level_is_a_probe_not_a_rejection():
    from engine.auction_intelligence import build_acceptance_rejection as build
    base = dict(poc=6890, vah=6900, val=6880, poc_migration="STABLE", flow_bias="MIXED")
    above, below = build(price=6905, **base), build(price=6875, **base)
    assert above["primary_status"] == below["primary_status"] == "PROBING"
    assert build(price=6905, bars_above_vah=3, **base)["primary_status"] == "ACCEPTING"


# ── fix 7 ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("low,after,expected", [(90, True, "STOP"), (90, False, "T1"), (99, True, "T1")])
def test_swing_stop_on_the_entry_afternoon_counts(app_module, monkeypatch, low, after, expected):
    app_module.init_tracking_db()
    opened = dt.datetime(2026, 12, 21, 17, 0, tzinfo=UTC)
    with sqlite3.connect(app_module.DB_PATH) as c:
        c.execute("INSERT INTO tracked_ideas(ticker,direction,entry_price,target_1_price,target_2_price,stock_stop,opened_at) "
                  "VALUES('AAPL','CALL',100,105,110,95,?)", (opened.isoformat(),))
    bar = {"t": (opened + dt.timedelta(minutes=30 if after else -30)).timestamp() * 1000, "h": 101, "l": low, "c": 100}
    monkeypatch.setattr(app_module, "get_intraday_bars_for_date", lambda *a, **k: [bar])
    monkeypatch.setattr(app_module, "get_daily_bars", lambda *a, **k: [
        {"t": dt.datetime(2026, 12, 22, 5, tzinfo=UTC).timestamp() * 1000, "h": 106, "l": 99, "c": 105}])
    assert app_module.resolve_open_trades() == 1
    with sqlite3.connect(app_module.DB_PATH) as c:
        outcome, days = c.execute("SELECT outcome, trading_days_to_resolution FROM tracked_ideas").fetchone()
    assert outcome == expected and days == (0 if expected == "STOP" else 1)


@pytest.mark.parametrize("session,age,expected", [("MARKET_OPEN", 60, 17.5), ("MARKET_OPEN", 5000, None), ("MARKET_OPEN", None, None),
                                                  ("CLOSED", 90000, 17.5)])
def test_yesterdays_vix_is_not_todays(app_module, monkeypatch, session, age, expected):
    import time
    row = {"value": 17.5, "session": {"previous_close": 15.0}}
    if age is not None:
        row["last_updated"] = (time.time() - age) * 1e9
    monkeypatch.setattr(app_module, "safe_get_json", lambda *a, **k: {"results": [row]})
    monkeypatch.setattr(app_module, "session_status", lambda: session)
    assert app_module.get_vix_price() == expected
    row.pop("value")
    assert app_module.get_vix_price() == (15.0 if session == "CLOSED" else None)


def test_audit_log_masks_secrets_inside_text(monkeypatch, tmp_path):
    from engine.execution import trade_audit
    monkeypatch.setattr(trade_audit, "_AUDIT_DIR", str(tmp_path))
    monkeypatch.setenv("POLYGON_API_KEY", "abcdef1234567890")
    trade_audit.audit("X", {"error": "GET https://x?apiKey=abcdef1234567890 failed", "n": 3, "ok": True, "none": None})
    payload = trade_audit.read_audit()[-1]["payload"]
    assert "abcdef1234567890" not in json.dumps(payload) and payload["n"] == 3 and payload["ok"] is True and payload["none"] is None


def test_walk_forward_is_performed_on_the_past_only():
    from engine.offline_weight_optimization import _search_space, _walk_forward
    rows = [{"confidence": .8 if i % 3 else .3, "conviction": .5, "target": int(i % 3 != 0)} for i in range(50)]
    walk = _walk_forward(rows, _search_space())
    assert walk["performed"] and [f["train_count"] for f in walk["folds"]] == [20, 25, 30, 35]
    assert sum(f["test_count"] for f in walk["folds"]) == 20            # the last 10 rows stay the holdout
    assert _walk_forward(rows[:4], _search_space())["performed"] is False


@pytest.mark.parametrize("beyond,status", [(4, "ACCEPTING"), (1, "PROBING"), (0, "PROBING")])
def test_dashboard_refresh_runs_every_engine_and_adds_no_bars(app_module, monkeypatch, capsys, beyond, status):
    """The engines are wrapped in "non-fatal" handlers, so an error here is otherwise silent."""
    a, opened = app_module, dt.datetime(2026, 12, 22, 9, 30, tzinfo=ET)
    closes = [6900] * (12 - beyond) + [6910] * beyond + [6911]          # the last bar is still forming
    bars = [{"t": (opened + dt.timedelta(minutes=5 * i)).timestamp() * 1000, "o": c, "h": c + 1, "l": c - 1, "c": c, "v": 9, "vw": c}
            for i, c in enumerate(closes)]
    monkeypatch.setattr(a, "now_et", lambda: opened + dt.timedelta(minutes=62))
    monkeypatch.setattr(a, "session_status", lambda: "MARKET_OPEN")
    for name in ("get_intraday_bars", "get_live_intraday_bars"):
        monkeypatch.setattr(a, name, lambda *x, **k: bars)
    monkeypatch.setattr(a, "_volume_profile_bundle", lambda *x, **k: {
        "profile": {"levels": {"poc": 6900, "vah": 6903, "val": 6898}}, "prior_profile": {"levels": {"poc": 6899}}, "auction": {}})
    monkeypatch.setattr(a, "quantdata_flow_snapshot", lambda t: {"ticker": "SPX", "stock_price": 6911, "bias": "BULLISH", "net_premium": 1e6})
    client = a.app.test_client()
    for _ in range(4):
        body = client.get("/api/institutional_os?ticker=SPX&force=1&_compose=1").get_json()
        accepted = body["auction_intelligence"]["acceptance"]
        assert (accepted["bars_above_vah"], accepted["primary_status"]) == (beyond, status)
        assert body["dealer_positioning"] and body["execution_intelligence"]
    errors = [line for line in capsys.readouterr().out.splitlines() if "error (non-fatal)" in line.lower()]
    assert errors == []
