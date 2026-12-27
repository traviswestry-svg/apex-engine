"""APEX 47.0.4 — automatic, explicit outcome grading."""
from __future__ import annotations
import json, os, math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from engine.evidence_pipeline import _connect, DEFAULT_DB, readiness
from engine.canonical_persistence import connection as canonical_connection
VERSION='69.10.14'; SCHEMA_VERSION='apex.outcome_grader.v3'; DEFAULT_HORIZON=int(os.getenv('APEX_GRADING_HORIZON_SECONDS','300'))
def _dt(v): return datetime.fromisoformat(str(v).replace('Z','+00:00'))
def _decision_time_gamma(row):
 try: snap=json.loads(row['snapshot_json'] or '{}') or {}
 except Exception: snap={}
 frozen=snap.get('gamma_evidence') if isinstance(snap.get('gamma_evidence'),dict) else {}
 sid=row['canonical_gamma_snapshot_id'] if 'canonical_gamma_snapshot_id' in row.keys() else None
 sid=sid or frozen.get('canonical_gamma_snapshot_id')
 if not sid:
  return {'linkage_status':'LEGACY_OR_UNKNOWN','canonical_gamma_snapshot_id':None,'freshness_state':'UNKNOWN','continuity_state':'UNKNOWN','provenance_class':'UNKNOWN','gamma_snapshot_age_seconds':None,'decision_time_frozen':True}
 return {
  'linkage_status': frozen.get('linkage_status') or 'LINKED',
  'canonical_gamma_snapshot_id': sid,
  'freshness_state': frozen.get('freshness_state') or 'UNKNOWN',
  'continuity_state': frozen.get('continuity_state') or 'UNKNOWN',
  'provenance_class': frozen.get('provenance_class') or (row['gamma_provenance_class'] if 'gamma_provenance_class' in row.keys() else None) or 'UNKNOWN',
  'gamma_snapshot_age_seconds': frozen.get('gamma_snapshot_age_seconds') if frozen.get('gamma_snapshot_age_seconds') is not None else (row['gamma_snapshot_age_seconds'] if 'gamma_snapshot_age_seconds' in row.keys() else None),
  'gamma_regime': frozen.get('gamma_regime'),'durability': frozen.get('durability'),
  'capacity_ratio': frozen.get('capacity_ratio'),'capacity_state': frozen.get('capacity_state'),
  'expected_move_points': frozen.get('expected_move_points'),
  'zero_dte_share': frozen.get('zero_dte_share'),'zero_one_dte_share': frozen.get('zero_one_dte_share'),
  'weekly_gamma_share': frozen.get('weekly_gamma_share'),'transition_state': frozen.get('transition_state'),
  'evidence_eligibility': frozen.get('evidence_eligibility') or {'state':'UNKNOWN'},
  'decision_time_frozen': True,'latest_gamma_lookup_performed': False,
 }
