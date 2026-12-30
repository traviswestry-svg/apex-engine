"""Dedicated scanner process for APEX 24.2.1.

Runs beside Gunicorn in the same Render service so both processes share the
mounted /data volume while the web process remains free of import-time jobs.

APEX 65.7.3: HLCE remains scanner-owned. Lifecycle supervision and provider fallbacks
ensure the scanner cannot appear healthy while calibration ingestion is dead. The
provider no longer depends on
the web-only ``STATE['last_result']`` bus.  The provider prefers a valid local
canonical snapshot, then falls back to the durable morning/session level
context plus a lightweight live SPX index snapshot.  This closes the
cross-process ingestion gap without enabling a duplicate full IOS composition.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo
import os
import signal
import threading
import time
from typing import Any, Dict, Mapping, Optional

os.environ["RUN_SCANNER_ON_IMPORT"] = "false"
# Mark this interpreter before app.py is imported. APEX 65.7.5 uses app.py as
# the unavoidable production bootstrap boundary; this marker prevents recursive
# scanner spawning when the dedicated scanner imports the legacy application.
os.environ["APEX_SCANNER_PROCESS"] = "true"

from engine.log_redaction import install_stream_redaction  # noqa: E402

install_stream_redaction()

from engine.database_restore_20261229 import restore_once as _restore_databases  # noqa: E402

_restore_databases()      # before anything opens a database

from engine.operational_runtime import write_scanner_heartbeat  # noqa: E402
from engine.runtime_memory_attribution import snapshot as _memory_snapshot, append_bounded as _memory_append  # noqa: E402
from engine.paired_runtime_diagnostics import new_cycle_id as _new_cycle_id, begin_stage as _begin_stage, end_stage as _end_stage  # noqa: E402
from engine.pre23_hardening import acquire_scanner_lease  # noqa: E402
from engine.silent_degradation_observability import record_degradation  # noqa: E402

# APEX 65.7.3: take the process lease *before* importing the large application.
# This prevents duplicate scanner/HLCE owners even if both start_render.sh and
# a direct-Gunicorn WSGI fallback are accidentally active during deployment.
_PROCESS_LEASE = acquire_scanner_lease()
_APEX_IMPORT_ERROR = None
if _PROCESS_LEASE.get("acquired"):
    try:
        write_scanner_heartbeat({
            "scanner_started": False,
            "phase": "IMPORTING_APP",
            "bootstrap_source": os.getenv("APEX_SCANNER_BOOTSTRAP_SOURCE", "start_render"),
            "scanner_lease": _PROCESS_LEASE,
        })
    except Exception:
        pass
    try:
        import app as apex_app  # noqa: E402
    except Exception as exc:  # make import-time scanner failures observable
        _APEX_IMPORT_ERROR = exc
        try:
            write_scanner_heartbeat({
                "scanner_started": False,
                "phase": "APP_IMPORT_FAILED",
                "bootstrap_source": os.getenv("APEX_SCANNER_BOOTSTRAP_SOURCE", "start_render"),
                "startup_error": f"{type(exc).__name__}: {exc}",
            })
        finally:
            raise
else:
    apex_app = None  # type: ignore[assignment]

from engine.historical_level_calibration import (  # noqa: E402
    extract_context as hlce_extract_context,
    get_service as get_hlce_service,
)
from engine.canonical_session_context import latest as latest_canonical_context, active_levels as canonical_active_levels  # noqa: E402
from engine.live_active_level_publisher import LiveActiveLevelPublisher  # noqa: E402
from engine.historical_evidence_lifecycle import (  # noqa: E402
    sample_price as evidence_sample_price,
    grade as evidence_grade,
    runtime_status as evidence_runtime_status,
)
from engine.flow_settlement_scheduler import FlowSettlementScheduler  # noqa: E402
from engine import flow_pl_store as _flow_pl_store  # noqa: E402
from engine import feature_store_db as _feature_store_db  # noqa: E402
from engine.tick_momentum_feed import poll_futures_trades as _poll_futures_trades  # noqa: E402
from engine.tick_momentum_store import TickMomentumStore as _TickMomentumStore  # noqa: E402

def _memory_checkpoint(stage: str) -> None:
    """Fail-open bounded stage attribution; never changes scanner execution."""
    if os.getenv("APEX_MEMORY_STAGE_ENABLED", "true").lower() != "true":
        return
    try:
        _memory_append(
            os.getenv("APEX_MEMORY_STAGE_PATH", "/data/apex_runtime_memory_stages.jsonl"),
            _memory_snapshot(scanner_pid=os.getpid(), stage=stage),
        )
    except (OSError, ValueError) as exc:
        print(f"[APEX MEMORY] checkpoint unavailable ({stage}): {type(exc).__name__}", flush=True)


_RUNNING = True
_HLCE_PROVIDER_CACHE: Dict[str, Any] = {"at": 0.0, "snapshot": {}}
_HLCE_RUNTIME: Dict[str, Any] = {"provider_ok": False, "provider_error": None, "restart_count": 0, "last_tick": None}
_EVIDENCE_RUNTIME: Dict[str, Any] = {"last_grade_monotonic": 0.0, "last_price_result": None, "last_grade_result": None}
_FLOW_LEARNING_STORE_RUNTIME: Dict[str, Any] = {
    "flow_pl_store_ready": False, "feature_store_ready": False, "initialized": False,
}
_TICK_MOMENTUM_RUNTIME: Dict[str, Any] = {
    "status": "NOT_POLLED", "last_poll_monotonic": 0.0, "last_result": None,
}
_TICK_MOMENTUM_STORE = _TickMomentumStore()
_FLOW_SETTLEMENT_SCHEDULER = FlowSettlementScheduler(
    ticker=getattr(apex_app, "ASSISTANT_TICKER", "SPX") if apex_app is not None else "SPX"
)
_LIVE_LEVEL_PUBLISHER = LiveActiveLevelPublisher(
    apex_app,
    symbol=getattr(apex_app, "ASSISTANT_TICKER", "SPX"),
    interval_seconds=int(os.getenv("APEX_LIVE_LEVEL_PUBLISH_SECONDS", "60")),
) if apex_app is not None else None


def _stop(_signum, _frame):
    global _RUNNING
    _RUNNING = False


def _safe_positive(value: Any) -> Optional[float]:
    try:
        x = float(value)
        return x if x > 0 else None
    except (TypeError, ValueError):
        return None


# Recorded prices grade past decisions, so an old one must never be stored as "now".
MAX_SPX_PRICE_AGE_SECONDS = 60.0


def _live_spx_snapshot_price() -> Optional[float]:
    """The SPX price, or None when Polygon's newest one is over a minute old."""
    quote = apex_app._SPX_QUOTE.get() or {}
    price, age = _safe_positive(quote.get("price")), quote.get("age_seconds")
    if price is None or age is None:
        _HLCE_RUNTIME["provider_error"] = "LIVE_SPX_UNAVAILABLE"
        return None
    if age > MAX_SPX_PRICE_AGE_SECONDS:
        _HLCE_RUNTIME["provider_error"] = f"SPX_PRICE_STALE_{age:.0f}S"
        return None
    return price


