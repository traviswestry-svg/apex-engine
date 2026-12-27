"""engine/premium_strategy_routes.py — APEX 7.6.0 Premium Strategy API + spine hooks.

register_premium_strategy_routes(app, last_result_provider=...) attaches:

    GET /api/premium_strategy            — the structure recommendation,
                                           assembled read-only from the Data Bus
                                           + confluence + events.
    GET /api/premium_strategy/scorecard  — recommendation log aggregated by
                                           regime/strategy, with realized win-rate
                                           once outcomes are graded.

Mirrors engine/decision_routes.py: isolated so app.py stays thin, consumes the
already-composed bus object, and never 500s the dashboard.

SCANNER-SIDE SPINE HOOKS (7.6.0, wired into app.py)
---------------------------------------------------
A read-only GET polled every 20s must not fire notifications, so dispatch and
grading are driven from the same server-side spine the directional signals use:

  * dispatch_and_log(last_result, ticker, dispatcher, ...) is called from the
    /api/institutional_os composition cycle (right where the ENTER-NOW alert is
    dispatched). It logs a recommendation and fires `dispatcher(text)` ONLY when
    the structure changes vs. the last dispatched structure for that session —
    de-duped per (session_date, ticker), re-armed each session. Logging happens
    on change regardless of whether Telegram is enabled, so the scorecard fills
    even with alerts off.

  * grade_due_recommendations(chain_fetcher, now_et_provider, ...) is called from
    scanner_loop alongside signal_evaluator.mark_due_signals. It prices each logged
    structure at the live bid/ask five minutes after entry and writes the result
    after fees back to the row.
"""
from __future__ import annotations

import datetime as _dt
import json as _json
import os
import sqlite3
from engine.canonical_persistence import connect as canonical_sqlite_connect
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from flask import jsonify, request

from .brokers.paper_adapter import cost_per_contract
from .premium_chain_pricing import LIVE_BASIS, _Chain, _leg_price, _leg_spec
from .premium_strategy import build_premium_strategy

try:
    from zoneinfo import ZoneInfo as _ZI
    _EASTERN = _ZI("America/New_York")
except Exception:  # pragma: no cover
    _EASTERN = _dt.timezone.utc


def _expiration_for(last_result: Dict[str, Any], now_et: _dt.datetime) -> str:
    """The expiration these structures actually trade.

    APEX's premium structures are 0DTE (the exit plan says so: "flatten by 3:30 PM
    — 0DTE theta/gamma cliff"), so the expiration is today's session unless the bus
    states otherwise. Returned ISO; the chain fetcher expects that shape.
    """
    for key in ("expiration", "expiry", "target_expiration"):
        v = (last_result or {}).get(key) or ((last_result or {}).get("options") or {}).get(key)
        if v:
            return str(v)[:10]
    return now_et.strftime("%Y-%m-%d")
from .confluence import build_confluence

try:
    from .event_calendar import build_event_intelligence
except Exception:  # pragma: no cover - event layer optional
    build_event_intelligence = None  # type: ignore[assignment]

_DB_PATH = os.getenv("DB_PATH", "apex_tracking.db")
_LOCK = threading.Lock()
_LAST_STRATEGY: Dict[str, str] = {}        # ticker -> last strategy seen by the GET (UI hint)
_LAST_DISPATCH: Dict[str, str] = {}        # (session_date|ticker) -> last DISPATCHED strategy
_DB_READY = False

# Structure constants (kept local so this module doesn't depend on engine internals).
_CREDIT = {"BULL_PUT_CREDIT_SPREAD", "BEAR_CALL_CREDIT_SPREAD"}
_DEBIT = {"DEBIT_CALL_SPREAD", "DEBIT_PUT_SPREAD"}
_CONDOR = "IRON_CONDOR"
_NO_TRADE = "NO_TRADE"

