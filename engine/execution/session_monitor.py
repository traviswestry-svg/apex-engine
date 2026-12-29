"""Watches the trading window from the web process.

Keeps the decision fresh when no dashboard is open, and sends three kinds of
Telegram message: a morning readiness report, an alert when live data stops or
returns, and a report once the day's trades are closed.

Read-only: it never places, cancels or closes an order. What has been sent is
stored on the data disk, so a restarted or overlapping worker does not repeat it.
"""
from __future__ import annotations

import datetime as dt
import glob
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from engine.canonical_market_calendar import session_schedule
from engine.execution import safety_state
from engine.execution.safety_state import EASTERN

TICK_SECONDS = 15.0
CHECK_SECONDS = 45.0          # one option-chain request per check
DECISION_REFRESH_SECONDS = 40.0
MAX_OPTION_AGE = 60.0
MAX_SPOT_AGE = 60.0
MAX_HEARTBEAT_AGE = 120.0
MAX_SCAN_AGE = 900.0          # scans normally start every 5 minutes
CONFIRM_CHECKS = 2            # one bad reading is not an outage
CLAIM_SECONDS = 60.0          # a worker that died while sending releases its claim

WARM_FROM, MORNING_FROM, MORNING_UNTIL = 9 * 60 + 25, 9 * 60 + 36, 10 * 60 + 30
WATCH_FROM, WATCH_UNTIL = 9 * 60 + 30, 11 * 60 + 55
LATE_REPORT, REPORT_UNTIL = 12 * 60 + 15, 20 * 60

NAMES = {"options": "SPXW option quotes", "spot": "SPX price", "scanner": "Market scans"}


def _age(seconds: Optional[float]) -> str:
    if seconds is None:
        return "unavailable"
    return f"{seconds:.0f} s old" if seconds < 120 else f"{seconds / 60:.0f} min old"


def _money(value: float) -> str:
    return f"{'-' if value < 0 else '+' if value > 0 else ''}${abs(value):,.2f}"


