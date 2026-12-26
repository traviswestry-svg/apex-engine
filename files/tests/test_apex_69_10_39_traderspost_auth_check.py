"""Read-only TradersPost auth probe, including regressions against order dispatch."""
import pytest

flask = pytest.importorskip('flask')


def app_for_routes(monkeypatch):
    from engine.execution import trade_routes
    app = flask.Flask(__name__)
    # Avoid network-capable chain providers during route registration.
    class FakeBus:
        def register(self, *args, **kwargs):
            pass
    monkeypatch.setattr(trade_routes, '_bus', lambda: FakeBus())
    trade_routes.register_trade_routes(app)
    return app


def test_auth_check_rejects_absent_weak_and_incorrect_tokens(monkeypatch):
    app = app_for_routes(monkeypatch)
    client = app.test_client()
    monkeypatch.delenv('APEX_TRADERSPOST_OPERATOR_TOKEN', raising=False)
    assert client.get('/api/paper/traderspost/auth-check').status_code == 403
    monkeypatch.setenv('APEX_TRADERSPOST_OPERATOR_TOKEN','short')
    assert client.get('/api/paper/traderspost/auth-check', headers={'X-APEX-Paper-Token':'short'}).status_code == 403
    monkeypatch.setenv('APEX_TRADERSPOST_OPERATOR_TOKEN','A'*32)
    response = client.get('/api/paper/traderspost/auth-check', headers={'X-APEX-Paper-Token':'wrong'})
    assert response.status_code == 403
    assert response.get_json() == {'ok':False, 'authorized':False}


def test_auth_check_valid_is_read_only_and_does_not_leak_token(monkeypatch):
    app = app_for_routes(monkeypatch)
    token = 'test_secret_operator_token_1234567890'
    monkeypatch.setenv('APEX_TRADERSPOST_OPERATOR_TOKEN',token)
    monkeypatch.setenv('APEX_TRADERSPOST_MODE','paper')
    monkeypatch.setenv('APEX_TRADERSPOST_SEND_ENABLED','true')
    from engine.execution import traderspost_paper
    def fail_dispatch(*args, **kwargs):
        raise AssertionError('auth-check must not dispatch trades')
    monkeypatch.setattr(traderspost_paper,'dispatch',fail_dispatch)
    response=app.test_client().get('/api/paper/traderspost/auth-check',headers={'X-APEX-Paper-Token':token})
    assert response.status_code == 200
    assert response.get_json() == {'ok':True,'authorized':True,'mode':'paper','send_enabled':True,'order_dispatch_enabled':False}
    assert token not in response.get_data(as_text=True)
    assert app.test_client().post('/api/paper/traderspost/auth-check',headers={'X-APEX-Paper-Token':token}).status_code == 405


def test_dispatch_still_rejects_incorrect_operator_token(monkeypatch):
    app=app_for_routes(monkeypatch)
    monkeypatch.setenv('APEX_TRADERSPOST_OPERATOR_TOKEN','B'*32)
    response=app.test_client().post('/api/paper/traderspost/dispatch',json={},headers={'X-APEX-Paper-Token':'bad'})
    assert response.status_code == 403

def test_quote_replay_endpoint_is_authenticated_bounded_and_nonexecuting(monkeypatch):
    app = app_for_routes(monkeypatch)
    token = "replay_test_token_1234567890123456789"
    monkeypatch.setenv("APEX_TRADERSPOST_OPERATOR_TOKEN", token)
    from engine.execution import traderspost_paper
    def fail_dispatch(*args, **kwargs):
        raise AssertionError("quote replay cannot dispatch")
    monkeypatch.setattr(traderspost_paper, "dispatch", fail_dispatch)
    client = app.test_client()
    route = "/api/paper/traderspost/quote-replay"
    assert client.post(route, json={}).status_code == 403
    headers = {"X-APEX-Paper-Token": token}
    assert client.post(route, json={}, headers=headers).status_code == 400
    osi = "SPXW261223C06500000"
    def quote(t, bid, ask):
        return {"osi": osi, "event_at": t, "received_at": t,
                "bid": bid, "ask": ask, "bid_size": 1, "ask_size": 1}
    data = {"contract_osi": osi, "signal_at": "2026-12-23T14:35:00Z",
            "quotes": [quote("2026-12-23T14:35:01Z", 4.9, 5),
                       quote("2026-12-23T14:35:10Z", 6, 6.1)],
            "stop": 4, "target": 6, "fee_per_side": 1,
            "daily_realized_pnl": 0, "reserved_exposure": 0,
            "trades_today": 0, "open_positions": 0}
    result = client.post(route, json=data, headers=headers)
    assert result.status_code == 200
    body = result.get_json()
    assert body["status"] == "SIMULATED_CLOSED"
    assert body["simulated_pnl"] == "98"
    assert body["realized_pnl"] is None
    assert body["broker_mutation"] is body["promotion_authority"] is body["execution_authority"] is False
    assert body["caller_supplied_evidence"] is True
    assert result.headers["Cache-Control"] == "no-store"
    assert token not in result.get_data(as_text=True)
    assert client.post(route, json=dict(data, quotes=[None]), headers=headers).status_code == 400
