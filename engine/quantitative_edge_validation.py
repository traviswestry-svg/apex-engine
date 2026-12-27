"""APEX SPX quantitative edge validation: bounded, read-only research.

Consumes the canonical decision/outcome ledger. It never generates a signal,
regrades history, activates calibration, writes persistence, or routes orders.
SPX directional point outcomes are explicitly not option P&L.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import random
import sqlite3
from statistics import mean, median
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from .canonical_persistence import connection
from .persistent_store import persistent_sqlite_path

VERSION = "1.0.0"
SCHEMA_VERSION = "apex.quantitative_edge_validation.v1"
ET = ZoneInfo("America/New_York")
HORIZON_SECONDS = 300
MIN_TERMINAL_ELAPSED_SECONDS = 240
MIN_SAMPLE = 30
MIN_SESSIONS = 10
DEFAULT_LIMIT = 10000
MAX_LIMIT = 20000
BLOCKED_ACTIONS = {"NO_TRADE", "STAND_DOWN", "ABSTAIN", "WATCH", "WATCH_ONLY"}
CLASSES = ("ACTIONABLE_DIRECTIONAL", "OBSERVATIONAL_ABSTENTION")
DIMENSIONS = ("direction", "setup", "time_bucket", "gamma_regime", "market_regime",
              "confidence_band", "flow_independence", "release_version")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _json(value: Any) -> Mapping[str, Any]:
    try:
        return _mapping(json.loads(value))
    except (TypeError, ValueError):
        return {}


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _timestamp(value: Any) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None and dt.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _label(value: Any) -> str:
    # Never stringify nested evidence objects into a misleading category.
    return (value.strip().upper()[:120] or "UNKNOWN") if isinstance(value, str) else "UNKNOWN"


def _confidence_bucket(value: Any) -> str:
    n = _num(value)
    if n is None or not 0 <= n <= 100:
        return "UNKNOWN"
    lo = min(90, int(n // 10) * 10)
    return f"{lo}-{100 if lo == 90 else lo + 9}"


def _time_bucket(start: datetime) -> str | None:
    local = start.astimezone(ET)
    if local.weekday() >= 5:
        return None
    minute = local.hour * 60 + local.minute
    if 575 <= minute < 585: return "09:35-09:45"
    if 585 <= minute < 600: return "09:45-10:00"
    if 600 <= minute < 630: return "10:00-10:30"
    if 630 <= minute < 660: return "10:30-11:00"
    if 660 <= minute < 690: return "11:00-11:30"
    return None


def _gamma(snap: Mapping[str, Any], grade: Mapping[str, Any], start: datetime) -> str:
    g = _mapping(snap.get("gamma_evidence"))
    graded = _mapping(grade.get("gamma_evidence"))
    sid = g.get("canonical_gamma_snapshot_id")
    age = _num(g.get("gamma_snapshot_age_seconds"))
    if (not isinstance(sid, str) or not sid or snap.get("canonical_gamma_snapshot_id") != sid
            or graded.get("canonical_gamma_snapshot_id") != sid
            or g.get("linkage_status") != "LINKED"
            or g.get("decision_time_frozen") is not True
            or g.get("available_at_decision") is not True
            or g.get("temporal_order_valid") is not True
            or g.get("freshness_state") != "FRESH"
            or _label(g.get("provenance_class")) not in {"LIVE_OBSERVED", "DECISION_TIME_CAPTURED"}
            or age is None or age < 0):
        return "UNKNOWN"
    # Even a claimed decision-time flag cannot override a later receipt.
    received = _timestamp(g.get("gamma_received_at"))
    observed = _timestamp(g.get("gamma_observation_timestamp"))
    if received is None or observed is None or received > start or observed > received:
        return "UNKNOWN"
    return _label(g.get("gamma_regime"))


def _flow(snap: Mapping[str, Any]) -> str:
    # The existing no-flow producer can emit independence=1.0; it is not evidence.
    direct = _mapping(snap.get("flow_excitation"))
    nested = _mapping(_mapping(snap.get("dynamic_state")).get("flow_excitation"))
    candidates = [v for v in (direct, nested) if v]
    vals = []
    for v in candidates:
        n = _num(v.get("independent_evidence_factor"))
        count = _num(v.get("event_count"))
        if (v.get("available") is not True or _label(v.get("state")) == "NO_FLOW"
                or count is None or count <= 0 or n is None or not 0 <= n <= 1):
            return "UNKNOWN"
        vals.append(n)
    if not vals or any(v != vals[0] for v in vals):
        return "UNKNOWN"
    n = vals[0]
    # Same fixed buckets as the existing dynamic-state context; no new weighting.
    if n < .25: return "HIGHLY_REDUNDANT"
    if n < .50: return "PARTLY_REDUNDANT"
    if n < .80: return "MOSTLY_INDEPENDENT"
    return "INDEPENDENT"


def _qualified(row: Mapping[str, Any], *, as_of: datetime) -> tuple[dict[str, Any] | None, str]:
    """Only a complete canonical 300-second grade is eligible for this study."""
    if row.get("grade_status") != "GRADED":
        return None, "NO_GOVERNED_GRADE"
    if row.get("learning_eligible") != 1:
        return None, "CANONICAL_LEARNING_INELIGIBLE"
    if _label(row.get("session")) != "MARKET_OPEN":
        return None, "NOT_MARKET_OPEN"
    start = _timestamp(row.get("observed_at"))
    if start is None:
        return None, "INVALID_DECISION_TIMESTAMP"
    time_bucket = _time_bucket(start)
    if time_bucket is None:
        return None, "OUTSIDE_RESEARCH_WINDOW"
    snap = _json(row.get("snapshot_json"))
    grade = _json(row.get("outcome_json"))
    direction, action = _label(row.get("direction")), _label(row.get("action"))
    if (not row.get("decision_id") or snap.get("decision_id") != row.get("decision_id")
            or _timestamp(snap.get("timestamp")) != start
            or _label(snap.get("ticker")) != "SPX"
            or _label(snap.get("session")) != "MARKET_OPEN"
            or _label(snap.get("direction")) != direction
            or _label(snap.get("action")) != action):
        return None, "CANONICAL_IDENTITY_OR_CONTEXT_MISMATCH"
    if direction not in {"BULLISH", "BEARISH"}:
        return None, "NON_DIRECTIONAL"
    if (snap.get("execution_actionable") is True and action not in BLOCKED_ACTIONS | {"UNKNOWN", "NONE"}
            and not action.startswith(("HOLD", "EXIT", "CLOSE", "FLATTEN", "MANAGE"))
            and snap.get("observational_only") is not True
            and snap.get("observational_learning_eligible") is not True):
        decision_class = CLASSES[0]
    elif (snap.get("execution_actionable") is False
          and snap.get("observational_learning_eligible") is True
          and action in BLOCKED_ACTIONS):
        decision_class = CLASSES[1]
    else:
        return None, "DECISION_CLASS_UNVERIFIED"

    if (row.get("horizon_seconds") != HORIZON_SECONDS
            or grade.get("horizon_seconds") != HORIZON_SECONDS
            or grade.get("price_query_window_enforced") is not True):
        return None, "HORIZON_OR_WINDOW_UNVERIFIED"
    end = start + timedelta(seconds=HORIZON_SECONDS)
    forward_at = _timestamp(grade.get("forward_observed_at"))
    graded_at = _timestamp(row.get("graded_at"))
    count = grade.get("price_sample_count")
    if (_timestamp(grade.get("window_start_at")) != start
            or _timestamp(grade.get("window_end_at")) != end
            or forward_at is None or graded_at is None or graded_at < end
            or type(count) is not int or count < 2):
        return None, "INCOMPLETE_WINDOW_EVIDENCE"
    if graded_at > as_of or start > as_of or forward_at > as_of:
        return None, "FUTURE_DATED_EVIDENCE"
    elapsed = (forward_at - start).total_seconds()
    if not MIN_TERMINAL_ELAPSED_SECONDS <= elapsed <= HORIZON_SECONDS:
        return None, "TERMINAL_SAMPLE_OUTSIDE_TOLERANCE"
    entry, entry_snap, entry_grade = (_num(row.get("entry_price")), _num(snap.get("entry_reference")),
                                      _num(grade.get("entry_price")))
    final, move, mfe, mae = (_num(grade.get(k)) for k in ("forward_price", "directional_move", "mfe", "mae"))
    if any(x is None for x in (entry, entry_snap, entry_grade, final, move, mfe, mae)):
        return None, "INVALID_PRICE_OR_EXCURSION"
    assert entry is not None and entry_snap is not None and entry_grade is not None
    assert final is not None and move is not None and mfe is not None and mae is not None
    expected_move = (final - entry) * (1 if direction == "BULLISH" else -1)
    if (min(entry, final) <= 0 or abs(entry - entry_snap) > .0001 or abs(entry - entry_grade) > .0001
            or abs(expected_move - move) > .00011 or mae > mfe or move < mae - .00011 or move > mfe + .00011
            or grade.get("direction_correct") is not (expected_move > 0)
            or grade.get("won") is not ((_num(grade.get("net_points")) or 0.0) > 0 if "grade_rules" in grade
                                        else expected_move > 0)):
        return None, "INCONSISTENT_GOVERNED_OUTCOME"
    ido = _mapping(snap.get("institutional_decision_object"))
    setup = snap.get("setup") or ido.get("strategy") or ido.get("playbook")
    return {
        "decision_id": str(row["decision_id"]), "start": start,
        "session_date": start.astimezone(ET).date().isoformat(), "decision_class": decision_class,
        "direction": direction, "setup": _label(setup), "time_bucket": time_bucket,
        "gamma_regime": _gamma(snap, grade, start), "market_regime": _label(snap.get("market_regime")),
        "confidence_band": _confidence_bucket(row.get("confidence")),
        "flow_independence": _flow(snap), "release_version": _label(snap.get("apex_release_version")),
        "terminal_move": move, "positive": expected_move > 0,
        "favorable_excursion": max(0.0, mfe), "adverse_excursion": max(0.0, -mae),
    }, "QUALIFIED"


def _nonoverlapping(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    # An earlier canonical observation owns its complete five-minute window.
    # Apply independently to each decision class; do not pool the classes.
    kept = []
    last: dict[str, datetime] = {}
    for row in sorted(rows, key=lambda r: (r["start"], r["decision_id"])):
        cls = row["decision_class"]
        if cls in last and row["start"] < last[cls]:
            continue
        kept.append(row)
        last[cls] = row["start"] + timedelta(seconds=HORIZON_SECONDS)
    return kept, len(rows) - len(kept)


def _summary(rows: list[dict[str, Any]], *, interval: bool = False) -> dict[str, Any]:
    n = len(rows)
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_day[r["session_date"]].append(r)
    days = len(by_day)
    day_moves = [mean(r["terminal_move"] for r in by_day[d]) for d in sorted(by_day)]
    day_rates = [mean(int(r["positive"]) for r in by_day[d]) for d in sorted(by_day)]
    qualified = n >= MIN_SAMPLE and days >= MIN_SESSIONS
    ci = None
    if interval and qualified:
        # Resample whole session means, not overlapping/intraday observations.
        rng = random.Random(691047)
        draws = sorted(mean(rng.choices(day_moves, k=days)) for _ in range(1000))
        ci = [round(draws[24], 4), round(draws[974], 4)]
    return {
        "sample_size": n, "distinct_sessions": days,
        "minimum_sample_met": qualified,
        "positive_terminal_count": sum(int(r["positive"]) for r in rows),
        "positive_terminal_rate_pct": round(100 * mean(int(r["positive"]) for r in rows), 2) if n else None,
        "favorable_excursion_rate_pct": round(100 * mean(r["favorable_excursion"] > 0 for r in rows), 2) if n else None,
        "mean_terminal_move_points": round(mean(r["terminal_move"] for r in rows), 4) if n else None,
        "median_terminal_move_points": round(median(r["terminal_move"] for r in rows), 4) if n else None,
        "mean_mfe_points": round(mean(r["favorable_excursion"] for r in rows), 4) if n else None,
        "mean_mae_abs_points": round(mean(r["adverse_excursion"] for r in rows), 4) if n else None,
        "session_balanced_positive_rate_pct": round(100 * mean(day_rates), 2) if days else None,
        "session_balanced_mean_move_points": round(mean(day_moves), 4) if days else None,
        "session_bootstrap_mean_move_ci95_points": ci,
        "underlying_move_interval_state": ("ABOVE_ZERO" if ci[0] > 0 else "BELOW_ZERO" if ci[1] < 0 else "CONTAINS_ZERO") if ci else "NOT_ESTIMATED",
        "research_status": "SAMPLE_THRESHOLD_MET" if qualified else "INSUFFICIENT_SAMPLE",
    }


def _breakdowns(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    result = {}
    for field in DIMENSIONS:
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            groups[r[field]].append(r)
        # Bound response size; retain UNKNOWN for transparency. No ranking by outcomes.
        groups_order = sorted(groups, key=lambda k: (-len(groups[k]), k))
        chosen = [k for k in groups_order if k != "UNKNOWN"][:39]
        if "UNKNOWN" in groups: chosen.append("UNKNOWN")
        result[field] = [{"value": k, **_summary(groups[k])} for k in chosen]
    return result


def _flow_comparison(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Exploratory conditional association, not an indicator's causal effect."""
    strata: dict[tuple[str, ...], dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        # Condition on direction, time, gamma, setup and captured release. Unknown
        # strata cannot be treated as comparable evidence.
        key = tuple(r[k] for k in ("direction", "time_bucket", "gamma_regime", "setup", "release_version"))
        if "UNKNOWN" in key or r["flow_independence"] == "UNKNOWN":
            continue
        group = "HIGHER_INDEPENDENCE" if r["flow_independence"] in {"MOSTLY_INDEPENDENT", "INDEPENDENT"} else "LOWER_INDEPENDENCE"
        strata[key][group].append(r)
    compared = []
    for key in sorted(strata):
        high = _summary(strata[key]["HIGHER_INDEPENDENCE"])
        low = _summary(strata[key]["LOWER_INDEPENDENCE"])
        if not (high["minimum_sample_met"] and low["minimum_sample_met"]):
            continue
        compared.append({"direction": key[0], "time_bucket": key[1], "gamma_regime": key[2],
                         "setup": key[3], "release_version": key[4], "higher_independence": high,
                         "lower_independence": low,
                         "session_balanced_rate_difference_pct_points": round(high["session_balanced_positive_rate_pct"] - low["session_balanced_positive_rate_pct"], 2)})
    return {"status": "DESCRIPTIVE_COMPARISON_AVAILABLE" if compared else "INSUFFICIENT_COMPARABLE_EVIDENCE",
            "qualifying_strata": len(compared), "strata": compared[:40],
            "causal_or_incremental_predictive_value_established": False,
            "directional_order_flow_confirmation_measured": False}


def _report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    filtered, overlaps = _nonoverlapping(rows)
    dates = sorted({r["session_date"] for r in filtered})
    # Fixed last 30% of calendar sessions, with no threshold fitting. This is a
    # chronological diagnostic partition, not a prospective preregistered holdout.
    split = max(1, len(dates) - math.ceil(len(dates) * .3)) if len(dates) > 1 else len(dates)
    recent_dates = set(dates[split:])
    cohorts = {}
    for cls in CLASSES:
        selected = [r for r in filtered if r["decision_class"] == cls]
        prior = [r for r in selected if r["session_date"] not in recent_dates]
        recent = [r for r in selected if r["session_date"] in recent_dates]
        cohorts[cls] = {"all": _summary(selected, interval=True),
                        "earlier_sessions": _summary(prior, interval=True),
                        "recent_sessions": _summary(recent, interval=True),
                        "recent_breakdowns": _breakdowns(recent),
                        "recent_flow_comparison": _flow_comparison(recent),
                        "unknown_context_counts": {k: sum(r[k] == "UNKNOWN" for r in selected) for k in DIMENSIONS}}
    return {"unique_qualified_decisions_before_thinning": len(rows), "overlapping_windows_excluded": overlaps,
            "nonoverlapping_observations": len(filtered), "distinct_sessions": len(dates),
            "chronological_partition": {"earlier_session_count": split, "recent_session_count": len(recent_dates),
                                        "recent_start_date": dates[split] if recent_dates else None,
                                        "first_date": dates[0] if dates else None, "last_date": dates[-1] if dates else None},
            "cohorts": cohorts}


def capability() -> dict[str, Any]:
    return {"version": VERSION, "schema_version": SCHEMA_VERSION, "mode": "SHADOW_RESEARCH_ONLY",
            "symbol": "SPX", "read_only": True, "production_effect": "NONE",
            "behavioral_authority": False, "execution_authority": False, "broker_mutation": False,
            "changes_trade_decisions": False, "changes_risk_rules": False,
            "automatic_calibration_activation": False, "creates_signals": False,
            "horizon_seconds": HORIZON_SECONDS, "minimum_terminal_elapsed_seconds": MIN_TERMINAL_ELAPSED_SECONDS,
            "research_window_et": "09:35-11:30 (end exclusive)",
            "min_sample": MIN_SAMPLE, "min_distinct_sessions": MIN_SESSIONS,
            "max_report_rows": MAX_LIMIT}


def build_report(*, path: str | Path | None = None, limit: int = DEFAULT_LIMIT) -> dict[str, Any]:
    """Bounded request-time report; no grader calls, schema initialization or healing."""
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be an integer between 1 and {MAX_LIMIT}")
    resolved = Path(path) if path is not None else Path(persistent_sqlite_path(
        "APEX_EVIDENCE_PIPELINE_DB", "apex_evidence_pipeline.db", migrate_legacy=False))
    as_of = datetime.now(timezone.utc)
    base = {**capability(), "ok": True, "evaluated_at": as_of.isoformat(), "source": "CANONICAL_DECISION_AND_GRADING_LEDGER", "requested_limit": limit,
            "option_economics": {"status": "UNAVAILABLE_EXACT_CONTRACT_QUOTE_EVIDENCE",
                                 "estimated_option_pnl": None, "verified_fills": False,
                                 "reason": "Canonical SPX price grades do not contain independently linked same-contract SPXW entry/exit quotes and fees; paper quote rows do not independently identify the quoted contract."},
            "interpretation": ["Positive terminal movement and MFE measure the SPX underlying, not option returns or tradable fills.",
                               "Directional abstentions are separate counterfactual observations, never missed or executable trades.",
                               "The chronological recent partition is descriptive, not a prospective or fitted-model holdout.",
                               "Confidence bands are ordinal evidence scores, not win probabilities. Cohort differences are exploratory and may be confounded.",
                               "The session bootstrap is a descriptive uncertainty interval; session dependence and cohort multiplicity remain limitations."]}
    if not resolved.is_file():
        return {**base, "status": "WAITING_FOR_EVIDENCE_DB", "rows_examined": 0, "truncated": False,
                "exclusions": {}, **_report([])}
    rows: list[dict[str, Any]] = []
    exclusions: Counter[str] = Counter()
    seen: set[str] = set()
    examined = 0
    truncated = False
    try:
        with connection(resolved, read_only=True, heal=False, wal=False, timeout=3, busy_timeout_ms=3000) as conn:
            existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('decisions','grading_results')")}
            missing = sorted({"decisions", "grading_results"} - existing)
            if missing:
                return {**base, "status": "WAITING_FOR_CANONICAL_LEDGER_SCHEMA", "missing_tables": missing,
                        "rows_examined": 0, "truncated": False, "exclusions": {}, **_report([])}
            cursor = conn.execute("""SELECT d.decision_id,d.observed_at,d.session,d.direction,d.action,
                d.entry_price,d.confidence,d.learning_eligible,d.snapshot_json,
                g.status AS grade_status,g.graded_at,g.horizon_seconds,g.outcome_json
                FROM decisions d LEFT JOIN grading_results g ON d.decision_id=g.decision_id
                WHERE d.ticker='SPX' ORDER BY d.observed_at DESC,d.decision_id DESC LIMIT ?""", (limit + 1,))
            for raw in cursor:
                if examined == limit:
                    truncated = True
                    break
                examined += 1
                try:
                    row, reason = _qualified(dict(raw), as_of=as_of)
                except (TypeError, ValueError, OverflowError, KeyError):
                    row, reason = None, "MALFORMED_RECORD"
                if row is None:
                    exclusions[reason] += 1
                elif row["decision_id"] in seen:
                    exclusions["DUPLICATE_DECISION_ID"] += 1
                else:
                    seen.add(row["decision_id"])
                    rows.append(row)
    except (sqlite3.Error, OSError) as exc:
        # Do not treat partial reads as valid statistics or initialize a missing table.
        return {**base, "ok": False, "status": "DEGRADED_EVIDENCE_READ", "error": type(exc).__name__,
                "rows_examined": examined, "truncated": truncated, "exclusions": {}, **_report([])}
    report = _report(rows)
    recent = report["cohorts"][CLASSES[0]]["recent_sessions"]
    status = "RESEARCH_SAMPLE_THRESHOLD_MET" if recent["minimum_sample_met"] else "COLLECTING_EVIDENCE"
    return {**base, "status": status, "rows_examined": examined, "truncated": truncated,
            "exclusions": dict(sorted(exclusions.items())), **report}
