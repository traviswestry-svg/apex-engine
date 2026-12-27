"""
signal_evaluator.py — Auto-scoring of Pine signals by SPX forward movement.

WHY THIS EXISTS
---------------
Pine signals land at /tv_signal and are stored in an in-memory signal_log whose
outcome fields (outcome / outcome_pnl / outcome_notes) were only ever filled by a
manual POST to /api/signal_outcome that nothing called. Result: every signal's
outcome stayed null, so the ICI gate could never be calibrated against realized
results, and the log died on every restart.

This module fixes both:
  1. Persists every signal to SQLite (survives restarts, accumulates over time).
  2. Auto-scores each signal, once it is old enough, by the SPX price move over a
     short window after entry — recording BOTH max favorable excursion (MFE) and
     max adverse excursion (MAE) in points, plus a WIN/LOSS/SCRATCH label.

DESIGN NOTES
------------
- Outcome measure is SPX index movement, NOT option P&L (deliberate: option P&L
  would fold in strike/IV/theta and measure the expression, not the signal).
- We store raw MFE and MAE in points. The WIN/LOSS label is just a *view* over
  those numbers at the current thresholds, so you can re-classify later with
  different thresholds WITHOUT re-marking anything. The raw excursions are the
  durable data.
- Classification (path-aware):
    WIN     : favorable move reached +WIN_PTS before adverse move reached -LOSS_PTS
    LOSS    : adverse move reached -LOSS_PTS before favorable reached +WIN_PTS
    SCRATCH : neither threshold hit within the window (chop)
    NO_DATA : the window's bars never became complete; not a result, never counted
- outcome_pnl is what the simulated trade could have booked: the target on a WIN,
  the stop (or a worse opening price beyond it) on a LOSS, the last close on a
  SCRATCH. It is never the best price seen (that is mfe_pts).
- Every grade stores GRADE_VERSION and its window, and statistics and learning use
  only grades made by the current rules over the current window.
- Runs off the existing background scanner cycle (no new scheduler). Every cycle
  it marks any signal that is (a) unscored and (b) at least WINDOW_MIN old.

This module NEVER raises into the caller: every public entry point is guarded.
It is intentionally decoupled from the Director's evaluator (which scores
director_directives, a different data source).
"""

from __future__ import annotations
from engine.silent_degradation_observability import record_degradation

import os
import sqlite3
import datetime as dt
from typing import Any, Dict, List, Optional, Callable, Tuple


