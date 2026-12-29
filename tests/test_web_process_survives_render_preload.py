"""Render starts Gunicorn with --preload: APEX must not be copied while it is running."""
import json
import os
import pathlib
import re
import socket
import subprocess
import time
import urllib.request

import pytest

pytest.importorskip("gunicorn")
if not hasattr(os, "fork") or not os.path.isdir("/proc/self/fd"):
    pytest.skip("needs Linux", allow_module_level=True)
ROOT = pathlib.Path(__file__).resolve().parents[1]
TOKEN = "local-test-token-123456"


def get(port, path, timeout=25):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Authorization": f"Bearer {TOKEN}"})
    with opener.open(request, timeout=timeout) as reply:
        return json.loads(reply.read())


@pytest.mark.parametrize("arguments", ["--preload --access-logfile -", "--access-logfile -"])
def test_it_keeps_answering_and_the_parent_opens_nothing(tmp_path, arguments):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    env = {**os.environ, "GUNICORN_CMD_ARGS": arguments, "APEX_AUTH_TOKEN": TOKEN, "APEX_PERSISTENT_DISK_PATH": str(tmp_path),
           "DB_PATH": str(tmp_path / "t.db"), "APEX_EXECUTION_SAFETY_DB": str(tmp_path / "s.db"), "RUN_SCANNER_ON_IMPORT": "false",
           "APEX_SCANNER_MANAGED_EXTERNALLY": "true", "APEX_SESSION_REPORTS": "false"}
    log = tmp_path / "log.txt"
    with open(log, "w") as out:
        parent = subprocess.Popen(["gunicorn", "wsgi:app", "--bind", f"127.0.0.1:{port}", "--workers", "1", "--threads", "4",
                                   "--max-requests", "15"], cwd=ROOT, env=env, stdout=out, stderr=out)
    try:
        for _ in range(100):
            try:
                assert get(port, "/health")["ok"] is not None
                break
            except (OSError, AssertionError):
                assert parent.poll() is None, log.read_text()[-2000:]
                time.sleep(.3)
        answered = 0
        for _ in range(50):
            try:
                assert "decision" in get(port, "/api/trade/spx/order-safety")["data"]
                answered += 1
            except OSError as error:               # a reset while a worker is replaced, never a freeze
                assert "timed out" not in str(error)
        assert answered >= 40
        assert len(re.findall("Booting worker", log.read_text())) >= 3
        status = pathlib.Path(f"/proc/{parent.pid}/status").read_text()
        assert re.search(r"^Threads:\s+1$", status, re.M)
        files = [os.readlink(f"/proc/{parent.pid}/fd/{n}") for n in os.listdir(f"/proc/{parent.pid}/fd")]
        assert not [f for f in files if ".db" in f]
    finally:
        parent.terminate()
        try:
            parent.wait(15)
        except subprocess.TimeoutExpired:
            parent.kill()


def test_a_worker_that_cannot_load_stops_the_service_instead_of_hanging(tmp_path):
    (tmp_path / "wsgi_broken.py").write_text(
        "import sys, types\n"
        "class Broken(types.ModuleType):\n"
        "    def __getattr__(self, name): raise RuntimeError('cannot load')\n"
        "sys.modules['engine.web_application'] = Broken('engine.web_application')\n"
        "from wsgi import app\n")
    env = {**os.environ, "PYTHONPATH": f"{tmp_path}:{ROOT}", "GUNICORN_CMD_ARGS": "--preload"}
    done = subprocess.run(["gunicorn", "wsgi_broken:app", "--bind", "127.0.0.1:0"], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == 3 and "cannot load" in done.stderr