def run_grader(path: str|Path=DEFAULT_DB,horizon_seconds:int=DEFAULT_HORIZON,limit:int=500)->dict[str,Any]:
 now=datetime.now(timezone.utc); counts={'graded':0,'excluded':0,'not_matured':0,'errors':0}
 with _connect(path) as c:
  rows=c.execute("SELECT * FROM decisions WHERE status='PENDING' ORDER BY observed_at LIMIT ?",(limit,)).fetchall()
  for r in rows:
   did=r['decision_id']
   try:
    observed=_dt(r['observed_at']); age=(now-observed).total_seconds()
    reason=None
    if not int(r['learning_eligible']): reason='NON_ACTIONABLE'
    elif str(r['session']).upper() in {'CLOSED','MARKET_CLOSED','AFTER_HOURS'}: reason='MARKET_CLOSED'
    elif r['entry_price'] is None: reason='MISSING_ENTRY_PRICE'
    elif age < horizon_seconds: counts['not_matured']+=1; continue
    if reason:
     c.execute("INSERT OR IGNORE INTO grading_results(decision_id,graded_at,status,exclusion_reason,horizon_seconds,outcome_json) VALUES(?,?,?,?,?,?)",(did,now.isoformat(),'EXCLUDED',reason,horizon_seconds,json.dumps({'reason':reason,'gamma_evidence':_decision_time_gamma(r)}))); c.execute("UPDATE decisions SET status='EXCLUDED' WHERE decision_id=?",(did,)); counts['excluded']+=1; continue
    end=(observed.timestamp()+horizon_seconds)
    prices=c.execute("SELECT observed_at,price FROM price_samples WHERE ticker=? AND julianday(observed_at)>=julianday(?) AND julianday(observed_at)<=julianday(?) ORDER BY julianday(observed_at)",(r['ticker'],r['observed_at'],datetime.fromtimestamp(end,timezone.utc).isoformat())).fetchall()
    complete = False
    try:
     valid = [(_dt(x['observed_at']), x) for x in prices if math.isfinite(float(x['price'])) and float(x['price'])>0]
     if any(t.utcoffset() is None for t,_ in valid):
      raise ValueError("Ambiguous sample clock")
     valid.sort(key=lambda pair: pair[0])
     times = [t.timestamp() for t,_ in valid]
     complete = bool(len(set(times))==len(times)==len(prices) and len(times)>=3
                     and 0<=times[0]-observed.timestamp()<=30 and 0<=end-times[-1]<=15
                     and all(0<b-a<=90 for a,b in zip(times,times[1:])))
     if complete:
      prices = [row for _,row in valid]
    except (ValueError, TypeError, OverflowError): pass
    if not complete:
     if age < horizon_seconds + 120: counts['not_matured']+=1; continue
     c.execute("INSERT OR IGNORE INTO grading_results(decision_id,graded_at,status,exclusion_reason,horizon_seconds,outcome_json) VALUES(?,?,?,?,?,?)",(did,now.isoformat(),'EXCLUDED','INCOMPLETE_FORWARD_WINDOW',horizon_seconds,json.dumps({'reason':'INCOMPLETE_FORWARD_WINDOW','gamma_evidence':_decision_time_gamma(r)}))); c.execute("UPDATE decisions SET status='EXCLUDED' WHERE decision_id=?",(did,)); counts['excluded']+=1; continue
    entry=float(r['entry_price']); vals=[float(x['price']) for x in prices]; final_row=prices[-1]; final=float(final_row['price']); bullish=str(r['direction']).upper()=='BULLISH'; move=(final-entry)*(1 if bullish else -1); mfe=max(0,max((p-entry)*(1 if bullish else -1) for p in vals)); mae=min(0,min((p-entry)*(1 if bullish else -1) for p in vals)); won=move>0
    outcome={'won':won,'direction_correct':won,'entry_price':entry,'forward_price':final,'forward_observed_at':final_row['observed_at'],'directional_move':round(move,4),'mfe':round(mfe,4),'mae':round(mae,4),'horizon_seconds':horizon_seconds,'window_start_at':r['observed_at'],'window_end_at':datetime.fromtimestamp(end,timezone.utc).isoformat(),'price_sample_count':len(prices),'price_query_window_enforced':True,'gamma_evidence':_decision_time_gamma(r)}
    c.execute("INSERT OR IGNORE INTO grading_results(decision_id,graded_at,status,exclusion_reason,horizon_seconds,outcome_json) VALUES(?,?,?,?,?,?)",(did,now.isoformat(),'GRADED',None,horizon_seconds,json.dumps(outcome))); c.execute("UPDATE decisions SET status='GRADED' WHERE decision_id=?",(did,)); counts['graded']+=1
    # Directional outcome is diagnostic only; do not forward to adaptive trade learning.
   except Exception: counts['errors']+=1
 try:
  from engine.decision_outcome_attribution import grade_pending
  attribution=grade_pending(path,horizon_seconds=horizon_seconds,limit=limit,now=now)
 except Exception as exc:
  attribution={'graded':0,'errors':1,'status':'DEGRADED','error':type(exc).__name__}
 try:
  from engine.trigger_observatory import sync_canonical_outcomes
  trigger_linkage=sync_canonical_outcomes(evidence_path=str(path))
 except Exception as exc:
  trigger_linkage={'ok':False,'status':'DEGRADED','linked':0,'error':type(exc).__name__,'execution_authority':False}
 return {'ok':True,**counts,'processed':sum(counts.values()),'horizon_seconds':horizon_seconds,'readiness':readiness(path),'attribution':attribution,'trigger_outcome_linkage':trigger_linkage,'schema_version':SCHEMA_VERSION,'engine_version':VERSION,'execution_authority':False}