# ── Config (env-overridable) ────────────────────────────────────────────────
def _envf(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _envi(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


# Five minutes: the decision grader's horizon, and how long APEX holds a position.
SIGNAL_EVAL_WINDOW_MIN = max(1, _envi("SIGNAL_EVAL_WINDOW_MIN", 5))
# Meaningful SPX move thresholds, in points.
SIGNAL_EVAL_WIN_PTS = _envf("SIGNAL_EVAL_WIN_PTS", 3.0)
SIGNAL_EVAL_LOSS_PTS = _envf("SIGNAL_EVAL_LOSS_PTS", 3.0)
# Small grace so we mark only once enough forward bars almost certainly exist.
SIGNAL_EVAL_GRACE_MIN = _envi("SIGNAL_EVAL_GRACE_MIN", 1)

# An alert arrives just after the bar that made it closes. Up to this many seconds
# late, the minute it arrives in still counts as the first minute of the trade.
ALERT_DELAY_SECONDS = 10
GRADE_VERSION = "apex.signal_grade.v2"

_EASTERN = None  # injected from app to avoid re-importing tz


# ── Persistence ─────────────────────────────────────────────────────────────
def _db_path() -> str:
    # Mirror the app's DB path convention; own table lives alongside the others.
    return os.getenv("SIGNAL_EVAL_DB_PATH", os.getenv("DB_PATH", "apex_tracking.db"))


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(_db_path(), timeout=10)
    c.row_factory = sqlite3.Row
    return c


try:  # optional heal helper; degrade to a no-op if unavailable
    from engine.db_resilience import ensure_healthy_db as _ensure_healthy_db  # type: ignore
except Exception:  # pragma: no cover
    def _ensure_healthy_db(path):  # type: ignore
        return {"ok": True, "healed": False}


_READY = False


def _ensure_ready() -> bool:
    """Quarantine a corrupt DB and ensure the pine_signals table exists.

    Idempotent and cached per process so readers (mark_due_signals, scorecard,
    record_signal) can call it cheaply. This is what makes table creation
    independent of startup ordering — a fresh or replaced DB is initialized on
    first read instead of raising 'no such table: pine_signals'.
    """
    global _READY
    if _READY:
        return True
    _ensure_healthy_db(_db_path())
    ok = init_signal_eval_db()
    _READY = ok
    return ok


def init_signal_eval_db() -> bool:
    """Create the signals table if absent. Returns True on success."""
    _ensure_healthy_db(_db_path())
    try:
        with _conn() as c:
            c.execute(
                """
                CREATE TABLE IF NOT EXISTS pine_signals (
                    received_at    TEXT PRIMARY KEY,   -- ISO UTC, the join key to the in-memory log
                    received_at_et TEXT,
                    ticker         TEXT,
                    signal         TEXT,               -- CALL / PUT
                    direction      TEXT,               -- BULLISH / BEARISH
                    system         TEXT,               -- PINE_APEX_OS_v1 etc.
                    score          REAL,
                    entry_price    REAL,               -- signal 'price'/'close' at entry
                    apex_ici       REAL,
                    apex_decision  TEXT,
                    apex_auction   TEXT,
                    poc            REAL,
                    vah            REAL,
                    val            REAL,
                    -- outcome (filled by auto-marker) --
                    outcome        TEXT,               -- WIN / LOSS / SCRATCH / null=unscored
                    mfe_pts        REAL,               -- max favorable excursion (pts, signed +)
                    mae_pts        REAL,               -- max adverse excursion (pts, signed -)
                    outcome_pnl    REAL,               -- convenience = mfe if win else mae
                    outcome_notes  TEXT,
                    marked_at      TEXT
                    ,learning_synced_at TEXT
                    ,learning_sync_error TEXT
                    ,grade_version  TEXT               -- rules that produced the outcome
                    ,window_min     INTEGER            -- minutes graded
                );
                """
            )
            c.execute("CREATE INDEX IF NOT EXISTS idx_ps_unscored ON pine_signals(outcome);")
            c.execute("CREATE INDEX IF NOT EXISTS idx_ps_system ON pine_signals(system, received_at);")
            cols = {r[1] for r in c.execute("PRAGMA table_info(pine_signals)").fetchall()}
            if "learning_synced_at" not in cols:
                c.execute("ALTER TABLE pine_signals ADD COLUMN learning_synced_at TEXT")
            if "learning_sync_error" not in cols:
                c.execute("ALTER TABLE pine_signals ADD COLUMN learning_sync_error TEXT")
            if "grade_version" not in cols:
                c.execute("ALTER TABLE pine_signals ADD COLUMN grade_version TEXT")
            if "window_min" not in cols:
                c.execute("ALTER TABLE pine_signals ADD COLUMN window_min INTEGER")
        return True
    except Exception as e:  # pragma: no cover - defensive
        print(f"signal_evaluator: init failed: {e}", flush=True)
        return False


def record_signal(sig: Dict[str, Any]) -> None:
    """Persist a freshly-received signal. Safe to call from /tv_signal.

    Idempotent on received_at (INSERT OR IGNORE) so a replay never double-inserts.
    """
    _ensure_ready()
    try:
        entry = sig.get("price")
        if entry is None:
            entry = sig.get("close")
        with _conn() as c:
            c.execute(
                """
                INSERT OR IGNORE INTO pine_signals
                  (received_at, received_at_et, ticker, signal, direction, system,
                   score, entry_price, apex_ici, apex_decision, apex_auction, poc, vah, val)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    sig.get("received_at"),
                    sig.get("received_at_et"),
                    sig.get("ticker"),
                    sig.get("signal"),
                    sig.get("direction"),
                    sig.get("system"),
                    _num(sig.get("score")),
                    _num(entry),
                    _num(sig.get("apex_ici")),
                    sig.get("apex_decision"),
                    sig.get("apex_auction"),
                    _num(sig.get("poc")),
                    _num(sig.get("vah")),
                    _num(sig.get("val")),
                ),
            )
    except Exception as e:  # pragma: no cover
        print(f"signal_evaluator: record_signal failed: {e}", flush=True)


def _num(x: Any) -> Optional[float]:
    if x is None:
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# ── Marking ─────────────────────────────────────────────────────────────────
def _parse_iso_utc(s: str) -> Optional[dt.datetime]:
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def _excursions(entry_price: float, side: str,
                fwd_bars: List[Dict[str, Any]]) -> Tuple[float, float]:
    """Return (mfe_pts, mae_pts) over forward bars, signed relative to the trade.

    For a CALL: favorable = up. MFE = max(high)-entry (>=0), MAE = min(low)-entry (<=0).
    For a PUT: favorable = down. We flip signs so MFE is still the favorable (>=0)
    magnitude and MAE the adverse (<=0) magnitude, both expressed in the trade's frame.
    """
    is_call = str(side).upper() == "CALL"
    highs = [b for b in (_num(x.get("h")) for x in fwd_bars) if b is not None]
    lows = [b for b in (_num(x.get("l")) for x in fwd_bars) if b is not None]
    if not highs or not lows:
        return (0.0, 0.0)
    hi = max(highs)
    lo = min(lows)
    if is_call:
        mfe = hi - entry_price          # best up-move (favorable)
        mae = lo - entry_price          # worst down-move (adverse, <=0)
    else:  # PUT
        mfe = entry_price - lo          # best down-move (favorable, positive magnitude)
        mae = entry_price - hi          # worst up-move (adverse, <=0)
    # Clamp to sensible signs.
    mfe = max(mfe, 0.0)
    mae = min(mae, 0.0)
    return (round(mfe, 2), round(mae, 2))


def _classify_pathaware(entry_price: float, side: str,
                        fwd_bars: List[Dict[str, Any]]) -> Tuple[str, float, float, float]:
    """Path-aware WIN/LOSS/SCRATCH: which threshold was hit FIRST, bar by bar.

    Returns (label, mfe_pts, mae_pts, pnl_pts). mfe/mae are the full-window
    excursions (durable data); the label reflects which threshold was crossed
    first, and pnl is where the simulated trade got out.
    """
    is_call = str(side).upper() == "CALL"
    win_t = SIGNAL_EVAL_WIN_PTS
    loss_t = SIGNAL_EVAL_LOSS_PTS
    sign = 1 if is_call else -1
    label = "SCRATCH"
    last = _num(fwd_bars[-1].get("c")) if fwd_bars else None
    pnl = (last - entry_price) * sign if last is not None else 0.0
    for b in fwd_bars:
        h = _num(b.get("h"))
        l = _num(b.get("l"))
        if h is None or l is None:
            continue
        if is_call:
            fav = h - entry_price      # intrabar best favorable
            adv = l - entry_price      # intrabar worst adverse (<=0)
        else:
            fav = entry_price - l
            adv = entry_price - h
        # Path-aware but intrabar-ambiguous: if a single bar spans both thresholds
        # we cannot know order within the bar, so we treat adverse-first as the
        # conservative assumption (counts as LOSS) — never over-credit a win.
        hit_adv = adv <= -loss_t
        hit_fav = fav >= win_t
        if hit_adv:
            label = "LOSS"
            opened = _num(b.get("o"))
            pnl = min(-loss_t, (opened - entry_price) * sign if opened is not None else -loss_t)
            break
        if hit_fav:
            label = "WIN"
            pnl = win_t
            break
    mfe, mae = _excursions(entry_price, side, fwd_bars)
    return (label, mfe, mae, round(pnl, 2))


def _window_bars(received: dt.datetime, bars: List[Dict[str, Any]],
                 minutes: int) -> Tuple[List[Dict[str, Any]], dt.datetime]:
    """The 1-minute bars of the trade's window, in order, and when the window ends.

    A bar that opens as the window ends belongs to the next minute, so it is out.
    """
    start = received.replace(second=0, microsecond=0)
    if (received - start).total_seconds() > ALERT_DELAY_SECONDS:
        start += dt.timedelta(minutes=1)
    end = start + dt.timedelta(minutes=minutes)
    start_ms, end_ms = start.timestamp() * 1000, end.timestamp() * 1000
    by_minute = {}
    for b in bars:
        t = _num(b.get("t"))
        if (t is not None and start_ms <= t < end_ms
                and all(_num(b.get(k)) is not None for k in "hlc")):
            by_minute[int(t // 60000)] = b
    return [by_minute[m] for m in sorted(by_minute)], end


def mark_due_signals(
    get_intraday_bars: Callable[..., List[Dict[str, Any]]],
    now_utc: Optional[dt.datetime] = None,
    on_marked: Optional[Callable[[str, Dict[str, Any]], None]] = None,
) -> int:
    """Score every unscored signal that is now old enough. Returns count marked.

    `get_intraday_bars(ticker, multiplier, limit_days)` is injected from the app so
    this module has no Polygon dependency of its own. `on_marked(received_at, patch)`
    is an optional callback to sync the in-memory log.
    """
    now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    window = SIGNAL_EVAL_WINDOW_MIN
    grace = dt.timedelta(minutes=SIGNAL_EVAL_GRACE_MIN)

    _ensure_ready()
    try:
        with _conn() as c:
            rows = c.execute(
                "SELECT * FROM pine_signals WHERE outcome IS NULL ORDER BY received_at ASC LIMIT 200"
            ).fetchall()
    except Exception as e:  # pragma: no cover
        print(f"signal_evaluator: select failed: {e}", flush=True)
        return 0

    if not rows:
        return 0

    # Cache bars per ticker for this pass (usually just SPX).
    bars_cache: Dict[str, List[Dict[str, Any]]] = {}
    marked = 0

    for r in rows:
        recv = _parse_iso_utc(r["received_at"])
        if not recv or now_utc < _window_bars(recv, [], window)[1] + grace:
            continue  # not old enough yet
        entry = _num(r["entry_price"])
        if entry is None or entry <= 0 or str(r["signal"]).upper() not in ("CALL", "PUT"):
            _persist_outcome(r["received_at"], "NO_DATA", None, None,
                             "No entry price or direction on signal — cannot score.", on_marked)
            marked += 1
            continue

        ticker = (r["ticker"] or "SPX")
        if ticker not in bars_cache:
            try:
                bars_cache[ticker] = get_intraday_bars(ticker, 1, 3)  # 1-min bars, ~3d
            except Exception as e:
                print(f"signal_evaluator: bar fetch failed for {ticker}: {e}", flush=True)
                bars_cache[ticker] = []
        fwd, _ = _window_bars(recv, bars_cache[ticker], window)

        if len(fwd) < window:
            # A missing minute could hide the stop, so an incomplete window has no
            # result. Retry for a day in case the provider backfills, then give up.
            if recv < now_utc - dt.timedelta(days=1):
                _persist_outcome(r["received_at"], "NO_DATA", None, None,
                                 f"Only {len(fwd)} of {window} one-minute bars available.", on_marked)
                marked += 1
            continue

        label, mfe, mae, pnl = _classify_pathaware(entry, r["signal"], fwd)
        notes = (f"MFE {mfe:+.2f} / MAE {mae:+.2f} pts over {SIGNAL_EVAL_WINDOW_MIN}m "
                 f"(win≥{SIGNAL_EVAL_WIN_PTS}, loss≥{SIGNAL_EVAL_LOSS_PTS}); {len(fwd)} bars.")
        _persist_outcome(r["received_at"], label, mfe, mae, notes, on_marked, pnl=pnl)
        marked += 1

    return marked


def _persist_outcome(received_at: str, label: str, mfe: Optional[float], mae: Optional[float],
                     notes: str, on_marked: Optional[Callable[[str, Dict[str, Any]], None]],
                     pnl: Optional[float] = None) -> None:
    marked_at = dt.datetime.now(dt.timezone.utc).isoformat()
    try:
        with _conn() as c:
            c.execute(
                """UPDATE pine_signals
                   SET outcome=?, mfe_pts=?, mae_pts=?, outcome_pnl=?, outcome_notes=?, marked_at=?,
                       grade_version=?, window_min=?
                   WHERE received_at=?""",
                (label, mfe, mae, pnl, notes, marked_at, GRADE_VERSION, SIGNAL_EVAL_WINDOW_MIN, received_at),
            )
    except Exception as e:  # pragma: no cover
        print(f"signal_evaluator: persist failed: {e}", flush=True)
        return
    if on_marked:
        try:
            on_marked(received_at, {
                "outcome": label, "outcome_pnl": pnl, "outcome_notes": notes,
                "mfe_pts": mfe, "mae_pts": mae,
            })
        except Exception as exc:
            record_degradation(component="signal_evaluator", operation="outcome_mark_callback",
                               exc=exc, fallback="OUTCOME_PERSISTED_WITHOUT_CALLBACK",
                               decision_authority_suppressed=False,
                               source="signal_evaluator.py")


def sync_completed_to_learning(limit: int = 200) -> Dict[str, int]:
    """Promote each completed Pine evaluation to Phase 22 exactly once.

    Failures remain unsynced and are retried by the next scanner cycle. The
    deterministic trade_id plus Phase 22's UNIQUE(trade_id) makes this safe
    across deploys, restarts, duplicate callbacks, and webhook retries.
    """
    _ensure_ready()
    with _conn() as c:
        rows = c.execute(
            """SELECT * FROM pine_signals
               WHERE outcome IN ('WIN','LOSS','SCRATCH') AND outcome_pnl IS NOT NULL
                 AND grade_version=? AND learning_synced_at IS NULL
               ORDER BY received_at ASC LIMIT ?""", (GRADE_VERSION, max(1, min(int(limit), 1000)))
        ).fetchall()
    synced = failed = 0
    for r in rows:
        try:
            from engine.trade_director_institutional_learning import archive_learning_record
            side = str(r["signal"] or "").upper()
            direction = "BULLISH" if side == "CALL" else "BEARISH" if side == "PUT" else "UNKNOWN"
            trade_id = "PINE-" + __import__("hashlib").sha256(str(r["received_at"]).encode()).hexdigest()[:20].upper()
            context = {
                "symbol": r["ticker"] or "SPX",
                "position": {"trade_id": trade_id, "side": direction, "entered_at": r["received_at"]},
                "decision": {"dominant_direction": direction, "confidence": r["score"] or r["apex_ici"] or 0},
                "strategy": {"selected_strategy": r["system"] or "PINE_TRIGGER"},
                "trade_lifecycle": {"lifecycle_id": trade_id, "provenance": [{"engine": "PINE_SIGNAL_EVALUATOR", "value": r["outcome"]}]},
                "simulation": {"type": "SIMULATED_TRIGGER_TRADE", "broker_filled": False},
            }
            pnl = float(r["outcome_pnl"] or 0)
            archive_learning_record(context, {
                "trade_id": trade_id, "realized_pnl": pnl,
                "r_multiple": pnl / max(SIGNAL_EVAL_LOSS_PTS, 0.01),
                "mfe": r["mfe_pts"], "mae": r["mae_pts"],
                "duration_minutes": r["window_min"],
                "closed_at": r["marked_at"], "exit_reason": "AUTO_EVALUATION_WINDOW",
                "source": "SIMULATED_TRIGGER_TRADE",
                "grade_version": r["grade_version"],
                "notes": r["outcome_notes"],
            })
            with _conn() as c:
                c.execute("UPDATE pine_signals SET learning_synced_at=?, learning_sync_error=NULL WHERE received_at=?",
                          (dt.datetime.now(dt.timezone.utc).isoformat(), r["received_at"]))
            synced += 1
        except Exception as exc:
            with _conn() as c:
                c.execute("UPDATE pine_signals SET learning_sync_error=? WHERE received_at=?",
                          (str(exc)[:500], r["received_at"]))
            failed += 1
    return {"eligible": len(rows), "synced": synced, "failed": failed}


# ── Reporting ───────────────────────────────────────────────────────────────
def scorecard(system: Optional[str] = None) -> Dict[str, Any]:
    """Aggregate win/loss stats. Optionally filter to one system (e.g. PINE_APEX_OS_v1).

    Counts only grades made by the current rules over the current window; the rest
    are reported as ``excluded`` instead of being mixed in.
    """
    q = ("SELECT outcome, mfe_pts, mae_pts, outcome_pnl, apex_ici, grade_version, window_min "
         "FROM pine_signals WHERE outcome IS NOT NULL")
    params: List[Any] = []
    if system:
        q += " AND system=?"
        params.append(system)
    _ensure_ready()
    try:
        with _conn() as c:
            rows = c.execute(q, params).fetchall()
    except Exception as e:  # pragma: no cover
        return {"ok": False, "error": str(e)}

    current = [r for r in rows if r["grade_version"] == GRADE_VERSION
               and r["window_min"] == SIGNAL_EVAL_WINDOW_MIN]
    basis = {"window_minutes": SIGNAL_EVAL_WINDOW_MIN, "grade_version": GRADE_VERSION,
             "excluded": {"older_rules_or_window": len(rows) - len(current),
                          "no_data": sum(1 for r in current if r["outcome"] == "NO_DATA")}}
    rows = [r for r in current if r["outcome"] != "NO_DATA"]
    n = len(rows)
    if n == 0:
        return {"ok": True, "n": 0, "note": "No scored signals yet.", **basis}
    wins = sum(1 for r in rows if r["outcome"] == "WIN")
    losses = sum(1 for r in rows if r["outcome"] == "LOSS")
    scratches = n - wins - losses
    decisive = wins + losses
    avg_mfe = round(sum((r["mfe_pts"] or 0) for r in rows) / n, 2)
    avg_mae = round(sum((r["mae_pts"] or 0) for r in rows) / n, 2)
    # ICI diagnostic: mean ICI of winners vs losers — the core calibration signal.
    win_ici = [r["apex_ici"] for r in rows if r["outcome"] == "WIN" and r["apex_ici"] is not None]
    loss_ici = [r["apex_ici"] for r in rows if r["outcome"] == "LOSS" and r["apex_ici"] is not None]
    return {
        "ok": True,
        "n": n,
        "wins": wins,
        "losses": losses,
        "scratches": scratches,
        "win_rate_decisive": round(100 * wins / decisive, 1) if decisive else None,
        "win_rate_all": round(100 * wins / n, 1),
        "avg_pnl_pts": round(sum((r["outcome_pnl"] or 0) for r in rows) / n, 2),
        "avg_mfe_pts": avg_mfe,
        "avg_mae_pts": avg_mae,
        "mean_ici_winners": round(sum(win_ici) / len(win_ici), 1) if win_ici else None,
        "mean_ici_losers": round(sum(loss_ici) / len(loss_ici), 1) if loss_ici else None,
        "system": system or "ALL",
        **basis,
    }


def recent_signals(limit: int = 50) -> List[Dict[str, Any]]:
    """Return the most recent signals from the durable table, newest first.

    Shaped to match the in-memory SCANNER_STATE["signal_log"] entries so the
    dashboard's Pine Signal Log renders identically after a restart. `received_at`
    is preserved verbatim because it is the join key the auto-marker patches on.

    Note: the durable table stores the scoring-relevant subset of each signal, so
    display-only fields the webhook carried but the table does not persist
    (apex_acceptance, apex_poc_migration, bar_time, intern_score, signal_num,
    vwap) come back as None. That is a deliberate trade-off — a partially
    hydrated log beats an empty tab, and the outcome data (the part that matters
    for review) is complete.
    """
    try:
        with _conn() as c:
            rows = c.execute(
                "SELECT * FROM pine_signals ORDER BY received_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
    except Exception as e:  # pragma: no cover - defensive
        print(f"signal_evaluator: recent_signals failed: {e}", flush=True)
        return []

    out: List[Dict[str, Any]] = []
    for r in rows:
        k = r.keys()
        out.append({
            "ticker":         r["ticker"],
            "signal":         r["signal"],
            "direction":      r["direction"],
            "price":          r["entry_price"],
            "close":          r["entry_price"],
            "score":          r["score"],
            "system":         r["system"],
            "apex_decision":  r["apex_decision"],
            "apex_auction":   r["apex_auction"],
            "apex_ici":       r["apex_ici"],
            "poc":            r["poc"],
            "vah":            r["vah"],
            "val":            r["val"],
            # Not persisted by the scoring table — display-only fields.
            "apex_poc_migration": None,
            "apex_acceptance":    None,
            "timeframe":      None,
            "ema8":           None,
            "ema21":          None,
            "vwap":           None,
            "vix":            None,
            "orb_high":       None,
            "orb_low":        None,
            "intern_score":   None,
            "signal_num":     None,
            "bar_time":       None,
            # Outcome (graded by mark_due_signals).
            "outcome":        r["outcome"],
            # Older grades stored the best price seen here, not the trade's result.
            "outcome_pnl":    r["outcome_pnl"] if "grade_version" in k and r["grade_version"] else None,
            "outcome_notes":  r["outcome_notes"] if "outcome_notes" in k else None,
            "mfe_pts":        r["mfe_pts"] if "mfe_pts" in k else None,
            "mae_pts":        r["mae_pts"] if "mae_pts" in k else None,
            "received_at":    r["received_at"],
            "received_at_et": r["received_at_et"],
            "hydrated":       True,   # marks a row restored from disk, not this process
        })
    return out