def _canonical_level_snapshot(spot: float) -> Dict[str, Any]:
    target_session = dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    ctx = latest_canonical_context(apex_app.ASSISTANT_TICKER, target_session_date=target_session) or {}
    registry_rows = canonical_active_levels(apex_app.ASSISTANT_TICKER, target_session_date=target_session)
    levels = []
    for row in registry_rows:
        levels.append({
            "canonical_level_id": row.get("canonical_level_id"),
            "kind": row.get("kind"),
            "price": row.get("price"),
            "source": row.get("source"),
            "instrument": row.get("instrument"),
            "normalized": bool(row.get("normalized")),
            "revision": row.get("revision"),
            "observed_at": row.get("observed_at"),
            "active": True,
        })
    if not levels:
        levels = ctx.get("levels") if isinstance(ctx.get("levels"), list) else []
    snapshot: Dict[str, Any] = {
        "ticker": apex_app.ASSISTANT_TICKER,
        "symbol": apex_app.ASSISTANT_TICKER,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "spot": spot,
        "market_state": {"price": spot},
        "canonical_levels": levels,
        "hlce_source": "scanner_durable_context_plus_live_spot",
        "canonical_context_target_session": ctx.get("target_session_date") or target_session,
        "canonical_context_generated_at": ctx.get("generated_at"),
        "active_level_registry_count": len(levels),
        "active_level_registry_source": "canonical_active_levels" if registry_rows else "canonical_session_context_fallback",
    }
    # Promote common level kinds into the legacy fields as well. This keeps all
    # existing HLCE extractors/backward-compatible consumers working unchanged.
    for row in levels:
        if not isinstance(row, Mapping):
            continue
        kind = str(row.get("kind") or "").strip().lower()
        price = _safe_positive(row.get("price"))
        if price is None:
            continue
        if kind in {"expected_move_high", "expected_move_upper", "em_high"}:
            snapshot["expected_move_high"] = price
        elif kind in {"expected_move_low", "expected_move_lower", "em_low"}:
            snapshot["expected_move_low"] = price
    return snapshot


