import json
from flask import Flask
from engine.institutional_decision_engine import build_institutional_decision, VERSION
from engine.institutional_decision_engine import register_institutional_decision_engine_routes

def sample():
    """A strong morning in the field names the live engines really produce."""
    return {'ticker':'SPX','session':'MARKET_OPEN','data_fresh':True,'decision_state':'READY','risk':{'approved_side':'CALL'},
        'market_state':{'price':6000,'regime':'TREND','flow_bias':'BULLISH','call_wall':6020,'put_wall':5960,'zero_gamma':5995,'previous_day_high':6010,'previous_day_low':5975,'overnight_high':6005,'overnight_low':5985,'session_high':6004,'session_low':5990,'atr':22,'trend':'UP'},
        'institutional_intelligence':{'available':True,'institutional_bias':'BULLISH','ici_score':82},
        'auction_intelligence':{'available':True,'auction_state':{'state':'TREND_UP','confidence':85}},
        'liquidity_intelligence':{'ok':True,'institutional_intent':{'direction':'BULLISH','confidence':80}},
        'market_drivers':{'available':True,'market_bias':'BULLISH','driver_score':80},
        'execution_intelligence':{'available':True,'exec_probability':78},
        'dealer_positioning':{'available':True,'dealer_regime':'NEGATIVE_GAMMA','delta':{'bias':'BUYING','score':72}},
        'flow_intelligence_2':{'available':True,'flow_conviction':80,'flow_intent':'CALL_BUYING'},
        'recommendation_history':[{'outcome':'WIN','setup':'ORB','regime':'TREND','hour':'10'} for _ in range(35)]}

def test_fuses_existing_engines_and_is_read_only():
    out=build_institutional_decision(sample()); assert out['version']==VERSION; assert out['bias']=='BULLISH'; assert len(out['evidence'])==5; assert out['guardrails']['broker_mutation'] is False; assert out['guardrails']['human_confirmation_required']

def test_stale_data_fails_closed():
    x=sample(); x['data_fresh']=False; out=build_institutional_decision(x); assert not out['execution_eligible']; assert 'STALE_DATA' in out['blocking_reasons']

def test_empty_state_is_warm_up_not_a_decision():
    out=build_institutional_decision({}); assert out['decision']=='WARMING_UP'; assert not out['execution_eligible']

def test_conflict_is_explicit():
    x=sample(); x['dealer_positioning']['delta']={'bias':'SELLING','score':80}
    out=build_institutional_decision(x); assert 'dealer' in out['canonical_decision']['consensus']['contradicting_engines']; assert isinstance(out['conflicting_sources'],list); assert 0<=out['confidence']<=100

def test_strategy_is_advisory_only():
    out=build_institutional_decision(sample()); assert out['strategy']['advisory_only']; assert out['strategy']['requires_option_chain_validation']

def test_no_secret_leak():
    x=sample(); x['POLYGON_API_KEY']='secret-123'; x['dealer_positioning']['consumer_secret']='secret-456'; raw=json.dumps(build_institutional_decision(x)); assert 'secret-123' not in raw and 'secret-456' not in raw

def test_routes_return_200():
    app=Flask(__name__); register_institutional_decision_engine_routes(app, sample); c=app.test_client()
    for path in ('/api/institutional-decision/status','/api/institutional-decision/diagnostics','/api/institutional-decision/scenarios','/api/institutional-decision/evidence','/api/institutional-decision/strategy'):
        assert c.get(path).status_code==200
