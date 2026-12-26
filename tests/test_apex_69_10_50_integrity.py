"""No network, credentials, broker or app startup required."""
import datetime as dt
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch, Mock
from decimal import Decimal
from types import SimpleNamespace
from engine.execution.safety_policy_691050 import SafetyPolicy, exit_due
from engine.execution.canonical_execution import CanonicalExecutionBoundary
from engine.execution.point_in_time_replay_691050 import replay
from engine.tv_webhook_guard import classify, event_key, WebhookEventStore, WebhookStoreUnavailable
from engine.point_in_time_691050 import completed_index_bars, forward_minute_window, label_available
from engine.options.options_data_bus import normalize_contract
from engine.quantdata_confirmation_risk_policy import evaluate
from engine.quantdata_runtime_context import build_runtime_context
from engine.flow_confirmation import FlowConfirmationTracker, market_snapshot
from engine.dual_horizon_forecast_integrity import opening_range_evidence
from engine.execution.traderspost_paper import grade
import signal_evaluator as se
from engine import feature_store_db as fs
from engine.feature_store import LeakageError
import json
from concurrent.futures import ThreadPoolExecutor
UTC = dt.timezone.utc
START = dt.datetime(2026,12,23,14,35,tzinfo=UTC)
OSI = "SPXW261223C06500000"
def stamp(t): return t.isoformat()
def bar(t, o=6500, h=6504, l=6499, c=6501):
    return {"t":int(t.timestamp()*1000),"o":o,"h":h,"l":l,"c":c}
def payload(**overrides):
    data={"source":"TRADINGVIEW_PINE","strategy_id":"SPX_EXECUTION_TRIGGER_V3","ticker":"SPX",
          "timeframe":"5","action":"ENTER_CALL","side":"CALL","price":6500,
          "bar_time":stamp(START-dt.timedelta(minutes=5))}
    return dict(data,**overrides)
def classify_at(p, now=START): return classify(p,now=now,max_bar_age_seconds=90)

class SafetyTests(unittest.TestCase):
    def test_remaining_budget(self):
        with patch.dict(os.environ,{},clear=True):
            p=SafetyPolicy.from_env()
            self.assertEqual(p.max_trade_debit,Decimal(1500))
            self.assertEqual(p.budget(proposed=200,daily_realized_pnl=-800,reserved_exposure=0,trades_today=1,open_positions=0),())
            self.assertIn("REMAINING_DAILY_RISK_EXCEEDED",p.budget(proposed=201,daily_realized_pnl=-800,reserved_exposure=0,trades_today=1,open_positions=0))
            self.assertIn("REMAINING_DAILY_RISK_EXCEEDED",p.budget(proposed=201,daily_realized_pnl=-500,reserved_exposure=300,trades_today=1,open_positions=0))
            self.assertIn("OPEN_POSITION_LIMIT",p.budget(proposed=100,daily_realized_pnl=0,reserved_exposure=100,trades_today=1,open_positions=1))
            self.assertIn("UNVERIFIED_RISK_INPUT",p.budget(proposed=float("nan"),daily_realized_pnl=0,reserved_exposure=0,trades_today=0,open_positions=0))
    def test_invalid_policy(self):
        for key,val in [("TRADE_MAX_DAILY_LOSS","1001"),("TRADE_MAX_TRADES_PER_DAY","3.5"),("TRADE_COOLDOWN_SEC","60"),("TRADE_MAX_HOLD_SEC","0")]:
            with patch.dict(os.environ,{key:val},clear=True):
                with self.assertRaises(ValueError): SafetyPolicy.from_env()
    def test_open_and_change_lock_even_if_env_armed(self):
        with patch.dict(os.environ,{"ETRADE_ENABLE_TRADING":"true","APEX_LIVE_ORDER_ROUTING_ENABLED":"true"}):
            b=CanonicalExecutionBoundary(safety=Mock(side_effect=AssertionError("must not reach ledger")))
            send=Mock(side_effect=AssertionError("must not transmit"))
            self.assertEqual(b._open_risk(adapter=SimpleNamespace(mode="live"),kind="test",intent=None,legs=[],send=send).outcome,"NOT_SENT")
            self.assertEqual(b.execute_change(adapter=SimpleNamespace(mode="live"),preview_id="x",order_id="x",change_intent=None,risk_context={}).outcome,"NOT_SENT")
            send.assert_not_called()
    def test_watchdog_clock_and_hold(self):
        self.assertIsNone(exit_due(START,START+dt.timedelta(seconds=299)))
        self.assertEqual(exit_due(START,START+dt.timedelta(seconds=300)),"MAX_HOLD_DUE")
        self.assertEqual(exit_due(None,START),"FILL_TIME_UNVERIFIED")