def _hlce_snapshot_provider() -> Dict[str, Any]:
    """Provide HLCE a real scanner-process snapshot without web-memory coupling."""
    local = dict(apex_app.STATE.get("last_result") or {})
    try:
        composed_age = time.time() - float(local.get("composed_at_epoch") or 0.0)
        if composed_age <= MAX_SPX_PRICE_AGE_SECONDS and hlce_extract_context(local).spot is not None:
            local["hlce_source"] = "scanner_local_canonical_snapshot"
            return local
    except Exception as _collector_state_err:
        record_degradation(
            component="hlce_scanner_collector",
            operation="collector_state_update",
            exc=_collector_state_err,
            fallback="CONTINUE_WITH_PRIOR_COLLECTOR_STATE",
            decision_authority_suppressed=False,
            source="scanner_worker.py",
        )

    # Keep provider traffic bounded if the collector cadence is configured below
    # 15 seconds. A cached snapshot is still a real observation; HLCE's own price
    # sample interval and timestamps govern persistence.
    now = time.monotonic()
    cache_seconds = max(5.0, float(os.getenv("APEX_HLCE_SPOT_CACHE_SECONDS", "10")))
    cached = _HLCE_PROVIDER_CACHE.get("snapshot") or {}
    if cached and now - float(_HLCE_PROVIDER_CACHE.get("at") or 0.0) < cache_seconds:
        return dict(cached)

    spot = _live_spx_snapshot_price()
    if spot is None:
        _HLCE_RUNTIME["provider_ok"] = False
        return {}
    snapshot = _canonical_level_snapshot(spot)
    _HLCE_PROVIDER_CACHE.update({"at": now, "snapshot": dict(snapshot)})
    _HLCE_RUNTIME.update({"provider_ok": True, "provider_error": None})
    return snapshot


def _ensure_hlce_running() -> None:
    """Start/restart the scanner-owned collector and verify the provider once."""
    service = get_hlce_service()
    if service.collector_running():
        return
    result = service.start(_hlce_snapshot_provider) or {}
    if not service.collector_running():
        raise RuntimeError(f"HLCE collector failed to start: {result}")
    _HLCE_RUNTIME["restart_count"] = int(_HLCE_RUNTIME.get("restart_count") or 0) + 1

    # Run one synchronous evidence cycle at startup/recovery. This makes a
    # disconnected provider visible immediately instead of waiting for thread
    # cadence while still using the exact same Collector.observe path.
    snap = _hlce_snapshot_provider()
    if snap:
        tick = service.tick(snap)
        _HLCE_RUNTIME["last_tick"] = tick



def _ensure_flow_learning_stores() -> Dict[str, Any]:
    """Initialize scanner-owned observational learning stores explicitly.

    APEX 69.4.3 removes the prior dependency on Flask route registration to make
    module-local DB readiness true inside the dedicated scanner process.
    """
    try:
        if not _feature_store_db.is_ready():
            _feature_store_db.init_db()
        if not _flow_pl_store.is_ready():
            _flow_pl_store.init_db()
        _FLOW_LEARNING_STORE_RUNTIME.update({
            "feature_store_ready": bool(_feature_store_db.is_ready()),
            "flow_pl_store_ready": bool(_flow_pl_store.is_ready()),
            "initialized": True,
        })
    except Exception as exc:
        _FLOW_LEARNING_STORE_RUNTIME.update({
            "initialized": True, "error": f"{type(exc).__name__}: {exc}",
        })
    return dict(_FLOW_LEARNING_STORE_RUNTIME)

def _tick_momentum_rth_now() -> bool:
    now = dt.datetime.now(ZoneInfo("America/New_York"))
    minute = now.hour * 60 + now.minute
    return now.weekday() < 5 and 570 <= minute < 960


