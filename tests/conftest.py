"""Keep test runs away from the real execution safety file."""
import os
import tempfile

os.environ["APEX_EXECUTION_SAFETY_DB"] = os.path.join(tempfile.mkdtemp(prefix="apex-safety-"), "safety.db")
