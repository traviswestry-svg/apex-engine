"""Regression tests for audit step 4: login page and credential leaks."""
import io

import pytest
import requests
from flask import Flask

from engine import auth
from engine.log_redaction import RedactingStream, redact

TOKEN = "t" * 24


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("APEX_AUTH_TOKEN", TOKEN)
    monkeypatch.setenv("APEX_AUTH_ENFORCE", "true")
    monkeypatch.setenv("APEX_COOKIE_SECURE", "false")
    auth._FAILED.clear()
    app = Flask("x")
    auth.install_auth(app)
    app.add_url_rule("/desk", "desk", lambda: "ok")
    yield app.test_client()
    auth._FAILED.clear()


@pytest.mark.parametrize("attack", ['"><script>alert(1)</script>', "/x\"onfocus=alert(1) x=\"", "//evil.example",
                                    "https://evil.example", "/a'><img src=x onerror=alert(1)>"])
@pytest.mark.parametrize("method", ["get", "post"])
def test_next_parameter_cannot_inject_or_redirect_offsite(client, attack, method):
    page = getattr(client, method)("/login", query_string={"next": attack}).get_data(as_text=True)
    form = page.split("<form", 1)[1].split(">", 1)[0]
    assert "<script>alert" not in page and "onerror" not in form.replace("%", "") or "<img" not in page
    assert form.count('"') == 4 and "evil.example" not in form


def test_login_still_returns_to_the_requested_page(client):
    assert client.get("/desk", headers={"Accept": "text/html"}).headers["Location"] == "/login?next=/desk"
    assert 'action="/login?next=/desk"' in client.get("/login?next=/desk").get_data(as_text=True)
    assert client.post("/login?next=/desk", data={"token": TOKEN}).headers["Location"] == "/desk"


@pytest.mark.parametrize("fixed", [{"CF-Connecting-IP": "203.0.113.9"}, {}])
def test_rotating_forwarded_for_no_longer_bypasses_lockout(client, fixed):
    codes = []
    for i in range(8):
        headers = {"X-Forwarded-For": f"10.0.0.{i}, 198.51.100.7", **fixed}
        codes.append(client.post("/login", data={"token": "bad"}, headers=headers).status_code)
    assert codes == [401] * 5 + [429] * 3


def test_one_locked_address_does_not_lock_another(client):
    for _ in range(6):
        client.post("/login", data={"token": "bad"}, headers={"CF-Connecting-IP": "203.0.113.1"})
    ok = client.post("/login", data={"token": TOKEN}, headers={"CF-Connecting-IP": "203.0.113.2"})
    assert ok.status_code == 302


def test_total_failures_are_capped(client):
    codes = [client.post("/login", data={"token": "bad"}, headers={"CF-Connecting-IP": f"203.0.{i}.1"}).status_code
             for i in range(52)]
    assert codes[49:] == [401, 429, 429]


def test_real_connection_errors_are_redacted():
    leaks = []
    for call in (lambda: requests.get("http://127.0.0.1:1/v2/aggs", params={"adjusted": "true", "apiKey": "POLYKEY123"}, timeout=1),
                 lambda: requests.post("http://127.0.0.1:1/bot123456:TELEGRAMTOKEN/sendMessage", json={}, timeout=1)):
        with pytest.raises(requests.RequestException) as caught:
            call()
        leaks.append((str(caught.value), redact(caught.value)))
    assert "POLYKEY123" in leaks[0][0] and "TELEGRAMTOKEN" in leaks[1][0]  # the leak is real
    assert "POLYKEY123" not in leaks[0][1] and "adjusted=true" in leaks[0][1]
    assert "TELEGRAMTOKEN" not in leaks[1][1] and "sendMessage" in leaks[1][1]


def test_configured_secret_values_are_masked_anywhere():
    env = {"ETRADE_OAUTH_TOKEN_SECRET": "abc/def+ghi=jkl", "APEX_CALIBRATION_DB": "/data/x.db", "FEATURE_KEY": "true"}
    assert redact("sent abc/def+ghi=jkl to /data/x.db true", env) == "sent ***REDACTED*** to /data/x.db true"


def test_stream_wrapper_masks_prints():
    target = io.StringIO()
    print("GET x?apiKey=POLYKEY123&a=1", file=RedactingStream(target), flush=True)
    assert target.getvalue() == "GET x?apiKey=***REDACTED***&a=1\n"


def test_production_entry_points_install_redaction_first():
    from pathlib import Path
    for name, later in (("wsgi.py", "from engine.web_application import app"), ("scanner_worker.py", "import app as apex_app")):
        source = Path(name).read_text(encoding="utf-8")
        assert source.index("install_stream_redaction()") < source.index(later)