class SessionMonitor:
    def __init__(self, *, send: Callable[[str], Any], option_age: Callable[[str], Optional[float]],
                 spot_age: Callable[[], Optional[float]], heartbeat: Callable[[], Dict[str, Any]],
                 blockers: Callable[[], List[str]], snapshot: Callable[[], Dict[str, Any]],
                 paper_results: Callable[[], Dict[str, Any]],
                 decision_age: Optional[Callable[[], Optional[float]]] = None,
                 refresh_decision: Optional[Callable[[], Any]] = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._send, self._option_age, self._spot_age = send, option_age, spot_age
        self._heartbeat, self._blockers, self._snapshot = heartbeat, blockers, snapshot
        self._results, self._decision_age, self._refresh = paper_results, decision_age, refresh_decision
        self._clock = clock
        self._last_check = 0.0
        self._streak: Dict[str, int] = {}

    # ── sending once ──────────────────────────────────────────────────────
    def _once(self, key: str, build: Callable[[], str]) -> bool:
        """Send once per key across workers. A failed send is tried again later."""
        store, key, now = safety_state.store(), "report:" + key, self._clock()
        with store.exclusive():
            mark = store.get(key) or {}
            if mark.get("sent") or now - mark.get("claimed", 0) < CLAIM_SECONDS:
                return False
            store.put(key, {"claimed": now})
        # No lock is held while asking for data or talking to Telegram.
        sent = False
        try:
            sent = self._send(build()) is True
        finally:
            store.put(key, {"sent": self._clock()} if sent else {"claimed": 0})
        return sent

    # ── data health ───────────────────────────────────────────────────────
    def health(self, day: str) -> Dict[str, Dict[str, Any]]:
        def read(source: Callable[[], Optional[float]]) -> Optional[float]:
            try:
                value = source()
                return None if value is None else float(value)
            except Exception:
                return None
        option, spot = read(lambda: self._option_age(day)), read(self._spot_age)
        try:
            beat = self._heartbeat() or {}
        except Exception:
            beat = {}
        return {"options": {"ok": option is not None and option <= MAX_OPTION_AGE, "detail": _age(option)},
                "spot": {"ok": spot is not None and spot <= MAX_SPOT_AGE, "detail": _age(spot)},
                "scanner": self._scanner(beat)}

    def _scanner(self, beat: Dict[str, Any]) -> Dict[str, Any]:
        """The scanner is another process, so only its heartbeat file can show it died."""
        age = beat.get("age_seconds")
        if not beat.get("available") or age is None:
            return {"ok": False, "detail": "the scanner is not reporting"}
        if beat.get("stopped") or age > MAX_HEARTBEAT_AGE:
            return {"ok": False, "detail": f"the scanner stopped reporting ({_age(age)})"}
        done = (beat.get("scan_completion_runtime") or {}).get("last_completed_at")
        try:
            finished = dt.datetime.fromisoformat(str(done).replace("Z", "+00:00"))
            if finished.tzinfo is None:
                finished = finished.replace(tzinfo=dt.timezone.utc)
            scan = max(0.0, self._clock() - finished.timestamp())
        except ValueError:
            return {"ok": False, "detail": "no completed scan yet"}
        return {"ok": scan <= MAX_SCAN_AGE, "detail": f"last scan {_age(scan)}"}

    def _watch(self, day: str, health: Dict[str, Dict[str, Any]]) -> None:
        store = safety_state.store()
        for name, now in health.items():
            key = f"outage:{day}:{name}"
            state = store.get(key) or {"down": False, "count": 0}
            if now["ok"] is not state["down"]:       # nothing changed
                self._streak[name] = 0
                continue
            self._streak[name] = self._streak.get(name, 0) + 1
            if self._streak[name] < CONFIRM_CHECKS:
                continue
            count = state["count"] + (not state["down"])
            if state["down"]:
                text = f"APEX: {NAMES[name]} are back ({now['detail']})." if name != "spot" \
                    else f"APEX: the SPX price is back ({now['detail']})."
            else:
                text = (f"APEX DATA PROBLEM: {NAMES[name]}: {now['detail']}. "
                        "Do not open a trade until APEX says it is back.")
            sent = self._once(f"{key}:{count}:{'back' if state['down'] else 'down'}", lambda: text)
            if sent:
                store.put(key, {"down": not state["down"], "count": count})
                self._streak[name] = 0

    def _report_set_aside(self) -> None:
        """Say so when a database was replaced by an empty one: its history is gone from view."""
        stamp = dt.datetime.fromtimestamp(self._clock(), dt.timezone.utc).strftime("%Y%m%d")
        folder = os.path.dirname(os.path.abspath(safety_state.store().path))
        for path in sorted(glob.glob(os.path.join(glob.escape(folder), f"*.corrupt-{stamp}*.bak"))):
            name = os.path.basename(path)
            self._once("set-aside:" + name, lambda: (
                f"APEX DATA PROBLEM: a damaged database was set aside and replaced with an empty one ({name}). "
                "Do not delete that file."))

    # ── reports ───────────────────────────────────────────────────────────
    def morning_text(self, day: str) -> str:
        health = self.health(day)
        try:
            blockers = list(self._blockers())
        except Exception as exc:
            blockers = [f"Order checks failed ({type(exc).__name__})."]
        switch = safety_state.kill_switch()
        ready = all(h["ok"] for h in health.values()) and not blockers and not switch.get("active")
        lines = [f"APEX morning check {day}: " + ("READY" if ready else "NOT READY")]
        lines += [f"{'OK' if h['ok'] else 'PROBLEM'} - {NAMES[n]}: {h['detail']}" for n, h in health.items()]
        lines.append("Kill switch: " + ("ON" if switch.get("active") else "off"))
        lines.append("Mode: " + ("PAPER, no real orders" if safety_state.paper_trading_enabled() else "paper trading is OFF"))
        lines += ["Entries blocked: " + b for b in blockers] or ["Nothing blocks an entry. A trade still needs an APEX decision."]
        return "\n".join(lines)

    def closing_text(self, day: str) -> str:
        snap, data = self._snapshot(), self._results()
        trades = [t for t in data.get("trades", []) if t["day"] == day][::-1]
        done = [t for t in trades if t["pnl"] is not None]
        lines = [f"APEX {'paper ' if safety_state.paper_trading_enabled() else ''}trading report {day}"]
        for t in trades:
            result = _money(t["pnl"]) if t["pnl"] is not None else t["status"]
            prices = f" {t['entry']:.2f} to {t['exit']:.2f}" if t.get("entry") and t.get("exit") else ""
            lines.append(f"{t['quantity']} x {t['contract']}{prices}: {result}")
        if done:
            lines.append(f"Result after fees: {_money(sum(t['pnl'] for t in done))} "
                         f"({len(done)} closed, fees ${sum(t['fees'] for t in done):,.2f})")
        elif not trades:
            lines.append("No trades today.")
        unfilled = [o for o in snap.get("orders", []) if o["kind"] in ("ENTRY", "STRATEGY")
                    and not o["filled_qty"] and o["status"] in ("CANCELED", "EXPIRED")]
        if unfilled:
            lines.append(f"Entries never filled: {len(unfilled)}")
        for trade in self._open(snap):
            stop = "" if trade["protection"] in ("STOP_WORKING", "EXIT_WORKING") else " with NO STOP"
            lines.append(f"STILL OPEN{stop}: {trade['label']}. Close it in Trade Command.")
        if snap.get("unresolved"):
            lines.append(f"Orders with an unknown result: {len(snap['unresolved'])}. Check Trade Command.")
        stuck = [t for t in trades if t["status"] == "UNRESOLVED"]
        if stuck:
            lines.append(f"Trades that ended without an exit: {len(stuck)}. They are not in the result.")
        return "\n".join(lines)

    @staticmethod
    def _open(snap: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [o for o in snap.get("orders", [])
                if o["kind"] in ("ENTRY", "STRATEGY") and o["filled_qty"] and not o["closed"]]

    # ── schedule ──────────────────────────────────────────────────────────
    def tick(self) -> None:
        now = dt.datetime.fromtimestamp(self._clock(), EASTERN)
        if not session_schedule(now)["trading_day"]:
            return
        day, minute = now.date().isoformat(), now.hour * 60 + now.minute
        if self._refresh and WARM_FROM <= minute < WATCH_UNTIL:
            age = self._decision_age() if self._decision_age else None
            if age is None or age >= DECISION_REFRESH_SECONDS:
                self._refresh()
        if not reports_enabled():
            return
        if MORNING_FROM <= minute < MORNING_UNTIL:
            self._once(f"morning:{day}", lambda: self.morning_text(day))
        if WATCH_FROM <= minute < WATCH_UNTIL and self._clock() - self._last_check >= CHECK_SECONDS:
            self._last_check = self._clock()
            self._watch(day, self.health(day))
            self._report_set_aside()
        if WATCH_UNTIL <= minute < REPORT_UNTIL:
            snap = self._snapshot()
            busy = self._open(snap) or snap.get("unresolved") or any(
                o["status"] == "WORKING" for o in snap.get("orders", []))
            if not busy or minute >= LATE_REPORT:
                self._once(f"closing:{day}", lambda: self.closing_text(day))


def reports_enabled() -> bool:
    return os.getenv("APEX_SESSION_REPORTS", "true").strip().lower() != "false"


_MONITOR: Optional[SessionMonitor] = None
_PID: Optional[int] = None
_LOCK = threading.Lock()


def configure(**kwargs: Any) -> SessionMonitor:
    global _MONITOR
    _MONITOR = SessionMonitor(**kwargs)
    return _MONITOR


def _run() -> None:
    while True:
        try:
            if _MONITOR is not None:
                _MONITOR.tick()
        except Exception as exc:
            print(f"session monitor error: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(TICK_SECONDS)


def ensure_monitor() -> bool:
    """Start the watcher once per web process."""
    global _PID
    with _LOCK:
        if _MONITOR is None or _PID == os.getpid():
            return False
        threading.Thread(target=_run, name="apex-session-monitor", daemon=True).start()
        _PID = os.getpid()
        return True