def _poll_production_tick_momentum() -> Dict[str, Any]:
    """Poll genuine ES futures trades on a bounded scanner-owned cadence.

    Aggregate futures bars remain ineligible. If the configured provider does
    not expose the individual-trades endpoint for the current entitlement, the
    failure is observable and the 69.5 state remains unchanged.
    """
    if apex_app is None:
        result = {"ok": False, "status": "APP_UNAVAILABLE"}
        _TICK_MOMENTUM_RUNTIME.update({"status": result["status"], "last_result": result})
        return result
    if not _tick_momentum_rth_now():
        result = {"ok": True, "status": "SCHEDULED_IDLE_OUTSIDE_RTH", "transactions_accepted": 0}
        _TICK_MOMENTUM_RUNTIME.update({"status": result["status"], "last_result": result})
        return result

    ticker = apex_app._resolve_polygon_futures_ticker("ES")
    massive_key = getattr(apex_app, "MASSIVE_API_KEY", "")
    polygon_key = getattr(apex_app, "POLYGON_API_KEY", "")
    result = _poll_futures_trades(
        getattr(apex_app, "safe_get_json_diagnostic", apex_app.safe_get_json),
        base_url=getattr(apex_app, "MASSIVE_BASE_URL", "https://api.polygon.io"),
        api_key=massive_key or polygon_key,
        credential_source="MASSIVE_API_KEY" if massive_key else ("POLYGON_API_KEY" if polygon_key else "NONE"),
        ticker=ticker,
        instrument="ES",
        store=_TICK_MOMENTUM_STORE,
    )
    _TICK_MOMENTUM_RUNTIME.update({
        "status": result.get("status"),
        "last_result": result,
        "last_poll_monotonic": time.monotonic(),
    })
    return result


def _slowest_loop(worst: Dict[str, Any], marks: list) -> Dict[str, Any]:
    """Remember the slowest pass since start and which step held it up."""
    total = marks[-1][1] - marks[0][1]
    if total <= worst.get("seconds", 0):
        return worst
    worst = {"seconds": round(total, 1), "at": dt.datetime.now(dt.timezone.utc).isoformat(),
             "steps": {name: round(end - before, 1) for (_, before), (name, end) in zip(marks, marks[1:])}}
    if total > 60:
<<<<<<< Updated upstream
        print(f"APEX scanner heartbeat was late: {worst['seconds']} s, steps {worst['steps']}", flush=True)
    return worst


=======
        print(f"APEX scanner bookkeeping was slow: {worst['seconds']} s, steps {worst['steps']}", flush=True)
    return worst


_BEAT_LOCK = threading.Lock()
_LAST_DETAILS: Dict[str, Any] = {}


def _write_details(details: Dict[str, Any]) -> None:
    """The full status, once per pass of the main loop."""
    with _BEAT_LOCK:
        _LAST_DETAILS.clear()
        _LAST_DETAILS.update(details, details_updated_at=dt.datetime.now(dt.timezone.utc).isoformat())
        write_scanner_heartbeat(dict(_LAST_DETAILS))


def _sample_price() -> None:
    snap = _hlce_snapshot_provider() or {}
    spot = _safe_positive(snap.get("spot") or (snap.get("market_state") or {}).get("price"))
    if spot is not None:
        _EVIDENCE_RUNTIME["last_price_result"] = evidence_sample_price(
            getattr(apex_app, "ASSISTANT_TICKER", "SPX"), spot)


def _beat() -> None:
    """Say the scanner is alive and record the price, however long the bookkeeping takes.

    Grading needs a price at least every two minutes. Whether scans still finish is
    judged from the last completed scan, which is refreshed here too.
    """
    try:
        _sample_price()
    except Exception as exc:
        record_degradation(
            component="historical_evidence_lifecycle", operation="sample_price", exc=exc,
            fallback="CONTINUE_SCANNER_WITHOUT_EVIDENCE_TICK",
            decision_authority_suppressed=False, source="scanner_worker.py")
    with _BEAT_LOCK:
        if _LAST_DETAILS:
            _LAST_DETAILS.update({
                "thread_alive": bool(apex_app.STATE.get("scanner_thread_alive", False)),
                "last_scan_at": apex_app.SCANNER_STATE.get("updated_at") or apex_app.STATE.get("updated_at"),
                "scan_completion_runtime": apex_app.scanner_completion_runtime_status(),
                "last_error": apex_app.STATE.get("last_error"),
            })
            write_scanner_heartbeat(dict(_LAST_DETAILS))