class WebhookTests(unittest.TestCase):
    def test_valid_entry_and_alias_dedup(self):
        p=payload(); a=classify_at(p); self.assertEqual(a.kind,"ENTRY")
        self.assertEqual(event_key(p,a),event_key(payload(ticker="I:SPX"),classify_at(payload(ticker="I:SPX"))))
    def test_reject_bad_schema_clock_and_session(self):
        for p in [payload(action=""),payload(bar_time=None),payload(bar_time="2026-12-23 09:30:00"),
                  payload(timeframe="1"),payload(ticker="ES"),payload(strategy_id="unknown"),payload(price=True),
                  payload(bar_time=stamp(START)),payload(bar_close_time=stamp(START+dt.timedelta(minutes=5)))]:
            self.assertEqual(classify_at(p).kind,"REJECT",p)
        self.assertEqual(classify_at(payload(),START+dt.timedelta(seconds=91)).reason,"STALE_BAR")
        for day in [dt.datetime(2026,12,25,14,35,tzinfo=UTC),dt.datetime(2026,12,26,14,35,tzinfo=UTC),dt.datetime(2026,12,23,16,30,tzinfo=UTC)]:
            self.assertEqual(classify_at(payload(bar_time=stamp(day-dt.timedelta(minutes=5))),day).reason,"ENTRY_WINDOW_CLOSED")
    def test_management_never_entry(self):
        self.assertEqual(classify_at(payload(action="EXIT")).kind,"MANAGEMENT")
    def test_persist_claim_no_timeout_reclaim_no_retry_after_failure(self):
        with tempfile.TemporaryDirectory() as d:
            factory=lambda: sqlite3.connect(os.path.join(d,"events.db"))
            a=WebhookEventStore(factory); p=payload(); item=classify_at(p); key=event_key(p,item)
            self.assertTrue(a.claim(key,item,ticker="SPX",now=START))
            b=WebhookEventStore(factory)
            self.assertFalse(b.claim(key,item,ticker="SPX",now=START+dt.timedelta(minutes=10)))
            a.release(key)
            self.assertFalse(b.claim(key,item,ticker="SPX",now=START+dt.timedelta(minutes=20)))
            with factory() as c: self.assertEqual(c.execute("SELECT status FROM tv_webhook_events").fetchone()[0],"FAILED_UNCERTAIN")
    def test_concurrent_claim_and_status(self):
        with tempfile.TemporaryDirectory() as d:
            factory=lambda: sqlite3.connect(os.path.join(d,"events.db"),timeout=10)
            p=payload(); item=classify_at(p); key=event_key(p,item)
            def claim(_): return WebhookEventStore(factory).claim(key,item,ticker="SPX",now=START)
            with ThreadPoolExecutor(max_workers=6) as pool:
                self.assertEqual(sum(pool.map(claim,range(12))),1)
            db=WebhookEventStore(factory)
            self.assertEqual(db.status(key),"PROCESSING")
            db.finish(key)
            self.assertEqual(db.status(key),"DONE")
    def test_dst_summer_and_winter(self):
        summer=dt.datetime(2026,7,7,13,35,tzinfo=UTC)
        self.assertEqual(classify_at(payload(bar_time=stamp(summer-dt.timedelta(minutes=5))),summer).kind,"ENTRY")
        self.assertEqual(classify_at(payload(),START).kind,"ENTRY")
    def test_storage_outage_fails_closed(self):
        db=WebhookEventStore(Mock(side_effect=OSError("disk unavailable")))
        with self.assertRaises(WebhookStoreUnavailable): db.claim("x",classify_at(payload()),ticker="SPX",now=START)