_HOLD_SECONDS = 300                 # how long APEX holds a position
_EXIT_GRACE_SECONDS = 180           # the scanner looks about every 90 seconds
_MAX_QUOTE_AGE_SECONDS = 20
_GRADE_RULES = "apex.premium_grade.v2:live-exit-5m"


def _conn() -> sqlite3.Connection:
    c = canonical_sqlite_connect(_DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def _init_db() -> None:
    """Create/upgrade the recommendation log table. Non-fatal: disables logging on error."""
    global _DB_READY
    try:
        db_dir = os.path.dirname(_DB_PATH)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        with _conn() as c:
            c.execute(
                """CREATE TABLE IF NOT EXISTS premium_recommendations (
                       id            INTEGER PRIMARY KEY AUTOINCREMENT,
                       ts            TEXT,
                       session_date  TEXT,
                       ticker        TEXT,
                       strategy      TEXT,
                       premium_kind  TEXT,
                       confidence    REAL,
                       vix           REAL,
                       vix_regime    TEXT,
                       case_label    TEXT,
                       pop           REAL,
                       spot          REAL,
                       legs_json     TEXT,
                       outcome       TEXT,   -- NULL until graded: WIN | LOSS | NO_DATA | SCRATCH (no trade)
                       outcome_pnl   REAL,   -- net $ per spread, at the live exit quotes
                       outcome_notes TEXT,
                       outcome_ts    TEXT
                   )"""
            )
            # Migrate older tables that predate the grading columns.
            existing = {r["name"] for r in c.execute("PRAGMA table_info(premium_recommendations)")}
            for col, decl in (
                ("session_date", "TEXT"), ("spot", "REAL"), ("legs_json", "TEXT"),
                ("outcome_pnl", "REAL"), ("outcome_notes", "TEXT"), ("grade_rules", "TEXT"),
            ):
                if col not in existing:
                    c.execute(f"ALTER TABLE premium_recommendations ADD COLUMN {col} {decl}")
            c.execute("CREATE INDEX IF NOT EXISTS idx_pr_ungraded "
                      "ON premium_recommendations(outcome)")
            c.commit()
        _DB_READY = True
    except Exception as e:  # pragma: no cover
        _DB_READY = False
        print(f"Premium strategy log DISABLED — DB init failed at '{_DB_PATH}': {e}", flush=True)


def _log_recommendation(ticker: str, panel: Dict[str, Any], session_date: str,
                        spot: Optional[float]) -> None:
    if not _DB_READY:
        return
    try:
        legs = panel.get("legs") or {}
        with _conn() as c:
            c.execute(
                """INSERT INTO premium_recommendations
                   (ts, session_date, ticker, strategy, premium_kind, confidence, vix,
                    vix_regime, case_label, pop, spot, legs_json, outcome, outcome_pnl,
                    outcome_notes, outcome_ts)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,NULL)""",
                (
                    _dt.datetime.now(_dt.timezone.utc).isoformat(),
                    session_date, ticker,
                    panel.get("strategy"), panel.get("premium_kind"),
                    float(panel.get("confidence") or 0),
                    panel.get("vix"), panel.get("vix_regime"), panel.get("case"),
                    legs.get("pop"),
                    spot if spot is not None else panel.get("spot"),
                    _json.dumps(legs),
                ),
            )
            c.commit()
    except Exception as e:  # pragma: no cover
        print(f"Premium recommendation log error (non-fatal): {e}", flush=True)


def _fmt_strike(x: Any) -> str:
    """6270.0 -> '6270'; keeps a half-strike as '6272.5'."""
    v = _safe_float(x)
    if v is None:
        return "--"
    return str(int(v)) if float(v).is_integer() else f"{v:g}"


def _leg(action: str, strike: Any, right: str) -> str:
    """'S', 6270.0, 'P' -> 'S 6270P' — action + strike + right, no ambiguity."""
    return f"{action} {_fmt_strike(strike)}{right}"


def _alert_text(ticker: str, panel: Dict[str, Any], legs: Dict[str, Any]) -> str:
    """Telegram alert — a placeable order ticket, not a summary.

    Every leg is spelled out as B/S + strike + P/C so the structure can be entered
    without inferring which side is bought or sold. Kept scannable on a phone.
    """
    strategy = panel.get("strategy")
    conf = panel.get("confidence")
    lines: List[str] = [
        "APEX ALERT — Premium Strategy",
        f"{ticker}: {panel.get('strategy_label')} · Confidence {conf}",
        "",
    ]

    width = _safe_float(legs.get("width"))
    w_txt = f" ({_fmt_strike(width)} wide)" if width else ""

    if strategy == "BULL_PUT_CREDIT_SPREAD":
        # Sell the higher put, buy the lower put.
        lines.append(f"{_leg('S', legs.get('sell_leg'), 'P')} / "
                     f"{_leg('B', legs.get('buy_leg'), 'P')}{w_txt}")
    elif strategy == "BEAR_CALL_CREDIT_SPREAD":
        # Sell the lower call, buy the higher call.
        lines.append(f"{_leg('S', legs.get('sell_leg'), 'C')} / "
                     f"{_leg('B', legs.get('buy_leg'), 'C')}{w_txt}")
    elif strategy == "DEBIT_CALL_SPREAD":
        lines.append(f"{_leg('B', legs.get('buy_leg'), 'C')} / "
                     f"{_leg('S', legs.get('sell_leg'), 'C')}{w_txt}")
    elif strategy == "DEBIT_PUT_SPREAD":
        lines.append(f"{_leg('B', legs.get('buy_leg'), 'P')} / "
                     f"{_leg('S', legs.get('sell_leg'), 'P')}{w_txt}")
    elif strategy == _CONDOR:
        # Four legs — label each wing so the tested side is obvious.
        lines.append(f"PUTS   {_leg('S', legs.get('put_short'), 'P')} / "
                     f"{_leg('B', legs.get('put_long'), 'P')}")
        lines.append(f"CALLS  {_leg('S', legs.get('call_short'), 'C')} / "
                     f"{_leg('B', legs.get('call_long'), 'C')}")
        if width:
            lines.append(f"({_fmt_strike(width)} wide each side)")

    # Economics line.
    econ: List[str] = []
    cr = _safe_float(legs.get("entry_credit"))
    db = _safe_float(legs.get("entry_debit"))
    if cr is not None:
        econ.append(f"Net credit {cr:.2f}")
    elif db is not None:
        econ.append(f"Net debit {db:.2f}")
    pop = _safe_float(legs.get("pop"))
    if pop is not None:
        econ.append(f"POP {round(pop * 100)}%")
    rr = _safe_float(legs.get("risk_reward"))
    if rr is not None:
        econ.append(f"RR {rr:.2f}")
    if econ:
        lines.append(" · ".join(econ))

    mp = _safe_float(legs.get("max_profit"))
    ml = _safe_float(legs.get("max_loss"))
    if mp is not None and ml is not None:
        risk_line = f"Max profit ${mp:,.0f} · Max loss ${ml:,.0f} (per contract)"
        lines.append(risk_line)

    be = _safe_float(legs.get("breakeven"))
    if be is not None:
        lines.append(f"Breakeven {_fmt_strike(be)}")

    # Context line.
    ctx: List[str] = []
    spot = _safe_float(panel.get("price"))
    if spot is not None:
        ctx.append(f"Spot {_fmt_strike(spot)}")
    em = _safe_float(panel.get("expected_move"))
    if em is not None:
        ctx.append(f"EM ±{em:g}")
    vix = _safe_float(panel.get("vix"))
    if vix is not None:
        ctx.append(f"VIX {vix:g} {panel.get('vix_regime') or ''}".strip())
    sd = _safe_float(legs.get("short_delta"))
    if sd is not None:
        ctx.append(f"short Δ ~{round(abs(sd) * 100)}")
    if ctx:
        lines.append(" · ".join(ctx))

    xp = panel.get("exit_plan") or {}
    if xp.get("target") or xp.get("stop"):
        lines.append("")
    if xp.get("target"):
        lines.append(f"Exit: {xp['target']}")
    if xp.get("stop"):
        lines.append(f"Stop: {xp['stop']}")
    if xp.get("time_stop"):
        lines.append(f"Time: {xp['time_stop']}")

    if legs.get("pricing_basis") == "modeled_from_expected_move":
        lines.append("")
        lines.append("Strikes/pricing modeled from expected move — verify on the live chain.")
    return "\n".join(lines)


def _detect_change(ticker: str, strategy: str, panel: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """UI hint only: return an alert payload when the strategy flips (in-process)."""
    with _LOCK:
        prev = _LAST_STRATEGY.get(ticker)
        if strategy and strategy != prev:
            _LAST_STRATEGY[ticker] = strategy
            if prev is None:
                return None
            legs = panel.get("legs") or {}
            return {"changed": True, "from": prev, "to": strategy,
                    "text": _alert_text(ticker, panel, legs)}
    return None


# ── Scanner-side dispatch (authoritative log + alert-on-change) ──────────────
def dispatch_and_log(
    last_result: Dict[str, Any],
    ticker: str,
    dispatcher: Optional[Callable[[str], Any]] = None,
    *,
    confluence: Optional[Dict[str, Any]] = None,
    events: Optional[Dict[str, Any]] = None,
    spot: Optional[float] = None,
    now_et_provider: Optional[Callable[[], _dt.datetime]] = None,
    chain_fetcher: Optional[Callable[[str, str, str], Any]] = None,
) -> Dict[str, Any]:
    """Build the structure from the freshly composed bus; on a genuine change,
    log it and fire the dispatcher. Called from the /api/institutional_os cycle.

    De-dupe is scoped to (session_date, ticker) so it fires once per structure
    change per session and re-arms the next day — independent of dashboard polls.
    Returns {"changed": bool, "strategy": str, "dispatched": bool, "logged": bool}.
    Never raises.
    """
    out = {"changed": False, "strategy": None, "dispatched": False, "logged": False}
    try:
        lr = last_result or {}
        conf = confluence if confluence is not None else build_confluence(lr)
        ev = events if events is not None else (
            build_event_intelligence() if build_event_intelligence else {})
        # Resolve the clock FIRST: the structure's sigma must be scaled to the
        # session time remaining, and its price must come from the chain. A
        # modelled credit reads as fact in a Telegram alert.
        _now_et = (now_et_provider() if now_et_provider else
                   _dt.datetime.now(_EASTERN))
        panel = build_premium_strategy(
            lr, confluence=conf, events=ev, chain_fetcher=chain_fetcher,
            now_et=_now_et, symbol=ticker,
            expiration=_expiration_for(lr, _now_et))
        if not panel.get("available"):
            return out
        strategy = panel.get("strategy") or _NO_TRADE
        out["strategy"] = strategy

        # An alert carrying a modelled credit reads as fact in Telegram. If the
        # chain could not price the structure, there is nothing to alert on.
        if strategy != _NO_TRADE and not panel.get("tradeable"):
            out["unpriceable"] = True
            return out

        now_et = (now_et_provider() if now_et_provider else
                  _dt.datetime.now(_dt.timezone.utc))
        session_date = now_et.date().isoformat()
        key = f"{session_date}|{ticker}"

        with _LOCK:
            prev = _LAST_DISPATCH.get(key)
            changed = strategy != prev
            if changed:
                _LAST_DISPATCH[key] = strategy
        if not changed:
            return out
        out["changed"] = True

        # Resolve spot for grading (SPX price on the bus at rec time).
        if spot is None:
            spot = (((lr.get("market_state") or {}).get("price"))
                    or panel.get("spot"))
        # Log every genuine change (even NO_TRADE, for a complete session record;
        # NO_TRADE rows are skipped by the grader). Logging is independent of alerts.
        _log_recommendation(ticker, panel, session_date, _safe_float(spot))
        out["logged"] = _DB_READY

        # APEX 11.0E — capture the complete immutable decision-time genome.
        # This is deliberately independent of the legacy premium scorecard so
        # chain-priced economics, quote quality, evidence and provenance exist
        # before any history-dependent calibration is attempted.
        try:
            from .recommendation_ledger import build_capture, record_recommendation
            _capture = build_capture(
                ticker=ticker, panel=panel, last_result=lr,
                session_date=session_date, spot=_safe_float(spot),
                application_version=os.getenv("APEX_VERSION") or os.getenv("APP_VERSION") or "11.0E",
            )
            _ledger_result = record_recommendation(_capture)
            out["ledger_recorded"] = bool(_ledger_result.get("created") or _ledger_result.get("duplicate"))
            out["recommendation_id"] = _ledger_result.get("recommendation_id")
            out["ledger_duplicate"] = bool(_ledger_result.get("duplicate"))
        except Exception as _ledger_error:  # pragma: no cover - capture must never stop live decisions
            out["ledger_recorded"] = False
            out["ledger_error"] = str(_ledger_error)
            print(f"Recommendation ledger capture failed (non-fatal): {_ledger_error}", flush=True)

        # Alert only for actionable structures (a flip TO stand-aside is silent).
        if dispatcher and strategy != _NO_TRADE:
            try:
                dispatcher(_alert_text(ticker, panel, panel.get("legs") or {}))
                out["dispatched"] = True
            except Exception as e:  # pragma: no cover
                print(f"Premium alert dispatch failed (non-fatal): {e}", flush=True)
        return out
    except Exception as e:  # pragma: no cover
        print(f"dispatch_and_log recovered (non-fatal): {e}", flush=True)
        return out


# ── Outcome grading (live quotes at the five-minute exit) ───────────────────
def _safe_float(x: Any) -> Optional[float]:
    try:
        if x is None:
            return None
        return float(x)
    except (TypeError, ValueError):
        return None


def _parse_iso_utc(s: str) -> Optional[_dt.datetime]:
    if not s:
        return None
    try:
        d = _dt.datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=_dt.timezone.utc)
        return d.astimezone(_dt.timezone.utc)
    except (TypeError, ValueError):
        return None


def _persist_outcome(row_id: int, label: str, pnl: Optional[float], notes: str,
                     on_marked: Optional[Callable[[int, Dict[str, Any]], None]] = None) -> None:
    try:
        ts = _dt.datetime.now(_dt.timezone.utc).isoformat()
        with _conn() as c:
            c.execute(
                "UPDATE premium_recommendations SET outcome=?, outcome_pnl=?, "
                "outcome_notes=?, outcome_ts=?, grade_rules=? WHERE id=?",
                (label, pnl, notes, ts, _GRADE_RULES, row_id),
            )
            c.commit()
        if on_marked:
            on_marked(row_id, {"outcome": label, "outcome_pnl": pnl,
                               "outcome_notes": notes, "outcome_ts": ts})
    except Exception as e:  # pragma: no cover
        print(f"Premium outcome persist failed (non-fatal): {e}", flush=True)


def _closing_credit(strategy: str, legs: Dict[str, Any], ticker: str, expiration: str,
                    chain_fetcher: Any) -> Tuple[Optional[float], int, str]:
    """What closing the structure pays (negative: costs) at the live bid and ask."""
    spec = _leg_spec(strategy, legs)
    if not spec:
        return None, 0, f"no leg specification for {strategy}"
    chain, total = _Chain(chain_fetcher), 0.0
    for action, side, strike in spec:
        quote = chain.quote(ticker, expiration, side, strike)
        age = _safe_float((quote or {}).get("quote_age_seconds"))
        if age is None or not 0 <= age <= _MAX_QUOTE_AGE_SECONDS:
            return None, len(spec), f"no current quote for {strike:g} {side}"
        price, warnings = _leg_price(quote, "BUY" if action == "SELL" else "SELL")
        if price is None:
            return None, len(spec), f"{strike:g} {side}: {warnings[0]}"
        total += price if action == "BUY" else -price
    return total, len(spec), ""


def grade_due_recommendations(
    chain_fetcher: Optional[Callable[[str, str, str], Any]],
    now_et_provider: Callable[[], _dt.datetime],
    on_marked: Optional[Callable[[int, Dict[str, Any]], None]] = None,
) -> int:
    """Grade each logged structure at the exit APEX's rules give it: five minutes after
    entry, at the bid and ask then, after fees. Returns the number closed.

    Quotes from that moment cannot be fetched later, so a structure that could not be
    priced in time is NO_DATA. NO_TRADE rows are SCRATCH: there was no position.
    """
    if not _DB_READY:
        return 0
    now = now_et_provider().astimezone(_dt.timezone.utc)
    try:
        with _conn() as c:
            rows = c.execute(
                "SELECT * FROM premium_recommendations WHERE outcome IS NULL "
                "ORDER BY id ASC LIMIT 300"
            ).fetchall()
    except Exception as e:  # pragma: no cover
        print(f"Premium grade select failed (non-fatal): {e}", flush=True)
        return 0

    graded = 0
    for r in rows:
        strategy = r["strategy"] or _NO_TRADE
        opened = _parse_iso_utc(r["ts"])
        held = (now - opened).total_seconds() if opened else float("inf")
        if strategy == _NO_TRADE:
            _persist_outcome(r["id"], "SCRATCH", 0.0, "Stand-aside (no position).", on_marked)
            graded += 1
            continue
        if held < _HOLD_SECONDS:
            continue
        try:
            legs = _json.loads(r["legs_json"] or "{}") or {}
        except Exception:
            legs = {}
        entry = _safe_float(legs.get("entry_credit"))          # negative when it cost money
        if legs.get("pricing_basis") != LIVE_BASIS or entry is None:
            closing, problem, final = None, "the entry was not priced from the live chain", True
        elif held > _HOLD_SECONDS + _EXIT_GRACE_SECONDS:
            closing, problem, final = None, "no live quotes at the five-minute exit", True
        else:
            session = r["session_date"] or opened.astimezone(_EASTERN).date().isoformat()
            closing, count, problem = _closing_credit(strategy, legs, r["ticker"] or "SPX", session, chain_fetcher)
            final = False
        if closing is None:
            if final:
                _persist_outcome(r["id"], "NO_DATA", None, f"Not graded: {problem}.", on_marked)
                graded += 1
            continue
        fees = 2 * count * cost_per_contract()
        pnl = round((entry + closing) * 100.0 - fees, 2)
        _persist_outcome(r["id"], "WIN" if pnl > 0 else "LOSS", pnl,
                         f"Entry {entry:+.2f}, exit {closing:+.2f} after {held / 60:.1f} min, "
                         f"fees ${fees:.2f}: {pnl:+.2f} per spread.", on_marked)
        graded += 1
    return graded


def register_premium_strategy_routes(
    app,
    *,
    last_result_provider: Optional[Callable[[], Dict[str, Any]]] = None,
    default_ticker: str = "SPX",
    log_recommendations: bool = True,
    chain_fetcher: Optional[Callable[[str, str, str], Any]] = None,
) -> None:
    if log_recommendations:
        _init_db()

    @app.route("/api/premium_strategy")
    def _premium_strategy():
        try:
            ticker = (request.args.get("ticker") or default_ticker).upper()
            lr = (last_result_provider() if last_result_provider else {}) or {}
            conf = build_confluence(lr)
            ev = build_event_intelligence() if build_event_intelligence else {}
            _now = _dt.datetime.now(_EASTERN)
            panel = build_premium_strategy(
                lr, confluence=conf, events=ev, chain_fetcher=chain_fetcher,
                now_et=_now, symbol=default_ticker,
                expiration=_expiration_for(lr, _now))

            alert = None
            if panel.get("available"):
                # UI hint only; the authoritative log+dispatch runs on the
                # institutional_os cycle via dispatch_and_log().
                alert = _detect_change(ticker, panel.get("strategy", ""), panel)
            panel["alert"] = alert
            return jsonify({"ok": True, "ticker": ticker, "premium_strategy": panel})
        except Exception as e:
            return jsonify({"ok": True, "premium_strategy": {
                "available": False, "note": f"premium strategy route recovered: {e}",
                "strategy": "NO_TRADE", "strategy_label": "No Trade",
                "premium_kind": "NONE", "confidence": 0,
                "headline": "NO TRADE — STAND ASIDE",
                "reason": [f"route recovered: {e}"], "legs": {}, "exit_plan": {},
                "story": [], "opening_range_model": {"active": False},
            }})

    @app.route("/api/premium_strategy/scorecard")
    def _premium_scorecard():
        try:
            if not _DB_READY:
                return jsonify({"ok": True, "scorecard": {
                    "available": False, "note": "recommendation logging not initialized.",
                    "by_regime": [], "by_strategy": [], "total": 0}})
            with _conn() as c:
                rows = c.execute(
                    "SELECT strategy, premium_kind, vix_regime, confidence, outcome, "
                    "outcome_pnl, grade_rules FROM premium_recommendations"
                ).fetchall()

            by_strategy: Dict[str, Dict[str, Any]] = {}
            by_regime: Dict[str, Dict[str, Any]] = {}
            graded = 0
            net_pnl = 0.0
            for r in rows:
                s = r["strategy"] or "UNKNOWN"
                reg = r["vix_regime"] or "MID"
                oc = r["outcome"] if r["grade_rules"] == _GRADE_RULES else None
                pnl = r["outcome_pnl"] if r["outcome_pnl"] is not None else 0.0
                for bucket, key in ((by_strategy, s), (by_regime, reg)):
                    b = bucket.setdefault(key, {"count": 0, "wins": 0, "losses": 0,
                                                "graded": 0, "conf_sum": 0.0, "pnl": 0.0})
                    b["count"] += 1
                    b["conf_sum"] += float(r["confidence"] or 0)
                    if oc == "WIN":
                        b["wins"] += 1; b["graded"] += 1; b["pnl"] += pnl
                    elif oc == "LOSS":
                        b["losses"] += 1; b["graded"] += 1; b["pnl"] += pnl
                if oc in ("WIN", "LOSS"):
                    graded += 1
                    net_pnl += pnl

            def _fmt(bucket: Dict[str, Dict[str, Any]], label_key: str) -> List[Dict[str, Any]]:
                out = []
                for k, v in sorted(bucket.items()):
                    wr = round(100.0 * v["wins"] / v["graded"], 1) if v["graded"] else None
                    out.append({
                        label_key: k, "count": v["count"], "graded": v["graded"],
                        "wins": v["wins"], "losses": v["losses"], "win_rate_pct": wr,
                        "net_pnl": round(v["pnl"], 2) if v["graded"] else None,
                        "avg_confidence": round(v["conf_sum"] / v["count"], 1) if v["count"] else None,
                    })
                return out

            return jsonify({"ok": True, "scorecard": {
                "available": True,
                "total": len(rows),
                "graded": graded,
                "net_pnl": round(net_pnl, 2),
                "note": ("Each structure is priced at the live bid/ask five minutes after "
                         "entry, after fees. Older results, settled at the 4 PM close, are left out."),
                "by_strategy": _fmt(by_strategy, "strategy"),
                "by_regime": _fmt(by_regime, "vix_regime"),
            }})
        except Exception as e:
            return jsonify({"ok": True, "scorecard": {
                "available": False, "note": f"scorecard recovered: {e}",
                "by_regime": [], "by_strategy": [], "total": 0}})
