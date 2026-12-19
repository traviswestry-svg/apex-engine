"""Synthetic, offline fixtures only; no broker, provider, or production writes."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from engine import quantitative_edge_validation as qev

ET = ZoneInfo("America/New_York")
BASE = datetime(2025, 11, 3, 10, 0, tzinfo=ET)


def create_fixture(path):
    with sqlite3.connect(path) as conn:
        conn.executescript("""CREATE TABLE decisions (
            decision_id TEXT PRIMARY KEY, observed_at TEXT, ticker TEXT, session TEXT,
            direction TEXT, action TEXT, entry_price REAL, confidence REAL,
            learning_eligible INTEGER, snapshot_json TEXT);
            CREATE TABLE grading_results (decision_id TEXT PRIMARY KEY, status TEXT,
            graded_at TEXT, horizon_seconds INTEGER, outcome_json TEXT);""")


def add_row(path, did, *, start=BASE, action="ENTER_LONG", direction="BULLISH",
            move=3.0, session="MARKET_OPEN", elapsed=285, horizon=300,
            status="GRADED", snap_changes=None, grade_changes=None, row_changes=None,
            gamma=False, flow=None):
    abstain = action == "NO_TRADE"
    entry = 6700.0
    end = start + timedelta(seconds=horizon)
    final = entry + move * (1 if direction == "BULLISH" else -1)
    snap = {"decision_id": did, "timestamp": start.isoformat(), "ticker": "SPX", "session": session,
            "direction": direction, "action": action, "execution_actionable": not abstain,
            "observational_learning_eligible": abstain, "observational_only": abstain,
            "entry_reference": entry, "setup": "FAILED_BREAKDOWN", "market_regime": "EXPANSION",
            "apex_release_version": "69.10.47"}
    grade = {"horizon_seconds": horizon, "price_query_window_enforced": True,
             "window_start_at": start.isoformat(), "window_end_at": end.isoformat(),
             "forward_observed_at": (start + timedelta(seconds=elapsed)).isoformat(),
             "price_sample_count": 3, "entry_price": entry, "forward_price": final,
             "directional_move": move, "mfe": max(move, 1.5), "mae": min(move, -1.5),
             "won": move > 0, "direction_correct": move > 0}
    if gamma:
        sid = "gamma-" + did
        snap["canonical_gamma_snapshot_id"] = sid
        snap["gamma_evidence"] = {"canonical_gamma_snapshot_id": sid, "linkage_status": "LINKED",
            "decision_time_frozen": True, "available_at_decision": True, "temporal_order_valid": True,
            "freshness_state": "FRESH", "provenance_class": "LIVE_OBSERVED", "gamma_snapshot_age_seconds": 15.0,
            "gamma_received_at": (start - timedelta(seconds=10)).isoformat(),
            "gamma_observation_timestamp": (start - timedelta(seconds=15)).isoformat(), "gamma_regime": "NEGATIVE_GAMMA"}
        grade["gamma_evidence"] = {"canonical_gamma_snapshot_id": sid}
    if flow is not None:
        snap["flow_excitation"] = flow
    snap.update(snap_changes or {})
    grade.update(grade_changes or {})
    row = {"decision_id": did, "observed_at": start.isoformat(), "ticker": "SPX", "session": session,
           "direction": direction, "action": action, "entry_price": entry, "confidence": 72.,
           "learning_eligible": 1, "snapshot_json": json.dumps(snap)}
    row.update(row_changes or {})
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?)", tuple(row.values()))
        if status is not None:
            conn.execute("INSERT INTO grading_results VALUES(?,?,?,?,?)", (did, status,
                (end + timedelta(seconds=2)).isoformat(), horizon, json.dumps(grade)))


class EdgeValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "evidence.db"
        create_fixture(self.path)

    def report(self, **kwargs):
        return qev.build_report(path=self.path, **kwargs)

    def test_missing_and_corrupt_db_not_created_or_healed(self):
        missing = self.path.with_name("missing.db")
        self.assertEqual(qev.build_report(path=missing)["status"], "WAITING_FOR_EVIDENCE_DB")
        self.assertFalse(missing.exists())
        corrupt = self.path.with_name("corrupt.db")
        corrupt.write_bytes(b"not a database")
        self.assertEqual(qev.build_report(path=corrupt)["status"], "DEGRADED_EVIDENCE_READ")
        self.assertEqual(corrupt.read_bytes(), b"not a database")
        self.assertFalse(list(corrupt.parent.glob("corrupt.db.corrupt*")))
        empty = self.path.with_name("other-store.db")
        with sqlite3.connect(empty) as conn:
            conn.execute("CREATE TABLE unrelated (id INTEGER)")
        before = empty.read_bytes()
        waiting = qev.build_report(path=empty)
        self.assertEqual(waiting["status"], "WAITING_FOR_CANONICAL_LEDGER_SCHEMA")
        self.assertEqual(waiting["missing_tables"], ["decisions", "grading_results"])
        self.assertEqual(empty.read_bytes(), before)

    def test_read_only_and_separate_actionable_abstention(self):
        add_row(self.path, "a", move=4)
        add_row(self.path, "b", start=BASE + timedelta(minutes=1), move=9)
        add_row(self.path, "c", start=BASE + timedelta(minutes=5), direction="BEARISH", action="ENTER_SHORT", move=-2)
        add_row(self.path, "counter", start=BASE + timedelta(minutes=2), action="NO_TRADE", move=8)
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        result = self.report()
        self.assertEqual(before, hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.assertEqual(result["unique_qualified_decisions_before_thinning"], 4)
        self.assertEqual(result["overlapping_windows_excluded"], 1)
        self.assertEqual(result["cohorts"][qev.CLASSES[0]]["all"]["sample_size"], 2)
        self.assertEqual(result["cohorts"][qev.CLASSES[0]]["all"]["mean_terminal_move_points"], 1)
        self.assertEqual(result["cohorts"][qev.CLASSES[1]]["all"]["sample_size"], 1)
        self.assertEqual(result["cohorts"][qev.CLASSES[1]]["all"]["mean_terminal_move_points"], 8)
        self.assertFalse(result["execution_authority"])
        self.assertFalse(result["changes_trade_decisions"])
        self.assertFalse(result["changes_risk_rules"])
        self.assertIsNone(result["option_economics"]["estimated_option_pnl"])

    def test_window_grades_and_identity_fail_closed(self):
        add_row(self.path, "short", elapsed=239)
        add_row(self.path, "late", elapsed=301)
        add_row(self.path, "wrong-horizon", horizon=600)
        add_row(self.path, "no-window-proof", grade_changes={"price_query_window_enforced": False})
        add_row(self.path, "one-sample", grade_changes={"price_sample_count": 1})
        add_row(self.path, "inconsistent", grade_changes={"directional_move": 22})
        add_row(self.path, "identity", snap_changes={"decision_id": "different"})
        add_row(self.path, "hold", action="HOLD")
        add_row(self.path, "closed", session="MARKET_CLOSED")
        add_row(self.path, "after-cutoff", start=BASE.replace(hour=11, minute=30))
        add_row(self.path, "missing-grade", status=None)
        add_row(self.path, "future-grade")
        with sqlite3.connect(self.path) as conn:
            conn.execute("UPDATE grading_results SET graded_at=? WHERE decision_id=?",
                         ((datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), "future-grade"))
        result = self.report()
        self.assertEqual(result["nonoverlapping_observations"], 0)
        self.assertEqual(result["exclusions"]["TERMINAL_SAMPLE_OUTSIDE_TOLERANCE"], 2)
        self.assertEqual(result["exclusions"]["HORIZON_OR_WINDOW_UNVERIFIED"], 2)
        self.assertEqual(result["exclusions"]["INCOMPLETE_WINDOW_EVIDENCE"], 1)
        self.assertEqual(result["exclusions"]["INCONSISTENT_GOVERNED_OUTCOME"], 1)
        self.assertEqual(result["exclusions"]["CANONICAL_IDENTITY_OR_CONTEXT_MISMATCH"], 1)
        self.assertEqual(result["exclusions"]["DECISION_CLASS_UNVERIFIED"], 1)
        self.assertEqual(result["exclusions"]["NOT_MARKET_OPEN"], 1)
        self.assertEqual(result["exclusions"]["OUTSIDE_RESEARCH_WINDOW"], 1)
        self.assertEqual(result["exclusions"]["NO_GOVERNED_GRADE"], 1)
        self.assertEqual(result["exclusions"]["FUTURE_DATED_EVIDENCE"], 1)

    def test_gamma_and_flow_provenance(self):
        good = {"available": True, "state": "NORMAL", "event_count": 7, "independent_evidence_factor": .85}
        add_row(self.path, "valid", gamma=True, flow=good)
        other = BASE + timedelta(minutes=6)
        add_row(self.path, "no-flow", start=other, flow={"available": False, "state": "NO_FLOW", "event_count": 0, "independent_evidence_factor": 1.0})
        add_row(self.path, "bad-gamma-link", start=other + timedelta(minutes=6), gamma=True,
                grade_changes={"gamma_evidence": {"canonical_gamma_snapshot_id": "unrelated"}})
        add_row(self.path, "future-gamma", start=other + timedelta(minutes=12), gamma=True,
                snap_changes={"gamma_evidence": {"canonical_gamma_snapshot_id": "gamma-future-gamma", "provenance_class": "LIVE_OBSERVED", "freshness_state": "FRESH", "gamma_received_at": (other + timedelta(hours=2)).isoformat()}})
        result = self.report()
        ctx = result["cohorts"][qev.CLASSES[0]]["unknown_context_counts"]
        self.assertEqual(ctx["gamma_regime"], 3)
        self.assertEqual(ctx["flow_independence"], 3)
        self.assertEqual(result["cohorts"][qev.CLASSES[0]]["recent_flow_comparison"]["status"], "INSUFFICIENT_COMPARABLE_EVIDENCE")

    def test_chronological_sessions_and_uncertainty(self):
        dates = []
        for i in range(70):
            day = BASE + timedelta(days=i)
            if day.weekday() < 5:
                dates.append(day)
            if len(dates) == 40:
                break
        for i, day in enumerate(dates):
            for j in range(3):
                add_row(self.path, f"{i}-{j}", start=day + timedelta(minutes=j * 6), move=2 if i < 28 else -1)
        result = self.report()
        action = result["cohorts"][qev.CLASSES[0]]
        self.assertEqual(result["chronological_partition"]["recent_session_count"], 12)
        self.assertEqual(action["earlier_sessions"]["mean_terminal_move_points"], 2)
        self.assertEqual(action["recent_sessions"]["mean_terminal_move_points"], -1)
        self.assertTrue(action["recent_sessions"]["minimum_sample_met"])
        self.assertEqual(action["recent_sessions"]["session_bootstrap_mean_move_ci95_points"], [-1., -1.])
        self.assertEqual(result["status"], "RESEARCH_SAMPLE_THRESHOLD_MET")
        self.assertEqual(self.report()["cohorts"], result["cohorts"])

    def test_flow_strata_are_descriptive_and_not_pooled(self):
        # These records directly exercise the fixed comparator; the ledger
        # provenance boundary is independently covered by the gamma/flow test.
        rows = []
        for i in range(30):
            day = (BASE + timedelta(days=i)).date().isoformat()
            base = {"session_date": day, "direction": "BULLISH", "time_bucket": "10:00-10:30",
                    "gamma_regime": "NEGATIVE_GAMMA", "setup": "FAILED_BREAKDOWN", "release_version": "69.10.47",
                    "favorable_excursion": 2, "adverse_excursion": 1}
            rows.append({**base, "flow_independence": "INDEPENDENT", "positive": True, "terminal_move": 1})
            rows.append({**base, "flow_independence": "HIGHLY_REDUNDANT", "positive": False, "terminal_move": -1})
            rows.append({**base, "release_version": "UNRELATED_RELEASE", "flow_independence": "INDEPENDENT",
                         "positive": False, "terminal_move": -10})
        result = qev._flow_comparison(rows)
        self.assertEqual(result["qualifying_strata"], 1)
        self.assertEqual(result["strata"][0]["session_balanced_rate_difference_pct_points"], 100.)
        self.assertFalse(result["causal_or_incremental_predictive_value_established"])
        self.assertFalse(result["directional_order_flow_confirmation_measured"])

    def test_limit_and_no_behavior_change(self):
        add_row(self.path, "a")
        add_row(self.path, "b", start=BASE + timedelta(minutes=5))
        result = self.report(limit=1)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["rows_examined"], 1)
        self.assertFalse(qev.capability()["creates_signals"])
        self.assertFalse(qev.capability()["automatic_calibration_activation"])
        with self.assertRaises(ValueError): self.report(limit=0)
        with self.assertRaises(ValueError): self.report(limit=qev.MAX_LIMIT + 1)

    def test_registered_surface_when_flask_available(self):
        try:
            from flask import Flask
            from engine.quantitative_edge_validation_routes import register_quantitative_edge_validation_routes
        except ModuleNotFoundError as exc:
            self.skipTest(f"Runtime dependency unavailable: {exc.name}")
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / "templates"))
        register_quantitative_edge_validation_routes(app)
        add_row(self.path, "a")
        with patch("engine.quantitative_edge_validation_routes.build_report", side_effect=lambda **kw: qev.build_report(path=self.path, **kw)):
            c = app.test_client()
            r = c.get("/api/research/quantitative-edge-validation")
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.get_json()["execution_authority"])
            self.assertEqual(c.get("/api/research/quantitative-edge-validation?limit=0").status_code, 400)
            self.assertEqual(c.post("/api/research/quantitative-edge-validation").status_code, 405)
            self.assertEqual(c.get("/api/research/quantitative-edge-validation/capability").status_code, 200)
            page = c.get("/apex_os/quantitative-edge-validation")
            self.assertEqual(page.status_code, 200)
            self.assertIn(b"SPX Quantitative Edge Validation", page.data)


if __name__ == "__main__":
    unittest.main()