class PointInTimeTests(unittest.TestCase):
    def test_bar_warmup_stale_and_incomplete(self):
        old=bar(START-dt.timedelta(days=1,minutes=5))
        good=bar(START-dt.timedelta(minutes=5))
        live=bar(START)
        self.assertEqual(completed_index_bars([old],START,multiplier=5),[])
        self.assertEqual(completed_index_bars([old,good,live],START,multiplier=5),[old,good])
        self.assertEqual(completed_index_bars([good],START+dt.timedelta(seconds=91),multiplier=5),[])
        self.assertEqual(completed_index_bars([good,bar(START+dt.timedelta(minutes=5))],START+dt.timedelta(minutes=10),multiplier=5),[])
    def test_window_complete_no_boundary_bar(self):
        start=START+dt.timedelta(seconds=1); aligned=START+dt.timedelta(minutes=1)
        bars=[bar(aligned+dt.timedelta(minutes=i)) for i in range(6)]
        now=aligned+dt.timedelta(minutes=5)
        self.assertEqual(forward_minute_window(bars,start,now),bars[:5])
        self.assertFalse(forward_minute_window(bars[:2]+bars[3:],start,now))
        self.assertFalse(forward_minute_window(bars,start,now-dt.timedelta(seconds=1)))
        self.assertFalse(forward_minute_window(bars+[bar(aligned,c=6502)],start,now))
    def test_quote_age_only_missing_future_and_explicit(self):
        raw={"strike":6500,"side":"CALL","expiration":"2026-12-23","osi_key":OSI,"bid":5,"ask":5.2,"quote_age_seconds":0}
        self.assertIsNone(normalize_contract(raw,now=START).quote_age_seconds)
        self.assertEqual(normalize_contract(dict(raw,quote_timestamp=stamp(START+dt.timedelta(seconds=3))),now=START).quote_age_seconds,-3)
        self.assertEqual(normalize_contract(dict(raw,quote_timestamp=stamp(START-dt.timedelta(seconds=10))),now=START).quote_age_seconds,10)
    def test_label_purge_revision_and_naive(self):
        d=START-dt.timedelta(days=2); settle=d+dt.timedelta(minutes=5); write=settle+dt.timedelta(seconds=1)
        self.assertTrue(label_available(d,settle,write,write,START))
        self.assertFalse(label_available(d,settle,write,START+dt.timedelta(seconds=1),START))
        self.assertFalse(label_available(d,START+dt.timedelta(seconds=1),write,write,START))
        self.assertFalse(label_available(d.replace(tzinfo=None),settle,write,write,START))
    def test_sqlite_purge_excludes_future_revision(self):
        with tempfile.TemporaryDirectory() as d, patch.object(fs,"_DB_PATH",os.path.join(d,"feature.db")),patch.object(fs,"_DB_READY",False):
            self.assertTrue(fs.init_db())
            dtime=START-dt.timedelta(days=2)
            settled=dtime+dt.timedelta(minutes=5)
            for sid, updated in [("safe",settled),("future",START)]:
                with fs._conn() as c:
                    c.execute("INSERT INTO flow_features(sample_id,session_date,ticker,decision_time,features_json,availability_json,written_at) VALUES(?,?,?,?,?,?,?)",
                              (sid,"2026-12-21","SPX",stamp(dtime),"{}","{}",stamp(dtime)))
                    c.execute("INSERT INTO flow_labels(sample_id,session_date,decision_time,settled_at,labels_json,written_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                              (sid,"2026-12-21",stamp(dtime),stamp(settled),"{}",stamp(settled),stamp(updated)))
            result=fs.load_training_pairs(train_sessions=["2026-12-21"],eval_sessions=["2026-12-23"])
            self.assertEqual([r["sample_id"] for r in result["train"]],["safe"])
            with self.assertRaises(LeakageError):
                fs.load_training_pairs(train_sessions=["2026-12-23"],eval_sessions=["2026-12-21"])
            self.assertEqual([r["sample_id"] for r in fs.load_similarity_candidates(decision_time=stamp(START-dt.timedelta(seconds=1)))],["safe"])
    def test_sqlite_signal_grade_not_pnl_and_legacy_excluded(self):
        with tempfile.TemporaryDirectory() as d,patch.dict(os.environ,{"SIGNAL_EVAL_DB_PATH":os.path.join(d,"signals.db")}),patch.object(se,"_READY",False):
            sig={"received_at":stamp(START),"ticker":"SPX","signal":"CALL","price":6500,"event_key":"verified"}
            se.record_signal(sig)
            se.record_signal(dict(sig,received_at=stamp(START+dt.timedelta(seconds=1))))
            se.record_signal(dict(sig,event_key=None,received_at=stamp(START-dt.timedelta(seconds=1))))
            bars=[bar(START+dt.timedelta(minutes=i)) for i in range(5)]
            n=se.mark_due_signals(lambda *a: bars,now_utc=START+dt.timedelta(minutes=7))
            self.assertEqual(n,1)
            with se._conn() as c:
                rows=c.execute("SELECT outcome,outcome_pnl,event_key FROM pine_signals ORDER BY received_at").fetchall()
            self.assertEqual(len(rows),2)
            self.assertIsNone(rows[0]["outcome"])
            self.assertEqual(rows[1]["outcome"],"WIN")
            self.assertIsNone(rows[1]["outcome_pnl"])
            self.assertEqual(se.scorecard()["n"],1)
    def test_stop_first_label_and_no_realized_profit(self):
        self.assertEqual(se._classify_pathaware(6500,"CALL",[bar(START,h=6505,l=6495)])[0],"LOSS")
        self.assertEqual(se.sync_completed_to_learning()["synced"],0)
    def test_opening_range_requires_provenance_and_close(self):
        levels=[{"kind":"or5_high","price":6505},{"kind":"or5_low","price":6495}]
        self.assertNotEqual(opening_range_evidence(levels,now_et=START,target_session_date="2026-12-23")["windows"]["or5"]["state"],"OBSERVED")
        for level in levels: level.update(session_date="2026-12-23",observed_at=stamp(START))
        self.assertEqual(opening_range_evidence(levels,now_et=START,target_session_date="2026-12-23")["windows"]["or5"]["state"],"OBSERVED")
        self.assertNotEqual(opening_range_evidence(levels,now_et=START-dt.timedelta(seconds=1),target_session_date="2026-12-23")["windows"]["or5"]["state"],"OBSERVED")
    def test_runtime_no_forged_freshness_or_broker_ledger(self):
        c=build_runtime_context(last_result={"direction":"CALL","gamma":{"fresh":True,"call_wall":6510,"put_wall":6490},"volatility":"LOW"},
                                assistant_state={"last_signal":{"daily_realized_pnl":0,"trades_today":0,"proposed_risk":100}},now=START)
        self.assertIsNone(c["input_diagnostics"]["gamma"]["age_seconds"])
        self.assertFalse(c["risk_session"]["broker_verified"])
        r=evaluate(c,now=START)
        self.assertFalse(r["all_required_gates_passed"])
        self.assertFalse(r["execution_authority"])

class FlowTests(unittest.TestCase):
    def test_campaign_growth_and_replay(self):
        tracker=FlowConfirmationTracker()
        def ev(t): return {"execution_aggression":"BUY","observable_facts":{"event_at":stamp(t),"delta":.5,"contracts":1}}
        def cluster(cid,ids): return {"cluster_id":cid,"ticker":"SPX","option_type":"CALL","expiration":"2026-12-23","directional_interpretation":"BULLISH","member_event_ids":ids,"confidence":.5}
        def snap(t,px): return {"observed_at":stamp(t),"spx_price":px,"es_price":px+20,"liquidity_score":80}
        a={"a":ev(START-dt.timedelta(seconds=2))}
        first=tracker.observe([cluster("a",["a"])],a,snap(START,6500))[0]
        second=tracker.observe([cluster("abc",["a","b","c"])],dict(a,b=ev(START+dt.timedelta(seconds=31)),c=ev(START+dt.timedelta(seconds=61))),snap(START+dt.timedelta(seconds=120),6503))[0]
        self.assertEqual(first["campaign_id"],second["campaign_id"])
        self.assertTrue(second["post_cluster_confirmation"]["confirmation"]["flow_persistence_2m"])
        same=tracker.observe([cluster("abc",["a","b","c"])],dict(a,b=ev(START+dt.timedelta(seconds=31)),c=ev(START+dt.timedelta(seconds=61))),snap(START+dt.timedelta(seconds=120),6503))[0]
        self.assertEqual(same["post_cluster_confirmation"]["signed_delta_2m"],150)
    def test_undated_snapshot_cannot_confirm(self):
        self.assertIsNone(market_snapshot({"market_state":{"price":6500,"es_price":6520}})["observed_at"])

class ReplayTests(unittest.TestCase):
    def q(self,t,bid,ask,osi=OSI):
        return {"osi":osi,"event_at":stamp(t),"received_at":stamp(t),"bid":bid,"ask":ask,"bid_size":1,"ask_size":1}
    def args(self,quotes):
        return dict(contract_osi=OSI,signal_at=START,quotes=quotes,stop=4,target=6,fee_per_side=1,
                    daily_realized_pnl=0,reserved_exposure=0,trades_today=0,open_positions=0)
    def test_bid_ask_fees_and_contract(self):
        quotes=[self.q(START+dt.timedelta(seconds=1),4.9,5),self.q(START+dt.timedelta(seconds=10),7,7.1,"SPXW261223P06500000"),
                self.q(START+dt.timedelta(seconds=10),5,5.1),
                self.q(START+dt.timedelta(seconds=20),6,6.1)]
        with patch.dict(os.environ,{},clear=True):
            r=replay(**self.args(quotes))
        self.assertEqual(r["status"],"SIMULATED_CLOSED")
        self.assertEqual(r["simulated_pnl"],"98")
        self.assertIsNone(r["realized_pnl"])
    def test_stop_and_late_exit(self):
        entry=self.q(START+dt.timedelta(seconds=1),4.9,5)
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual(replay(**self.args([entry,self.q(START+dt.timedelta(seconds=10),3.5,3.6)]))["simulated_pnl"],"-152.0")
            self.assertEqual(replay(**self.args([entry,self.q(START+dt.timedelta(seconds=307),5,5.1)]))["status"],"EXIT_LIQUIDITY_UNVERIFIED")
    def test_quote_path_gap_is_not_a_win(self):
        with patch.dict(os.environ,{},clear=True):
            q=[self.q(START+dt.timedelta(seconds=1),4.9,5),self.q(START+dt.timedelta(seconds=30),6,6.1)]
            self.assertEqual(replay(**self.args(q))["status"],"QUOTE_PATH_GAP_OR_OUT_OF_ORDER")
    def test_missing_exit_and_legacy_pnl(self):
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual(replay(**self.args([self.q(START+dt.timedelta(seconds=1),4.9,5)]))["status"],"EXIT_LIQUIDITY_UNVERIFIED")
        self.assertIsNone(grade("legacy")["estimated_net_pnl"])

if __name__=="__main__": unittest.main()
