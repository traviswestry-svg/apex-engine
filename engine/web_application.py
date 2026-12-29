"""Builds the APEX web app and starts its background work. Imported only by wsgi.py,
inside the process that serves requests."""
from engine.application_composition import create_app  # noqa: E402
from engine.scanner_process_supervisor import ensure_scanner_process

from engine.execution.order_manager import ensure_worker as _ensure_order_worker  # noqa: E402
from engine.execution.session_monitor import ensure_monitor as _ensure_session_monitor  # noqa: E402

app = create_app()


def _ensure_scanner_after_worker_init() -> None:
    """Idempotently ensure the scanner exists in the *serving* worker process."""
    try:
        app.config["APEX_SCANNER_SUPERVISOR"] = ensure_scanner_process(source="wsgi_lifecycle")
    except Exception as exc:  # fail web-open, but surface diagnostics
        app.config["APEX_SCANNER_SUPERVISOR_ERROR"] = f"{type(exc).__name__}: {exc}"


# Fast path for normal non-preloaded Gunicorn workers.
_ensure_scanner_after_worker_init()
# Follows sent orders and keeps stops in place. Idle unless ETRADE_ENABLE_TRADING is true.
_ensure_order_worker()
# Keeps the decision fresh and sends the Telegram session reports.
_ensure_session_monitor()

# Guaranteed serving-worker path.  If Gunicorn imported WSGI in a master/preload
# phase, this hook runs after fork on the first request and starts the watchdog
# in the actual worker.  Calls are cheap/idempotent after the scanner exists.
@app.before_request
def _apex_6574_scanner_lifecycle_guard():
    _ensure_scanner_after_worker_init()
    _ensure_order_worker()
    _ensure_session_monitor()