def _beat_forever() -> None:
    while _RUNNING:
        try:
            _beat()
        except Exception as exc:
            print(f"APEX scanner heartbeat failed: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(max(5, int(os.getenv("APEX_SCANNER_PROCESS_HEARTBEAT_SECONDS", "15"))))


>>>>>>> Stashed changes
def main() -> int:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    if not _PROCESS_LEASE.get("acquired"):
        # Another process is already the canonical scanner owner. Exiting here
        # is safe and avoids starting a second HLCE collector. Do not overwrite
        # the owner's heartbeat.
        print(
            f"APEX scanner standby: process lease unavailable ({_PROCESS_LEASE.get('reason')}); exiting duplicate worker.",
            flush=True,
        )
        return 0

    write_scanner_heartbeat({
        "scanner_started": False,
        "phase": "STARTING",
        "bootstrap_source": os.getenv("APEX_SCANNER_BOOTSTRAP_SOURCE", "start_render"),
        "scanner_lease": _PROCESS_LEASE,
    })
    _memory_checkpoint("SCANNER_BOOTSTRAP_BEFORE_START")
    _ensure_flow_learning_stores()
    apex_app.start_background_scanner()
    _memory_checkpoint("SCANNER_BOOTSTRAP_AFTER_START")
    try:
        _ensure_hlce_running()
        if _LIVE_LEVEL_PUBLISHER is not None:
            _LIVE_LEVEL_PUBLISHER.start()
    except Exception as exc:
        # Lifecycle failure is fatal for the dedicated scanner process.
        # start_render.sh supervises this process and will restart the service
        # instead of allowing a web-only zombie deployment.
        print(f"[HLCE] scanner-owned collector startup failed: {exc}", flush=True)
        return 2

<<<<<<< Updated upstream
=======
    _write_details({"scanner_started": bool(apex_app.SCANNER_STARTED), "phase": "RUNNING",
                    "bootstrap_source": os.getenv("APEX_SCANNER_BOOTSTRAP_SOURCE", "start_render"),
                    "scanner_lease": _PROCESS_LEASE})
    threading.Thread(target=_beat_forever, name="apex-scanner-beat", daemon=True).start()
>>>>>>> Stashed changes
    _slowest: Dict[str, Any] = {}
    while _RUNNING:
        _marks = [("start", time.monotonic())]
        _cycle_id = _new_cycle_id("heartbeat")
        _cycle_start = _begin_stage(_cycle_id, "HEARTBEAT_CYCLE")
        _memory_checkpoint("HEARTBEAT_CYCLE_START")
        try:
            _ensure_hlce_running()
        except Exception as exc:
            print(f"[HLCE] collector recovery failed: {exc}", flush=True)
            return 3

        _evidence_grade_start = _begin_stage(_cycle_id, "EVIDENCE_GRADE")
        # Grade matured rows on a bounded cadence. Prices are sampled by _beat.
        try:
            _grade_every = max(30, int(os.getenv("APEX_EVIDENCE_GRADER_SECONDS", "60")))
            _mono = time.monotonic()
            if _mono - float(_EVIDENCE_RUNTIME.get("last_grade_monotonic") or 0.0) >= _grade_every:
                _EVIDENCE_RUNTIME["last_grade_result"] = evidence_grade()
                _EVIDENCE_RUNTIME["last_grade_monotonic"] = _mono
        except Exception as exc:
            record_degradation(
                component="historical_evidence_lifecycle",
                operation="sample_and_grade", exc=exc,
                fallback="CONTINUE_SCANNER_WITHOUT_EVIDENCE_TICK",
                decision_authority_suppressed=False, source="scanner_worker.py",
            )

        _end_stage(_cycle_id, "EVIDENCE_GRADE", _evidence_grade_start)
        _marks.append(("evidence_grade", time.monotonic()))
        _memory_checkpoint("EVIDENCE_GRADE_COMPLETE")

        # APEX 69.0.2 — explicit scanner-owned settlement cadence. The first
        # loop performs an immediate recovery pass; later loops are bounded by
        # APEX_FLOW_SETTLEMENT_SECONDS. No label is fabricated when persisted
        # excursion evidence is absent.
        try:
            _FLOW_SETTLEMENT_SCHEDULER.run_if_due()
        except Exception as exc:
            record_degradation(
                component="flow_settlement_scheduler",
                operation="settle_pending_labels", exc=exc,
                fallback="CONTINUE_SCANNER_WITHOUT_FLOW_LABEL_SETTLEMENT",
                decision_authority_suppressed=False, source="scanner_worker.py",
            )

        _marks.append(("flow_settlement", time.monotonic()))
        _memory_checkpoint("SETTLEMENT_PASS_COMPLETE")

        _tick_feed_pass_start = _begin_stage(_cycle_id, "TICK_FEED_PASS")
        # APEX 69.5.2 — scanner-owned production ES transaction feed diagnostics. This uses
        # the individual futures trades endpoint only; aggregate bars are never
        # converted into tick evidence. The call is observational and fail-soft.
        try:
            _poll_production_tick_momentum()
        except Exception as exc:
            _TICK_MOMENTUM_RUNTIME.update({
                "status": "POLL_ERROR", "last_result": {"error": f"{type(exc).__name__}: {exc}"},
            })
            record_degradation(
                component="tick_momentum_transaction_feed",
                operation="poll_es_futures_trades", exc=exc,
                fallback="CONTINUE_SCANNER_WITHOUT_TICK_MOMENTUM_UPDATE",
                decision_authority_suppressed=False, source="scanner_worker.py",
            )

        _end_stage(_cycle_id, "TICK_FEED_PASS", _tick_feed_pass_start)
        _marks.append(("tick_feed", time.monotonic()))
        _memory_checkpoint("TICK_FEED_PASS_COMPLETE")
        service = get_hlce_service()
        db = service.status().get("database") or {}
        _marks.append(("level_status", time.monotonic()))
<<<<<<< Updated upstream
        _slowest = _slowest_loop(_slowest, _marks)
        write_scanner_heartbeat({
=======
        _details = {
>>>>>>> Stashed changes
            "scanner_started": bool(apex_app.SCANNER_STARTED),
            "phase": "RUNNING",
            "bootstrap_source": os.getenv("APEX_SCANNER_BOOTSTRAP_SOURCE", "start_render"),
            "scanner_lease": _PROCESS_LEASE,
            "thread_alive": bool(apex_app.STATE.get("scanner_thread_alive", False)),
            "slowest_heartbeat_loop": _slowest,
            "last_scan_at": apex_app.SCANNER_STATE.get("updated_at") or apex_app.STATE.get("updated_at"),
            "scan_completion_runtime": apex_app.scanner_completion_runtime_status(),
            "last_error": apex_app.STATE.get("last_error"),
            "hlce_collector_running": bool(service.collector_running()),
            "hlce_provider_ok": bool(_HLCE_RUNTIME.get("provider_ok")),
            "hlce_provider_error": _HLCE_RUNTIME.get("provider_error"),
            "hlce_provider_source": (_HLCE_PROVIDER_CACHE.get("snapshot") or {}).get("hlce_source"),
            "hlce_db_path": str(service.path),
            "hlce_counts": db.get("counts") or {},
            "hlce_collector_stats": dict(service.collector.stats),
            "hlce_interaction_diagnostics": service.collector.interaction_diagnostics(),
            "hlce_last_event": service.collector.last_event,
            "hlce_last_database_write": service.collector.last_write_ts,
            "hlce_restart_count": int(_HLCE_RUNTIME.get("restart_count") or 0),
            "live_active_level_publisher": _LIVE_LEVEL_PUBLISHER.diagnostics() if _LIVE_LEVEL_PUBLISHER is not None else {"state": "UNAVAILABLE"},
            "historical_evidence_lifecycle": evidence_runtime_status(),
            "feature_label_settlement": _FLOW_SETTLEMENT_SCHEDULER.status(),
            "flow_learning_stores": dict(_FLOW_LEARNING_STORE_RUNTIME),
            "flow_learning_runtime": apex_app.flow_learning_runtime_status(),
            "flow_excursion_capture": _flow_pl_store.sample_excursion_health(),
            "tick_momentum_feed": dict(_TICK_MOMENTUM_RUNTIME),
        }
        _marks.append(("status_report", time.monotonic()))
        _slowest = _slowest_loop(_slowest, _marks)
        _write_details({**_details, "slowest_heartbeat_loop": _slowest})
        _memory_checkpoint("HEARTBEAT_CYCLE_COMPLETE")
        _end_stage(_cycle_id, "HEARTBEAT_CYCLE", _cycle_start)
        time.sleep(max(5, int(os.getenv("APEX_SCANNER_PROCESS_HEARTBEAT_SECONDS", "15"))))
    if _LIVE_LEVEL_PUBLISHER is not None:
        _LIVE_LEVEL_PUBLISHER.stop()
    get_hlce_service().stop()
    write_scanner_heartbeat({"scanner_started": False, "stopped": True, "hlce_collector_running": False})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