def horizon_integrity(path: str|Path=DEFAULT_DB)->dict[str,Any]:
 expected=300
 result={'ok':True,'schema_version':'apex.outcome_grader_horizon_integrity.v1','engine_version':VERSION,
         'configured_default_horizon_seconds':DEFAULT_HORIZON,'expected_canonical_horizon_seconds':expected,
         'configured_is_expected':DEFAULT_HORIZON==expected,'price_query_window_contract':'observed_at >= decision_observed_at AND observed_at <= decision_observed_at + horizon_seconds',
         'execution_authority':False,'production_effect':'OBSERVATIONAL_ONLY'}
 if not Path(path).exists(): return {**result,'status':'MISSING_EVIDENCE_DB','stored_grade_count':0}
 try:
  with canonical_connection(path, read_only=True, timeout=4) as c:
   rows=c.execute("SELECT g.decision_id,g.status,g.horizon_seconds,g.outcome_json,d.observed_at FROM grading_results g LEFT JOIN decisions d ON d.decision_id=g.decision_id").fetchall()
 except Exception as exc:
  return {**result,'status':'DEGRADED','error':f'{type(exc).__name__}: {exc}'}
 horizon_counts={}; stored_mismatch=0; outcome_mismatch=0; forward_ts_available=0; forward_ts_in_window=0; forward_ts_out_of_window=0; unreadable=0
 for r in rows:
  h=r['horizon_seconds']; key=str(h if h is not None else 'UNKNOWN'); horizon_counts[key]=horizon_counts.get(key,0)+1
  if h is not None and int(h)!=expected: stored_mismatch+=1
  try: out=json.loads(r['outcome_json'] or '{}') or {}
  except Exception: unreadable+=1; continue
  oh=out.get('horizon_seconds')
  if oh is not None and int(oh)!=int(h if h is not None else expected): outcome_mismatch+=1
  fwd=out.get('forward_observed_at')
  if fwd and r['observed_at'] and h is not None:
   forward_ts_available+=1
   try:
    start=_dt(r['observed_at']); finish=_dt(fwd); elapsed=(finish-start).total_seconds()
    if 0<=elapsed<=int(h): forward_ts_in_window+=1
    else: forward_ts_out_of_window+=1
   except Exception: unreadable+=1
 status='VERIFIED' if DEFAULT_HORIZON==expected and stored_mismatch==0 and outcome_mismatch==0 and forward_ts_out_of_window==0 else 'DEGRADED'
 return {**result,'status':status,'stored_grade_count':len(rows),'stored_horizon_counts':horizon_counts,
         'stored_horizon_mismatch_count':stored_mismatch,'outcome_horizon_mismatch_count':outcome_mismatch,
         'forward_timestamp_available_count':forward_ts_available,'forward_timestamp_in_window_count':forward_ts_in_window,
         'forward_timestamp_out_of_window_count':forward_ts_out_of_window,'legacy_forward_timestamp_unavailable_count':max(0,len(rows)-forward_ts_available),
         'unreadable_outcome_count':unreadable,'historical_forward_timestamp_verification_complete':forward_ts_available==len(rows) if rows else True}

def summary(path: str|Path=DEFAULT_DB): return {'ok':True,'readiness':readiness(path),'default_horizon_seconds':DEFAULT_HORIZON,'horizon_integrity':horizon_integrity(path),'schema_version':SCHEMA_VERSION,'engine_version':VERSION}
