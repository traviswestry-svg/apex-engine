"""Keep test runs away from the real execution safety file."""
import os
import tempfile

os.environ["APEX_EXECUTION_SAFETY_DB"] = os.path.join(tempfile.mkdtemp(prefix="apex-safety-"), "safety.db")

from engine.execution import session_monitor

session_monitor._PID = os.getpid()      # tests that import wsgi must not start the live watcher
