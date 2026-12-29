"""Stable production WSGI entry point for APEX 22.5+.

APEX 65.7.4 hardens scanner bootstrap for real Gunicorn lifecycles.  Import-time
startup is retained as a fast path, but every HTTP request also executes an
idempotent scanner-ensure hook.  This guarantees bootstrap even when Gunicorn
preload/fork semantics prevent an import-time watchdog thread from surviving.

The web process never runs the scanner loop or HLCE collector itself; it only
supervises a separate ``scanner_worker.py`` process.
"""
import os
import sys
import threading
import traceback

from engine.log_redaction import install_stream_redaction

install_stream_redaction()

from engine.database_restore_20261229 import restore_once as _restore_databases  # noqa: E402

_restore_databases()      # before anything opens a database



def _loading_in_gunicorn_parent() -> bool:
    """True when Gunicorn preloads this file in its parent process, before copying it.

    Render turns that on for every Python service (GUNICORN_CMD_ARGS=--preload ...).
    """
    frame, gunicorn = sys._getframe(), False
    while frame is not None:
        if frame.f_code.co_filename.replace("\\", "/").endswith("gunicorn/arbiter.py"):
            if frame.f_code.co_name == "spawn_worker":
                return False
            gunicorn = True
        frame = frame.f_back
    return gunicorn


class _LoadedAfterFork:
    """Loads APEX in each web worker instead of in the parent.

    A process copied while a background thread is inside SQLite is frozen for good at
    its next database call, and a database opened before the copy reports false errors
    after it. So the parent opens nothing and starts nothing.
    """

    def __init__(self) -> None:
        self._parent, self._app, self._ready = os.getpid(), None, threading.Event()
        os.register_at_fork(after_in_child=self._after_fork)

    def _after_fork(self) -> None:
        if self._app is None and os.getppid() == self._parent:
            self._ready = threading.Event()
            threading.Thread(target=self._load, name="apex-web-load", daemon=True).start()

    def _load(self) -> None:
        try:
            from engine.web_application import app as loaded
            self._app = loaded
            self._ready.set()
        except BaseException:
            traceback.print_exc()
            sys.stderr.flush()
            os._exit(3)         # Gunicorn's "worker failed to boot": the service restarts

    def __call__(self, environ, start_response):
        self._ready.wait()
        return self._app(environ, start_response)


if _loading_in_gunicorn_parent():
    app = _LoadedAfterFork()
else:
    from engine.web_application import app  # noqa: E402,F401
