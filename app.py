from __future__ import annotations

import dataclasses
import datetime as dt
import os
import time
import threading
import sqlite3
import statistics
import json
import math
import hmac
import uuid
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo
from urllib.parse import urlparse

import requests
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from flask import Flask, jsonify, render_template, request, redirect, g, has_request_context
from engine.operational_runtime import storage_status, read_scanner_heartbeat
from engine.scanner_runtime_truth import resolve_scanner_runtime
from engine.runtime_memory_pressure import memory_pressure_status
from engine.runtime_memory_investigation import inspect as runtime_memory_investigation
from engine.container_memory_limit_event_investigation import observe as container_memory_limit_event_observe
from engine.web_process_allocation_retention_audit import observe as web_allocation_retention_observe
from engine import health_response_memory_attribution as health_memory_attribution
from engine.storage_retention import audit as apex_storage_retention_audit
from engine.institutional_intelligence_mesh import build_intelligence_mesh
from engine.canonical_persistence import connect as canonical_sqlite_connect
from engine import tv_webhook_guard as _tv_guard
from engine.gamma_freshness import GammaFreshness
from engine.execution import safety_state as _safety_state
from engine.log_redaction import redact as _redact
from engine.scanner_settlement_phase_memory_attribution import (
    inspect as scanner_settlement_phase_memory_inspect,
)

# APEX Trade Director Phase 6 — lazy trade learning/replay persistence
try:
    from engine.trade_director_learning import (
        new_trade_id as td6_new_trade_id, archive_trade as td6_archive_trade,
        record_outcome as td6_record_outcome, get_trade as td6_get_trade,
        trade_history as td6_trade_history, calibration_scorecard as td6_scorecard,
    )
    TRADE_DIRECTOR_PHASE6_AVAILABLE = True
except Exception as _td6_err:
    TRADE_DIRECTOR_PHASE6_AVAILABLE = False
    print(f"Trade Director Phase 6 unavailable: {_td6_err}", flush=True)

# APEX Trade Director Phase 7 — adaptive, user-specific management guidance
try:
    from engine.trade_director_adaptive import (
        build_adaptive_profile as td7_build_profile,
        adaptive_guidance as td7_adaptive_guidance,
    )
    TRADE_DIRECTOR_PHASE7_AVAILABLE = True
except Exception as _td7_err:
    TRADE_DIRECTOR_PHASE7_AVAILABLE = False
    print(f"Trade Director Phase 7 unavailable: {_td7_err}", flush=True)

# APEX Trade Director Phase 8 — stable, confirmation-gated management policy
try:
    from engine.trade_director_policy import build_management_policy as td8_build_policy
    TRADE_DIRECTOR_PHASE8_AVAILABLE = True
except Exception as _td8_err:
    TRADE_DIRECTOR_PHASE8_AVAILABLE = False
    print(f"Trade Director Phase 8 unavailable: {_td8_err}", flush=True)

# APEX Trade Director Phase 9 — execution readiness and risk guardrails
try:
    from engine.trade_director_execution_readiness import (
        build_execution_readiness as td9_build_execution_readiness,
    )
    TRADE_DIRECTOR_PHASE9_AVAILABLE = True
except Exception as _td9_err:
    TRADE_DIRECTOR_PHASE9_AVAILABLE = False
    print(f"Trade Director Phase 9 unavailable: {_td9_err}", flush=True)

# APEX Trade Director Phase 10 — confirmation-gated broker execution control
try:
    from engine.trade_director_execution_control import (
        build_control_status as td10_build_control_status,
        order_intent_from_readiness as td10_order_intent,
        create_order_record as td10_create_order_record,
        validate_confirmation as td10_validate_confirmation,
        reconcile_position as td10_reconcile_position,
        execution_mode as td10_execution_mode,
    )
    from engine.brokers.etrade_adapter import ETradeAdapter as TD10ETradeAdapter
    TRADE_DIRECTOR_PHASE10_AVAILABLE = True
except Exception as _td10_err:
    TRADE_DIRECTOR_PHASE10_AVAILABLE = False
    print(f"Trade Director Phase 10 unavailable: {_td10_err}", flush=True)

# APEX Trade Director Phase 11 — institutional portfolio and session intelligence
try:
    from engine.trade_director_session_intelligence import build_session_intelligence as td11_build_session_intelligence
    TRADE_DIRECTOR_PHASE11_AVAILABLE = True
except Exception as _td11_err:
    TRADE_DIRECTOR_PHASE11_AVAILABLE = False
    print(f"Trade Director Phase 11 unavailable: {_td11_err}", flush=True)

# APEX Trade Director Phase 12 — institutional intelligence and market memory
try:
    from engine.trade_director_market_memory import (
        build_market_snapshot as td12_build_snapshot,
        build_intelligence as td12_build_intelligence,
        archive_session as td12_archive_session,
        memory_sessions as td12_memory_sessions,
        record_missed_opportunity as td12_record_missed,
        missed_opportunities as td12_missed_opportunities,
    )
    TRADE_DIRECTOR_PHASE12_AVAILABLE = True
except Exception as _td12_err:
    TRADE_DIRECTOR_PHASE12_AVAILABLE = False
    print(f"Trade Director Phase 12 unavailable: {_td12_err}", flush=True)

# APEX Trade Director Phase 13 — cross-asset intelligence and lead-lag
try:
    from engine.trade_director_cross_asset import (
        build_cross_asset_snapshot as td13_build_snapshot,
        build_cross_asset_intelligence as td13_build_intelligence,
    )
    TRADE_DIRECTOR_PHASE13_AVAILABLE = True
except Exception as _td13_err:
    TRADE_DIRECTOR_PHASE13_AVAILABLE = False
    print(f"Trade Director Phase 13 unavailable: {_td13_err}", flush=True)

# APEX Trade Director Phase 14 — strategy orchestration and opportunity ranking
try:
    from engine.trade_director_strategy_orchestration import build_strategy_orchestration as td14_build_orchestration
    TRADE_DIRECTOR_PHASE14_AVAILABLE = True
except Exception as _td14_err:
    TRADE_DIRECTOR_PHASE14_AVAILABLE = False
    print(f"Trade Director Phase 14 unavailable: {_td14_err}", flush=True)

# APEX Trade Director Phase 15 — options intelligence and contract ranking
try:
    from engine.trade_director_options_intelligence import build_options_intelligence as td15_build_options_intelligence
    TRADE_DIRECTOR_PHASE15_AVAILABLE = True
except Exception as _td15_err:
    TRADE_DIRECTOR_PHASE15_AVAILABLE = False
    print(f"Trade Director Phase 15 unavailable: {_td15_err}", flush=True)

# APEX Trade Director Phase 16 — institutional execution desk
try:
    from engine.trade_director_execution_desk import (
        build_execution_plan as td16_build_execution_plan,
        assess_order_update as td16_assess_order_update,
    )
    TRADE_DIRECTOR_PHASE16_AVAILABLE = True
except Exception as _td16_err:
    TRADE_DIRECTOR_PHASE16_AVAILABLE = False
    print(f"Trade Director Phase 16 unavailable: {_td16_err}", flush=True)

# APEX Trade Director Phase 17 — multi-timeframe intelligence
try:
    from engine.trade_director_multi_timeframe import (
        build_multi_timeframe_intelligence as td17_build_multi_timeframe_intelligence,
    )
    TRADE_DIRECTOR_PHASE17_AVAILABLE = True
except Exception as _td17_err:
    TRADE_DIRECTOR_PHASE17_AVAILABLE = False
    print(f"Trade Director Phase 17 unavailable: {_td17_err}", flush=True)

# APEX 66.4.0 — canonical Trade Horizon Intelligence
try:
    from engine.trade_horizon_intelligence import build_trade_horizon_intelligence
    TRADE_HORIZON_INTELLIGENCE_AVAILABLE = True
except Exception as _thi_err:
    TRADE_HORIZON_INTELLIGENCE_AVAILABLE = False
    build_trade_horizon_intelligence = None
    print(f"Trade Horizon Intelligence unavailable: {_thi_err}", flush=True)

# APEX 66.5.0 — Breadth Exhaustion & Recovery Engine
try:
    from engine.breadth_regime import build_breadth_regime
    from engine.breadth_regime_routes import register_breadth_regime_routes
    BREADTH_REGIME_AVAILABLE = True
except Exception as _bre_err:
    BREADTH_REGIME_AVAILABLE = False
    build_breadth_regime = None
    register_breadth_regime_routes = None
    print(f"Breadth Regime Engine unavailable: {_bre_err}", flush=True)

# APEX 66.7.0 — Carry-Forward Levels Ladder (dashboard view of the brief's levels)
try:
    from engine.carry_forward_ladder import build_carry_forward_ladder
    from engine.carry_forward_ladder_routes import register_carry_forward_ladder_routes
    CARRY_FORWARD_LADDER_AVAILABLE = True
except Exception as _cfl_err:
    CARRY_FORWARD_LADDER_AVAILABLE = False
    build_carry_forward_ladder = None
    register_carry_forward_ladder_routes = None
    print(f"Carry-Forward Ladder unavailable: {_cfl_err}", flush=True)

# APEX 66.7.0 — Dynamic State surface (flow excitation · residual pressure · gamma path)
try:
    from engine.dynamic_state import build_dynamic_state
    from engine.dynamic_state_routes import register_dynamic_state_routes
    DYNAMIC_STATE_AVAILABLE = True
except Exception as _ds_err:
    DYNAMIC_STATE_AVAILABLE = False
    build_dynamic_state = None
    register_dynamic_state_routes = None
    print(f"Dynamic State surface unavailable: {_ds_err}", flush=True)

# APEX 68.6.0 — Decision Outcome Attribution & Abstention Effectiveness
try:
    from engine.decision_outcome_attribution_routes import register_decision_outcome_attribution_routes
    DECISION_OUTCOME_ATTRIBUTION_68_6_AVAILABLE = True
except Exception as _doa686_err:
    DECISION_OUTCOME_ATTRIBUTION_68_6_AVAILABLE = False
    register_decision_outcome_attribution_routes = None
    print(f"Decision Outcome Attribution 68.6 unavailable: {_doa686_err}", flush=True)

# APEX 69.10.30 — Canonical Abstention Causality & Opportunity Recovery Intelligence
try:
    from engine.abstention_causality_routes import register_abstention_causality_routes
    ABSTENTION_CAUSALITY_69_10_30_AVAILABLE = True
except Exception as _ac691030_err:
    ABSTENTION_CAUSALITY_69_10_30_AVAILABLE = False
    register_abstention_causality_routes = None
    print(f"Abstention Causality 69.10.30 unavailable: {_ac691030_err}", flush=True)

# APEX 69.10.31 — Counterfactual Cluster Discrimination Intelligence
try:
    from engine.counterfactual_cluster_discrimination_routes import register_counterfactual_cluster_discrimination_routes
    COUNTERFACTUAL_CLUSTER_DISCRIMINATION_69_10_31_AVAILABLE = True
except Exception as _ccd691031_err:
    COUNTERFACTUAL_CLUSTER_DISCRIMINATION_69_10_31_AVAILABLE = False
    register_counterfactual_cluster_discrimination_routes = None
    print(f"Counterfactual Cluster Discrimination 69.10.31 unavailable: {_ccd691031_err}", flush=True)

# APEX 69.10.33 — Open Discovery Counterfactual Discrimination & Shadow Eligibility
try:
    from engine.open_discovery_shadow_eligibility_routes import register_open_discovery_shadow_eligibility_routes
    OPEN_DISCOVERY_SHADOW_ELIGIBILITY_69_10_33_AVAILABLE = True
except Exception as _odse691033_err:
    OPEN_DISCOVERY_SHADOW_ELIGIBILITY_69_10_33_AVAILABLE = False
    register_open_discovery_shadow_eligibility_routes = None
    print(f"Open Discovery Shadow Eligibility 69.10.33 unavailable: {_odse691033_err}", flush=True)

# APEX 69.10.34 — Open Discovery Shadow Candidate Forward Validation & Structural Evidence Capture
try:
    from engine.open_discovery_forward_validation_routes import register_open_discovery_forward_validation_routes
    OPEN_DISCOVERY_FORWARD_VALIDATION_69_10_34_AVAILABLE = True
except Exception as _odfv691034_err:
    OPEN_DISCOVERY_FORWARD_VALIDATION_69_10_34_AVAILABLE = False
    register_open_discovery_forward_validation_routes = None
    print(f"Open Discovery Forward Validation 69.10.34 unavailable: {_odfv691034_err}", flush=True)

# APEX 69.10.32 — Canonical Excursion Semantics & Session-Phase Attribution Closure
try:
    from engine.session_phase_excursion_attribution_routes import register_session_phase_excursion_attribution_routes
    SESSION_PHASE_EXCURSION_ATTRIBUTION_69_10_32_AVAILABLE = True
except Exception as _sea691032_err:
    SESSION_PHASE_EXCURSION_ATTRIBUTION_69_10_32_AVAILABLE = False
    register_session_phase_excursion_attribution_routes = None
    print(f"Canonical Excursion / Session Phase 69.10.32 unavailable: {_sea691032_err}", flush=True)

# APEX 68.9.0 — Market Microstructure Calibration & Decision-Evidence Promotion Governance
try:
    from engine.market_microstructure_routes import register_market_microstructure_routes
    MARKET_MICROSTRUCTURE_68_9_AVAILABLE = True
except Exception as _mmi688_err:
    MARKET_MICROSTRUCTURE_68_9_AVAILABLE = False
    register_market_microstructure_routes = None
    print(f"Market Microstructure Intelligence 68.9 unavailable: {_mmi688_err}", flush=True)

# APEX 69.5.0 — Multi-Horizon ES Tick Momentum Intelligence
try:
    from engine.tick_momentum_routes import register_tick_momentum_routes
    TICK_MOMENTUM_69_5_AVAILABLE = True
except Exception as _tm695_err:
    TICK_MOMENTUM_69_5_AVAILABLE = False
    register_tick_momentum_routes = None
    print(f"Tick Momentum Intelligence 69.5 unavailable: {_tm695_err}", flush=True)

# APEX Trade Director Phase 18 — institutional flow intelligence
try:
    from engine.trade_director_flow_intelligence import (
        build_flow_intelligence as td18_build_flow_intelligence,
    )
    TRADE_DIRECTOR_PHASE18_AVAILABLE = True
except Exception as _td18_err:
    TRADE_DIRECTOR_PHASE18_AVAILABLE = False
    print(f"Trade Director Phase 18 unavailable: {_td18_err}", flush=True)

# APEX Trade Director Phase 19 — institutional decision intelligence
try:
    from engine.trade_director_decision import (  # merged in Sprint 2
        build_decision_intelligence as td19_build_decision_intelligence,
    )
    TRADE_DIRECTOR_PHASE19_AVAILABLE = True
except Exception as _td19_err:
    TRADE_DIRECTOR_PHASE19_AVAILABLE = False
    print(f"Trade Director Phase 19 unavailable: {_td19_err}", flush=True)

# APEX Trade Director Phase 20 — institutional decision engine
try:
    from engine.trade_director_decision import (  # merged in Sprint 2
        build_institutional_decision_engine as td20_build_institutional_decision_engine,
    )
    TRADE_DIRECTOR_PHASE20_AVAILABLE = True
except Exception as _td20_err:
    TRADE_DIRECTOR_PHASE20_AVAILABLE = False
    print(f"Trade Director Phase 20 unavailable: {_td20_err}", flush=True)

# APEX Trade Director Phase 21 — integrated institutional trade lifecycle
try:
    from engine.trade_director_trade_lifecycle import (
        build_trade_lifecycle as td21_build_trade_lifecycle,
    )
    TRADE_DIRECTOR_PHASE21_AVAILABLE = True
except Exception as _td21_err:
    TRADE_DIRECTOR_PHASE21_AVAILABLE = False
    print(f"Trade Director Phase 21 unavailable: {_td21_err}", flush=True)

# APEX Trade Director Phase 22 — institutional learning and adaptive intelligence
try:
    from engine.trade_director_institutional_learning import (
        archive_learning_record as td22_archive_learning_record,
        build_learning_intelligence as td22_build_learning_intelligence,
        get_learning_record as td22_get_learning_record,
        learning_history as td22_learning_history,
    )
    TRADE_DIRECTOR_PHASE22_AVAILABLE = True
except Exception as _td22_err:
    TRADE_DIRECTOR_PHASE22_AVAILABLE = False
    print(f"Trade Director Phase 22 unavailable: {_td22_err}", flush=True)

# APEX Trade Director Phase 23 — institutional replay and decision laboratory
try:
    from engine.trade_director_replay_lab import (
        build_replay_case as td23_build_replay_case,
        build_replay_lab as td23_build_replay_lab,
        replay_library as td23_replay_library,
    )
    TRADE_DIRECTOR_PHASE23_AVAILABLE = True
except Exception as _td23_err:
    TRADE_DIRECTOR_PHASE23_AVAILABLE = False
    print(f"Trade Director Phase 23 unavailable: {_td23_err}", flush=True)

# APEX Trade Director Phase 24 — institutional policy governance laboratory
try:
    from engine.trade_director_policy_governance import (
        build_policy_governance as td24_build_policy_governance,
        evaluate_policy_proposal as td24_evaluate_policy_proposal,
    )
    TRADE_DIRECTOR_PHASE24_AVAILABLE = True
except Exception as _td24_err:
    TRADE_DIRECTOR_PHASE24_AVAILABLE = False
    print(f"Trade Director Phase 24 unavailable: {_td24_err}", flush=True)

# APEX Trade Director Phase 25 — institutional shadow validation and promotion pipeline
try:
    from engine.trade_director_shadow_validation import (
        build_shadow_validation as td25_build_shadow_validation,
        evaluate_shadow_trial as td25_evaluate_shadow_trial,
    )
    TRADE_DIRECTOR_PHASE25_AVAILABLE = True
except Exception as _td25_err:
    TRADE_DIRECTOR_PHASE25_AVAILABLE = False
    print(f"Trade Director Phase 25 unavailable: {_td25_err}", flush=True)

# APEX Trade Director Phase 26 — institutional performance and intelligence command center
try:
    from engine.trade_director_command_center import (
        build_command_center as td26_build_command_center,
        build_performance_scorecards as td26_build_performance_scorecards,
        build_drift_detection as td26_build_drift_detection,
    )
    TRADE_DIRECTOR_PHASE26_AVAILABLE = True
except Exception as _td26_err:
    TRADE_DIRECTOR_PHASE26_AVAILABLE = False
    print(f"Trade Director Phase 26 unavailable: {_td26_err}", flush=True)

# APEX Trade Director Phase 27 — institutional change control
try:
    from engine.trade_director_change_control import (
        build_change_control as td27_build_change_control,
        change_history as td27_change_history,
        get_change as td27_get_change,
        propose_change as td27_propose_change,
        review_change as td27_review_change,
        validate_change as td27_validate_change,
        verify_change_integrity as td27_verify_change_integrity,
    )
    TRADE_DIRECTOR_PHASE27_AVAILABLE = True
except Exception as _td27_err:
    TRADE_DIRECTOR_PHASE27_AVAILABLE = False
    print(f"Trade Director Phase 27 unavailable: {_td27_err}", flush=True)

# APEX Trade Director Phase 28 — institutional data integrity and lineage
try:
    from engine.trade_director_data_lineage import (
        build_data_lineage as td28_build_data_lineage,
        export_lineage as td28_export_lineage,
        get_lineage_event as td28_get_lineage_event,
        lineage_history as td28_lineage_history,
        lineage_tree as td28_lineage_tree,
        record_lineage_event as td28_record_lineage_event,
        verify_integrity as td28_verify_integrity,
    )
    TRADE_DIRECTOR_PHASE28_AVAILABLE = True
except Exception as _td28_err:
    TRADE_DIRECTOR_PHASE28_AVAILABLE = False
    print(f"Trade Director Phase 28 unavailable: {_td28_err}", flush=True)

# APEX Trade Director Phase 29 — institutional portfolio and capital allocation intelligence
try:
    from engine.trade_director_portfolio_allocation import (
        build_portfolio_allocation as td29_build_portfolio_allocation,
        build_portfolio_stress_test as td29_build_portfolio_stress_test,
    )
    TRADE_DIRECTOR_PHASE29_AVAILABLE = True
except Exception as _td29_err:
    TRADE_DIRECTOR_PHASE29_AVAILABLE = False
    print(f"Trade Director Phase 29 unavailable: {_td29_err}", flush=True)

# APEX Trade Director Phase 30 — execution certification and production readiness
try:
    from engine.trade_director_execution_certification import (
        build_execution_certification as td30_build_execution_certification,
        preview_order as td30_preview_order,
        confirm_preview as td30_confirm_preview,
        cancel_preview as td30_cancel_preview,
        reconcile_execution as td30_reconcile_execution,
        set_kill_switch as td30_set_kill_switch,
    )
    TRADE_DIRECTOR_PHASE30_AVAILABLE = True
except Exception as _td30_err:
    TRADE_DIRECTOR_PHASE30_AVAILABLE = False
    print(f"Trade Director Phase 30 unavailable: {_td30_err}", flush=True)

# APEX Trade Director Phase 31 — institutional evidence and outcome validation
try:
    from engine.trade_director_institutional_evidence import (
        build_institutional_evidence as td31_build_institutional_evidence,
        capture_decision as td31_capture_decision,
        grade_decision as td31_grade_decision,
        get_decision as td31_get_decision,
        list_decisions as td31_list_decisions,
        calibration_summary as td31_calibration_summary,
        verify_evidence_integrity as td31_verify_evidence_integrity,
    )
    TRADE_DIRECTOR_PHASE31_AVAILABLE = True
except Exception as _td31_err:
    TRADE_DIRECTOR_PHASE31_AVAILABLE = False
    print(f"Trade Director Phase 31 unavailable: {_td31_err}", flush=True)

# APEX Trade Director Phase 32 — performance and calibration center
try:
    from engine.trade_director_performance_calibration import (
        build_performance_calibration_center as td32_build_performance_calibration_center,
        performance_summary as td32_performance_summary,
        confidence_reliability as td32_confidence_reliability,
        engine_attribution as td32_engine_attribution,
        decision_ledger as td32_decision_ledger,
    )
    TRADE_DIRECTOR_PHASE32_AVAILABLE = True
except Exception as _td32_err:
    TRADE_DIRECTOR_PHASE32_AVAILABLE = False
    print(f"Trade Director Phase 32 unavailable: {_td32_err}", flush=True)

# APEX Trade Director Phase 34 — governed session allocation
try:
    from engine.trade_director_session_allocation import (
        build_session_allocation as td34_build_session_allocation,
        record_confirmed_trade as td34_record_confirmed_trade,
        reset_session as td34_reset_session,
    )
    TRADE_DIRECTOR_PHASE34_AVAILABLE = True
except Exception as _td34_err:
    TRADE_DIRECTOR_PHASE34_AVAILABLE = False
    print(f"Trade Director Phase 34 unavailable: {_td34_err}", flush=True)

# APEX Trade Director Phase 35 — multi-horizon trade-function router
try:
    from engine.trade_director_trade_function_router import (
        build_trade_function_router as td35_build_trade_function_router,
    )
    TRADE_DIRECTOR_PHASE35_AVAILABLE = True
except Exception as _td35_err:
    TRADE_DIRECTOR_PHASE35_AVAILABLE = False
    print(f"Trade Director Phase 35 unavailable: {_td35_err}", flush=True)


# APEX Trade Director Phase 36 — precision entry and momentum lifecycle
try:
    from engine.trade_director_momentum_lifecycle import (
        build_momentum_lifecycle as td36_build_momentum_lifecycle,
        compute_entry_quality as td36_compute_entry_quality,
    )
    TRADE_DIRECTOR_PHASE36_AVAILABLE = True
except Exception as _td36_err:
    TRADE_DIRECTOR_PHASE36_AVAILABLE = False
    print(f"Trade Director Phase 36 unavailable: {_td36_err}", flush=True)

# APEX Trade Director Phase 37 — mobile momentum intelligence and Telegram alerting
try:
    from engine.trade_director_mobile_momentum_alerts import (
        classify_alert_stage as td37_classify_alert_stage,
        dispatch_mobile_alert as td37_dispatch_mobile_alert,
        mobile_alert_status as td37_mobile_alert_status,
    )
    TRADE_DIRECTOR_PHASE37_AVAILABLE = True
except Exception as _td37_err:
    TRADE_DIRECTOR_PHASE37_AVAILABLE = False
    print(f"Trade Director Phase 37 unavailable: {_td37_err}", flush=True)

# APEX Trade Director Phase 38 — institutional intent and flow persistence
try:
    from engine.trade_director_institutional_intent import (
        evaluate_large_order as td38_evaluate_large_order,
        evaluate_order_batch as td38_evaluate_order_batch,
        institutional_intent_status as td38_institutional_intent_status,
    )
    TRADE_DIRECTOR_PHASE38_AVAILABLE = True
except Exception as _td38_err:
    TRADE_DIRECTOR_PHASE38_AVAILABLE = False
    print(f"Trade Director Phase 38 unavailable: {_td38_err}", flush=True)

# APEX Trade Director Phase 39 — subminute execution timing
try:
    from engine.trade_director_subminute_execution import (
        evaluate_subminute_execution as td39_evaluate_subminute_execution,
    )
    TRADE_DIRECTOR_PHASE39_AVAILABLE = True
except Exception as _td39_err:
    TRADE_DIRECTOR_PHASE39_AVAILABLE = False
    print(f"Trade Director Phase 39 unavailable: {_td39_err}", flush=True)

# APEX Institutional OS 6.0.1 modular engines
try:
    from engine.gamma import build_gamma_from_quantdata_response, normalize_index_level_v6
    from engine.gamma_transition import observe_gamma_transition
    from engine.data_bus import build_market_state as build_market_state_v6
    from engine.volume_profile import build_volume_profile
    from engine.auction import build_auction_state
    APEX_OS_601_AVAILABLE = True
except Exception as _apex601_import_error:
    build_gamma_from_quantdata_response = None
    observe_gamma_transition = None
    normalize_index_level_v6 = None
    build_market_state_v6 = None
    build_volume_profile = None
    build_auction_state = None
    APEX_OS_601_AVAILABLE = False
    print(f"APEX 6.0.1 engines unavailable: {_apex601_import_error}", flush=True)

# APEX 6.3.2 — Flow Tape Engine
try:
    from engine.flow_tape import build_flow_tape
    FLOW_TAPE_AVAILABLE = True
except Exception as _ft_err:
    build_flow_tape = None  # type: ignore[assignment]
    FLOW_TAPE_AVAILABLE = False
    print(f"APEX 6.3.2 flow tape engine unavailable: {_ft_err}", flush=True)

# APEX 6.3.4 / 6.3.5 — Story Engine 3.0, Trade Coach 3.0
try:
    from engine.story import build_story_v3
    from engine.trade_coach import build_trade_coach_v3
    STORY_COACH_V3_AVAILABLE = True
except Exception as _sc_err:
    build_story_v3 = None  # type: ignore[assignment]
    build_trade_coach_v3 = None  # type: ignore[assignment]
    STORY_COACH_V3_AVAILABLE = False
    print(f"APEX 6.3.4/6.3.5 story/coach v3 unavailable: {_sc_err}", flush=True)

# APEX 6.4.1 — Canonical Market State
try:
    from engine.market_state import build_canonical_market_state
    CANONICAL_MARKET_STATE_AVAILABLE = True
except Exception as _cms_err:
    build_canonical_market_state = None  # type: ignore[assignment]
    CANONICAL_MARKET_STATE_AVAILABLE = False
    print(f"APEX 6.4.1 canonical market state unavailable: {_cms_err}", flush=True)

# APEX Overnight Game Plan Engine
try:
    from engine.overnight import build_overnight_game_plan
    from engine.premarket import build_premarket_forecast
    from engine.settlement_health import build_settlement_health
    from engine.component_liveness import observe as observe_component_liveness
    OVERNIGHT_ENGINE_AVAILABLE = True
except Exception as _on_err:
    build_overnight_game_plan = None  # type: ignore[assignment]
    build_premarket_forecast = None  # type: ignore[assignment]
    build_settlement_health = None  # type: ignore[assignment]
    observe_component_liveness = None  # type: ignore[assignment]
    OVERNIGHT_ENGINE_AVAILABLE = False
    print(f"APEX overnight engine unavailable: {_on_err}", flush=True)

# APEX Auction Intelligence Suite
try:
    from engine.auction_intelligence import build_auction_intelligence
    AUCTION_INTEL_AVAILABLE = True
except Exception as _ai_err:
    build_auction_intelligence = None  # type: ignore[assignment]
    AUCTION_INTEL_AVAILABLE = False
    print(f"APEX auction intelligence unavailable: {_ai_err}", flush=True)

# APEX 6.5 — Dealer Positioning Engine
try:
    from engine.dealer_positioning import build_dealer_positioning
    DEALER_POSITIONING_AVAILABLE = True
except Exception as _dp_err:
    build_dealer_positioning = None  # type: ignore[assignment]
    DEALER_POSITIONING_AVAILABLE = False
    print(f"APEX dealer positioning unavailable: {_dp_err}", flush=True)

# APEX 6.5 — Flow Intelligence 2.0
try:
    from engine.flow_intelligence import build_flow_intelligence_2
    FLOW_INTEL_2_AVAILABLE = True
except Exception as _fi2_err:
    build_flow_intelligence_2 = None  # type: ignore[assignment]
    FLOW_INTEL_2_AVAILABLE = False
    print(f"APEX flow intelligence 2.0 unavailable: {_fi2_err}", flush=True)

# APEX 6.5 — Institutional Playbook
try:
    from engine.playbook import build_institutional_playbook
    PLAYBOOK_AVAILABLE = True
except Exception as _pb_err:
    build_institutional_playbook = None  # type: ignore[assignment]
    PLAYBOOK_AVAILABLE = False
    print(f"APEX institutional playbook unavailable: {_pb_err}", flush=True)

# APEX 6.5 — Options Chain Intelligence
try:
    from engine.options_chain import build_options_chain_intelligence
    OPTIONS_CHAIN_AVAILABLE = True
except Exception as _oc_err:
    build_options_chain_intelligence = None  # type: ignore[assignment]
    OPTIONS_CHAIN_AVAILABLE = False
    print(f"APEX options chain unavailable: {_oc_err}", flush=True)

# APEX 6.5 — Volatility Intelligence
try:
    from engine.volatility import build_volatility_intelligence
    VOLATILITY_AVAILABLE = True
except Exception as _vi_err:
    build_volatility_intelligence = None  # type: ignore[assignment]
    VOLATILITY_AVAILABLE = False
    print(f"APEX volatility intelligence unavailable: {_vi_err}", flush=True)

# APEX 6.5 — Market Rotation Engine
try:
    from engine.rotation import build_rotation_intelligence
    ROTATION_AVAILABLE = True
except Exception as _rot_err:
    build_rotation_intelligence = None  # type: ignore[assignment]
    ROTATION_AVAILABLE = False
    print(f"APEX rotation engine unavailable: {_rot_err}", flush=True)

# APEX 6.5 — Institutional Intelligence (canonical master object)
try:
    from engine.institutional_intelligence import build_institutional_intelligence
    INST_INTEL_AVAILABLE = True
except Exception as _ii_err:
    build_institutional_intelligence = None  # type: ignore[assignment]
    INST_INTEL_AVAILABLE = False
    print(f"APEX institutional intelligence unavailable: {_ii_err}", flush=True)

# APEX 8.0 — Execution Intelligence Engine
try:
    from engine.execution_intelligence import build_execution_intelligence
    EIE_AVAILABLE = True
except Exception as _eie_err:
    build_execution_intelligence = None  # type: ignore[assignment]
    EIE_AVAILABLE = False
    print(f"APEX execution intelligence unavailable: {_eie_err}", flush=True)

# APEX 7.0 — Market Drivers Engine
try:
    from engine.market_drivers import build_market_drivers
    MARKET_DRIVERS_AVAILABLE = True
except Exception as _md_err:
    build_market_drivers = None  # type: ignore[assignment]
    MARKET_DRIVERS_AVAILABLE = False
    print(f"APEX market drivers unavailable: {_md_err}", flush=True)

# APEX 7.0 — Strike Magnet Engine
try:
    from engine.strike_magnet import build_strike_magnets
    STRIKE_MAGNET_AVAILABLE = True
except Exception as _sm_err:
    build_strike_magnets = None  # type: ignore[assignment]
    STRIKE_MAGNET_AVAILABLE = False
    print(f"APEX strike magnets unavailable: {_sm_err}", flush=True)

# APEX 4.5 nine-engine decision support system
try:
    from apex_engines import build_institutional_decision as _build_institutional_decision
    APEX_ENGINES_AVAILABLE = True
except ImportError:
    _build_institutional_decision = None
    APEX_ENGINES_AVAILABLE = False
    print("apex_engines.py not found — nine-engine pipeline disabled. Deploy apex_engines.py alongside app.py.", flush=True)

# APEX 8.0 — Active Trade Director (continuous state-aware trade management)
try:
    from engine.director.routes import register_director_routes
    from engine.director import DIRECTOR_VERSION
    ACTIVE_TRADE_DIRECTOR_AVAILABLE = True
except Exception as _atd_err:
    register_director_routes = None  # type: ignore[assignment]
    DIRECTOR_VERSION = "unavailable"
    ACTIVE_TRADE_DIRECTOR_AVAILABLE = False
    print(f"APEX Active Trade Director unavailable (non-fatal): {_atd_err}", flush=True)

# APEX 7.2 — Range Intelligence Engine (probable SPX high/low zones)
try:
    from engine.range_routes import register_range_routes
    from engine.range_intelligence import VERSION as RANGE_VERSION
    RANGE_INTELLIGENCE_AVAILABLE = True
except Exception as _ri_err:
    register_range_routes = None  # type: ignore[assignment]
    RANGE_VERSION = "unavailable"
    RANGE_INTELLIGENCE_AVAILABLE = False
    print(f"APEX Range Intelligence unavailable (non-fatal): {_ri_err}", flush=True)

# APEX 7.5.3 — Confluence Synthesizer (read-only long/short setup scorecard)
try:
    from engine.confluence_routes import register_confluence_routes
    from engine.confluence import VERSION as CONFLUENCE_VERSION
    CONFLUENCE_AVAILABLE = True
except Exception as _cf_err:
    register_confluence_routes = None  # type: ignore[assignment]
    CONFLUENCE_VERSION = "unavailable"
    CONFLUENCE_AVAILABLE = False
    print(f"APEX Confluence unavailable (non-fatal): {_cf_err}", flush=True)

# APEX 7.5.4 — Event Intelligence (recurring market-event calendar)
try:
    from engine.event_routes import register_event_routes
    from engine.event_calendar import build_event_intelligence, VERSION as EVENT_VERSION
    EVENT_INTEL_AVAILABLE = True
except Exception as _ev_err:
    register_event_routes = None  # type: ignore[assignment]
    build_event_intelligence = None  # type: ignore[assignment]
    EVENT_VERSION = "unavailable"
    EVENT_INTEL_AVAILABLE = False
    print(f"APEX Event Intelligence unavailable (non-fatal): {_ev_err}", flush=True)

# APEX 7.5.7 — Decision Intelligence (six-question top panel, read-only)
try:
    from engine.decision_intelligence import register_decision_routes, VERSION as DECISION_VERSION  # routes absorbed in Sprint 2
    DECISION_INTEL_AVAILABLE = True
except Exception as _dc_err:
    register_decision_routes = None  # type: ignore[assignment]
    DECISION_VERSION = "unavailable"
    DECISION_INTEL_AVAILABLE = False
    print(f"APEX Decision Intelligence unavailable (non-fatal): {_dc_err}", flush=True)

# APEX 11.2/11.3 — Institutional Narrative, Consensus, Conviction, Decision Review & Replay
try:
    from engine.institutional_intelligence_routes import register_institutional_intelligence_routes
    INSTITUTIONAL_NARRATIVE_AVAILABLE = True
except Exception as _iin_err:
    register_institutional_intelligence_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_NARRATIVE_AVAILABLE = False
    print(f"APEX Institutional Narrative/Replay unavailable (non-fatal): {_iin_err}", flush=True)

# APEX 11.4-12.3 — Historical Intelligence, Similarity Research, and Governed Learning
try:
    from engine.institutional_route_registry import register_institutional_compatibility_routes
    INSTITUTIONAL_ROADMAP_AVAILABLE = True
except Exception as _roadmap_err:
    register_institutional_compatibility_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_ROADMAP_AVAILABLE = False
    print(f"APEX Institutional Roadmap unavailable (non-fatal): {_roadmap_err}", flush=True)

# APEX 7.6.0 — Institutional Premium Strategy Engine (structure selection, read-only)
try:
    from engine.premium_strategy_routes import (
        register_premium_strategy_routes,
        dispatch_and_log as premium_dispatch_and_log,
        grade_due_recommendations as premium_grade_due,
    )
    from engine.premium_strategy import VERSION as PREMIUM_STRATEGY_VERSION
    PREMIUM_STRATEGY_AVAILABLE = True
except Exception as _ps_err:
    register_premium_strategy_routes = None  # type: ignore[assignment]
    premium_dispatch_and_log = None  # type: ignore[assignment]
    premium_grade_due = None  # type: ignore[assignment]
    PREMIUM_STRATEGY_VERSION = "unavailable"
    PREMIUM_STRATEGY_AVAILABLE = False
    print(f"APEX Premium Strategy unavailable (non-fatal): {_ps_err}", flush=True)

# APEX 18.0.8 — Premium Discipline Command Center (read-only, advisory).
try:
    from engine.premium_discipline_routes import register_premium_discipline_routes
    PREMIUM_DISCIPLINE_AVAILABLE = True
except Exception as _pd_err:
    register_premium_discipline_routes = None  # type: ignore[assignment]
    PREMIUM_DISCIPLINE_AVAILABLE = False
    print(f"APEX Premium Discipline unavailable (non-fatal): {_pd_err}", flush=True)

# APEX 9 Step 2 — Institutional Flow Classifier (read-only consumer of the
# normalized flow tape; adds certainty-layered classification, never fabricates
# intent). Non-fatal: if it fails to import, the tape is completely unaffected.
try:
    from engine.flow_classifier_routes import register_flow_classifier_routes
    from engine.flow_classifier import CLASSIFIER_VERSION as FLOW_CLASSIFIER_VERSION
    FLOW_CLASSIFIER_AVAILABLE = True
except Exception as _fc_err:
    register_flow_classifier_routes = None  # type: ignore[assignment]
    FLOW_CLASSIFIER_VERSION = "unavailable"
    FLOW_CLASSIFIER_AVAILABLE = False
    print(f"APEX Flow Classifier unavailable (non-fatal): {_fc_err}", flush=True)

# APEX 9 Step 3 — Flow Clustering (read-only consumer of CLASSIFIED events, never
# raw provider rows). Non-fatal: failure here leaves the tape and classifier intact.
try:
    from engine.flow_clusters_routes import register_flow_clusters_routes
    from engine.flow_clusters import CLUSTER_VERSION as FLOW_CLUSTER_VERSION
    FLOW_CLUSTERS_AVAILABLE = True
except Exception as _fcl_err:
    register_flow_clusters_routes = None  # type: ignore[assignment]
    FLOW_CLUSTER_VERSION = "unavailable"
    FLOW_CLUSTERS_AVAILABLE = False
    print(f"APEX Flow Clusters unavailable (non-fatal): {_fcl_err}", flush=True)

# APEX 9 Step 4 — Theoretical Flow P/L (read-only; marks enriched from the options
# chain). Non-fatal: failure leaves tape/classifier/clusters intact.
try:
    from engine.flow_pl_routes import register_flow_pl_routes
    from engine.flow_pl import FLOW_PL_VERSION as _FLOW_PL_VERSION
    FLOW_PL_AVAILABLE = True
except Exception as _fpl_err:
    register_flow_pl_routes = None  # type: ignore[assignment]
    _FLOW_PL_VERSION = "unavailable"
    FLOW_PL_AVAILABLE = False
    print(f"APEX Flow P/L unavailable (non-fatal): {_fpl_err}", flush=True)

# APEX 9 Step 4.1 — scanner-side P/L sampling. Without this, MFE/MAE only exist
# for the moments someone happens to have the dashboard open, so excursions would
# describe the polling pattern rather than the session — and Step 5 would train
# on that artefact.
try:
    from engine.flow_pl_pipeline import (
        run_flow_pl as _flow_pl_run,
        capture_persisted_feature_excursions as _flow_pl_capture_persisted,
        reobserve_bound_feature_origins as _flow_pl_reobserve_bound_origins,
    )
    FLOW_PL_SAMPLER_AVAILABLE = True
except Exception as _fpls_err:
    _flow_pl_run = None  # type: ignore[assignment]
    _flow_pl_capture_persisted = None  # type: ignore[assignment]
    _flow_pl_reobserve_bound_origins = None  # type: ignore[assignment]
    FLOW_PL_SAMPLER_AVAILABLE = False
    print(f"APEX Flow P/L sampler unavailable (non-fatal): {_fpls_err}", flush=True)

SAMPLE_FLOW_PL_IN_SCANNER = os.getenv("SAMPLE_FLOW_PL_IN_SCANNER", "true").lower() == "true"
# Gated to actionable sessions: sampling outside RTH burns chain calls to mark
# contracts whose quotes are not moving.
FLOW_PL_SAMPLE_SESSIONS = {
    s.strip().upper() for s in
    os.getenv("FLOW_PL_SAMPLE_SESSIONS", "MARKET_OPEN").split(",") if s.strip()
}

# APEX 69.10.6: scanner-owned observability for canonical live flow learning/capture and replay-frame availability.
# This is process-local telemetry only and never participates in decisions. The
# dedicated scanner process publishes it through the canonical heartbeat.
_FLOW_LEARNING_RUNTIME = {
    "version": "69.10.6",
    "cycles": 0,
    "consecutive_deadline_deferrals": 0,
    "learning_starvation_warning": False,
    "last_learning_budget_seconds": None,
    "last_learning_estimate_seconds": None,
    "live_session_cycles": 0,
    "pipeline_runs": 0,
    "source_clusters": 0,
    "raw_flow_rows": 0,
    "normalized_flow_rows": 0,
    "classified_flow_events": 0,
    "unclusterable_flow_events": 0,
    "invalid_trade_time": 0,
    "samples_recorded": 0,
    "flow_pl_observations_recorded": 0,
    "writer_invocations": 0,
    "replay_frames_available": 0,
    "last_replay_frame_at": None,
    "feature_rows_written": 0,
    "sealed_feature_candidates": 0,
    "skipped_before_persist_no_frame": 0,
    "skipped_before_persist_refused": 0,
    "canonical_lookup_missing": 0,
    "identity_registration_failures": 0,
    "capture_attempts": 0,
    "capture_inserted": 0,
    "capture_updated": 0,
    "capture_missing_pl": 0,
    "capture_errors": 0,
    "origin_reobservation_candidates": 0,
    "origin_reobservation_samples_marked": 0,
    "origin_reobservation_inserted": 0,
    "origin_reobservation_updated": 0,
    "origin_reobservation_errors": 0,
    "last_cycle_at": None,
    "last_pipeline_at": None,
    "last_writer_at": None,
    "last_state": "NOT_RUN",
    "last_skip_reason": None,
    "last_pipeline_status": None,
    "last_source_diagnostics": {},
}

def flow_learning_runtime_status():
    return dict(_FLOW_LEARNING_RUNTIME)

# APEX 9 Step 5a — point-in-time feature store + leakage guards. No similarity
# engine yet: the store and its refusals are built and proven first, because a
# leaky feature store does not crash — it produces a confident, well-tested,
# fictional edge.
try:
    from engine.feature_store_routes import register_feature_store_routes
    from engine.feature_store import FEATURE_SCHEMA_VERSION as _FS_VERSION
    FEATURE_STORE_AVAILABLE = True
except Exception as _fs_err:
    register_feature_store_routes = None  # type: ignore[assignment]
    _FS_VERSION = "unavailable"
    FEATURE_STORE_AVAILABLE = False
    print(f"APEX Feature Store unavailable (non-fatal): {_fs_err}", flush=True)

# APEX 9 Step 5a.1 — the writer. This is what starts the clock: until it runs,
# flow_features stays at zero rows forever.
try:
    from engine import feature_store_writer as _fs_writer
    FEATURE_WRITER_AVAILABLE = True
except Exception as _fsw_err:
    _fs_writer = None  # type: ignore[assignment]
    FEATURE_WRITER_AVAILABLE = False
    print(f"APEX Feature Store writer unavailable (non-fatal): {_fsw_err}", flush=True)

# APEX 10 Sprints 1-8 — provenance, similarity, learning, dashboard evidence,
# institutional state, and production-readiness APIs. These modules are
# independently optional so one failed subsystem cannot hide the remaining APIs.
try:
    from engine.provenance_routes import register_provenance_routes
    PROVENANCE_ROUTES_AVAILABLE = True
except Exception as _prov_err:
    register_provenance_routes = None  # type: ignore[assignment]
    PROVENANCE_ROUTES_AVAILABLE = False
    print(f"APEX 10 provenance routes unavailable (non-fatal): {_prov_err}", flush=True)

try:
    from engine.similarity_routes import register_similarity_routes
    SIMILARITY_ROUTES_AVAILABLE = True
except Exception as _sim_err:
    register_similarity_routes = None  # type: ignore[assignment]
    SIMILARITY_ROUTES_AVAILABLE = False
    print(f"APEX 10 similarity routes unavailable (non-fatal): {_sim_err}", flush=True)

try:
    from engine.recommendation_ledger_routes import register_recommendation_ledger_routes
    RECOMMENDATION_LEDGER_ROUTES_AVAILABLE = True
except Exception as _ledger_routes_err:
    register_recommendation_ledger_routes = None  # type: ignore[assignment]
    RECOMMENDATION_LEDGER_ROUTES_AVAILABLE = False
    print(f"APEX recommendation ledger routes unavailable (non-fatal): {_ledger_routes_err}", flush=True)

try:
    from engine.learning_calibration import register_learning_routes  # routes absorbed in Sprint 4
    LEARNING_ROUTES_AVAILABLE = True
except Exception as _learn_err:
    register_learning_routes = None  # type: ignore[assignment]
    LEARNING_ROUTES_AVAILABLE = False
    print(f"APEX 10 learning routes unavailable (non-fatal): {_learn_err}", flush=True)

try:
    from engine.dashboard_evidence_routes import register_dashboard_evidence_routes
    DASHBOARD_EVIDENCE_ROUTES_AVAILABLE = True
except Exception as _dash_ev_err:
    register_dashboard_evidence_routes = None  # type: ignore[assignment]
    DASHBOARD_EVIDENCE_ROUTES_AVAILABLE = False
    print(f"APEX 10 dashboard evidence routes unavailable (non-fatal): {_dash_ev_err}", flush=True)

try:
    from engine.institutional_state_routes import register_institutional_state_routes
    INSTITUTIONAL_STATE_ROUTES_AVAILABLE = True
except Exception as _inst_state_err:
    register_institutional_state_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_STATE_ROUTES_AVAILABLE = False
    print(f"APEX 10 institutional state routes unavailable (non-fatal): {_inst_state_err}", flush=True)

try:
    from engine.production_routes import register_production_routes
    PRODUCTION_ROUTES_AVAILABLE = True
except Exception as _prod_err:
    register_production_routes = None  # type: ignore[assignment]
    PRODUCTION_ROUTES_AVAILABLE = False
    print(f"APEX 10 production routes unavailable (non-fatal): {_prod_err}", flush=True)

try:
    from engine.release_routes import register_release_manager_routes
    from engine.release_manager import APP_VERSION as RELEASE_APP_VERSION, release_metadata as get_release_metadata
    RELEASE_ROUTES_AVAILABLE = True
except Exception as _release_err:
    register_release_manager_routes = None  # type: ignore[assignment]
    RELEASE_APP_VERSION = "10.0.2_RELEASE_MANAGER"
    get_release_metadata = None  # type: ignore[assignment]
    RELEASE_ROUTES_AVAILABLE = False
    print(f"APEX release manager routes unavailable (non-fatal): {_release_err}", flush=True)

# APEX 18.0.4 — centralized configuration governance (read-only APIs).
try:
    from engine.configuration_governance_routes import register_configuration_governance_routes
    from engine.configuration_governance import safe_startup_validation, status as configuration_status
    CONFIGURATION_GOVERNANCE_AVAILABLE = True
except Exception as _config_gov_err:
    register_configuration_governance_routes = None  # type: ignore[assignment]
    safe_startup_validation = None  # type: ignore[assignment]
    configuration_status = None  # type: ignore[assignment]
    CONFIGURATION_GOVERNANCE_AVAILABLE = False
    print(f"APEX Configuration Governance unavailable (non-fatal): {_config_gov_err}", flush=True)

# APEX 18.0.5 — dependency and service governance (read-only APIs).
try:
    from engine.dependency_governance_routes import register_dependency_governance_routes
    from engine.dependency_governance import status as dependency_status
    DEPENDENCY_GOVERNANCE_AVAILABLE = True
except Exception as _dep_gov_err:
    register_dependency_governance_routes = None  # type: ignore[assignment]
    dependency_status = None  # type: ignore[assignment]
    DEPENDENCY_GOVERNANCE_AVAILABLE = False
    print(f"APEX Dependency Governance unavailable (non-fatal): {_dep_gov_err}", flush=True)

# APEX 19.0 — unified institutional intelligence (read-only APIs).
try:
    from engine.institutional_intelligence_engine_routes import register_institutional_intelligence_engine_routes
    INSTITUTIONAL_INTELLIGENCE_ENGINE_AVAILABLE = True
except Exception as _iie_err:
    register_institutional_intelligence_engine_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_INTELLIGENCE_ENGINE_AVAILABLE = False
    print(f"APEX Institutional Intelligence Engine unavailable (non-fatal): {_iie_err}", flush=True)

# APEX 19.1 — institutional market structure (read-only intelligence APIs).
try:
    from engine.institutional_market_structure_routes import register_institutional_market_structure_routes
    INSTITUTIONAL_MARKET_STRUCTURE_AVAILABLE = True
except Exception as _ims_err:
    register_institutional_market_structure_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_MARKET_STRUCTURE_AVAILABLE = False
    print(f"APEX Institutional Market Structure unavailable (non-fatal): {_ims_err}", flush=True)

# APEX 19.2-19.5 — dealer, flow, probability, and adaptive learning APIs.
try:
    from engine.institutional_intelligence_suite_routes import register_institutional_intelligence_suite_routes
    INSTITUTIONAL_INTELLIGENCE_SUITE_AVAILABLE = True
except Exception as _iis_err:
    register_institutional_intelligence_suite_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_INTELLIGENCE_SUITE_AVAILABLE = False
    print(f"APEX Institutional Intelligence Suite unavailable (non-fatal): {_iis_err}", flush=True)

# APEX 20.0 — unified institutional decision engine (read-only).
try:
    from engine.institutional_decision_engine import register_institutional_decision_engine_routes  # v20 pair merged in Sprint 2
    INSTITUTIONAL_DECISION_ENGINE_AVAILABLE = True
except Exception as _ide_err:
    register_institutional_decision_engine_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_DECISION_ENGINE_AVAILABLE = False
    print(f"APEX Institutional Decision Engine unavailable (non-fatal): {_ide_err}", flush=True)

# APEX 20.1-20.3 — execution optimization, replay lab, and strategy intelligence.
try:
    from engine.institutional_decision_suite_routes import register_institutional_decision_suite_routes
    INSTITUTIONAL_DECISION_SUITE_AVAILABLE = True
except Exception as _ids_err:
    register_institutional_decision_suite_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_DECISION_SUITE_AVAILABLE = False
    print(f"APEX Institutional Decision Suite unavailable (non-fatal): {_ids_err}", flush=True)

# APEX 21.1-21.3 — volume profile intelligence, trading workspace, Mission Control 2.0.
try:
    from engine.institutional_workspace_routes import register_institutional_workspace_routes
    INSTITUTIONAL_WORKSPACE_AVAILABLE = True
except Exception as _iw_err:
    register_institutional_workspace_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_WORKSPACE_AVAILABLE = False
    print(f"APEX Institutional Workspace unavailable (non-fatal): {_iw_err}", flush=True)

# APEX 23.0 — Institutional Trading Brain (read-only reasoning layer).
try:
    from engine.institutional_trading_brain_routes import register_institutional_trading_brain_routes
    INSTITUTIONAL_TRADING_BRAIN_AVAILABLE = True
except Exception as _itb_err:
    register_institutional_trading_brain_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_TRADING_BRAIN_AVAILABLE = False
    print(f"APEX Institutional Trading Brain unavailable (non-fatal): {_itb_err}", flush=True)

# APEX 23.1 — Institutional Regime Intelligence (read-only adaptive layer).
try:
    from engine.institutional_regime_intelligence_routes import register_institutional_regime_intelligence_routes
    INSTITUTIONAL_REGIME_INTELLIGENCE_AVAILABLE = True
except Exception as _iri_err:
    register_institutional_regime_intelligence_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_REGIME_INTELLIGENCE_AVAILABLE = False
    print(f"APEX Institutional Regime Intelligence unavailable (non-fatal): {_iri_err}", flush=True)

# APEX 23.2 — Institutional Forecast Engine (read-only probabilistic layer).
try:
    from engine.institutional_forecast_routes import register_institutional_forecast_routes
    INSTITUTIONAL_FORECAST_ENGINE_AVAILABLE = True
except Exception as _ife_err:
    register_institutional_forecast_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_FORECAST_ENGINE_AVAILABLE = False
    print(f"APEX Institutional Forecast Engine unavailable (non-fatal): {_ife_err}", flush=True)

# APEX 23.3 — Institutional Playbook Engine (read-only selection layer).
try:
    from engine.institutional_playbook_routes import register_institutional_playbook_routes
    INSTITUTIONAL_PLAYBOOK_ENGINE_AVAILABLE = True
except Exception as _ipe_err:
    register_institutional_playbook_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_PLAYBOOK_ENGINE_AVAILABLE = False
    print(f"APEX Institutional Playbook Engine unavailable (non-fatal): {_ipe_err}", flush=True)

# APEX 23.4 — Continuous Learning & Confidence Calibration (advisory-only).
try:
    from engine.continuous_learning_calibration import register_continuous_learning_routes
    CONTINUOUS_LEARNING_CALIBRATION_AVAILABLE = True
except Exception as _clc_err:
    register_continuous_learning_routes = None  # type: ignore[assignment]
    CONTINUOUS_LEARNING_CALIBRATION_AVAILABLE = False
    print(f"APEX Continuous Learning & Calibration unavailable (non-fatal): {_clc_err}", flush=True)

# APEX 23.5 — Institutional AI Trading Coach (advisory-only lifecycle coaching).
try:
    from engine.institutional_ai_trading_coach_routes import register_institutional_ai_trading_coach_routes
    INSTITUTIONAL_AI_TRADING_COACH_AVAILABLE = True
except Exception as _iatc_err:
    register_institutional_ai_trading_coach_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_AI_TRADING_COACH_AVAILABLE = False
    print(f"APEX Institutional AI Trading Coach unavailable (non-fatal): {_iatc_err}", flush=True)

# APEX 24.0 — Institutional Execution Intelligence (advisory-only lifecycle orchestration).
try:
    from engine.institutional_execution_intelligence_routes import register_institutional_execution_intelligence_routes
    INSTITUTIONAL_EXECUTION_INTELLIGENCE_AVAILABLE = True
except Exception as _iei_err:
    register_institutional_execution_intelligence_routes = None  # type: ignore[assignment]
    INSTITUTIONAL_EXECUTION_INTELLIGENCE_AVAILABLE = False
    print(f"APEX Institutional Execution Intelligence unavailable (non-fatal): {_iei_err}", flush=True)

# APEX 24.1 — Institutional Portfolio & Risk Intelligence (advisory-only portfolio risk).
try:
    from engine.institutional_portfolio_risk_v241_routes import (
        register_institutional_portfolio_risk_v241_routes,
        verify_registered as _ipr_verify_registered,
        REQUIRED_ROUTES as _IPR_REQUIRED,
    )
    INSTITUTIONAL_PORTFOLIO_RISK_V241_AVAILABLE = True
except Exception as _ipr_err:
    register_institutional_portfolio_risk_v241_routes = None  # type: ignore[assignment]
    _ipr_verify_registered = None  # type: ignore[assignment]
    _IPR_REQUIRED = ()  # type: ignore[assignment]
    INSTITUTIONAL_PORTFOLIO_RISK_V241_AVAILABLE = False
    print(f"APEX Institutional Portfolio Risk Intelligence import failed: {_ipr_err}", flush=True)

# APEX 24.2 — Institutional Replay & Simulator (read-only, advisory).
try:
    from engine.institutional_replay_v242_routes import (
        register_institutional_replay_v242_routes,
        verify_registered as _irp_verify_registered,
        REQUIRED_ROUTES as _IRP_REQUIRED,
    )
    INSTITUTIONAL_REPLAY_V242_AVAILABLE = True
except Exception as _irp_err:
    register_institutional_replay_v242_routes = None  # type: ignore[assignment]
    _irp_verify_registered = None  # type: ignore[assignment]
    _IRP_REQUIRED = ()  # type: ignore[assignment]
    INSTITUTIONAL_REPLAY_V242_AVAILABLE = False
    print(f"APEX Institutional Replay & Simulator import failed: {_irp_err}", flush=True)

# APEX 24.3 — Strategy Research Laboratory (offline research, advisory).
try:
    from engine.institutional_research_lab_v243_routes import (
        register_institutional_research_lab_v243_routes,
        verify_registered as _irl_verify_registered,
        REQUIRED_ROUTES as _IRL_REQUIRED,
    )
    INSTITUTIONAL_RESEARCH_LAB_V243_AVAILABLE = True
except Exception as _irl_err:
    register_institutional_research_lab_v243_routes = None  # type: ignore[assignment]
    _irl_verify_registered = None  # type: ignore[assignment]
    _IRL_REQUIRED = ()  # type: ignore[assignment]
    INSTITUTIONAL_RESEARCH_LAB_V243_AVAILABLE = False
    print(f"APEX Strategy Research Laboratory import failed: {_irl_err}", flush=True)

# APEX 24.4 — Multi-Timeframe Intelligence (read-only, advisory).
try:
    from engine.institutional_multi_timeframe_v244_routes import (
        register_institutional_multi_timeframe_v244_routes,
        verify_registered as _mtf_verify_registered,
        REQUIRED_ROUTES as _MTF_REQUIRED,
    )
    INSTITUTIONAL_MULTI_TIMEFRAME_V244_AVAILABLE = True
except Exception as _mtf_err:
    register_institutional_multi_timeframe_v244_routes = None  # type: ignore[assignment]
    _mtf_verify_registered = None  # type: ignore[assignment]
    _MTF_REQUIRED = ()  # type: ignore[assignment]
    INSTITUTIONAL_MULTI_TIMEFRAME_V244_AVAILABLE = False
    print(f"APEX Multi-Timeframe Intelligence import failed: {_mtf_err}", flush=True)

# APEX 25.0 — Institutional Decision Integrity (required, read-only governance).
try:
    from engine.institutional_decision_integrity import (
        register_institutional_decision_integrity_routes,
        verify_registered as _idi_verify_registered,
        REQUIRED_ROUTES as _IDI_REQUIRED,
    )
    INSTITUTIONAL_DECISION_INTEGRITY_V250_AVAILABLE = True
except Exception as _idi_err:
    register_institutional_decision_integrity_routes = None  # type: ignore[assignment]
    _idi_verify_registered = None  # type: ignore[assignment]
    _IDI_REQUIRED = ()  # type: ignore[assignment]
    INSTITUTIONAL_DECISION_INTEGRITY_V250_AVAILABLE = False
    print(f"APEX Institutional Decision Integrity import failed: {_idi_err}", flush=True)

# APEX 25.1 — Institutional Reasoning (required, read-only explanation).
try:
    from engine.institutional_reasoning_v251_routes import (
        register_institutional_reasoning_v251_routes,
        verify_registered as _ir251_verify_registered,
        REQUIRED_ROUTES as _IR251_REQUIRED,
    )
    INSTITUTIONAL_REASONING_V251_AVAILABLE = True
except Exception as _ir251_err:
    register_institutional_reasoning_v251_routes = None  # type: ignore[assignment]
    _ir251_verify_registered = None  # type: ignore[assignment]
    _IR251_REQUIRED = ()  # type: ignore[assignment]
    INSTITUTIONAL_REASONING_V251_AVAILABLE = False
    print(f"APEX Institutional Reasoning import failed: {_ir251_err}", flush=True)

# APEX 25.2 — Decision Outcome Forecasting (required, shadow-mode only).
try:
    from engine.decision_outcome_forecast import (
        register_decision_outcome_forecast_routes,
        verify_registered as _dof252_verify_registered,
        REQUIRED_ROUTES as _DOF252_REQUIRED,
    )
    DECISION_OUTCOME_FORECAST_V252_AVAILABLE = True
except Exception as _dof252_err:
    register_decision_outcome_forecast_routes = None  # type: ignore[assignment]
    _dof252_verify_registered = None  # type: ignore[assignment]
    _DOF252_REQUIRED = ()  # type: ignore[assignment]
    DECISION_OUTCOME_FORECAST_V252_AVAILABLE = False
    print(f"APEX Decision Outcome Forecast import failed: {_dof252_err}", flush=True)

# APEX 25.3 — Adaptive Confidence Calibration (required, shadow-mode only).
try:
    from engine.adaptive_confidence_calibration import (
        register_adaptive_confidence_calibration_routes,
        verify_registered as _acc253_verify_registered,
        REQUIRED_ROUTES as _ACC253_REQUIRED,
    )
    ADAPTIVE_CONFIDENCE_CALIBRATION_V253_AVAILABLE = True
except Exception as _acc253_err:
    register_adaptive_confidence_calibration_routes = None  # type: ignore[assignment]
    _acc253_verify_registered = None  # type: ignore[assignment]
    _ACC253_REQUIRED = ()  # type: ignore[assignment]
    ADAPTIVE_CONFIDENCE_CALIBRATION_V253_AVAILABLE = False
    print(f"APEX Adaptive Confidence Calibration import failed: {_acc253_err}", flush=True)

# APEX 25.4 — Institutional Decision Review & Learning (required, advisory-only).
try:
    from engine.institutional_decision_review import (
        register_institutional_decision_review_routes,
        verify_registered as _idr254_verify_registered,
        REQUIRED_ROUTES as _IDR254_REQUIRED,
    )
    INSTITUTIONAL_DECISION_REVIEW_V254_AVAILABLE = True
except Exception as _idr254_err:
    register_institutional_decision_review_routes = None  # type: ignore[assignment]
    _idr254_verify_registered = None  # type: ignore[assignment]
    _IDR254_REQUIRED = ()  # type: ignore[assignment]
    INSTITUTIONAL_DECISION_REVIEW_V254_AVAILABLE = False
    print(f"APEX Institutional Decision Review import failed: {_idr254_err}", flush=True)

# APEX 25.5 — Institutional Validation & Promotion Gate (required, supervisory).
try:
    from engine.institutional_validation_promotion_v255_routes import (
        register_institutional_validation_promotion_v255_routes,
        verify_registered as _ivp255_verify_registered,
        REQUIRED_ROUTES as _IVP255_REQUIRED,
    )
    INSTITUTIONAL_VALIDATION_PROMOTION_V255_AVAILABLE = True
except Exception as _ivp255_err:
    register_institutional_validation_promotion_v255_routes = None  # type: ignore[assignment]
    _ivp255_verify_registered = None  # type: ignore[assignment]
    _IVP255_REQUIRED = ()  # type: ignore[assignment]
    INSTITUTIONAL_VALIDATION_PROMOTION_V255_AVAILABLE = False
    print(f"APEX Institutional Validation & Promotion import failed: {_ivp255_err}", flush=True)

# APEX 26.0 — Execution Intelligence Core (required, advisory-only; never places orders).
try:
    from engine.execution_intelligence_core_v260_routes import (
        register_execution_intelligence_core_v260_routes,
        verify_registered as _eic260_verify_registered,
        REQUIRED_ROUTES as _EIC260_REQUIRED,
    )
    EXECUTION_INTELLIGENCE_CORE_V260_AVAILABLE = True
except Exception as _eic260_err:
    register_execution_intelligence_core_v260_routes = None  # type: ignore[assignment]
    _eic260_verify_registered = None  # type: ignore[assignment]
    _EIC260_REQUIRED = ()  # type: ignore[assignment]
    EXECUTION_INTELLIGENCE_CORE_V260_AVAILABLE = False
    print(f"APEX Execution Intelligence Core import failed: {_eic260_err}", flush=True)

# APEX 26.1-26.5 — Execution Intelligence Suite (required, advisory-only).
try:
    from engine.execution_suite_v26x_routes import (
        register_execution_suite_v26x_routes,
        verify_registered as _es26x_verify_registered,
        REQUIRED_ROUTES as _ES26X_REQUIRED,
    )
    EXECUTION_SUITE_V26X_AVAILABLE = True
except Exception as _es26x_err:
    register_execution_suite_v26x_routes = None  # type: ignore[assignment]
    _es26x_verify_registered = None  # type: ignore[assignment]
    _ES26X_REQUIRED = ()  # type: ignore[assignment]
    EXECUTION_SUITE_V26X_AVAILABLE = False
    print(f"APEX Execution Intelligence Suite import failed: {_es26x_err}", flush=True)

# APEX 26.6-26.10 — Execution Intelligence Suite part 2 (required, advisory/read-only).
try:
    from engine.execution_suite_v26x_part2_routes import (
        register_execution_suite_v26x_part2_routes,
        verify_registered as _es26x2_verify_registered,
        REQUIRED_ROUTES as _ES26X2_REQUIRED,
    )
    EXECUTION_SUITE_V26X_PART2_AVAILABLE = True
except Exception as _es26x2_err:
    register_execution_suite_v26x_part2_routes = None  # type: ignore[assignment]
    _es26x2_verify_registered = None  # type: ignore[assignment]
    _ES26X2_REQUIRED = ()  # type: ignore[assignment]
    EXECUTION_SUITE_V26X_PART2_AVAILABLE = False
    print(f"APEX Execution Intelligence Suite part 2 import failed: {_es26x2_err}", flush=True)

# APEX 22.5 — pre-23 hardening and consolidation.
try:
    from engine.pre23_hardening import acquire_scanner_lease
    from engine.pre23_hardening_routes import register_pre23_hardening_routes
    PRE23_HARDENING_AVAILABLE = True
except Exception as _pre23_err:
    acquire_scanner_lease = None
    register_pre23_hardening_routes = None
    PRE23_HARDENING_AVAILABLE = False
    print(f"APEX Pre-23 Hardening unavailable (non-fatal): {_pre23_err}", flush=True)

# APEX 22.0 — dormant-safe Market Memory Engine.
try:
    from engine.market_memory_routes import register_market_memory_routes
    MARKET_MEMORY_AVAILABLE = True
except Exception as _mm_err:
    register_market_memory_routes = None  # type: ignore[assignment]
    MARKET_MEMORY_AVAILABLE = False
    print(f"APEX Market Memory Engine unavailable (non-fatal): {_mm_err}", flush=True)

# APEX 50.5.0 — Historical Level Calibration Engine (HLCE). Evidence-based
# level probabilities with heuristic fallback; collector is dormant-safe.
try:
    from engine.historical_level_calibration_routes import register_calibration_routes
    HLCE_AVAILABLE = True
except Exception as _hlce_err:
    register_calibration_routes = None  # type: ignore[assignment]
    HLCE_AVAILABLE = False
    print(f"APEX Historical Level Calibration unavailable (non-fatal): {_hlce_err}", flush=True)

# APEX 69.7.0 — persistent failed-breakdown lifecycle evidence. Observational
# only: scanner capture occurs after the canonical decision has been frozen.
try:
    from engine.failed_breakdown_lifecycle import (
        initialize_store as initialize_failed_breakdown_store,
        observe_snapshot as observe_failed_breakdown_snapshot,
    )
    from engine.failed_breakdown_lifecycle_routes import register_failed_breakdown_lifecycle_routes
    FAILED_BREAKDOWN_69_7_AVAILABLE = True
except Exception as _fbd697_err:
    initialize_failed_breakdown_store = None  # type: ignore[assignment]
    observe_failed_breakdown_snapshot = None  # type: ignore[assignment]
    register_failed_breakdown_lifecycle_routes = None  # type: ignore[assignment]
    FAILED_BREAKDOWN_69_7_AVAILABLE = False
    print(f"APEX 69.7.0 Failed Breakdown Lifecycle unavailable (non-fatal): {_fbd697_err}", flush=True)

# APEX 69.8.2 — every genuine entry/exit trigger is persisted and observed,
# including blocked triggers. Manual Power E*TRADE handoff only.
try:
    from engine.trigger_observatory import (
        initialize_store as initialize_trigger_observatory_store,
        record_canonical_snapshot as observe_all_canonical_triggers,
        record_pine_signal as observe_pine_trigger,
    )
    from engine.trigger_observatory_routes import register_trigger_observatory_routes
    TRIGGER_OBSERVATORY_69_8_0_AVAILABLE = True
except Exception as _to6971_err:
    initialize_trigger_observatory_store = None  # type: ignore[assignment]
    observe_all_canonical_triggers = None  # type: ignore[assignment]
    observe_pine_trigger = None  # type: ignore[assignment]
    register_trigger_observatory_routes = None  # type: ignore[assignment]
    TRIGGER_OBSERVATORY_69_8_0_AVAILABLE = False
    print(f"APEX 69.8.2 Trigger Observatory unavailable (non-fatal): {_to6971_err}", flush=True)

# APEX 65.8 — Evidence Accumulation Observatory (read-only).
try:
    from engine.evidence_accumulation_routes import register_evidence_accumulation_routes
    EVIDENCE_ACCUMULATION_AVAILABLE = True
except Exception as _ea658_err:
    register_evidence_accumulation_routes = None  # type: ignore[assignment]
    EVIDENCE_ACCUMULATION_AVAILABLE = False
    print(f"APEX 65.8 Evidence Accumulation Observatory unavailable (non-fatal): {_ea658_err}", flush=True)

# APEX 66.7.0 — Historical Effectiveness Observatory (read-only).
try:
    from engine.historical_effectiveness_routes import register_historical_effectiveness_routes
    HISTORICAL_EFFECTIVENESS_AVAILABLE = True
except Exception as _heo_err:
    register_historical_effectiveness_routes = None  # type: ignore[assignment]
    HISTORICAL_EFFECTIVENESS_AVAILABLE = False
    print(f"APEX 66.7.0 Historical Effectiveness Observatory unavailable (non-fatal): {_heo_err}", flush=True)

# APEX 66.8.0 — Confidence Calibration Audit (read-only).
try:
    from engine.confidence_calibration_audit_routes import register_confidence_calibration_audit_routes
    CONFIDENCE_CALIBRATION_AUDIT_AVAILABLE = True
except Exception as _cca_err:
    register_confidence_calibration_audit_routes = None  # type: ignore[assignment]
    CONFIDENCE_CALIBRATION_AUDIT_AVAILABLE = False
    print(f"APEX 66.8.0 Confidence Calibration Audit unavailable (non-fatal): {_cca_err}", flush=True)

# Quantitative edge validation — request-time research only, no scanner/decision hook.
try:
    from engine.quantitative_edge_validation_routes import register_quantitative_edge_validation_routes
    QUANTITATIVE_EDGE_VALIDATION_AVAILABLE = True
except Exception as _qev_err:
    register_quantitative_edge_validation_routes = None
    QUANTITATIVE_EDGE_VALIDATION_AVAILABLE = False
    print(f"APEX Quantitative Edge Validation unavailable (non-fatal): {type(_qev_err).__name__}", flush=True)

# APEX 67.1.0 — Silent-Degradation Observability (read-only diagnostics).
try:
    from engine.silent_degradation_observability import record_degradation
    from engine.silent_degradation_observability_routes import register_silent_degradation_observability_routes
    SILENT_DEGRADATION_OBSERVABILITY_AVAILABLE = True
except Exception as _sdo_err:
    record_degradation = None  # type: ignore[assignment]
    register_silent_degradation_observability_routes = None  # type: ignore[assignment]
    SILENT_DEGRADATION_OBSERVABILITY_AVAILABLE = False
    print(f"APEX 67.1.0 Silent-Degradation Observability unavailable (non-fatal): {_sdo_err}", flush=True)

# APEX 67.2.0 — Architecture Closure & Registry Integrity (read-only).
try:
    from engine.architecture_integrity_routes import register_architecture_integrity_routes
    ARCHITECTURE_INTEGRITY_AVAILABLE = True
except Exception as _ai672_err:
    register_architecture_integrity_routes = None  # type: ignore[assignment]
    ARCHITECTURE_INTEGRITY_AVAILABLE = False
    print(f"APEX 67.2.0 Architecture Integrity unavailable (non-fatal): {_ai672_err}", flush=True)

# APEX 67.9.0 — Post-Persistence Architecture Audit (read-only).
try:
    from engine.post_persistence_architecture_audit_routes import register_post_persistence_architecture_audit_routes
    POST_PERSISTENCE_ARCHITECTURE_AUDIT_AVAILABLE = True
except Exception as _ppaa_err:
    register_post_persistence_architecture_audit_routes = None  # type: ignore[assignment]
    POST_PERSISTENCE_ARCHITECTURE_AUDIT_AVAILABLE = False
    print(f"APEX 67.9.0 Post-Persistence Architecture Audit unavailable (non-fatal): {_ppaa_err}", flush=True)

# APEX 11.0D — Operations Center and system checks (isolated, read-only).
try:
    from engine.operations_routes import register_operations_routes
    OPERATIONS_ROUTES_AVAILABLE = True
except Exception as _ops_err:
    register_operations_routes = None  # type: ignore[assignment]
    OPERATIONS_ROUTES_AVAILABLE = False
    print(f"APEX Operations Center routes unavailable (non-fatal): {_ops_err}", flush=True)

# APEX 11.1 — Institutional Execution OS and Morning Readiness.
try:
    from engine.execution_os_routes import register_execution_os_routes
    EXECUTION_OS_ROUTES_AVAILABLE = True
except Exception as _exec_os_err:
    register_execution_os_routes = None  # type: ignore[assignment]
    EXECUTION_OS_ROUTES_AVAILABLE = False
    print(f"APEX Execution OS routes unavailable (non-fatal): {_exec_os_err}", flush=True)

WRITE_FEATURES_IN_SCANNER = os.getenv("WRITE_FEATURES_IN_SCANNER", "true").lower() == "true"
FEATURE_WRITE_SESSIONS = {
    s.strip().upper() for s in
    os.getenv("FEATURE_WRITE_SESSIONS", "MARKET_OPEN").split(",") if s.strip()
}

VERSION = RELEASE_APP_VERSION

def _observe_degradation(component, operation, exc, *, fallback, suppressed=False, source="app.py", context=None):
    """Best-effort non-fatal degradation recording; never affects caller flow."""
    if record_degradation is None:
        return
    try:
        record_degradation(
            component=component,
            operation=operation,
            exc=exc,
            fallback=fallback,
            decision_authority_suppressed=suppressed,
            source=source,
            context=context or {},
        )
    except Exception:
        pass

try:
    from engine.build_identity import apply_build_identity as apex65_apply_build_identity, STABILIZATION_BUILD as APEX_STABILIZATION_BUILD
except Exception:
    apex65_apply_build_identity = None
    APEX_STABILIZATION_BUILD = "65.6.5"
EASTERN = ZoneInfo("America/New_York")

POLYGON_API_KEY = os.getenv("POLYGON_API_KEY", "").strip()
QUANTDATA_API_KEY = os.getenv("QUANTDATA_API_KEY", "").strip()
QUANTDATA_BASE_URL = os.getenv("QUANTDATA_BASE_URL", "https://api.quantdata.us/v1").rstrip("/")
BENZINGA_API_KEY = os.getenv("BENZINGA_API_KEY", "").strip()
# If Benzinga is subscribed through Massive/Polygon, do not call api.benzinga.com directly.
# Valid values: "massive"/"polygon" or "direct". Default keeps production quiet.
BENZINGA_SOURCE = os.getenv("BENZINGA_SOURCE", "massive").strip().lower()
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
WEBHOOK_SECRET = (os.getenv("TV_WEBHOOK_SECRET") or os.getenv("WEBHOOK_SECRET") or os.getenv("TRADINGVIEW_SECRET") or "").strip()
SIGNAL_TTL_SECONDS = int(os.getenv("SIGNAL_TTL_SECONDS", "360"))
# Entry alerts are refused this long after their bar closed.
TV_MAX_BAR_AGE_SECONDS = float(os.getenv("TV_MAX_BAR_AGE_SECONDS", "120"))
# During RTH, options flow older than this cannot approve a trade side.
FLOW_MAX_AGE_SECONDS = float(os.getenv("FLOW_MAX_AGE_SECONDS", "180"))
ASSISTANT_TICKER = os.getenv("ASSISTANT_TICKER", "SPX").strip().upper()
ASSISTANT_SIGNAL_VALID_SECONDS = int(os.getenv("ASSISTANT_SIGNAL_VALID_SECONDS", str(SIGNAL_TTL_SECONDS)))
ASSISTANT_DEFAULT_RISK_POINTS = float(os.getenv("ASSISTANT_DEFAULT_RISK_POINTS", "6"))
ASSISTANT_TARGET1_R_MULT = float(os.getenv("ASSISTANT_TARGET1_R_MULT", "1.2"))
ASSISTANT_TARGET2_R_MULT = float(os.getenv("ASSISTANT_TARGET2_R_MULT", "2.0"))
ASSISTANT_STRIKE_STEP_SPX = int(os.getenv("ASSISTANT_STRIKE_STEP_SPX", "5"))
ASSISTANT_STRIKE_STEP_ETF = int(os.getenv("ASSISTANT_STRIKE_STEP_ETF", "1"))

ACCOUNT_SIZE = float(os.getenv("ACCOUNT_SIZE", "60000"))
MAX_RISK_PER_TRADE = float(os.getenv("MAX_RISK_PER_TRADE", "750"))
SCAN_INTERVAL_SECONDS = int(os.getenv("SCAN_INTERVAL_SECONDS", "300"))
MIN_FINAL_SCORE = float(os.getenv("MIN_FINAL_SCORE", "78"))
MIN_ALERT_SCORE = float(os.getenv("MIN_ALERT_SCORE", "85"))
PREBREAKOUT_DISTANCE_PCT = float(os.getenv("PREBREAKOUT_DISTANCE_PCT", "2.0"))
MIN_ACCUMULATION_SCORE = float(os.getenv("MIN_ACCUMULATION_SCORE", "68"))
DARK_POOL_ENDPOINT_ENABLED = os.getenv("DARK_POOL_ENDPOINT_ENABLED", "true").lower() == "true"
ORDER_FLOW_ENABLED = os.getenv("ORDER_FLOW_ENABLED", "true").lower() == "true"
DARK_POOL_LEVELS_ENABLED = os.getenv("DARK_POOL_LEVELS_ENABLED", "true").lower() == "true"
DARK_POOL_LEVELS_LOOKBACK_DAYS = int(os.getenv("DARK_POOL_LEVELS_LOOKBACK_DAYS", "10"))
QUANTDATA_NEWS_ENABLED = os.getenv("QUANTDATA_NEWS_ENABLED", "true").lower() == "true"
FLOW_DASHBOARD_TICKERS = [x.strip().upper() for x in os.getenv("FLOW_DASHBOARD_TICKERS", "SPY,QQQ,SPX").split(",") if x.strip()]
GEX_ENABLED = os.getenv("GEX_ENABLED", "true").lower() == "true"
MASSIVE_API_KEY = os.getenv("MASSIVE_API_KEY", POLYGON_API_KEY).strip()
MASSIVE_BASE_URL = os.getenv("MASSIVE_BASE_URL", "https://api.polygon.io").rstrip("/")
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "15"))
SEND_TELEGRAM = os.getenv("SEND_TELEGRAM", "true").lower() == "true"
RUN_SCANNER_ON_IMPORT = os.getenv("RUN_SCANNER_ON_IMPORT", "false").lower() == "true"
# APEX 7.6.0 — keep the institutional bus (STATE["last_result"]) warm from the
# scanner thread so premium/directional alerts fire even with no dashboard open.
# Gated to actionable sessions to avoid burning API calls overnight.
# Institutional OS composition is isolated from the scanner and web request workers.
# The scanner may opt in explicitly, but the safe Render default is disabled.
COMPOSE_IOS_IN_SCANNER = os.getenv("COMPOSE_IOS_IN_SCANNER", "false").lower() == "true"
IOS_COMPOSE_SESSIONS = {
    s.strip().upper() for s in
    os.getenv("IOS_COMPOSE_SESSIONS", "MARKET_OPEN,PREMARKET").split(",") if s.strip()
}
SCAN_WORKERS = int(os.getenv("SCAN_WORKERS", "8"))
BREAKER_MAX_FAILURES = int(os.getenv("BREAKER_MAX_FAILURES", "3"))
DB_PATH = os.getenv("DB_PATH", "apex_tracking.db")  # set to /data/apex_tracking.db on Render with a mounted disk
TRACKING_ENABLED = os.getenv("TRACKING_ENABLED", "true").lower() == "true"
TRACK_MAX_HOLD_DAYS = int(os.getenv("TRACK_MAX_HOLD_DAYS", "30"))  # mark unresolved trades EXPIRED after this many trading days
TRACK_MIN_SAMPLE = int(os.getenv("TRACK_MIN_SAMPLE", "10"))  # minimum resolved trades in a bucket before stats are shown

CORE_TICKERS = [
    "SPY", "QQQ", "NVDA", "TSLA", "META", "MSFT", "AAPL", "AMZN", "COIN", "AMD",
    "NFLX", "PLTR", "SMH", "QCOM", "AVGO", "MU", "CRM", "SHOP", "SNOW", "ARM", "ANET", "NET"
]
STATIC_TICKERS_EXTRA = [x.strip().upper() for x in os.getenv("STATIC_TICKERS_EXTRA", "").split(",") if x.strip()]
DYNAMIC_TICKERS_ENABLED = os.getenv("DYNAMIC_TICKERS_ENABLED", "true").lower() == "true"
MAX_DYNAMIC_TICKERS = int(os.getenv("MAX_DYNAMIC_TICKERS", "25"))

try:
    from engine.runtime_health import build_runtime_health as apex65_build_runtime_health
    APEX65_RUNTIME_HEALTH_AVAILABLE = True
except Exception as _runtime_health_err:
    apex65_build_runtime_health = None
    APEX65_RUNTIME_HEALTH_AVAILABLE = False
    print(f"APEX 65.2 runtime health import unavailable: {_runtime_health_err}", flush=True)

try:
    from engine.runtime_dependency_map import build_dependency_map as apex65_build_dependency_map
    APEX65_DEPENDENCY_MAP_AVAILABLE = True
except Exception as _dependency_map_err:
    apex65_build_dependency_map = None
    APEX65_DEPENDENCY_MAP_AVAILABLE = False
    print(f"APEX 65.3 dependency map import unavailable: {_dependency_map_err}", flush=True)

try:
    from engine.runtime_consolidation import build_consolidation_audit as apex65_build_consolidation_audit
    APEX65_CONSOLIDATION_AUDIT_AVAILABLE = True
except Exception as _consolidation_audit_err:
    apex65_build_consolidation_audit = None
    APEX65_CONSOLIDATION_AUDIT_AVAILABLE = False
    print(f"APEX 65.5 consolidation audit import unavailable: {_consolidation_audit_err}", flush=True)

try:
    from engine.monday_readiness import build_monday_readiness as apex65_build_monday_readiness
    APEX65_MONDAY_READINESS_AVAILABLE = True
except Exception as _monday_readiness_err:
    apex65_build_monday_readiness = None
    APEX65_MONDAY_READINESS_AVAILABLE = False
    print(f"APEX 65.6 Monday readiness import unavailable: {_monday_readiness_err}", flush=True)

app = Flask(__name__)

# ── APEX access control — application-wide shared-secret auth ────────────────
# Every route (including /api/trade/spx/*) requires APEX_AUTH_TOKEN via header
# (X-APEX-KEY / Authorization: Bearer) or the /login session cookie. Exempt:
# /health, /login, /logout, /static/*, /tv_signal (own HMAC), /favicon.ico.
# Fail-closed: token unset => 503 on every non-exempt route. See engine/auth.py.
try:
    from engine.auth import install_auth
    install_auth(app)
    AUTH_LAYER_AVAILABLE = True
except Exception as _auth_err:
    AUTH_LAYER_AVAILABLE = False
    print(f"FATAL: auth layer failed to install: {_auth_err}", flush=True)
    raise  # never boot open — an unauthenticated deploy is worse than no deploy

# APEX 65.2 — in-process component telemetry. This records the outcome of
# critical intelligence reads without invoking those engines from diagnostics.
_APEX65_COMPONENT_HEALTH_LOCK = threading.RLock()
_APEX65_COMPONENT_HEALTH = {
    "market_memory": {"state": "HEALTHY", "detail": "Available; awaiting runtime evaluation.", "last_checked_at": None, "fallback_used": False},
    "cross_asset_intelligence": {"state": "HEALTHY", "detail": "Available; awaiting runtime evaluation.", "last_checked_at": None, "fallback_used": False},
    "strategy_orchestration": {"state": "HEALTHY", "detail": "Available; awaiting runtime evaluation.", "last_checked_at": None, "fallback_used": False},
}

def _apex65_record_component_health(component, state, *, detail="", fallback_used=False, error_type=None):
    row = {
        "state": str(state or "UNAVAILABLE").upper(),
        "detail": str(detail or ""),
        "last_checked_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "fallback_used": bool(fallback_used),
    }
    if error_type:
        row["error_type"] = str(error_type)
    with _APEX65_COMPONENT_HEALTH_LOCK:
        _APEX65_COMPONENT_HEALTH[str(component)] = row

def _apex65_component_health_snapshot():
    with _APEX65_COMPONENT_HEALTH_LOCK:
        return {k: dict(v) for k, v in _APEX65_COMPONENT_HEALTH.items()}

# APEX 65.0 — request correlation and runtime observability.
@app.before_request
def apex65_request_context():
    incoming = str(request.headers.get("X-Request-ID") or "").strip()[:96]
    g.apex_request_id = incoming or f"APEX-{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8].upper()}"
    g.apex_request_started = time.perf_counter()

@app.after_request
def apex65_request_observability(response):
    request_id = getattr(g, "apex_request_id", "")
    started = getattr(g, "apex_request_started", None)
    if request_id:
        response.headers["X-APEX-Request-ID"] = request_id
    if started is not None:
        elapsed_ms = max(0.0, (time.perf_counter() - started) * 1000.0)
        response.headers["X-APEX-Duration-Ms"] = f"{elapsed_ms:.1f}"
        if response.status_code >= 500:
            app.logger.error("APEX65 request failed id=%s method=%s path=%s status=%s duration_ms=%.1f",
                             request_id, request.method, request.path, response.status_code, elapsed_ms)
    return response

# APEX 40 — Institutional Workspace shell.  Dashboard HTML is decorated at
# response time so legacy pages keep their independent rendering logic while
# sharing one navigation, command palette, favorites, and breadcrumb layer.
_APEX41_SHELL_CSS = "/static/css/apex_workspace.css?v=42.0"
_APEX41_SHELL_JS = "/static/js/apex_workspace.js?v=42.0"

@app.after_request
def inject_apex41_workspace(response):
    try:
        if request.path.startswith(("/static/", "/api/", "/health", "/tv_signal")):
            return response
        content_type = str(response.headers.get("Content-Type", ""))
        if "text/html" not in content_type.lower() or response.direct_passthrough:
            return response
        html = response.get_data(as_text=True)
        if "apex_workspace.js" in html:
            return response
        if "</head>" in html:
            html = html.replace("</head>", f'<link rel="stylesheet" href="{_APEX41_SHELL_CSS}"></head>', 1)
        if "</body>" in html:
            html = html.replace("</body>", f'<script src="{_APEX41_SHELL_JS}" defer></script></body>', 1)
        response.set_data(html)
        response.headers.pop("Content-Length", None)
    except Exception as exc:
        print(f"APEX 40 workspace injection skipped: {exc}", flush=True)
    return response

APP_PROCESS_STARTED_AT = dt.datetime.now(dt.timezone.utc).isoformat()

@app.after_request
def add_no_cache_headers(response):
    """Keep Render/browser from serving stale dashboard JS/HTML during rapid APEX releases."""
    try:
        path = request.path or ""
        if path.startswith(("/api/", "/apex_os", "/chart", "/scanner", "/health")) or path == "/":
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
    except Exception:
        pass
    return response
SENT_ALERTS: set[str] = set()
SENT_ALERTS_LOCK = threading.Lock()
STATE_LOCK = threading.RLock()
SCAN_LOCK = threading.Lock()
SCANNER_START_LOCK = threading.Lock()
SCANNER_STARTED = False
TRADE_ASSISTANT_LOCK = threading.RLock()

# SCANNER_STATE: persists auction intelligence context across scan cycles.
# Tracks POC history, bar-level acceptance counters, signal log, and
# last valid ICI for carry-forward during early-session warm-up.
SCANNER_STATE: Dict[str, Any] = {
    "updated_at":             None,
    "last_scan_duration_seconds": None,
    "scan_in_progress":       False,
    "signal_log":             [],
    "last_valid_ici":         {},
    "bars_above_vah":         0,
    "bars_below_val":         0,
    "bars_above_poc":         0,
    "bars_below_poc":         0,
    "_bar_day":               None,
    # EIE history buffers (rolling 10-cycle window)
    "flow_history":           [],   # net_premium per scan cycle
    "delta_score_history":    [],   # ICI score per scan cycle
    "exec_score_history":     [],   # execution probability per cycle
}

TRADE_ASSISTANT_STATE: Dict[str, Any] = {
    "state": "WAITING",
    "message": "Waiting for Flow/GEX snapshot and Pine trigger",
    "last_signal": None,
    "last_decision": None,
    "updated_at": None,
    "updated_at_et": None,
}

# ---------------------------------------------------------------------------
# APEX 6.1.1 server-side confidence timeline
# Keeps an intraday memory of ICI/decision snapshots for replay/review.
# ---------------------------------------------------------------------------
CONFIDENCE_TIMELINE_LOCK = threading.RLock()
CONFIDENCE_TIMELINE_MAX_POINTS = int(os.getenv("CONFIDENCE_TIMELINE_MAX_POINTS", "240"))
CONFIDENCE_TIMELINE: Dict[str, List[Dict[str, Any]]] = {}


def _safe_confidence_value(result: Dict[str, Any]) -> float:
    ici_obj = result.get("ici") if isinstance(result.get("ici"), dict) else {}
    return round(safe_float(ici_obj.get("ici") or result.get("confidence") or result.get("confidence_pct"), 0.0), 1)


def _record_confidence_timeline_point(ticker: str, result: Dict[str, Any]) -> None:
    """Record a compact confidence/decision snapshot.

    This is intentionally server-side so the timeline survives page refreshes
    and can become the source for replay/review without relying on browser state.
    Duplicate consecutive points are skipped unless confidence, decision, price,
    or flow materially changes.
    """
    if not isinstance(result, dict):
        return
    t = (ticker or result.get("ticker") or ASSISTANT_TICKER or "SPX").upper()
    now_utc = dt.datetime.now(dt.timezone.utc)
    now_local = now_et()
    ribbon = result.get("ribbon") if isinstance(result.get("ribbon"), dict) else {}
    flow = result.get("flow") if isinstance(result.get("flow"), dict) else {}
    gamma = result.get("gamma_regime") if isinstance(result.get("gamma_regime"), dict) else {}
    ici_obj = result.get("ici") if isinstance(result.get("ici"), dict) else {}
    consensus = result.get("consensus") if isinstance(result.get("consensus"), dict) else {}
    execution = result.get("execution") if isinstance(result.get("execution"), dict) else {}
    point = {
        "ticker": t,
        "time": now_local.strftime("%H:%M:%S"),
        "time_et": now_local.strftime("%Y-%m-%d %H:%M:%S ET"),
        "timestamp": now_utc.isoformat(),
        "ici": _safe_confidence_value(result),
        "grade": result.get("grade"),
        "state": result.get("decision_state") or (result.get("decision") or {}).get("state") or result.get("recommendation") or "NO_TRADE",
        "recommendation": result.get("recommendation"),
        "readiness": result.get("readiness"),
        "price": ribbon.get("spx_price") or flow.get("stock_price"),
        "net_flow": ribbon.get("net_flow") or flow.get("net_premium"),
        "flow_momentum": ribbon.get("flow_momentum") or flow.get("flow_momentum"),
        "gamma_regime": gamma.get("regime_display") or gamma.get("regime_label"),
        "zero_gamma": ribbon.get("zero_gamma") or gamma.get("zero_gamma"),
        "consensus_direction": consensus.get("consensus_direction"),
        "signal_fresh": execution.get("signal_fresh"),
        "session": (result.get("session") or {}).get("session_state") or session_status(),
    }
    with CONFIDENCE_TIMELINE_LOCK:
        rows = CONFIDENCE_TIMELINE.setdefault(t, [])
        last = rows[-1] if rows else None
        if last:
            same_state = last.get("state") == point.get("state")
            same_ici = abs(safe_float(last.get("ici"), 0) - safe_float(point.get("ici"), 0)) < 0.2
            same_price = abs(safe_float(last.get("price"), 0) - safe_float(point.get("price"), 0)) < 0.05
            same_flow = abs(safe_float(last.get("net_flow"), 0) - safe_float(point.get("net_flow"), 0)) < 1000
            if same_state and same_ici and same_price and same_flow:
                return
        rows.append(point)
        if len(rows) > CONFIDENCE_TIMELINE_MAX_POINTS:
            del rows[:-CONFIDENCE_TIMELINE_MAX_POINTS]


def _confidence_timeline_payload(ticker: str) -> Dict[str, Any]:
    t = (ticker or ASSISTANT_TICKER or "SPX").upper()
    with CONFIDENCE_TIMELINE_LOCK:
        points = list(CONFIDENCE_TIMELINE.get(t, []))
    return {
        "ok": True,
        "version": VERSION,
        "ticker": t,
        "count": len(points),
        "points": points,
        "latest": points[-1] if points else None,
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "updated_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
    }


class CircuitBreaker:
    """Per-endpoint failure tracking so one dead/slow API can't stall an entire scan.

    Resets at the start of every scan cycle (transient outages get retried next
    cycle), but once an endpoint fails BREAKER_MAX_FAILURES times within the
    current cycle, further calls to it are skipped instantly (return neutral
    defaults) instead of burning a full network timeout per remaining ticker.
    """

    def __init__(self, max_failures: int = 3):
        self._lock = threading.Lock()
        self._max_failures = max_failures
        self._failures: Dict[str, int] = {}
        self._skipped: Dict[str, int] = {}

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._skipped.clear()

    def is_open(self, name: str) -> bool:
        with self._lock:
            return self._failures.get(name, 0) >= self._max_failures

    def record_failure(self, name: str) -> None:
        with self._lock:
            self._failures[name] = self._failures.get(name, 0) + 1

    def record_success(self, name: str) -> None:
        with self._lock:
            self._failures[name] = 0

    def record_skip(self, name: str) -> None:
        with self._lock:
            self._skipped[name] = self._skipped.get(name, 0) + 1

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "open_circuits": [n for n, c in self._failures.items() if c >= self._max_failures],
                "failure_counts": dict(self._failures),
                "skipped_calls": dict(self._skipped),
            }


BREAKER = CircuitBreaker(max_failures=BREAKER_MAX_FAILURES)

# APEX 69.10.7 — scanner completion truth.  Heartbeat activity and full-scan
# completion are separate lifecycle facts.  These counters are observational only
# and let the dedicated scanner process prove attempts, completions, failures and
# lock contention without treating background learning activity as a completed scan.
_SCAN_COMPLETION_RUNTIME: Dict[str, Any] = {
    "version": "69.10.7",
    "scan_attempts": 0,
    "scan_completed": 0,
    "scan_failures": 0,
    "scan_lock_skips": 0,
    "scheduler_lock_retries": 0,
    "last_attempt_at": None,
    "last_completed_at": None,
    "last_failure_at": None,
    "last_failure": None,
    "last_lock_skip_at": None,
    "last_lock_acquired_at": None,
    "last_lock_released_at": None,
    "last_duration_seconds": None,
    "last_result": "NOT_RUN",
    "last_scheduler_iteration_at": None,
    "last_post_scan_completed_at": None,
    "last_post_scan_duration_seconds": None,
    "last_scheduler_sleep_seconds": None,
    "freshness_budget_exhausted_cycles": 0,
    "scheduler_cycles_accounted": 0,
    "freshness_budget_exhausted_episodes": 0,
    "freshness_budget_exhausted_active": False,
    "last_freshness_exhausted_episode_at": None,
    "last_scheduler_cycle_duration_seconds": None,
    "last_post_scan_phase_durations_seconds": {},
    "post_scan_deferred_flow_cycles": 0,
    "post_scan_deferred_settlement_cycles": 0,
    "post_scan_deadline_seconds": None,
}

def scanner_completion_runtime_status() -> Dict[str, Any]:
    with STATE_LOCK:
        out = dict(_SCAN_COMPLETION_RUNTIME)
        out["scan_in_progress"] = bool(STATE.get("scan_in_progress"))
        out["scan_started_at"] = STATE.get("scan_started_at")
        out["scanner_thread_alive"] = bool(STATE.get("scanner_thread_alive"))
    return out

STATE: Dict[str, Any] = {
    "mode": VERSION,
    "updated_at": None,
    "updated_at_et": None,
    "session": "STARTING",
    "ideas": [],
    "scan_debug": [],
    "last_scan_status": f"Starting APEX {VERSION} scanner...",
    "last_error": None,
    "scan_in_progress": False,
    "scan_started_at": None,
    "last_scan_duration_seconds": None,
    "circuit_breaker": {"open_circuits": [], "failure_counts": {}, "skipped_calls": {}},
    "data_sources": {
        "polygon": bool(POLYGON_API_KEY),
        "quantdata": bool(QUANTDATA_API_KEY),
        "benzinga": bool(BENZINGA_API_KEY),
        "telegram": bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID),
    },
}


def now_et() -> dt.datetime:
    return dt.datetime.now(EASTERN)


# NYSE/Nasdaq full-day closures. Equity options (SPX/SPXW) do not trade on these
# days, so there is no live options flow — the dashboard must read CLOSED, not
# AFTER_HOURS. Keyed by ISO date. Update annually.
US_MARKET_HOLIDAYS = frozenset({
    # 2026
    "2026-01-01",  # New Year's Day
    "2026-01-19",  # Martin Luther King Jr. Day
    "2026-02-16",  # Washington's Birthday (Presidents' Day)
    "2026-04-03",  # Good Friday
    "2026-05-25",  # Memorial Day
    "2026-06-19",  # Juneteenth
    "2026-07-03",  # Independence Day (observed — July 4 is a Saturday)
    "2026-09-07",  # Labor Day
    "2026-11-26",  # Thanksgiving Day
    "2026-12-25",  # Christmas Day
    # 2027
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
    "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
})


def is_market_holiday(n: Optional[dt.datetime] = None) -> bool:
    """True if the given ET datetime falls on a full-day US equity market holiday."""
    n = n or now_et()
    return n.strftime("%Y-%m-%d") in US_MARKET_HOLIDAYS


def session_status() -> str:
    """Returns the current market session state string.

    States:
      MARKET_OPEN     — RTH 9:30–16:00 ET, Mon–Fri (non-holiday)
      PREMARKET       — 4:00–9:30 ET, Mon–Fri (non-holiday)
      AFTER_HOURS     — 16:00–18:00 ET, Mon–Fri (ES still trading)
      OVERNIGHT       — 18:00 ET Mon–Fri through 4:00 ET next day, or Sun 18:00+
      CLOSED          — Saturday, Sunday before 18:00 ET, or a market holiday
    """
    n = now_et()
    wd = n.weekday()       # 0=Mon … 6=Sun
    minutes = n.hour * 60 + n.minute

    # Full-day market holiday — no equity/options session regardless of weekday
    if is_market_holiday(n):
        return "CLOSED"

    # Saturday — fully closed
    if wd == 5:
        return "CLOSED"

    # Sunday — ES opens at 18:00 ET
    if wd == 6:
        return "OVERNIGHT" if minutes >= 18 * 60 else "CLOSED"

    # SPX session is decided by canonical exchange calendar, not fixed 16:00.
    from engine.canonical_market_calendar import session_schedule, rth_open
    schedule = session_schedule(n)
    if not schedule["calendar_supported"]:
        return "CLOSED"
    if rth_open(n):
        return "MARKET_OPEN"
    if 4 * 60 <= minutes < 9 * 60 + 30:
        return "PREMARKET"
    close_h, close_m = map(int, (schedule["close_et"] or "00:00").split(":"))
    if schedule["trading_day"] and close_h * 60 + close_m <= minutes < 18 * 60:
        return "AFTER_HOURS"
    # 18:00 ET through midnight / 00:00–04:00 ET next day
    return "OVERNIGHT"


def _next_rth_open() -> str:
    """Return the next RTH open time as a human-readable string."""
    n = now_et()
    wd = n.weekday()
    minutes = n.hour * 60 + n.minute
    open_min = 9 * 60 + 30

    # If today is a weekday and we haven't opened yet
    if wd < 5 and minutes < open_min:
        mins_left = open_min - minutes
        if mins_left < 60:
            return f"Today 9:30 AM ET (~{mins_left}m)"
        return f"Today 9:30 AM ET (~{mins_left // 60}h {mins_left % 60}m)"

    # Find next weekday
    days_ahead = 1
    while True:
        next_wd = (wd + days_ahead) % 7
        if next_wd < 5:  # Mon–Fri
            if days_ahead == 1:
                return "Tomorrow 9:30 AM ET"
            day_name = ["Mon","Tue","Wed","Thu","Fri","Sat","Sun"][next_wd]
            return f"{day_name} 9:30 AM ET"
        days_ahead += 1
        if days_ahead > 7:
            return "Monday 9:30 AM ET"


def system_mode(session: Optional[str] = None) -> Dict[str, Any]:
    """Canonical operator-facing system mode.

    Collapses the internal session states into four labels a trader can trust at
    a glance, each with a plain-English message and whether live SPX options flow
    is expected. This is the single source of truth for the header pill and the
    server-rendered status banner (so the first paint is meaningful before JS).

      LIVE      — RTH open. Live SPX options flow.
      PRE-RTH   — Pre-market on a trading day. Building next-session game plan.
      OVERNIGHT — Post-close / futures session. Cash closed, ES trading.
      CLOSED    — Weekend or market holiday. No session imminent.
    """
    session = session or session_status()
    next_open = _next_rth_open()

    if session == "MARKET_OPEN":
        mode, flow_live = "LIVE", True
        title = "LIVE — RTH SESSION"
        message = "Live SPX options flow. Real-time institutional read."
    elif session == "PREMARKET":
        mode, flow_live = "PRE-RTH", False
        title = "PRE-RTH — PRE-MARKET"
        message = ("Pre-market. Building the next-session game plan. "
                   "No live SPX options flow yet.")
    elif session in ("AFTER_HOURS", "OVERNIGHT"):
        mode, flow_live = "OVERNIGHT", False
        title = "OVERNIGHT — REVIEW MODE"
        message = ("Cash market closed, ES futures trading. No live SPX options "
                   "flow. Showing last profile and next-session game plan.")
    else:  # CLOSED
        mode, flow_live = "CLOSED", False
        holiday = is_market_holiday()
        title = "CLOSED — MARKET HOLIDAY" if holiday else "CLOSED — WEEKEND"
        message = ("Market closed" + (" for the holiday" if holiday else "") +
                   ". No live SPX options flow. Showing last profile and "
                   "next-session game plan.")

    return {
        "mode":       mode,               # LIVE | PRE-RTH | OVERNIGHT | CLOSED
        "session":    session,            # underlying internal session state
        "flow_live":  flow_live,          # is live SPX options flow expected?
        "title":      title,
        "message":    message,
        "next_rth":   next_open,
        "pill_class": "sess-open" if mode == "LIVE" else (
                      "sess-closed" if mode == "CLOSED" else "sess-pre"),
        "is_holiday": is_market_holiday(),
    }


def _build_market_status_panel(session: str) -> Dict[str, Any]:
    """Build the market status panel dict for the API and UI banner."""
    n = now_et()
    minutes = n.hour * 60 + n.minute
    wd = n.weekday()

    # ES futures: open Sun 18:00 – Fri 17:00 ET (with brief maintenance)
    es_open = session in ("MARKET_OPEN", "PREMARKET", "AFTER_HOURS", "OVERNIGHT")

    # SPX cash: RTH only
    spx_open = session == "MARKET_OPEN"

    # Options flow: available during RTH and shortly after
    flow_status = (
        "LIVE"     if spx_open else
        "LIMITED"  if session in ("PREMARKET", "AFTER_HOURS") else
        "OVERNIGHT" if session == "OVERNIGHT" else
        "CLOSED"
    )

    # Scanner mode
    scanner_mode = (
        "Live Scan"        if spx_open else
        "Pre-Session Prep" if session == "PREMARKET" else
        "Overnight Monitor" if session == "OVERNIGHT" else
        "Historical Mode"
    )

    # Story engine mode
    story_mode = (
        "Live Analysis"        if spx_open else
        "Pre-Session Analysis" if session in ("PREMARKET", "OVERNIGHT") else
        "Post-Session Review"  if session == "AFTER_HOURS" else
        "Closed"
    )

    next_open = _next_rth_open()

    status_items = [
        {
            "label": "ES Futures",
            "status": "OPEN" if es_open else "CLOSED",
            "detail": "Active overnight session" if session == "OVERNIGHT" else ("Live" if es_open else "Closed"),
            "color":  "green" if es_open else "red",
        },
        {
            "label": "SPX Cash",
            "status": "OPEN" if spx_open else "CLOSED",
            "detail": "9:30–16:00 ET" if spx_open else f"Opens: {next_open}",
            "color":  "green" if spx_open else "red",
        },
        {
            "label": "Options Flow",
            "status": flow_status,
            "detail": "QuantData live" if spx_open else ("Low volume pre-market" if session == "PREMARKET" else "Cash market closed"),
            "color":  "green" if spx_open else "amber" if flow_status in ("LIMITED", "OVERNIGHT") else "red",
        },
        {
            "label": "Scanner",
            "status": scanner_mode,
            "detail": ("Scanning for live setups" if spx_open
                       else "Pre-market monitor — SPY/QQQ/ES live" if session == "PREMARKET"
                       else "Historical analysis mode"),
            "color":  "green" if spx_open else "amber",
        },
        {
            "label": "Story Engine",
            "status": story_mode,
            "detail": "Real-time institutional read" if spx_open else "Pre-session game plan",
            "color":  "green" if spx_open else "amber",
        },
    ]

    # Overall banner level
    if spx_open:
        level = "GREEN"
        title = "MARKET OPEN — LIVE MODE"
        message = "All engines active. Entries require flow alignment and Pine confirmation."
    elif session == "PREMARKET":
        mins_left = max(0, (9 * 60 + 30) - minutes)
        level = "AMBER"
        title = "PRE-MARKET — GAME PLAN MODE"
        message = f"Cash market opens in ~{mins_left}m. Use ES and overnight data to build your opening bias. No entries until RTH open and Pine confirmation."
    elif session == "OVERNIGHT":
        level = "AMBER"
        title = "OVERNIGHT SESSION — MONITOR MODE"
        message = f"ES futures active. Monitoring overnight structure relative to Friday's levels. Next RTH open: {next_open}."
    elif session == "AFTER_HOURS":
        level = "AMBER"
        title = "AFTER HOURS — REVIEW MODE"
        message = "Cash market closed. Reviewing today's session. ES still trading — monitoring for overnight positioning."
    else:
        level = "RED"
        title = "MARKET CLOSED"
        message = f"All cash markets closed. ES opens Sunday 18:00 ET. Next RTH: {next_open}."

    return {
        "session":      session,
        "level":        level,
        "title":        title,
        "message":      message,
        "next_rth":     next_open,
        "es_open":      es_open,
        "spx_open":     spx_open,
        "flow_status":  flow_status,
        "scanner_mode": scanner_mode,
        "story_mode":   story_mode,
        "items":        status_items,
        "updated_at":   n.strftime("%H:%M:%S ET"),
    }


def market_session_context() -> Dict[str, Any]:
    """Session-aware guidance for the Trade Assistant and Story Engine."""
    status = session_status()
    n = now_et()
    minutes = n.hour * 60 + n.minute
    open_minutes = 9 * 60 + 30
    panel = _build_market_status_panel(status)

    base = {
        "session_state":       status,
        "is_tradeable_session": status == "MARKET_OPEN",
        "market_status":       panel,
    }

    if status == "MARKET_OPEN":
        return {**base,
            "banner_level": "GREEN",
            "banner_title": panel["title"],
            "banner_message": panel["message"],
            "assistant_mode": "LIVE_TRADE_ASSISTANT",
        }
    if status == "PREMARKET":
        mins_to_open = max(0, open_minutes - minutes)
        return {**base,
            "minutes_to_open": mins_to_open,
            "banner_level": "YELLOW",
            "banner_title": panel["title"],
            "banner_message": panel["message"],
            "assistant_mode": "GAME_PLAN",
        }
    if status == "OVERNIGHT":
        return {**base,
            "banner_level": "YELLOW",
            "banner_title": panel["title"],
            "banner_message": panel["message"],
            "assistant_mode": "OVERNIGHT_MONITOR",
        }
    if status == "AFTER_HOURS":
        return {**base,
            "banner_level": "YELLOW",
            "banner_title": panel["title"],
            "banner_message": panel["message"],
            "assistant_mode": "REVIEW_PREP",
        }
    return {**base,
        "banner_level": "RED",
        "banner_title": panel["title"],
        "banner_message": panel["message"],
        "assistant_mode": "CLOSED_GAME_PLAN",
    }


def last_market_date(max_lookback: int = 8) -> dt.date:
    d = now_et().date()
    if session_status() in {"PREMARKET", "AFTER_HOURS", "CLOSED"}:
        d -= dt.timedelta(days=1)
    for _ in range(max_lookback):
        if d.weekday() < 5:
            return d
        d -= dt.timedelta(days=1)
    return now_et().date()


def safe_float(x: Any, default: float = 0.0) -> float:
    try:
        if x is None:
            return default
        return float(x)
    except Exception:
        return default


# _sf: short alias for safe_float, used throughout engine injection blocks
_sf = safe_float

def safe_get_json(url: str, params: Optional[dict] = None, headers: Optional[dict] = None, timeout: Optional[int] = None) -> Optional[dict]:
    params = dict(params or {})
    if "polygon.io" in url and POLYGON_API_KEY:
        # APEX 69.5.2: preserve an explicit caller-supplied provider key.
        # The prior assignment silently replaced MASSIVE_API_KEY on polygon.io
        # compatibility hosts, which could downgrade futures entitlements.
        params.setdefault("apiKey", POLYGON_API_KEY)
    try:
        r = requests.get(url, params=params, headers=headers or {}, timeout=timeout or REQUEST_TIMEOUT)
        if r.status_code != 200:
            print(_redact(f"GET {url} failed HTTP {r.status_code}: {r.text[:180]}"), flush=True)
            return None
        return r.json()
    except Exception as e:
        print(_redact(f"GET {url} exception: {e}"), flush=True)
        return None


def safe_get_json_diagnostic(url: str, params: Optional[dict] = None, headers: Optional[dict] = None, timeout: Optional[int] = None) -> dict:
    """Return provider JSON plus bounded, secret-free HTTP diagnostics.

    APEX 69.5.2 uses this only for provider observability. Query strings, API
    keys, response bodies, and headers are never returned or persisted.
    """
    params = dict(params or {})
    if "polygon.io" in url and POLYGON_API_KEY:
        params.setdefault("apiKey", POLYGON_API_KEY)
    parsed = urlparse(url)
    host = parsed.netloc
    try:
        r = requests.get(url, params=params, headers=headers or {}, timeout=timeout or REQUEST_TIMEOUT)
        content_type = str(r.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        body_len = len(r.content or b"")
        payload = None
        json_error = None
        try:
            parsed_json = r.json()
            if isinstance(parsed_json, dict):
                payload = parsed_json
            else:
                json_error = "JSON_TOP_LEVEL_NOT_OBJECT"
        except Exception as exc:
            json_error = type(exc).__name__
        kind = "JSON" if payload is not None else ("EMPTY" if body_len == 0 else ("HTML" if "html" in content_type else "NON_JSON"))
        err_code = None
        err_message = None
        if isinstance(payload, dict):
            err_code = payload.get("code") or payload.get("error_code") or payload.get("status")
            err_message = payload.get("error") or payload.get("message") or payload.get("detail")
        return {
            "__apex_provider_response__": True,
            "payload": payload,
            "diagnostics": {
                "provider_http_status": int(r.status_code),
                "provider_content_type": content_type or None,
                "provider_response_bytes": int(body_len),
                "provider_response_kind": kind,
                "provider_json_parse_error": json_error,
                "provider_error_code": str(err_code)[:120] if err_code is not None else None,
                "provider_error_message": str(err_message)[:240] if err_message is not None else None,
                "provider_request_host": host,
            },
        }
    except Exception as exc:
        return {
            "__apex_provider_response__": True,
            "payload": None,
            "diagnostics": {
                "provider_http_status": None,
                "provider_content_type": None,
                "provider_response_bytes": 0,
                "provider_response_kind": "TRANSPORT_ERROR",
                "provider_json_parse_error": None,
                "provider_error_code": type(exc).__name__,
                "provider_error_message": _redact(exc)[:240],
                "provider_request_host": host,
            },
        }


def safe_post_json(url: str, payload: dict, headers: Optional[dict] = None, timeout: Optional[int] = None) -> Optional[dict]:
    try:
        r = requests.post(url, json=payload, headers=headers or {}, timeout=timeout or REQUEST_TIMEOUT)
        if r.status_code != 200:
            print(_redact(f"POST {url} failed HTTP {r.status_code}: {r.text[:180]}"), flush=True)
            return None
        return r.json()
    except Exception as e:
        print(_redact(f"POST {url} exception: {e}"), flush=True)
        return None



def normalize_index_level(value: Any, reference_price: Optional[float], ticker: str = "SPX") -> Optional[float]:
    """Backward-compatible wrapper around APEX 6.0.1 index normalizer."""
    if normalize_index_level_v6 is not None:
        return normalize_index_level_v6(value, ticker=ticker, reference_price=reference_price)
    v = safe_float(value, 0.0)
    ref = safe_float(reference_price, 0.0)
    if v <= 0:
        return None
    t = (ticker or "").upper()
    index_like = t in {"SPX", "SPXW", "I:SPX", "$SPX", "ES", "ES1!", "/ES"} or ref >= 1000
    if not index_like:
        return round(v, 2)
    if ref >= 1000:
        for _ in range(6):
            if v >= ref * 0.45:
                break
            v *= 10.0
        for _ in range(6):
            if v <= ref * 2.20:
                break
            v /= 10.0
        return round(v, 2)
    if v < 100:
        v *= 100.0
    elif v < 1000:
        v *= 10.0
    return round(v, 2)

def normalize_gamma_levels(levels: Dict[str, Any], reference_price: Optional[float], ticker: str = "SPX") -> Dict[str, Any]:
    """Return gamma levels normalized to the displayed instrument price scale."""
    out = dict(levels or {})
    ref = safe_float(reference_price or out.get("stock_price"), 0.0)
    for key in ("stock_price", "call_wall", "put_wall", "zero_gamma", "gammaFlip", "callWall", "putWall"):
        if key in out and out.get(key) is not None:
            nv = normalize_index_level(out.get(key), ref or reference_price, ticker)
            if nv is not None:
                out[key] = nv
    out["gamma_scale_diagnostics"] = {
        "reference_price": ref or reference_price,
        "ticker": ticker,
        "normalization": "power_of_10_only",
    }
    return out

def ema(values: List[float], period: int) -> Optional[float]:
    vals = [safe_float(v) for v in values if v is not None]
    if len(vals) < period:
        return None
    k = 2 / (period + 1)
    e = sum(vals[:period]) / period
    for v in vals[period:]:
        e = v * k + e * (1 - k)
    return e


def rsi(values: List[float], period: int = 14) -> Optional[float]:
    if len(values) <= period:
        return None
    gains, losses = [], []
    for i in range(1, len(values)):
        diff = values[i] - values[i - 1]
        gains.append(max(diff, 0))
        losses.append(abs(min(diff, 0)))
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def rel_volume(volumes: List[float], period: int = 20) -> float:
    if len(volumes) < period + 1:
        return 1.0
    avg = sum(volumes[-period - 1:-1]) / period
    return volumes[-1] / avg if avg else 1.0


def atr(bars: List[dict], period: int = 14) -> Optional[float]:
    if len(bars) < period + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        h = safe_float(bars[i].get("h"))
        l = safe_float(bars[i].get("l"))
        pc = safe_float(bars[i - 1].get("c"))
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs[-period:]) / period




def polygon_bar_ticker(ticker: str) -> str:
    """Return the Polygon ticker used for historical bars.

    SPX cash index must be requested as I:SPX on Polygon. Keeping this
    mapping centralized prevents the OS engines from getting empty bars while
    the chart endpoint has valid SPX candles.
    """
    t = (ticker or "").upper().strip()
    if t in {"SPX", "$SPX", "SPXW"}:
        return "I:SPX"
    if t in {"BPSPX", "$BPSPX", "I:BPSPX"}:
        return "I:BPSPX"
    return ticker


def refresh_bpspx_observation() -> bool:
    """Refresh the canonical BPSPX feed from Polygon when available.

    TradingView breadth alerts remain a supported secondary source. No SPX
    price proxy is ever synthesized when the real breadth index is unavailable.
    """
    try:
        bars = get_daily_bars("BPSPX", days=12)
        valid = [b for b in bars if 0 <= safe_float(b.get("c"), -1) <= 100]
        if not valid:
            return False
        closes = [safe_float(b.get("c")) for b in valid[-100:]]
        latest = valid[-1]
        observed_at = dt.datetime.fromtimestamp(
            safe_float(latest.get("t")) / 1000.0, tz=dt.timezone.utc
        ).isoformat() if safe_float(latest.get("t")) > 0 else dt.datetime.now(dt.timezone.utc).isoformat()
        with STATE_LOCK:
            SCANNER_STATE["bpspx"] = closes[-1]
            SCANNER_STATE["bpspx_previous"] = closes[-2] if len(closes) > 1 else None
            SCANNER_STATE["bpspx_history"] = closes
            SCANNER_STATE["bpspx_observed_at"] = observed_at
            SCANNER_STATE["bpspx_source"] = "polygon_i_bpspx"
        return True
    except Exception as exc:
        print(f"BPSPX refresh unavailable (fail-closed): {exc}", flush=True)
        return False


_BPSPX_REFRESH_LOCK = threading.Lock()
_BPSPX_REFRESH_IN_FLIGHT = False
_BPSPX_LAST_REFRESH_ATTEMPT = 0.0
_BPSPX_REFRESH_INTERVAL_SECONDS = max(60, int(os.getenv("BPSPX_REFRESH_INTERVAL_SECONDS", "300")))


def schedule_bpspx_refresh() -> bool:
    """Schedule a throttled breadth refresh without blocking dashboard requests."""
    global _BPSPX_REFRESH_IN_FLIGHT, _BPSPX_LAST_REFRESH_ATTEMPT
    now_mono = time.monotonic()
    with _BPSPX_REFRESH_LOCK:
        if (_BPSPX_REFRESH_IN_FLIGHT or
                now_mono - _BPSPX_LAST_REFRESH_ATTEMPT < _BPSPX_REFRESH_INTERVAL_SECONDS):
            return False
        _BPSPX_REFRESH_IN_FLIGHT = True
        _BPSPX_LAST_REFRESH_ATTEMPT = now_mono

    def _worker() -> None:
        global _BPSPX_REFRESH_IN_FLIGHT
        try:
            refresh_bpspx_observation()
        finally:
            with _BPSPX_REFRESH_LOCK:
                _BPSPX_REFRESH_IN_FLIGHT = False

    threading.Thread(target=_worker, name="apex-bpspx-refresh", daemon=True).start()
    return True

def get_daily_bars(ticker: str, days: int = 320) -> List[dict]:
    end = now_et().date()
    start = end - dt.timedelta(days=days * 2)
    polygon_ticker = polygon_bar_ticker(ticker)
    url = f"https://api.polygon.io/v2/aggs/ticker/{polygon_ticker}/range/1/day/{start}/{end}"
    data = safe_get_json(url, params={"adjusted": "true", "sort": "asc", "limit": 5000}, timeout=20)
    return data.get("results", []) if data else []


def get_intraday_bars(ticker: str, multiplier: int = 5, limit_days: int = 3) -> List[dict]:
    today = now_et().date()
    end   = today + dt.timedelta(days=7)   # future end so closed-market sessions are included
    start = today - dt.timedelta(days=max(limit_days * 3, 10))
    polygon_ticker = polygon_bar_ticker(ticker)
    url = f"https://api.polygon.io/v2/aggs/ticker/{polygon_ticker}/range/{multiplier}/minute/{start}/{end}"
    # Polygon's limit counts underlying MINUTE bars, not returned bars. With an
    # ascending sort, 5,000 silently cut off the newest sessions for any symbol
    # that trades extended hours.
    data = safe_get_json(url, params={"adjusted": "true", "sort": "asc", "limit": 50000}, timeout=15)
    return data.get("results", []) if data else []


# Seconds since the last bar closed, during RTH. Index bars are real time; the
# equity limit leaves room for a 15-minute delayed stock plan.
INDEX_MAX_BAR_AGE_SECONDS = 120
EQUITY_MAX_BAR_AGE_SECONDS = 1500


def get_live_intraday_bars(ticker: str, multiplier: int = 5, limit_days: int = 3) -> List[dict]:
    """Intraday bars for live decisions; returns [] when the feed is stale in RTH.

    Graders that need history keep using get_intraday_bars directly.
    """
    bars = get_intraday_bars(ticker, multiplier, limit_days)
    if not bars or session_status() != "MARKET_OPEN":
        return bars
    now = now_et()
    limit = INDEX_MAX_BAR_AGE_SECONDS if polygon_bar_ticker(ticker).startswith("I:") else EQUITY_MAX_BAR_AGE_SECONDS
    since_open = (now - now.replace(hour=9, minute=30, second=0, microsecond=0)).total_seconds()
    if since_open <= limit:
        return bars  # today's first bars may not have printed yet
    age = now.timestamp() - safe_float(bars[-1].get("t")) / 1000.0 - multiplier * 60
    if age > limit:
        print(f"STALE INTRADAY BARS {ticker}: last bar closed {age:.0f}s ago (limit {limit}s); ignored.", flush=True)
        return []
    return bars


def get_intraday_bars_for_date(ticker: str, session_date: str, multiplier: int = 1) -> List[dict]:
    """Fetch one exact session from the same Polygon aggregate feed used by the Morning Brief.

    A date-bounded request prevents Polygon's 5,000-row aggregate limit from
    truncating the newest session when a multi-week 1-minute window is queried.
    """
    target = dt.date.fromisoformat(str(session_date))
    polygon_ticker = polygon_bar_ticker(ticker)
    url = (
        f"https://api.polygon.io/v2/aggs/ticker/{polygon_ticker}/range/"
        f"{multiplier}/minute/{target}/{target}"
    )
    data = safe_get_json(
        url,
        params={"adjusted": "true", "sort": "asc", "limit": 5000},
        timeout=20,
    )
    return data.get("results", []) if data else []


def get_vix_price() -> Optional[float]:
    """Fetch the current VIX level. Uses the Polygon indices snapshot."""
    # Indices snapshot — works on Indices Advanced plan
    data = safe_get_json("https://api.polygon.io/v3/snapshot?ticker.any_of=I:VIX", timeout=10)
    if data:
        results = data.get("results") or []
        for r in results:
            val = safe_float((r.get("session") or {}).get("close") or
                             (r.get("session") or {}).get("previous_close"), 0.0)
            if val > 0:
                return val
    # No substitute: VIXY is an ETF share price, not a VIX level.
    return None


def get_breadth_score() -> Optional[float]:
    """
    Approximate breadth score from SPY vs IWM relative performance.
    IWM/SPY ratio above 20-day average = broad participation (score > 50).
    Not a real TICK/VOLD feed — an honest proxy from daily bars.
    """
    try:
        spy = get_daily_bars("SPY", days=30)
        iwm = get_daily_bars("IWM", days=30)
        if len(spy) < 22 or len(iwm) < 22:
            return None
        spy_closes = [safe_float(b.get("c")) for b in spy]
        iwm_closes = [safe_float(b.get("c")) for b in iwm]
        # Current ratio vs 20-day average ratio
        current_ratio = iwm_closes[-1] / spy_closes[-1] if spy_closes[-1] else 1.0
        past_ratios = [iwm_closes[i] / spy_closes[i] for i in range(-21, -1) if spy_closes[i] > 0]
        avg_ratio = sum(past_ratios) / len(past_ratios) if past_ratios else current_ratio
        # Score 0-100: 50 = ratio at average, 100 = IWM strongly outperforming
        score = 50.0 + (current_ratio - avg_ratio) / avg_ratio * 200
        return round(max(0.0, min(100.0, score)), 1)
    except Exception:
        return None


def get_dynamic_tickers() -> List[str]:
    """Build a liquid, optionable universe without blindly chasing yesterday's largest movers."""
    base = list(dict.fromkeys(CORE_TICKERS + STATIC_TICKERS_EXTRA))
    if not DYNAMIC_TICKERS_ENABLED:
        return base
    date_to_use = last_market_date()
    url = f"https://api.polygon.io/v2/aggs/grouped/locale/us/market/stocks/{date_to_use}"
    data = safe_get_json(url, params={"adjusted": "true"}, timeout=25)
    if not data or "results" not in data:
        return base
    blocked = {"VXX", "UVXY", "SQQQ", "TQQQ", "SOXL", "SOXS", "SPXL", "SPXS"}
    candidates: List[Tuple[float, str]] = []
    for row in data.get("results", []):
        t = str(row.get("T", "")).upper().strip()
        if not t or "." in t or "-" in t or len(t) > 5 or t in blocked:
            continue
        o, c, h, l, v = [safe_float(row.get(k)) for k in ["o", "c", "h", "l", "v"]]
        if c < 20 or v < 3_000_000 or o <= 0:
            continue
        signed_change_pct = (c - o) / o
        abs_change_pct = abs(signed_change_pct)
        range_pct = (h - l) / c if c else 0
        dollar_volume = c * v
        # Avoid names that already made an extreme completed-session move. They can still qualify
        # through CORE_TICKERS, but the dynamic add-on should be earlier-watchlist oriented.
        if abs_change_pct > 0.075:
            continue
        if dollar_volume < 1_000_000_000 and range_pct < 0.018:
            continue
        liquidity_score = min(dollar_volume / 1_000_000_000, 12) * 2.0
        range_score = min(range_pct * 100, 6) * 1.5
        constructive_momentum = max(signed_change_pct, 0) * 45
        chase_penalty = max(abs_change_pct - 0.035, 0) * 120
        rank = liquidity_score + range_score + constructive_momentum - chase_penalty
        candidates.append((rank, t))
    candidates.sort(reverse=True)
    dynamic = [t for _, t in candidates[:MAX_DYNAMIC_TICKERS]]
    return list(dict.fromkeys(base + dynamic))


def technical_layer(ticker: str, daily: List[dict], intraday: List[dict]) -> Optional[Dict[str, Any]]:
    if len(daily) < 60:
        return None
    closes = [safe_float(x.get("c")) for x in daily]
    volumes = [safe_float(x.get("v")) for x in daily]
    price = closes[-1]
    prev_close = closes[-2] if len(closes) > 1 else price
    e8, e21, e50 = ema(closes, 8), ema(closes, 21), ema(closes, 50)
    e200 = ema(closes, 200) or e50
    current_rsi = rsi(closes, 14)
    current_atr = atr(daily, 14) or 0.0
    rv = rel_volume(volumes, 20)
    if not all([price, e8, e21, e50, e200, current_rsi]):
        return None

    bullish = price > e50 and e50 >= e200
    bearish = price < e50 and e50 <= e200
    direction = "CALL" if bullish else "PUT" if bearish else "NEUTRAL"

    score = 50.0
    notes: List[str] = []
    if bullish or bearish:
        score += 14
        notes.append("Trend stack aligned")
    if direction == "CALL" and price > e21:
        score += 8
        notes.append("Above EMA21")
    if direction == "PUT" and price < e21:
        score += 8
        notes.append("Below EMA21")
    if 45 <= current_rsi <= 68 and direction == "CALL":
        score += 8
        notes.append("RSI in bullish continuation range")
    elif 32 <= current_rsi <= 55 and direction == "PUT":
        score += 8
        notes.append("RSI in bearish continuation range")
    if rv >= 1.25:
        score += 10
        notes.append("Relative volume expansion")
    elif rv >= 1.05:
        score += 5
    if intraday:
        ic = [safe_float(x.get("c")) for x in intraday]
        ie8 = ema(ic, 8)
        ie21 = ema(ic, 21)
        if ie8 and ie21 and ((direction == "CALL" and ic[-1] > ie8 > ie21) or (direction == "PUT" and ic[-1] < ie8 < ie21)):
            score += 8
            notes.append("Intraday timing confirms")

    buy_low = e21 - max(current_atr * 0.25, price * 0.005)
    buy_high = e21 + max(current_atr * 0.35, price * 0.01)
    if direction == "PUT":
        buy_low = e21 - max(current_atr * 0.35, price * 0.01)
        buy_high = e21 + max(current_atr * 0.25, price * 0.005)
    if buy_low <= price <= buy_high:
        zone_status = "INSIDE BUY ZONE"
        distance_pct = 0.0
        score += 8
    elif direction == "CALL" and price < buy_low:
        distance_pct = (buy_low - price) / price * 100
        zone_status = f"BELOW BUY ZONE BY {distance_pct:.2f}%"
    elif direction == "CALL":
        distance_pct = (price - buy_high) / price * 100
        zone_status = f"ABOVE BUY ZONE BY {distance_pct:.2f}%"
        if distance_pct > 3:
            score -= 8
            notes.append("Extended above buy zone")
    elif direction == "PUT" and price > buy_high:
        distance_pct = (price - buy_high) / price * 100
        zone_status = f"ABOVE PUT ZONE BY {distance_pct:.2f}%"
    else:
        distance_pct = (buy_low - price) / price * 100
        zone_status = f"BELOW PUT ZONE BY {abs(distance_pct):.2f}%"
        if abs(distance_pct) > 3:
            score -= 8

    return {
        "price": round(price, 2), "prev_close": round(prev_close, 2), "ema8": round(e8, 2),
        "ema21": round(e21, 2), "ema50": round(e50, 2), "ema200": round(e200, 2),
        "rsi": round(current_rsi, 1), "atr": round(current_atr, 2), "rel_volume": round(rv, 2),
        "direction": direction, "technical_score": round(max(0, min(score, 100)), 1),
        "buy_zone_low": round(buy_low, 2), "buy_zone_high": round(buy_high, 2),
        "buy_zone_status": zone_status, "distance_to_buy_zone_pct": round(abs(distance_pct), 2),
        "technical_notes": notes,
    }


def rows_from_tool_response(data: Any) -> List[dict]:
    """Normalize tool responses into a list of row dictionaries."""
    if data is None:
        return []
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if not isinstance(data, dict):
        return []
    for key in ("results", "items", "rows", "articles", "news"):
        val = data.get(key)
        if isinstance(val, list):
            return [r for r in val if isinstance(r, dict)]
        if isinstance(val, dict):
            return [r for r in val.values() if isinstance(r, dict)]
    val = data.get("data")
    if isinstance(val, list):
        return [r for r in val if isinstance(r, dict)]
    if isinstance(val, dict):
        for key in ("items", "rows", "results"):
            nested = val.get(key)
            if isinstance(nested, list):
                return [r for r in nested if isinstance(r, dict)]
        return [r for r in val.values() if isinstance(r, dict)]
    return []


def _post_quantdata_session(path: str, payload: Dict[str, Any], headers: Dict[str, str]) -> Optional[dict]:
    """POST a session-scoped QuantData tool, asking for today during RTH.

    With no sessionDate the provider picks the session, which its docs describe
    as the latest COMPLETED one. If it refuses today's date, retry without it;
    the timestamp check in quantdata_flow_freshness then blocks old data.
    """
    url = f"{QUANTDATA_BASE_URL}{path}"
    if session_status() == "MARKET_OPEN":
        data = safe_post_json(url, {**payload, "sessionDate": now_et().date().isoformat()}, headers=headers, timeout=20)
        if data is not None:
            return data
    return safe_post_json(url, payload, headers=headers, timeout=20)


def _epoch_ms(value: Any) -> Optional[float]:
    """Return a plausible epoch-millisecond value, else None."""
    number = safe_float(value, 0.0)
    return number if 1e12 <= number < 1e14 else None


def _net_flow_latest_ms(data: Any) -> Optional[float]:
    """Newest bucket time; net-flow responses are keyed by bucket start in ms."""
    node = data.get("data") if isinstance(data, dict) else None
    stamps = [_epoch_ms(k) for k in node] if isinstance(node, dict) else []
    return max((x for x in stamps if x is not None), default=None)


def quantdata_flow_freshness(flow: Dict[str, Any], order: Dict[str, Any]) -> Dict[str, Any]:
    """Age of the older of the two flow feeds. Enforced only while RTH is open."""
    stamps = {"net_flow": flow.get("flow_data_ms"), "order_flow": order.get("order_flow_data_ms")}
    missing = [name for name, stamp in stamps.items() if not stamp]
    known = [stamp for stamp in stamps.values() if stamp]
    now_ms = dt.datetime.now(dt.timezone.utc).timestamp() * 1000.0
    age = round((now_ms - min(known)) / 1000.0, 1) if known else None
    if session_status() != "MARKET_OPEN":
        fresh, status = True, "NOT_ENFORCED_OUTSIDE_RTH"
    elif missing:
        fresh, status = False, "NO_TIMESTAMPED_DATA:" + ",".join(missing)
    elif age > FLOW_MAX_AGE_SECONDS:
        fresh, status = False, "STALE"
    else:
        fresh, status = True, "FRESH"
    return {"flow_data_fresh": fresh, "flow_data_status": status, "flow_data_age_seconds": age}


def quantdata_flow_layer(ticker: str) -> Dict[str, Any]:
    """QuantData options net-flow layer using /v1/options/tool/net-flow."""
    if not QUANTDATA_API_KEY:
        return {"flow_score": 50.0, "flow_status": "NEUTRAL - QUANTDATA NOT CONFIGURED", "flow_notes": ["Set QUANTDATA_API_KEY to enable live net-flow."], "call_premium": 0, "put_premium": 0, "call_ratio_pct": None}
    if BREAKER.is_open("quantdata_net_flow"):
        BREAKER.record_skip("quantdata_net_flow")
        return {"flow_score": 50.0, "flow_status": "NEUTRAL - CIRCUIT OPEN (repeated failures this scan)", "flow_notes": ["quantdata_net_flow skipped after repeated failures this scan cycle."], "call_premium": 0, "put_premium": 0, "call_ratio_pct": None}
    headers = {"Authorization": f"Bearer {QUANTDATA_API_KEY}", "Content-Type": "application/json"}
    payload = {"dataMode": "NET_PREMIUM", "filter": {"ticker": ticker}}
    data = _post_quantdata_session("/options/tool/net-flow", payload, headers)
    BREAKER.record_failure("quantdata_net_flow") if data is None else BREAKER.record_success("quantdata_net_flow")
    rows = rows_from_tool_response(data)
    call_sum = put_sum = 0.0
    for row in rows:
        call_sum += safe_float(row.get("callSum") or row.get("call_sum") or row.get("callPremium") or row.get("netCallPremium"))
        put_sum += abs(safe_float(row.get("putSum") or row.get("put_sum") or row.get("putPremium") or row.get("netPutPremium")))
    # QuantData's NET_PREMIUM dataMode returns callSum/putSum in cents, not dollars.
    call_sum /= 100.0
    put_sum /= 100.0
    total = abs(call_sum) + abs(put_sum)
    if total <= 0:
        return {"flow_score": 50.0, "flow_status": "NEUTRAL - NO FLOW RETURNED", "flow_notes": ["QuantData net-flow returned no usable rows."], "call_premium": 0, "put_premium": 0, "call_ratio_pct": None}
    call_ratio = abs(call_sum) / total * 100
    # Direction only. Size used to add up to 20 points, always toward CALL, so an
    # even split on a large SPX day scored 70 and met the CALL threshold. CALL and
    # PUT now both need about two thirds of premium on their side.
    bullish_score = max(0, min(100, 50 + (call_ratio - 50) * 1.2))
    notes = [f"QuantData net-flow call ratio {call_ratio:.0f}%", f"Net-flow total ${total:,.0f}", f"Rows analyzed: {len(rows)}"]
    status = "BULLISH NET FLOW" if bullish_score >= 65 else "BEARISH/PUT NET FLOW" if bullish_score <= 35 else "MIXED NET FLOW"
    return {"flow_data_ms": _net_flow_latest_ms(data), "flow_score": round(bullish_score, 1), "flow_status": status, "flow_notes": notes, "call_premium": round(call_sum, 0), "put_premium": round(put_sum, 0), "call_ratio_pct": round(call_ratio, 1)}


def quantdata_order_flow_layer(ticker: str) -> Dict[str, Any]:
    """QuantData consolidated order-flow layer using /v1/options/tool/order-flow/consolidated."""
    if not QUANTDATA_API_KEY or not ORDER_FLOW_ENABLED:
        return {"order_flow_score": 50.0, "order_flow_status": "NEUTRAL - ORDER FLOW NOT CONFIGURED", "order_flow_notes": ["Set QUANTDATA_API_KEY and ORDER_FLOW_ENABLED=true to enable consolidated order flow."], "sweep_count": 0, "large_trade_premium": 0}
    if BREAKER.is_open("quantdata_order_flow"):
        BREAKER.record_skip("quantdata_order_flow")
        return {"order_flow_score": 50.0, "order_flow_status": "NEUTRAL - CIRCUIT OPEN (repeated failures this scan)", "order_flow_notes": ["quantdata_order_flow skipped after repeated failures this scan cycle."], "sweep_count": 0, "large_trade_premium": 0}
    headers = {"Authorization": f"Bearer {QUANTDATA_API_KEY}", "Content-Type": "application/json"}
    payload = {"filter": {"ticker": ticker}, "size": 75, "sort": {"field": "tradeTime", "direction": "DESCENDING"}}
    data = _post_quantdata_session("/options/tool/order-flow/consolidated", payload, headers)
    BREAKER.record_failure("quantdata_order_flow") if data is None else BREAKER.record_success("quantdata_order_flow")
    rows = rows_from_tool_response(data)
    if not rows:
        return {"order_flow_score": 50.0, "order_flow_status": "NEUTRAL - NO ORDER FLOW ROWS", "order_flow_notes": ["QuantData consolidated order-flow returned no rows."], "sweep_count": 0, "large_trade_premium": 0}
    bull_premium = bear_premium = total_premium = 0.0
    sweep_count = block_count = 0
    for row in rows:
        premium = safe_float(row.get("premium") or row.get("notional") or row.get("totalPremium") or row.get("tradePremium") or row.get("value"))
        if premium <= 0:
            price = safe_float(row.get("price") or row.get("optionPrice") or row.get("tradePrice"))
            size = safe_float(row.get("size") or row.get("quantity") or row.get("contracts"))
            premium = price * size * 100 if price and size else 0.0
        total_premium += premium
        # Real QuantData fields (per /api/docs/endpoints/order-flow-consolidated):
        # tradeSideCode (e.g. ABOVE_ASK / AT_ASK / AT_BID / BELOW_BID), tradeConsolidationType
        # (SWEEP / BLOCK / SPLIT), contractType (CALL / PUT). The old code searched for
        # "side"/"sentiment"/"tradeSide"/"type" keys that don't exist on this endpoint, so
        # sweep/block counts were always 0 and direction silently fell back to contractType only.
        trade_side = str(row.get("tradeSideCode") or "").upper()
        consolidation_type = str(row.get("tradeConsolidationType") or "").upper()
        contract_type = str(row.get("contractType") or row.get("contract_type") or row.get("optionType") or "").upper()
        if consolidation_type == "SWEEP":
            sweep_count += 1
        if consolidation_type in ("BLOCK", "SPLIT"):
            block_count += 1
        # QuantData's sentiment rule: calls bought or puts sold are bullish; puts
        # bought or calls sold are bearish; mid-market prints have no direction.
        bought = trade_side in ("ABOVE_ASK", "ASK", "AT_ASK")
        sold = trade_side in ("BELOW_BID", "BID", "AT_BID")
        is_call, is_put = contract_type in ("CALL", "C"), contract_type in ("PUT", "P")
        if (bought and is_call) or (sold and is_put):
            bull_premium += premium
        elif (bought and is_put) or (sold and is_call):
            bear_premium += premium
    if total_premium <= 0:
        score = 50.0
    else:
        # Size and urgency amplify whichever direction the tape shows; they never
        # create one. 50 is neutral, 100 fully bullish, 0 fully bearish.
        imbalance = (bull_premium - bear_premium) / total_premium
        size_boost = min(total_premium / 3_000_000, 18)
        sweep_boost = min(sweep_count * 1.5 + block_count, 12)
        score = max(0, min(100, 50 + imbalance * (25 + size_boost + sweep_boost)))
    status = "BULLISH ORDER FLOW" if score >= 65 else "BEARISH ORDER FLOW" if score <= 35 else "MIXED ORDER FLOW"
    notes = [f"Consolidated premium ${total_premium:,.0f}", f"Sweeps {sweep_count}, blocks/splits {block_count}", f"Rows analyzed: {len(rows)}"]
    latest_ms = max((x for x in (_epoch_ms(r.get("tradeTime")) for r in rows) if x is not None), default=None)
    return {"order_flow_data_ms": latest_ms, "order_flow_score": round(score, 1), "order_flow_status": status, "order_flow_notes": notes, "sweep_count": sweep_count, "large_trade_premium": round(total_premium, 0)}



_GEX_FRESHNESS = GammaFreshness()


def quantdata_gex_layer(ticker: str) -> Dict[str, Any]:
    """APEX 6.0.1 QuantData gamma layer with raw → normalized → engine diagnostics."""
    empty = {
        "gex_score": 50.0,
        "gex_status": "NEUTRAL - GEX NOT CONFIGURED",
        "call_wall": None,
        "put_wall": None,
        "zero_gamma": None,
        "stock_price": None,
        "quality_flags": ["QUANTDATA_NOT_CONFIGURED"],
        "gex_notes": ["Set QUANTDATA_API_KEY and GEX_ENABLED=true to enable gamma exposure."],
        "diagnostics": None,
    }
    if not QUANTDATA_API_KEY or not GEX_ENABLED:
        return empty
    if BREAKER.is_open("quantdata_gex"):
        BREAKER.record_skip("quantdata_gex")
        return {**empty, "gex_status": "NEUTRAL - CIRCUIT OPEN", "quality_flags": ["QUANTDATA_GEX_CIRCUIT_OPEN"], "gex_notes": ["quantdata_gex skipped after repeated failures this scan cycle."]}

    headers = {"Authorization": f"Bearer {QUANTDATA_API_KEY}", "Content-Type": "application/json"}
    # SPXW maps to the same index options complex for dashboard purposes.
    qd_ticker = "SPX" if ticker.upper() in {"SPXW", "$SPX", "I:SPX"} else ticker.upper()
    payload = {"greekMode": "GAMMA", "representationMode": "RAW", "filter": {"ticker": qd_ticker}}
    data = safe_post_json(f"{QUANTDATA_BASE_URL}/options/tool/exposure-by-strike", payload, headers=headers, timeout=20)
    BREAKER.record_failure("quantdata_gex") if data is None else BREAKER.record_success("quantdata_gex")
    if data is None:
        return {**empty, "gex_status": "NEUTRAL - NO GEX RETURNED", "quality_flags": ["NO_GEX_RESPONSE"], "gex_notes": ["QuantData exposure-by-strike returned no usable response."]}

    if build_gamma_from_quantdata_response is not None:
        gamma = build_gamma_from_quantdata_response(data, qd_ticker)
        if qd_ticker == "SPX":
            live = _SPX_QUOTE.get(minute_bars=False) if "_SPX_QUOTE" in globals() else {}
            freshness = _GEX_FRESHNESS.check(data, gamma.get("stock_price"), live,
                                             market_open=session_status() == "MARKET_OPEN")
            if freshness["stale_reason"]:
                print(f"STALE GEX {qd_ticker}: {freshness['stale_reason']}", flush=True)
                return {**empty, **freshness, "gex_status": "NEUTRAL - STALE GEX",
                        "quality_flags": ["STALE_GEX"], "gex_notes": [freshness["stale_reason"]]}
            gamma.update(freshness)
        if observe_gamma_transition is not None and not has_request_context():
            try:
                gamma["gamma_transition"] = observe_gamma_transition(gamma, ticker=qd_ticker, source="QUANTDATA_EXPOSURE_BY_STRIKE")
            except Exception as exc:
                gamma["gamma_transition"] = {"status": "UNAVAILABLE", "transition_state": "UNAVAILABLE", "error": type(exc).__name__,
                                               "behavioral_authority": False, "execution_authority": False, "production_effect": "NONE"}
        elif observe_gamma_transition is not None:
            # HTTP read paths remain presentation-only; persisted transition state is scanner/background owned.
            gamma["gamma_transition"] = {"status": "COLLECTING", "transition_state": "COLLECTING",
                                           "behavioral_authority": False, "execution_authority": False, "production_effect": "NONE"}
        return gamma

    # Defensive fallback if the modular package did not import.
    return {**empty, "gex_status": "NEUTRAL - GAMMA ENGINE UNAVAILABLE", "quality_flags": ["APEX_601_ENGINE_IMPORT_FAILED"], "gex_notes": ["APEX 6.0.1 gamma module was not importable."]}

def flow_decision_gate(bias: str, net_premium: float, flow_score: float, order_flow_score: float, gex_score: float,
                       data_block_reason: Optional[str] = None) -> Dict[str, Any]:
    """Fast traffic-light decision gate for the Flow/GEX dashboard.

    This does not create a trade by itself. It approves or blocks the Pine signal side.
    Green = only trade the approved side. Yellow = reduce size / wait. Red = skip.
    """
    if data_block_reason:
        return {"decision": "NO TRADE", "decision_color": "RED", "approved_side": "NONE",
                "institutional_alignment": 0.0, "decision_reasons": [data_block_reason]}
    reasons: List[str] = []
    # Both scores are directional: 50 neutral, high bullish, low bearish.
    call_approved = (bias == "BULLISH" and net_premium > 0 and flow_score >= 70 and order_flow_score >= 65)
    put_approved = (bias == "BEARISH" and net_premium < 0 and flow_score <= 30 and order_flow_score <= 35)

    if call_approved:
        decision = "TRADE APPROVED - CALL"
        color = "GREEN"
        side = "CALL"
        reasons += ["Bullish flow bias", "Positive net premium", "Flow score >= 70", "Order flow confirms"]
    elif put_approved:
        decision = "TRADE APPROVED - PUT"
        color = "GREEN"
        side = "PUT"
        reasons += ["Bearish flow bias", "Negative net premium", "Put-side flow confirmed", "Order flow confirms"]
    else:
        # Caution only when the picture is close but incomplete. Mixed/negative with no approved side is a no-trade for speed.
        close_to_call = bias == "BULLISH" and net_premium > 0 and flow_score >= 60
        close_to_put = bias == "BEARISH" and net_premium < 0 and flow_score <= 40
        strong_order_only = (order_flow_score >= 70 and bias == "BULLISH") or (order_flow_score <= 30 and bias == "BEARISH")
        if close_to_call or close_to_put or strong_order_only:
            decision = "CAUTION"
            color = "YELLOW"
            side = "WAIT"
            reasons.append("Some alignment present, but not enough for a green approval")
        else:
            decision = "NO TRADE"
            color = "RED"
            side = "NONE"
            reasons.append("Institutional alignment is not strong enough")

        if bias == "MIXED":
            reasons.append("Bias is mixed")
        if flow_score < 70 and bias == "BULLISH":
            reasons.append("Flow score below CALL approval threshold")
        if flow_score > 30 and bias == "BEARISH":
            reasons.append("Put-side flow is not strong enough")
        if net_premium <= 0 and bias != "BEARISH":
            reasons.append("Net premium is not supportive for calls")
        if net_premium >= 0 and bias == "BEARISH":
            reasons.append("Net premium is not supportive for puts")
        if not ((bias == "BULLISH" and order_flow_score >= 65) or (bias == "BEARISH" and order_flow_score <= 35)):
            reasons.append("Order flow does not confirm the flow direction")

    # Simple 0-100 institutional alignment readout for faster visual decisions.
    if side == "CALL":
        alignment = min(100, max(0, flow_score * 0.55 + order_flow_score * 0.25 + (20 if net_premium > 0 else 0)))
    elif side == "PUT":
        put_flow_score = 100 - flow_score
        alignment = min(100, max(0, put_flow_score * 0.55 + (100 - order_flow_score) * 0.25 + (20 if net_premium < 0 else 0)))
    else:
        directional_component = flow_score if net_premium > 0 else (100 - flow_score if net_premium < 0 else 50)
        order_component = order_flow_score if net_premium > 0 else (100 - order_flow_score if net_premium < 0 else 50)
        alignment = min(100, max(0, directional_component * 0.45 + order_component * 0.25 + gex_score * 0.10))

    return {
        "decision": decision,
        "decision_color": color,
        "approved_side": side,
        "institutional_alignment": round(alignment, 1),
        "decision_reasons": reasons[:6],
    }




def normalize_signal_ticker(ticker: str) -> str:
    """Exact symbols only: SPXS and SPXU fall when SPX rises, so they are not SPX."""
    t = str(ticker or "").strip().upper().split(":")[-1].lstrip("$^")
    return "SPX" if t == "SPXW" else t


SIGNAL_TICKERS = frozenset({"SPX", "SPY", "QQQ", normalize_signal_ticker(ASSISTANT_TICKER)})


def signal_is_fresh(sig: Optional[Dict[str, Any]]) -> bool:
    if not sig:
        return False
    try:
        ts = dt.datetime.fromisoformat(sig.get("received_at", ""))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=dt.timezone.utc)
        return (dt.datetime.now(dt.timezone.utc) - ts).total_seconds() <= SIGNAL_TTL_SECONDS
    except Exception:
        return False


def signal_age_seconds(sig: Optional[Dict[str, Any]]) -> Optional[int]:
    """Age of latest Pine/TradingView signal in seconds."""
    if not sig:
        return None
    try:
        ts = dt.datetime.fromisoformat(sig.get("received_at", ""))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=dt.timezone.utc)
        return max(0, int((dt.datetime.now(dt.timezone.utc) - ts).total_seconds()))
    except Exception:
        return None


def signal_seconds_remaining(sig: Optional[Dict[str, Any]]) -> int:
    age = signal_age_seconds(sig)
    if age is None:
        return 0
    return max(0, ASSISTANT_SIGNAL_VALID_SECONDS - age)


def assistant_price_from_signal_or_flow(flow_item: Dict[str, Any], signal: Optional[Dict[str, Any]]) -> float:
    for obj in (signal or {}, flow_item or {}):
        for key in ("close", "price", "underlying_price", "last", "spot", "stock_price"):
            v = safe_float(obj.get(key), 0.0)
            if v > 0:
                return v
    # Zero gamma and the walls are levels, not prices. 0.0 means "no price".
    return 0.0


def round_to_strike(price: float, side: str, ticker: str) -> Optional[float]:
    if price <= 0:
        return None
    step = ASSISTANT_STRIKE_STEP_SPX if normalize_signal_ticker(ticker) == "SPX" else ASSISTANT_STRIKE_STEP_ETF
    if side == "CALL":
        return float(((int(price // step) + 1) * step))
    if side == "PUT":
        return float((int(price // step) * step))
    return float(round(price / step) * step)


def build_assistant_trade_plan(flow_item: Dict[str, Any], signal: Optional[Dict[str, Any]], side: str, state: str) -> Dict[str, Any]:
    """Turn institutional bias + Pine trigger into an execution plan.

    This is intentionally a planner, not a broker order. It gives a strike,
    entry zone, stop, targets, risk notes, and a countdown so stale signals are
    not chased.
    """
    ticker = normalize_signal_ticker((flow_item.get("ticker") or (signal or {}).get("ticker") or ASSISTANT_TICKER))
    px = assistant_price_from_signal_or_flow(flow_item, signal)
    side = (side or "NONE").upper()
    risk_pts = ASSISTANT_DEFAULT_RISK_POINTS
    if ticker in {"SPY", "QQQ"}:
        risk_pts = max(0.55, ASSISTANT_DEFAULT_RISK_POINTS / 10.0)
    # If zero gamma / walls are nearby, use that to avoid oversized stops.
    zero_gamma = safe_float(flow_item.get("zero_gamma"), 0.0)
    call_wall = safe_float(flow_item.get("call_wall"), 0.0)
    put_wall = safe_float(flow_item.get("put_wall"), 0.0)
    if px > 0 and zero_gamma > 0:
        risk_pts = max(risk_pts, min(abs(px - zero_gamma) * 0.55, risk_pts * 1.8))
    if side == "CALL" and px > 0:
        entry_low, entry_high = px - risk_pts * 0.18, px + risk_pts * 0.18
        stop = px - risk_pts
        target1 = px + risk_pts * ASSISTANT_TARGET1_R_MULT
        target2 = px + risk_pts * ASSISTANT_TARGET2_R_MULT
    elif side == "PUT" and px > 0:
        entry_low, entry_high = px - risk_pts * 0.18, px + risk_pts * 0.18
        stop = px + risk_pts
        target1 = px - risk_pts * ASSISTANT_TARGET1_R_MULT
        target2 = px - risk_pts * ASSISTANT_TARGET2_R_MULT
    else:
        entry_low = entry_high = stop = target1 = target2 = None
    strike = round_to_strike(px, side, ticker) if side in {"CALL", "PUT"} else None
    if strike is not None:
        suffix = "C" if side == "CALL" else "P"
        contract_hint = f"{ticker} 0DTE {int(strike) if strike.is_integer() else strike:g}{suffix}"
    else:
        contract_hint = "Wait for price/contract selection"
    remaining = signal_seconds_remaining(signal)
    expired = bool(signal) and remaining <= 0
    session_ctx = market_session_context()
    # Restate both directional scores as strength for this side.
    side_flow = safe_float(flow_item.get("flow_score"), 50.0)
    side_order = safe_float(flow_item.get("order_flow_score"), 50.0)
    if side == "PUT":
        side_flow, side_order = 100 - side_flow, 100 - side_order
    checklist = [
        {"label": "Market open", "ok": session_ctx.get("is_tradeable_session")},
        {"label": "Institutional side agrees", "ok": side in {"CALL", "PUT"} and flow_item.get("approved_side") == side},
        {"label": "Alignment >= 70", "ok": safe_float(flow_item.get("institutional_alignment"), 0) >= 70},
        {"label": "Flow score <= 30" if side == "PUT" else "Flow score >= 70",
         "ok": side_flow >= 70},
        {"label": "Order flow confirms", "ok": side_order >= 70},
        {"label": "Fresh Pine trigger", "ok": bool(signal) and not expired},
        {"label": "No stale chase", "ok": not expired},
    ]
    plan = {
        "ticker": ticker,
        "side": side,
        "spot_price": round(px, 2) if px else None,
        "recommended_contract": contract_hint,
        "recommended_strike": strike,
        "entry_zone": f"{entry_low:.2f} - {entry_high:.2f}" if entry_low is not None else "Waiting for live price",
        "stop_price": round(stop, 2) if stop is not None else None,
        "target_1": round(target1, 2) if target1 is not None else None,
        "target_2": round(target2, 2) if target2 is not None else None,
        "risk_points": round(risk_pts, 2),
        "rr_to_t1": round(ASSISTANT_TARGET1_R_MULT, 2),
        "rr_to_t2": round(ASSISTANT_TARGET2_R_MULT, 2),
        "signal_seconds_remaining": remaining,
        "signal_ttl_seconds": ASSISTANT_SIGNAL_VALID_SECONDS,
        "signal_expired": expired,
        "checklist": checklist,
        "exit_rules": [
            "Take partials into Target 1 or +20% to +30% option gain.",
            "Move stop near breakeven after fast profit.",
            "Exit immediately if Flow/GEX flips against the trade.",
            "Do not enter after countdown expires; wait for the next Pine trigger.",
        ],
        "walls": {"call_wall": call_wall or None, "zero_gamma": zero_gamma or None, "put_wall": put_wall or None},
        "session_context": session_ctx,
    }
    if not session_ctx.get("is_tradeable_session"):
        if side in {"CALL", "PUT"}:
            plan["execution_summary"] = f"{session_ctx.get('banner_title')}: bias is {side}, but entries are disabled until market open plus a fresh Pine trigger."
        else:
            plan["execution_summary"] = f"{session_ctx.get('banner_title')}: no executable trade plan until the next live session."
    elif state.startswith("ENTER_") and not expired:
        plan["execution_summary"] = f"{side} setup active: {contract_hint}, entry {plan['entry_zone']}, stop {plan['stop_price']}, targets {plan['target_1']} / {plan['target_2']}."
    elif expired:
        plan["execution_summary"] = "Signal expired. Do not chase; wait for next Pine trigger."
    elif side in {"CALL", "PUT"}:
        plan["execution_summary"] = f"Bias is {side}. Wait for fresh Pine trigger before entry."
    else:
        plan["execution_summary"] = "No trade plan until institutional side is clean."
    return plan


def build_trade_assistant_decision(flow_item: Dict[str, Any], signal: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Combine Flow/GEX institutional filter with the latest Pine webhook signal.

    Flow approves a side. Pine provides the actual entry trigger.
    This function turns those two pieces into a state-machine decision.
    """
    approved_side = (flow_item.get("approved_side") or "NONE").upper()
    decision_color = flow_item.get("decision_color") or "YELLOW"
    alignment = safe_float(flow_item.get("institutional_alignment"), 0.0)
    flow_decision = flow_item.get("decision") or "NO TRADE"
    fresh = signal_is_fresh(signal)
    sig_side = ((signal or {}).get("signal") or (signal or {}).get("side") or "NONE").upper()
    sig_score = safe_float((signal or {}).get("score"), 0.0)
    sig_ticker = normalize_signal_ticker((signal or {}).get("ticker", ""))
    ticker = flow_item.get("ticker") or ASSISTANT_TICKER

    if decision_color == "GREEN" and approved_side in {"CALL", "PUT"}:
        base_state = f"WATCHING_{approved_side}S"
        base_message = f"Institutional filter approves {approved_side}. Waiting for Pine {approved_side} trigger."
        base_action = f"Only take {approved_side} setups. Ignore the opposite side unless Flow/GEX flips."
    elif decision_color == "YELLOW":
        base_state = "CAUTION"
        base_message = "Flow/GEX is not clean enough for full-size entries. Wait or reduce size."
        base_action = "Do not chase. Require a very clean Pine trigger and smaller size."
    else:
        base_state = "NO_TRADE"
        base_message = "Institutional filter is blocking new trades."
        base_action = "Skip new entries until the dashboard turns green."

    state = base_state
    message = base_message
    action = base_action
    priority = "INFO"
    alert = False
    reason = []

    session_ctx = market_session_context()

    if fresh and not session_ctx.get("is_tradeable_session"):
        reason.append(f"Fresh Pine signal received outside market hours: {sig_side} score {sig_score:g} on {sig_ticker or 'unknown'}")
        state = "MARKET_CLOSED_SIGNAL_IGNORED" if session_ctx.get("session") == "CLOSED" else "OUTSIDE_LIVE_SESSION"
        message = session_ctx.get("banner_message")
        action = "Do not enter. Treat the signal as stale planning information and wait for the next market-open trigger."
        priority = "WARNING"
    elif fresh:
        reason.append(f"Fresh Pine signal: {sig_side} score {sig_score:g} on {sig_ticker or 'unknown'}")
        if sig_ticker and sig_ticker != ticker:
            state = "SIGNAL_TICKER_MISMATCH"
            message = f"Pine signal was for {sig_ticker}, but assistant is viewing {ticker}."
            action = "Check the chart/ticker before acting."
            priority = "WARNING"
        elif decision_color == "GREEN" and sig_side == approved_side and sig_side in {"CALL", "PUT"}:
            state = f"ENTER_{approved_side}_NOW"
            message = f"Pine {approved_side} trigger confirmed by Flow/GEX."
            action = f"ENTER {approved_side} only if spread/liquidity is acceptable. Scale at +30%, move stop to breakeven, exit on EMA21/VWAP failure."
            priority = "URGENT"
            alert = True
            reason.append("Pine side matches approved institutional side")
        elif decision_color == "GREEN" and sig_side in {"CALL", "PUT"} and sig_side != approved_side:
            state = "REJECTED_SIGNAL"
            message = f"Pine fired {sig_side}, but Flow/GEX only approves {approved_side}."
            action = "Skip this signal. Do not trade against the institutional filter."
            priority = "BLOCKED"
            reason.append("Signal conflicts with Flow/GEX approved side")
        elif sig_side in {"CALL", "PUT"}:
            state = "REJECTED_SIGNAL"
            message = f"Pine fired {sig_side}, but Flow/GEX is not green."
            action = "Skip or wait for Flow/GEX to improve."
            priority = "BLOCKED"
            reason.append("Flow/GEX did not approve the trade")

    if fresh and signal_seconds_remaining(signal) <= 0:
        state = "SIGNAL_EXPIRED"
        message = "The last Pine trigger is stale."
        action = "Do not chase. Wait for the next trigger."
        priority = "WARNING"
        alert = False
        reason.append("Signal countdown expired")

    reason += (flow_item.get("decision_reasons") or flow_item.get("notes") or [])[:4]
    plan_side = approved_side if approved_side in {"CALL", "PUT"} else sig_side
    trade_plan = build_assistant_trade_plan(flow_item, signal, plan_side, state)
    return {
        "state": state,
        "priority": priority,
        "message": message,
        "action": action,
        "approved_side": approved_side,
        "flow_decision": flow_decision,
        "session_context": session_ctx,
        "institutional_alignment": round(alignment, 1),
        "fresh_signal": fresh,
        "last_signal": signal,
        "alert": alert,
        "reasons": reason[:8],
        "trade_plan": trade_plan,
        "checklist": trade_plan.get("checklist", []),
        "signal_seconds_remaining": trade_plan.get("signal_seconds_remaining", 0),
        "signal_ttl_seconds": trade_plan.get("signal_ttl_seconds", ASSISTANT_SIGNAL_VALID_SECONDS),
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "updated_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
    }
def quantdata_flow_snapshot(ticker: str) -> Dict[str, Any]:
    """One ticker snapshot for the /flow dashboard."""
    flow = quantdata_flow_layer(ticker)
    order = quantdata_order_flow_layer(ticker)
    gex = quantdata_gex_layer(ticker)
    call_premium = safe_float(flow.get("call_premium"))
    put_premium = safe_float(flow.get("put_premium"))
    net_premium = call_premium - put_premium
    total = call_premium + put_premium
    flow_ratio = round(call_premium / put_premium, 2) if put_premium > 0 else None
    flow_score_val = safe_float(flow.get("flow_score"), 50.0)
    order_score_val = safe_float(order.get("order_flow_score"), 50.0)
    gex_score_val = safe_float(gex.get("gex_score"), 50.0)
    if net_premium > 0 and flow_score_val >= 60:
        bias = "BULLISH"
    elif net_premium < 0 and flow_score_val <= 40:
        bias = "BEARISH"
    else:
        bias = "MIXED"
    freshness = quantdata_flow_freshness(flow, order)
    block_reason = None
    if not freshness["flow_data_fresh"]:
        age = freshness["flow_data_age_seconds"]
        block_reason = f"Options flow is not current ({freshness['flow_data_status']}, age {'unknown' if age is None else f'{age:.0f}s'})"
    decision = flow_decision_gate(bias, net_premium, flow_score_val, order_score_val, gex_score_val, block_reason)
    return {
        "ticker": ticker,
        "bias": bias,
        **decision,
        **freshness,
        "flow_score": flow.get("flow_score"),
        "flow_status": flow.get("flow_status"),
        "call_premium": round(call_premium, 0),
        "put_premium": round(put_premium, 0),
        "net_premium": round(net_premium, 0),
        "total_premium": round(total, 0),
        "flow_ratio": flow_ratio,
        "call_ratio_pct": flow.get("call_ratio_pct"),
        "order_flow_score": order.get("order_flow_score"),
        "order_flow_status": order.get("order_flow_status"),
        "sweep_count": order.get("sweep_count"),
        "large_trade_premium": order.get("large_trade_premium"),
        "gex_score": gex.get("gex_score"),
        "gex_status": gex.get("gex_status"),
        "gex_unchanged_seconds": gex.get("gex_unchanged_seconds"),
        "call_wall": gex.get("call_wall"),
        "put_wall": gex.get("put_wall"),
        "high_gamma_strike": gex.get("high_gamma_strike"),
        "low_gamma_strike": gex.get("low_gamma_strike"),
        "volatility_trigger": gex.get("volatility_trigger"),
        "gamma_flip_candidate": gex.get("gamma_flip_candidate"),
        "zero_gamma": gex.get("zero_gamma"),
        "active_gamma_flip": gex.get("active_gamma_flip"),
        "raw_zero_gamma": gex.get("raw_zero_gamma"),
        "zero_gamma_method": gex.get("zero_gamma_method"),
        "zero_gamma_confidence": gex.get("zero_gamma_confidence"),
        "stock_price": gex.get("stock_price"),
        "raw_stock_price": gex.get("raw_stock_price"),
        "quality_flags": gex.get("quality_flags", []),
        "gamma_path": gex.get("gamma_path"),
        "gamma_term_structure": gex.get("gamma_term_structure"),
        "gamma_transition": gex.get("gamma_transition"),
        "net_gex": gex.get("net_gex"),
        "gamma_diagnostics": gex.get("diagnostics"),
        "notes": (decision.get("decision_reasons") or []) + (flow.get("flow_notes") or []) + (order.get("order_flow_notes") or []) + (gex.get("gex_notes") or []),
    }

def quantdata_news_rows(ticker: str) -> List[dict]:
    if not QUANTDATA_API_KEY or not QUANTDATA_NEWS_ENABLED:
        return []
    if BREAKER.is_open("quantdata_news"):
        BREAKER.record_skip("quantdata_news")
        return []
    headers = {"Authorization": f"Bearer {QUANTDATA_API_KEY}", "Content-Type": "application/json"}
    payload = {"filter": {"ticker": ticker}, "size": 10}
    data = safe_post_json(f"{QUANTDATA_BASE_URL}/news/tool/articles", payload, headers=headers, timeout=15)
    BREAKER.record_failure("quantdata_news") if data is None else BREAKER.record_success("quantdata_news")
    return rows_from_tool_response(data)


def massive_benzinga_news_rows(ticker: str) -> List[dict]:
    """Massive/Polygon Benzinga news route; falls back to Polygon reference news."""
    if not MASSIVE_API_KEY:
        return []
    if not BREAKER.is_open("massive_benzinga_news"):
        # Per Massive's docs (massive.com/docs/rest/partners/benzinga/news) the filter
        # param is the plural "tickers", not "ticker" -- the singular param was likely
        # silently ignored or matched nothing, which would explain catalyst_score being
        # pinned at the neutral 50.0 baseline for every ticker.
        data = safe_get_json(f"{MASSIVE_BASE_URL}/benzinga/v2/news", params={"tickers": ticker, "limit": 10}, timeout=15)
        BREAKER.record_failure("massive_benzinga_news") if data is None else BREAKER.record_success("massive_benzinga_news")
        rows = rows_from_tool_response(data)
        if rows:
            return rows
    else:
        BREAKER.record_skip("massive_benzinga_news")
    if BREAKER.is_open("polygon_reference_news"):
        BREAKER.record_skip("polygon_reference_news")
        return []
    data = safe_get_json("https://api.polygon.io/v2/reference/news", params={"ticker": ticker, "limit": 10, "order": "desc", "sort": "published_utc"}, timeout=15)
    BREAKER.record_failure("polygon_reference_news") if data is None else BREAKER.record_success("polygon_reference_news")
    return rows_from_tool_response(data)


def catalyst_layer(ticker: str) -> Dict[str, Any]:
    """Catalyst/news scoring with correct source routing for Massive/Benzinga and QuantData news."""
    score = 50.0
    notes: List[str] = []
    rows: List[dict] = []
    if BENZINGA_SOURCE == "direct" and BENZINGA_API_KEY and not BREAKER.is_open("benzinga_direct"):
        data = safe_get_json("https://api.benzinga.com/api/v2/news", params={"token": BENZINGA_API_KEY, "tickers": ticker, "pagesize": 10, "displayOutput": "full"}, timeout=15)
        BREAKER.record_failure("benzinga_direct") if data is None else BREAKER.record_success("benzinga_direct")
        rows = rows_from_tool_response(data)
        if rows:
            notes.append(f"{len(rows[:10])} recent direct Benzinga headlines")
    else:
        rows = massive_benzinga_news_rows(ticker)
        if rows:
            notes.append(f"{len(rows[:10])} Massive/Benzinga or Polygon news headlines")
        else:
            rows = quantdata_news_rows(ticker)
            if rows:
                notes.append(f"{len(rows[:10])} QuantData news articles")
    if not rows:
        notes.append("No catalyst rows returned; catalyst kept neutral")
    text_bits = []
    for r in rows[:10]:
        text_bits.append(str(r.get("title") or r.get("headline") or r.get("name") or ""))
        text_bits.append(str(r.get("summary") or r.get("description") or r.get("teaser") or ""))
    text = " ".join(text_bits).lower()
    if rows:
        score += 6
    positive_words = ["upgrade", "raises", "beat", "beats", "guidance", "contract", "approval", "launch", "partnership", "record", "growth", "buy rating", "price target raised"]
    negative_words = ["downgrade", "cuts", "miss", "probe", "lawsuit", "warning", "recall", "investigation", "delay", "price target cut", "sell rating"]
    score += sum(5 for w in positive_words if w in text)
    score -= sum(6 for w in negative_words if w in text)
    score = max(0, min(score, 100))
    status = "POSITIVE CATALYST" if score >= 65 else "NEGATIVE CATALYST" if score <= 40 else "NO MAJOR CATALYST"
    return {"catalyst_score": round(score, 1), "catalyst_status": status, "catalyst_notes": notes[:4]}


def quantdata_dark_pool_layer(ticker: str) -> Dict[str, Any]:
    """QuantData dark-flow layer using /v1/equities/tool/dark-flow."""
    if not QUANTDATA_API_KEY or not DARK_POOL_ENDPOINT_ENABLED:
        return {"dark_pool_score": 50.0, "dark_pool_status": "NEUTRAL - DARK FLOW NOT CONFIGURED", "dark_pool_notional": 0, "dark_pool_notes": ["Set QUANTDATA_API_KEY and DARK_POOL_ENDPOINT_ENABLED=true to activate QuantData dark-flow."]}
    if BREAKER.is_open("quantdata_dark_flow"):
        BREAKER.record_skip("quantdata_dark_flow")
        return {"dark_pool_score": 50.0, "dark_pool_status": "NEUTRAL - CIRCUIT OPEN (repeated failures this scan)", "dark_pool_notional": 0, "dark_pool_notes": ["quantdata_dark_flow skipped after repeated failures this scan cycle."]}
    headers = {"Authorization": f"Bearer {QUANTDATA_API_KEY}", "Content-Type": "application/json"}
    payload = {"filter": {"ticker": ticker}}
    data = safe_post_json(f"{QUANTDATA_BASE_URL}/equities/tool/dark-flow", payload, headers=headers, timeout=18)
    BREAKER.record_failure("quantdata_dark_flow") if data is None else BREAKER.record_success("quantdata_dark_flow")
    rows = rows_from_tool_response(data)
    if not rows:
        return {"dark_pool_score": 50.0, "dark_pool_status": "NEUTRAL - NO DARK FLOW ROWS", "dark_pool_notional": 0, "dark_pool_notes": ["QuantData dark-flow returned no rows or is unavailable for this ticker/session."]}
    total_notional = 0.0
    trade_count = 0.0
    for row in rows:
        notional = safe_float(row.get("notionalValue") or row.get("notional") or row.get("value") or row.get("amount"))
        price = safe_float(row.get("stockPrice") or row.get("price") or row.get("avgPrice"))
        size = safe_float(row.get("size") or row.get("shares") or row.get("volume"))
        if notional <= 0 and price > 0 and size > 0:
            notional = price * size
        total_notional += notional
        trade_count += safe_float(row.get("tradeCount") or row.get("trades") or 0)
    score = max(0, min(100, 50 + min(total_notional / 10_000_000, 28) + min(trade_count / 50, 7))) if total_notional > 0 else 50.0
    status = "DARK FLOW ACCUMULATION" if score >= 65 else "LOW DARK FLOW" if score <= 45 else "MIXED/NEUTRAL DARK FLOW"
    return {"dark_pool_score": round(score, 1), "dark_pool_status": status, "dark_pool_notional": round(total_notional, 0), "dark_pool_notes": [f"QuantData dark-flow notional ${total_notional:,.0f}", f"Rows analyzed: {len(rows)}", f"Trade count: {trade_count:.0f}"]}


def quantdata_dark_pool_levels_layer(ticker: str, price: float) -> Dict[str, Any]:
    """QuantData dark-pool levels layer using /v1/equities/tool/dark-pool-levels.

    Per QuantData's docs (api/docs/endpoints/dark-pool-levels), this endpoint:
      - requires a top-level `sessionDateRange.startDate` (NOT `sessionDate` --
        sending `sessionDate` here returns HTTP 400 ValidationFailure every time).
      - returns `data` as an object keyed by price-level string (e.g. "215.00"),
        not a list of rows with a `price`/`level` field. The level itself is the
        dict key, so it has to be parsed out explicitly rather than read off a row.
    """
    if not QUANTDATA_API_KEY or not DARK_POOL_LEVELS_ENABLED:
        return {"dark_pool_levels_score": 50.0, "dark_pool_levels_status": "NEUTRAL - LEVELS NOT CONFIGURED", "nearest_dark_pool_level": None, "dark_pool_levels_notes": ["Set DARK_POOL_LEVELS_ENABLED=true and QUANTDATA_API_KEY to activate dark-pool levels."]}
    if BREAKER.is_open("quantdata_dark_pool_levels"):
        BREAKER.record_skip("quantdata_dark_pool_levels")
        return {"dark_pool_levels_score": 50.0, "dark_pool_levels_status": "NEUTRAL - CIRCUIT OPEN (repeated failures this scan)", "nearest_dark_pool_level": None, "dark_pool_levels_notes": ["quantdata_dark_pool_levels skipped after repeated failures this scan cycle."]}
    headers = {"Authorization": f"Bearer {QUANTDATA_API_KEY}", "Content-Type": "application/json"}
    start_date = (last_market_date() - dt.timedelta(days=DARK_POOL_LEVELS_LOOKBACK_DAYS)).isoformat()
    payload = {"sessionDateRange": {"startDate": start_date}, "filter": {"ticker": ticker}}
    data = safe_post_json(f"{QUANTDATA_BASE_URL}/equities/tool/dark-pool-levels", payload, headers=headers, timeout=18)
    BREAKER.record_failure("quantdata_dark_pool_levels") if data is None else BREAKER.record_success("quantdata_dark_pool_levels")
    level_map = (data or {}).get("data") if isinstance(data, dict) else None
    levels = []
    if isinstance(level_map, dict):
        for level_key, stats in level_map.items():
            level = safe_float(level_key)
            notional = safe_float((stats or {}).get("notionalValue")) if isinstance(stats, dict) else 0.0
            if level > 0:
                levels.append((level, notional))
    if not levels or price <= 0:
        return {"dark_pool_levels_score": 50.0, "dark_pool_levels_status": "NEUTRAL - NO LEVELS", "nearest_dark_pool_level": None, "dark_pool_levels_notes": ["QuantData dark-pool levels returned no usable rows."]}
    nearest = min(levels, key=lambda x: abs(x[0] - price))
    distance_pct = abs(nearest[0] - price) / price * 100
    score = max(0, min(100, 50 + max(0, 20 - distance_pct * 6) + (min(nearest[1] / 5_000_000, 10) if nearest[1] else 0)))
    status = "NEAR INSTITUTIONAL LEVEL" if score >= 65 else "NO NEARBY LEVEL" if score <= 45 else "MODERATE LEVEL PROXIMITY"
    return {"dark_pool_levels_score": round(score, 1), "dark_pool_levels_status": status, "nearest_dark_pool_level": round(nearest[0], 2), "dark_pool_levels_notes": [f"Nearest dark-pool level {nearest[0]:.2f}", f"Distance {distance_pct:.2f}%", f"Levels analyzed: {len(levels)}"]}


def institutional_accumulation_layer(direction: str, flow: Dict[str, Any], order: Dict[str, Any], dark: Dict[str, Any], levels: Dict[str, Any], cat: Dict[str, Any], rs: Dict[str, Any], tech: Dict[str, Any]) -> Dict[str, Any]:
    """APEX 3.2.2 institutional accumulation score.

    35% net-flow, 15% consolidated order-flow, 10% dark-flow, 10% dark-pool
    levels, 15% catalyst, 10% relative strength, 5% technical structure.
    """
    directional_flow = safe_float(flow.get("flow_score"), 50.0)
    order_score = safe_float(order.get("order_flow_score"), 50.0)
    if direction == "PUT":
        directional_flow = 100 - directional_flow
        order_score = 100 - order_score
    dark_score = safe_float(dark.get("dark_pool_score"), 50.0)
    levels_score = safe_float(levels.get("dark_pool_levels_score"), 50.0)
    catalyst = safe_float(cat.get("catalyst_score"), 50.0)
    rel_strength = safe_float(rs.get("relative_strength_score"), 50.0)
    technical = safe_float(tech.get("technical_score"), 50.0)
    score = directional_flow * 0.35 + order_score * 0.15 + dark_score * 0.10 + levels_score * 0.10 + catalyst * 0.15 + rel_strength * 0.10 + technical * 0.05
    score = round(max(0, min(score, 100)), 1)
    if score >= 78:
        status = "SMART MONEY ACCUMULATING"
    elif score >= MIN_ACCUMULATION_SCORE:
        status = "ACCUMULATION WATCH"
    elif score <= 40:
        status = "DISTRIBUTION / PRESSURE"
    else:
        status = "NO CLEAR ACCUMULATION"
    notes = [f"Net-flow contribution: {directional_flow:.1f}", f"Order-flow contribution: {order_score:.1f}", f"Dark-flow contribution: {dark_score:.1f}", f"Dark-pool-levels contribution: {levels_score:.1f}", f"Catalyst contribution: {catalyst:.1f}"]
    breakout = max(0, min(100, score * 0.68 + technical * 0.18 + rel_strength * 0.09 + catalyst * 0.05))
    label = "HIGH" if breakout >= 80 else "ELEVATED" if breakout >= 68 else "MODERATE" if breakout >= 55 else "LOW"
    return {"accumulation_score": score, "accumulation_status": status, "accumulation_notes": notes, "breakout_probability": round(breakout, 0), "breakout_probability_label": label}



def market_regime_layer() -> Dict[str, Any]:
    """Market regime filter using SPY, QQQ, and SMH daily trend structure."""
    scores: List[float] = []
    notes: List[str] = []
    spy_20d_return = 0.0

    for ticker in ["SPY", "QQQ", "SMH"]:
        bars = get_daily_bars(ticker, days=260)
        if len(bars) < 60:
            notes.append(f"{ticker} regime unavailable")
            continue

        closes = [safe_float(x.get("c")) for x in bars]
        price = closes[-1]
        e21 = ema(closes, 21)
        e50 = ema(closes, 50)
        e200 = ema(closes, 200) or e50

        if ticker == "SPY" and len(closes) >= 22 and closes[-21]:
            spy_20d_return = (closes[-1] - closes[-21]) / closes[-21] * 100

        if not all([price, e21, e50, e200]):
            notes.append(f"{ticker} regime incomplete")
            continue

        score = 50.0
        if price > e21:
            score += 12
        else:
            score -= 10
        if price > e50:
            score += 12
        else:
            score -= 14
        if e50 >= e200:
            score += 14
        else:
            score -= 10

        score = max(0, min(score, 100))
        scores.append(score)
        notes.append(f"{ticker} regime {score:.0f}")

    market_score = sum(scores) / len(scores) if scores else 50.0
    market_regime = "RISK ON" if market_score >= 70 else "DEFENSIVE" if market_score <= 45 else "NEUTRAL"

    return {
        "market_regime_score": round(market_score, 1),
        "market_regime": market_regime,
        "market_notes": notes,
        "spy_20d_return": round(spy_20d_return, 2),
    }


def relative_strength_score(ticker: str, daily: List[dict], spy_20d_return: float = 0.0) -> Dict[str, Any]:
    """20-day relative strength versus SPY, cached from the market-regime layer."""
    if len(daily) < 22:
        return {"relative_strength_score": 50.0, "relative_strength_notes": ["Not enough daily bars for relative strength."]}

    closes = [safe_float(x.get("c")) for x in daily]
    if closes[-21] <= 0:
        return {"relative_strength_score": 50.0, "relative_strength_notes": ["Invalid 20-day reference price."]}

    stock_20d_return = (closes[-1] - closes[-21]) / closes[-21] * 100
    spread = stock_20d_return - spy_20d_return
    score = max(0, min(100, 50 + spread * 2.5))

    return {
        "relative_strength_score": round(score, 1),
        "relative_strength_notes": [f"20D relative performance vs SPY: {spread:.1f}%"],
    }


def final_grade(score: float) -> str:
    if score >= 92:
        return "A+"
    if score >= 86:
        return "A"
    if score >= 80:
        return "B+"
    if score >= 74:
        return "B"
    return "WATCH"


def _polygon_next_page(url: Optional[str]) -> Optional[dict]:
    """Fetch a Polygon next_url page. safe_get_json adds apiKey automatically."""
    if not url:
        return None
    return safe_get_json(url, timeout=20)


def breakout_probability_layer(idea: Dict[str, Any]) -> Dict[str, Any]:
    """Forecast breakout probability from final score, accumulation, regime, distance, and volume."""
    existing = idea.get("breakout_probability")
    if existing is not None:
        try:
            existing_value = float(existing)
            existing_label = idea.get("breakout_probability_label")
            if existing_label:
                return {"breakout_probability": round(existing_value, 1), "breakout_probability_label": existing_label}
        except Exception:
            pass

    distance = safe_float(idea.get("distance_to_buy_zone_pct"), 10.0)
    final_score = safe_float(idea.get("final_score"), 50.0)
    accumulation = safe_float(idea.get("accumulation_score"), 50.0)
    rel_volume_value = safe_float(idea.get("rel_volume"), 1.0)
    regime = safe_float(idea.get("market_regime_score"), 50.0)

    distance_boost = max(0, 18 - distance * 5)
    rvol_boost = min(max(rel_volume_value - 1.0, 0) * 8, 10)
    probability = final_score * 0.42 + accumulation * 0.33 + regime * 0.10 + distance_boost + rvol_boost - 18
    probability = round(max(1, min(probability, 99)), 1)
    label = "HIGH" if probability >= 75 else "MODERATE" if probability >= 60 else "LOW"

    return {"breakout_probability": probability, "breakout_probability_label": label}

def pick_option_contract(ticker: str, direction: str, trader_type: str, price: float) -> Optional[dict]:
    contract_type = "call" if direction == "CALL" else "put"
    min_dte, max_dte = (0, 2) if trader_type == "0DTE" else (7, 45) if trader_type == "SWING" else (90, 365)
    today = now_et().date()
    exp_gte = (today + dt.timedelta(days=min_dte)).isoformat()
    exp_lte = (today + dt.timedelta(days=max_dte)).isoformat()
    from engine.options.polygon_chain import snapshot_symbol
    url = f"https://api.polygon.io/v3/snapshot/options/{snapshot_symbol(ticker)}"
    params = {
        "contract_type": contract_type,
        "expiration_date.gte": exp_gte,
        "expiration_date.lte": exp_lte,
        "limit": 250,
        "sort": "expiration_date",
        "order": "asc",
    }
    data = safe_get_json(url, params=params, timeout=20)
    candidates = []
    pages_seen = 0
    while data and pages_seen < 8:
        pages_seen += 1
        for item in data.get("results", []):
            details = item.get("details", {})
            exp, strike, opt_ticker = details.get("expiration_date"), details.get("strike_price"), details.get("ticker")
            if not exp or strike is None or not opt_ticker:
                continue
            try:
                dte = (dt.date.fromisoformat(exp) - today).days
            except Exception:
                continue
            if dte < min_dte or dte > max_dte:
                continue
            quote = item.get("last_quote") or {}
            bid, ask = safe_float(quote.get("bid")), safe_float(quote.get("ask"))
            day = item.get("day") or {}
            last_trade = item.get("last_trade") or {}
            fallback = safe_float(last_trade.get("price") or day.get("close"))
            # Quote staleness: prefer the live quote's own nanosecond timestamp; if we had
            # to fall back to last trade/day close instead, use whichever of those has a
            # timestamp so an "estimated" price still gets an honest age instead of none.
            quote_ts_ns = quote.get("last_updated") or last_trade.get("sip_timestamp") or day.get("last_updated")
            quote_timeframe = quote.get("timeframe")  # Polygon flags "REAL-TIME" vs delayed plans here
            if bid <= 0 or ask <= 0:
                if fallback <= 0:
                    continue
                mid, bid, ask = fallback, fallback * 0.95, fallback * 1.05
                quote_source = "estimated"  # no live NBBO -- synthesized a +/-5% spread around last trade/close
            else:
                mid = (bid + ask) / 2
                quote_source = "live"
            spread_pct = (ask - bid) / mid if mid else 9
            if spread_pct > 0.30:
                continue
            oi = safe_float(item.get("open_interest"))
            vol = safe_float(day.get("volume"))
            strike_dist = abs(safe_float(strike) - price) / price
            # Favor near-the-money, liquid, tighter-spread contracts inside the intended DTE window.
            rank = strike_dist * 10 + spread_pct * 4 - min(oi, 2000) / 10000 - min(vol, 1000) / 10000 + abs(dte - ((min_dte + max_dte) / 2)) / 100
            greeks = item.get("greeks") or {}
            greeks_source = "live" if greeks.get("delta") is not None else "estimated"  # defaulted to 0.50 delta below if missing
            delta = abs(safe_float(greeks.get("delta"), 0.50))
            gamma = max(0.0, safe_float(greeks.get("gamma"), 0.0))
            iv = safe_float(item.get("implied_volatility"), 0.0)
            candidates.append({"ticker": opt_ticker, "label": f"{opt_ticker} {exp} {float(strike):g} {direction}", "expiration": exp, "strike": float(strike), "dte": dte, "bid": round(bid, 2), "ask": round(ask, 2), "mid": round(mid, 2), "spread_pct": round(spread_pct, 3), "open_interest": int(oi), "volume": int(vol), "delta": round(delta, 3), "gamma": round(gamma, 5), "iv": round(iv, 3), "rank": rank, "quote_source": quote_source, "greeks_source": greeks_source, "quote_timestamp_ns": int(quote_ts_ns) if quote_ts_ns else None, "quote_timeframe": quote_timeframe})
        next_url = data.get("next_url")
        data = _polygon_next_page(next_url) if next_url else None
    if not candidates:
        return None
    candidates.sort(key=lambda x: x["rank"])
    best = candidates[0]
    best["contracts_evaluated"] = len(candidates)
    return best


def confidence_size_pct(score: float) -> int:
    if score >= 92: return 100
    if score >= 86: return 70
    return 50


def estimate_option_stop_pct(option: Dict[str, Any], underlying_price: float, stock_stop: float) -> float:
    """Estimate option loss at the stock stop using snapshot Greeks when available.

    This avoids the old flat 20%-30% premium stop assumption. It uses delta/gamma
    to approximate the premium loss from the actual underlying stop distance, then
    adds a liquidity/IV cushion. The floor is intentionally low so tight, liquid
    setups are not all forced into the same 20% bucket.
    """
    option_price = safe_float(option.get("ask") or option.get("mid"))
    if option_price <= 0 or underlying_price <= 0 or stock_stop <= 0:
        return 0.0
    underlying_move = abs(underlying_price - stock_stop)
    delta = abs(safe_float(option.get("delta"), 0.50)) or 0.50
    gamma = max(0.0, safe_float(option.get("gamma"), 0.0))
    iv = max(0.0, safe_float(option.get("iv"), 0.0))
    spread_pct = max(0.0, safe_float(option.get("spread_pct"), 0.0))

    greek_loss_dollars = delta * underlying_move + 0.5 * gamma * (underlying_move ** 2)
    greek_loss_pct = greek_loss_dollars / option_price
    cushion = max(spread_pct * 1.25, min(iv * 0.04, 0.08))
    return round(max(0.08, min(0.75, greek_loss_pct + cushion)), 4)


def position_contracts(option_price: float, score: float, estimated_option_stop_pct: float) -> int:
    if option_price <= 0 or estimated_option_stop_pct <= 0:
        return 0
    allowed = MAX_RISK_PER_TRADE * (confidence_size_pct(score) / 100)
    risk_per_contract = option_price * 100 * estimated_option_stop_pct
    return max(0, int(allowed // risk_per_contract)) if risk_per_contract else 0


## ---------------------------------------------------------------------------
## Backtest tracking (Phase 1 of the historical-timing project)
##
## Forward-collection approach: every qualified idea this engine actually
## produces gets logged once (deduped against an already-open position for the
## same ticker+direction), then a daily resolution pass walks forward through
## real daily bars to see which level -- T1, T2, or stop -- got hit first, and
## how many trading days it took. Once enough resolved trades accumulate in a
## given score/direction bucket, /api/backtest_stats can report real median
## time-to-target and win rate instead of the ATR ballpark. This intentionally
## does NOT attempt to reconstruct history retroactively -- see README for why.
## ---------------------------------------------------------------------------

TRACKING_LOCK = threading.Lock()
TRACKING_AVAILABLE = False  # flipped true only after init_tracking_db() succeeds


def get_db_connection() -> sqlite3.Connection:
    conn = canonical_sqlite_connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_tracking_db() -> None:
    """Sets up the tracking DB if possible. This must NEVER raise -- a missing/
    unmounted disk, a read-only filesystem, or any other storage problem should
    disable tracking gracefully (TRACKING_AVAILABLE stays False) rather than
    prevent the whole Flask app from booting. Backtest tracking is a nice-to-have
    layered on top of the scanner; it must never be a single point of failure for
    the scanner itself."""
    global TRACKING_AVAILABLE
    if not TRACKING_ENABLED:
        TRACKING_AVAILABLE = False
        return
    with TRACKING_LOCK:
        try:
            db_dir = os.path.dirname(DB_PATH)
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)
            # Quarantine a corrupt DB (e.g. from an interrupted deploy write) so a
            # fresh one is created instead of bricking tracking with
            # 'file is not a database'.
            try:
                from engine.db_resilience import ensure_healthy_db as _ensure_healthy_db
                _ensure_healthy_db(DB_PATH)
            except Exception:
                pass
            conn = get_db_connection()
            try:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS tracked_ideas (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ticker TEXT NOT NULL,
                        direction TEXT NOT NULL,
                        status TEXT,
                        final_score REAL,
                        technical_score REAL,
                        flow_score REAL,
                        order_flow_score REAL,
                        dark_pool_score REAL,
                        catalyst_score REAL,
                        relative_strength_score REAL,
                        accumulation_score REAL,
                        breakout_probability REAL,
                        market_regime TEXT,
                        entry_price REAL,
                        target_1_price REAL,
                        target_2_price REAL,
                        stock_stop REAL,
                        option_contract TEXT,
                        option_entry_limit REAL,
                        opened_at TEXT NOT NULL,
                        resolved_at TEXT,
                        outcome TEXT,
                        trading_days_to_resolution REAL
                    )
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_tracked_open ON tracked_ideas (ticker, direction, outcome)")
                conn.commit()
            finally:
                conn.close()
            TRACKING_AVAILABLE = True
        except Exception as e:
            TRACKING_AVAILABLE = False
            print(
                f"Backtest tracking DISABLED -- could not initialize DB at '{DB_PATH}': {e}. "
                f"The rest of the app continues normally. If you intended to use a Render disk, "
                f"confirm it's mounted in the dashboard and DB_PATH matches the mount path exactly.",
                flush=True,
            )


def record_idea_if_new(idea: Dict[str, Any]) -> None:
    """Log a tracked_ideas row the first time a ticker+direction setup qualifies.
    Skips it if there's already an unresolved (OPEN) row for the same ticker+direction,
    so a setup that keeps qualifying scan after scan doesn't spawn duplicate trades."""
    if not TRACKING_ENABLED or not TRACKING_AVAILABLE or idea.get("price") is None:
        return
    with TRACKING_LOCK:
        conn = get_db_connection()
        try:
            existing = conn.execute(
                "SELECT id FROM tracked_ideas WHERE ticker=? AND direction=? AND outcome IS NULL",
                (idea["ticker"], idea["direction"]),
            ).fetchone()
            if existing:
                return
            conn.execute(
                """INSERT INTO tracked_ideas (
                    ticker, direction, status, final_score, technical_score, flow_score,
                    order_flow_score, dark_pool_score, catalyst_score, relative_strength_score,
                    accumulation_score, breakout_probability, market_regime, entry_price,
                    target_1_price, target_2_price, stock_stop, option_contract,
                    option_entry_limit, opened_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    idea["ticker"], idea["direction"], idea.get("status"), idea.get("final_score"),
                    idea.get("technical_score"), idea.get("flow_score_directional"),
                    idea.get("order_flow_score_directional"), idea.get("dark_pool_score"),
                    idea.get("catalyst_score"), idea.get("relative_strength_score"),
                    idea.get("accumulation_score"), idea.get("breakout_probability"),
                    idea.get("market_regime"), idea.get("price"), idea.get("target_1_price"),
                    idea.get("target_2_price"), idea.get("stock_stop"), idea.get("option_contract"),
                    idea.get("option_entry_limit"), dt.datetime.now(dt.timezone.utc).isoformat(),
                ),
            )
            conn.commit()
        except Exception as e:
            print(f"record_idea_if_new error for {idea.get('ticker')}: {e}", flush=True)
        finally:
            conn.close()


def resolve_open_trades() -> int:
    """Daily pass: for every still-open tracked idea, walk forward through real
    daily bars since it was opened and check whether T1, T2, or the stop was hit
    first. Resolves the row in place. Returns how many rows were resolved."""
    if not TRACKING_ENABLED or not TRACKING_AVAILABLE:
        return 0
    resolved_count = 0
    with TRACKING_LOCK:
        conn = get_db_connection()
        try:
            open_rows = conn.execute("SELECT * FROM tracked_ideas WHERE outcome IS NULL").fetchall()
        finally:
            conn.close()

    for row in open_rows:
        try:
            opened_date = dt.datetime.fromisoformat(row["opened_at"]).date()
        except Exception:
            continue
        bars = [b for b in get_daily_bars(row["ticker"], days=TRACK_MAX_HOLD_DAYS + 10) if _bar_date(b) and _bar_date(b) > opened_date]
        bars.sort(key=lambda b: _bar_date(b))
        outcome, resolved_on, days_held = None, None, None
        for i, bar in enumerate(bars[:TRACK_MAX_HOLD_DAYS]):
            high, low = safe_float(bar.get("h")), safe_float(bar.get("l"))
            if row["direction"] == "CALL":
                hit_stop = low <= row["stock_stop"]
                hit_t2 = high >= row["target_2_price"]
                hit_t1 = high >= row["target_1_price"]
            else:
                hit_stop = high >= row["stock_stop"]
                hit_t2 = low <= row["target_2_price"]
                hit_t1 = low <= row["target_1_price"]
            # If both a target and the stop print on the same daily bar we can't tell
            # which came first intraday from daily OHLC alone -- conservatively count
            # that as the stop, since protecting against overstating win rate matters
            # more here than flattering it.
            if hit_stop:
                outcome, resolved_on, days_held = "STOP", _bar_date(bar), i + 1
                break
            if hit_t2:
                outcome, resolved_on, days_held = "T2", _bar_date(bar), i + 1
                break
            if hit_t1:
                outcome, resolved_on, days_held = "T1", _bar_date(bar), i + 1
                break
        if outcome is None and len(bars) >= TRACK_MAX_HOLD_DAYS:
            outcome, resolved_on, days_held = "EXPIRED", _bar_date(bars[TRACK_MAX_HOLD_DAYS - 1]), TRACK_MAX_HOLD_DAYS
        if outcome:
            with TRACKING_LOCK:
                conn = get_db_connection()
                try:
                    conn.execute(
                        "UPDATE tracked_ideas SET outcome=?, resolved_at=?, trading_days_to_resolution=? WHERE id=?",
                        (outcome, resolved_on.isoformat() if resolved_on else None, days_held, row["id"]),
                    )
                    conn.commit()
                finally:
                    conn.close()
            resolved_count += 1
    return resolved_count


# ═══════════════════════════════════════════════════════════════════════════════
# APEX SIGNAL-OUTCOME SPINE  (Piece Two)
# ───────────────────────────────────────────────────────────────────────────────
# Logs every actionable APEX decision with its full entry context, then samples
# price on each scan to track MFE / MAE and resolve WIN / LOSS / EXPIRED intraday.
# This is the measurement foundation for calibrated conviction and pattern memory
# — every number it produces comes from a realized outcome, never an estimate.
#
# Independent of tracked_ideas (daily swing) and trade_reviews (manual journal).
# Non-fatal by construction: any storage problem disables the spine and leaves the
# scanner untouched (SPINE_AVAILABLE stays False).
# ═══════════════════════════════════════════════════════════════════════════════
SPINE_ENABLED         = os.getenv("SPINE_ENABLED", "true").lower() == "true"
SPINE_DB_PATH         = os.getenv("SPINE_DB_PATH", DB_PATH)
SPINE_LOG_WHEN_CLOSED = os.getenv("SPINE_LOG_WHEN_CLOSED", "false").lower() == "true"
SPINE_MIN_STAGE       = os.getenv("SPINE_MIN_STAGE", "PREPARE").upper()
SPINE_MAX_HOLD_MIN    = int(os.getenv("SPINE_MAX_HOLD_MIN", "120"))   # EXPIRE after this many minutes open
SPINE_LOCK            = threading.Lock()
SPINE_AVAILABLE       = False

# Stage ordering — a signal is logged once it reaches at least SPINE_MIN_STAGE.
_SPINE_STAGE_RANK = {"WATCH": 0, "PREPARE": 1, "ARMED": 2, "EXECUTE": 3}


def _spine_conn() -> sqlite3.Connection:
    conn = canonical_sqlite_connect(SPINE_DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_signal_spine() -> None:
    """Create the apex_signals table. Must NEVER raise — mirrors init_tracking_db."""
    global SPINE_AVAILABLE
    if not SPINE_ENABLED:
        SPINE_AVAILABLE = False
        return
    with SPINE_LOCK:
        try:
            db_dir = os.path.dirname(SPINE_DB_PATH)
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)
            conn = _spine_conn()
            try:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS apex_signals (
                        id            INTEGER PRIMARY KEY AUTOINCREMENT,
                        signal_id     TEXT UNIQUE,
                        ticker        TEXT NOT NULL,
                        direction     TEXT NOT NULL,
                        session_date  TEXT NOT NULL,
                        created_at    TEXT NOT NULL,
                        entry_price   REAL,
                        entry_low     REAL,
                        entry_high    REAL,
                        stop          REAL,
                        target1       REAL,
                        target2       REAL,
                        risk_points   REAL,
                        contract      TEXT,
                        stage         TEXT,
                        pine_confirmed INTEGER DEFAULT 0,
                        ici           REAL,
                        flow_score    REAL,
                        conviction    REAL,
                        context_json  TEXT,
                        status        TEXT DEFAULT 'OPEN',
                        mfe           REAL DEFAULT 0,
                        mae           REAL DEFAULT 0,
                        mfe_r         REAL DEFAULT 0,
                        mae_r         REAL DEFAULT 0,
                        last_price    REAL,
                        samples       INTEGER DEFAULT 0,
                        exit_price    REAL,
                        exit_at       TEXT,
                        exit_reason   TEXT,
                        hold_seconds  INTEGER,
                        outcome_r     REAL,
                        updated_at    TEXT
                    )
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_spine_open ON apex_signals (ticker, status)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_spine_date ON apex_signals (session_date)")
                conn.commit()
            finally:
                conn.close()
            SPINE_AVAILABLE = True
        except Exception as e:
            SPINE_AVAILABLE = False
            print(f"APEX signal spine DISABLED — could not init DB at '{SPINE_DB_PATH}': {e}. "
                  f"Scanner continues normally.", flush=True)


def _spine_num(v):
    try:
        if v is None:
            return None
        f = float(v)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return None


def _spine_extract(ticker, result):
    """Pull the entry context out of a scan result, or None if not actionable."""
    risk = result.get("risk") or {}
    eie  = result.get("execution_intelligence") or {}
    decision = result.get("decision") or {}

    direction = str(risk.get("approved_side") or decision.get("approved_side") or "").upper()
    if direction in ("CALL", "LONG", "BULLISH"):
        direction = "CALL"
    elif direction in ("PUT", "SHORT", "BEARISH"):
        direction = "PUT"
    else:
        return None

    entry_price = _spine_num((result.get("market_state") or {}).get("price")) or _spine_num(risk.get("price"))
    stop    = _spine_num(risk.get("stop"))
    target1 = _spine_num(risk.get("target1"))
    target2 = _spine_num(risk.get("target2"))
    if entry_price is None or stop is None or target1 is None:
        return None

    stage = str(eie.get("stage") or "WATCH").upper()
    if _SPINE_STAGE_RANK.get(stage, 0) < _SPINE_STAGE_RANK.get(SPINE_MIN_STAGE, 1):
        return None

    risk_pts = _spine_num(risk.get("risk_points")) or abs(entry_price - stop)
    if not risk_pts or risk_pts <= 0:
        return None

    ici = _spine_num((result.get("ici") or {}).get("ici")) or _spine_num(result.get("confidence"))
    flow_score = _spine_num((result.get("flow") or {}).get("flow_score")) or \
                 _spine_num((result.get("flow_intelligence") or {}).get("flow_score"))
    conviction = _spine_num((result.get("consensus") or {}).get("leading_conviction")) or \
                 _spine_num(result.get("confidence"))

    ctx = {
        "gamma_regime": (result.get("gamma_regime") or {}).get("regime_label"),
        "auction_state": ((result.get("auction_intelligence") or {}).get("auction_state") or {}).get("state"),
        "session_type": ((result.get("institutional_intelligence") or {}).get("playbook") or {}).get("session_type_label"),
        "grade": result.get("grade"),
        "poc_migration": (result.get("market_state") or {}).get("poc_migration"),
        "vix": (result.get("volatility") or {}).get("vix"),
    }

    return {
        "ticker": ticker, "direction": direction, "entry_price": entry_price,
        "entry_low": _spine_num(risk.get("entry_low")), "entry_high": _spine_num(risk.get("entry_high")),
        "stop": stop, "target1": target1, "target2": target2, "risk_points": risk_pts,
        "contract": risk.get("contract_hint"), "stage": stage,
        "pine_confirmed": 1 if eie.get("pine_confirmed") else 0,
        "ici": ici, "flow_score": flow_score, "conviction": conviction,
        "context_json": json.dumps(ctx, default=str),
    }


def log_apex_signal(ticker, result, session_state):
    """Log a new signal the first time a ticker+direction setup becomes actionable.
    De-dupes against an existing OPEN row for the same ticker+direction. Returns id or None."""
    if not SPINE_AVAILABLE:
        return None
    if session_state != "MARKET_OPEN" and not SPINE_LOG_WHEN_CLOSED:
        return None
    ctx = _spine_extract(ticker, result)
    if not ctx:
        return None
    now = now_et()
    signal_id = f"{ticker}:{ctx['direction']}:{now.strftime('%Y%m%dT%H%M%S')}"
    with SPINE_LOCK:
        conn = _spine_conn()
        try:
            dup = conn.execute(
                "SELECT id FROM apex_signals WHERE ticker=? AND direction=? AND status='OPEN'",
                (ticker, ctx["direction"]),
            ).fetchone()
            if dup:
                return None
            conn.execute("""
                INSERT INTO apex_signals (
                    signal_id, ticker, direction, session_date, created_at,
                    entry_price, entry_low, entry_high, stop, target1, target2,
                    risk_points, contract, stage, pine_confirmed, ici, flow_score,
                    conviction, context_json, status, last_price, samples, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'OPEN', ?, 0, ?)
            """, (
                signal_id, ticker, ctx["direction"], now.strftime("%Y-%m-%d"), now.isoformat(),
                ctx["entry_price"], ctx["entry_low"], ctx["entry_high"], ctx["stop"],
                ctx["target1"], ctx["target2"], ctx["risk_points"], ctx["contract"],
                ctx["stage"], ctx["pine_confirmed"], ctx["ici"], ctx["flow_score"],
                ctx["conviction"], ctx["context_json"], ctx["entry_price"], now.isoformat(),
            ))
            conn.commit()
            return signal_id
        except Exception as e:
            print(f"log_apex_signal error ({ticker}): {e}", flush=True)
            return None
        finally:
            conn.close()


from engine.signal_integrity_guard import evaluate_signal_thresholds, finite_number


def update_open_signals(ticker, price, session_state):
    """Sample price for every OPEN signal on this ticker: update MFE/MAE and resolve
    WIN / LOSS / EXPIRED. Sampled resolution — if a target and the stop are both crossed
    between samples we count the stop (never overstate win rate). Returns resolved count."""
    if not SPINE_AVAILABLE:
        return 0
    price = _spine_num(price)
    resolved = 0
    now = now_et()
    with SPINE_LOCK:
        conn = _spine_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM apex_signals WHERE ticker=? AND status='OPEN'", (ticker,)
            ).fetchall()
            for row in rows:
                entry = finite_number(row["entry_price"])
                stop = finite_number(row["stop"])
                t1 = finite_number(row["target1"])
                t2 = finite_number(row["target2"])
                raw_risk = finite_number(row["risk_points"])
                risk = raw_risk if raw_risk is not None and raw_risk > 0 else (
                    abs(entry - stop) if entry is not None and stop is not None and entry != stop else 1.0
                )
                is_call = row["direction"] == "CALL"
                fav = ((price - entry) if is_call else (entry - price)) if price is not None and entry is not None else None
                mfe = finite_number(row["mfe"]) or 0.0
                mae = finite_number(row["mae"]) or 0.0
                if fav is not None:
                    if fav > mfe: mfe = fav
                    if -fav > mae: mae = -fav

                status, exit_price, exit_reason = "OPEN", None, None
                reason, level, missing = evaluate_signal_thresholds(
                    price, row["direction"], stop, t1, t2
                )
                if missing:
                    print(f"[APEX SIGNAL INTEGRITY] ticker={ticker} signal_id={row['id']} "
                          f"missing={','.join(missing)} threshold_resolution=ABSTAIN", flush=True)
                if reason and entry is not None:
                    status = "LOSS" if reason == "STOP" else "WIN"
                    exit_price, exit_reason = level, reason

                try:
                    opened = dt.datetime.fromisoformat(row["created_at"])
                    held_s = int((now - opened).total_seconds())
                except Exception:
                    held_s = None
                session_over = session_state != "MARKET_OPEN"
                too_long = held_s is not None and held_s > SPINE_MAX_HOLD_MIN * 60
                if status == "OPEN" and (session_over or too_long):
                    status = "EXPIRED"
                    exit_price = price if price is not None else row["last_price"]
                    exit_reason = "SESSION_END" if session_over else "MAX_HOLD"

                if status == "OPEN":
                    conn.execute(
                        "UPDATE apex_signals SET mfe=?, mae=?, mfe_r=?, mae_r=?, last_price=?, "
                        "samples=samples+1, updated_at=? WHERE id=?",
                        (mfe, mae, mfe / risk, mae / risk, price, now.isoformat(), row["id"]),
                    )
                else:
                    ex = exit_price if exit_price is not None else (price if price is not None else entry)
                    if ex is None or entry is None:
                        # Do not manufacture an outcome from absent prices.
                        conn.execute(
                            "UPDATE apex_signals SET mfe=?, mae=?, mfe_r=?, mae_r=?, updated_at=? WHERE id=?",
                            (mfe, mae, mfe / risk, mae / risk, now.isoformat(), row["id"]),
                        )
                        continue
                    signed = (ex - entry) if is_call else (entry - ex)
                    conn.execute(
                        "UPDATE apex_signals SET status=?, mfe=?, mae=?, mfe_r=?, mae_r=?, "
                        "last_price=?, samples=samples+1, exit_price=?, exit_at=?, exit_reason=?, "
                        "hold_seconds=?, outcome_r=?, updated_at=? WHERE id=?",
                        (status, mfe, mae, mfe / risk, mae / risk, price, ex, now.isoformat(),
                         exit_reason, held_s, signed / risk, now.isoformat(), row["id"]),
                    )
                    resolved += 1
            conn.commit()
        except Exception as e:
            print(f"update_open_signals error ({ticker}): {e}", flush=True)
        finally:
            conn.close()
    return resolved


def _spine_ingest(ticker, result):
    """Non-fatal per-scan hook: update open signals first (freeing a resolved slot),
    then log a fresh signal if the current read is actionable."""
    if not SPINE_AVAILABLE:
        return
    try:
        ms = result.get("market_state") or {}
        price = ms.get("price")
        session_state = (result.get("session") or {}).get("session_state") or ms.get("session_state") or session_status()
        update_open_signals(ticker, price, session_state)
        log_apex_signal(ticker, result, session_state)
    except Exception as e:
        print(f"_spine_ingest error ({ticker}): {e}", flush=True)


def signal_spine_stats(direction=None):
    """Aggregate edge statistics over resolved signals. Every figure is measured from
    realized outcomes. win_rate is over decided trades (WIN+LOSS), excluding EXPIRED."""
    empty = {
        "available": SPINE_AVAILABLE, "ready": False, "n_total": 0, "n_open": 0,
        "n_resolved": 0, "wins": 0, "losses": 0, "expired": 0, "win_rate": None,
        "avg_outcome_r": None, "avg_hold_min": None, "avg_mfe_r": None,
        "avg_mae_r": None, "min_sample_for_confidence": 20,
    }
    if not SPINE_AVAILABLE:
        return empty
    with SPINE_LOCK:
        conn = _spine_conn()
        try:
            where = "" if not direction else f" AND direction='{direction.upper()}'"
            rows = conn.execute(
                f"SELECT status, outcome_r, hold_seconds, mfe_r, mae_r FROM apex_signals WHERE 1=1{where}"
            ).fetchall()
        except Exception as e:
            print(f"signal_spine_stats error: {e}", flush=True)
            return empty
        finally:
            conn.close()

    n_open = sum(1 for r in rows if r["status"] == "OPEN")
    wins   = [r for r in rows if r["status"] == "WIN"]
    losses = [r for r in rows if r["status"] == "LOSS"]
    expired = [r for r in rows if r["status"] == "EXPIRED"]
    decided = wins + losses
    resolved = decided + expired

    def _avg(vals):
        vals = [v for v in vals if v is not None]
        return round(sum(vals) / len(vals), 3) if vals else None

    avg_hold_s = _avg([r["hold_seconds"] for r in resolved])
    return {
        "available": True,
        "ready": len(resolved) > 0,
        "n_total": len(rows),
        "n_open": n_open,
        "n_resolved": len(resolved),
        "wins": len(wins),
        "losses": len(losses),
        "expired": len(expired),
        "win_rate": round(100 * len(wins) / len(decided), 1) if decided else None,
        "avg_outcome_r": _avg([r["outcome_r"] for r in resolved]),
        "avg_hold_min": round(avg_hold_s / 60, 1) if avg_hold_s is not None else None,
        "avg_mfe_r": _avg([r["mfe_r"] for r in resolved]),
        "avg_mae_r": _avg([r["mae_r"] for r in resolved]),
        "min_sample_for_confidence": 20,
    }


def get_apex_signals(limit=50, status=None):
    """Return recent signals (newest first) as plain dicts for the API / Signal Log."""
    if not SPINE_AVAILABLE:
        return []
    with SPINE_LOCK:
        conn = _spine_conn()
        try:
            q = "SELECT * FROM apex_signals"
            params = ()
            if status:
                q += " WHERE status=?"; params = (status.upper(),)
            q += " ORDER BY id DESC LIMIT ?"
            params = params + (int(limit),)
            rows = conn.execute(q, params).fetchall()
            return [dict(r) for r in rows]
        except Exception as e:
            print(f"get_apex_signals error: {e}", flush=True)
            return []
        finally:
            conn.close()


def _bar_date(bar: dict) -> Optional[dt.date]:
    ts = bar.get("t")
    if not ts:
        return None
    try:
        return dt.datetime.fromtimestamp(ts / 1000, tz=dt.timezone.utc).date()
    except Exception:
        return None


def score_bucket(score: float) -> str:
    if score >= 90:
        return "90-100"
    if score >= 85:
        return "85-89"
    if score >= 78:
        return "78-84"
    return "<78"


def backtest_stats() -> Dict[str, Any]:
    if not TRACKING_ENABLED or not TRACKING_AVAILABLE:
        return {"enabled": False, "buckets": []}
    conn = get_db_connection()
    try:
        rows = conn.execute("SELECT * FROM tracked_ideas WHERE outcome IS NOT NULL AND outcome != 'EXPIRED'").fetchall()
        total_open = conn.execute("SELECT COUNT(*) AS c FROM tracked_ideas WHERE outcome IS NULL").fetchone()["c"]
        total_expired = conn.execute("SELECT COUNT(*) AS c FROM tracked_ideas WHERE outcome = 'EXPIRED'").fetchone()["c"]
    finally:
        conn.close()

    grouped: Dict[Tuple[str, str], List[sqlite3.Row]] = {}
    for r in rows:
        key = (score_bucket(r["final_score"] or 0), r["direction"])
        grouped.setdefault(key, []).append(r)

    buckets = []
    for (bucket, direction), group in sorted(grouped.items()):
        n = len(group)
        wins = [r for r in group if r["outcome"] in ("T1", "T2")]
        win_rate = round(len(wins) / n * 100, 1) if n else None
        days_to_win = [r["trading_days_to_resolution"] for r in wins if r["trading_days_to_resolution"] is not None]
        days_to_stop = [r["trading_days_to_resolution"] for r in group if r["outcome"] == "STOP" and r["trading_days_to_resolution"] is not None]
        buckets.append({
            "score_bucket": bucket,
            "direction": direction,
            "n": n,
            "sufficient_sample": n >= TRACK_MIN_SAMPLE,
            "win_rate_pct": win_rate,
            "median_days_to_win": round(statistics.median(days_to_win), 1) if days_to_win else None,
            "median_days_to_stop": round(statistics.median(days_to_stop), 1) if days_to_stop else None,
        })
    return {
        "enabled": True,
        "min_sample_for_display": TRACK_MIN_SAMPLE,
        "open_positions": total_open,
        "expired_positions": total_expired,
        "buckets": buckets,
    }


def trade_plan(idea: Dict[str, Any]) -> Dict[str, Any]:
    trader_type, direction, score, price, atr_value = idea["trader_type"], idea["direction"], idea["final_score"], idea["price"], idea["atr"]
    if direction == "CALL":
        stock_stop = price - max(atr_value * 0.8, price * 0.015)
        t1 = price + max(atr_value * 1.0, price * 0.02)
        t2 = price + max(atr_value * 1.8, price * 0.035)
    else:
        stock_stop = price + max(atr_value * 0.8, price * 0.015)
        t1 = price - max(atr_value * 1.0, price * 0.02)
        t2 = price - max(atr_value * 1.8, price * 0.035)

    # Rough, explicitly approximate timing estimate: trading days = price distance /
    # daily ATR. This assumes an average-volatility day in a straight line toward the
    # target, which real breakouts/accumulation moves rarely do -- it's a scale-of-patience
    # ballpark (e.g. "expect low single-digit days"), not a forecast of when it'll trigger
    # or how long to hold. There is no model here for *when* the trigger condition fires.
    atr_days_t1 = round(abs(t1 - price) / atr_value, 1) if atr_value > 0 else None
    atr_days_t2 = round(abs(t2 - price) / atr_value, 1) if atr_value > 0 else None
    atr_days_stop = round(abs(price - stock_stop) / atr_value, 1) if atr_value > 0 else None

    return {
        "confirmation_trigger": "Enter only after 5-min reclaim/rejection of VWAP/EMA8 with volume expansion; no chase outside the zone.",
        "entry_range": f"{idea['buy_zone_low']:.2f} - {idea['buy_zone_high']:.2f}",
        "stock_stop": round(stock_stop, 2),
        "target_1_price": round(t1, 2),
        "target_2_price": round(t2, 2),
        "targets": ["Fast profit: +20% option gain", "Target 1: +30% to +40% option gain", "Target 2: +60% to +100% option gain if trend holds"],
        "stop_loss": "Option hard stop -25% to -35%, or stock invalidates the listed stock stop.",
        "time_stop": "Swing: reduce/exit if no follow-through in 2-3 sessions. 0DTE: hard exit by 3:30 PM ET.",
        "position_plan": "Scale size by conviction; protect gains fast, leave runner only while EMA/VWAP trend holds.",
        "atr_days_to_t1": atr_days_t1,
        "atr_days_to_t2": atr_days_t2,
        "atr_days_to_stop": atr_days_stop,
    }


def analyze_ticker(ticker: str, regime: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    daily = get_daily_bars(ticker)
    intraday = get_live_intraday_bars(ticker, 5, 3)
    tech = technical_layer(ticker, daily, intraday)
    if not tech or tech["direction"] == "NEUTRAL":
        return None, {"ticker": ticker, "direction": (tech or {}).get("direction", "NEUTRAL"), "excluded_reason": "No directional technical setup (NEUTRAL or insufficient bars)."}
    flow = quantdata_flow_layer(ticker)
    order = quantdata_order_flow_layer(ticker)
    dark = quantdata_dark_pool_layer(ticker)
    levels = quantdata_dark_pool_levels_layer(ticker, tech["price"])
    cat = catalyst_layer(ticker)
    rs = relative_strength_score(ticker, daily, safe_float(regime.get("spy_20d_return")))
    accumulation = institutional_accumulation_layer(tech["direction"], flow, order, dark, levels, cat, rs, tech)

    # Direction-aware flow: a low call ratio can support put ideas.
    flow_score = flow["flow_score"]
    if tech["direction"] == "PUT":
        flow_score = 100 - flow_score

    order_score = safe_float(order.get("order_flow_score"), 50.0)
    if tech["direction"] == "PUT":
        order_score = 100 - order_score
    final = (
        tech["technical_score"] * 0.20 +
        flow_score * 0.28 +
        order_score * 0.12 +
        cat["catalyst_score"] * 0.13 +
        rs["relative_strength_score"] * 0.10 +
        regime["market_regime_score"] * 0.07 +
        accumulation["accumulation_score"] * 0.10
    )
    if regime["market_regime"] == "DEFENSIVE" and tech["direction"] == "CALL":
        final -= 5
    final = round(max(0, min(final, 100)), 1)
    debug = {
        "ticker": ticker,
        "direction": tech["direction"],
        "final_score": final,
        "technical_score": tech["technical_score"],
        "flow_score": round(flow_score, 1),
        "order_flow_score": round(order_score, 1),
        "dark_pool_score": dark.get("dark_pool_score"),
        "dark_pool_levels_score": levels.get("dark_pool_levels_score"),
        "catalyst_score": cat["catalyst_score"],
        "relative_strength_score": rs["relative_strength_score"],
        "accumulation_score": accumulation["accumulation_score"],
        "buy_zone_status": tech.get("buy_zone_status"),
        "distance_to_buy_zone_pct": tech.get("distance_to_buy_zone_pct"),
    }
    if final < MIN_FINAL_SCORE:
        debug["excluded_reason"] = f"final_score {final} below MIN_FINAL_SCORE {MIN_FINAL_SCORE}"
        return None, debug
    debug["excluded_reason"] = None

    approaching = tech["distance_to_buy_zone_pct"] <= PREBREAKOUT_DISTANCE_PCT and "INSIDE" not in tech["buy_zone_status"] and (final >= MIN_ALERT_SCORE - 5 or accumulation["accumulation_score"] >= MIN_ACCUMULATION_SCORE)
    ready = "INSIDE BUY ZONE" in tech["buy_zone_status"] and final >= MIN_ALERT_SCORE
    status = "READY - IN BUY ZONE" if ready else "PRE-BREAKOUT WATCHLIST" if approaching else "ACCUMULATION WATCHLIST" if accumulation["accumulation_score"] >= MIN_ACCUMULATION_SCORE else "WATCHLIST - WAIT FOR ZONE"
    trade_permission = "TRUE" if ready and session_status() == "MARKET_OPEN" else "DO NOT TRADE"
    trader_type = "0DTE" if ticker in {"SPY", "QQQ"} and session_status() == "MARKET_OPEN" else "SWING"
    if ticker not in {"SPY", "QQQ"} and final >= 88 and tech["price"] > tech["ema200"]:
        trader_type = "SWING/LEAP CANDIDATE"

    idea = {**tech, **flow, **order, **dark, **levels, **cat, **rs, **regime, **accumulation}
    idea.update({
        "ticker": ticker,
        "grade": final_grade(final),
        "final_score": final,
        "conviction_score": final,
        "flow_score_directional": round(flow_score, 1),
        "order_flow_score_directional": round(order_score, 1),
        "status": status,
        "trade_permission": trade_permission,
        "trader_type": trader_type,
        "strategy": "APEX 3.4.2 institutional forecast + Greek-aware risk engine",
        "no_trade_reason": "Waiting for buy-zone confirmation." if trade_permission != "TRUE" else "",
        "notes": tech["technical_notes"] + flow.get("flow_notes", []) + order.get("order_flow_notes", []) + dark.get("dark_pool_notes", []) + levels.get("dark_pool_levels_notes", []) + cat.get("catalyst_notes", []) + rs.get("relative_strength_notes", []) + accumulation.get("accumulation_notes", []),
    })
    idea.update(trade_plan(idea))
    idea.update(breakout_probability_layer(idea))

    option = pick_option_contract(ticker, tech["direction"], "SWING" if "SWING" in trader_type else "LEAP", tech["price"])
    if option:
        stop_distance_pct = abs(idea["price"] - idea["stock_stop"]) / idea["price"] if idea.get("price") else 0.0
        option_stop_pct = estimate_option_stop_pct(option, idea["price"], idea["stock_stop"])
        contracts = position_contracts(option.get("ask") or option.get("mid") or 0, final, option_stop_pct)
        idea.update({"option_contract": option["label"], "option_ticker": option["ticker"], "estimated_option_entry": option["mid"], "recommended_contracts": contracts, "confidence_size_pct": confidence_size_pct(final), "option_liquidity": f"Spread {option['spread_pct']:.1%}, OI {option['open_interest']}, Vol {option['volume']}, Delta {option.get('delta', 0):.2f}, IV {option.get('iv', 0):.1%}, evaluated {option.get('contracts_evaluated', 0)} contracts", "estimated_option_stop_pct": round(option_stop_pct * 100, 1), "sizing_basis": f"Greek-aware sizing: stock stop {stop_distance_pct:.1%} implies approx {option_stop_pct:.1%} option risk."})

        # Exact, fillable execution numbers for the option leg. This is a single-leg
        # long call/put (never a multi-leg spread), so the trade is always a DEBIT --
        # premium paid up front, max loss capped at that debit (before the stop is hit).
        entry_limit = round(option["mid"], 2)
        bid, ask = option.get("bid", 0.0), option.get("ask", 0.0)
        stop_price = round(entry_limit * (1 - option_stop_pct), 2)
        exit_fast = round(entry_limit * 1.20, 2)
        exit_t1 = round(entry_limit * 1.35, 2)
        exit_t2 = round(entry_limit * 1.80, 2)
        per_contract_debit = round(entry_limit * 100, 2)
        total_debit = round(per_contract_debit * max(contracts, 1), 2)
        quote_ts_ns = option.get("quote_timestamp_ns")
        quote_updated_at = None
        if quote_ts_ns:
            try:
                quote_updated_at = dt.datetime.fromtimestamp(quote_ts_ns / 1e9, tz=dt.timezone.utc).isoformat()
            except Exception:
                quote_updated_at = None
        idea.update({
            "trade_side": "DEBIT",
            "option_entry_limit": entry_limit,
            "option_bid": round(bid, 2),
            "option_ask": round(ask, 2),
            "option_bid_ask_spread": round(ask - bid, 2),
            "option_spread_pct": option.get("spread_pct"),
            "option_stop_price": stop_price,
            "option_exit_fast": exit_fast,
            "option_exit_target_1": exit_t1,
            "option_exit_target_2": exit_t2,
            "per_contract_debit": per_contract_debit,
            "total_debit": total_debit,
            "quote_source": option.get("quote_source", "estimated"),
            "greeks_source": option.get("greeks_source", "estimated"),
            "option_quote_updated_at": quote_updated_at,
            "option_quote_timeframe": option.get("quote_timeframe"),
        })
    else:
        idea.update({"option_contract": "No clean contract found yet", "option_ticker": None, "estimated_option_entry": None, "recommended_contracts": 0, "confidence_size_pct": confidence_size_pct(final), "option_liquidity": "Wait for liquid contract selection.", "trade_side": None, "option_entry_limit": None, "option_stop_price": None, "option_exit_fast": None, "option_exit_target_1": None, "option_exit_target_2": None, "per_contract_debit": None, "total_debit": None, "quote_source": None, "greeks_source": None, "option_quote_updated_at": None, "option_quote_timeframe": None})
    return idea, debug


def send_telegram(text: str) -> bool:
    if not SEND_TELEGRAM or not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        r = requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text}, timeout=10)
        return r.status_code == 200
    except Exception as e:
        print(_redact(f"Telegram failed: {e}"), flush=True)
        return False


def maybe_alert(idea: Dict[str, Any]) -> None:
    if idea.get("final_score", 0) < MIN_ALERT_SCORE:
        return
    if not (idea.get("status") in {"READY - IN BUY ZONE", "PRE-BREAKOUT WATCHLIST", "ACCUMULATION WATCHLIST"}):
        return
    key = f"{now_et().date()}-{idea['ticker']}-{idea['direction']}-{idea['status']}"
    with SENT_ALERTS_LOCK:
        if key in SENT_ALERTS:
            return
        SENT_ALERTS.add(key)
    text = (
        f"🚨 APEX 3.3 {idea['status']}\n\n"
        f"Ticker: {idea['ticker']} | {idea['direction']} | Grade: {idea['grade']}\n"
        f"Final Score: {idea['final_score']} | Accumulation: {idea.get('accumulation_score')} | Breakout Prob: {idea.get('breakout_probability')}%\n"
        f"Flow: {idea['flow_score_directional']} | Dark: {idea.get('dark_pool_score')} | Catalyst: {idea['catalyst_score']}\n"
        f"Buy Zone: {idea['entry_range']} | Price: {idea['price']}\n"
        f"Regime: {idea['market_regime']} | Contract: {idea['option_contract']}\n"
        f"Trigger: {idea['confirmation_trigger']}\nStop: {idea['stop_loss']}"
    )
    if not send_telegram(text):
        # Sending failed -- allow a retry on a later scan instead of permanently
        # treating this idea/status as already-alerted.
        with SENT_ALERTS_LOCK:
            SENT_ALERTS.discard(key)


def _record_scanner_coverage(event: str, **kwargs) -> None:
    try:
        from engine.scanner_coverage_authority import record
        record(event, **kwargs)
    except Exception:
        pass  # Observability must never change scanning outcomes.


def run_scan_once(force: bool = False, source: str = "SCHEDULER") -> bool:
    # Central entry-point gate applies to scheduled and HTTP-triggered scans.
    # force bypasses cadence/normal scan selection, never market-session safety.
    from engine.scanner_entrypoint_policy import scan_session_allowed
    _entry_session = session_status()
    if not scan_session_allowed(_entry_session):
        with STATE_LOCK:
            STATE["last_scan_status"] = f"SCAN_SESSION_BLOCKED: {_entry_session} ({source})"
            _SCAN_COMPLETION_RUNTIME["last_result"] = "SESSION_BLOCKED"
        return False
    # Diagnostic-only: failures in telemetry must never prevent a market scan.
    _coverage_id = None
    _scan_memory_start = None
    try:
        from engine.paired_runtime_diagnostics import new_cycle_id, scan_event, begin_stage
        _coverage_id = new_cycle_id("scan")
        _scan_memory_start = begin_stage(_coverage_id, "FULL_SCAN")
        scan_event(_coverage_id, "ATTEMPT", details={"force": bool(force), "source": str(source), "session": _entry_session})
    except Exception as _diagnostic_exc:
        print(f"[APEX DIAGNOSTICS] scan trace unavailable: {type(_diagnostic_exc).__name__}", flush=True)
    _attempt_at = dt.datetime.now(dt.timezone.utc).isoformat()
    _journal_attempt_id = __import__("uuid").uuid4().hex
    with STATE_LOCK:
        _SCAN_COMPLETION_RUNTIME["scan_attempts"] += 1
        _SCAN_COMPLETION_RUNTIME["last_attempt_at"] = _attempt_at
    _record_scanner_coverage("ATTEMPT", occurred_at=_attempt_at, attempt_id=_journal_attempt_id)
    if not SCAN_LOCK.acquire(blocking=False):
        with STATE_LOCK:
            _SCAN_COMPLETION_RUNTIME["scan_lock_skips"] += 1
            _SCAN_COMPLETION_RUNTIME["last_lock_skip_at"] = _attempt_at
            _SCAN_COMPLETION_RUNTIME["last_result"] = "LOCK_BUSY"
            STATE["last_scan_status"] = "Scan scheduler lock busy; duplicate request skipped."
        if _coverage_id is not None:
            try:
                from engine.paired_runtime_diagnostics import scan_event, end_stage
                scan_event(_coverage_id, "SKIPPED", reason="LOCK_BUSY")
                if _scan_memory_start is not None:
                    end_stage(_coverage_id, "FULL_SCAN", _scan_memory_start, outcome="LOCK_BUSY")
            except Exception as _diagnostic_exc:
                print(f"[APEX DIAGNOSTICS] lock trace unavailable: {type(_diagnostic_exc).__name__}", flush=True)
        _record_scanner_coverage("LOCK_BUSY", occurred_at=_attempt_at, attempt_id=_journal_attempt_id)
        return False
    scan_start = time.monotonic()
    with STATE_LOCK:
        _SCAN_COMPLETION_RUNTIME["last_lock_acquired_at"] = _attempt_at
        _SCAN_COMPLETION_RUNTIME["last_result"] = "RUNNING"
    try:
        print(f"🔥 APEX ENGINE {VERSION} SCAN START 🔥", flush=True)
        BREAKER.reset()
        with STATE_LOCK:
            STATE["last_scan_status"] = "Scan running..."
            STATE["last_error"] = None
            STATE["scan_in_progress"] = True
            STATE["scan_started_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        regime = market_regime_layer()
        universe = get_dynamic_tickers()
        ideas: List[Dict[str, Any]] = []
        debug_records: List[Dict[str, Any]] = []
        completed = 0
        with ThreadPoolExecutor(max_workers=max(1, SCAN_WORKERS), thread_name_prefix="apex-ticker") as pool:
            futures = {pool.submit(analyze_ticker, ticker, regime): ticker for ticker in universe}
            for future in as_completed(futures):
                ticker = futures[future]
                completed += 1
                try:
                    idea, debug = future.result()
                    debug_records.append(debug)
                    if idea:
                        ideas.append(idea)
                        maybe_alert(idea)
                        record_idea_if_new(idea)
                except Exception as e:
                    debug_records.append({"ticker": ticker, "excluded_reason": f"Exception during analysis: {e}"})
                    print(f"Error scanning {ticker}: {e}", flush=True)
                if completed % 10 == 0 or completed == len(universe):
                    with STATE_LOCK:
                        STATE["last_scan_status"] = f"Scan running... {completed}/{len(universe)} tickers analyzed"
        ideas.sort(key=lambda x: (x.get("status") == "READY - IN BUY ZONE", x.get("status") == "PRE-BREAKOUT WATCHLIST", x.get("status") == "ACCUMULATION WATCHLIST", x.get("breakout_probability", 0), x.get("final_score", 0)), reverse=True)
        # Closest-to-qualifying tickers, even when nothing actually qualified -- sorted
        # by final_score descending so you can see how close the scan got to MIN_FINAL_SCORE.
        near_misses = sorted(
            [d for d in debug_records if d.get("final_score") is not None],
            key=lambda d: d.get("final_score", 0), reverse=True,
        )[:10]
        duration = round(time.monotonic() - scan_start, 1)
        with STATE_LOCK:
            STATE.update({
                "mode": VERSION,
                "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "updated_at_et": now_et().strftime("%Y-%m-%d %I:%M:%S %p ET"),
                "session": session_status(),
                "ticker_universe": universe,
                "ticker_count": len(universe),
                "market_regime": regime,
                "ideas": ideas,
                "scan_debug": near_misses,
                "last_scan_status": f"Scan complete in {duration}s. Qualified ideas: {len(ideas)}",
                "last_error": None,
                "scanner_started": SCANNER_STARTED,
                "scan_in_progress": False,
                "last_scan_duration_seconds": duration,
                "circuit_breaker": BREAKER.snapshot(),
                # last_result is populated by /api/institutional_os, not the scanner
            })
            status = STATE["last_scan_status"]
            _SCAN_COMPLETION_RUNTIME["scan_completed"] += 1
            _SCAN_COMPLETION_RUNTIME["last_completed_at"] = STATE.get("updated_at")
            _SCAN_COMPLETION_RUNTIME["last_duration_seconds"] = duration
            _SCAN_COMPLETION_RUNTIME["last_failure"] = None
            _SCAN_COMPLETION_RUNTIME["last_result"] = "COMPLETED"
        _record_scanner_coverage("COMPLETED", duration=duration, attempt_id=_journal_attempt_id)
        print(status, flush=True)
        if _coverage_id is not None:
            try:
                from engine.paired_runtime_diagnostics import scan_event
                scan_event(_coverage_id, "COMPLETED", details={"duration_seconds": duration})
            except Exception as _diagnostic_exc:
                print(f"[APEX DIAGNOSTICS] completion trace unavailable: {type(_diagnostic_exc).__name__}", flush=True)
        return True
    except Exception as e:
        with STATE_LOCK:
            STATE["last_error"] = str(e)
            STATE["last_scan_status"] = "Scan failed"
            STATE["scan_in_progress"] = False
            _SCAN_COMPLETION_RUNTIME["scan_failures"] += 1
            _SCAN_COMPLETION_RUNTIME["last_failure_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            _SCAN_COMPLETION_RUNTIME["last_failure"] = f"{type(e).__name__}: {e}"
            _SCAN_COMPLETION_RUNTIME["last_result"] = "FAILED"
        _record_scanner_coverage("FAILED", reason=type(e).__name__, attempt_id=_journal_attempt_id)
        print(f"Fatal scan error: {e}", flush=True)
        if _coverage_id is not None:
            try:
                from engine.paired_runtime_diagnostics import scan_event
                scan_event(_coverage_id, "FAILED", reason=type(e).__name__)
            except Exception as _diagnostic_exc:
                print(f"[APEX DIAGNOSTICS] failure trace unavailable: {type(_diagnostic_exc).__name__}", flush=True)
        return False
    finally:
        if _coverage_id is not None and _scan_memory_start is not None:
            try:
                from engine.paired_runtime_diagnostics import end_stage
                end_stage(_coverage_id, "FULL_SCAN", _scan_memory_start, outcome=str(_SCAN_COMPLETION_RUNTIME.get("last_result")))
            except Exception as _diagnostic_exc:
                print(f"[APEX DIAGNOSTICS] memory trace unavailable: {type(_diagnostic_exc).__name__}", flush=True)
        SCAN_LOCK.release()
        with STATE_LOCK:
            _SCAN_COMPLETION_RUNTIME["last_lock_released_at"] = dt.datetime.now(dt.timezone.utc).isoformat()


def scanner_loop() -> None:
    with STATE_LOCK:
        STATE["scanner_heartbeat_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        STATE["scanner_thread_alive"] = True
    init_tracking_db()
    last_resolution_date: Optional[dt.date] = None
    time.sleep(2)
    while True:
        _scheduler_cycle_start = time.monotonic()
        with STATE_LOCK:
            _SCAN_COMPLETION_RUNTIME["last_scheduler_iteration_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        # Scanner scheduler cadence is independent of background evidence heartbeat.
        try:
            from engine.paired_runtime_diagnostics import new_cycle_id, scan_event
            scan_event(new_cycle_id("scheduler"), "SCHEDULER_ITERATION", details={"session": session_status()})
        except Exception as _diagnostic_exc:
            print(f"[APEX DIAGNOSTICS] scheduler trace unavailable: {type(_diagnostic_exc).__name__}", flush=True)
        with STATE_LOCK:
            STATE["scanner_heartbeat_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        try:
            _scan_ran = run_scan_once(source="SCHEDULER")
            # APEX 69.10.7: a transient duplicate/lock collision must not cost a
            # full scanner cadence. Retry once after a short bounded wait. This
            # never bypasses the lock and therefore cannot create concurrent scans.
            if not _scan_ran and _SCAN_COMPLETION_RUNTIME.get("last_result") == "LOCK_BUSY":
                _retry_s = max(1, min(15, int(os.getenv("APEX_SCANNER_LOCK_RETRY_SECONDS", "5"))))
                time.sleep(_retry_s)
                with STATE_LOCK:
                    _SCAN_COMPLETION_RUNTIME["scheduler_lock_retries"] += 1
                run_scan_once(source="SCHEDULER_LOCK_RETRY")
        except Exception as e:
            # run_scan_once() already catches its own exceptions internally. This is a
            # last-resort backstop: if something still slips through (or raises outside
            # that try, e.g. during lock acquisition), it must not be allowed to kill
            # this thread silently. Without this, a dead thread looks identical to a
            # slow one -- STATE just freezes on "first scan pending" forever with no
            # last_error to explain why.
            with STATE_LOCK:
                STATE["last_error"] = f"Scanner thread error (recovered): {e}"
                STATE["last_scan_status"] = "Scanner hit an unexpected error; will retry next cycle."
                STATE["scan_in_progress"] = False
            print(f"Scanner loop exception (recovered, thread continues): {e}", flush=True)
        # Post-scan work remains serial to preserve SQLite/feature identity safety.
        # Deadline gates isolate expensive optional work without unsafe background
        # threads. Timing begins AFTER the scan, not at scheduler iteration start.
        from engine.post_scan_deadline import deadline_seconds, should_defer, safe_positive_seconds
        _post_scan_start = time.monotonic()
        _post_scan_phases = {}
        _phase_start = time.monotonic()
        _deadline = safe_positive_seconds(os.getenv("HEALTH_STALE_AFTER_S", "180"), 180.0)
        _reserve = safe_positive_seconds(os.getenv("APEX_POST_SCAN_RESERVE_SECONDS", "45"), 45.0)
        with STATE_LOCK:
            _SCAN_COMPLETION_RUNTIME["post_scan_deadline_seconds"] = _deadline
        # APEX 7.6.0: refresh the institutional bus headlessly so premium and
        # directional alerts fire even when no dashboard is polling. Reuses the
        # exact /api/institutional_os composition (no duplicate pipeline); the
        # route's in-progress guard prevents double-compute if a dashboard is
        # also open. Gated to actionable sessions to conserve API calls.
        if COMPOSE_IOS_IN_SCANNER:
            try:
                if session_status() in IOS_COMPOSE_SESSIONS:
                    compose_institutional_os_headless(ASSISTANT_TICKER)
            except Exception as e:
                print(f"Headless IOS compose error (recovered): {e}", flush=True)
        today = now_et().date()
        if TRACKING_ENABLED and today != last_resolution_date:
            try:
                resolved = resolve_open_trades()
                last_resolution_date = today
                if resolved:
                    print(f"Backtest tracking: resolved {resolved} trade(s) today.", flush=True)
            except Exception as e:
                print(f"resolve_open_trades error (recovered): {e}", flush=True)
        # Auto-score any Pine signals now old enough (SPX MFE/MAE over the eval window).
        if globals().get("SIGEVAL_AVAILABLE"):
            try:
                def _sigeval_sync(recv_at, patch):
                    with STATE_LOCK:
                        for s in SCANNER_STATE.get("signal_log", []):
                            if s.get("received_at") == recv_at:
                                s.update(patch)
                                break
                _n = _sigeval.mark_due_signals(get_intraday_bars, on_marked=_sigeval_sync)
                if _n:
                    print(f"signal_evaluator: marked {_n} signal(s).", flush=True)
                _sync = _sigeval.sync_completed_to_learning()
                if _sync.get("synced"):
                    print(f"signal_evaluator: promoted {_sync['synced']} simulated trigger trade(s) to Phase 22.", flush=True)
            except Exception as e:
                print(f"signal_evaluator mark error (recovered): {e}", flush=True)
        # APEX 7.6.0: settle any premium structures whose 0DTE session has closed,
        # reusing the same SPX bar-sampling spine as the directional grader.
        if PREMIUM_STRATEGY_AVAILABLE and premium_grade_due is not None:
            try:
                _pg = premium_grade_due(get_intraday_bars, now_et)
                if _pg:
                    print(f"premium_strategy: graded {_pg} recommendation(s).", flush=True)
            except Exception as e:
                print(f"premium grade error (recovered): {e}", flush=True)
        _post_scan_phases["auxiliary"] = round(time.monotonic() - _phase_start, 3)
        _phase_start = time.monotonic()
        # APEX 9 Step 4.1 / 5a.1 + 69.10.2 source-cluster closure: sample theoretical
        # flow P/L and persist sealed-cluster features from one canonical pipeline run. The feature writer itself remains the canonical post-persistence excursion owner.
        # Every cycle publishes an explicit state so zero capture attempts can be
        # distinguished from NO_FLOW, SESSION_GATED, PIPELINE_UNAVAILABLE, or errors.
        _FLOW_LEARNING_RUNTIME["cycles"] += 1
        _FLOW_LEARNING_RUNTIME["last_cycle_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        _flow_session = session_status()
        # Reserve the next full scan's measured runtime and a conservative
        # optional-flow estimate BEFORE starting a non-preemptible DB workload.
        from engine.scanner_cadence_closure import next_scan_sleep
        from engine.scanner_freshness_deadline import deadline_plan, safe_positive
        with STATE_LOCK:
            _expected_scan = _SCAN_COMPLETION_RUNTIME.get("last_duration_seconds")
        _expected_scan = safe_positive(_expected_scan, 90.0)
        _flow_estimate = safe_positive(os.getenv("APEX_FLOW_LEARNING_ESTIMATE_SECONDS", "120"), 120.0)
        from engine.scanner_learning_continuity import assess_learning
        _learning_admission = assess_learning(
            enabled=SAMPLE_FLOW_PL_IN_SCANNER,
            available=FLOW_PL_SAMPLER_AVAILABLE and _flow_pl_run is not None,
            wired=bool(globals().get("_FLOW_PL_SAMPLE_ARGS")),
            session_allowed=_flow_session in FLOW_PL_SAMPLE_SESSIONS,
            stale_seconds=_deadline,
            elapsed_seconds=time.monotonic() - _scheduler_cycle_start,
            next_scan_seconds=_expected_scan,
            reserve_seconds=_reserve,
            estimated_work_seconds=_flow_estimate,
            consecutive_deferrals=_FLOW_LEARNING_RUNTIME.get("consecutive_deadline_deferrals", 0),
            warning_threshold=safe_positive(os.getenv("APEX_FLOW_LEARNING_STARVATION_WARN_CYCLES", "5"), 5),
        )
        _FLOW_LEARNING_RUNTIME.update({
            "consecutive_deadline_deferrals": _learning_admission.consecutive_deferrals,
            "learning_starvation_warning": _learning_admission.starvation_warning,
            "last_learning_budget_seconds": round(_learning_admission.remaining_budget_seconds, 3),
            "last_learning_estimate_seconds": _learning_admission.estimate_seconds,
        })
        if not _learning_admission.admitted:
            _FLOW_LEARNING_RUNTIME.update({
                "last_state": _learning_admission.state,
                "last_skip_reason": (
                    "SCAN_FRESHNESS_PRIORITY" if _learning_admission.state == "DEFERRED_SCANNER_DEADLINE"
                    else _learning_admission.state
                ),
            })
            if _learning_admission.state == "DEFERRED_SCANNER_DEADLINE":
                with STATE_LOCK:
                    _SCAN_COMPLETION_RUNTIME["post_scan_deferred_flow_cycles"] += 1
                if _learning_admission.starvation_warning and _learning_admission.consecutive_deferrals == 5:
                    print("[APEX FLOW LEARNING] deadline starvation detected; no unsafe override permitted", flush=True)
        else:
            _FLOW_LEARNING_RUNTIME["live_session_cycles"] += 1
            try:
                _FLOW_LEARNING_RUNTIME["pipeline_runs"] += 1
                _FLOW_LEARNING_RUNTIME["last_pipeline_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
                _res = _flow_pl_run(**globals()["_FLOW_PL_SAMPLE_ARGS"], attach_excursions=False) or {}
                _FLOW_LEARNING_RUNTIME["last_pipeline_status"] = _res.get("upstream_status") or ("AVAILABLE" if _res.get("available") else "UNAVAILABLE")
                _fs = int(_res.get("samples_recorded") or 0)
                _clusters = list(_res.get("source_clusters") or [])
                _diag = dict(_res.get("source_diagnostics") or {})
                _FLOW_LEARNING_RUNTIME["samples_recorded"] += _fs
                # ``samples_recorded`` is the legacy flow-P/L observation count,
                # not the count of immutable feature samples. Keep it for API
                # compatibility while publishing the unambiguous name alongside it.
                _FLOW_LEARNING_RUNTIME["flow_pl_observations_recorded"] += _fs
                _FLOW_LEARNING_RUNTIME["source_clusters"] += len(_clusters)
                _FLOW_LEARNING_RUNTIME["raw_flow_rows"] += int(_diag.get("raw_rows") or 0)
                _FLOW_LEARNING_RUNTIME["normalized_flow_rows"] += int(_diag.get("normalized_rows") or 0)
                _FLOW_LEARNING_RUNTIME["classified_flow_events"] += int(_diag.get("classified_events") or 0)
                _FLOW_LEARNING_RUNTIME["unclusterable_flow_events"] += int(_diag.get("unclusterable") or 0)
                _FLOW_LEARNING_RUNTIME["invalid_trade_time"] += int(_diag.get("invalid_trade_time") or 0)
                _FLOW_LEARNING_RUNTIME["last_source_diagnostics"] = _diag
                if _fs:
                    print(f"flow_pl: sampled {_fs} print(s).", flush=True)

                if not _clusters:
                    _reason = (_diag.get("reason") or _res.get("note") or
                               _res.get("upstream_status") or "NO_SOURCE_CLUSTERS")
                    _state = {
                        "NO_NORMALIZED_FLOW_ROWS": "NO_NORMALIZED_FLOW_ROWS",
                        "ALL_CLASSIFIED_EVENTS_UNCLUSTERABLE": "ALL_EVENTS_UNCLUSTERABLE",
                        "CLASSIFIED_WITHOUT_CLUSTER_OUTPUT": "NO_CLUSTER_OUTPUT",
                        "NO_CLASSIFIED_EVENTS": "NO_CLASSIFIED_EVENTS",
                        "PIPELINE_ERROR": "PIPELINE_ERROR",
                    }.get(str(_reason), "NO_SOURCE_CLUSTERS")
                    _FLOW_LEARNING_RUNTIME.update({
                        "last_state": _state,
                        "last_skip_reason": _reason,
                    })
                elif not WRITE_FEATURES_IN_SCANNER:
                    _FLOW_LEARNING_RUNTIME.update({"last_state": "FEATURE_WRITER_DISABLED", "last_skip_reason": "WRITE_FEATURES_IN_SCANNER_FALSE"})
                elif not FEATURE_WRITER_AVAILABLE or _fs_writer is None:
                    _FLOW_LEARNING_RUNTIME.update({"last_state": "FEATURE_WRITER_UNAVAILABLE", "last_skip_reason": "FEATURE_WRITER_UNAVAILABLE"})
                elif _flow_session not in FEATURE_WRITE_SESSIONS:
                    _FLOW_LEARNING_RUNTIME.update({"last_state": "FEATURE_SESSION_GATED", "last_skip_reason": _flow_session})
                else:
                    _n = now_et()
                    _sess = _n.strftime("%Y-%m-%d")
                    with REPLAY_STORE_LOCK:
                        _frames = [f for f in REPLAY_STORE.get(_sess, [])
                                   if str(f.get("ticker", "")).upper() == ASSISTANT_TICKER]
                    _FLOW_LEARNING_RUNTIME["replay_frames_available"] = len(_frames)
                    _FLOW_LEARNING_RUNTIME["last_replay_frame_at"] = (
                        f"{_frames[-1].get('session_date')}T{_frames[-1].get('frame_time')}"
                        if _frames else None)
                    _FLOW_LEARNING_RUNTIME["writer_invocations"] += 1
                    _FLOW_LEARNING_RUNTIME["last_writer_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
                    _rep = _fs_writer.write_samples(
                        priced_clusters=_clusters, replay_rows=_frames,
                        session_date=_sess,
                        now_et_seconds=_n.hour * 3600 + _n.minute * 60 + _n.second,
                        ticker=ASSISTANT_TICKER, defer_excursion_capture=False)
                    _FLOW_LEARNING_RUNTIME["feature_rows_written"] += int(_rep.get("written") or 0)
                    _FLOW_LEARNING_RUNTIME["sealed_feature_candidates"] += int(_rep.get("sealed_candidates") or 0)
                    _FLOW_LEARNING_RUNTIME["skipped_before_persist_no_frame"] += int(_rep.get("skipped_before_persist_no_frame") or 0)
                    _FLOW_LEARNING_RUNTIME["skipped_before_persist_refused"] += int(_rep.get("skipped_before_persist_refused") or 0)
                    _FLOW_LEARNING_RUNTIME["canonical_lookup_missing"] += int(_rep.get("canonical_lookup_missing") or 0)
                    _FLOW_LEARNING_RUNTIME["identity_registration_failures"] += int(_rep.get("identity_registration_failures") or 0)
                    _FLOW_LEARNING_RUNTIME["capture_attempts"] += int(_rep.get("excursion_capture_attempts") or 0)
                    _FLOW_LEARNING_RUNTIME["capture_inserted"] += int(_rep.get("excursions_inserted") or 0)
                    _FLOW_LEARNING_RUNTIME["capture_updated"] += int(_rep.get("excursions_updated") or 0)
                    _FLOW_LEARNING_RUNTIME["capture_missing_pl"] += int(_rep.get("excursion_missing_pl") or 0)
                    _FLOW_LEARNING_RUNTIME["capture_errors"] += int(_rep.get("excursion_capture_errors") or 0)

                    # APEX 69.10.27: now that this cycle's sealed features have
                    # persisted and atomically bound their exact origin event IDs,
                    # re-observe all durable bound origins from current genuine
                    # chain marks. This does not search for or reconstruct owners.
                    _ro = _flow_pl_reobserve_bound_origins(
                        session_date_value=_sess,
                        chain_fetcher=globals()["_FLOW_PL_SAMPLE_ARGS"].get("chain_fetcher"),
                        last_result_provider=globals()["_FLOW_PL_SAMPLE_ARGS"].get("last_result_provider"))
                    _FLOW_LEARNING_RUNTIME["origin_reobservation_candidates"] += int(_ro.get("candidates") or 0)
                    _FLOW_LEARNING_RUNTIME["origin_reobservation_samples_marked"] += int(_ro.get("samples_marked") or 0)
                    _FLOW_LEARNING_RUNTIME["origin_reobservation_inserted"] += int(_ro.get("excursions_inserted") or 0)
                    _FLOW_LEARNING_RUNTIME["origin_reobservation_updated"] += int(_ro.get("excursions_updated") or 0)
                    _FLOW_LEARNING_RUNTIME["origin_reobservation_errors"] += int(_ro.get("errors") or 0)
                    if _rep.get("canonical_lookup_missing"):
                        _writer_state = "CANONICAL_FEATURE_LOOKUP_MISSING"
                    elif _rep.get("identity_registration_failures"):
                        _writer_state = "IDENTITY_REGISTRATION_FAILED"
                    elif _rep.get("excursion_capture_attempts"):
                        _writer_state = "CAPTURE_ATTEMPTED"
                    elif _rep.get("skipped_before_persist_no_frame"):
                        _writer_state = "PRE_PERSIST_REPLAY_FRAME_GATED"
                    else:
                        _writer_state = "WRITER_NO_CAPTURE_TARGET"
                    _FLOW_LEARNING_RUNTIME.update({
                        "last_state": _writer_state,
                        "last_skip_reason": None if _rep.get("excursion_capture_attempts") else ((_rep.get("reasons") or ["NO_SEALED_CAPTURE_TARGET"])[0]),
                    })
                    if _rep.get("excursion_capture_attempts"):
                        print("flow_excursion: attempted "
                              f"{_rep['excursion_capture_attempts']} canonical mark(s); "
                              f"inserted={_rep['excursions_inserted']} "
                              f"updated={_rep['excursions_updated']} "
                              f"missing_pl={_rep['excursion_missing_pl']} "
                              f"errors={_rep['excursion_capture_errors']}", flush=True)
                    if _rep.get("written"):
                        print(f"feature_store: wrote {_rep['written']} sample(s).", flush=True)
                    for _r in (_rep.get("reasons") or [])[:2]:
                        print(f"feature_store: {_r}", flush=True)
            except Exception as e:
                _FLOW_LEARNING_RUNTIME.update({
                    "last_state": "ERROR",
                    "last_skip_reason": f"{type(e).__name__}: {e}",
                })
                print(f"flow P/L sample error (recovered): {e}", flush=True)

        _post_scan_phases["flow_learning"] = round(time.monotonic() - _phase_start, 3)
        _phase_start = time.monotonic()
        # APEX 9 Step 5a.1: settle labels once the cash session has closed. Labels
        # are measured to session close, so this runs after it — never before.
        if (not should_defer(time.monotonic() - _post_scan_start, _deadline, _reserve)
                and WRITE_FEATURES_IN_SCANNER and FEATURE_WRITER_AVAILABLE
                and _fs_writer is not None
                and str(os.getenv("APEX_FLOW_SETTLEMENT_SCHEDULER_ENABLED", "true")).lower()
                    not in {"1", "true", "yes", "on"}):
            try:
                _n = now_et()
                _sess = _n.strftime("%Y-%m-%d")
                if session_status() in ("AFTER_HOURS", "OVERNIGHT") \
                        and _sess != globals().get("_LAST_LABEL_SETTLE_DATE"):
                    _lr = _fs_writer.settle_labels(session_date=_sess,
                                                   ticker=ASSISTANT_TICKER)
                    _recovery = _fs_writer.settle_pending_labels(
                        before_session_date=_sess, ticker=ASSISTANT_TICKER, max_sessions=30
                    )
                    globals()["_LAST_LABEL_SETTLE_DATE"] = _sess
                    globals()["_LAST_LABEL_SETTLE_RESULT"] = {
                        "attempted_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                        "session_date": _sess,
                        "current_session": _lr,
                        "prior_session_recovery": _recovery,
                    }
                    _labelled_total = int(_lr.get("labelled") or 0) + int(_recovery.get("labelled") or 0)
                    if _labelled_total:
                        print(f"feature_store: labelled {_labelled_total} sample(s); "
                              f"recovered {_recovery.get('labelled', 0)} prior-session sample(s).",
                              flush=True)
            except Exception as e:
                print(f"feature label settle error (recovered): {e}", flush=True)
        _post_scan_phases["legacy_settlement"] = round(time.monotonic() - _phase_start, 3)
        if (WRITE_FEATURES_IN_SCANNER and FEATURE_WRITER_AVAILABLE
                and _fs_writer is not None
                and str(os.getenv("APEX_FLOW_SETTLEMENT_SCHEDULER_ENABLED", "true")).lower()
                    not in {"1", "true", "yes", "on"}
                and should_defer(time.monotonic() - _post_scan_start, _deadline, _reserve)):
            with STATE_LOCK:
                _SCAN_COMPLETION_RUNTIME["post_scan_deferred_settlement_cycles"] += 1
        # APEX scanner continuity: configured 300s sleeps must not silently
        # exceed a 180s full-scan freshness policy. Account for post-scan work;
        # never overlap scans or bypass SCAN_LOCK. A long post-scan stage can
        # still exhaust freshness, and remains explicitly observable.
        from engine.scanner_freshness_deadline import deadline_plan, safe_positive
        _post_scan_elapsed = round(time.monotonic() - _post_scan_start, 2)
        _cycle_elapsed = round(time.monotonic() - _scheduler_cycle_start, 2)
        with STATE_LOCK:
            _last_complete = _SCAN_COMPLETION_RUNTIME.get("last_completed_at")
        _age = _iso_age_seconds(_last_complete, dt.datetime.now(dt.timezone.utc))
        _age = max(0.0, _age) if _age is not None else _post_scan_elapsed
        _stale = _deadline
        with STATE_LOCK:
            _expected_scan = _SCAN_COMPLETION_RUNTIME.get("last_duration_seconds")
        _plan = deadline_plan(_stale, _age, safe_positive(_expected_scan, 90.0),
                              margin_seconds=_reserve)
        _sleep = min(max(0.0, float(SCAN_INTERVAL_SECONDS)), _plan.sleep_seconds,
                     next_scan_sleep(SCAN_INTERVAL_SECONDS, _stale, _age, _reserve))
        from engine.scanner_scheduler_accounting import bounded_scheduler_sleep, update_freshness_episode
        _exhausted = _age >= _stale
        _sleep = bounded_scheduler_sleep(_sleep, freshness_exhausted=_exhausted)
        with STATE_LOCK:
            update_freshness_episode(_SCAN_COMPLETION_RUNTIME, exhausted=_exhausted,
                                     now_iso=dt.datetime.now(dt.timezone.utc).isoformat())
            _SCAN_COMPLETION_RUNTIME["last_post_scan_completed_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            _SCAN_COMPLETION_RUNTIME["last_post_scan_duration_seconds"] = _post_scan_elapsed
            _SCAN_COMPLETION_RUNTIME["last_scheduler_cycle_duration_seconds"] = _cycle_elapsed
            _SCAN_COMPLETION_RUNTIME["last_post_scan_phase_durations_seconds"] = _post_scan_phases
            _SCAN_COMPLETION_RUNTIME["last_scheduler_sleep_seconds"] = _sleep
        if _exhausted:
            print(f"[APEX SCANNER] freshness budget exhausted: age={_age:.1f}s post_cycle={_post_scan_elapsed}s", flush=True)
        time.sleep(_sleep)


def start_background_scanner() -> None:
    global SCANNER_STARTED
    if os.getenv("DISABLE_BACKGROUND_SCANNER", "false").lower() == "true":
        return
    with SCANNER_START_LOCK:
        if SCANNER_STARTED:
            return
        if PRE23_HARDENING_AVAILABLE and acquire_scanner_lease is not None:
            lease = acquire_scanner_lease()
            if not lease.get("acquired"):
                with STATE_LOCK:
                    STATE["scanner_started"] = False
                    STATE["scanner_thread_alive"] = False
                    STATE["last_scan_status"] = "Scanner standby: another worker owns the process lease."
                print("APEX scanner standby: another process owns the scanner lease.", flush=True)
                return
        SCANNER_STARTED = True
        with STATE_LOCK:
            STATE["scanner_started"] = True
            STATE["scanner_thread_alive"] = False
            STATE["scanner_heartbeat_at"] = None
            STATE["last_scan_status"] = "Background scanner started; first scan pending..."
        threading.Thread(target=scanner_loop, name="apex-scanner", daemon=True).start()


# =============================================================================
# APEX 4.5 INSTITUTIONAL OS — NEW ENGINES
# Additive layer on top of 3.5.1. All existing functions preserved above.
# =============================================================================

VERSION_45 = VERSION
STATIC_ASSET_VERSION = VERSION.replace(".", "_") + "_ios_bg4_td11_dynamic_state_66_7"

# ---------------------------------------------------------------------------
# New env vars for v4.5 features
# ---------------------------------------------------------------------------
STORY_ENABLED = os.getenv("STORY_ENABLED", "true").lower() == "true"
HEATMAP_TICKERS = [x.strip().upper() for x in os.getenv("HEATMAP_TICKERS", "SPX,SPY,QQQ,NVDA,TSLA,IWM").split(",") if x.strip()]
POSITION_MONITOR_ENABLED = os.getenv("POSITION_MONITOR_ENABLED", "true").lower() == "true"
GAMEPLAN_TICKERS = [x.strip().upper() for x in os.getenv("GAMEPLAN_TICKERS", "SPX,SPY,QQQ").split(",") if x.strip()]

# In-memory store for the position monitor (does not need persistence across restarts)
ACTIVE_POSITION: Dict[str, Any] = {}
ACTIVE_POSITION_LOCK = threading.RLock()
# The web worker restarts about every 80 requests; the monitored position must not.
if not _safety_state.is_scanner_process():
    ACTIVE_POSITION.update(_safety_state.load_position())


@app.after_request
def persist_active_position(response):
    if request.path.startswith("/api/position"):
        with ACTIVE_POSITION_LOCK:
            snapshot = dict(ACTIVE_POSITION)
        _safety_state.save_position(snapshot)
    return response



# In-memory store for the daily game plan (refreshed each premarket)
DAILY_GAMEPLAN: Dict[str, Any] = {}
DAILY_GAMEPLAN_LOCK = threading.RLock()

# ---------------------------------------------------------------------------
# Confidence Decay Engine
# Scores decay over time after a signal. Returned by /api/assistant already
# via signal_seconds_remaining; this adds a richer decay curve.
# ---------------------------------------------------------------------------

def confidence_decay(base_confidence: float, signal_age_secs: int, ttl_secs: int) -> Dict[str, Any]:
    """
    Applies exponential-style decay to a base confidence score.
    Returns current confidence, % remaining, and a decay status label.
    """
    if ttl_secs <= 0 or signal_age_secs < 0:
        return {
            "base_confidence": round(base_confidence, 1),
            "current_confidence": round(base_confidence, 1),
            "decay_pct": 100.0,
            "time_remaining_secs": 0,
            "decay_status": "NO_SIGNAL",
        }
    elapsed_ratio = min(1.0, signal_age_secs / ttl_secs)
    # Non-linear decay: fast initial drop, slower toward expiry
    # At 0% elapsed → 100% confidence, at 50% elapsed → ~75%, at 100% → 0%
    decay_factor = 1.0 - (elapsed_ratio ** 0.6)
    current = round(base_confidence * decay_factor, 1)
    time_remaining = max(0, ttl_secs - signal_age_secs)
    if elapsed_ratio >= 1.0:
        status = "EXPIRED"
    elif elapsed_ratio >= 0.75:
        status = "FADING"
    elif elapsed_ratio >= 0.50:
        status = "WEAKENING"
    elif elapsed_ratio >= 0.25:
        status = "ACTIVE"
    else:
        status = "FRESH"
    return {
        "base_confidence": round(base_confidence, 1),
        "current_confidence": current,
        "decay_pct": round(decay_factor * 100, 1),
        "time_remaining_secs": time_remaining,
        "decay_status": status,
        "elapsed_ratio": round(elapsed_ratio, 3),
    }


# ---------------------------------------------------------------------------
# Institutional Story Engine
# The killer feature: turns raw data into a timestamped narrative.
# ---------------------------------------------------------------------------

def build_institutional_story(ticker: str, flow_item: Dict[str, Any], signal: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Builds a timestamped institutional narrative from flow/gex/order data.
    Instead of showing numbers, it tells the story of what institutions are doing.
    Each chapter has a timestamp (wall-clock ET), a short description, a color
    (green=bullish, blue=informational, amber=caution, red=bearish), and a
    significance weight.
    """
    now = now_et()
    story_chapters: List[Dict[str, Any]] = []
    narrative_lines: List[str] = []
    bias = (flow_item.get("bias") or "MIXED").upper()
    approved_side = (flow_item.get("approved_side") or "NONE").upper()
    alignment = safe_float(flow_item.get("institutional_alignment"), 0.0)
    flow_score = safe_float(flow_item.get("flow_score"), 50.0)
    order_score = safe_float(flow_item.get("order_flow_score"), 50.0)
    gex_score = safe_float(flow_item.get("gex_score"), 50.0)
    net_premium = safe_float(flow_item.get("net_premium"), 0.0)
    sweep_count = safe_float(flow_item.get("sweep_count"), 0)
    call_wall = flow_item.get("call_wall")
    put_wall = flow_item.get("put_wall")
    zero_gamma = flow_item.get("zero_gamma")
    stock_price = flow_item.get("stock_price")

    # Chapter 1: Opening institutional position
    if net_premium != 0:
        side_word = "accumulating" if net_premium > 0 else "distributing"
        premium_abs = abs(net_premium)
        size_label = "aggressively" if premium_abs > 10_000_000 else "steadily" if premium_abs > 2_000_000 else "quietly"
        color = "#0ca30c" if net_premium > 0 else "#e34948"
        story_chapters.append({
            "time": now.strftime("%H:%M"),
            "chapter": "Net flow",
            "text": f"Institutions {size_label} {side_word} on {ticker}. Net premium {'+' if net_premium > 0 else ''}{net_premium:,.0f}.",
            "color": color,
            "significance": min(abs(net_premium) / 5_000_000, 3.0),
        })
        narrative_lines.append(f"Institutions are {side_word} at a net {'+' if net_premium > 0 else ''}{net_premium / 1_000_000:.1f}M premium level.")

    # Chapter 2: GEX / dealer positioning
    if gex_score >= 60:
        gex_narrative = f"Dealers are long gamma, creating a magnetic pin effect near {zero_gamma or stock_price}."
        color = "#2a78d6"
        story_chapters.append({
            "time": now.strftime("%H:%M"),
            "chapter": "Gamma positioning",
            "text": gex_narrative,
            "color": color,
            "significance": 2.0,
        })
        narrative_lines.append(gex_narrative)
    elif gex_score <= 40:
        gex_narrative = f"Dealers are short gamma — price can trend more freely. Expect larger intraday swings."
        story_chapters.append({
            "time": now.strftime("%H:%M"),
            "chapter": "Gamma positioning",
            "text": gex_narrative,
            "color": "#fab219",
            "significance": 2.0,
        })
        narrative_lines.append(gex_narrative)

    # Chapter 3: Call/Put walls as context
    if call_wall and put_wall and stock_price:
        dist_to_call = round(abs(call_wall - stock_price), 2)
        dist_to_put = round(abs(stock_price - put_wall), 2)
        wall_text = f"Call wall at {call_wall} (+{dist_to_call} pts). Put wall at {put_wall} (-{dist_to_put} pts)."
        story_chapters.append({
            "time": now.strftime("%H:%M"),
            "chapter": "Key levels",
            "text": wall_text,
            "color": "#2a78d6",
            "significance": 1.5,
        })
        narrative_lines.append(f"Price is range-bound between the put wall ({put_wall}) and call wall ({call_wall}).")

    # Chapter 4: Order flow (sweeps, large prints)
    if order_score >= 70:
        sweep_text = f"Order flow is directionally bullish." if bias == "BULLISH" else "Order flow is directionally bearish."
        if sweep_count >= 5:
            sweep_text += f" {int(sweep_count)} sweeps detected — aggressive institutional urgency."
        story_chapters.append({
            "time": now.strftime("%H:%M"),
            "chapter": "Order flow",
            "text": sweep_text,
            "color": "#0ca30c" if bias == "BULLISH" else "#e34948",
            "significance": 2.5,
        })
        narrative_lines.append(sweep_text)
    elif order_score <= 35:
        story_chapters.append({
            "time": now.strftime("%H:%M"),
            "chapter": "Order flow",
            "text": "Order flow is weak or opposing. Institutional confirmation is absent.",
            "color": "#e34948",
            "significance": 1.5,
        })

    # Chapter 5: Fresh Pine trigger (if signal present)
    if signal and signal_is_fresh(signal):
        sig_side = (signal.get("signal") or signal.get("side") or "NONE").upper()
        sig_score = safe_float(signal.get("score"), 0.0)
        remaining = signal_seconds_remaining(signal)
        if sig_side in ("CALL", "PUT") and approved_side == sig_side:
            story_chapters.append({
                "time": signal.get("received_at_et", now.strftime("%H:%M:%S ET")).split(" ")[1][:5] if signal.get("received_at_et") else now.strftime("%H:%M"),
                "chapter": "Pine trigger",
                "text": f"Pine fired a {sig_side} signal (score {sig_score:g}). Institutional side agrees. Countdown: {remaining}s.",
                "color": "#0ca30c",
                "significance": 3.0,
            })
            narrative_lines.append(f"Pine trigger confirmed on the {sig_side} side with {remaining}s remaining.")
        elif sig_side in ("CALL", "PUT") and approved_side != sig_side:
            story_chapters.append({
                "time": signal.get("received_at_et", now.strftime("%H:%M:%S ET")).split(" ")[1][:5] if signal.get("received_at_et") else now.strftime("%H:%M"),
                "chapter": "Pine trigger — REJECTED",
                "text": f"Pine fired {sig_side} but institutions approve {approved_side}. Signal rejected.",
                "color": "#e34948",
                "significance": 3.0,
            })
            narrative_lines.append(f"Pine {sig_side} signal was rejected — institutional flow demands {approved_side}.")

    # Chapter 6: Overall institutional verdict
    if approved_side in ("CALL", "PUT"):
        verdict_text = f"Institutional verdict: {approved_side}S. Alignment score {alignment:.0f}/100. Wait for Pine confirmation."
        verdict_color = "#0ca30c" if alignment >= 70 else "#fab219"
    else:
        verdict_text = f"Institutional verdict: NO TRADE. Mixed or insufficient institutional conviction ({alignment:.0f}/100)."
        verdict_color = "#e34948" if alignment < 40 else "#fab219"

    story_chapters.append({
        "time": now.strftime("%H:%M"),
        "chapter": "Verdict",
        "text": verdict_text,
        "color": verdict_color,
        "significance": 3.0,
    })
    narrative_lines.append(verdict_text)

    # Sort chapters by significance (most important last, for narrative flow)
    story_chapters.sort(key=lambda c: c["significance"])

    # Build the full prose narrative paragraph
    full_narrative = " ".join(narrative_lines)

    return {
        "ticker": ticker,
        "chapters": story_chapters,
        "full_narrative": full_narrative,
        "approved_side": approved_side,
        "alignment": round(alignment, 1),
        "bias": bias,
        "chapter_count": len(story_chapters),
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S ET"),
        "generated_at_iso": dt.datetime.now(dt.timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# Institutional Heat Map Engine
# Scores multiple tickers quickly for a side-by-side comparison.
# ---------------------------------------------------------------------------

def _heatmap_quick_score(ticker: str) -> Dict[str, Any]:
    """
    Quick institutional score for one ticker — optimized for parallel heatmap calls.
    Lighter than the full scanner; only calls Flow/GEX, not dark-pool levels or catalyst.
    """
    try:
        flow_item = quantdata_flow_snapshot(ticker)
        alignment = safe_float(flow_item.get("institutional_alignment"), 0.0)
        approved_side = flow_item.get("approved_side") or "NONE"
        decision_color = flow_item.get("decision_color") or "RED"
        bias = flow_item.get("bias") or "MIXED"
        if decision_color == "GREEN" and alignment >= 80:
            action = "ENTER"
            action_class = "enter"
        elif decision_color == "GREEN" or alignment >= 65:
            action = "WATCH"
            action_class = "watch"
        elif decision_color == "YELLOW" or alignment >= 45:
            action = "WAIT"
            action_class = "wait"
        else:
            action = "NO TRADE"
            action_class = "no"
        return {
            "ticker": ticker,
            "score": round(alignment, 0),
            "approved_side": approved_side,
            "action": action,
            "action_class": action_class,
            "bias": bias,
            "decision_color": decision_color,
            "flow_score": flow_item.get("flow_score"),
            "gex_score": flow_item.get("gex_score"),
            "call_wall": flow_item.get("call_wall"),
            "put_wall": flow_item.get("put_wall"),
            "error": None,
        }
    except Exception as e:
        return {
            "ticker": ticker, "score": 0, "approved_side": "NONE",
            "action": "ERROR", "action_class": "no", "bias": "MIXED",
            "decision_color": "RED", "flow_score": None, "gex_score": None,
            "call_wall": None, "put_wall": None, "error": str(e),
        }


def build_institutional_heatmap(tickers: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    Parallel heatmap scan across multiple tickers.
    Returns sorted list (best score first) with action labels.
    """
    target_tickers = tickers or HEATMAP_TICKERS
    results: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(len(target_tickers), 6), thread_name_prefix="apex-heatmap") as pool:
        futures = {pool.submit(_heatmap_quick_score, t): t for t in target_tickers}
        for future in as_completed(futures):
            try:
                results.append(future.result())
            except Exception as e:
                results.append({"ticker": futures[future], "score": 0, "action": "ERROR", "error": str(e)})
    results.sort(key=lambda x: x.get("score", 0), reverse=True)
    best = results[0] if results else {}
    return {
        "tickers": results,
        "best_ticker": best.get("ticker"),
        "best_score": best.get("score"),
        "best_action": best.get("action"),
        "generated_at": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        "generated_at_iso": dt.datetime.now(dt.timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# Daily Game Plan Engine
# Pre-market or early session bias summary for the day.
# ---------------------------------------------------------------------------

def build_daily_gameplan(tickers: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    Generates the daily institutional game plan before or at open.
    Aggregates Flow/GEX for primary tickers and produces:
    - Today's bias (BULLISH / BEARISH / MIXED)
    - Key levels to watch
    - Best window estimate (based on session position)
    - Expected volatility label (from GEX scores)
    - Watchlist for the day
    """
    target = tickers or GAMEPLAN_TICKERS
    session_ctx = market_session_context()
    heatmap = build_institutional_heatmap(target)
    items = heatmap.get("tickers", [])

    # Aggregate bias
    bullish_count = sum(1 for i in items if i.get("approved_side") == "CALL")
    bearish_count = sum(1 for i in items if i.get("approved_side") == "PUT")
    total = len(items) or 1
    if bullish_count / total >= 0.60:
        today_bias = "BULLISH"
        bias_color = "#0ca30c"
    elif bearish_count / total >= 0.60:
        today_bias = "BEARISH"
        bias_color = "#e34948"
    else:
        today_bias = "MIXED"
        bias_color = "#fab219"

    # Aggregate GEX for expected volatility
    gex_scores = [safe_float(i.get("gex_score"), 50.0) for i in items]
    avg_gex = sum(gex_scores) / len(gex_scores) if gex_scores else 50.0
    if avg_gex >= 65:
        expected_vol = "LOW — Dealers long gamma, expect chop/pin"
    elif avg_gex <= 35:
        expected_vol = "HIGH — Dealers short gamma, expect trend moves"
    else:
        expected_vol = "MEDIUM — Mixed gamma, moderate expected range"

    # Best window: use session context
    n = now_et()
    hour = n.hour
    if hour < 10:
        best_window = "9:45 – 10:30 (first hour momentum)"
    elif hour < 12:
        best_window = "Current: midmorning. Best remaining: 11:00 – 11:45"
    elif hour < 14:
        best_window = "Midday chop zone. Wait for 2:00 PM ET re-acceleration"
    else:
        best_window = "2:00 – 3:30 PM ET power hour"

    # Key levels from primary ticker (first in list)
    primary = items[0] if items else {}
    key_levels = []
    if primary.get("call_wall"):
        key_levels.append({"label": "Call wall", "value": primary["call_wall"], "ticker": primary.get("ticker", "")})
    if primary.get("put_wall"):
        key_levels.append({"label": "Put wall", "value": primary["put_wall"], "ticker": primary.get("ticker", "")})

    # Watchlist: tickers with ENTER or WATCH action
    watchlist = [i for i in items if i.get("action") in ("ENTER", "WATCH")]

    plan = {
        "date": now_et().strftime("%Y-%m-%d"),
        "generated_at": now_et().strftime("%H:%M ET"),
        "session": session_ctx.get("session"),
        "today_bias": today_bias,
        "bias_color": bias_color,
        "expected_volatility": expected_vol,
        "best_window": best_window,
        "key_levels": key_levels,
        "watchlist": watchlist,
        "tickers_analyzed": len(items),
        "bullish_count": bullish_count,
        "bearish_count": bearish_count,
        "avg_gex_score": round(avg_gex, 1),
        "heatmap": items,
    }

    with DAILY_GAMEPLAN_LOCK:
        DAILY_GAMEPLAN.update(plan)

    return plan


# ---------------------------------------------------------------------------
# Position Monitor Engine
# After entry, monitors the open position against live flow and GEX.
# ---------------------------------------------------------------------------

def set_active_position(ticker: str, side: str, entry_price: float, stop: float, target1: float, target2: float,
                        quantity: int = 1, option_symbol: str = "", notes: str = "",
                        option_entry_price: float = 0.0) -> Dict[str, Any]:
    """Record an open position for monitoring."""
    pos = {
        "trade_id": td6_new_trade_id() if TRADE_DIRECTOR_PHASE6_AVAILABLE else f"ATD-{int(time.time())}",
        "ticker": ticker.upper(),
        "side": side.upper(),
        "entry_price": entry_price,
        "stop": stop,
        "target1": target1,
        "target2": target2,
        "quantity": max(1, int(quantity or 1)),
        "original_quantity": max(1, int(quantity or 1)),
        "closed_quantity": 0,
        "option_symbol": str(option_symbol or "").strip().upper(),
        "option_entry_price": safe_float(option_entry_price, 0.0),
        "option_current_price": safe_float(option_entry_price, 0.0),
        "notes": str(notes or "").strip(),
        "entered_at": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        "entered_at_iso": dt.datetime.now(dt.timezone.utc).isoformat(),
        "status": "OPEN",
        "last_checked_at": None,
        "last_recommendation": None,
        "recommendation_timeline": [],
        "phase5_review": None,
        "phase5_started_at": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        "phase6_archive_id": None,
        "phase6_outcome": None,
    }
    with ACTIVE_POSITION_LOCK:
        ACTIVE_POSITION.clear()
        ACTIVE_POSITION.update(pos)
        ACTIVE_POSITION["recommendation_timeline"] = [{
            "time": now_et().strftime("%H:%M:%S"),
            "timestamp": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
            "kind": "ENTRY",
            "recommendation": "MONITOR",
            "trade_health": None,
            "confidence": None,
            "summary": f"Manual {side.upper()} position confirmed at {entry_price:.2f}.",
            "snapshot": {"entry_price": entry_price, "stop": stop, "target1": target1, "target2": target2},
        }]
    return dict(pos)



def _trade_director_phase2_synthesis(
    side: str,
    base_recommendation: str,
    base_health: float,
    base_confidence: float,
    current_price: float,
    entry_price: float,
) -> Dict[str, Any]:
    """Create one post-entry recommendation from the latest cached APEX intelligence.

    This is a read-only, deterministic synthesis layer. It never calls a market
    provider and therefore adds no web-worker fan-out or import-time workload.
    Missing engines are reported as unavailable instead of being fabricated.
    """
    with STATE_LOCK:
        snapshot = dict(STATE.get("last_result") or {})

    wanted = "BULL" if str(side).upper() == "CALL" else "BEAR"
    opposed = "BEAR" if wanted == "BULL" else "BULL"

    def _pick(*paths, default=None):
        for path in paths:
            cur = snapshot
            ok = True
            for part in path.split("."):
                if not isinstance(cur, dict) or part not in cur:
                    ok = False
                    break
                cur = cur.get(part)
            if ok and cur not in (None, "", [], {}):
                return cur
        return default

    def _text(v):
        if isinstance(v, dict):
            for k in ("state", "bias", "regime", "direction", "label", "status", "summary"):
                if v.get(k) not in (None, ""):
                    return str(v.get(k))
        return str(v or "")

    def _alignment(raw):
        t = _text(raw).upper().replace("-", "_").replace(" ", "_")
        bull = any(x in t for x in ("BULL", "CALL", "HIGHER", "RISING", "BUY", "UP", "LONG"))
        bear = any(x in t for x in ("BEAR", "PUT", "LOWER", "FALLING", "SELL", "DOWN", "SHORT"))
        if bull and not bear:
            return 1 if wanted == "BULL" else -1
        if bear and not bull:
            return 1 if wanted == "BEAR" else -1
        return 0

    component_defs = [
        ("Order Flow", _pick("flow_intelligence.flow_bias", "flow_intelligence.bias", "flow_snapshot.bias", "institutional_intelligence.flow_bias")),
        ("Auction", _pick("auction.acceptance", "auction.auction_state", "auction_intelligence.acceptance", "institutional_intelligence.acceptance")),
        ("Volume Profile", _pick("volume_profile.poc_migration", "profile.poc_migration", "institutional_intelligence.poc_migration", "market_state.poc_migration")),
        ("Dealer / Gamma", _pick("dealer_positioning.gamma.regime", "gamma_regime.regime", "institutional_intelligence.dealer_bias", "market_state.gamma_regime")),
        ("Market Structure", _pick("structure.trend", "structure.bias", "market_state.structure", "market_state.approved_side")),
        ("Expected Path", _pick("expected_path.direction", "expected_path.bias", "execution_intelligence.expected_path", "institutional_intelligence.institutional_bias")),
        ("Risk", _pick("risk.state", "risk.risk_level", "risk.approved", "trade_coach.risk")),
    ]

    components = []
    aligned = opposed_count = available = 0
    for name, raw in component_defs:
        status = _alignment(raw)
        # Boolean risk approval needs explicit handling.
        if name == "Risk" and isinstance(raw, bool):
            status = 1 if raw else -1
        if raw not in (None, "", [], {}):
            available += 1
        if status > 0:
            aligned += 1
            verdict = "SUPPORTS"
        elif status < 0:
            opposed_count += 1
            verdict = "OPPOSES"
        else:
            verdict = "NEUTRAL" if raw not in (None, "", [], {}) else "UNAVAILABLE"
        components.append({"name": name, "verdict": verdict, "reading": _text(raw) or "No fresh cached reading"})

    net = aligned - opposed_count
    health = float(base_health)
    if available:
        health += net * 4.0
    health = max(0.0, min(100.0, round(health)))

    recommendation = str(base_recommendation or "HOLD").upper()
    priority = "INFO"
    if recommendation == "EXIT" or opposed_count >= 4:
        recommendation, priority = "EXIT", "URGENT"
    elif recommendation == "TAKE_PARTIAL" or opposed_count >= 2:
        recommendation, priority = "TRIM_50", "WARNING"
    elif opposed_count == 1 or (available >= 4 and aligned <= 2):
        recommendation, priority = "PROTECT_PROFIT", "CAUTION"
    elif aligned >= 4 and opposed_count == 0:
        recommendation, priority = "HOLD", "INFO"

    confidence = float(base_confidence)
    if available:
        consensus = max(aligned, opposed_count) / max(1, available)
        confidence = 55.0 + consensus * 40.0
    confidence = max(50.0, min(99.0, round(confidence)))

    move = None
    if current_price and entry_price:
        move = current_price - entry_price
        if str(side).upper() == "PUT":
            move = -move

    if recommendation == "HOLD":
        narrative = f"{aligned} of {available or 7} available engines support the {side} thesis. Institutional conditions remain favorable; continue holding while the defined stop and hold structure remain intact."
    elif recommendation == "PROTECT_PROFIT":
        narrative = f"The trade remains viable, but {opposed_count} engine is no longer aligned. Protect open profit, avoid adding, and require renewed flow/structure confirmation to keep holding."
    elif recommendation == "TRIM_50":
        narrative = f"Cross-engine support has weakened: {opposed_count} components now oppose the {side} thesis. Trim approximately half and manage the remainder against the stop or breakeven level."
    else:
        narrative = f"The combined institutional thesis is invalidating: {opposed_count} components oppose the position. Exit protection takes priority over waiting for a recovery."

    return {
        "version": "PHASE_2",
        "recommendation": recommendation,
        "priority": priority,
        "trade_health": int(health),
        "confidence": int(confidence),
        "aligned_components": aligned,
        "opposing_components": opposed_count,
        "available_components": available,
        "components": components,
        "narrative": narrative,
        "move_in_favor": round(move, 2) if move is not None else None,
        "source": "STATE.last_result cache",
        "advisory_only": True,
    }


def _trade_director_phase3_health(
    *,
    position: Dict[str, Any],
    phase2: Dict[str, Any],
    alignment: float,
    gex_score: float,
    current_price: float,
    entry_price: float,
    stop: float,
    target1: float,
    option_pnl_pct: Optional[float],
) -> Dict[str, Any]:
    """Build the Phase 3 primary Trade Health score and trend.

    The score is advisory and uses only data already present in the active-position
    monitor plus the cached Phase 2 synthesis. No provider calls, worker threads,
    timers, or broker actions are introduced here.
    """
    side = str(position.get("side") or "").upper()
    consensus_available = max(1, int(phase2.get("available_components") or 0))
    aligned = int(phase2.get("aligned_components") or 0)
    opposed = int(phase2.get("opposing_components") or 0)

    consensus_ratio = max(0.0, min(1.0, (aligned + 0.5 * max(0, consensus_available - aligned - opposed)) / consensus_available))
    institutional = round(consensus_ratio * 35.0, 1)
    flow = round(max(0.0, min(25.0, (alignment / 100.0) * 25.0)), 1)
    dealer = round(max(0.0, min(15.0, (gex_score / 100.0) * 15.0)), 1)

    move_in_favor = None
    if current_price > 0 and entry_price > 0:
        move_in_favor = current_price - entry_price
        if side == "PUT":
            move_in_favor = -move_in_favor

    price_structure = 7.5
    if move_in_favor is not None:
        risk_distance = abs(entry_price - stop) if stop > 0 else 0.0
        reward_distance = abs(target1 - entry_price) if target1 > 0 else 0.0
        scale = risk_distance or reward_distance or max(abs(entry_price) * 0.001, 1.0)
        normalized = max(-1.0, min(1.0, move_in_favor / scale))
        price_structure = 7.5 + normalized * 7.5
    price_structure = round(max(0.0, min(15.0, price_structure)), 1)

    risk_discipline = 4.0
    if stop > 0:
        risk_discipline += 3.0
    if option_pnl_pct is not None:
        if option_pnl_pct >= 20 and stop >= entry_price > 0:
            risk_discipline += 3.0
        elif option_pnl_pct < -20:
            risk_discipline -= 2.0
    risk_discipline = round(max(0.0, min(10.0, risk_discipline)), 1)

    raw_score = institutional + flow + dealer + price_structure + risk_discipline
    # Blend with Phase 2 to prevent one sparse snapshot from creating a violent jump.
    score = int(round(max(0.0, min(100.0, raw_score * 0.72 + float(phase2.get("trade_health") or 50) * 0.28))))

    if score >= 95:
        band, guidance = "PRESS_ADVANTAGE", "Press the advantage"
    elif score >= 85:
        band, guidance = "HOLD_CONFIDENTLY", "Hold confidently"
    elif score >= 70:
        band, guidance = "MANAGE_CAREFULLY", "Manage carefully"
    elif score >= 50:
        band, guidance = "PROTECT_PROFIT", "Protect profit"
    else:
        band, guidance = "EXIT_REDUCE", "Exit or reduce"

    now_label = now_et().strftime("%H:%M:%S")
    with ACTIVE_POSITION_LOCK:
        history = list(ACTIVE_POSITION.get("health_history") or [])
        last = history[-1] if history else None
        if not last or last.get("score") != score or last.get("recommendation") != phase2.get("recommendation"):
            history.append({"time": now_label, "score": score, "recommendation": phase2.get("recommendation")})
        history = history[-30:]
        ACTIVE_POSITION["health_history"] = history

    previous = int(history[-2]["score"]) if len(history) >= 2 else score
    delta = score - previous
    trend = "IMPROVING" if delta >= 3 else "DETERIORATING" if delta <= -3 else "STABLE"

    breakdown = [
        {"name": "Institutional Consensus", "score": institutional, "max": 35},
        {"name": "Flow / Alignment", "score": flow, "max": 25},
        {"name": "Dealer / Gamma", "score": dealer, "max": 15},
        {"name": "Price Structure", "score": price_structure, "max": 15},
        {"name": "Risk Discipline", "score": risk_discipline, "max": 10},
    ]
    return {
        "version": "PHASE_3",
        "score": score,
        "band": band,
        "guidance": guidance,
        "trend": trend,
        "delta": delta,
        "breakdown": breakdown,
        "history": history[-12:],
        "updated_at": now_label,
        "advisory_only": True,
    }



def _trade_director_phase4_position_intelligence(
    *,
    position: Dict[str, Any],
    phase2: Dict[str, Any],
    phase3: Dict[str, Any],
    current_price: float,
    entry_price: float,
    stop: float,
    target1: float,
    target2: float,
    option_entry: float,
    option_current: float,
    held_qty: int,
    option_pnl: Optional[float],
    option_pnl_pct: Optional[float],
) -> Dict[str, Any]:
    """Phase 4 — Institutional Position Intelligence.

    Produces exit probability, cached multi-timeframe alignment, an adaptive
    structure stop, a live risk/reward meter, and an opportunity-cost check.
    The layer is deterministic and reads only the already-composed IOS cache;
    it performs no provider calls, starts no workers, and never places orders.
    """
    side = str(position.get("side") or "").upper()
    direction = 1.0 if side == "CALL" else -1.0
    with STATE_LOCK:
        snapshot = dict(STATE.get("last_result") or {})

    def pick(*paths, default=None):
        for path in paths:
            cur = snapshot
            ok = True
            for part in path.split("."):
                if not isinstance(cur, dict) or part not in cur:
                    ok = False
                    break
                cur = cur.get(part)
            if ok and cur not in (None, "", [], {}):
                return cur
        return default

    def number(*paths):
        raw = pick(*paths)
        try:
            value = float(raw)
            return value if value == value else None
        except (TypeError, ValueError):
            return None

    def directional_read(raw):
        text = str(raw or "").upper().replace("-", "_").replace(" ", "_")
        bull = any(x in text for x in ("BULL", "CALL", "HIGHER", "RISING", "BUY", "UP", "LONG"))
        bear = any(x in text for x in ("BEAR", "PUT", "LOWER", "FALLING", "SELL", "DOWN", "SHORT"))
        if bull and not bear:
            return 1 if side == "CALL" else -1
        if bear and not bull:
            return 1 if side == "PUT" else -1
        return 0

    # 1) Exit / continuation probability. Health is the anchor; opposing
    # engines, health trend, target proximity and P/L modify it conservatively.
    health = float(phase3.get("score") or phase2.get("trade_health") or 50)
    aligned = int(phase2.get("aligned_components") or 0)
    opposed = int(phase2.get("opposing_components") or 0)
    continuation = 22.0 + health * 0.62 + (aligned - opposed) * 3.0
    trend = str(phase3.get("trend") or "STABLE").upper()
    if trend == "IMPROVING":
        continuation += 5.0
    elif trend == "DETERIORATING":
        continuation -= 9.0
    move_favor = (current_price - entry_price) * direction if current_price > 0 and entry_price > 0 else None
    risk_points = abs(entry_price - stop) if entry_price > 0 and stop > 0 else 0.0
    target_distance = abs(target2 - entry_price) if target2 > 0 and entry_price > 0 else abs(target1 - entry_price) if target1 > 0 and entry_price > 0 else 0.0
    progress = None
    if move_favor is not None and target_distance > 0:
        progress = max(-1.0, min(1.5, move_favor / target_distance))
        if progress >= 1.0:
            continuation -= 14.0
        elif progress >= 0.70:
            continuation -= 7.0
        elif progress < 0:
            continuation -= min(12.0, abs(progress) * 12.0)
    if option_pnl_pct is not None:
        if option_pnl_pct >= 35:
            continuation -= 5.0
        elif option_pnl_pct <= -20:
            continuation -= 8.0
    continuation = int(round(max(5.0, min(95.0, continuation))))
    reversal = 100 - continuation
    remaining_points = None
    if current_price > 0:
        objective = target2 if target2 > 0 else target1
        if objective > 0:
            remaining_points = max(0.0, (objective - current_price) * direction)
    low_remaining = round(max(0.0, (remaining_points or 0.0) * 0.55), 1) if remaining_points is not None else None
    high_remaining = round(max(0.0, remaining_points or 0.0), 1) if remaining_points is not None else None
    exit_action = "HOLD"
    if continuation < 40:
        exit_action = "EXIT_OR_REDUCE"
    elif continuation < 55:
        exit_action = "TRIM_50"
    elif continuation < 68:
        exit_action = "PROTECT_PROFIT"

    # 2) Multi-timeframe alignment from cached IOS readings only. Missing
    # timeframes remain unavailable rather than triggering live bar requests.
    timeframe_paths = {
        "1m": ("multi_timeframe.1m", "timeframes.1m", "structure.timeframes.1m", "market_state.timeframes.1m"),
        "3m": ("multi_timeframe.3m", "timeframes.3m", "structure.timeframes.3m", "market_state.timeframes.3m"),
        "5m": ("multi_timeframe.5m", "timeframes.5m", "structure.timeframes.5m", "market_state.timeframes.5m"),
        "15m": ("multi_timeframe.15m", "timeframes.15m", "structure.timeframes.15m", "market_state.timeframes.15m"),
        "30m": ("multi_timeframe.30m", "timeframes.30m", "structure.timeframes.30m", "market_state.timeframes.30m"),
    }
    tf_rows = []
    tf_support = tf_oppose = 0
    for label, paths in timeframe_paths.items():
        raw = pick(*paths)
        verdict = directional_read(raw)
        if raw is None:
            state = "UNAVAILABLE"
        elif verdict > 0:
            state = "ALIGNED"; tf_support += 1
        elif verdict < 0:
            state = "OPPOSED"; tf_oppose += 1
        else:
            state = "NEUTRAL"
        tf_rows.append({"timeframe": label, "state": state, "reading": str(raw or "No cached reading")})
    tf_available = sum(1 for row in tf_rows if row["state"] != "UNAVAILABLE")
    tf_score = int(round((tf_support + 0.5 * max(0, tf_available - tf_support - tf_oppose)) / max(1, tf_available) * 100)) if tf_available else None

    # 3) Adaptive stop. Candidate levels are taken from cached structure/profile
    # and must tighten the stop without crossing the live price.
    ema8 = number("structure.ema8", "market_state.ema8", "technical.ema8", "execution_intelligence.ema8")
    vwap = number("structure.vwap", "market_state.vwap", "technical.vwap", "execution_intelligence.vwap")
    swing = number("structure.last_higher_low", "structure.last_lower_high", "market_state.last_swing", "execution_intelligence.hold_level")
    val = number("volume_profile.val", "profile.val", "institutional_intelligence.val", "market_state.val")
    vah = number("volume_profile.vah", "profile.vah", "institutional_intelligence.vah", "market_state.vah")
    candidates = []
    for source, level in (("EMA 8", ema8), ("VWAP", vwap), ("Last structure", swing), ("Value area", val if side == "CALL" else vah)):
        if level is None or level <= 0 or current_price <= 0:
            continue
        valid = level < current_price if side == "CALL" else level > current_price
        tightens = stop <= 0 or (level > stop if side == "CALL" else level < stop)
        if valid and tightens:
            candidates.append((source, level))
    if candidates:
        # Closest valid level to current price is the most protective structure stop.
        stop_source, suggested_stop = min(candidates, key=lambda item: abs(current_price - item[1]))
    elif option_pnl_pct is not None and option_pnl_pct >= 20 and entry_price > 0:
        stop_source, suggested_stop = "Breakeven", entry_price
    else:
        stop_source, suggested_stop = "Current defined stop", stop if stop > 0 else None
    stop_action = "KEEP_STOP"
    if suggested_stop is not None and stop > 0 and abs(suggested_stop - stop) >= 0.05:
        stop_action = "TIGHTEN_STOP"
    elif stop <= 0 and suggested_stop is not None:
        stop_action = "SET_STOP"

    # 4) Live risk meter. Underlying R metrics are exact from user-entered levels;
    # dollar amounts are option-premium estimates and clearly labeled as such.
    remaining_risk_points = None
    reward_remaining_points = None
    rr = None
    if current_price > 0 and suggested_stop:
        remaining_risk_points = max(0.0, (current_price - suggested_stop) * direction)
    objective = target2 if target2 > 0 else target1
    if current_price > 0 and objective > 0:
        reward_remaining_points = max(0.0, (objective - current_price) * direction)
    if remaining_risk_points and reward_remaining_points is not None:
        rr = round(reward_remaining_points / remaining_risk_points, 2)
    premium_value = option_current if option_current > 0 else option_entry
    position_value = round(premium_value * 100.0 * held_qty, 2) if premium_value > 0 and held_qty > 0 else None
    estimated_capital_at_risk = None
    if position_value is not None and risk_points > 0 and current_price > 0 and remaining_risk_points is not None:
        estimated_capital_at_risk = round(position_value * min(1.0, remaining_risk_points / max(risk_points, 0.01)), 2)

    # 5) Opportunity cost. Scan likely cache collections and compare their score
    # with this trade. No scan is initiated by this check.
    current_score = int(round(health))
    best = None
    collections = [pick("heatmap", default=[]), pick("scanner.ideas", default=[]), pick("ideas", default=[]), pick("opportunities", default=[])]
    rows = []
    for collection in collections:
        if isinstance(collection, dict):
            collection = collection.get("rows") or collection.get("ideas") or collection.get("items") or list(collection.values())
        if isinstance(collection, list):
            rows.extend(x for x in collection if isinstance(x, dict))
    for row in rows:
        ticker = str(row.get("ticker") or row.get("symbol") or "").upper()
        if not ticker or ticker == str(position.get("ticker") or "").upper():
            continue
        score = safe_float(row.get("final_score") or row.get("score") or row.get("confidence") or row.get("trade_health"), 0.0)
        if score <= 0:
            continue
        if best is None or score > best["score"]:
            best = {"ticker": ticker, "score": int(round(score)), "direction": str(row.get("direction") or row.get("side") or row.get("bias") or "")}
    opportunity_action = "STAY_WITH_CURRENT_TRADE"
    if best and best["score"] >= current_score + 12:
        opportunity_action = "REVIEW_ROTATION"
    elif best and best["score"] >= current_score + 6:
        opportunity_action = "WATCH_ALTERNATIVE"

    return {
        "version": "PHASE_4",
        "exit_probability": {
            "continuation_probability": continuation,
            "reversal_probability": reversal,
            "estimated_remaining_move_low": low_remaining,
            "estimated_remaining_move_high": high_remaining,
            "suggested_action": exit_action,
        },
        "multi_timeframe_alignment": {
            "score": tf_score,
            "supporting": tf_support,
            "opposing": tf_oppose,
            "available": tf_available,
            "timeframes": tf_rows,
            "source": "cached IOS only",
        },
        "adaptive_stop": {
            "current_stop": stop or None,
            "suggested_stop": round(suggested_stop, 2) if suggested_stop is not None else None,
            "source": stop_source,
            "action": stop_action,
            "distance_from_price": round(abs(current_price - suggested_stop), 2) if current_price > 0 and suggested_stop is not None else None,
        },
        "risk_meter": {
            "open_pnl": option_pnl,
            "open_pnl_pct": option_pnl_pct,
            "position_value": position_value,
            "estimated_capital_at_risk": estimated_capital_at_risk,
            "remaining_risk_points": round(remaining_risk_points, 2) if remaining_risk_points is not None else None,
            "reward_remaining_points": round(reward_remaining_points, 2) if reward_remaining_points is not None else None,
            "remaining_risk_reward": rr,
            "dollar_values_are_estimates": True,
        },
        "opportunity_cost": {
            "current_trade_score": current_score,
            "best_cached_alternative": best,
            "suggested_action": opportunity_action,
            "alternatives_reviewed": len(rows),
            "source": "existing cached scanner/heatmap results",
        },
        "advisory_only": True,
        "no_broker_orders": True,
        "updated_at": now_et().strftime("%H:%M:%S"),
    }


def _phase5_record_event(event: Dict[str, Any], *, force: bool = False) -> List[Dict[str, Any]]:
    """Append a bounded, de-duplicated Phase 5 trade-management event."""
    with ACTIVE_POSITION_LOCK:
        timeline = list(ACTIVE_POSITION.get("recommendation_timeline") or [])
        last = timeline[-1] if timeline else {}
        same = (
            last.get("kind") == event.get("kind")
            and last.get("recommendation") == event.get("recommendation")
            and last.get("trade_health") == event.get("trade_health")
            and last.get("summary") == event.get("summary")
        )
        if force or not same:
            timeline.append(event)
        timeline = timeline[-120:]
        ACTIVE_POSITION["recommendation_timeline"] = timeline
        return list(timeline)


def _build_phase5_coach(
    *,
    position: Dict[str, Any],
    recommendation: str,
    confidence: float,
    reasons: List[str],
    phase2: Dict[str, Any],
    phase3: Dict[str, Any],
    phase4: Dict[str, Any],
) -> Dict[str, Any]:
    """Create an evidence-backed natural-language explanation from existing state."""
    components = list(phase2.get("components") or [])
    supportive = [c for c in components if str(c.get("verdict") or "").upper() == "SUPPORTS"]
    opposing = [c for c in components if str(c.get("verdict") or "").upper() == "OPPOSES"]
    evidence = []
    for row in supportive[:3]:
        evidence.append({"tone": "SUPPORT", "source": row.get("name") or "APEX engine", "text": row.get("detail") or row.get("reading") or "Supports the position."})
    for row in opposing[:2]:
        evidence.append({"tone": "RISK", "source": row.get("name") or "APEX engine", "text": row.get("detail") or row.get("reading") or "Opposes the position."})
    for reason in reasons[:2]:
        if reason and not any(reason == e.get("text") for e in evidence):
            evidence.append({"tone": "INFO", "source": "Position Monitor", "text": reason})

    exitp = phase4.get("exit_probability") or {}
    continuation = exitp.get("continuation_probability")
    reversal = exitp.get("reversal_probability")
    remaining = {"low_points": exitp.get("estimated_remaining_move_low"), "high_points": exitp.get("estimated_remaining_move_high")}
    stop_info = phase4.get("adaptive_stop") or {}
    next_watch = stop_info.get("source") or "the dynamic hold level and opposing flow"
    health = int(phase3.get("score") or phase2.get("trade_health") or 50)
    trend = str(phase3.get("trend") or "STABLE").replace("_", " ").title()
    action = str(recommendation or "HOLD").replace("_", " ")

    if recommendation == "HOLD":
        narrative = f"Hold while the institutional thesis remains intact. Trade Health is {health}/100 and {trend.lower()}."
    elif recommendation in ("PROTECT_PROFIT", "TRIM_50", "TAKE_PARTIAL"):
        narrative = f"Reduce exposure or protect gains because continuation quality has weakened. Trade Health is {health}/100."
    else:
        narrative = f"Exit or materially reduce because the active thesis is no longer sufficiently supported. Trade Health is {health}/100."

    low = remaining.get("low_points")
    high = remaining.get("high_points")
    expected = None
    if low is not None and high is not None:
        expected = f"{low:.1f}–{high:.1f} SPX points"

    return {
        "version": "PHASE_5",
        "recommendation": recommendation,
        "recommendation_label": action,
        "confidence": int(confidence),
        "headline": narrative,
        "evidence": evidence[:6],
        "continuation_probability": continuation,
        "reversal_probability": reversal,
        "expected_continuation": expected,
        "next_event_to_watch": str(next_watch).replace("_", " "),
        "health": health,
        "health_trend": str(phase3.get("trend") or "STABLE"),
        "supporting_engines": len(supportive),
        "opposing_engines": len(opposing),
        "grounding_note": "Generated only from the current APEX position, cached institutional state, and Trade Director outputs.",
        "advisory_only": True,
    }


def _build_phase5_post_trade_review(position: Dict[str, Any]) -> Dict[str, Any]:
    timeline = list(position.get("recommendation_timeline") or [])
    health_values = [int(e.get("trade_health")) for e in timeline if e.get("trade_health") is not None]
    recommendations = [e for e in timeline if e.get("kind") == "RECOMMENDATION"]
    entered_iso = position.get("entered_at_iso")
    duration_minutes = None
    try:
        entered = dt.datetime.fromisoformat(str(entered_iso).replace("Z", "+00:00"))
        duration_minutes = max(0, int((dt.datetime.now(dt.timezone.utc) - entered).total_seconds() // 60))
    except Exception:
        pass
    option_entry = safe_float(position.get("option_entry_price"), 0.0)
    option_exit = safe_float(position.get("option_current_price"), 0.0)
    original_qty = max(1, int(position.get("original_quantity") or 1))
    estimated_realized = round((option_exit - option_entry) * 100.0 * original_qty, 2) if option_entry > 0 and option_exit > 0 else None
    changes = 0
    previous = None
    for e in recommendations:
        rec = e.get("recommendation")
        if previous is not None and rec != previous:
            changes += 1
        previous = rec
    accuracy = None
    if recommendations:
        # This is a process score, not outcome alpha: confidence, stability and risk escalation.
        defensive = any(str(e.get("recommendation") or "").upper() in ("EXIT", "TRIM_50", "PROTECT_PROFIT", "TAKE_PARTIAL") for e in recommendations)
        accuracy = min(99, max(50, int(round(65 + (10 if defensive else 0) + min(15, len(recommendations)) - min(10, changes * 2)))))
    lessons = []
    if health_values:
        if health_values[-1] < health_values[0]: lessons.append("Trade Health deteriorated from entry monitoring into the close; review the first material decline.")
        else: lessons.append("Trade Health remained stable or improved during management.")
    if changes >= 3: lessons.append("Recommendations changed several times; inspect whether the position was managed during a choppy regime.")
    if not lessons: lessons.append("More live snapshots are required before APEX can identify a reliable management pattern.")
    return {
        "version": "PHASE_5",
        "status": "CLOSED_REVIEW",
        "entry_time": position.get("entered_at"),
        "exit_time": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        "duration_minutes": duration_minutes,
        "starting_health": health_values[0] if health_values else None,
        "peak_health": max(health_values) if health_values else None,
        "closing_health": health_values[-1] if health_values else None,
        "recommendation_count": len(recommendations),
        "recommendation_changes": changes,
        "process_score": accuracy,
        "estimated_realized_pnl": estimated_realized,
        "lessons": lessons[:3],
        "calibration_status": "PROVISIONAL",
        "calibration_note": "Outcome scoring remains provisional until broker fills and post-exit price paths are synchronized.",
    }


def _answer_phase5_question(question: str, monitor: Dict[str, Any]) -> Dict[str, Any]:
    q = str(question or "").strip().lower()
    coach = monitor.get("trade_coach") or {}
    health = monitor.get("health_engine") or {}
    intel = monitor.get("position_intelligence") or {}
    rec = monitor.get("recommendation") or "HOLD"
    if not q:
        return {"answer": "Ask about holding, trimming, Trade Health, the biggest risk, or what changed.", "topic": "HELP"}
    if "hold" in q:
        answer = f"Current guidance is {str(rec).replace('_',' ')} at {monitor.get('confidence', '--')}% confidence. {coach.get('headline','')}"
        topic = "HOLD_DECISION"
    elif "health" in q or "drop" in q or "fell" in q:
        parts = health.get("breakdown") or []
        weakest = sorted(parts, key=lambda x: (float(x.get("score") or 0) / max(1.0, float(x.get("max") or 1))))[:2]
        weak_text = ", ".join(f"{x.get('name')} {x.get('score')}/{x.get('max')}" for x in weakest) or "no component breakdown is available"
        answer = f"Trade Health is {health.get('score','--')}/100 and {str(health.get('trend','STABLE')).lower()}. The weakest current components are {weak_text}."
        topic = "TRADE_HEALTH"
    elif "risk" in q:
        ep = intel.get("exit_probability") or {}
        astop = intel.get("adaptive_stop") or {}
        answer = f"The largest quantified risk is a {ep.get('reversal_probability','--')}% reversal probability. The adaptive stop reference is {astop.get('suggested_stop','--')} based on {astop.get('source') or 'cached structure'}."
        topic = "BIGGEST_RISK"
    elif "changed" in q or "last five" in q:
        hist = health.get("history") or []
        if len(hist) >= 2:
            answer = f"Trade Health moved from {hist[0].get('score')} to {hist[-1].get('score')} across the visible history. The latest trend is {str(health.get('trend','STABLE')).lower()}, and guidance is now {str(rec).replace('_',' ')}."
        else:
            answer = "APEX does not yet have enough distinct snapshots to explain a five-minute change. Keep the position monitor open as conditions update."
        topic = "WHAT_CHANGED"
    elif "trim" in q or "exit" in q or "why" in q:
        evidence = coach.get("evidence") or []
        top = "; ".join(str(e.get("text")) for e in evidence[:3])
        answer = f"APEX recommends {str(rec).replace('_',' ')} because {top or coach.get('headline','the combined position evidence changed')}."
        topic = "RECOMMENDATION_REASON"
    else:
        answer = f"Current guidance is {str(rec).replace('_',' ')}. {coach.get('headline','')} Watch {coach.get('next_event_to_watch','the dynamic hold level and opposing flow')}."
        topic = "CURRENT_STATE"
    return {"answer": answer, "topic": topic, "grounded": True, "advisory_only": True}


def _no_price_position_status(pos: Dict[str, Any], flow_item: Dict[str, Any], flow_current: bool) -> Dict[str, Any]:
    """Monitor payload when no live underlying price exists."""
    reasons = ["No live SPX price. Stop and targets are NOT being checked; use your broker screen."]
    side, approved = pos.get("side"), str(flow_item.get("approved_side") or "NONE").upper()
    if flow_current and approved in ("CALL", "PUT") and approved != side:
        reasons.append(f"Flow/GEX now approves {approved}, opposing your {side} position.")
    checked_at = now_et().strftime("%Y-%m-%d %H:%M:%S ET")
    return {
        "status": "MONITORING", "price_status": "NO_PRICE", "position": pos, "current_price": None,
        "option_current_price": safe_float(pos.get("option_current_price"), 0.0) or None,
        "unrealized_pnl": None, "unrealized_pnl_pct": None, "underlying_move_in_favor": None,
        "trade_health": None, "confidence": None, "approved_side": approved if flow_current else "NONE",
        "alignment": None, "gex_score": None, "recommendation": "NO_PRICE", "priority": "URGENT",
        "reasons": reasons, "recommendation_timeline": list(pos.get("recommendation_timeline") or []),
        "checked_at": checked_at,
    }


def _position_level_error(side: str, entry: float, stop: float, t1: float, t2: float) -> Optional[str]:
    """Validate levels. Stop and targets are optional (0) but must make sense."""
    if not all(math.isfinite(x) for x in (entry, stop, t1, t2)) or min(stop, t1, t2) < 0:
        return "stop and targets must be positive numbers"
    if entry <= 0:
        return "entry_price is required and must be greater than zero"
    sign = 1 if side == "CALL" else -1
    if stop > 0 and (entry - stop) * sign <= 0:
        return f"stop must be {'below' if sign > 0 else 'above'} entry for a {side}"
    for name, level in (("target1", t1), ("target2", t2)):
        if level > 0 and (level - entry) * sign <= 0:
            return f"{name} must be {'above' if sign > 0 else 'below'} entry for a {side}"
    if t1 > 0 and t2 > 0 and (t2 - t1) * sign < 0:
        return "target2 must be at or beyond target1"
    return None


def monitor_active_position() -> Dict[str, Any]:
    """
    Checks the currently tracked position against live Flow/GEX.
    Returns: HOLD, TAKE_PARTIAL, EXIT, or NO_POSITION.
    """
    with ACTIVE_POSITION_LOCK:
        pos = dict(ACTIVE_POSITION)

    if not pos or pos.get("status") != "OPEN":
        return {"status": "NO_POSITION", "recommendation": "No active position being tracked."}

    ticker = pos["ticker"]
    side = pos["side"]
    entry = safe_float(pos.get("entry_price"), 0.0)
    stop = safe_float(pos.get("stop"), 0.0)
    t1 = safe_float(pos.get("target1"), 0.0)
    t2 = safe_float(pos.get("target2"), 0.0)

    flow_item = quantdata_flow_snapshot(ticker)
    current_price = safe_float(flow_item.get("stock_price"), 0.0)
    flow_current = flow_item.get("flow_data_fresh") is not False
    approved_side = (flow_item.get("approved_side") or "NONE").upper()
    alignment = safe_float(flow_item.get("institutional_alignment"), 0.0)
    gex_score = safe_float(flow_item.get("gex_score"), 50.0)

    if not math.isfinite(current_price) or current_price <= 0:
        # Without a price, stop and target status is unknown. Say so instead of
        # guessing HOLD or EXIT, and send the trader to the broker screen.
        return _no_price_position_status(pos, flow_item, flow_current)
    if not flow_current:
        # Old flow must not drive management; price levels still do.
        approved_side, alignment, gex_score = "NONE", 50.0, 50.0

    reasons = []
    if not flow_current:
        reasons.append(f"Options flow is not current ({flow_item.get('flow_data_status')}); using price levels only.")
    recommendation = "HOLD"
    priority = "INFO"

    # Check if flow has flipped against us
    if approved_side != side and approved_side in ("CALL", "PUT"):
        reasons.append(f"Flow/GEX now approves {approved_side}, opposing our {side} position.")
        recommendation = "EXIT"
        priority = "URGENT"

    # Check alignment drop
    if alignment < 45:
        reasons.append(f"Institutional alignment dropped to {alignment:.0f}/100 — conviction is fading.")
        recommendation = "TAKE_PARTIAL" if recommendation == "HOLD" else recommendation
        priority = "WARNING" if priority == "INFO" else priority

    # Check GEX flip risk
    if gex_score <= 35 and side == "CALL":
        reasons.append("Dealers are now short gamma — directional protection is weakening.")
        recommendation = "TAKE_PARTIAL" if recommendation == "HOLD" else recommendation

    # Price target checks (if we have current price)
    # A level of 0 means it was not supplied, so it is never "reached".
    if stop <= 0:
        reasons.append("No stop level was recorded; APEX cannot warn you at your stop.")
    if current_price > 0 and entry > 0:
        if side == "CALL":
            if t2 > 0 and current_price >= t2:
                reasons.append(f"Price {current_price:.2f} has reached Target 2 ({t2:.2f}).")
                recommendation = "EXIT"
                priority = "URGENT"
            elif t1 > 0 and current_price >= t1:
                reasons.append(f"Price {current_price:.2f} has reached Target 1 ({t1:.2f}). Consider partials.")
                recommendation = "TAKE_PARTIAL" if recommendation == "HOLD" else recommendation
            elif stop > 0 and current_price <= stop:
                reasons.append(f"Price {current_price:.2f} has hit stop ({stop:.2f}).")
                recommendation = "EXIT"
                priority = "URGENT"
        elif side == "PUT":
            if t2 > 0 and current_price <= t2:
                reasons.append(f"Price {current_price:.2f} has reached Target 2 ({t2:.2f}).")
                recommendation = "EXIT"
                priority = "URGENT"
            elif t1 > 0 and current_price <= t1:
                reasons.append(f"Price {current_price:.2f} has reached Target 1 ({t1:.2f}). Consider partials.")
                recommendation = "TAKE_PARTIAL" if recommendation == "HOLD" else recommendation
            elif stop > 0 and current_price >= stop:
                reasons.append(f"Price {current_price:.2f} has hit stop ({stop:.2f}).")
                recommendation = "EXIT"
                priority = "URGENT"

    if not reasons:
        reasons.append("Flow/GEX remains aligned. Institutional support intact. Hold.")

    # Phase 1 management metrics. These are intentionally deterministic and
    # lightweight so the web worker does not gain another background workload.
    health = 50.0 + (alignment - 50.0) * 0.55 + (gex_score - 50.0) * 0.25
    if approved_side == side:
        health += 12.0
    elif approved_side in ("CALL", "PUT"):
        health -= 22.0
    if recommendation == "TAKE_PARTIAL":
        health -= 10.0
    elif recommendation == "EXIT":
        health -= 28.0
    health = round(max(0.0, min(100.0, health)), 0)
    confidence = round(max(50.0, min(99.0, 55.0 + abs(health - 50.0) * 0.75)), 0)

    option_entry = safe_float(pos.get("option_entry_price"), 0.0)
    option_current = safe_float(pos.get("option_current_price"), option_entry)
    held_qty = max(0, int(pos.get("quantity") or 0))
    option_pnl = None
    option_pnl_pct = None
    if option_entry > 0 and option_current > 0:
        option_pnl = round((option_current - option_entry) * 100.0 * held_qty, 2)
        option_pnl_pct = round(((option_current / option_entry) - 1.0) * 100.0, 1)
    underlying_move = round(current_price - entry, 2) if current_price > 0 and entry > 0 else None
    if side == "PUT" and underlying_move is not None:
        underlying_move = round(-underlying_move, 2)

    phase2 = _trade_director_phase2_synthesis(
        side=side,
        base_recommendation=recommendation,
        base_health=health,
        base_confidence=confidence,
        current_price=current_price,
        entry_price=entry,
    )
    recommendation = phase2["recommendation"]
    priority = phase2["priority"]
    health = phase2["trade_health"]
    confidence = phase2["confidence"]

    phase3 = _trade_director_phase3_health(
        position=pos,
        phase2=phase2,
        alignment=alignment,
        gex_score=gex_score,
        current_price=current_price,
        entry_price=entry,
        stop=stop,
        target1=t1,
        option_pnl_pct=option_pnl_pct,
    )
    health = phase3["score"]
    phase4 = _trade_director_phase4_position_intelligence(
        position=pos,
        phase2=phase2,
        phase3=phase3,
        current_price=current_price,
        entry_price=entry,
        stop=stop,
        target1=t1,
        target2=t2,
        option_entry=option_entry,
        option_current=option_current,
        held_qty=held_qty,
        option_pnl=option_pnl,
        option_pnl_pct=option_pnl_pct,
    )
    # The Phase 3 health band acts as a safety governor over the Phase 2 action.
    if health < 50 and recommendation != "EXIT":
        recommendation, priority = "EXIT", "URGENT"
    elif health < 65 and recommendation == "HOLD":
        recommendation, priority = "PROTECT_PROFIT", "CAUTION"
    elif health < 75 and recommendation == "HOLD":
        recommendation, priority = "TRIM_50", "WARNING"

    # Phase 4 exit probability is a second independent guard. It may become
    # more protective, but it never upgrades a defensive recommendation.
    _p4_action = str((phase4.get("exit_probability") or {}).get("suggested_action") or "HOLD")
    _rank = {"HOLD": 0, "PROTECT_PROFIT": 1, "TRIM_50": 2, "EXIT_OR_REDUCE": 3, "EXIT": 3}
    if _rank.get(_p4_action, 0) > _rank.get(recommendation, 0):
        recommendation = "EXIT" if _p4_action == "EXIT_OR_REDUCE" else _p4_action
        priority = "URGENT" if recommendation == "EXIT" else "WARNING" if recommendation == "TRIM_50" else "CAUTION"

    phase5 = _build_phase5_coach(
        position=pos, recommendation=recommendation, confidence=confidence, reasons=reasons,
        phase2=phase2, phase3=phase3, phase4=phase4,
    )
    phase7_profile = None
    phase7_guidance = None
    if TRADE_DIRECTOR_PHASE6_AVAILABLE and TRADE_DIRECTOR_PHASE7_AVAILABLE:
        try:
            phase7_profile = td7_build_profile(td6_trade_history(250))
            phase7_guidance = td7_adaptive_guidance(recommendation, health, confidence, phase7_profile)
        except Exception:
            phase7_profile = None
            phase7_guidance = None
    phase8_policy = None
    if TRADE_DIRECTOR_PHASE8_AVAILABLE:
        try:
            with ACTIVE_POSITION_LOCK:
                _phase8_prior = dict(ACTIVE_POSITION.get("phase8_policy_state") or {})
            phase8_policy = td8_build_policy(
                recommendation, confidence, phase3, phase4, phase7_guidance, _phase8_prior
            )
            with ACTIVE_POSITION_LOCK:
                ACTIVE_POSITION["phase8_policy_state"] = dict(phase8_policy.get("state") or {})
                ACTIVE_POSITION["phase8_last_policy"] = {k:v for k,v in phase8_policy.items() if k != "state"}
        except Exception:
            phase8_policy = None
    phase9_readiness = None
    if TRADE_DIRECTOR_PHASE9_AVAILABLE:
        try:
            with ACTIVE_POSITION_LOCK:
                _phase9_session = dict(ACTIVE_POSITION.get("phase9_session") or {})
            _phase9_position = dict(pos)
            _phase9_position["option_current_price"] = option_current or option_entry
            phase9_readiness = td9_build_execution_readiness(
                _phase9_position, phase8_policy, phase3, phase4,
                {
                    "max_contracts": os.getenv("APEX_MAX_CONTRACTS", "3"),
                    "max_trade_risk": os.getenv("APEX_MAX_TRADE_RISK", "2000"),
                    "max_daily_loss": os.getenv("APEX_MAX_DAILY_LOSS", "1000"),
                    "max_daily_trades": os.getenv("APEX_MAX_DAILY_TRADES", "3"),
                },
                _phase9_session,
            )
            with ACTIVE_POSITION_LOCK:
                ACTIVE_POSITION["phase9_last_readiness"] = dict(phase9_readiness)
        except Exception:
            phase9_readiness = None
    event = {
        "time": now_et().strftime("%H:%M:%S"),
        "timestamp": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        "kind": "RECOMMENDATION",
        "recommendation": recommendation,
        "trade_health": int(health),
        "confidence": int(confidence),
        "summary": phase5.get("headline"),
        "snapshot": {
            "current_price": current_price, "alignment": alignment, "gex_score": gex_score,
            "continuation_probability": (phase4.get("exit_probability") or {}).get("continuation_probability"),
            "supporting_engines": phase5.get("supporting_engines"),
            "opposing_engines": phase5.get("opposing_engines"),
        },
    }
    timeline = _phase5_record_event(event)

    result = {
        "status": "MONITORING",
        "position": pos,
        "current_price": current_price,
        "option_current_price": option_current or None,
        "unrealized_pnl": option_pnl,
        "unrealized_pnl_pct": option_pnl_pct,
        "underlying_move_in_favor": underlying_move,
        "trade_health": int(health),
        "confidence": int(confidence),
        "approved_side": approved_side,
        "alignment": alignment,
        "gex_score": gex_score,
        "recommendation": recommendation,
        "priority": priority,
        "reasons": reasons,
        "institutional_analysis": phase2,
        "health_engine": phase3,
        "position_intelligence": phase4,
        "trade_coach": phase5,
        "adaptive_intelligence": phase7_guidance,
        "adaptive_profile": phase7_profile,
        "management_policy": phase8_policy,
        "execution_readiness": phase9_readiness,
        "execution_control": (td10_build_control_status(
            phase9_readiness,
            dict(ACTIVE_POSITION.get("phase9_last_decision") or {}),
            dict(ACTIVE_POSITION.get("phase10_session") or {}),
        ) if TRADE_DIRECTOR_PHASE10_AVAILABLE and phase9_readiness else None),
        "recommendation_timeline": timeline,
        "checked_at": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        "flow_snapshot": {
            "bias": flow_item.get("bias"),
            "decision_color": flow_item.get("decision_color"),
            "flow_score": flow_item.get("flow_score"),
            "order_flow_score": flow_item.get("order_flow_score"),
        },
    }

    if TRADE_DIRECTOR_PHASE11_AVAILABLE:
        try:
            _td11_history = td6_trade_history(250) if TRADE_DIRECTOR_PHASE6_AVAILABLE else []
            result["session_intelligence"] = td11_build_session_intelligence(pos, result, _td11_history, now_et().replace(tzinfo=None))
        except Exception as _td11_build_err:
            result["session_intelligence"] = {"version": "PHASE_11", "error": str(_td11_build_err)}

    if TRADE_DIRECTOR_PHASE12_AVAILABLE:
        try:
            _td12_history = td6_trade_history(250) if TRADE_DIRECTOR_PHASE6_AVAILABLE else []
            _td12_snapshot = td12_build_snapshot(pos, result, result.get("session_intelligence"), now_et().replace(tzinfo=None))
            result["market_memory"] = td12_build_intelligence(_td12_snapshot, td12_memory_sessions(500), _td12_history)
        except Exception as _td12_build_err:
            result["market_memory"] = {"version": "PHASE_12", "error": str(_td12_build_err)}

    if TRADE_DIRECTOR_PHASE13_AVAILABLE:
        try:
            with STATE_LOCK:
                _td13_cached = dict(STATE.get("last_result") or {})
            _td13_snapshot = td13_build_snapshot(_td13_cached, result)
            _td13_history = td12_memory_sessions(500) if TRADE_DIRECTOR_PHASE12_AVAILABLE else []
            result["cross_asset_intelligence"] = td13_build_intelligence(_td13_snapshot, result, _td13_history)
        except Exception as _td13_build_err:
            result["cross_asset_intelligence"] = {"version": "PHASE_13", "error": str(_td13_build_err)}

    if TRADE_DIRECTOR_PHASE14_AVAILABLE:
        try:
            _td14_history = td6_trade_history(500) if TRADE_DIRECTOR_PHASE6_AVAILABLE else []
            result["strategy_orchestration"] = td14_build_orchestration(result, _td14_history)
        except Exception as _td14_build_err:
            result["strategy_orchestration"] = {"version": "PHASE_14", "error": str(_td14_build_err)}

    if TRADE_DIRECTOR_PHASE15_AVAILABLE:
        try:
            # Cached-only discovery. Phase 15 never invokes a provider or broker.
            with STATE_LOCK:
                _td15_cached = dict(STATE.get("last_result") or {})
            _td15_contracts = []
            def _td15_collect(node):
                if isinstance(node, dict):
                    for key, value in node.items():
                        if key in ("contracts", "option_contracts", "chain") and isinstance(value, list):
                            _td15_contracts.extend(x for x in value if isinstance(x, dict))
                        elif isinstance(value, (dict, list)):
                            _td15_collect(value)
                elif isinstance(node, list):
                    for value in node:
                        if isinstance(value, (dict, list)):
                            _td15_collect(value)
            _td15_collect(_td15_cached)
            result["options_intelligence"] = td15_build_options_intelligence(result, _td15_contracts[:1000])
        except Exception as _td15_build_err:
            result["options_intelligence"] = {"version": "PHASE_15", "error": str(_td15_build_err)}

    if TRADE_DIRECTOR_PHASE16_AVAILABLE:
        try:
            result["execution_desk"] = td16_build_execution_plan(result)
        except Exception as _td16_build_err:
            result["execution_desk"] = {"version": "PHASE_16", "error": str(_td16_build_err)}

    if TRADE_DIRECTOR_PHASE17_AVAILABLE:
        try:
            # Phase 17 recursively inspects cached APEX state only; it never fetches data.
            with STATE_LOCK:
                _td17_cached = dict(STATE.get("last_result") or {})
            _td17_context = dict(result)
            _td17_context["cached_market"] = _td17_cached
            result["multi_timeframe_intelligence"] = td17_build_multi_timeframe_intelligence(_td17_context)
        except Exception as _td17_build_err:
            result["multi_timeframe_intelligence"] = {"version": "PHASE_17", "error": str(_td17_build_err)}

    if TRADE_DIRECTOR_PHASE18_AVAILABLE:
        try:
            # Phase 18 recursively inspects cached flow evidence only; no provider fan-out.
            with STATE_LOCK:
                _td18_cached = dict(STATE.get("last_result") or {})
            _td18_context = dict(result)
            _td18_context["cached_market"] = _td18_cached
            result["flow_intelligence"] = td18_build_flow_intelligence(_td18_context)
        except Exception as _td18_build_err:
            result["flow_intelligence"] = {"version": "PHASE_18", "error": str(_td18_build_err)}

    if TRADE_DIRECTOR_PHASE19_AVAILABLE:
        try:
            # Phase 19 fuses only already-built cached Trade Director evidence.
            result["decision_intelligence"] = td19_build_decision_intelligence(result)
        except Exception as _td19_build_err:
            result["decision_intelligence"] = {"version": "PHASE_19", "error": str(_td19_build_err)}

    if TRADE_DIRECTOR_PHASE20_AVAILABLE:
        try:
            with ACTIVE_POSITION_LOCK:
                _td20_prior = dict(ACTIVE_POSITION.get("phase20_last_decision_engine") or {})
            result["institutional_decision_engine"] = td20_build_institutional_decision_engine(result, _td20_prior)
        except Exception as _td20_build_err:
            result["institutional_decision_engine"] = {"version": "PHASE_20", "error": str(_td20_build_err)}

    if TRADE_DIRECTOR_PHASE21_AVAILABLE:
        try:
            with ACTIVE_POSITION_LOCK:
                _td21_prior = dict(ACTIVE_POSITION.get("phase21_last_trade_lifecycle") or {})
            result["trade_lifecycle"] = td21_build_trade_lifecycle(result, _td21_prior)
        except Exception as _td21_build_err:
            result["trade_lifecycle"] = {"version": "PHASE_21", "error": str(_td21_build_err)}

    if TRADE_DIRECTOR_PHASE22_AVAILABLE:
        try:
            # Phase 22 reads only the local learning ledger and current coordinated context.
            result["institutional_learning"] = td22_build_learning_intelligence(result)
        except Exception as _td22_build_err:
            result["institutional_learning"] = {"version": "PHASE_22", "error": str(_td22_build_err)}

    if TRADE_DIRECTOR_PHASE23_AVAILABLE:
        try:
            # Phase 23 replays only archived Phase 22 cases; it does not inspect future/live provider data.
            result["replay_laboratory"] = td23_build_replay_lab(limit=25)
        except Exception as _td23_build_err:
            result["replay_laboratory"] = {"version": "PHASE_23", "error": str(_td23_build_err)}

    if TRADE_DIRECTOR_PHASE24_AVAILABLE:
        try:
            # Phase 24 derives review-only policy proposals from learning and replay evidence.
            result["policy_governance"] = td24_build_policy_governance(result)
        except Exception as _td24_build_err:
            result["policy_governance"] = {"version": "PHASE_24", "error": str(_td24_build_err)}

    if TRADE_DIRECTOR_PHASE25_AVAILABLE:
        try:
            # Phase 25 tests Phase 24 proposals against archived outcomes in shadow only.
            result["shadow_validation"] = td25_build_shadow_validation(result)
        except Exception as _td25_build_err:
            result["shadow_validation"] = {"version": "PHASE_25", "error": str(_td25_build_err)}

    if TRADE_DIRECTOR_PHASE26_AVAILABLE:
        try:
            # Phase 26 observes the coordinated stack; it cannot mutate any upstream phase.
            result["institutional_command_center"] = td26_build_command_center(result)
        except Exception as _td26_build_err:
            result["institutional_command_center"] = {"version": "PHASE_26", "error": str(_td26_build_err)}

    if TRADE_DIRECTOR_PHASE27_AVAILABLE:
        try:
            # Phase 27 observes release evidence and records no automatic runtime changes.
            result["change_control"] = td27_build_change_control(result)
        except Exception as _td27_build_err:
            result["change_control"] = {"version": "PHASE_27", "error": str(_td27_build_err)}

    if TRADE_DIRECTOR_PHASE28_AVAILABLE:
        try:
            # Phase 28 records append-only provenance after the coordinated stack is complete.
            result["data_lineage"] = td28_build_data_lineage(result, persist=True)
        except Exception as _td28_build_err:
            result["data_lineage"] = {"version": "PHASE_28", "error": str(_td28_build_err)}

    if TRADE_DIRECTOR_PHASE29_AVAILABLE:
        try:
            # Phase 29 aggregates portfolio exposure and recommends bounded advisory allocation.
            result["portfolio_allocation"] = td29_build_portfolio_allocation(result)
        except Exception as _td29_build_err:
            result["portfolio_allocation"] = {"version": "PHASE_29", "error": str(_td29_build_err)}

    if TRADE_DIRECTOR_PHASE30_AVAILABLE:
        try:
            # Phase 30 certifies readiness only; it has no live broker submission path.
            result["execution_certification"] = td30_build_execution_certification(result)
        except Exception as _td30_build_err:
            result["execution_certification"] = {"version": "PHASE_30", "error": str(_td30_build_err)}

    if TRADE_DIRECTOR_PHASE31_AVAILABLE:
        try:
            # Phase 31 captures only actionable decisions and grades none without supplied market bars.
            result["institutional_evidence"] = td31_build_institutional_evidence(result, auto_capture=True)
        except Exception as _td31_build_err:
            result["institutional_evidence"] = {"version": "PHASE_31", "error": str(_td31_build_err)}

    if TRADE_DIRECTOR_PHASE32_AVAILABLE:
        try:
            # Phase 32 is read-only analytics over immutable Phase 31 evidence.
            result["performance_calibration"] = td32_build_performance_calibration_center()
        except Exception as _td32_build_err:
            result["performance_calibration"] = {"version": "PHASE_32", "error": str(_td32_build_err)}

    with ACTIVE_POSITION_LOCK:
        ACTIVE_POSITION["last_checked_at"] = result["checked_at"]
        ACTIVE_POSITION["last_recommendation"] = recommendation
        if result.get("session_intelligence"):
            ACTIVE_POSITION["phase11_last_session"] = dict(result["session_intelligence"])
        if result.get("market_memory"):
            ACTIVE_POSITION["phase12_last_intelligence"] = dict(result["market_memory"])
        if result.get("cross_asset_intelligence"):
            ACTIVE_POSITION["phase13_last_intelligence"] = dict(result["cross_asset_intelligence"])
        if result.get("strategy_orchestration"):
            ACTIVE_POSITION["phase14_last_orchestration"] = dict(result["strategy_orchestration"])
        if result.get("options_intelligence"):
            ACTIVE_POSITION["phase15_last_intelligence"] = dict(result["options_intelligence"])
        if result.get("execution_desk"):
            ACTIVE_POSITION["phase16_last_execution_desk"] = dict(result["execution_desk"])
        if result.get("multi_timeframe_intelligence"):
            ACTIVE_POSITION["phase17_last_multi_timeframe"] = dict(result["multi_timeframe_intelligence"])
        if result.get("flow_intelligence"):
            ACTIVE_POSITION["phase18_last_flow_intelligence"] = dict(result["flow_intelligence"])
        if result.get("decision_intelligence"):
            ACTIVE_POSITION["phase19_last_decision_intelligence"] = dict(result["decision_intelligence"])
        if result.get("institutional_decision_engine"):
            ACTIVE_POSITION["phase20_last_decision_engine"] = dict(result["institutional_decision_engine"])
        if result.get("trade_lifecycle"):
            ACTIVE_POSITION["phase21_last_trade_lifecycle"] = dict(result["trade_lifecycle"])
        if result.get("institutional_learning"):
            ACTIVE_POSITION["phase22_last_learning"] = dict(result["institutional_learning"])
        if result.get("replay_laboratory"):
            ACTIVE_POSITION["phase23_last_replay_lab"] = dict(result["replay_laboratory"])
        if result.get("policy_governance"):
            ACTIVE_POSITION["phase24_last_policy_governance"] = dict(result["policy_governance"])
        if result.get("shadow_validation"):
            ACTIVE_POSITION["phase25_last_shadow_validation"] = dict(result["shadow_validation"])
        if result.get("institutional_command_center"):
            ACTIVE_POSITION["phase26_last_command_center"] = dict(result["institutional_command_center"])
        if result.get("change_control"):
            ACTIVE_POSITION["phase27_last_change_control"] = dict(result["change_control"])
        if result.get("data_lineage"):
            ACTIVE_POSITION["phase28_last_data_lineage"] = dict(result["data_lineage"])
        if result.get("portfolio_allocation"):
            ACTIVE_POSITION["phase29_last_portfolio_allocation"] = dict(result["portfolio_allocation"])
        if result.get("execution_certification"):
            ACTIVE_POSITION["phase30_last_execution_certification"] = dict(result["execution_certification"])
        if result.get("institutional_evidence"):
            ACTIVE_POSITION["phase31_last_institutional_evidence"] = dict(result["institutional_evidence"])
        if result.get("performance_calibration"):
            ACTIVE_POSITION["phase32_last_performance_calibration"] = dict(result["performance_calibration"])

    return result


# ---------------------------------------------------------------------------
# Performance Dashboard Engine (pulls from tracking DB)
# ---------------------------------------------------------------------------

def build_performance_dashboard() -> Dict[str, Any]:
    """
    Builds a comprehensive performance summary from the tracking DB.
    Returns win rate, average hold, best setup, PnL estimates.
    This is the /api/performance endpoint response.
    """
    if not TRACKING_ENABLED or not TRACKING_AVAILABLE:
        return {
            "enabled": False,
            "message": "Tracking not enabled or DB unavailable.",
            "summary": {},
            "monthly": [],
            "best_setup": None,
        }
    try:
        conn = get_db_connection()
        rows = conn.execute(
            "SELECT * FROM tracked_ideas WHERE outcome IS NOT NULL"
        ).fetchall()
        open_count = conn.execute(
            "SELECT COUNT(*) AS c FROM tracked_ideas WHERE outcome IS NULL"
        ).fetchone()["c"]
        conn.close()
    except Exception as e:
        return {"enabled": True, "error": str(e), "summary": {}, "monthly": [], "best_setup": None}

    if not rows:
        return {
            "enabled": True,
            "message": "No resolved trades yet. Performance data accumulates as trades close.",
            "open_positions": open_count,
            "summary": {},
            "monthly": {},
            "best_setup": None,
        }

    total = len(rows)
    wins = [r for r in rows if r["outcome"] in ("T1", "T2")]
    stops = [r for r in rows if r["outcome"] == "STOP"]
    expired = [r for r in rows if r["outcome"] == "EXPIRED"]
    win_rate = round(len(wins) / (total - len(expired)) * 100, 1) if (total - len(expired)) > 0 else 0.0

    win_days = [r["trading_days_to_resolution"] for r in wins if r["trading_days_to_resolution"]]
    stop_days = [r["trading_days_to_resolution"] for r in stops if r["trading_days_to_resolution"]]
    avg_win_hold = round(statistics.mean(win_days), 1) if win_days else None
    avg_stop_hold = round(statistics.mean(stop_days), 1) if stop_days else None

    # Best setup by win rate (bucket + direction with >= 3 trades)
    from collections import defaultdict
    bucket_stats: Dict[str, Dict] = defaultdict(lambda: {"wins": 0, "total": 0, "label": ""})
    for r in rows:
        if r["outcome"] == "EXPIRED":
            continue
        key = f"{score_bucket(r['final_score'] or 0)} {r['direction']}"
        bucket_stats[key]["wins"] += 1 if r["outcome"] in ("T1", "T2") else 0
        bucket_stats[key]["total"] += 1
        bucket_stats[key]["label"] = key
    best_setup = None
    best_wr = 0.0
    for key, s in bucket_stats.items():
        if s["total"] >= 3:
            wr = s["wins"] / s["total"]
            if wr > best_wr:
                best_wr = wr
                best_setup = {"setup": key, "win_rate_pct": round(wr * 100, 1), "sample": s["total"]}

    # Monthly summary
    monthly: Dict[str, Dict] = {}
    for r in rows:
        try:
            month = dt.datetime.fromisoformat(r["opened_at"]).strftime("%Y-%m")
        except Exception:
            month = "unknown"
        m = monthly.setdefault(month, {"wins": 0, "stops": 0, "expired": 0, "total": 0})
        m["total"] += 1
        if r["outcome"] in ("T1", "T2"):
            m["wins"] += 1
        elif r["outcome"] == "STOP":
            m["stops"] += 1
        else:
            m["expired"] += 1

    return {
        "enabled": True,
        "summary": {
            "total_trades": total,
            "wins": len(wins),
            "stops": len(stops),
            "expired": len(expired),
            "win_rate_pct": win_rate,
            "avg_hold_win_days": avg_win_hold,
            "avg_hold_stop_days": avg_stop_hold,
            "open_positions": open_count,
        },
        "best_setup": best_setup,
        "monthly": [{"month": k, **v} for k, v in sorted(monthly.items())],
        "generated_at": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
    }


# ---------------------------------------------------------------------------
# Institutional OS Master Endpoint
# Single call that returns everything the APEX Institutional OS dashboard needs.
# ---------------------------------------------------------------------------

def build_institutional_os(ticker: str, include_heatmap: bool = True) -> Dict[str, Any]:
    """
    Master endpoint data for the APEX Institutional OS dashboard.
    Calls Flow/GEX, builds Story, applies Decay, optionally runs Heatmap.
    All in one shot for the dashboard's polling loop.
    """
    with TRADE_ASSISTANT_LOCK:
        last_signal = TRADE_ASSISTANT_STATE.get("last_signal")

    # Core flow/gex snapshot
    flow_item = quantdata_flow_snapshot(ticker)

    # Build assistant decision (same as /api/assistant)
    assistant = build_trade_assistant_decision(flow_item, last_signal)

    # Confidence decay
    alignment = safe_float(flow_item.get("institutional_alignment"), 50.0)
    age_secs = signal_age_seconds(last_signal) or 0
    decay = confidence_decay(alignment, age_secs, ASSISTANT_SIGNAL_VALID_SECONDS)

    # Institutional story
    story = build_institutional_story(ticker, flow_item, last_signal)

    # Heat map (parallel, can be disabled per-call)
    heatmap_data = build_institutional_heatmap() if include_heatmap else None

    # Session context
    session_ctx = market_session_context()

    # Position monitor
    position_status = monitor_active_position() if POSITION_MONITOR_ENABLED else {"status": "DISABLED"}

    return {
        "version": VERSION_45,
        "ticker": ticker,
        "updated_at": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        "updated_at_iso": dt.datetime.now(dt.timezone.utc).isoformat(),
        "session": session_ctx,
        "decision": {
            "state": assistant.get("state"),
            "priority": assistant.get("priority"),
            "message": assistant.get("message"),
            "action": assistant.get("action"),
            "approved_side": assistant.get("approved_side"),
            "institutional_alignment": assistant.get("institutional_alignment"),
            "fresh_signal": assistant.get("fresh_signal"),
            "signal_seconds_remaining": assistant.get("signal_seconds_remaining"),
            "signal_ttl_seconds": assistant.get("signal_ttl_seconds"),
            "checklist": assistant.get("checklist"),
            "trade_plan": assistant.get("trade_plan"),
        },
        "confidence_decay": decay,
        "flow": {
            "ticker": ticker,
            "bias": flow_item.get("bias"),
            "decision_color": flow_item.get("decision_color"),
            "flow_score": flow_item.get("flow_score"),
            "order_flow_score": flow_item.get("order_flow_score"),
            "net_premium": flow_item.get("net_premium"),
            "sweep_count": flow_item.get("sweep_count"),
            "gex_score": flow_item.get("gex_score"),
            "call_wall": flow_item.get("call_wall"),
            "put_wall": flow_item.get("put_wall"),
            "zero_gamma": flow_item.get("zero_gamma"),
            "stock_price": flow_item.get("stock_price"),
            "notes": flow_item.get("notes", [])[:6],
        },
        "story": story,
        "heatmap": heatmap_data,
        "position_monitor": position_status,
        "last_signal": last_signal,
    }


# ---------------------------------------------------------------------------
# New v4.5 HTML Template for the APEX Institutional OS Dashboard
# Replaces ASSISTANT_HTML with the full OS experience.
# ---------------------------------------------------------------------------

# APEX_OS_HTML migrated to templates/apex_os.html

# HTML migrated to templates/dashboard.html




# FLOW_HTML migrated to templates/flow.html


# ASSISTANT_HTML migrated to templates/assistant.html

@app.route("/assistant")
def assistant_dashboard():
    return render_template("assistant.html", version=VERSION, asset_version=STATIC_ASSET_VERSION)


@app.route("/api/session")
def api_session():
    return jsonify(market_session_context())

@app.route("/api/assistant")
def api_assistant():
    ticker = request.args.get("ticker", ASSISTANT_TICKER).upper()
    flow_item = quantdata_flow_snapshot(ticker)
    with TRADE_ASSISTANT_LOCK:
        sig = TRADE_ASSISTANT_STATE.get("last_signal")
    assistant = build_trade_assistant_decision(flow_item, sig)
    with TRADE_ASSISTANT_LOCK:
        TRADE_ASSISTANT_STATE.update(assistant)
        TRADE_ASSISTANT_STATE["last_decision"] = assistant
    return jsonify({"ok": True, "version": VERSION, "ticker": ticker, "flow": flow_item, "assistant": assistant})

_TV_EVENTS = _tv_guard.WebhookEventStore(lambda: get_db_connection())


def _record_tv_management(payload: Dict[str, Any], item: Any, ticker: str) -> Dict[str, Any]:
    """Log an exit/target/stop/add message. It can never create an entry."""
    event = {
        "ticker": ticker, "action": item.action, "side": item.side or None,
        "price": payload.get("price"), "reason": payload.get("reason"),
        "strategy_id": payload.get("strategy_id"), "bar_time": payload.get("bar_time"),
        "bar_age_seconds": item.bar_age_seconds,
        "received_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "execution_authority": False,
    }
    with STATE_LOCK:
        log = SCANNER_STATE.setdefault("tv_management_log", [])
        log.insert(0, event)
        SCANNER_STATE["tv_management_log"] = log[:50]
    cleared = False
    if item.action in _tv_guard.EXIT_ACTIONS:
        # The script closed this trade, so its entry must stop showing as live. An
        # exit without a bar time, or from before the entry, leaves it alone.
        with TRADE_ASSISTANT_LOCK:
            last = TRADE_ASSISTANT_STATE.get("last_signal") or {}
            entry_bar = _tv_guard.parse_bar_time(last.get("bar_time"))
            if (last.get("ticker") == ticker and last.get("signal") == item.side
                    and item.bar_time is not None and entry_bar is not None and item.bar_time >= entry_bar):
                TRADE_ASSISTANT_STATE.update({
                    "last_signal": None, "last_decision": None, "fresh_signal": False, "alert": False,
                    "state": "SIGNAL_EXITED", "priority": "INFO",
                    "message": f"Pine closed its {item.side} trade.",
                    "action": "Do not enter on the earlier trigger. Wait for the next one.",
                    "trade_plan": {},
                })
                cleared = True
    event["cleared_entry_signal"] = cleared
    return event


@app.route("/tv_signal", methods=["POST"])
def tv_signal():
    # force=True: TradingView posts JSON with a text/plain Content-Type;
    # without force, get_json returns None and the secret reads as empty —
    # rejecting a correct secret (root cause of the 2026-07-27 session-long
    # webhook outage). silent=True keeps malformed bodies from raising.
    payload = request.get_json(silent=True, force=True) or {}
    if not isinstance(payload, dict):
        payload = {}
    secret = str(payload.get("secret", "")).strip()
    if not WEBHOOK_SECRET:
        return jsonify({"ok": False, "error": "webhook disabled: secret not configured"}), 503
    if not hmac.compare_digest(secret.encode("utf-8"), WEBHOOK_SECRET.encode("utf-8")):
        # Loud server-side log: a silent webhook outage means no Pine
        # confirmations reach the execution engine for the whole session.
        # Log lengths only — never the received value.
        print(f"WEBHOOK REJECTED (bad secret): received len={len(secret)}, expected len={len(WEBHOOK_SECRET)}, ticker={payload.get('ticker')!r}, source={payload.get('source', payload.get('system'))!r}", flush=True)
        return jsonify({"ok": False, "error": "bad secret"}), 403

    # APEX 66.5.0 — a dedicated TradingView BPSPX alert may update daily
    # breadth without being misclassified as an executable trade signal.
    bpspx_value = safe_float(payload.get("bpspx"), -1.0)
    if str(payload.get("source") or "").upper() in {"APEX_BREADTH", "BPSPX"} and 0 <= bpspx_value <= 100:
        observed_at = dt.datetime.now(dt.timezone.utc).isoformat()
        with STATE_LOCK:
            observations = list(SCANNER_STATE.get("bpspx_history") or [])
            previous = safe_float(SCANNER_STATE.get("bpspx"), -1.0)
            observations.append(bpspx_value)
            SCANNER_STATE["bpspx"] = bpspx_value
            SCANNER_STATE["bpspx_previous"] = previous if previous >= 0 else None
            SCANNER_STATE["bpspx_history"] = observations[-100:]
            SCANNER_STATE["bpspx_observed_at"] = observed_at
        breadth = build_breadth_regime({
            "bpspx": bpspx_value,
            "bpspx_previous": previous if previous >= 0 else None,
            "bpspx_history": observations,
            "bpspx_source": "tradingview_bpspx",
            "bpspx_observed_at": observed_at,
        }) if BREADTH_REGIME_AVAILABLE and build_breadth_regime is not None else {}
        return jsonify({"ok": True, "version": VERSION, "accepted": "BPSPX", "breadth_regime": breadth})

    ticker = normalize_signal_ticker(str(payload.get("ticker", ASSISTANT_TICKER)))
    now = dt.datetime.now(dt.timezone.utc)
    item = _tv_guard.classify(payload, now=now, max_bar_age_seconds=TV_MAX_BAR_AGE_SECONDS)
    if item.kind != _tv_guard.REJECT and ticker not in SIGNAL_TICKERS:
        item = dataclasses.replace(item, kind=_tv_guard.REJECT, reason="unsupported_ticker", http_status=422)
    summary = {"action": item.action, "side": item.side, "bar_age_seconds": item.bar_age_seconds,
               "warnings": item.warnings}
    if item.kind == _tv_guard.REJECT:
        print(f"WEBHOOK REJECTED ({item.reason}): action={item.action[:40]!r} side={item.side!r} "
              f"ticker={ticker[:20]!r} bar_age={item.bar_age_seconds}", flush=True)
        with STATE_LOCK:
            SCANNER_STATE["tv_rejected_log"] = ([{
                "received_at": now.isoformat(), "reason": item.reason, "action": item.action[:40],
                "side": item.side, "ticker": ticker[:20], "bar_age_seconds": item.bar_age_seconds,
            }] + list(SCANNER_STATE.get("tv_rejected_log") or []))[:50]
        return jsonify({"ok": False, "error": item.reason, **summary}), item.http_status
    key = _tv_guard.event_key(payload, item)
    if not _TV_EVENTS.claim(key, item, ticker=ticker, now=now):
        return jsonify({"ok": True, "duplicate": True, "kind": item.kind, **summary})
    try:
        if item.kind == _tv_guard.MANAGEMENT:
            event = _record_tv_management(payload, item, ticker)
            response = jsonify({"ok": True, "version": VERSION, "kind": item.kind, "event": event, **summary})
        else:
            response = _process_tv_entry(payload, ticker, item)
    except Exception:
        # Release the claim so TradingView's re-send after this 500 is accepted.
        _TV_EVENTS.release(key)
        raise
    _TV_EVENTS.finish(key)
    return response


@app.route("/api/tv_management_log")
def api_tv_management_log():
    """Recent Pine exit/target/stop messages. Informational only."""
    with STATE_LOCK:
        log = list(SCANNER_STATE.get("tv_management_log") or [])
        rejected = list(SCANNER_STATE.get("tv_rejected_log") or [])
    return jsonify({"ok": True, "count": len(log), "events": log, "rejected": rejected})


def _process_tv_entry(payload: Dict[str, Any], ticker: str, item: Any):
    """Entry pipeline. Called only for a validated, first-seen ENTRY alert."""
    side = item.side

    # Full signal enriched with Pine v6 context fields
    signal = {
        "ticker":       ticker,
        "signal":       side,
        "action":       item.action,
        "direction":    str(payload.get("direction", "")),
        "price":        payload.get("price"),
        "score":        payload.get("score"),
        "close":        payload.get("close") or payload.get("price"),
        "timeframe":    payload.get("timeframe"),
        "system":       payload.get("source", payload.get("system", "APEX_PRO")),
        # APEX context from Pine inputs
        "apex_decision":      payload.get("apex_decision"),
        "apex_auction":       payload.get("apex_auction"),
        "apex_poc_migration": payload.get("apex_poc_migration"),
        "apex_acceptance":    payload.get("apex_acceptance"),
        "apex_ici":           payload.get("apex_ici"),
        "poc":                payload.get("poc"),
        "vah":                payload.get("vah"),
        "val":                payload.get("val"),
        # Chart confirmation from Pine
        "ema8":           payload.get("ema8"),
        "ema21":          payload.get("ema21"),
        "vwap":           payload.get("vwap"),
        "vix":            payload.get("vix"),
        "orb_high":       payload.get("orb_high"),
        "orb_low":        payload.get("orb_low"),
        "intern_score":   payload.get("intern_score"),
        "signal_num":     payload.get("signal_num"),
        "bar_time":       payload.get("bar_time"),
        # Underlying risk/management references for manual Power E*TRADE handoff.
        "stop":            payload.get("stop") or payload.get("sl"),
        "target1":         payload.get("target1") or payload.get("tp1"),
        "target2":         payload.get("target2") or payload.get("tp2"),
        "target3":         payload.get("target3") or payload.get("tp3"),
        "risk_max":        payload.get("riskMax") or payload.get("risk_max"),
        "daily_loss_max":  payload.get("dailyLossMax") or payload.get("daily_loss_max"),
        "max_hold_minutes":payload.get("maxHoldMinutes") or payload.get("max_hold_minutes"),
        "trade_count":     payload.get("tradeCount") or payload.get("trade_count"),
        # Explicit authenticated risk evidence. Configured limits are not
        # substituted for live session facts; missing facts remain null.
        "proposed_risk":      payload.get("proposedRisk") if payload.get("proposedRisk") is not None else payload.get("proposed_risk"),
        "daily_realized_pnl": payload.get("dailyRealizedPnl") if payload.get("dailyRealizedPnl") is not None else payload.get("daily_realized_pnl"),
        "trades_today":       payload.get("tradesToday") if payload.get("tradesToday") is not None else payload.get("trades_today"),
        "last_trade_at":      payload.get("lastTradeAt") or payload.get("last_trade_at"),
        # Outcome tracking — filled in later via /api/signal_outcome
        "outcome":        None,
        "outcome_pnl":    None,
        "outcome_notes":  None,
        "received_at":    dt.datetime.now(dt.timezone.utc).isoformat(),
        "received_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
    }

    # Persist signal in SCANNER_STATE signal log (last 50)
    with STATE_LOCK:
        log = SCANNER_STATE.setdefault("signal_log", [])
        log.insert(0, signal)
        SCANNER_STATE["signal_log"] = log[:50]

    # Also persist to the durable signal-evaluator DB (survives restarts; auto-scored later).
    if globals().get("SIGEVAL_AVAILABLE"):
        try:
            _sigeval.record_signal(signal)
        except Exception:
            pass

    flow_item = quantdata_flow_snapshot(ticker)
    assistant = build_trade_assistant_decision(flow_item, signal)
    with TRADE_ASSISTANT_LOCK:
        TRADE_ASSISTANT_STATE.update(assistant)
        TRADE_ASSISTANT_STATE["last_signal"]   = signal
        TRADE_ASSISTANT_STATE["last_decision"] = assistant

    # APEX 69.8.1 — capture every Pine trigger regardless of the assistant's
    # disposition. A rejected/blocked trigger is evidence, not discarded data.
    if TRIGGER_OBSERVATORY_69_8_0_AVAILABLE and observe_pine_trigger is not None:
        try:
            _trigger_capture = observe_pine_trigger(signal, assistant)
            signal["trigger_observation"] = {
                "trigger_id": _trigger_capture.get("trigger_id"),
                "created": bool(_trigger_capture.get("created")),
                "disposition": _trigger_capture.get("disposition"),
                "manual_etrade_handoff": _trigger_capture.get("etrade_handoff") or {},
                "execution_authority": False, "broker_mutation": False,
            }
        except Exception as _trigger_capture_err:
            signal["trigger_observation"] = {
                "created": False, "status": "DEGRADED",
                "error": f"{type(_trigger_capture_err).__name__}: {_trigger_capture_err}",
                "execution_authority": False, "broker_mutation": False,
            }

    if assistant.get("alert"):
        send_telegram(
            f"🚨 APEX ENTER {side}\n"
            f"Ticker: {ticker} · Price: {signal.get('price')}\n"
            f"Auction: {signal.get('apex_auction','--')} · ICI: {signal.get('apex_ici','--')}\n"
            f"POC: {signal.get('poc','--')} · Bar: {signal.get('bar_time','--')}\n"
            f"Internals: {signal.get('intern_score','--')}/3 · Signal #{signal.get('signal_num','--')}"
        )

    return jsonify({"ok": True, "version": VERSION, "kind": item.kind, "warnings": item.warnings,
                    "bar_age_seconds": item.bar_age_seconds,
                    "signal": signal, "flow": flow_item, "assistant": assistant})

@app.route("/api/signal_scorecard")
def api_signal_scorecard():
    """GET /api/signal_scorecard[?system=PINE_APEX_OS_v1] — win/loss + ICI-split stats."""
    if not globals().get("SIGEVAL_AVAILABLE"):
        return jsonify({"ok": False, "error": "signal_evaluator unavailable"})
    try:
        return jsonify(_sigeval.scorecard(request.args.get("system")))
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})


@app.route("/api/signal_log")
def api_signal_log():
    """GET /api/signal_log — last 50 Pine signals received at /tv_signal."""
    with STATE_LOCK:
        log = SCANNER_STATE.get("signal_log", [])
    return jsonify({"ok": True, "count": len(log), "signals": log})


@app.route("/api/apex_signals")
def api_apex_signals():
    """GET /api/apex_signals — APEX signal-outcome spine (Piece Two).

    Every actionable APEX decision logged with entry context, plus the tracked
    outcome (MFE/MAE/WIN/LOSS/EXPIRED). Query params:
      ?limit=N        (default 50)
      ?status=OPEN|WIN|LOSS|EXPIRED
    Returns the log AND measured edge statistics (never estimated).
    """
    try:
        limit = max(1, min(500, int(request.args.get("limit", 50))))
    except Exception:
        limit = 50
    status = request.args.get("status")
    signals = get_apex_signals(limit=limit, status=status)
    return jsonify({
        "ok": True,
        "version": VERSION,
        "available": SPINE_AVAILABLE,
        "count": len(signals),
        "signals": signals,
        "stats": signal_spine_stats(),
    })


@app.route("/api/edge_stats")
def api_edge_stats():
    """GET /api/edge_stats — measured edge statistics from realized outcomes.
    Consumed by the Execution tab's Edge Statistics block. ?direction=CALL|PUT
    to filter. `ready:false` means not enough resolved trades yet — show pending,
    never a fabricated number."""
    direction = request.args.get("direction")
    return jsonify({
        "ok": True,
        "version": VERSION,
        "available": SPINE_AVAILABLE,
        "stats": signal_spine_stats(direction=direction),
        "by_direction": {
            "CALL": signal_spine_stats(direction="CALL"),
            "PUT": signal_spine_stats(direction="PUT"),
        },
    })


@app.route("/api/signal_outcome", methods=["POST"])
def api_signal_outcome():
    """POST /api/signal_outcome — mark the outcome of a received signal.

    Body: { "received_at": "<iso>", "outcome": "WIN|LOSS|SCRATCH", "pnl": 0.0, "notes": "..." }
    """
    body = request.get_json(silent=True) or {}
    received_at = body.get("received_at")
    if not received_at:
        return jsonify({"ok": False, "error": "received_at required"}), 400
    with STATE_LOCK:
        log = SCANNER_STATE.get("signal_log", [])
        matched = False
        for sig in log:
            if sig.get("received_at") == received_at:
                sig["outcome"]       = body.get("outcome")
                sig["outcome_pnl"]   = body.get("pnl")
                sig["outcome_notes"] = body.get("notes")
                matched = True
                break
    return jsonify({"ok": matched, "updated": matched})


@app.route("/flow")
def flow_dashboard():
    return render_template("flow.html", version=VERSION, asset_version=STATIC_ASSET_VERSION)

@app.route("/api/flow")
def api_flow():
    tickers_raw = request.args.get("tickers", "")
    tickers = [x.strip().upper() for x in tickers_raw.split(",") if x.strip()] or FLOW_DASHBOARD_TICKERS
    items = []
    for ticker in tickers[:10]:
        items.append(quantdata_flow_snapshot(ticker))
    return jsonify({
        "ok": True,
        "version": VERSION,
        "quantdata_configured": bool(QUANTDATA_API_KEY),
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "updated_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        "tickers": tickers[:10],
        "items": items,
    })

@app.route("/api/flow/<ticker>")
def api_flow_ticker(ticker: str):
    return jsonify(quantdata_flow_snapshot(ticker.upper()))

@app.route("/scanner")
def scanner_dashboard():
    """Legacy scanner dashboard with manual scan button and current scanner STATE.

    The dashboard.html template expects a `data` object for its initial JSON
    payload. Rendering it without that object can raise a template/tojson error
    and produce a 500 page. Always pass a STATE snapshot.
    """
    with STATE_LOCK:
        data = dict(STATE)
    return render_template("dashboard.html", data=data)

@app.route("/")
def dashboard():
    return redirect("/apex_os", code=302)

@app.route("/dashboard.json")
def dashboard_json():
    with STATE_LOCK:
        return jsonify(dict(STATE))

@app.route("/api/status")
def api_status():
    with STATE_LOCK:
        payload = dict(STATE)
    payload["version"] = VERSION
    _mode = system_mode()
    payload["system_mode"] = _mode["mode"]
    payload["system_mode_detail"] = _mode
    return jsonify(payload)


@app.route("/api/scanner_ideas")
def api_scanner_ideas():
    """Compact scanner results for the Institutional OS panel."""
    with STATE_LOCK:
        ideas = list(STATE.get("ideas", []))
        return jsonify({
            "ok": True,
            "version": VERSION,
            "session": STATE.get("session"),
            "updated_at": STATE.get("updated_at"),
            "updated_at_et": STATE.get("updated_at_et"),
            "scan_in_progress": STATE.get("scan_in_progress"),
            "last_scan_status": STATE.get("last_scan_status"),
            "last_error": STATE.get("last_error"),
            "idea_count": len(ideas),
            "ideas": ideas,
        })


@app.route("/api/run", methods=["GET", "POST"])
def api_run():
    from engine.scanner_entrypoint_policy import scan_session_allowed
    _session = session_status()
    if not scan_session_allowed(_session):
        return jsonify({"ok": False, "status": "SESSION_BLOCKED", "session": _session,
                        "source": "API_RUN", "message": "Full scans are disabled during CLOSED sessions."}), 409
    ran = run_scan_once(force=True, source="API_RUN")
    with STATE_LOCK:
        return jsonify({"ok": ran, "status": STATE.get("last_scan_status"),
                        "source": "API_RUN", "ideas": len(STATE.get("ideas", []))})


@app.route("/api/backtest_stats")
def api_backtest_stats():
    try:
        return jsonify(backtest_stats())
    except Exception as e:
        return jsonify({"enabled": TRACKING_ENABLED, "error": str(e), "buckets": []}), 500

@app.route("/api/component-liveness")
def api_component_liveness():
    """GET /api/component-liveness — latest liveness snapshot from the most
    recent compose. Distinguishes FROZEN (stuck) from STABLE (quiet) components
    so a dead panel can't hide behind an unchanging value."""
    try:
        with STATE_LOCK:
            osp = STATE.get("last_institutional_os")
        if isinstance(osp, dict) and "component_liveness" in osp:
            return jsonify(osp["component_liveness"])
    except Exception:
        pass
    # Fall back to composing fresh if no cached snapshot carries it.
    try:
        osp = build_institutional_os("SPX", include_heatmap=False)
        return jsonify(osp.get("component_liveness")
                       or {"ok": True, "available": False, "reason": "liveness not yet computed"})
    except Exception as e:
        return jsonify({"ok": True, "available": False, "error": f"{type(e).__name__}: {e!r}"})


@app.route("/api/diagnostics")
def api_diagnostics():
    with STATE_LOCK:
        ideas = list(STATE.get("ideas", []))
        return jsonify({
            "ok": True,
            "mode": VERSION,
            "scanner_started": SCANNER_STARTED,
            "scan_in_progress": STATE.get("scan_in_progress"),
            "scan_started_at": STATE.get("scan_started_at"),
            "last_scan_duration_seconds": STATE.get("last_scan_duration_seconds"),
            "scan_workers": SCAN_WORKERS,
            "tracking_enabled": TRACKING_ENABLED,
            "tracking_available": TRACKING_AVAILABLE,
            "db_path": DB_PATH,
            "updated_at": STATE.get("updated_at"),
            "last_error": STATE.get("last_error"),
            "last_scan_status": STATE.get("last_scan_status"),
            "circuit_breaker": STATE.get("circuit_breaker"),
            "data_sources": {
                "polygon": bool(POLYGON_API_KEY),
                "quantdata": bool(QUANTDATA_API_KEY),
                "benzinga_direct_key": bool(BENZINGA_API_KEY),
                "benzinga_source": BENZINGA_SOURCE,
                "massive": bool(MASSIVE_API_KEY),
                "telegram": bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID),
            },
            "market_regime": STATE.get("market_regime"),
            "ticker_count": STATE.get("ticker_count"),
            "ideas": len(ideas),
            "min_final_score": MIN_FINAL_SCORE,
            "min_alert_score": MIN_ALERT_SCORE,
            "closest_to_qualifying": STATE.get("scan_debug", []),
        })

@app.route("/api/auction_intelligence")
def api_auction_intelligence():
    """GET /api/auction_intelligence?ticker=SPX — full auction intelligence read."""
    ticker = request.args.get("ticker", "SPX").upper()
    if not AUCTION_INTEL_AVAILABLE or build_auction_intelligence is None:
        return jsonify({"ok": False, "error": "Auction intelligence engine not available."}), 503
    try:
        volume_bundle = _volume_profile_bundle(ticker=ticker, days=1, multiplier=5)
        vp_cur   = volume_bundle.get("profile") or {}
        vp_pri   = volume_bundle.get("prior_profile") or {}
        flow_snap= quantdata_flow_snapshot(ticker)
        price    = _sf((vp_cur.get("levels") or {}).get("poc")) or _sf(flow_snap.get("stock_price"))
        intel    = build_auction_intelligence(
            current_profile=vp_cur, prior_profile=vp_pri, earlier_poc=None,
            latest_profile=volume_bundle.get("latest_profile"),
            current_price=price or 0.0,
            flow_bias=flow_snap.get("bias", "MIXED"),
            flow_momentum="STABLE", sweep_count=0,
            gamma_regime="MIXED",
            call_wall=_sf(flow_snap.get("call_wall")),
            put_wall=_sf(flow_snap.get("put_wall")),
        )
        intel["ok"] = True
        intel["ticker"] = ticker
        intel["version"] = VERSION
        intel["updated_at_et"] = now_et().strftime("%Y-%m-%d %H:%M:%S ET")
        return jsonify(intel)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/market_status")
def api_market_status():
    """GET /api/market_status — current session state and per-component status panel."""
    session = session_status()
    panel   = _build_market_status_panel(session)
    _mode   = system_mode(session)
    return jsonify({
        "ok": True, "version": VERSION,
        "system_mode": _mode["mode"],
        "system_mode_detail": _mode,
        **panel,
    })


def _resolve_health_state(session, scan_in_progress, updated_at, last_scan_duration,
                          scanner_started, now=None, scanner_heartbeat_fresh=False,
                          scan_completion_runtime=None):
    """Disambiguate the runtime health of the scan pipeline into ONE explicit state.

    Resolves the ambiguity the assessment flagged: 'is the system idle because the
    market is closed, warming up, actively scanning, or serving stale data?' Those
    are materially different and must be distinct.

    Returns {state, detail, data_fresh}. States:
      CLOSED    — market closed; idleness is expected, not a fault.
      WARMING   — scanner started but no completed scan yet (cold start / first cycle).
      HEALTHY   — a scan completed recently and data is fresh.
      STALE     — last completed scan is older than the freshness window.
      DEGRADED  — scanner not started, or an error condition.
    """
    import datetime as _dt
    now = now or _dt.datetime.now(_dt.timezone.utc)
    STALE_AFTER_S = float(os.getenv("HEALTH_STALE_AFTER_S", "180"))  # 3 min during live

    live_session = session == "MARKET_OPEN"

    def _age_seconds(ts):
        if not ts:
            return None
        try:
            d = _dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=_dt.timezone.utc)
            return (now - d.astimezone(_dt.timezone.utc)).total_seconds()
        except (TypeError, ValueError):
            return None

    age = _age_seconds(updated_at)

    # Session truth must be evaluated before scanner state. An intentionally idle
    # weekend/overnight scanner is not a degraded production process.
    if not live_session:
        if updated_at is not None and last_scan_duration is not None:
            return {"state": "CLOSED",
                    "detail": "Market closed — showing last session's completed scan.",
                    "data_fresh": False,
                    "scanner_expected": False,
                    "scanner_state": "SCHEDULED_IDLE"}
        return {"state": "CLOSED",
                "detail": "Market closed — scanner intentionally idle.",
                "data_fresh": False,
                "scanner_expected": False,
                "scanner_state": "SCHEDULED_IDLE"}

    if not scanner_started:
        return {"state": "DEGRADED",
                "detail": "Scanner expected during the live session but not started.",
                "data_fresh": False,
                "scanner_expected": True,
                "scanner_state": "NOT_STARTED"}

    # No completed scan yet (updated_at null / no duration) → warming, not stale.
    if updated_at is None or last_scan_duration is None:
        if not live_session:
            return {"state": "CLOSED",
                    "detail": "Market closed — awaiting next session; no live scan expected.",
                    "data_fresh": False}
        return {"state": "WARMING",
                "detail": "Scanner started; first scan cycle not yet complete.",
                "data_fresh": False,
                "scanner_expected": True,
                "scanner_state": "WARMING"}

    # We have a completed scan. Fresh or stale?
    fresh = age is not None and age <= STALE_AFTER_S
    if not live_session:
        # Closed market: last scan is a snapshot from the prior session — CLOSED,
        # not STALE (staleness only matters when we expect live updates).
        return {"state": "CLOSED",
                "detail": "Market closed — showing last session's completed scan.",
                "data_fresh": False}
    if fresh:
        return {"state": "HEALTHY",
                "detail": f"Live scan fresh ({int(age)}s ago).",
                "data_fresh": True,
                "scanner_expected": True,
                "scanner_state": "RUNNING"}
    if scan_in_progress:
        return {"state": "WARMING",
                "detail": "Live scan in progress; refreshing data.",
                "data_fresh": False,
                "scanner_expected": True,
                "scanner_state": "SCANNING"}
    completion = dict(scan_completion_runtime or {})
    if scanner_heartbeat_fresh:
        lock_skips = int(completion.get("scan_lock_skips") or 0)
        last_result = completion.get("last_result")
        detail = (
            f"Scanner heartbeat is fresh, but the last full scan completed "
            f"{int(age) if age is not None else 'unknown'}s ago (> {int(STALE_AFTER_S)}s)."
        )
        if last_result == "LOCK_BUSY" or lock_skips:
            detail += f" Scan scheduler lock contention observed ({lock_skips} skip(s))."
        else:
            detail += " Background activity does not substitute for a completed full scan."
        return {"state": "STALE", "detail": detail, "data_fresh": False,
                "scanner_expected": True, "scanner_state": "FULL_SCAN_STALLED"}
    return {"state": "STALE",
            "detail": f"Last scan {int(age) if age is not None else 'unknown'}s ago (> {int(STALE_AFTER_S)}s) — data may be stale.",
            "data_fresh": False,
            "scanner_expected": True,
            "scanner_state": "STALE"}


@app.route("/api/overnight_briefing")
def api_overnight_briefing():
    """Assemble market-closed 'planning mode' intelligence into one payload.

    Tier 1, item 5 backend: gives the dashboard something meaningful to show while
    the market is closed instead of a perpetual 'LOADING'. Read-only; assembles
    already-computed pieces (health state, session + next RTH, overnight game plan,
    upcoming events, range projection). Never 500s.
    """
    try:
        with STATE_LOCK:
            s_session = session_status()
            s_updated = SCANNER_STATE.get("updated_at") or STATE.get("updated_at")
            s_dur     = SCANNER_STATE.get("last_scan_duration_seconds") or STATE.get("last_scan_duration_seconds")
            s_inprog  = SCANNER_STATE.get("scan_in_progress") or STATE.get("scan_in_progress")
            last_result = dict(STATE.get("last_result") or {})
        hstate = _resolve_health_state(
            session=s_session, scan_in_progress=bool(s_inprog),
            updated_at=s_updated, last_scan_duration=s_dur, scanner_started=SCANNER_STARTED,
        )

        briefing = {
            "ok": True,
            "session": s_session,
            "is_tradeable": s_session == "MARKET_OPEN",
            "health_state": hstate["state"],
            "health_detail": hstate["detail"],
            "next_rth_open": _next_rth_open(),
            "as_of": s_updated,
        }

        # Overnight game plan (ES structure vs prior close) — already on the bus.
        ogp = last_result.get("overnight_game_plan")
        if ogp:
            briefing["overnight_game_plan"] = ogp

        # Upcoming events (self-contained; works regardless of market state).
        if EVENT_INTEL_AVAILABLE and build_event_intelligence is not None:
            try:
                briefing["events"] = build_event_intelligence()
            except Exception:
                pass

        # Range projection (pre-RTH estimate) if present on the bus.
        ri = last_result.get("range_intelligence")
        if ri:
            briefing["range_intelligence"] = ri

        # A single plain-English headline for the planning-mode hero.
        briefing["headline"] = _briefing_headline(s_session, hstate, briefing.get("events"))
        return jsonify(briefing)
    except Exception as e:
        return jsonify({"ok": False, "error": f"overnight_briefing recovered: {e}",
                        "session": "UNKNOWN", "health_state": "DEGRADED"})


def _briefing_headline(session, hstate, events) -> str:
    if session == "MARKET_OPEN":
        return "Market open — live intelligence active."
    nxt = _next_rth_open()
    base = ("Overnight session — monitoring ES structure vs Friday's levels."
            if session == "OVERNIGHT" else
            "Markets closed — planning mode.")
    ev = (events or {}).get("headline_event") if events else None
    if ev:
        base += f" Next catalyst: {ev.get('label')} ({ev.get('date')})."
    base += f" Next RTH open: {nxt}."
    return base


def _iso_age_seconds(timestamp, now=None):
    """Return non-negative age for an ISO timestamp, or None when unavailable."""
    if not timestamp:
        return None
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        parsed = dt.datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return max(0.0, round((now - parsed.astimezone(dt.timezone.utc)).total_seconds(), 3))
    except (TypeError, ValueError):
        return None


def _source_observability(raw_sources, generated_at):
    """Normalize source availability without inventing latency or freshness.

    Existing deployments often expose booleans only. Richer source records may
    additionally provide latency_ms, last_success_at, quote_age_seconds, and error.
    Missing measurements remain null rather than being represented as healthy zeros.
    """
    result = {}
    for name, raw in (raw_sources or {}).items():
        if isinstance(raw, dict):
            available = bool(raw.get("available", raw.get("ok", raw.get("connected", False))))
            last_success = raw.get("last_success_at") or raw.get("updated_at")
            result[name] = {
                "available": available,
                "state": "AVAILABLE" if available else "UNAVAILABLE",
                "latency_ms": raw.get("latency_ms"),
                "last_success_at": last_success,
                "last_success_age_seconds": _iso_age_seconds(last_success),
                "quote_age_seconds": raw.get("quote_age_seconds"),
                "error": raw.get("error"),
                "observed_at": generated_at,
            }
        else:
            available = bool(raw)
            result[name] = {
                "available": available,
                "state": "AVAILABLE" if available else "UNAVAILABLE",
                "latency_ms": None,
                "last_success_at": None,
                "last_success_age_seconds": None,
                "quote_age_seconds": None,
                "error": None,
                "observed_at": generated_at,
            }
    return result


def _deployment_metadata():
    """Return one authoritative release identity, recovering safely if unavailable."""
    if get_release_metadata is not None:
        try:
            meta = get_release_metadata()
            return {
                "apex_version": meta.get("apex_version", meta.get("version", VERSION)),
                "application_version": meta.get("application_version", VERSION),
                "semantic_version": meta.get("version"),
                "build_name": meta.get("build_name"),
                "version_source": meta.get("version_source"),
                "legacy_application_version": meta.get("legacy_application_version"),
                "legacy_semantic_version": meta.get("legacy_semantic_version"),
                "legacy_build": meta.get("legacy_build"),
                "build": meta.get("build"),
                "git_sha": meta.get("commit"),
                "git_sha_known": meta.get("commit_known", False),
                "environment": meta.get("environment"),
                "deployed_at": meta.get("deployed_at"),
                "database_version": meta.get("database_version"),
                "migration_status": meta.get("migration_status"),
            }
        except Exception:
            pass
    return {
        "apex_version": VERSION,
        "application_version": VERSION,
        "semantic_version": VERSION,
        "build_name": "Runtime Status Truth & Release Authority Repair",
        "version_source": "config/apex_release_manifest.json",
        "build": None,
        "git_sha": None,
        "git_sha_known": False,
        "environment": os.getenv("APEX_ENVIRONMENT") or os.getenv("RENDER_SERVICE_NAME") or "unknown",
        "deployed_at": os.getenv("APEX_DEPLOYED_AT") or os.getenv("RENDER_DEPLOY_CREATED_AT"),
        "database_version": None,
        "migration_status": "UNKNOWN",
    }


def _effective_scanner_runtime(generated_dt=None):
    """Resolve scanner truth across the web/scanner process boundary."""
    hb = read_scanner_heartbeat() or {}
    return resolve_scanner_runtime(
        local_started=bool(SCANNER_STARTED),
        local_thread_alive=bool(STATE.get("scanner_thread_alive", SCANNER_STARTED)),
        heartbeat=hb,
        stale_after_seconds=float(os.getenv("APEX_SCANNER_HEARTBEAT_STALE_SECONDS", "45")),
    )

def _read_scanner_coverage_status():
    try:
        from engine.scanner_coverage_authority import read_coverage
        return read_coverage()
    except Exception as exc:
        return {"available": False, "reason": type(exc).__name__}


@app.route("/health")
def health():
    try:
        _health_memory_start = health_memory_attribution.begin()
    except Exception:
        _health_memory_start = None
    generated_dt = dt.datetime.now(dt.timezone.utc)
    generated_at = generated_dt.isoformat()
    _scanner_runtime = _effective_scanner_runtime(generated_dt)
    _coverage = _read_scanner_coverage_status()
    # The journal proves a completed scan, not a living thread. It may supply
    # completion freshness when a separate scanner's heartbeat has gone stale.
    _journal_last = _coverage.get("last_completed_event") or {}
    _journal_completed = _coverage.get("available") and _journal_last.get("event") == "COMPLETED"
    _journal_age = _iso_age_seconds(_journal_last.get("at"), generated_dt) if _journal_completed else None
    _journal_recent = (_journal_age is not None and 0 <= _journal_age <=
                       float(os.getenv("HEALTH_STALE_AFTER_S", "180")))
    _process_completion = dict(_scanner_runtime.get("process_scan_completion") or {})
    _process_authoritative = _scanner_runtime.get("authority") == "SCANNER_PROCESS" and bool(_scanner_runtime.get("heartbeat_fresh"))
    with STATE_LOCK:
        _local_scan_at = SCANNER_STATE.get("updated_at") or STATE.get("updated_at")
        _local_duration = SCANNER_STATE.get("last_scan_duration_seconds") or STATE.get("last_scan_duration_seconds")
        _process_at = _scanner_runtime.get("process_last_scan_at") if _process_authoritative else None
        _journal_at = _journal_last.get("at") if _journal_completed else None
        _candidate_times = [(_process_at, _scanner_runtime.get("process_last_scan_duration_seconds")),
                            (_journal_at, _journal_last.get("duration_seconds")),
                            (_local_scan_at, _local_duration)]
        _candidate_times = [(ts, dur) for ts, dur in _candidate_times if _iso_age_seconds(ts, generated_dt) is not None]
        scan_updated_at, s_duration = (min(_candidate_times, key=lambda x: _iso_age_seconds(x[0], generated_dt))
                                       if _candidate_times else (None, None))
        s_sources = SCANNER_STATE.get("data_sources") or STATE.get("data_sources") or {}
        s_session = session_status()
        _local_inprog = bool(SCANNER_STATE.get("scan_in_progress") or STATE.get("scan_in_progress"))
        _local_scan_started_at = SCANNER_STATE.get("scan_started_at") or STATE.get("scan_started_at")
        s_inprog = bool(_scanner_runtime.get("process_scan_in_progress")) if _process_authoritative else _local_inprog
        scan_started_at = _scanner_runtime.get("process_scan_started_at") if _process_authoritative else _local_scan_started_at
        scanner_heartbeat_at = SCANNER_STATE.get("scanner_heartbeat_at") or STATE.get("scanner_heartbeat_at") or _scanner_runtime.get("process_heartbeat_at")
        scanner_thread_alive = bool(_scanner_runtime.get("effective_thread_alive"))
        last_error = STATE.get("last_error")
        _mode = system_mode(s_session)
        _hstate = _resolve_health_state(
            session=s_session, scan_in_progress=s_inprog,
            updated_at=scan_updated_at, last_scan_duration=s_duration,
            scanner_started=bool(_scanner_runtime.get("effective_started") or _journal_recent),
            scanner_heartbeat_fresh=bool(_scanner_runtime.get("heartbeat_fresh")),
            scan_completion_runtime=_process_completion,
        )

    scan_age = _iso_age_seconds(scan_updated_at, generated_dt)
    heartbeat_age = _iso_age_seconds(scanner_heartbeat_at, generated_dt)
    effective_updated_at = scan_updated_at or generated_at
    updated_at_basis = "last_completed_scan" if scan_updated_at else "status_generated_at"

    _health_payload = {
        "ok": True,
        "apex_version": VERSION,
        "version": VERSION,
        "mode": VERSION,
        "deployment": _deployment_metadata(),
        "system_mode": _mode["mode"],
        "system_mode_detail": _mode,
        "session": s_session,
        "health_state": _hstate["state"],
        "health_detail": _hstate["detail"],
        "data_fresh": _hstate["data_fresh"],
        "scanner_expected": _hstate.get("scanner_expected", s_session == "MARKET_OPEN"),
        "scanner_state": _hstate.get("scanner_state", "UNKNOWN"),
        # Back-compatible field, now guaranteed non-null. The basis says whether
        # it represents a completed scan or this status evaluation.
        "updated_at": effective_updated_at,
        "updated_at_basis": updated_at_basis,
        "status_generated_at": generated_at,
        "health_age_seconds": scan_age if scan_age is not None else 0.0,
        "process_started_at": APP_PROCESS_STARTED_AT,
        "process_uptime_seconds": _iso_age_seconds(APP_PROCESS_STARTED_AT, generated_dt),
        "scanner_started": bool(_scanner_runtime.get("effective_started") or _journal_recent),
        "scanner_state_source": ("PERSISTED_COMPLETION_JOURNAL" if _journal_recent and not _process_authoritative else _scanner_runtime.get("source")),
        "scanner_state_authority": ("RECENT_COMPLETION_ONLY" if _journal_recent and not _process_authoritative else _scanner_runtime.get("authority")),
        "scanner_process_phase": _scanner_runtime.get("process_phase"),
        "scanner_process_pid": _scanner_runtime.get("process_pid"),
        "scan_completion_runtime": _process_completion if _process_authoritative else scanner_completion_runtime_status(),
        "scanner_coverage": _read_scanner_coverage_status(),
        "scanner_thread_alive": scanner_thread_alive,
        "scanner_heartbeat_at": scanner_heartbeat_at,
        "scanner_heartbeat_age_seconds": heartbeat_age,
        "scan_in_progress": s_inprog,
        "scan_started_at": scan_started_at,
        "last_scan_at": scan_updated_at,
        "last_scan_age_seconds": scan_age,
        "last_scan_duration_seconds": s_duration,
        "last_error": last_error,
        # Keep the original simple map for old clients while adding honest,
        # measurement-aware source records for Mission Control.
        "sources": {k: bool(v.get("available", v.get("ok", False))) if isinstance(v, dict) else bool(v)
                    for k, v in s_sources.items()},
        "source_health": _source_observability(s_sources, generated_at),
        "storage": storage_status(),
        "memory_pressure": memory_pressure_status(),
        "scanner_process": (
            {"available": False, "state": "NOT_EXPECTED", "error": None,
             "detail": "Heartbeat is not required while the scanner is scheduled idle."}
            if not _hstate.get("scanner_expected", s_session == "MARKET_OPEN")
            else _scanner_runtime.get("heartbeat")
        ),
        "is_tradeable": s_session == "MARKET_OPEN",
    }
    try:
        _health_payload.update({
            "runtime_memory_investigation": runtime_memory_investigation(),
        })
    except Exception:
        _health_payload["runtime_memory_investigation"] = {"status": "DIAGNOSTIC_UNAVAILABLE"}
    try:
        _health_payload.update({
            "scanner_settlement_phase_memory_attribution": scanner_settlement_phase_memory_inspect(),
        })
    except Exception:
        _health_payload["scanner_settlement_phase_memory_attribution"] = {"status": "DIAGNOSTIC_UNAVAILABLE"}
    _phase_memory = _health_payload["scanner_settlement_phase_memory_attribution"]
    try:
        _health_payload["container_memory_limit_event_investigation"] = container_memory_limit_event_observe(
            phase_summary=_health_payload["scanner_settlement_phase_memory_attribution"])
    except Exception:
        _health_payload["container_memory_limit_event_investigation"] = {"status": "DIAGNOSTIC_UNAVAILABLE"}
    try:
        _health_payload.update({
            "health_response_memory_attribution": health_memory_attribution.prior_completed(),
        })
    except Exception:
        _health_payload["health_response_memory_attribution"] = {"status": "DIAGNOSTIC_UNAVAILABLE"}
    try:
        _health_payload["web_process_allocation_retention_audit"] = web_allocation_retention_observe()
    except Exception:
        _health_payload["web_process_allocation_retention_audit"] = {"status": "DIAGNOSTIC_UNAVAILABLE"}
    try:
        from engine.ios_volume_profile_singleflight import snapshot as _ios_vp_snapshot
        _health_payload["ios_volume_profile_singleflight"] = _ios_vp_snapshot()
    except Exception:
        _health_payload["ios_volume_profile_singleflight"] = {"status": "DIAGNOSTIC_UNAVAILABLE"}
    try:
        from engine.ios_bounded_provider_execution import snapshot as _ios_provider_snapshot
        _health_payload["ios_bounded_provider_execution"] = _ios_provider_snapshot()
    except Exception:
        _health_payload["ios_bounded_provider_execution"] = {"status": "DIAGNOSTIC_UNAVAILABLE"}
    _health_construction_end_ns = time.perf_counter_ns()
    try:
        _health_construction_end_rss = health_memory_attribution.rss_kib()
    except Exception:
        _health_construction_end_rss = None
    _health_response = jsonify(_health_payload)
    if _health_memory_start is not None:
        try:
            health_memory_attribution.completed(
                _health_memory_start, construction_end_ns=_health_construction_end_ns,
                construction_end_rss_kib=_health_construction_end_rss, response=_health_response)
        except Exception:
            pass
    return _health_response

# =============================================================================
# APEX 4.5 NEW API ROUTES
# =============================================================================



@app.route("/api/intelligence-mesh", methods=["POST"])
def api_intelligence_mesh():
    payload = request.get_json(silent=True) or {}
    snapshot = payload.get("snapshot") if isinstance(payload, dict) else {}
    calibration = payload.get("calibration") if isinstance(payload, dict) else {}
    return jsonify(build_intelligence_mesh(snapshot if isinstance(snapshot, dict) else {}, calibration=calibration if isinstance(calibration, dict) else {}))

@app.route("/command_center")
@app.route("/apex42")
@app.route("/apex43")
@app.route("/apex43.5")
def institutional_command_center():
    return render_template("institutional_command_center.html", version=VERSION, asset_version=STATIC_ASSET_VERSION)


@app.route("/apex_os")
def apex_os_dashboard():
    mode = system_mode()
    return render_template(
        "apex_os.html",
        version=VERSION,
        asset_version=STATIC_ASSET_VERSION,
        mode=mode,
    )


@app.route("/apex_os/all")
@app.route("/apex_dashboard")
def apex_all_components_dashboard():
    """APEX 69.2 — unified read-only workspace for all high-use dashboard components.

    The page composes existing read-only APIs in the browser. It does not create a
    second decision engine, does not trigger execution, and does not change source
    authority. Each component retains its canonical API owner.
    """
    return render_template(
        "apex_all_components.html",
        version=VERSION,
        asset_version=STATIC_ASSET_VERSION,
    )


# ── Institutional OS response cache ──────────────────────────────────────────
# Per-ticker cache to return stale data instantly when a refresh is in progress
# or when the last response was < CACHE_TTL seconds ago.
_IOS_CACHE: Dict[str, Any] = {}          # {ticker: {data, ts, in_progress}}
_IOS_CACHE_LOCK = threading.Lock()
_IOS_CACHE_TTL  = float(os.getenv("IOS_CACHE_TTL_SECONDS", "15"))
_FETCH_TIMEOUT  = float(os.getenv("IOS_FETCH_TIMEOUT_SECONDS", "3"))
# Browser requests never execute the expensive composition. They schedule one
# daemon refresh and immediately return the last good cache (or WARMING state).
_IOS_REFRESH_THREADS: set[str] = set()
_IOS_REFRESH_THREADS_LOCK = threading.Lock()


def _ios_cached(ticker: str) -> Optional[Dict[str, Any]]:
    with _IOS_CACHE_LOCK:
        entry = _IOS_CACHE.get(ticker)
    if not entry:
        return None
    age = time.monotonic() - entry["ts"]
    if age < _IOS_CACHE_TTL or entry.get("in_progress"):
        return entry.get("data")
    return None


def _ios_set_cache(ticker: str, data: Dict[str, Any]) -> None:
    with _IOS_CACHE_LOCK:
        _IOS_CACHE[ticker] = {"data": data, "ts": time.monotonic(), "in_progress": False}


def _ios_cache_snapshot(ticker: str) -> Tuple[Optional[Dict[str, Any]], float, bool]:
    """Return last cache regardless of TTL so the web route can always respond."""
    with _IOS_CACHE_LOCK:
        entry = _IOS_CACHE.get(ticker)
        if not entry:
            return None, float("inf"), False
        data = entry.get("data")
        age = max(0.0, time.monotonic() - float(entry.get("ts") or 0.0))
        return (dict(data) if isinstance(data, dict) else None,
                age,
                bool(entry.get("in_progress")))


def _ios_background_worker(ticker: str) -> None:
    try:
        compose_institutional_os_headless(ticker)
    except Exception as exc:
        print(f"[IOS] background compose failed for {ticker}: {exc}", flush=True)
    finally:
        with _IOS_REFRESH_THREADS_LOCK:
            _IOS_REFRESH_THREADS.discard(ticker)


def _schedule_ios_refresh(ticker: str) -> bool:
    """Start at most one isolated composer per ticker; never block an HTTP worker."""
    ticker = (ticker or ASSISTANT_TICKER).upper()
    with _IOS_REFRESH_THREADS_LOCK:
        if ticker in _IOS_REFRESH_THREADS:
            return False
        _IOS_REFRESH_THREADS.add(ticker)
    threading.Thread(
        target=_ios_background_worker,
        args=(ticker,),
        name=f"apex-ios-compose-{ticker}",
        daemon=True,
    ).start()
    return True


def _ios_mark_in_progress(ticker: str, flag: bool) -> None:
    with _IOS_CACHE_LOCK:
        if ticker not in _IOS_CACHE:
            _IOS_CACHE[ticker] = {"data": None, "ts": 0.0, "in_progress": flag}
        else:
            _IOS_CACHE[ticker]["in_progress"] = flag


# Max time a single compose may hold the single-flight slot before it is treated
# as stale and reclaimed. Guards against a leaked in-progress flag (e.g. an
# uncaught error path) freezing the endpoint permanently on 'refresh_in_progress'.
_IOS_MAX_INFLIGHT = 30.0


def _ios_try_begin(ticker: str) -> bool:
    """Atomically claim the single-flight compose slot for ``ticker``.

    Returns True if this caller should run the compose, or False if another
    compose is already in flight (the caller should return cached / warming-up
    data immediately instead of launching its own). This closes the cold-start
    hole where, with no cached result yet, every concurrent request fell through
    and started its own compose — the thundering herd that saturates the worker
    threads. A slot held longer than ``_IOS_MAX_INFLIGHT`` seconds is reclaimed,
    so a leaked flag self-heals rather than freezing the endpoint.
    """
    with _IOS_CACHE_LOCK:
        entry = _IOS_CACHE.get(ticker)
        now = time.monotonic()
        if entry and entry.get("in_progress"):
            started = entry.get("inflight_since", 0.0)
            if (now - started) < _IOS_MAX_INFLIGHT:
                return False
        if entry is None:
            _IOS_CACHE[ticker] = {"data": None, "ts": 0.0, "in_progress": True,
                                  "inflight_since": now}
        else:
            entry["in_progress"] = True
            entry["inflight_since"] = now
        return True


def _safe_result(future, label: str, default: Any, timeout: float = _FETCH_TIMEOUT) -> Tuple[Any, Optional[str]]:
    """Resolve a future with timeout; return (value, timed_out_label_or_None)."""
    try:
        return future.result(timeout=timeout), None
    except Exception as e:
        print(f"[IOS] {label} timed out / failed ({type(e).__name__}: {e})", flush=True)
        return default, label


@app.route("/api/institutional_os")
def api_institutional_os():
    """
    Master endpoint for the APEX Institutional OS dashboard.
    Improvements (v7.0.1):
      - Per-ticker response cache with configurable TTL
      - Returns stale data immediately when a refresh is in-progress
      - Per-component timeouts — partial data instead of full failure
      - Response timing metadata: response_ms, partial, stale, timed_out_components
    """
    t_start = time.monotonic()
    composed_at_epoch = time.time()  # age of this result, for the entry freshness check
    ticker = request.args.get("ticker", ASSISTANT_TICKER).upper()
    include_heatmap = request.args.get("heatmap", "0") == "1"   # default OFF — loaded lazily
    force = request.args.get("force", "0") == "1"
    internal_compose = request.args.get("_compose", "0") == "1"

    # Public/browser requests are read-only. Heavy composition is executed by a
    # single daemon worker so a slow market-data provider cannot consume the only
    # Render gunicorn worker. The route always responds immediately.
    if not internal_compose:
        cached, age_seconds, in_progress = _ios_cache_snapshot(ticker)
        refresh_needed = cached is None or age_seconds >= _IOS_CACHE_TTL
        scheduled = _schedule_ios_refresh(ticker) if refresh_needed else False
        if cached is not None:
            payload = dict(cached)
            payload.update({
                "ok": True,
                "stale": age_seconds >= _IOS_CACHE_TTL,
                "cache_age_seconds": round(age_seconds, 1),
                "status": "refresh_in_progress" if (in_progress or scheduled) else "cached",
                "response_ms": round((time.monotonic() - t_start) * 1000, 1),
            })
            return jsonify(payload)
        return jsonify({
            "ok": True,
            "ticker": ticker,
            "stale": True,
            "status": "warming",
            "refresh_in_progress": True,
            "interpretation": "Institutional engines are composing in the background.",
            "response_ms": round((time.monotonic() - t_start) * 1000, 1),
        })

    # ── Internal background composition: at most one compose per ticker. ─────
    #    callers — including the cold-start case with no cache yet — return
    #    immediately instead of piling on and starving the worker threads. ─────
    if not force:
        if not _ios_try_begin(ticker):
            cached = _ios_cached(ticker)
            payload = dict(cached) if cached is not None else {
                "ok": True, "ticker": ticker,
                "interpretation": "Composing institutional OS — first result not ready yet.",
            }
            payload.update({"stale": True, "status": "refresh_in_progress",
                            "response_ms": round((time.monotonic() - t_start) * 1000, 1)})
            return jsonify(payload)
    else:
        _ios_mark_in_progress(ticker, True)

    if APEX_ENGINES_AVAILABLE and _build_institutional_decision is not None:
        try:
            with TRADE_ASSISTANT_LOCK:
                last_signal = TRADE_ASSISTANT_STATE.get("last_signal")
            session_ctx = market_session_context()
            timed_out: List[str] = []

            # Shared process-local pool: six active providers maximum, no queue.
            # Timed-out running calls retain their slots until actual completion,
            # so a repeated dashboard refresh cannot multiply background work.
            from engine.ios_bounded_provider_execution import fetch_many as _ios_fetch_many
            _provider_specs = (
                (f"flow_snapshot:{ticker}", quantdata_flow_snapshot, (ticker,), {}),
                ("spy_bars:SPY:260", get_daily_bars, ("SPY", 260), []),
                ("qqq_bars:QQQ:260", get_daily_bars, ("QQQ", 260), []),
                (f"daily_bars:{ticker}:260", get_daily_bars, (ticker, 260), []),
                (f"intraday_bars:{ticker}:5:3", get_live_intraday_bars, (ticker, 5, 3), []),
                ("vix_price", get_vix_price, (), None),
            )
            _provider_results, _provider_degraded, _provider_status = _ios_fetch_many(
                _provider_specs, timeout=_FETCH_TIMEOUT,
            )
            fetched = dict(zip(
                ("flow_snapshot", "spy_bars", "qqq_bars", "daily_bars", "intraday_bars", "vix_price"),
                (_provider_results[key] for key, _, _, _ in _provider_specs),
            ))
            for _key, _label in zip((spec[0] for spec in _provider_specs), fetched):
                if _key in _provider_degraded:
                    timed_out.append(_label)
                    print(f"[IOS] {_label} degraded: {_provider_status[_key]}", flush=True)
            del _provider_results  # no persistent provider payload cache

            flow_snapshot = fetched["flow_snapshot"]
            spy_bars = fetched["spy_bars"]
            qqq_bars = fetched["qqq_bars"]
            daily_bars = fetched["daily_bars"]
            intraday_bars = fetched["intraday_bars"]
            vix_price = fetched["vix_price"]

            # A timed-out Future cannot terminate the provider task. The
            # process-local single-flight pool holds its slot until that task
            # actually completes, preventing overlapping detached workers.
            from engine.ios_volume_profile_singleflight import fetch as _ios_vp_fetch
            volume_bundle, vp_status, vp_elapsed_ms = _ios_vp_fetch(
                _volume_profile_bundle, timeout=_FETCH_TIMEOUT,
                ticker=ticker, days=1, multiplier=5,
            )
            if vp_status != "COMPLETED":
                timed_out.append("volume_profile")
                print(f"[IOS] volume_profile {vp_status} "
                      f"duration_ms={vp_elapsed_ms} ticker={ticker}", flush=True)
            else:
                print(f"[IOS] volume_profile duration_ms={vp_elapsed_ms} "
                      f"timed_out=False ticker={ticker}", flush=True)

            # Read-only input diagnostic assembled from the already-completed
            # bounded fetch; no additional calls to the volume provider.
            from engine.volume_auction_input_investigation import analyze as _audit_vp_input
            _vp_input_investigation = _audit_vp_input(
                bundle=volume_bundle, timed_out=timed_out,
                duration_ms=vp_elapsed_ms, fetch_timeout_seconds=_FETCH_TIMEOUT)

            # Run nine-engine pipeline
            result = _build_institutional_decision(
                ticker=ticker,
                flow_snapshot=flow_snapshot,
                spy_bars=spy_bars,
                qqq_bars=qqq_bars,
                daily_bars=daily_bars,
                intraday_bars=intraday_bars,
                signal=last_signal,
                vix_price=vix_price,
                breadth_score=None,  # Optional; add get_breadth_score() call if desired
                overnight_bars=None,
                default_risk_points=ASSISTANT_DEFAULT_RISK_POINTS,
                target1_r_mult=ASSISTANT_TARGET1_R_MULT,
                target2_r_mult=ASSISTANT_TARGET2_R_MULT,
                strike_step_spx=ASSISTANT_STRIKE_STEP_SPX,
                strike_step_etf=ASSISTANT_STRIKE_STEP_ETF,
                signal_ttl_seconds=ASSISTANT_SIGNAL_VALID_SECONDS,
                session_is_tradeable=session_ctx.get("is_tradeable_session", False),
            )

            # APEX 69.10.18 — preserve the exact scanner-owned gamma observation
            # fetched as an input to this composition. The institutional builder
            # projects regime fields but historically dropped canonical transition
            # identity. This is propagation only; no newer/latest gamma lookup.
            if isinstance(flow_snapshot, dict) and isinstance(flow_snapshot.get("gamma_transition"), dict):
                result["gamma_transition"] = dict(flow_snapshot["gamma_transition"])

            # Attach heatmap and session context (not part of nine-engine core)
            if include_heatmap:
                try:
                    result["heatmap"] = build_institutional_heatmap()
                except Exception:
                    result["heatmap"] = None
            result["session"] = session_ctx
            result["market_status"] = session_ctx.get("market_status") or _build_market_status_panel(session_ctx.get("session_state", "CLOSED"))
            result["volume_profile"] = volume_bundle.get("profile")
            result["auction"] = volume_bundle.get("auction")
            # Make POC/VAH/VAL available to Ribbon/Story/Trade Coach without duplicating calculations.
            vp_levels = ((volume_bundle.get("profile") or {}).get("levels") or {})
            if isinstance(result.get("structure"), dict):
                result["structure"]["session_poc"] = result["structure"].get("session_poc") or vp_levels.get("poc")
                result["structure"]["session_vah"] = result["structure"].get("session_vah") or vp_levels.get("vah")
                result["structure"]["session_val"] = result["structure"].get("session_val") or vp_levels.get("val")
                result["structure"]["auction_state"] = (volume_bundle.get("auction") or {}).get("auction_state")
            if isinstance(result.get("ribbon"), dict):
                result["ribbon"]["poc"] = result["ribbon"].get("poc") or vp_levels.get("poc")
                result["ribbon"]["vah"] = vp_levels.get("vah")
                result["ribbon"]["val"] = vp_levels.get("val")
                result["ribbon"]["auction_state"] = (volume_bundle.get("auction") or {}).get("auction_state")
                result["ribbon"]["poc_migration"] = (volume_bundle.get("auction") or {}).get("poc_migration")
            result["engine_mode"] = "NINE_ENGINE_PIPELINE"
            result["version"] = VERSION

            # ── 6.5 engine output vars — declared here so they're always in
            # scope even if the engine blocks below don't execute (e.g. because
            # AUCTION_INTEL_AVAILABLE is False). Story Engine 3.1 references
            # auction_intel before the auction block runs.
            auction_intel:        Dict[str, Any] = {}
            dealer_pos:           Dict[str, Any] = {}
            flow_intel_2:         Dict[str, Any] = {}
            options_chain_intel:  Dict[str, Any] = {}
            vol_intel:            Dict[str, Any] = {}
            rotation_intel:       Dict[str, Any] = {}

            # APEX 5.1 dashboard compatibility contract. The engine returns the
            # institutional OS fields directly; this normalizes them into the
            # older dashboard sections without discarding the new ribbon/ICI fields.
            flow_intel = result.get("flow_intelligence", {}) or {}
            gamma = result.get("gamma_regime", {}) or {}
            structure = result.get("structure", {}) or {}
            risk = result.get("risk", {}) or {}
            if (risk.get("price") is None or risk.get("error") == "No price available") and safe_float(flow_snapshot.get("stock_price"), 0) > 0:
                risk["price"] = flow_snapshot.get("stock_price")
                risk["error"] = None
                if risk.get("contract_hint") == "Waiting for price data":
                    risk["contract_hint"] = "Waiting for directional consensus"
                result["risk"] = risk
            consensus = result.get("consensus", {}) or {}
            ribbon = result.get("ribbon", {}) or {}
            ici = result.get("ici", {}) or {}

            # ── ICI carry-forward: if current ICI is 0 and we have a recent
            # valid value in SCANNER_STATE, carry it forward so the dashboard
            # doesn't show 0 during the first few minutes of the session
            # (volume profile still building, engines not yet warmed up).
            _cur_ici = safe_float(ici.get("ici"), 0.0)
            if _cur_ici <= 0:
                with STATE_LOCK:
                    _last_valid_ici = SCANNER_STATE.get("last_valid_ici") or {}
                if _last_valid_ici and safe_float(_last_valid_ici.get("ici"), 0.0) > 0:
                    ici = dict(_last_valid_ici)
                    ici["stale"] = True
                    ici["stale_note"] = "Carried from last valid scan — engines warming up."
                    result["ici"] = ici
            else:
                # Save this as the last valid ICI
                with STATE_LOCK:
                    SCANNER_STATE["last_valid_ici"] = dict(ici)

            result.setdefault("flow", {
                "ticker": ticker,
                "bias": "CALL" if consensus.get("consensus_direction") == "BULLISH" else "PUT" if consensus.get("consensus_direction") == "BEARISH" else "NEUTRAL",
                "decision_color": "GREEN" if result.get("decision_state") in ("READY", "ENTER_CALL", "ENTER_PUT") else "YELLOW" if str(result.get("decision_state", "")).startswith("WATCH") else "RED",
                "flow_score": flow_intel.get("flow_score"),
                "order_flow_score": flow_intel.get("order_flow_score"),
                "net_premium": ribbon.get("net_flow") or safe_float(flow_snapshot.get("net_premium")),
                "call_premium": ribbon.get("call_flow") or safe_float(flow_snapshot.get("call_premium")),
                "put_premium": ribbon.get("put_flow") or safe_float(flow_snapshot.get("put_premium")),
                "sweep_count": flow_intel.get("sweep_count"),
                "flow_momentum": flow_intel.get("flow_momentum"),
                "gex_score": gamma.get("gex_score"),
                "gamma_regime": gamma.get("regime_label"),
                "call_wall": gamma.get("call_wall"),
                "put_wall": gamma.get("put_wall"),
                "zero_gamma": gamma.get("zero_gamma"),
                "stock_price": ribbon.get("spx_price") or structure.get("current_price"),
                "vwap": structure.get("vwap"),
                "poc": structure.get("session_poc"),
                "institutional_alignment": result.get("confidence"),
                "approved_side": risk.get("approved_side"),
                "notes": flow_intel.get("notes", [])[:6],
            })
            result["decision"] = {
                **(result.get("decision") or {}),
                "state": result.get("decision_state"),
                "priority": ici.get("ici_color"),
                "message": result.get("executive_summary"),
                "action": consensus.get("action"),
                "approved_side": risk.get("approved_side"),
                "institutional_alignment": result.get("confidence"),
                "confidence": result.get("confidence"),
                "grade": result.get("grade"),
                "readiness": result.get("readiness"),
                "fresh_signal": (result.get("execution") or {}).get("signal_fresh"),
                "signal_seconds_remaining": (result.get("execution") or {}).get("signal_seconds_remaining"),
                "signal_ttl_seconds": ASSISTANT_SIGNAL_VALID_SECONDS,
                "checklist": [
                    {"label": "ICI >= 70", "ok": safe_float(result.get("confidence"), 0) >= 70},
                    {"label": "Consensus directional", "ok": consensus.get("consensus_direction") in ("BULLISH", "BEARISH")},
                    {"label": "Fresh Pine confirmation", "ok": (result.get("execution") or {}).get("signal_matches_flow") is True},
                    {"label": "No A+ divergence block", "ok": flow_intel.get("divergence_type") != "A_PLUS"},
                ],
                "trade_plan": {
                    "recommended_contract": risk.get("contract_hint"),
                    "entry_zone": risk.get("entry_zone"),
                    "stop_price": risk.get("stop"),
                    "target_1": risk.get("target1"),
                    "target_2": risk.get("target2"),
                    "rr_to_t1": risk.get("rr_to_t1"),
                    "execution_summary": consensus.get("action"),
                },
            }

            # ── APEX 6.3.2 — Flow tape summary ──
            tape_summary: Dict[str, Any] = {}
            if FLOW_TAPE_AVAILABLE and build_flow_tape is not None and QUANTDATA_API_KEY and ORDER_FLOW_ENABLED:
                try:
                    _tape_tickers = ["SPY", "QQQ", "SPX"]
                    _tape_rows = _fetch_flow_tape_rows(_tape_tickers, size_per_ticker=30)
                    _tape_result = build_flow_tape(_tape_rows, _tape_tickers, min_premium=250_000)
                    tape_summary = _tape_result.get("summary") or {}
                    result["flow_tape_summary"] = tape_summary
                    result["flow_tape_rows_preview"] = (_tape_result.get("rows") or [])[:5]
                except Exception as _flow_tape_err:
                    _observe_degradation("flow_tape", "build_flow_tape", _flow_tape_err,
                                         fallback="EMPTY_TAPE_SUMMARY", suppressed=False)

            # ── APEX 6.4.1 — Canonical Market State ──
            canonical_ms: Dict[str, Any] = {}
            if CANONICAL_MARKET_STATE_AVAILABLE and build_canonical_market_state is not None:
                try:
                    canonical_ms = build_canonical_market_state(
                        flow_snapshot=flow_snapshot,
                        volume_bundle=volume_bundle,
                        result=result,
                        tape_summary=tape_summary,
                        session_ctx=session_ctx,
                    )
                    result["market_state"] = canonical_ms
                except Exception as _cms_err:
                    _observe_degradation("canonical_market_state", "build", _cms_err,
                                         fallback="EMPTY_CANONICAL_MARKET_STATE", suppressed=True)
                    print(f"Canonical market state error (non-fatal): {_cms_err}", flush=True)

            # ── APEX 6.3.4 / 6.4.1 — Story Engine 3.1 ──
            _session_state_for_story = session_ctx.get("session_state", "MARKET_OPEN")
            if STORY_COACH_V3_AVAILABLE and build_story_v3 is not None:
                try:
                    story_v3 = build_story_v3(
                        ticker=ticker,
                        market_regime=result.get("market_regime") or {},
                        gamma_regime=result.get("gamma_regime") or {},
                        flow=result.get("flow_intelligence") or {},
                        structure=result.get("structure") or {},
                        trend=result.get("trend") or {},
                        execution=result.get("execution") or {},
                        consensus=result.get("consensus") or {},
                        risk=result.get("risk") or {},
                        auction=volume_bundle.get("auction"),
                        volume_profile=volume_bundle.get("profile"),
                        flow_tape_summary=tape_summary,
                        session_state=_session_state_for_story,
                        market_state=canonical_ms or None,
                        auction_intel=auction_intel if isinstance(auction_intel, dict) else None,
                        institutional_intelligence=result.get("institutional_intelligence") if isinstance(result.get("institutional_intelligence"), dict) else None,
                    )
                    result["story"] = story_v3
                    result["executive_summary"] = story_v3.get("executive_summary", result.get("executive_summary", ""))
                except Exception as _sv3_err:
                    print(f"Story v3 error (using v2 fallback): {_sv3_err}", flush=True)

            # ── APEX 6.3.5 / 6.4.1 — Trade Coach 3.1 ──
            if STORY_COACH_V3_AVAILABLE and build_trade_coach_v3 is not None:
                try:
                    from engine.trade_coach import build_trade_coach_v3 as _btcv3
                    coach_v3 = _btcv3(
                        decision_state=result.get("decision_state", "NO_TRADE"),
                        consensus=result.get("consensus") or {},
                        execution=result.get("execution") or {},
                        risk=result.get("risk") or {},
                        gamma_regime=result.get("gamma_regime") or {},
                        flow=result.get("flow_intelligence") or {},
                        structure=result.get("structure") or {},
                        ici=result.get("ici") or {},
                        auction=volume_bundle.get("auction"),
                        volume_profile=volume_bundle.get("profile"),
                        flow_tape_summary=tape_summary,
                        market_state=canonical_ms or None,
                    )
                    result["trade_coach"] = coach_v3
                except Exception as _cv3_err:
                    print(f"Trade coach v3 error (using v2 fallback): {_cv3_err}", flush=True)

            # ── APEX 6.4.1 — Enriched replay frame ──
            try:
                story_snap = result.get("story") or {}
                coach_snap = result.get("trade_coach") or {}
                _replay_snap = {
                    # Decision
                    "decision_state":    result.get("decision_state"),
                    "ici":               result.get("confidence"),
                    "grade":             result.get("grade"),
                    "approved_side":     (result.get("risk") or {}).get("approved_side"),
                    # Price / structure
                    "stock_price":       canonical_ms.get("price") or (result.get("flow") or {}).get("stock_price"),
                    "vwap":              canonical_ms.get("vwap"),
                    "poc":               canonical_ms.get("poc"),
                    "vah":               canonical_ms.get("vah"),
                    "val":               canonical_ms.get("val"),
                    "poc_migration":     canonical_ms.get("poc_migration"),
                    "price_vs_poc":      canonical_ms.get("price_vs_poc"),
                    "price_vs_va":       canonical_ms.get("price_vs_va"),
                    "poc_vwap_confluent":canonical_ms.get("poc_vwap_confluent"),
                    # Auction
                    "auction_state":     canonical_ms.get("auction_state"),
                    # Gamma
                    "gamma_regime":      canonical_ms.get("gamma_regime"),
                    "call_wall":         canonical_ms.get("call_wall"),
                    "put_wall":          canonical_ms.get("put_wall"),
                    "flip_risk":         canonical_ms.get("flip_risk"),
                    # Flow / tape
                    "flow_bias":         canonical_ms.get("flow_bias"),
                    "tape_bias":         canonical_ms.get("tape_bias"),
                    "tape_sweeps":       canonical_ms.get("tape_sweeps"),
                    # Pine
                    "pine_state":        canonical_ms.get("pine_state"),
                    "signal_secs":       canonical_ms.get("signal_secs"),
                    # Story snapshot (the key addition for replay quality)
                    "executive_summary": story_snap.get("executive_summary", ""),
                    "coach_action":      coach_snap.get("action", ""),
                    "coach_entry":       coach_snap.get("entry_zone"),
                    "coach_stop":        coach_snap.get("stop"),
                    "coach_t1":          coach_snap.get("target1"),
                    "coach_t2":          coach_snap.get("target2"),
                    "recommendation":    result.get("recommendation"),
                }
                _record_replay_frame(ticker, _replay_snap)
            except Exception:
                pass

            # ── APEX Auction Intelligence ──
            if AUCTION_INTEL_AVAILABLE and build_auction_intelligence is not None:
                try:
                    _vp_cur  = volume_bundle.get("profile") or {}
                    _vp_pri  = volume_bundle.get("prior_profile") or {}
                    _vp_lvls = (_vp_cur.get("levels") or {})
                    _au_obj  = volume_bundle.get("auction") or {}
                    _fl_obj  = result.get("flow_intelligence") or {}
                    _gm_obj  = result.get("gamma_regime") or {}
                    _cur_price = canonical_ms.get("price") or _sf((flow_snapshot or {}).get("stock_price"))
                    _minutes_o = canonical_ms.get("minutes_open", 0) or 0

                    # Track POC history in the STATE_STORE across calls
                    _poc_key = f"poc_history_{ticker}"
                    with STATE_LOCK:
                        _poc_hist = SCANNER_STATE.get(_poc_key) or []
                    _cur_poc = _sf(_vp_lvls.get("poc"))
                    _prior_poc_ai = _sf((_vp_pri.get("levels") or {}).get("poc"))
                    _earlier_poc  = _poc_hist[-1] if len(_poc_hist) >= 1 else None
                    if _cur_poc > 0:
                        with STATE_LOCK:
                            _poc_hist.append(_cur_poc)
                            SCANNER_STATE[_poc_key] = _poc_hist[-20:]  # keep last 20

                    auction_intel = build_auction_intelligence(
                        current_profile  = _vp_cur,
                        prior_profile    = _vp_pri,
                        latest_profile   = volume_bundle.get("latest_profile"),
                        earlier_poc      = _earlier_poc,
                        current_price    = _cur_price or 0.0,
                        flow_bias        = _fl_obj.get("bias", "MIXED"),
                        flow_momentum    = _fl_obj.get("flow_momentum", "STABLE"),
                        sweep_count      = int(_sf(_fl_obj.get("sweep_count"))),
                        gamma_regime     = canonical_ms.get("gamma_regime", "MIXED"),
                        call_wall        = _sf(canonical_ms.get("call_wall")),
                        put_wall         = _sf(canonical_ms.get("put_wall")),
                        prev_day_poc     = _sf(_au_obj.get("previous_day_poc")),
                        prev_day_vah     = 0.0,
                        prev_day_val     = 0.0,
                        minutes_open     = _minutes_o,
                        bars_above_vah   = int(SCANNER_STATE.get("bars_above_vah", 0)),
                        bars_below_val   = int(SCANNER_STATE.get("bars_below_val", 0)),
                        bars_above_poc   = int(SCANNER_STATE.get("bars_above_poc", 0)),
                        bars_below_poc   = int(SCANNER_STATE.get("bars_below_poc", 0)),
                    )
                    result["auction_intelligence"] = auction_intel

                    # ── Update bar-level acceptance counters ──
                    # These persist across scan cycles to track acceptance duration
                    _vah = _sf(_vp_lvls.get("vah"))
                    _val = _sf(_vp_lvls.get("val"))
                    _poc = _sf(_vp_lvls.get("poc"))
                    _px  = _cur_price or 0.0
                    if _px > 0 and _vah > 0 and _val > 0:
                        _new_day = SCANNER_STATE.get("_bar_day") != now_et().strftime("%Y-%m-%d")
                        if _new_day:
                            SCANNER_STATE["bars_above_vah"] = 0
                            SCANNER_STATE["bars_below_val"] = 0
                            SCANNER_STATE["bars_above_poc"] = 0
                            SCANNER_STATE["bars_below_poc"] = 0
                            SCANNER_STATE["_bar_day"] = now_et().strftime("%Y-%m-%d")
                        if _px > _vah:
                            SCANNER_STATE["bars_above_vah"] = SCANNER_STATE.get("bars_above_vah", 0) + 1
                            SCANNER_STATE["bars_below_val"] = 0
                        elif _px < _val:
                            SCANNER_STATE["bars_below_val"] = SCANNER_STATE.get("bars_below_val", 0) + 1
                            SCANNER_STATE["bars_above_vah"] = 0
                        else:
                            SCANNER_STATE["bars_above_vah"] = 0
                            SCANNER_STATE["bars_below_val"] = 0
                        if _poc > 0:
                            if _px > _poc:
                                SCANNER_STATE["bars_above_poc"] = SCANNER_STATE.get("bars_above_poc", 0) + 1
                                SCANNER_STATE["bars_below_poc"] = 0
                            else:
                                SCANNER_STATE["bars_below_poc"] = SCANNER_STATE.get("bars_below_poc", 0) + 1
                                SCANNER_STATE["bars_above_poc"] = 0
                except Exception as _ai_err2:
                    print(f"Auction intelligence error (non-fatal): {_ai_err2}", flush=True)

            # ── APEX 6.5 Dealer Positioning Engine ──
            dealer_pos: Dict[str, Any] = {}
            if DEALER_POSITIONING_AVAILABLE and build_dealer_positioning is not None:
                try:
                    dealer_pos = build_dealer_positioning(
                        gamma_regime  = result.get("gamma_regime") or {},
                        flow_snapshot = flow_snapshot,
                        auction_state = auction_intel.get("auction_state") or {},
                        market_state  = canonical_ms or {},
                        dte           = 0.0,
                        vix           = _sf(canonical_ms.get("vix") or vix_price or 0.0),
                    )
                    result["dealer_positioning"] = dealer_pos
                except Exception as _dp2:
                    print(f"Dealer positioning error (non-fatal): {_dp2}", flush=True)

            # ── APEX 6.5 Flow Intelligence 2.0 ──
            flow_intel_2: Dict[str, Any] = {}
            if FLOW_INTEL_2_AVAILABLE and build_flow_intelligence_2 is not None:
                try:
                    _fi2_rows = (result.get("flow_tape") or {}).get("rows") or []
                    _fi2_sum  = (result.get("flow_tape") or {}).get("summary") or {}
                    flow_intel_2 = build_flow_intelligence_2(
                        flow_snapshot = flow_snapshot,
                        tape_rows     = _fi2_rows,
                        tape_summary  = _fi2_sum,
                        dealer_delta  = dealer_pos.get("delta"),
                        dealer_gamma  = dealer_pos.get("gamma"),
                    )
                    result["flow_intelligence_2"] = flow_intel_2
                except Exception as _fi2_2:
                    print(f"Flow Intelligence 2.0 error (non-fatal): {_fi2_2}", flush=True)

            _session_state_now = session_ctx.get("session_state", "MARKET_OPEN")

            # ── APEX 6.5 Institutional Playbook ──
            if PLAYBOOK_AVAILABLE and build_institutional_playbook is not None:
                try:
                    _pb_auction = auction_intel if isinstance(auction_intel, dict) else {}
                    _pb_flow2   = flow_intel_2  if isinstance(flow_intel_2,  dict) else {}
                    playbook = build_institutional_playbook(
                        dealer_positioning = dealer_pos if isinstance(dealer_pos, dict) else {},
                        auction_intel      = _pb_auction,
                        flow_intel_2       = _pb_flow2,
                        market_state       = canonical_ms or {},
                        overnight_plan     = result.get("overnight_game_plan") if _session_state_now in ("OVERNIGHT","PREMARKET") else None,
                        session_state      = _session_state_now,
                    )
                    result["playbook"] = playbook
                except Exception as _pb2:
                    print(f"Playbook error (non-fatal): {_pb2}", flush=True)

            # ── APEX 7.0 Market Drivers Engine ──
            market_drivers_intel: Dict[str, Any] = {}
            if MARKET_DRIVERS_AVAILABLE and build_market_drivers is not None:
                try:
                    # Build snapshot dict from heat_map scores
                    _heat_items  = (result.get("heat_map") or {}).get("items") or []
                    _hm_scores   = {str(it.get("ticker","")):_sf(it.get("score"),50.0) for it in _heat_items}
                    _flow_biases = {str(it.get("ticker","")):"BULLISH" if _sf(it.get("score"),50.0)>=70 else "BEARISH" if _sf(it.get("score"),50.0)<=35 else "MIXED" for it in _heat_items}
                    # Polygon daily bars snapshot for change_pct
                    _md_snap: Dict[str, Any] = {}
                    if POLYGON_API_KEY:
                        try:
                            from engine.market_drivers import SPX_CONSTITUENTS
                            _md_tickers = [c["ticker"].replace(".", "/") for c in SPX_CONSTITUENTS]
                            _md_url = f"https://api.polygon.io/v2/snapshot/locale/us/markets/stocks/tickers"
                            _md_data = safe_get_json(_md_url, params={"tickers": ",".join(_md_tickers)}, timeout=12)
                            if _md_data and "tickers" in _md_data:
                                for t in _md_data["tickers"]:
                                    tkr  = str(t.get("ticker","")).upper()
                                    chg  = _sf((t.get("todaysChangePerc") or t.get("day", {}).get("c", 0)))
                                    vol  = _sf(t.get("day", {}).get("v", 0))
                                    avol = _sf(t.get("prevDay", {}).get("v", 1) or 1)
                                    _md_snap[tkr] = {"change_pct": chg, "volume_relative": vol/avol if avol else 1.0}
                        except Exception as _md_snapshot_err:
                            _observe_degradation("market_drivers", "provider_snapshot", _md_snapshot_err,
                                                 fallback="EMPTY_PROVIDER_SNAPSHOT", suppressed=False)
                    market_drivers_intel = build_market_drivers(
                        snapshot_data   = _md_snap,
                        heat_map_scores = _hm_scores,
                        flow_biases     = _flow_biases,
                    )
                    result["market_drivers"] = market_drivers_intel
                except Exception as _md2:
                    print(f"Market drivers error (non-fatal): {_md2}", flush=True)

            # ── APEX 7.0 Strike Magnet Engine ──
            strike_magnets_intel: Dict[str, Any] = {}
            if STRIKE_MAGNET_AVAILABLE and build_strike_magnets is not None:
                try:
                    strike_magnets_intel = build_strike_magnets(
                        gamma_regime  = result.get("gamma_regime") or {},
                        market_state  = canonical_ms or {},
                        auction_intel = auction_intel if isinstance(auction_intel, dict) else None,
                        dte           = 0.0,
                        minutes_open  = int(_sf((canonical_ms or {}).get("minutes_open"))),
                    )
                    result["strike_magnets"] = strike_magnets_intel
                except Exception as _sm2:
                    print(f"Strike magnets error (non-fatal): {_sm2}", flush=True)

            # ── APEX 6.5 Options Chain Intelligence ──
            options_chain_intel: Dict[str, Any] = {}
            if OPTIONS_CHAIN_AVAILABLE and build_options_chain_intelligence is not None:
                try:
                    options_chain_intel = build_options_chain_intelligence(
                        gamma_regime  = result.get("gamma_regime") or {},
                        flow_snapshot = flow_snapshot,
                        market_state  = canonical_ms or {},
                    )
                    result["options_chain"] = options_chain_intel
                except Exception as _oc2:
                    print(f"Options chain error (non-fatal): {_oc2}", flush=True)

            # ── APEX 6.5 Volatility Intelligence ──
            vol_intel: Dict[str, Any] = {}
            if VOLATILITY_AVAILABLE and build_volatility_intelligence is not None:
                try:
                    _vix_cur  = _sf(canonical_ms.get("vix") or vix_price or 0.0)
                    vol_intel = build_volatility_intelligence(
                        vix                 = _vix_cur,
                        vix_prev            = 0.0,
                        gex_score           = _sf((result.get("gamma_regime") or {}).get("gex_score")),
                        dealer_gamma_regime = dealer_pos.get("gamma", {}).get("regime", "NEUTRAL_GAMMA"),
                        call_premium        = _sf(flow_snapshot.get("call_premium")),
                        put_premium         = _sf(flow_snapshot.get("put_premium")),
                        flow_momentum       = str((result.get("flow_intelligence") or {}).get("flow_momentum","STABLE")),
                        minutes_open        = int(_sf(canonical_ms.get("minutes_open"))),
                        session_state       = _session_state_now,
                    )
                    result["volatility"] = vol_intel
                except Exception as _vi2:
                    print(f"Volatility intelligence error (non-fatal): {_vi2}", flush=True)

            # ── APEX 6.5 Market Rotation ──
            rotation_intel: Dict[str, Any] = {}
            if ROTATION_AVAILABLE and build_rotation_intelligence is not None:
                try:
                    _heat = result.get("heat_map") or {}
                    rotation_intel = build_rotation_intelligence(
                        heat_map       = _heat,
                        flow_snapshot  = flow_snapshot,
                        market_state   = canonical_ms or {},
                        breadth_score  = canonical_ms.get("breadth_score"),
                        spx_flow_score = _sf((result.get("flow_intelligence") or {}).get("flow_score"), 50.0),
                    )
                    result["rotation"] = rotation_intel
                except Exception as _rot2:
                    print(f"Rotation intelligence error (non-fatal): {_rot2}", flush=True)

            # ── APEX 6.5 Institutional Intelligence (canonical master object) ──
            if INST_INTEL_AVAILABLE and build_institutional_intelligence is not None:
                try:
                    inst_intel = build_institutional_intelligence(
                        auction_intel      = auction_intel if isinstance(auction_intel, dict) else {},
                        market_state       = canonical_ms if isinstance(canonical_ms, dict) else {},
                        rotation           = rotation_intel if isinstance(rotation_intel, dict) else None,
                        volume_profile     = volume_bundle.get("profile"),
                        dealer_positioning = dealer_pos if isinstance(dealer_pos, dict) else {},
                        options_chain      = options_chain_intel if isinstance(options_chain_intel, dict) else None,
                        volatility         = vol_intel if isinstance(vol_intel, dict) else None,
                        strike_magnets     = strike_magnets_intel if isinstance(strike_magnets_intel, dict) else None,
                        flow_intel_2       = flow_intel_2 if isinstance(flow_intel_2, dict) else {},
                        market_drivers     = market_drivers_intel if isinstance(market_drivers_intel, dict) else None,
                        story              = result.get("story") if isinstance(result.get("story"), dict) else None,
                        trade_coach        = result.get("trade_coach") if isinstance(result.get("trade_coach"), dict) else None,
                        risk               = result.get("risk") if isinstance(result.get("risk"), dict) else None,
                        ici                = result.get("ici") or {},
                        consensus          = result.get("consensus") or {},
                        decision_state     = str(result.get("decision_state") or "NO_TRADE"),
                        playbook           = result.get("playbook") if isinstance(result.get("playbook"), dict) else None,
                        session_state      = str(_session_state_now),
                    )
                    result["institutional_intelligence"] = inst_intel
                except Exception as _ii2:
                    print(f"Institutional intelligence error (non-fatal): {_ii2}", flush=True)

            # ── APEX 8.0 Execution Intelligence Engine ──────────────────────
            if EIE_AVAILABLE and build_execution_intelligence is not None:
                try:
                    # Update rolling history buffers (max 12 cycles)
                    with STATE_LOCK:
                        _net_p = _sf(flow_snapshot.get("net_premium"))
                        _ici_s = _sf((result.get("ici") or {}).get("ici"), 0.0)
                        _fh = SCANNER_STATE.get("flow_history", [])
                        _dh = SCANNER_STATE.get("delta_score_history", [])
                        _fh.append(_net_p); SCANNER_STATE["flow_history"]        = _fh[-12:]
                        _dh.append(_ici_s); SCANNER_STATE["delta_score_history"] = _dh[-12:]
                        _flow_hist  = list(SCANNER_STATE["flow_history"])
                        _delta_hist = list(SCANNER_STATE["delta_score_history"])
                        _prior_residual_pressure = SCANNER_STATE.get("residual_pressure_memory")

                    _eie_flow_snapshot = dict(flow_snapshot) if isinstance(flow_snapshot, dict) else {}
                    if isinstance(_prior_residual_pressure, dict):
                        _eie_flow_snapshot["residual_pressure_memory"] = _prior_residual_pressure

                    eie = build_execution_intelligence(
                        institutional_intelligence = result.get("institutional_intelligence") or {},
                        auction_intel              = auction_intel if isinstance(auction_intel, dict) else {},
                        dealer_positioning         = dealer_pos   if isinstance(dealer_pos, dict)   else {},
                        flow_snapshot              = _eie_flow_snapshot,
                        market_state               = canonical_ms or {},
                        flow_history               = _flow_hist,
                        delta_score_history        = _delta_hist,
                        session_state              = _session_state_now,
                    )
                    result["execution_intelligence"] = eie

                    # Update exec score history
                    with STATE_LOCK:
                        _eh = SCANNER_STATE.get("exec_score_history", [])
                        _eh.append(_sf(eie.get("exec_probability")))
                        SCANNER_STATE["exec_score_history"] = _eh[-12:]
                        _rpm = eie.get("residual_pressure_memory")
                        if isinstance(_rpm, dict):
                            SCANNER_STATE["residual_pressure_memory"] = _rpm
                except Exception as _eie2:
                    print(f"Execution intelligence error (non-fatal): {_eie2}", flush=True)
            if _session_state_now in ("OVERNIGHT", "PREMARKET") and OVERNIGHT_ENGINE_AVAILABLE and build_overnight_game_plan is not None:
                try:
                    # Fetch ES bars via the futures-aware probe (ES -> MES -> SPX-cash fallback).
                    _es_bars_all, _es_tkr, _es_name, _es_is_fut, _es_is_fallback = \
                        _resolve_es_bars_with_probe(days=1, multiplier=5)
                    # Keep only the current Globex/overnight session (since the most recent
                    # 18:00 ET reopen) so overnight high/low reflect tonight — not the multi-day
                    # fetch window (previously ~4000 bars => a two-week range mislabeled overnight).
                    _now_et_on = now_et()
                    _cut_on = _now_et_on.replace(hour=18, minute=0, second=0, microsecond=0)
                    if _now_et_on.hour < 18:
                        _cut_on = _cut_on - dt.timedelta(days=1)
                    _cut_ms = int(_cut_on.timestamp() * 1000)
                    _es_bars = [b for b in _es_bars_all if _sf(b.get("t")) >= _cut_ms] or _es_bars_all[-24:]
                    # ES price = last real futures bar close; fall back to cash only if no futures bars.
                    if _es_is_fut and _es_bars_all:
                        _es_price = _sf(_es_bars_all[-1].get("c")) or _sf(canonical_ms.get("price") or 0.0)
                    else:
                        _es_price = _sf(canonical_ms.get("price") or 0.0)
                    _prior_poc  = _sf(vp_levels.get("poc"))
                    _prior_vah  = _sf(vp_levels.get("vah"))
                    _prior_val  = _sf(vp_levels.get("val"))
                    # Approximate prior close from structure
                    _prior_close = _sf((result.get("structure") or {}).get("prev_close")
                                       or (result.get("structure") or {}).get("prev_day_close") or 0.0)
                    _on_plan = build_overnight_game_plan(
                        es_price=_es_price,
                        es_bars=_es_bars,
                        prior_poc=_prior_poc if _prior_poc else None,
                        prior_vah=_prior_vah if _prior_vah else None,
                        prior_val=_prior_val if _prior_val else None,
                        prior_close=_prior_close if _prior_close else None,
                        call_wall=canonical_ms.get("call_wall"),
                        put_wall=canonical_ms.get("put_wall"),
                        zero_gamma=canonical_ms.get("zero_gamma"),
                        session_state=_session_state_now,
                        next_rth=session_ctx.get("market_status", {}).get("next_rth", "9:30 AM ET"),
                    )
                    result["overnight_game_plan"] = _on_plan
                    # Override executive summary with overnight read when not in RTH
                    if _on_plan.get("executive_summary"):
                        result["executive_summary"] = _on_plan["executive_summary"]
                except Exception as _on_err:
                    print(f"Overnight game plan error (non-fatal): {_on_err}", flush=True)
            if _session_state_now == "PREMARKET" and build_premarket_forecast is not None:
                # SPY/QQQ trade pre-market from ~4:00 ET (analyzed from 6:00);
                # turn that plus ES into an opening forecast instead of a
                # "market closed" read. Advisory-only; own try so a data miss
                # never degrades the rest of the compose.
                try:
                    _spy_bars = get_intraday_bars("SPY", multiplier=5, limit_days=1)
                    _qqq_bars = get_intraday_bars("QQQ", multiplier=5, limit_days=1)
                    def _prev_close(_tkr: str) -> float:
                        _t0 = now_et().date()
                        for _b in reversed(get_daily_bars(_tkr, days=7)):
                            _bd = dt.datetime.fromtimestamp(_sf(_b.get("t")) / 1000.0).date()
                            if _bd < _t0 and _sf(_b.get("c")) > 0:
                                return _sf(_b.get("c"))
                        return 0.0
                    _pm = build_premarket_forecast(
                        spy_bars=_spy_bars,
                        qqq_bars=_qqq_bars,
                        es_price=locals().get("_es_price"),
                        spy_prior_close=_prev_close("SPY") or None,
                        qqq_prior_close=_prev_close("QQQ") or None,
                        spx_prior_close=_prior_close if _prior_close else None,
                        prior_poc=_prior_poc if _prior_poc else None,
                        prior_vah=_prior_vah if _prior_vah else None,
                        prior_val=_prior_val if _prior_val else None,
                        call_wall=canonical_ms.get("call_wall"),
                        put_wall=canonical_ms.get("put_wall"),
                        now_et=now_et(),
                    )
                    result["premarket_forecast"] = _pm
                    # Pre-market forecast owns the executive summary in this
                    # window (takes precedence over the overnight read).
                    if _pm.get("available") and _pm.get("executive_summary"):
                        result["executive_summary"] = _pm["executive_summary"]
                except Exception as _pm_err:
                    print(f"Premarket forecast error (non-fatal): {type(_pm_err).__name__}: {_pm_err!r}", flush=True)
            if build_settlement_health is not None:
                # Settlement-path health: makes a silent execution-feed outage
                # visible (the 2026-07-27 webhook 403 left calibration at
                # sample_count=0 with nothing on the dashboard saying why).
                # Pure assembly from already-fetched state — no I/O, no timeout.
                try:
                    from engine import feature_store_db as _fsdb
                    _fs_health = _fsdb.health()
                    _last_sig = None
                    with TRADE_ASSISTANT_LOCK:
                        _last_sig = TRADE_ASSISTANT_STATE.get("last_signal")
                    _calib_lite = {"train": {"sample_count": _fs_health.get("label_rows", 0)},
                                   "active_policy": None}
                    result["settlement_health"] = build_settlement_health(
                        last_signal=_last_sig,
                        feature_store_health=_fs_health,
                        calibration=_calib_lite,
                        is_rth=(_session_state_now == "MARKET_OPEN"),
                        now=dt.datetime.now(dt.timezone.utc),
                    )
                except Exception as _sh_err:
                    print(f"Settlement health error (non-fatal): {type(_sh_err).__name__}: {_sh_err!r}", flush=True)
            if observe_component_liveness is not None:
                # Component liveness: detects a FROZEN component (unchanged while
                # neighbours move) vs a genuinely STABLE one (quiet market). Runs
                # last so it fingerprints the fully-assembled payload. Pure
                # in-memory diffing — no I/O.
                try:
                    result["component_liveness"] = observe_component_liveness(
                        result, is_rth=(_session_state_now == "MARKET_OPEN"))
                except Exception as _cl_err:
                    print(f"Component liveness error (non-fatal): {type(_cl_err).__name__}: {_cl_err!r}", flush=True)
            # Complete liveness interpretation from the existing assembled
            # payload. This is diagnostic only and never gates a trade.
            try:
                result["volume_auction_input_investigation"] = _audit_vp_input(
                    bundle=volume_bundle, timed_out=timed_out,
                    duration_ms=vp_elapsed_ms, fetch_timeout_seconds=_FETCH_TIMEOUT,
                    liveness=result.get("component_liveness"))
            except Exception:
                result["volume_auction_input_investigation"] = _vp_input_investigation
            recommendation = result.get("recommendation", "")
            if "ENTER" in recommendation and "NOW" in recommendation:
                # De-dupe: fire once per distinct recommendation per session, so the
                # headless scanner cycle (and rapid dashboard polling) can't spam the
                # same call. Mirrors maybe_alert()'s SENT_ALERTS pattern.
                _enter_key = f"IOS-ENTER-{now_et().date()}-{ticker}-{recommendation}"
                _should_alert = False
                with SENT_ALERTS_LOCK:
                    if _enter_key not in SENT_ALERTS:
                        SENT_ALERTS.add(_enter_key)
                        _should_alert = True
                if _should_alert:
                    story = result.get("story", {})
                    summary = story.get("executive_summary", "")
                    consensus_label = result.get("consensus_label", "")
                    if not send_telegram(
                        f"🚨 APEX {VERSION} {recommendation}\n"
                        f"Ticker: {ticker}\n"
                        f"Consensus: {consensus_label}\n"
                        f"Summary: {summary}\n"
                        f"Contract: {result.get('risk', {}).get('contract_hint', '--')}\n"
                        f"Entry: {result.get('risk', {}).get('entry_zone', '--')}\n"
                        f"Stop: {result.get('risk', {}).get('stop', '--')}\n"
                        f"Targets: {result.get('risk', {}).get('target1', '--')} / {result.get('risk', {}).get('target2', '--')}"
                    ):
                        # Send failed — allow a retry on a later cycle.
                        with SENT_ALERTS_LOCK:
                            SENT_ALERTS.discard(_enter_key)

            # Phase 37 — advisory mobile Momentum Burst state machine.
            # It may notify Telegram, but it never places, modifies, or closes an order.
            if TRADE_DIRECTOR_PHASE37_AVAILABLE:
                try:
                    _router = result.get("trade_function_router") or {}
                    if not _router and TRADE_DIRECTOR_PHASE35_AVAILABLE:
                        _evidence = {
                            "gamma_regime": result.get("gamma_regime") or result.get("dealer_gamma_regime"),
                            "auction_state": result.get("auction_state"),
                            "flow_state": result.get("flow_acceleration") or result.get("flow_state"),
                            "volatility_regime": result.get("volatility_regime") or result.get("regime"),
                            "trend_persistence": result.get("trend_persistence") or result.get("trend_state"),
                            "liquidity_state": result.get("liquidity_state") or "NORMAL",
                            "structure_score": result.get("structure_score"),
                            "flow_score": result.get("flow_score"),
                            "dealer_score": result.get("dealer_score"),
                        }
                        _router = td35_build_trade_function_router(_evidence)
                    with ACTIVE_POSITION_LOCK:
                        _phase37_position = dict(ACTIVE_POSITION)
                    _lifecycle = {}
                    if TRADE_DIRECTOR_PHASE36_AVAILABLE and _phase37_position.get("status") == "OPEN":
                        _lifecycle = td36_build_momentum_lifecycle(
                            position=_phase37_position,
                            current_premium=_phase37_position.get("option_current_price"),
                            entry_quality=_phase37_position.get("entry_quality"),
                        )
                    _entry_quality = result.get("entry_quality") or _phase37_position.get("entry_quality") or {}
                    _selected = (_router or {}).get("selected_function") or {}
                    _snapshot = {
                        "market_open": bool(result.get("market_open", True)),
                        "data_fresh": not bool(result.get("stale", False)),
                        "risk_eligible": not bool(result.get("risk", {}).get("locked_out", False)),
                        "spread_ok": result.get("option_liquidity_state", "OK") not in {"POOR", "WIDE", "UNAVAILABLE"},
                        "direction": result.get("direction") or result.get("bias") or result.get("consensus_label"),
                        "confidence": result.get("confidence") or result.get("ici") or result.get("institutional_confidence"),
                        "trigger_state": result.get("trigger_state") or ("CONFIRMED" if "ENTER" in str(result.get("recommendation", "")) else "WAITING"),
                        "trigger_level": result.get("entry_trigger") or result.get("trigger_level") or result.get("risk", {}).get("entry_zone"),
                        "suggested_contracts": result.get("recommended_contracts") or result.get("risk", {}).get("recommended_contracts"),
                        "trade_function_router": _router,
                        "entry_quality": _entry_quality,
                        "momentum_lifecycle": _lifecycle,
                        "assistant_url": os.getenv("APEX_ASSISTANT_URL", request.host_url.rstrip("/") + "/assistant"),
                    }
                    result["mobile_momentum_alert"] = td37_dispatch_mobile_alert(_snapshot, send_telegram)
                except Exception as _td37_scan_err:
                    print(f"Phase 37 mobile alert error (non-fatal): {_td37_scan_err}", flush=True)

            # Phase 38 — interpret supplied large-order flow with age, expiration,
            # current regime, and persistence. This remains probabilistic/advisory.
            if TRADE_DIRECTOR_PHASE38_AVAILABLE:
                try:
                    _large_orders = result.get("large_orders") or result.get("options_blocks") or result.get("institutional_orders") or []
                    if isinstance(_large_orders, list) and _large_orders:
                        _intent_context = {
                            "spot": result.get("spot") or result.get("price") or result.get("underlying_price"),
                            "market_regime": result.get("market_regime") or result.get("regime"),
                            "gamma_regime": result.get("gamma_regime") or result.get("dealer_gamma_regime"),
                            "subsequent_flow_alignment": result.get("flow_score", 50),
                            "market_reaction_alignment": result.get("structure_score", 50),
                            "major_catalyst_since_trade": bool(result.get("major_catalyst_since_trade", False)),
                        }
                        _selected_function = ((result.get("trade_function_router") or {}).get("selected_function") or {}).get("function") or "MOMENTUM_BURST"
                        result["institutional_intent"] = td38_evaluate_order_batch(
                            _large_orders, _intent_context, trade_function=_selected_function
                        )
                except Exception as _td38_scan_err:
                    print(f"Phase 38 institutional intent error (non-fatal): {_td38_scan_err}", flush=True)

            # APEX 43.6 — Liquidity Race Engine: probability that the nearest
            # meaningful liquidity pool above or below is reached first.
            try:
                from engine.liquidity_race import evaluate as _evaluate_liquidity_race
                _ms = result.get("market_state") or {}
                _gm = result.get("gamma_regime") or {}
                _st = result.get("structure") or {}
                _fi = result.get("flow_intelligence_2") or result.get("flow_intelligence") or {}
                _price = (_ms.get("price") or result.get("spot") or result.get("price")
                          or (result.get("flow") or {}).get("stock_price"))
                _upper = (_gm.get("call_wall") or _ms.get("call_wall") or _st.get("resistance")
                          or _st.get("next_resistance") or _st.get("pdh"))
                _lower = (_gm.get("put_wall") or _ms.get("put_wall") or _st.get("support")
                          or _st.get("next_support") or _st.get("pdl"))
                result["liquidity_race"] = _evaluate_liquidity_race({
                    "current_price": _price, "upper_level": _upper, "lower_level": _lower,
                    "upper_size": _gm.get("call_wall_size", 1), "lower_size": _gm.get("put_wall_size", 1),
                    "order_flow_score": _fi.get("flow_score") or _fi.get("order_flow_score"),
                    "delta_score": _fi.get("delta_score") or _fi.get("cumulative_delta_score"),
                    "momentum_score": result.get("momentum_score") or (_ms.get("momentum_score")),
                    "structure_score": result.get("structure_score"),
                    "auction_score": (result.get("auction_intelligence") or {}).get("auction_score"),
                    "liquidity_pressure": _fi.get("liquidity_pressure"),
                })
            except Exception as _lr_err:
                print(f"Liquidity race error (non-fatal): {_lr_err}", flush=True)

            # APEX 44 — ranked liquidity map, institutional intent, sweep state,
            # and Trade Director advisory context. No execution authority.
            try:
                from engine.liquidity_intelligence import evaluate as _evaluate_liquidity_intelligence
                _ms = result.get("market_state") or {}
                _st = result.get("structure") or {}
                _gm = result.get("gamma_regime") or {}
                _au = result.get("auction_intelligence") or result.get("auction") or {}
                _fi = result.get("flow_intelligence_2") or result.get("flow_intelligence") or {}
                _vp = result.get("volume_profile") or result.get("profile") or {}
                _price = (_ms.get("price") or result.get("spot") or result.get("price")
                          or (result.get("flow") or {}).get("stock_price"))
                result["liquidity_intelligence"] = _evaluate_liquidity_intelligence({
                    "current_price": _price, "previous_price": _ms.get("previous_price"),
                    "bar_high": _ms.get("high") or result.get("high"), "bar_low": _ms.get("low") or result.get("low"),
                    "atr": result.get("atr") or _ms.get("atr"),
                    "pdh": _st.get("pdh") or _ms.get("pdh"), "pdl": _st.get("pdl") or _ms.get("pdl"),
                    "onh": _st.get("onh") or _ms.get("onh"), "onl": _st.get("onl") or _ms.get("onl"),
                    "swing_high": _st.get("swing_high") or _st.get("resistance"),
                    "swing_low": _st.get("swing_low") or _st.get("support"),
                    "vah": _vp.get("vah") or _au.get("vah"), "val": _vp.get("val") or _au.get("val"),
                    "poc": _vp.get("poc") or _au.get("poc"),
                    "call_wall": _gm.get("call_wall") or _ms.get("call_wall"),
                    "put_wall": _gm.get("put_wall") or _ms.get("put_wall"),
                    "call_wall_gamma": _gm.get("call_wall_gamma"), "put_wall_gamma": _gm.get("put_wall_gamma"),
                    "expected_move_high": result.get("expected_move_high"), "expected_move_low": result.get("expected_move_low"),
                    "order_flow_score": _fi.get("flow_score") or _fi.get("order_flow_score"),
                    "delta_score": _fi.get("delta_score") or _fi.get("cumulative_delta_score"),
                    "momentum_score": result.get("momentum_score") or _ms.get("momentum_score"),
                    "structure_score": result.get("structure_score"), "auction_score": _au.get("auction_score"),
                    "vwap_score": result.get("vwap_score"), "gamma_score": result.get("dealer_score"),
                    "liquidity_pressure": _fi.get("liquidity_pressure"),
                })
                result["liquidity_race"] = result["liquidity_intelligence"].get("race", result.get("liquidity_race"))
            except Exception as _li44_err:
                print(f"Liquidity intelligence error (non-fatal): {_li44_err}", flush=True)

            # APEX 46 — Adaptive Learning Engine. Shadow-first, bounded and
            # advisory-only. Active weights are exposed before narrative scoring.
            try:
                from engine.adaptive_learning import evaluate as _evaluate_adaptive_learning
                result["adaptive_learning"] = _evaluate_adaptive_learning(result)
            except Exception as _al46_err:
                print(f"Adaptive learning error (non-fatal): {_al46_err}", flush=True)

            # APEX 66.5.0 — daily breadth is a horizon-aware context input. It
            # cannot create an entry or override execution/risk governance.
            if BREADTH_REGIME_AVAILABLE and build_breadth_regime is not None:
                try:
                    # Never perform provider I/O on the dashboard request path.
                    # Render the last canonical observation immediately while a
                    # throttled background refresh updates the next snapshot.
                    schedule_bpspx_refresh()
                    with STATE_LOCK:
                        _breadth_input = {
                            "bpspx": SCANNER_STATE.get("bpspx"),
                            "bpspx_previous": SCANNER_STATE.get("bpspx_previous"),
                            "bpspx_history": list(SCANNER_STATE.get("bpspx_history") or []),
                            "bpspx_observed_at": SCANNER_STATE.get("bpspx_observed_at"),
                            "bpspx_source": SCANNER_STATE.get("bpspx_source") or "tradingview_bpspx",
                        }
                    result["breadth_regime"] = build_breadth_regime({**result, **_breadth_input})
                except Exception as _bre_build_err:
                    result["breadth_regime"] = {
                        "ok": False, "version": "66.5.0", "status": "DATA_LIMITED",
                        "state": "DATA_LIMITED", "bpspx": None,
                        "error": str(_bre_build_err), "execution_authority": "NONE"
                    }

            # APEX 66.4.1 — compose the authoritative decision once on this
            # exact result snapshot, then make horizon intelligence reconcile
            # against it. This prevents independently refreshed panels from
            # presenting opposing high-confidence trade instructions.
            result["stale"] = False
            result["partial"] = len(timed_out) > 0
            result["timed_out_components"] = list(timed_out)
            try:
                from engine.institutional_decision_object import build_canonical_institutional_decision
                result["institutional_decision_object"] = build_canonical_institutional_decision(
                    result, session_state=_session_state_now
                )
            except Exception as _ido_sync_err:
                result["institutional_decision_object"] = {
                    "authoritative_contract": True, "actionable": False,
                    "action": "NO_TRADE", "direction": "UNKNOWN",
                    "status": "FAIL_CLOSED", "fail_closed": True,
                    "error": str(_ido_sync_err),
                }

            # Horizon classification runs after breadth and the canonical
            # decision so freshness, data limits and conflicts can govern its
            # presentation. It remains advisory and execution-ineligible.
            if TRADE_HORIZON_INTELLIGENCE_AVAILABLE and build_trade_horizon_intelligence is not None:
                try:
                    result["trade_horizon_intelligence"] = build_trade_horizon_intelligence(
                        result, daily_bars=daily_bars, intraday_bars=intraday_bars
                    )
                except Exception as _thi_build_err:
                    result["trade_horizon_intelligence"] = {
                        "ok": False, "version": "66.4.1", "status": "DATA_LIMITED",
                        "error": str(_thi_build_err), "execution_authority": "NONE",
                        "horizons": {},
                    }

            # APEX 45 — Institutional Market Narrative Engine. Explainability,
            # contradiction detection, readiness checklist, and advisory context.
            try:
                from engine.market_narrative import evaluate as _evaluate_market_narrative
                result["market_narrative"] = _evaluate_market_narrative(result)
            except Exception as _mn45_err:
                print(f"Market narrative error (non-fatal): {_mn45_err}", flush=True)

            # APEX 69.0.1 — freeze the authoritative decision at composition time.
            # This is evidence-only and deliberately occurs after the canonical
            # decision is finalized; it cannot influence that decision.
            try:
                from engine.historical_evidence_lifecycle import capture_decision as _apex69_capture_decision
                _apex69_capture = _apex69_capture_decision(result, session_state=_session_state_now)
                result["historical_evidence_capture"] = {
                    "ok": bool(_apex69_capture.get("ok")),
                    "inserted": bool(_apex69_capture.get("inserted")),
                    "decision_id": _apex69_capture.get("decision_id"),
                    # APEX 69.10.14 — expose only the immutable canonical gamma
                    # reference already frozen with the decision. Trigger capture
                    # can reuse this reference without querying a newer gamma row.
                    "canonical_gamma_snapshot_id": _apex69_capture.get("canonical_gamma_snapshot_id"),
                    "gamma_linkage_status": _apex69_capture.get("gamma_linkage_status"),
                    "version": "69.10.18",
                    "execution_authority": False,
                }
            except Exception as _apex69_capture_err:
                result["historical_evidence_capture"] = {
                    "ok": False, "inserted": False,
                    "error": f"{type(_apex69_capture_err).__name__}: {_apex69_capture_err}",
                    "version": "69.0.1", "execution_authority": False,
                }

            # APEX 69.7.0 — observe the already-finalized snapshot. The returned
            # state is evidence only and cannot influence the completed decision.
            _fbd_capture = {}
            if FAILED_BREAKDOWN_69_7_AVAILABLE and observe_failed_breakdown_snapshot is not None:
                try:
                    _fbd_capture = observe_failed_breakdown_snapshot(result)
                    result["failed_breakdown_lifecycle"] = {
                        "ok": bool(_fbd_capture.get("ok")),
                        "status": _fbd_capture.get("status"),
                        "transition_count": len(_fbd_capture.get("transitions") or []),
                        "current": _fbd_capture.get("current") or {},
                        "version": "69.7.0",
                        "changes_trade_decisions": False,
                        "execution_authority": False,
                        "production_effect": "OBSERVATIONAL_ONLY",
                    }
                except Exception as _fbd_capture_err:
                    result["failed_breakdown_lifecycle"] = {
                        "ok": False, "status": "DEGRADED",
                        "error": f"{type(_fbd_capture_err).__name__}: {_fbd_capture_err}",
                        "version": "69.7.0", "changes_trade_decisions": False,
                        "execution_authority": False, "production_effect": "NONE",
                    }

            # APEX 69.8.2 — after both the canonical decision and failed-
            # breakdown lifecycle are final, retain every new trigger and update
            # the five-minute observation path of all still-open triggers.
            if TRIGGER_OBSERVATORY_69_8_0_AVAILABLE and observe_all_canonical_triggers is not None:
                try:
                    _all_trigger_capture = observe_all_canonical_triggers(
                        result, fbd_capture=_fbd_capture,
                        canonical_decision_id=(result.get("historical_evidence_capture") or {}).get("decision_id"),
                    )
                    result["trade_trigger_observatory"] = {
                        "ok": bool(_all_trigger_capture.get("ok")),
                        "created_count": len(_all_trigger_capture.get("created") or []),
                        "price_observation": _all_trigger_capture.get("price_observation") or {},
                        "version": "69.8.2", "manual_etrade_handoff": True,
                        "execution_authority": False, "broker_mutation": False,
                        "production_effect": "OBSERVATIONAL_ONLY",
                    }
                except Exception as _all_trigger_err:
                    result["trade_trigger_observatory"] = {
                        "ok": False, "status": "DEGRADED",
                        "error": f"{type(_all_trigger_err).__name__}: {_all_trigger_err}",
                        "version": "69.8.2", "execution_authority": False,
                        "broker_mutation": False, "production_effect": "NONE",
                    }

            _record_confidence_timeline_point(ticker, result)
            # APEX 7.6.0 Premium Strategy — dispatch on the composition cycle
            # (not the polled GET). Logs the structure and fires Telegram only
            # when it changes vs. the last dispatched structure this session.
            if PREMIUM_STRATEGY_AVAILABLE and premium_dispatch_and_log is not None:
                try:
                    premium_dispatch_and_log(
                        result, ticker, send_telegram, now_et_provider=now_et,
                        # Use the same canonical failover path as Trade Command Center:
            # Polygon/Massive first, E*TRADE fallback. This prevents the premium
            # strategy from declaring a structure unpriceable while the chain UI
            # already has executable quotes from another registered provider.
            chain_fetcher=globals().get("_premium_canonical_chain_fetcher"),
                    )
                except Exception as _ps_disp_err:
                    print(f"premium dispatch error (non-fatal): {_ps_disp_err}", flush=True)
            # APEX signal-outcome spine (Piece Two): log actionable signals and
            # sample price to resolve open ones. Non-fatal by construction.
            try:
                _spine_ingest(ticker, result)
            except Exception as _spine_err:
                print(f"spine ingest error (non-fatal): {_spine_err}", flush=True)
            # Cache the result for stale-data fallback and sub-endpoints
            result["composed_at_epoch"] = composed_at_epoch
            with STATE_LOCK:
                STATE["last_result"] = result
            result_payload = {
                "ok": True,
                "stale": False,
                "partial": len(timed_out) > 0,
                "timed_out_components": timed_out,
                "response_ms": round((time.monotonic() - t_start) * 1000, 1),
                **result,
            }
            _ios_set_cache(ticker, result_payload)
            _ios_mark_in_progress(ticker, False)
            return jsonify(result_payload)

        except Exception as e:
            # Never repeat the same live provider fan-out through the legacy
            # fallback. Preserve the last good composition and publish a truthful
            # degraded response so the worker remains available.
            _ios_mark_in_progress(ticker, False)
            print(f"Nine-engine pipeline error (degraded): {e}", flush=True)
            cached, age_seconds, _ = _ios_cache_snapshot(ticker)
            if cached is not None:
                payload = dict(cached)
                payload.update({
                    "ok": True,
                    "stale": True,
                    "partial": True,
                    "status": "degraded",
                    "pipeline_error": str(e),
                    "cache_age_seconds": round(age_seconds, 1),
                })
                return jsonify(payload)
            return jsonify({
                "ok": True,
                "ticker": ticker,
                "stale": True,
                "partial": True,
                "status": "warming",
                "engine_mode": "DEGRADED_NO_CACHE",
                "pipeline_error": str(e),
                "interpretation": "Institutional composition failed; a later background cycle will retry.",
            })

    # apex_engines.py not available — use 4.5 build_institutional_os
    _ios_mark_in_progress(ticker, False)  # release single-flight slot
    try:
        data = build_institutional_os(ticker, include_heatmap=include_heatmap)
        data["engine_mode"] = "STANDARD_45"
        return jsonify({"ok": True, **data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "version": VERSION_45}), 500


def compose_institutional_os_headless(ticker: str = ASSISTANT_TICKER) -> bool:
    """Drive the /api/institutional_os composition with no HTTP client so the bus
    (STATE["last_result"]) refreshes — and the premium/directional alert dispatch
    inside that route fires — even when no dashboard is polling.

    This reuses the exact route logic via a test request context rather than a
    second composition path, so there is nothing to drift out of sync. The route's
    own in-progress guard means that if a dashboard IS polling concurrently, one
    call sees the other and returns stale instead of double-composing. Non-fatal.
    """
    try:
        with app.test_request_context(f"/api/institutional_os?ticker={ticker}&_compose=1&heatmap=0"):
            api_institutional_os()
        return True
    except Exception as e:
        print(f"Headless IOS compose failed (non-fatal): {e}", flush=True)
        return False



@app.route("/api/trade-horizon-intelligence", methods=["GET"])
def api_trade_horizon_intelligence():
    """Latest canonical SCALP / INTRADAY / SWING classification.

    Read-only and advisory. The endpoint never fetches providers or mutates
    execution state; it returns the latest composed object or a fail-closed
    classification from cached APEX state.
    """
    with STATE_LOCK:
        latest = dict(STATE.get("last_result") or {})
    payload = latest.get("trade_horizon_intelligence")
    if isinstance(payload, dict):
        return jsonify(payload)
    if TRADE_HORIZON_INTELLIGENCE_AVAILABLE and build_trade_horizon_intelligence is not None:
        return jsonify(build_trade_horizon_intelligence(latest))
    return jsonify({
        "ok": False, "version": "66.4.0", "status": "UNAVAILABLE",
        "execution_authority": "NONE", "horizons": {}
    }), 503


@app.route("/api/adaptive-learning", methods=["GET"])
def api_adaptive_learning():
    from engine.adaptive_learning import evaluate
    latest = (STATE.get("last_result") or {}) if isinstance(STATE, dict) else {}
    payload = latest.get("adaptive_learning")
    return jsonify(payload if isinstance(payload, dict) else evaluate(latest))


@app.route("/api/adaptive-learning/outcome", methods=["POST"])
def api_adaptive_learning_outcome():
    from engine.adaptive_learning import record_outcome
    payload = request.get_json(silent=True) or {}
    try:
        outcome_id = record_outcome(payload if isinstance(payload, dict) else {})
        return jsonify({"ok": True, "outcome_id": outcome_id, "advisory_only": True})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/adaptive-learning/recalibrate", methods=["POST"])
def api_adaptive_learning_recalibrate():
    from engine.adaptive_learning import recalibrate
    return jsonify({"ok": True, **recalibrate(), "advisory_only": True})


@app.route("/api/adaptive-learning/summary", methods=["GET"])
def api_adaptive_learning_summary():
    from engine.adaptive_learning import summary
    return jsonify(summary())


@app.route("/api/market-narrative", methods=["GET", "POST"])
def api_market_narrative():
    from engine.market_narrative import evaluate
    if request.method == "POST":
        return jsonify(evaluate(request.get_json(silent=True) or {}))
    latest = (STATE.get("last_result") or {}) if isinstance(STATE, dict) else {}
    payload = latest.get("market_narrative")
    return jsonify(payload if isinstance(payload, dict) else evaluate(latest))


@app.route("/api/market-narrative/timeline", methods=["GET"])
def api_market_narrative_timeline():
    from engine.market_narrative import timeline_summary
    return jsonify(timeline_summary(limit=max(1, min(500, int(request.args.get("limit", 50))))))


@app.route("/api/liquidity-intelligence", methods=["GET", "POST"])
def api_liquidity_intelligence():
    from engine.liquidity_intelligence import evaluate, memory_summary
    if request.method == "POST":
        return jsonify(evaluate(request.get_json(silent=True) or {}))
    latest = STATE.get("last_result") or {}
    payload = latest.get("liquidity_intelligence")
    if payload:
        return jsonify(payload)
    return jsonify({"ok": False, "status": "WAITING_FOR_COMPOSITION", "memory": memory_summary()})


@app.route("/api/liquidity-intelligence/memory")
def api_liquidity_intelligence_memory():
    from engine.liquidity_intelligence import memory_summary
    return jsonify(memory_summary())


@app.route("/api/liquidity-race", methods=["GET", "POST"])
def api_liquidity_race():
    """Evaluate a supplied liquidity race or return the latest composed race."""
    from engine.liquidity_race import evaluate
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        return jsonify(evaluate(payload if isinstance(payload, dict) else {}))
    with STATE_LOCK:
        latest = dict(STATE.get("last_result") or {})
    race = latest.get("liquidity_race")
    return jsonify(race if isinstance(race, dict) else {"ok": False, "status": "UNAVAILABLE"})

@app.route("/api/story")
def api_story():
    """Institutional Story Engine — narrative for one ticker."""
    ticker = request.args.get("ticker", ASSISTANT_TICKER).upper()
    try:
        with TRADE_ASSISTANT_LOCK:
            last_signal = TRADE_ASSISTANT_STATE.get("last_signal")
        flow_item = quantdata_flow_snapshot(ticker)
        story = build_institutional_story(ticker, flow_item, last_signal)
        return jsonify({"ok": True, "ticker": ticker, "story": story})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/heatmap")
def api_heatmap():
    """Institutional Heat Map — quick score for multiple tickers."""
    tickers_raw = request.args.get("tickers", "")
    tickers = [x.strip().upper() for x in tickers_raw.split(",") if x.strip()] or None
    try:
        heatmap = build_institutional_heatmap(tickers)
        return jsonify({"ok": True, "version": VERSION_45, **heatmap})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/gameplan")
def api_gameplan():
    """Daily game plan — pre-market bias summary."""
    tickers_raw = request.args.get("tickers", "")
    tickers = [x.strip().upper() for x in tickers_raw.split(",") if x.strip()] or None
    try:
        plan = build_daily_gameplan(tickers)
        return jsonify({"ok": True, "version": VERSION_45, "gameplan": plan})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/position", methods=["GET", "POST"])
def api_position():
    """
    GET  — monitor the current active position.
    POST — set a new active position to monitor.
         JSON body: {ticker, side, entry_price, stop, target1, target2,
                    quantity, option_symbol, option_entry_price, notes}
    """
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        ticker = str(body.get("ticker", ASSISTANT_TICKER)).upper()
        side = str(body.get("side", "NONE")).upper()
        entry = safe_float(body.get("entry_price"), 0.0)
        stop = safe_float(body.get("stop"), 0.0)
        t1 = safe_float(body.get("target1"), 0.0)
        t2 = safe_float(body.get("target2"), 0.0)
        quantity = max(1, int(safe_float(body.get("quantity"), 1.0) or 1))
        option_symbol = str(body.get("option_symbol", "") or "").strip()
        option_entry_price = safe_float(body.get("option_entry_price"), 0.0)
        notes = str(body.get("notes", "") or "").strip()
        if not ticker or side not in ("CALL", "PUT"):
            return jsonify({"ok": False, "error": "side must be CALL or PUT"}), 400
        level_error = _position_level_error(side, entry, stop, t1, t2)
        if level_error:
            return jsonify({"ok": False, "error": level_error}), 400
        pos = set_active_position(ticker, side, entry, stop, t1, t2, quantity, option_symbol, notes, option_entry_price)
        if TRADE_DIRECTOR_PHASE36_AVAILABLE:
            entry_evidence = body.get("entry_quality_evidence") or {}
            entry_quality = td36_compute_entry_quality(entry_evidence)
            with ACTIVE_POSITION_LOCK:
                ACTIVE_POSITION["trade_function"] = str(body.get("trade_function") or "MOMENTUM_BURST").upper()
                ACTIVE_POSITION["entry_quality"] = entry_quality
                ACTIVE_POSITION["premium_profit_target"] = max(0.01, safe_float(body.get("premium_profit_target"), 2.0))
                ACTIVE_POSITION["premium_adverse_exit"] = max(2.0, min(3.0, safe_float(body.get("premium_adverse_exit"), 2.5)))
                pos = dict(ACTIVE_POSITION)
        allocation_record = None
        if TRADE_DIRECTOR_PHASE34_AVAILABLE:
            try:
                allocation_record = td34_record_confirmed_trade(
                    ticker=ticker, side=side, quantity=quantity,
                    risk_dollars=safe_float(body.get("risk_dollars"), 0.0),
                    environment_quality=str(body.get("environment_quality") or "UNKNOWN"),
                    trade_function=str(body.get("trade_function") or "UNSPECIFIED"),
                    style_fit_grade=str(body.get("style_fit_grade") or "UNRATED"),
                    style_fit_score=safe_float(body.get("style_fit_score"), 0.0),
                )
            except Exception as _td34_record_err:
                allocation_record = {"ok": False, "recorded": False, "error": str(_td34_record_err)}
        return jsonify({"ok": True, "position": pos, "session_allocation_record": allocation_record})
    try:
        result = monitor_active_position()
        return jsonify({"ok": True, "version": VERSION_45, **result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/position/clear", methods=["POST"])
def api_position_clear():
    """Clear the active position monitor."""
    with ACTIVE_POSITION_LOCK:
        review = ACTIVE_POSITION.get("phase5_review")
        ACTIVE_POSITION.clear()
    return jsonify({"ok": True, "message": "Active position cleared.", "last_review": review})


@app.route("/api/position/action", methods=["POST"])
def api_position_action():
    """Record a manual management action without placing a broker order.

    Supported actions: TRIM_25, TRIM_50, TRIM_75, MOVE_STOP_BE, UPDATE_PREMIUM, CLOSE.
    This keeps the Director's position truth synchronized with actions taken in
    Power E*TRADE while execution remains confirmation-gated and external.
    """
    body = request.get_json(silent=True) or {}
    action = str(body.get("action", "") or "").upper().strip()
    allowed = {"TRIM_25", "TRIM_50", "TRIM_75", "MOVE_STOP_BE", "UPDATE_PREMIUM", "CLOSE"}
    if action not in allowed:
        return jsonify({"ok": False, "error": "unsupported action"}), 400
    with ACTIVE_POSITION_LOCK:
        if not ACTIVE_POSITION or ACTIVE_POSITION.get("status") != "OPEN":
            return jsonify({"ok": False, "error": "no open manual position"}), 409
        qty = max(1, int(ACTIVE_POSITION.get("quantity") or 1))
        original = max(qty, int(ACTIVE_POSITION.get("original_quantity") or qty))
        if action.startswith("TRIM_"):
            pct = int(action.split("_")[1])
            close_qty = max(1, round(original * pct / 100.0))
            close_qty = min(qty, close_qty)
            ACTIVE_POSITION["quantity"] = max(0, qty - close_qty)
            ACTIVE_POSITION["closed_quantity"] = int(ACTIVE_POSITION.get("closed_quantity") or 0) + close_qty
            if ACTIVE_POSITION["quantity"] == 0:
                ACTIVE_POSITION["status"] = "CLOSED"
        elif action == "MOVE_STOP_BE":
            ACTIVE_POSITION["stop"] = safe_float(ACTIVE_POSITION.get("entry_price"), 0.0)
        elif action == "UPDATE_PREMIUM":
            premium = safe_float(body.get("option_current_price"), 0.0)
            if premium <= 0:
                return jsonify({"ok": False, "error": "option_current_price must be greater than zero"}), 400
            ACTIVE_POSITION["option_current_price"] = premium
        elif action == "CLOSE":
            ACTIVE_POSITION["closed_quantity"] = original
            ACTIVE_POSITION["quantity"] = 0
            ACTIVE_POSITION["status"] = "CLOSED"
        ACTIVE_POSITION["last_manual_action"] = action
        ACTIVE_POSITION["last_manual_action_at"] = now_et().strftime("%Y-%m-%d %H:%M:%S ET")
        action_summary = {
            "TRIM_25": "Trader recorded a 25% trim.", "TRIM_50": "Trader recorded a 50% trim.",
            "TRIM_75": "Trader recorded a 75% trim.", "MOVE_STOP_BE": "Stop was marked at breakeven.",
            "UPDATE_PREMIUM": "Live option premium was manually synchronized.", "CLOSE": "Position was marked closed.",
        }.get(action, action)
        timeline = list(ACTIVE_POSITION.get("recommendation_timeline") or [])
        timeline.append({
            "time": now_et().strftime("%H:%M:%S"), "timestamp": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
            "kind": "MANUAL_ACTION", "recommendation": action,
            "trade_health": (timeline[-1].get("trade_health") if timeline else None),
            "confidence": None, "summary": action_summary,
            "snapshot": {"quantity": ACTIVE_POSITION.get("quantity"), "stop": ACTIVE_POSITION.get("stop"), "option_current_price": ACTIVE_POSITION.get("option_current_price")},
        })
        ACTIVE_POSITION["recommendation_timeline"] = timeline[-120:]
        if ACTIVE_POSITION.get("status") == "CLOSED":
            ACTIVE_POSITION["closed_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            ACTIVE_POSITION["phase5_review"] = _build_phase5_post_trade_review(dict(ACTIVE_POSITION))
            if TRADE_DIRECTOR_PHASE6_AVAILABLE:
                try:
                    ACTIVE_POSITION["phase6_archive_id"] = td6_archive_trade(dict(ACTIVE_POSITION), ACTIVE_POSITION.get("phase5_review"))
                except Exception as _td6_archive_err:
                    ACTIVE_POSITION["phase6_archive_error"] = str(_td6_archive_err)
        pos = dict(ACTIVE_POSITION)
    momentum_lifecycle = None
    if TRADE_DIRECTOR_PHASE36_AVAILABLE:
        momentum_lifecycle = td36_build_momentum_lifecycle(
            position=pos, current_premium=pos.get("option_current_price"),
            profit_expansion_target=pos.get("premium_profit_target", 2.0),
            adverse_exit_threshold=pos.get("premium_adverse_exit", 2.5),
            momentum_state=str(body.get("momentum_state") or "UNKNOWN"),
            entry_quality=pos.get("entry_quality"),
        )
    return jsonify({"ok": True, "action": action, "position": pos,
                    "momentum_lifecycle": momentum_lifecycle,
                    "post_trade_review": pos.get("phase5_review"),
                    "execution_note": "Recorded only; no broker order was sent."})



@app.route("/api/position/coach")
def api_position_coach():
    """Return the current Phase 5 coach, timeline, and closed-trade review."""
    with ACTIVE_POSITION_LOCK:
        pos = dict(ACTIVE_POSITION)
    if not pos:
        return jsonify({"ok": True, "status": "NO_POSITION", "timeline": [], "coach": None, "review": None})
    if pos.get("status") == "CLOSED":
        return jsonify({"ok": True, "status": "CLOSED", "timeline": pos.get("recommendation_timeline") or [], "coach": None, "review": pos.get("phase5_review")})
    try:
        monitor = monitor_active_position()
        return jsonify({"ok": True, "status": monitor.get("status"), "coach": monitor.get("trade_coach"), "timeline": monitor.get("recommendation_timeline") or [], "review": None})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/position/ask", methods=["POST"])
def api_position_ask():
    """Answer a trade-specific question using only the current Trade Director state."""
    body = request.get_json(silent=True) or {}
    question = str(body.get("question") or "").strip()
    with ACTIVE_POSITION_LOCK:
        is_open = bool(ACTIVE_POSITION and ACTIVE_POSITION.get("status") == "OPEN")
    if not is_open:
        return jsonify({"ok": False, "error": "no open position to coach"}), 409
    try:
        monitor = monitor_active_position()
        return jsonify({"ok": True, "question": question, **_answer_phase5_question(question, monitor)})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/position/review")
def api_position_review():
    """Return the post-trade review for the most recently closed manual position."""
    with ACTIVE_POSITION_LOCK:
        review = ACTIVE_POSITION.get("phase5_review") if ACTIVE_POSITION else None
        status = ACTIVE_POSITION.get("status") if ACTIVE_POSITION else None
    return jsonify({"ok": True, "status": status or "NO_POSITION", "review": review})


@app.route("/api/position/outcome", methods=["POST"])
def api_position_outcome():
    """Attach a user-confirmed outcome and score the archived recommendations."""
    if not TRADE_DIRECTOR_PHASE6_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 6 learning module unavailable"}), 503
    body = request.get_json(silent=True) or {}
    trade_id = str(body.get("trade_id") or "").strip()
    with ACTIVE_POSITION_LOCK:
        if not trade_id:
            trade_id = str(ACTIVE_POSITION.get("phase6_archive_id") or ACTIVE_POSITION.get("trade_id") or "")
        pos = dict(ACTIVE_POSITION)
    if not trade_id:
        return jsonify({"ok": False, "error": "trade_id is required"}), 400
    if td6_get_trade(trade_id) is None and pos:
        try:
            td6_archive_trade(pos, pos.get("phase5_review"))
        except Exception:
            pass
    try:
        result = td6_record_outcome(trade_id, body)
        with ACTIVE_POSITION_LOCK:
            if str(ACTIVE_POSITION.get("trade_id") or "") == trade_id:
                ACTIVE_POSITION["phase6_outcome"] = result
        return jsonify({"ok": True, **result})
    except KeyError:
        return jsonify({"ok": False, "error": "archived trade not found"}), 404
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/position/replay")
def api_position_replay():
    if not TRADE_DIRECTOR_PHASE6_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 6 learning module unavailable"}), 503
    trade_id = str(request.args.get("trade_id") or "").strip()
    if not trade_id:
        with ACTIVE_POSITION_LOCK:
            trade_id = str(ACTIVE_POSITION.get("phase6_archive_id") or ACTIVE_POSITION.get("trade_id") or "")
    trade = td6_get_trade(trade_id) if trade_id else None
    if not trade:
        return jsonify({"ok": False, "error": "trade replay not found"}), 404
    return jsonify({"ok": True, "replay": trade})


@app.route("/api/position/history")
def api_position_history():
    if not TRADE_DIRECTOR_PHASE6_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 6 learning module unavailable"}), 503
    limit = max(1, min(100, int(safe_float(request.args.get("limit"), 20))))
    return jsonify({"ok": True, "trades": td6_trade_history(limit)})


@app.route("/api/position/learning/scorecard")
def api_position_learning_scorecard():
    if not TRADE_DIRECTOR_PHASE6_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 6 learning module unavailable"}), 503
    try:
        return jsonify({"ok": True, "scorecard": td6_scorecard()})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/position/learning/adaptive-profile")
def api_position_learning_adaptive_profile():
    """Return the Phase 7 personalized management profile and current advisory."""
    if not TRADE_DIRECTOR_PHASE6_AVAILABLE or not TRADE_DIRECTOR_PHASE7_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 7 adaptive intelligence unavailable"}), 503
    try:
        profile = td7_build_profile(td6_trade_history(250))
        with ACTIVE_POSITION_LOCK:
            is_open = bool(ACTIVE_POSITION and ACTIVE_POSITION.get("status") == "OPEN")
        guidance = None
        if is_open:
            monitor = monitor_active_position()
            guidance = monitor.get("adaptive_intelligence")
        return jsonify({"ok": True, "profile": profile, "guidance": guidance})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/position/execution-readiness")
def api_position_execution_readiness():
    """Return the Phase 9 broker-neutral preview and risk gate."""
    if not TRADE_DIRECTOR_PHASE9_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 9 execution readiness unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        is_open = bool(ACTIVE_POSITION and ACTIVE_POSITION.get("status") == "OPEN")
        cached = dict(ACTIVE_POSITION.get("phase9_last_readiness") or {})
        audit = list(ACTIVE_POSITION.get("phase9_readiness_audit") or [])[-25:]
    if is_open:
        monitor = monitor_active_position()
        cached = monitor.get("execution_readiness") or cached
    return jsonify({"ok": True, "readiness": cached or None, "audit": audit})


@app.route("/api/position/execution-readiness/decision", methods=["POST"])
def api_position_execution_readiness_decision():
    """Audit preview acknowledgement/cancellation. Never transmit an order."""
    if not TRADE_DIRECTOR_PHASE9_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 9 execution readiness unavailable"}), 503
    body = request.get_json(silent=True) or {}
    decision = str(body.get("decision") or "").upper().strip()
    if decision not in {"ACKNOWLEDGE_PREVIEW", "CANCEL_PREVIEW", "REJECT_PREVIEW"}:
        return jsonify({"ok": False, "error": "decision must be ACKNOWLEDGE_PREVIEW, CANCEL_PREVIEW, or REJECT_PREVIEW"}), 400
    preview_id = str(body.get("preview_id") or "").strip()
    reason = str(body.get("reason") or "").strip()[:500]
    with ACTIVE_POSITION_LOCK:
        readiness = dict(ACTIVE_POSITION.get("phase9_last_readiness") or {})
        current_id = str(readiness.get("preview_id") or "")
        if not current_id:
            return jsonify({"ok": False, "error": "No active Phase 9 preview"}), 409
        if preview_id and preview_id != current_id:
            return jsonify({"ok": False, "error": "Preview is stale; refresh before acknowledging"}), 409
        event = {
            "timestamp": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
            "decision": decision, "preview_id": current_id,
            "policy_action": readiness.get("policy_action"),
            "gate": readiness.get("gate"), "reason": reason,
            "execution_sent": False,
        }
        audit = list(ACTIVE_POSITION.get("phase9_readiness_audit") or [])
        audit.append(event)
        ACTIVE_POSITION["phase9_readiness_audit"] = audit[-100:]
        ACTIVE_POSITION["phase9_last_decision"] = event
    _phase5_record_event({
        "time": now_et().strftime("%H:%M:%S"),
        "timestamp": event["timestamp"], "kind": "PHASE9_PREVIEW_DECISION",
        "recommendation": readiness.get("policy_action"),
        "trade_health": readiness.get("risk", {}).get("trade_health"),
        "confidence": None,
        "summary": f"{decision.replace('_', ' ').title()} for preview {current_id}; no broker order sent.",
        "snapshot": event,
    })
    return jsonify({"ok": True, "decision": event, "execution_enabled": False,
                    "message": "Preview decision recorded. No broker order was sent."})


_TD10_STATES = {"SENDING": "UNKNOWN", "UNKNOWN": "UNKNOWN", "WORKING": "ACCEPTED", "FILLED": "FILLED",
                "CANCELED": "CANCELED", "EXPIRED": "EXPIRED", "REJECTED": "REJECTED",
                "NOT_SENT": "REJECTED", "NOT_FOUND": "REJECTED"}


def _td10_refresh_order() -> None:
    """Copy the order's real state from the ledger into the Phase 10 record."""
    with ACTIVE_POSITION_LOCK:
        record = dict((ACTIVE_POSITION.get("phase10_session") or {}).get("active_order") or {})
    client_order_id = ((record.get("submission") or {}).get("data") or {}).get("client_order_id")
    if not client_order_id:
        return
    try:
        row = _safety_state.ledger().order(client_order_id)
    except Exception as exc:
        print(f"Phase 10 order state unavailable: {type(exc).__name__}: {exc}", flush=True)
        return
    if not row:
        return
    partial = row["status"] == "WORKING" and row["filled_qty"]
    record["state"] = "PARTIALLY_FILLED" if partial else _TD10_STATES[row["status"]]
    record["filled_quantity"] = row["filled_qty"]
    with ACTIVE_POSITION_LOCK:
        ACTIVE_POSITION["phase10_session"] = {"active_order": record}


@app.route("/api/position/execution-control")
def api_position_execution_control():
    """Return Phase 10 state without making a broker request."""
    if not TRADE_DIRECTOR_PHASE10_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 10 execution control unavailable"}), 503
    _td10_refresh_order()
    with ACTIVE_POSITION_LOCK:
        readiness = dict(ACTIVE_POSITION.get("phase9_last_readiness") or {})
        decision = dict(ACTIVE_POSITION.get("phase9_last_decision") or {})
        session = dict(ACTIVE_POSITION.get("phase10_session") or {})
        audit = list(ACTIVE_POSITION.get("phase10_audit") or [])[-50:]
    return jsonify({"ok": True, "control": td10_build_control_status(readiness, decision, session), "audit": audit})


def _td10_paper_mismatch(mode: str) -> str:
    """A closing order must go to the broker that holds the position."""
    paper = _safety_state.paper_trading_enabled()
    if mode == "PAPER" and not paper:
        return "APEX_TD10_MODE is PAPER, but paper trading is off. Set APEX_PAPER_TRADING=true."
    if mode != "PAPER" and paper:
        return "Paper trading is on, so APEX_TD10_MODE must be PAPER."
    return ""


@app.route("/api/position/execution-control/prepare", methods=["POST"])
def api_position_execution_control_prepare():
    """Prepare a closing order for exact user confirmation. Nothing is sent yet.

    E*TRADE holds the contracts against the resting stop, so its own preview can
    only run after that stop is released. That happens on confirmation.
    """
    if not TRADE_DIRECTOR_PHASE10_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 10 execution control unavailable"}), 503
    _td10_refresh_order()
    with ACTIVE_POSITION_LOCK:
        readiness = dict(ACTIVE_POSITION.get("phase9_last_readiness") or {})
        decision = dict(ACTIVE_POSITION.get("phase9_last_decision") or {})
        session = dict(ACTIVE_POSITION.get("phase10_session") or {})
    control = td10_build_control_status(readiness, decision, session)
    if control.get("gate") not in {"READY_TO_PREVIEW", "READY_FOR_PAPER_PREVIEW"}:
        return jsonify({"ok": False, "error": "Execution control is blocked", "control": control}), 409
    try:
        intent = td10_order_intent(readiness)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    mode = td10_execution_mode()
    adapter = TD10ETradeAdapter()
    status = adapter.status().to_dict()
    if mode == "DISABLED":
        return jsonify({"ok": False, "error": "APEX_TD10_MODE is DISABLED"}), 409
    mismatch = _td10_paper_mismatch(mode)
    if mismatch:
        return jsonify({"ok": False, "error": mismatch}), 409
    if mode != "PAPER" and not status.get("data", {}).get("configured"):
        return jsonify({"ok": False, "error": "E*TRADE adapter is not configured", "broker_status": status}), 409
    if mode == "LIVE_CONFIRMATION" and adapter.mode != "production":
        return jsonify({"ok": False, "error": "LIVE_CONFIRMATION requires ETRADE_ENV=production"}), 409
    from engine.execution.osi import canonical as _canonical_osi
    from engine.execution.trade_routes import live_contract
    if not _canonical_osi(intent.osi_key):
        return jsonify({"ok": False, "error": "Set the full option symbol on this position (for example "
                                              "SPXW--260706C07485000) before sending an order."}), 400
    quote = live_contract(intent.osi_key) or {}
    preview_data = {"preview_id": f"PENDING-{readiness.get('preview_id')}", "paper": mode == "PAPER", "estimated_order": intent.to_dict(),
                    "live_bid": quote.get("bid"), "live_ask": quote.get("ask"),
                    "note": "On confirmation APEX releases the resting stop and sells at the live bid."}
    broker_quantity_before = None  # read from E*TRADE when the order is sent
    record = td10_create_order_record(readiness, preview_data, mode)
    record["broker_quantity_before"] = broker_quantity_before
    record["broker_status"] = status
    event = {"timestamp": now_et().strftime("%Y-%m-%d %H:%M:%S ET"), "kind": "PREPARED", "control_id": record["control_id"], "state": record["state"], "mode": mode, "phase9_preview_id": readiness.get("preview_id")}
    with ACTIVE_POSITION_LOCK:
        ACTIVE_POSITION["phase10_session"] = {"active_order": record}
        audit = list(ACTIVE_POSITION.get("phase10_audit") or [])
        audit.append(event)
        ACTIVE_POSITION["phase10_audit"] = audit[-200:]
    _phase5_record_event({"time": now_et().strftime("%H:%M:%S"), "timestamp": event["timestamp"], "kind": "PHASE10_PREPARED", "recommendation": readiness.get("policy_action"), "summary": "Closing order prepared; awaiting exact user confirmation.", "snapshot": event})
    return jsonify({"ok": True, "order": record, "message": "Closing order prepared. No order has been placed."})


@app.route("/api/position/execution-control/confirm", methods=["POST"])
def api_position_execution_control_confirm():
    """Place a previously previewed order after exact confirmation; fail closed."""
    if not TRADE_DIRECTOR_PHASE10_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 10 execution control unavailable"}), 503
    body = request.get_json(silent=True) or {}
    with ACTIVE_POSITION_LOCK:
        readiness = dict(ACTIVE_POSITION.get("phase9_last_readiness") or {})
        session = dict(ACTIVE_POSITION.get("phase10_session") or {})
        record = dict(session.get("active_order") or {})
    valid, reason = td10_validate_confirmation(record, readiness, str(body.get("control_id") or ""), str(body.get("confirmation_token") or ""), str(body.get("confirmation_text") or ""))
    if not valid:
        return jsonify({"ok": False, "error": reason}), 409
    mode = str(record.get("mode") or "DISABLED")
    intent = td10_order_intent(readiness)
    record["state"] = "SUBMITTING"
    record["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    mismatch = _td10_paper_mismatch(mode)
    if mismatch:
        return jsonify({"ok": False, "error": mismatch}), 409
    adapter = TD10ETradeAdapter()
    if mode == "SANDBOX" and adapter.mode != "sandbox":
        return jsonify({"ok": False, "error": "SANDBOX mode requires ETRADE_ENV=sandbox"}), 409
    if mode == "LIVE_CONFIRMATION" and not (adapter.mode == "production" and os.getenv("APEX_TD10_ALLOW_LIVE", "false").lower() == "true"):
        return jsonify({"ok": False, "error": "Live execution is not explicitly armed"}), 409
    from engine.execution.order_manager import manager as _order_manager
    orders = _order_manager()
    if orders is None:
        return jsonify({"ok": False, "error": "Order manager is not running; close this in Power E*TRADE."}), 503
    result = orders.close(intent.osi_key, intent.quantity, fallback_limit=intent.limit_price)
    submission = {"ok": result["ok"], "mode": "paper" if mode == "PAPER" else adapter.mode, "data": result,
                  "errors": [result["error"]] if result.get("error") else []}
    record["broker_quantity_before"] = result.get("held")
    record["state"] = "FILLED" if result.get("status") == "FLAT" else _TD10_STATES.get(result.get("status"), "REJECTED")
    record["submission"] = submission
    record["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    event = {"timestamp": now_et().strftime("%Y-%m-%d %H:%M:%S ET"), "kind": "SUBMITTED" if submission.get("ok") else "REJECTED", "control_id": record.get("control_id"), "state": record.get("state"), "mode": mode}
    with ACTIVE_POSITION_LOCK:
        ACTIVE_POSITION["phase10_session"] = {"active_order": record}
        audit = list(ACTIVE_POSITION.get("phase10_audit") or [])
        audit.append(event)
        ACTIVE_POSITION["phase10_audit"] = audit[-200:]
    _phase5_record_event({"time": now_et().strftime("%H:%M:%S"), "timestamp": event["timestamp"], "kind": "PHASE10_ORDER_STATE", "recommendation": readiness.get("policy_action"), "summary": f"Phase 10 order state: {record.get('state')}.", "snapshot": event})
    code = 200 if submission.get("ok") else 502
    return jsonify({"ok": bool(submission.get("ok")), "order": record, "message": f"Order state: {record.get('state')}"}), code


@app.route("/api/position/execution-control/reconcile", methods=["POST"])
def api_position_execution_control_reconcile():
    """Read broker positions and compare with the expected post-order quantity."""
    if not TRADE_DIRECTOR_PHASE10_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 10 execution control unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        session = dict(ACTIVE_POSITION.get("phase10_session") or {})
        record = dict(session.get("active_order") or {})
    if not record:
        return jsonify({"ok": False, "error": "No Phase 10 order to reconcile"}), 409
    mismatch = _td10_paper_mismatch(str(record.get("mode") or ""))
    if mismatch:
        return jsonify({"ok": False, "error": mismatch}), 409
    from engine.execution.order_manager import manager as _order_manager
    orders = _order_manager()
    if orders is not None:
        orders.sync()
        _td10_refresh_order()
        with ACTIVE_POSITION_LOCK:
            record = dict((ACTIVE_POSITION.get("phase10_session") or {}).get("active_order") or record)
    adapter = orders._adapter() if orders is not None else TD10ETradeAdapter()
    result = adapter.get_positions(adapter.account_id_key)
    if not result.ok:
        return jsonify({"ok": False, "error": "Unable to read broker positions", "broker": result.to_dict()}), 502
    reconciliation = td10_reconcile_position(record, (result.data or {}).get("positions") or [])
    record["reconciliation"] = reconciliation
    # The state comes from E*TRADE's order list. A matching position count alone
    # proves nothing about this order.
    if not reconciliation.get("matched") and record.get("state") not in {"ACCEPTED", "UNKNOWN", "PARTIALLY_FILLED"}:
        record["state"] = "RECONCILIATION_REQUIRED"
    record["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    with ACTIVE_POSITION_LOCK:
        ACTIVE_POSITION["phase10_session"] = {"active_order": record}
    return jsonify({"ok": True, "order": record, "reconciliation": reconciliation})


@app.route("/api/position/session-intelligence")
def api_position_session_intelligence():
    """Return Phase 11 session-level risk, sizing, and performance intelligence."""
    if not TRADE_DIRECTOR_PHASE11_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 11 session intelligence unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        pos = dict(ACTIVE_POSITION)
        cached = dict(ACTIVE_POSITION.get("phase11_last_session") or {})
    monitor = monitor_active_position() if pos.get("status") == "OPEN" else {}
    if monitor.get("session_intelligence"):
        session = monitor["session_intelligence"]
    else:
        history = td6_trade_history(250) if TRADE_DIRECTOR_PHASE6_AVAILABLE else []
        session = td11_build_session_intelligence(pos, monitor, history, now_et().replace(tzinfo=None))
    return jsonify({"ok": True, "session_intelligence": session or cached})


@app.route("/api/position/market-memory")
def api_position_market_memory():
    """Return Phase 12 historical similarity with a fail-soft cached fallback."""
    if not TRADE_DIRECTOR_PHASE12_AVAILABLE:
        return jsonify({"ok": False, "status": "UNAVAILABLE", "error": "Phase 12 market memory unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        pos = dict(ACTIVE_POSITION)
        cached = dict(ACTIVE_POSITION.get("phase12_last_intelligence") or {})
    try:
        monitor = monitor_active_position() if pos.get("status") == "OPEN" else {}
        if monitor.get("market_memory"):
            intelligence = monitor["market_memory"]
        else:
            history = td6_trade_history(250) if TRADE_DIRECTOR_PHASE6_AVAILABLE else []
            session = cached.get("session_intelligence") or {}
            snapshot = td12_build_snapshot(pos, monitor, session, now_et().replace(tzinfo=None))
            intelligence = td12_build_intelligence(snapshot, td12_memory_sessions(500), history)
        _apex65_record_component_health("market_memory", "HEALTHY", detail="Latest evaluation completed.")
        return jsonify({"ok": True, "status": "HEALTHY", "fallback_used": False, "market_memory": intelligence or cached})
    except Exception as exc:
        app.logger.exception("APEX65 market-memory build failed")
        _apex65_record_component_health("market_memory", "DEGRADED" if cached else "FAILED", detail="Build failed; cached fallback used." if cached else "Build failed with no cached fallback.", fallback_used=bool(cached), error_type=type(exc).__name__)
        return jsonify({"ok": bool(cached), "status": "DEGRADED" if cached else "FAILED", "fallback_used": bool(cached),
                        "component": "market_memory", "error_code": "BUILD_FAILED", "error_type": type(exc).__name__,
                        "market_memory": cached}), (200 if cached else 503)


@app.route("/api/position/cross-asset-intelligence")
def api_position_cross_asset_intelligence():
    """Return Phase 13 cross-asset confirmation with a fail-soft cached fallback."""
    if not TRADE_DIRECTOR_PHASE13_AVAILABLE:
        return jsonify({"ok": False, "status": "UNAVAILABLE", "error": "Phase 13 cross-asset intelligence unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        pos = dict(ACTIVE_POSITION)
        cached_result = dict(ACTIVE_POSITION.get("phase13_last_intelligence") or {})
    try:
        monitor = monitor_active_position() if pos.get("status") == "OPEN" else {}
        if monitor.get("cross_asset_intelligence"):
            intelligence = monitor["cross_asset_intelligence"]
        else:
            with STATE_LOCK:
                cached_market = dict(STATE.get("last_result") or {})
            snapshot = td13_build_snapshot(cached_market, monitor)
            history = td12_memory_sessions(500) if TRADE_DIRECTOR_PHASE12_AVAILABLE else []
            intelligence = td13_build_intelligence(snapshot, monitor, history)
        _apex65_record_component_health("cross_asset_intelligence", "HEALTHY", detail="Latest evaluation completed.")
        return jsonify({"ok": True, "status": "HEALTHY", "fallback_used": False, "cross_asset_intelligence": intelligence or cached_result})
    except Exception as exc:
        app.logger.exception("APEX65 cross-asset intelligence build failed")
        _apex65_record_component_health("cross_asset_intelligence", "DEGRADED" if cached_result else "FAILED", detail="Build failed; cached fallback used." if cached_result else "Build failed with no cached fallback.", fallback_used=bool(cached_result), error_type=type(exc).__name__)
        return jsonify({"ok": bool(cached_result), "status": "DEGRADED" if cached_result else "FAILED", "fallback_used": bool(cached_result),
                        "component": "cross_asset_intelligence", "error_code": "BUILD_FAILED", "error_type": type(exc).__name__,
                        "cross_asset_intelligence": cached_result}), (200 if cached_result else 503)




@app.route("/api/position/options-intelligence", methods=["GET", "POST"])
def api_position_options_intelligence():
    if not TRADE_DIRECTOR_PHASE15_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 15 unavailable"}), 503
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        monitor = monitor_active_position()
        data = td15_build_options_intelligence(monitor, body.get("contracts") or [])
        return jsonify({"ok": True, "options_intelligence": data})
    monitor = monitor_active_position()
    data = monitor.get("options_intelligence")
    if not data:
        with ACTIVE_POSITION_LOCK:
            data = dict(ACTIVE_POSITION.get("phase15_last_intelligence") or {})
    return jsonify({"ok": True, "options_intelligence": data})


@app.route("/api/position/execution-desk", methods=["GET", "POST"])
def api_position_execution_desk():
    """Return or evaluate the Phase 16 broker-neutral execution plan."""
    if not TRADE_DIRECTOR_PHASE16_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 16 unavailable"}), 503
    monitor = monitor_active_position()
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        plan = td16_build_execution_plan(monitor, body.get("quote") or {})
        if body.get("order_update") is not None:
            assessment = td16_assess_order_update(plan, body.get("order_update") or {})
            return jsonify({"ok": True, "execution_desk": plan, "order_assessment": assessment})
        return jsonify({"ok": True, "execution_desk": plan})
    data = monitor.get("execution_desk")
    if not data:
        with ACTIVE_POSITION_LOCK:
            data = dict(ACTIVE_POSITION.get("phase16_last_execution_desk") or {})
    return jsonify({"ok": True, "execution_desk": data})

@app.route("/api/position/multi-timeframe-intelligence", methods=["GET", "POST"])
def api_position_multi_timeframe_intelligence():
    """Return or evaluate Phase 17 cached-only timeframe alignment."""
    if not TRADE_DIRECTOR_PHASE17_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 17 unavailable"}), 503
    monitor = monitor_active_position()
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        data = td17_build_multi_timeframe_intelligence(monitor, body.get("timeframes") or body.get("timeframe_data") or {})
        return jsonify({"ok": True, "multi_timeframe_intelligence": data})
    data = monitor.get("multi_timeframe_intelligence")
    if not data:
        with ACTIVE_POSITION_LOCK:
            data = dict(ACTIVE_POSITION.get("phase17_last_multi_timeframe") or {})
    return jsonify({"ok": True, "multi_timeframe_intelligence": data})



@app.route("/api/position/institutional-flow-intelligence", methods=["GET", "POST"])
def api_position_institutional_flow_intelligence():
    """Return or evaluate Phase 18 cached-only institutional flow interpretation."""
    if not TRADE_DIRECTOR_PHASE18_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 18 unavailable"}), 503
    monitor = monitor_active_position()
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        data = td18_build_flow_intelligence(monitor, body.get("flow") or body.get("events") or body.get("flow_data") or [])
        return jsonify({"ok": True, "flow_intelligence": data})
    data = monitor.get("flow_intelligence")
    if not data:
        with ACTIVE_POSITION_LOCK:
            data = dict(ACTIVE_POSITION.get("phase18_last_flow_intelligence") or {})
    return jsonify({"ok": True, "flow_intelligence": data})


@app.route("/api/position/institutional-decision-intelligence", methods=["GET", "POST"])
def api_position_institutional_decision_intelligence():
    """Return or evaluate Phase 19 cached-only institutional decision fusion."""
    if not TRADE_DIRECTOR_PHASE19_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 19 unavailable"}), 503
    monitor = monitor_active_position()
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        context = dict(monitor)
        context.update(body.get("context") or body.get("evidence") or {})
        data = td19_build_decision_intelligence(context)
        return jsonify({"ok": True, "decision_intelligence": data})
    data = monitor.get("decision_intelligence")
    if not data:
        with ACTIVE_POSITION_LOCK:
            data = dict(ACTIVE_POSITION.get("phase19_last_decision_intelligence") or {})
    return jsonify({"ok": True, "decision_intelligence": data})

@app.route("/api/position/institutional-decision-engine", methods=["GET", "POST"])
def api_position_institutional_decision_engine():
    """Return or evaluate Phase 20 governed institutional decision lifecycle."""
    if not TRADE_DIRECTOR_PHASE20_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 20 unavailable"}), 503
    monitor = monitor_active_position()
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        context = dict(monitor)
        context.update(body.get("context") or body.get("evidence") or {})
        prior = body.get("prior") or {}
        data = td20_build_institutional_decision_engine(context, prior)
        return jsonify({"ok": True, "institutional_decision_engine": data})
    data = monitor.get("institutional_decision_engine")
    if not data:
        with ACTIVE_POSITION_LOCK:
            data = dict(ACTIVE_POSITION.get("phase20_last_decision_engine") or {})
    return jsonify({"ok": True, "institutional_decision_engine": data})



@app.route("/api/position/trade-lifecycle", methods=["GET", "POST"])
def api_position_trade_lifecycle():
    """Return or evaluate Phase 21 integrated trade lifecycle management."""
    if not TRADE_DIRECTOR_PHASE21_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 21 unavailable"}), 503
    monitor = monitor_active_position()
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        context = dict(monitor)
        context.update(body.get("context") or body.get("evidence") or {})
        prior = body.get("prior") or {}
        data = td21_build_trade_lifecycle(context, prior)
        return jsonify({"ok": True, "trade_lifecycle": data})
    data = monitor.get("trade_lifecycle")
    if not data:
        with ACTIVE_POSITION_LOCK:
            data = dict(ACTIVE_POSITION.get("phase21_last_trade_lifecycle") or {})
    return jsonify({"ok": True, "trade_lifecycle": data})

@app.route("/api/position/institutional-learning", methods=["GET", "POST"])
def api_position_institutional_learning():
    """Return Phase 22 learning intelligence or archive a confirmed outcome."""
    if not TRADE_DIRECTOR_PHASE22_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 22 unavailable"}), 503
    monitor = monitor_active_position()
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        action = str(body.get("action") or "ARCHIVE_OUTCOME").upper()
        if action == "ARCHIVE_OUTCOME":
            context = dict(monitor)
            context.update(body.get("context") or body.get("evidence") or {})
            outcome = body.get("outcome") or {}
            if not outcome:
                return jsonify({"ok": False, "error": "A user-confirmed outcome is required"}), 400
            archived = td22_archive_learning_record(context, outcome)
            intelligence = td22_build_learning_intelligence(context)
            return jsonify({"ok": True, "archived": archived, "institutional_learning": intelligence})
        if action == "EVALUATE":
            context = dict(monitor)
            context.update(body.get("context") or body.get("evidence") or {})
            return jsonify({"ok": True, "institutional_learning": td22_build_learning_intelligence(context)})
        return jsonify({"ok": False, "error": "Unsupported Phase 22 action"}), 400
    data = monitor.get("institutional_learning")
    if not data:
        with ACTIVE_POSITION_LOCK:
            data = dict(ACTIVE_POSITION.get("phase22_last_learning") or {})
    if not data:
        data = td22_build_learning_intelligence(monitor)
    return jsonify({"ok": True, "institutional_learning": data})


@app.route("/api/position/institutional-learning/history")
def api_position_institutional_learning_history():
    if not TRADE_DIRECTOR_PHASE22_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 22 unavailable"}), 503
    try:
        limit = int(request.args.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    return jsonify({"ok": True, "trades": td22_learning_history(limit)})


@app.route("/api/position/replay-laboratory", methods=["GET", "POST"])
def api_position_replay_laboratory():
    """Return Phase 23 replay laboratory or reconstruct a selected archived case."""
    if not TRADE_DIRECTOR_PHASE23_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 23 unavailable"}), 503
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        trade_id = str(body.get("trade_id") or "").strip()
        record = body.get("record")
        if not trade_id and not record:
            return jsonify({"ok": False, "error": "trade_id or archived record is required"}), 400
        case = td23_build_replay_case(trade_id or None, record=record)
        return jsonify({"ok": bool(case.get("ok")), "replay_case": case}), (200 if case.get("ok") else 404)
    trade_id = str(request.args.get("trade_id") or "").strip() or None
    return jsonify({"ok": True, "replay_laboratory": td23_build_replay_lab(trade_id)})


@app.route("/api/position/replay-laboratory/library")
def api_position_replay_laboratory_library():
    if not TRADE_DIRECTOR_PHASE23_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 23 unavailable"}), 503
    try:
        limit = int(request.args.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    return jsonify({"ok": True, "cases": td23_replay_library(limit)})


@app.route("/api/position/policy-governance", methods=["GET", "POST"])
def api_position_policy_governance():
    """Return Phase 24 policy governance or evaluate one review-only proposal."""
    if not TRADE_DIRECTOR_PHASE24_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 24 unavailable"}), 503
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        action = str(body.get("action") or "EVALUATE_PROPOSAL").upper()
        if action != "EVALUATE_PROPOSAL":
            return jsonify({"ok": False, "error": "Unsupported Phase 24 action"}), 400
        proposal = body.get("proposal") or {}
        if not proposal:
            return jsonify({"ok": False, "error": "proposal is required"}), 400
        try:
            minimum_samples = int(body.get("minimum_samples") or 20)
        except (TypeError, ValueError):
            minimum_samples = 20
        return jsonify({"ok": True, "proposal": td24_evaluate_policy_proposal(proposal, minimum_samples=minimum_samples)})
    with ACTIVE_POSITION_LOCK:
        cached = dict(ACTIVE_POSITION.get("phase24_last_policy_governance") or {})
    if cached:
        return jsonify({"ok": True, "policy_governance": cached})
    return jsonify({"ok": True, "policy_governance": td24_build_policy_governance({})})


@app.route("/api/position/shadow-validation", methods=["GET", "POST"])
def api_position_shadow_validation():
    """Return Phase 25 shadow-validation results or evaluate a supplied trial."""
    if not TRADE_DIRECTOR_PHASE25_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 25 unavailable"}), 503
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        if str(body.get("action") or "EVALUATE_TRIAL").upper() != "EVALUATE_TRIAL":
            return jsonify({"ok": False, "error": "Unsupported Phase 25 action"}), 400
        proposal = body.get("proposal") or {}
        if not proposal:
            return jsonify({"ok": False, "error": "proposal is required"}), 400
        try: minimum_cases = int(body.get("minimum_cases") or 20)
        except (TypeError, ValueError): minimum_cases = 20
        records = body.get("records")
        trial = td25_evaluate_shadow_trial(proposal, records, minimum_cases=minimum_cases)
        return jsonify({"ok": True, "shadow_trial": trial})
    with ACTIVE_POSITION_LOCK:
        cached = dict(ACTIVE_POSITION.get("phase25_last_shadow_validation") or {})
    return jsonify({"ok": True, "shadow_validation": cached or td25_build_shadow_validation({})})


@app.route("/api/command-center/system-health")
def api_command_center_system_health():
    if not TRADE_DIRECTOR_PHASE26_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 26 unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        cached = dict(ACTIVE_POSITION.get("phase26_last_command_center") or {})
    center = cached or td26_build_command_center({})
    return jsonify({"ok": True, "system_health": center.get("system_health"), "system_confidence_index": center.get("system_confidence_index"), "system_state": center.get("system_state")})


@app.route("/api/command-center/performance")
def api_command_center_performance():
    if not TRADE_DIRECTOR_PHASE26_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 26 unavailable"}), 503
    return jsonify({"ok": True, "performance": td26_build_performance_scorecards()})


@app.route("/api/command-center/scorecards")
def api_command_center_scorecards():
    if not TRADE_DIRECTOR_PHASE26_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 26 unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        cached = dict(ACTIVE_POSITION.get("phase26_last_command_center") or {})
    return jsonify({"ok": True, "command_center": cached or td26_build_command_center({})})


@app.route("/api/command-center/diagnostics", methods=["POST"])
def api_command_center_diagnostics():
    if not TRADE_DIRECTOR_PHASE26_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 26 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    context = body.get("context") or {}
    records = body.get("records")
    return jsonify({"ok": True, "command_center": td26_build_command_center(context, records)})


@app.route("/api/change-control/status")
def api_change_control_status():
    if not TRADE_DIRECTOR_PHASE27_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 27 unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        cached = dict(ACTIVE_POSITION.get("phase27_last_change_control") or {})
        context = dict(ACTIVE_POSITION)
    return jsonify({"ok": True, "change_control": cached or td27_build_change_control(context)})


@app.route("/api/change-control/history")
def api_change_control_history():
    if not TRADE_DIRECTOR_PHASE27_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 27 unavailable"}), 503
    try:
        limit = int(request.args.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    status = str(request.args.get("status") or "").strip() or None
    return jsonify({"ok": True, "changes": td27_change_history(limit, status)})


@app.route("/api/change-control/change/<change_id>")
def api_change_control_change(change_id):
    if not TRADE_DIRECTOR_PHASE27_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 27 unavailable"}), 503
    item = td27_get_change(change_id)
    return jsonify({"ok": bool(item), "change": item}), (200 if item else 404)


@app.route("/api/change-control/propose", methods=["POST"])
def api_change_control_propose():
    if not TRADE_DIRECTOR_PHASE27_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 27 unavailable"}), 503
    try:
        item = td27_propose_change(request.get_json(silent=True) or {})
        return jsonify({"ok": True, "change": item}), 201
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/change-control/validate", methods=["POST"])
def api_change_control_validate():
    if not TRADE_DIRECTOR_PHASE27_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 27 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    try:
        item = td27_validate_change(str(body.get("change_id") or ""), body.get("evidence") or {}, str(body.get("actor") or ""))
        return jsonify({"ok": True, "change": item})
    except KeyError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 404
    except (TypeError, ValueError) as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.route("/api/change-control/review", methods=["POST"])
def api_change_control_review():
    if not TRADE_DIRECTOR_PHASE27_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 27 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    try:
        item = td27_review_change(str(body.get("change_id") or ""), str(body.get("decision") or ""),
                                  str(body.get("reviewer") or ""), str(body.get("reason") or ""))
        return jsonify({"ok": True, "change": item})
    except KeyError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 409


@app.route("/api/change-control/integrity", methods=["GET", "POST"])
def api_change_control_integrity():
    if not TRADE_DIRECTOR_PHASE27_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 27 unavailable"}), 503
    body = request.get_json(silent=True) or {} if request.method == "POST" else {}
    change_id = str(body.get("change_id") or request.args.get("change_id") or "").strip() or None
    return jsonify({"ok": True, "integrity": td27_verify_change_integrity(change_id)})


@app.route("/api/lineage/event/<lineage_id>")
def api_lineage_event(lineage_id):
    if not TRADE_DIRECTOR_PHASE28_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 28 unavailable"}), 503
    event = td28_get_lineage_event(lineage_id)
    return jsonify({"ok": bool(event), "event": event}), (200 if event else 404)


@app.route("/api/lineage/decision/<trade_id>")
def api_lineage_decision(trade_id):
    if not TRADE_DIRECTOR_PHASE28_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 28 unavailable"}), 503
    events = td28_lineage_history(1000, trade_id)
    return jsonify({"ok": True, "trade_id": trade_id, "events": events, "event_count": len(events)})


@app.route("/api/lineage/tree/<trade_id>")
def api_lineage_tree(trade_id):
    if not TRADE_DIRECTOR_PHASE28_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 28 unavailable"}), 503
    return jsonify({"ok": True, "lineage_tree": td28_lineage_tree(trade_id)})


@app.route("/api/lineage/integrity")
def api_lineage_integrity():
    if not TRADE_DIRECTOR_PHASE28_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 28 unavailable"}), 503
    return jsonify({"ok": True, "integrity": td28_verify_integrity("API")})


@app.route("/api/lineage/history")
def api_lineage_history():
    if not TRADE_DIRECTOR_PHASE28_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 28 unavailable"}), 503
    try:
        limit = int(request.args.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    trade_id = str(request.args.get("trade_id") or "").strip() or None
    return jsonify({"ok": True, "events": td28_lineage_history(limit, trade_id)})


@app.route("/api/lineage/verify", methods=["POST"])
def api_lineage_verify():
    if not TRADE_DIRECTOR_PHASE28_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 28 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    return jsonify({"ok": True, "integrity": td28_verify_integrity(str(body.get("scope") or "API"))})


@app.route("/api/lineage/export", methods=["POST"])
def api_lineage_export():
    if not TRADE_DIRECTOR_PHASE28_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 28 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    trade_id = str(body.get("trade_id") or "").strip() or None
    return jsonify({"ok": True, "lineage_export": td28_export_lineage(trade_id)})


@app.route("/api/lineage/register", methods=["POST"])
def api_lineage_register():
    if not TRADE_DIRECTOR_PHASE28_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 28 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    payload = body.get("payload")
    if not isinstance(payload, dict):
        return jsonify({"ok": False, "error": "payload object is required"}), 400
    event = td28_record_lineage_event(payload, event_type=str(body.get("event_type") or "MANUAL_AUDIT_EVENT"),
        entity_type=str(body.get("entity_type") or "AUDIT_EVENT"), entity_id=body.get("entity_id"),
        trade_id=body.get("trade_id"), phase=str(body.get("phase") or ""), engine_name=str(body.get("engine_name") or ""),
        engine_version=str(body.get("engine_version") or ""), source_system=str(body.get("source_system") or "APEX"),
        dataset_version=str(body.get("dataset_version") or ""), parent_ids=body.get("parent_ids") or [])
    return jsonify({"ok": True, "event": event}), 201


@app.route("/api/portfolio/allocation", methods=["GET", "POST"])
def api_portfolio_allocation():
    if not TRADE_DIRECTOR_PHASE29_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 29 unavailable"}), 503
    body = request.get_json(silent=True) or {} if request.method == "POST" else {}
    if request.method == "GET":
        with ACTIVE_POSITION_LOCK:
            cached = dict(ACTIVE_POSITION.get("phase29_last_portfolio_allocation") or {})
            context = dict(ACTIVE_POSITION)
        allocation = cached or td29_build_portfolio_allocation(context)
    else:
        context = body.get("context") if isinstance(body.get("context"), dict) else body
        allocation = td29_build_portfolio_allocation(context)
    return jsonify({"ok": True, "portfolio_allocation": allocation})


@app.route("/api/portfolio/stress-test", methods=["POST"])
def api_portfolio_stress_test():
    if not TRADE_DIRECTOR_PHASE29_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 29 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    context = body.get("context") if isinstance(body.get("context"), dict) else body
    shocks = body.get("shocks") if isinstance(body.get("shocks"), list) else None
    return jsonify({"ok": True, "stress_test": td29_build_portfolio_stress_test(context, shocks)})


@app.route("/api/execution-certification/status", methods=["GET"])
def api_execution_certification_status():
    if not TRADE_DIRECTOR_PHASE30_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 30 unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        cached = dict(ACTIVE_POSITION.get("phase30_last_execution_certification") or {})
        context = dict(ACTIVE_POSITION)
    return jsonify({"ok": True, "execution_certification": cached or td30_build_execution_certification(context)})


@app.route("/api/execution-certification/checks", methods=["GET"])
def api_execution_certification_checks():
    response = api_execution_certification_status()
    return response


@app.route("/api/execution-certification/broker-health", methods=["GET"])
def api_execution_certification_broker_health():
    if not TRADE_DIRECTOR_PHASE30_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 30 unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        context = dict(ACTIVE_POSITION)
    cert = td30_build_execution_certification(context)
    return jsonify({"ok": True, "broker_health": cert.get("broker_health")})


@app.route("/api/execution-certification/reconciliation", methods=["GET"])
def api_execution_certification_reconciliation():
    if not TRADE_DIRECTOR_PHASE30_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 30 unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        context = dict(ACTIVE_POSITION)
    cert = td30_build_execution_certification(context)
    return jsonify({"ok": True, "reconciliation": cert.get("reconciliation")})


@app.route("/api/execution-certification/readiness", methods=["GET"])
def api_execution_certification_readiness():
    return api_execution_certification_status()


@app.route("/api/execution-certification/run", methods=["POST"])
def api_execution_certification_run():
    if not TRADE_DIRECTOR_PHASE30_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 30 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    context = body.get("context") if isinstance(body.get("context"), dict) else body
    return jsonify({"ok": True, "execution_certification": td30_build_execution_certification(context)})


@app.route("/api/execution-certification/preview", methods=["POST"])
def api_execution_certification_preview():
    if not TRADE_DIRECTOR_PHASE30_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 30 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    context = body.get("context") if isinstance(body.get("context"), dict) else body
    result = td30_preview_order(context)
    return jsonify(result), (200 if result.get("ok") else 409)


@app.route("/api/execution-certification/confirm", methods=["POST"])
def api_execution_certification_confirm():
    if not TRADE_DIRECTOR_PHASE30_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 30 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    result = td30_confirm_preview(str(body.get("preview_id") or ""), str(body.get("confirmation_text") or ""))
    return jsonify(result), (200 if result.get("ok") else 409)


@app.route("/api/execution-certification/cancel", methods=["POST"])
def api_execution_certification_cancel():
    if not TRADE_DIRECTOR_PHASE30_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 30 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    result = td30_cancel_preview(str(body.get("preview_id") or ""))
    return jsonify(result), (200 if result.get("ok") else 404)


@app.route("/api/execution-certification/reconcile", methods=["POST"])
def api_execution_certification_reconcile():
    if not TRADE_DIRECTOR_PHASE30_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 30 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    context = body.get("context") if isinstance(body.get("context"), dict) else body
    return jsonify({"ok": True, "reconciliation": td30_reconcile_execution(context)})


@app.route("/api/execution-certification/kill-switch", methods=["POST"])
def api_execution_certification_kill_switch():
    if not TRADE_DIRECTOR_PHASE30_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 30 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    if "active" not in body:
        return jsonify({"ok": False, "error": "active boolean is required"}), 400
    # bool("false") is True, so a text value used to switch the wrong way.
    if not isinstance(body["active"], bool):
        return jsonify({"ok": False, "error": "active must be true or false"}), 400
    switch = td30_set_kill_switch(body["active"], str(body.get("reason") or "MANUAL"), str(body.get("scope") or "GLOBAL"))
    saved = bool(switch.get("persisted"))
    return jsonify({"ok": saved, "kill_switch": switch,
                    **({} if saved else {"error": "The change could not be saved to disk."})}), (200 if saved else 503)


@app.route("/api/evidence/status", methods=["GET"])
def api_evidence_status():
    if not TRADE_DIRECTOR_PHASE31_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 31 unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        cached = dict(ACTIVE_POSITION.get("phase31_last_institutional_evidence") or {})
        context = dict(ACTIVE_POSITION)
    return jsonify({"ok": True, "institutional_evidence": cached or td31_build_institutional_evidence(context, auto_capture=False)})


@app.route("/api/evidence/decisions", methods=["GET"])
def api_evidence_decisions():
    if not TRADE_DIRECTOR_PHASE31_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 31 unavailable"}), 503
    try:
        limit = int(request.args.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    return jsonify({"ok": True, "decisions": td31_list_decisions(limit)})


@app.route("/api/evidence/decision/<decision_id>", methods=["GET"])
def api_evidence_decision(decision_id):
    if not TRADE_DIRECTOR_PHASE31_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 31 unavailable"}), 503
    item = td31_get_decision(decision_id)
    return jsonify({"ok": bool(item), "decision": item}), (200 if item else 404)


@app.route("/api/evidence/capture", methods=["POST"])
def api_evidence_capture():
    if not TRADE_DIRECTOR_PHASE31_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 31 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    context = body.get("context") if isinstance(body.get("context"), dict) else body
    result = td31_capture_decision(context, force=bool(body.get("force", False)))
    return jsonify(result), (201 if result.get("captured") else 409)


@app.route("/api/evidence/grade", methods=["POST"])
def api_evidence_grade():
    if not TRADE_DIRECTOR_PHASE31_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 31 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    decision_id = str(body.get("decision_id") or "").strip()
    bars = body.get("bars")
    if not decision_id or not isinstance(bars, list):
        return jsonify({"ok": False, "error": "decision_id and bars[] are required"}), 400
    try:
        result = td31_grade_decision(decision_id, bars, method=str(body.get("method") or "SPX_BARS"))
    except KeyError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify(result)


@app.route("/api/evidence/calibration", methods=["GET"])
def api_evidence_calibration():
    if not TRADE_DIRECTOR_PHASE31_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 31 unavailable"}), 503
    return jsonify({"ok": True, "calibration": td31_calibration_summary()})


@app.route("/api/evidence/integrity", methods=["GET"])
def api_evidence_integrity():
    if not TRADE_DIRECTOR_PHASE31_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 31 unavailable"}), 503
    integrity = td31_verify_evidence_integrity()
    return jsonify({"ok": integrity.get("status") == "VERIFIED", "integrity": integrity})


@app.route("/api/performance-calibration/status", methods=["GET"])
def api_performance_calibration_status():
    if not TRADE_DIRECTOR_PHASE32_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 32 unavailable"}), 503
    return jsonify({"ok": True, "performance_calibration": td32_build_performance_calibration_center()})


@app.route("/api/performance-calibration/performance", methods=["GET"])
def api_performance_calibration_performance():
    if not TRADE_DIRECTOR_PHASE32_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 32 unavailable"}), 503
    return jsonify({"ok": True, "performance": td32_performance_summary()})


@app.route("/api/performance-calibration/calibration", methods=["GET"])
def api_performance_calibration_calibration():
    if not TRADE_DIRECTOR_PHASE32_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 32 unavailable"}), 503
    return jsonify({"ok": True, "calibration": td32_confidence_reliability()})


@app.route("/api/performance-calibration/attribution", methods=["GET"])
def api_performance_calibration_attribution():
    if not TRADE_DIRECTOR_PHASE32_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 32 unavailable"}), 503
    return jsonify({"ok": True, "engine_attribution": td32_engine_attribution()})


@app.route("/api/performance-calibration/ledger", methods=["GET"])
def api_performance_calibration_ledger():
    if not TRADE_DIRECTOR_PHASE32_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 32 unavailable"}), 503
    return jsonify({"ok": True, "ledger": td32_decision_ledger(
        limit=request.args.get("limit", 100, type=int),
        direction=request.args.get("direction"), grade=request.args.get("grade"))})


@app.route("/api/trade-function-router", methods=["GET", "POST"])
def api_trade_function_router():
    if not TRADE_DIRECTOR_PHASE35_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 35 unavailable"}), 503
    body = request.get_json(silent=True) or {} if request.method == "POST" else {}
    evidence = body.get("evidence") or {
        "gamma_regime": request.args.get("gamma_regime"),
        "auction_state": request.args.get("auction_state"),
        "flow_state": request.args.get("flow_state"),
        "volatility_regime": request.args.get("volatility_regime"),
        "trend_persistence": request.args.get("trend_persistence"),
        "liquidity_state": request.args.get("liquidity_state"),
        "event_risk": request.args.get("event_risk"),
        "structure_score": request.args.get("structure_score", type=float),
        "flow_score": request.args.get("flow_score", type=float),
        "dealer_score": request.args.get("dealer_score", type=float),
        "higher_timeframe_score": request.args.get("higher_timeframe_score", type=float),
        "fundamental_score": request.args.get("fundamental_score", type=float),
        "daily_confirmation": request.args.get("daily_confirmation", "false").lower() == "true",
        "catalyst_context_available": request.args.get("catalyst_context_available", "false").lower() == "true",
        "secular_thesis_available": request.args.get("secular_thesis_available", "false").lower() == "true",
        "valuation_context_available": request.args.get("valuation_context_available", "false").lower() == "true",
    }
    selected = body.get("selected_function") or request.args.get("selected_function")
    return jsonify({"ok": True, "trade_function_router": td35_build_trade_function_router(evidence, selected)})


@app.route("/api/session-allocation", methods=["GET"])
def api_session_allocation():
    if not TRADE_DIRECTOR_PHASE34_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 34 unavailable"}), 503
    router = None
    if TRADE_DIRECTOR_PHASE35_AVAILABLE:
        evidence = {
            "gamma_regime": request.args.get("gamma_regime"),
            "auction_state": request.args.get("auction_state"),
            "flow_state": request.args.get("flow_state"),
            "volatility_regime": request.args.get("volatility_regime"),
            "trend_persistence": request.args.get("trend_persistence"),
            "liquidity_state": request.args.get("liquidity_state"),
            "structure_score": request.args.get("structure_score", type=float),
            "flow_score": request.args.get("flow_score", type=float),
            "dealer_score": request.args.get("dealer_score", type=float),
            "higher_timeframe_score": request.args.get("higher_timeframe_score", type=float),
            "fundamental_score": request.args.get("fundamental_score", type=float),
        }
        router = td35_build_trade_function_router(evidence, request.args.get("selected_function"))
    selected = (router or {}).get("selected_function") or {}
    explicit_grade = request.args.get("style_fit_grade")
    explicit_score = request.args.get("style_fit_score", type=float)
    allocation = td34_build_session_allocation(
        environment_quality=request.args.get("environment_quality", "UNKNOWN"),
        trade_function=request.args.get("selected_function") or selected.get("function") or "QUICK_SCALP",
        style_fit_grade=explicit_grade or selected.get("style_fit_grade") or "UNRATED",
        style_fit_score=explicit_score if explicit_score is not None else (selected.get("style_fit_score") or 0.0),
        daily_risk_budget=request.args.get("daily_risk_budget", 2000.0, type=float),
        remaining_risk_budget=request.args.get("remaining_risk_budget", type=float),
        estimated_risk_per_contract=request.args.get("risk_per_contract", 0.0, type=float),
        consecutive_losses=request.args.get("consecutive_losses", 0, type=int),
    )
    return jsonify({"ok": True, "session_allocation": allocation, "trade_function_router": router})


@app.route("/api/session-allocation/reset", methods=["POST"])
def api_session_allocation_reset():
    if not TRADE_DIRECTOR_PHASE34_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 34 unavailable"}), 503
    return jsonify(td34_reset_session())


@app.route("/api/position/momentum-lifecycle", methods=["GET", "POST"])
def api_position_momentum_lifecycle():
    if not TRADE_DIRECTOR_PHASE36_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 36 unavailable"}), 503
    body = request.get_json(silent=True) or {} if request.method == "POST" else {}
    with ACTIVE_POSITION_LOCK:
        position = dict(ACTIVE_POSITION)
    current = body.get("current_premium", position.get("option_current_price"))
    result = td36_build_momentum_lifecycle(
        position=position, current_premium=current,
        profit_expansion_target=body.get("profit_expansion_target", position.get("premium_profit_target", 2.0)),
        adverse_exit_threshold=body.get("adverse_exit_threshold", position.get("premium_adverse_exit", 2.5)),
        momentum_state=str(body.get("momentum_state") or "UNKNOWN"),
        entry_quality=position.get("entry_quality"),
    )
    return jsonify({"ok": True, "momentum_lifecycle": result})


@app.route("/api/entry-quality", methods=["POST"])
def api_entry_quality():
    if not TRADE_DIRECTOR_PHASE36_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 36 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    return jsonify({"ok": True, "entry_quality": td36_compute_entry_quality(body.get("evidence") or body)})


@app.route("/api/mobile-momentum-alerts/status", methods=["GET"])
def api_mobile_momentum_alerts_status():
    if not TRADE_DIRECTOR_PHASE37_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 37 unavailable"}), 503
    return jsonify({"ok": True, "mobile_momentum_alerts": td37_mobile_alert_status(request.args.get("limit", 25, type=int))})


@app.route("/api/mobile-momentum-alerts/evaluate", methods=["POST"])
def api_mobile_momentum_alerts_evaluate():
    if not TRADE_DIRECTOR_PHASE37_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 37 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    force = bool(body.pop("force", False))
    result = td37_dispatch_mobile_alert(body, send_telegram, force=force)
    return jsonify(result), (200 if result.get("ok") or result.get("suppressed") else 502)


@app.route("/api/mobile-momentum-alerts/test", methods=["POST"])
def api_mobile_momentum_alerts_test():
    if not TRADE_DIRECTOR_PHASE37_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 37 unavailable"}), 503
    payload = {
        "market_open": True, "data_fresh": True, "risk_eligible": True, "spread_ok": True,
        "direction": "CALL", "confidence": 90, "trigger_state": "WAITING",
        "entry_quality": {"entry_quality_score": 95, "entry_quality_grade": "A+"},
        "trade_function_router": {"selected_function": {"function": "MOMENTUM_BURST"}},
        "trigger_level": "TEST ONLY", "assistant_url": request.host_url.rstrip("/") + "/assistant",
    }
    result = td37_dispatch_mobile_alert(payload, send_telegram, force=True)
    result["test_only"] = True
    return jsonify(result), (200 if result.get("ok") else 502)


@app.route("/api/subminute-execution/evaluate", methods=["POST"])
def api_subminute_execution_evaluate():
    if not TRADE_DIRECTOR_PHASE39_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 39 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    with ACTIVE_POSITION_LOCK:
        active_position = dict(ACTIVE_POSITION)
    result = td39_evaluate_subminute_execution(
        setup=body.get("setup") or {},
        bars_15s=body.get("bars_15s") or [],
        bars_30s=body.get("bars_30s") or [],
        position=body.get("position") or active_position,
        current_premium=body.get("current_premium"),
    )
    return jsonify({"ok": True, "subminute_execution": result})


@app.route("/api/institutional-intent/status", methods=["GET"])
def api_institutional_intent_status():
    if not TRADE_DIRECTOR_PHASE38_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 38 unavailable"}), 503
    return jsonify({"ok": True, "institutional_intent": td38_institutional_intent_status(request.args.get("limit", 25, type=int))})


@app.route("/api/institutional-intent/evaluate", methods=["POST"])
def api_institutional_intent_evaluate():
    if not TRADE_DIRECTOR_PHASE38_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 38 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    order = body.get("order") or body
    context = body.get("context") or {}
    trade_function = body.get("trade_function") or "MOMENTUM_BURST"
    return jsonify({"ok": True, "institutional_intent": td38_evaluate_large_order(order, context, trade_function=trade_function)})


@app.route("/api/institutional-intent/batch", methods=["POST"])
def api_institutional_intent_batch():
    if not TRADE_DIRECTOR_PHASE38_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 38 unavailable"}), 503
    body = request.get_json(silent=True) or {}
    return jsonify({"ok": True, "institutional_intent": td38_evaluate_order_batch(
        body.get("orders") or [], body.get("context") or {},
        trade_function=body.get("trade_function") or "MOMENTUM_BURST"
    )})


@app.route("/api/position/strategy-orchestration")
def api_position_strategy_orchestration():
    """Return Phase 14 orchestration with isolation from Phase 13/build failures."""
    if not TRADE_DIRECTOR_PHASE14_AVAILABLE:
        return jsonify({"ok": False, "status": "UNAVAILABLE", "error": "Phase 14 strategy orchestration unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        pos = dict(ACTIVE_POSITION)
        cached = dict(ACTIVE_POSITION.get("phase14_last_orchestration") or {})
    try:
        monitor = monitor_active_position() if pos.get("status") == "OPEN" else {}
        if monitor.get("strategy_orchestration"):
            orchestration = monitor["strategy_orchestration"]
        else:
            if TRADE_DIRECTOR_PHASE13_AVAILABLE:
                try:
                    with STATE_LOCK:
                        cached_market = dict(STATE.get("last_result") or {})
                    snapshot = td13_build_snapshot(cached_market, monitor)
                    history_sessions = td12_memory_sessions(500) if TRADE_DIRECTOR_PHASE12_AVAILABLE else []
                    monitor["cross_asset_intelligence"] = td13_build_intelligence(snapshot, monitor, history_sessions)
                except Exception:
                    app.logger.exception("APEX65 Phase 13 enrichment failed inside strategy orchestration")
            trade_history = td6_trade_history(500) if TRADE_DIRECTOR_PHASE6_AVAILABLE else []
            orchestration = td14_build_orchestration(monitor, trade_history)
        _apex65_record_component_health("strategy_orchestration", "HEALTHY", detail="Latest evaluation completed.")
        return jsonify({"ok": True, "status": "HEALTHY", "fallback_used": False, "strategy_orchestration": orchestration or cached})
    except Exception as exc:
        app.logger.exception("APEX65 strategy orchestration build failed")
        _apex65_record_component_health("strategy_orchestration", "DEGRADED" if cached else "FAILED", detail="Build failed; cached fallback used." if cached else "Build failed with no cached fallback.", fallback_used=bool(cached), error_type=type(exc).__name__)
        return jsonify({"ok": bool(cached), "status": "DEGRADED" if cached else "FAILED", "fallback_used": bool(cached),
                        "component": "strategy_orchestration", "error_code": "BUILD_FAILED", "error_type": type(exc).__name__,
                        "strategy_orchestration": cached}), (200 if cached else 503)


@app.route("/api/position/market-memory/archive", methods=["POST"])
def api_position_market_memory_archive():
    """Archive the current session snapshot; lazy local persistence only."""
    if not TRADE_DIRECTOR_PHASE12_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 12 market memory unavailable"}), 503
    payload = request.get_json(silent=True) or {}
    with ACTIVE_POSITION_LOCK:
        pos = dict(ACTIVE_POSITION)
    monitor = monitor_active_position() if pos.get("status") == "OPEN" else {}
    snapshot = payload.get("snapshot") or td12_build_snapshot(pos, monitor, monitor.get("session_intelligence"), now_et().replace(tzinfo=None))
    archived = td12_archive_session(dict(snapshot), payload.get("outcome"), str(payload.get("source") or "MANUAL"))
    return jsonify({"ok": True, "archived": archived})


@app.route("/api/position/market-memory/replay")
def api_position_market_memory_replay():
    """Return a stored Phase 12 session without future-data enrichment."""
    if not TRADE_DIRECTOR_PHASE12_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 12 market memory unavailable"}), 503
    session_id = str(request.args.get("session_id") or "").strip()
    rows = td12_memory_sessions(1000)
    row = next((x for x in rows if x.get("session_id") == session_id), None) if session_id else (rows[0] if rows else None)
    if not row:
        return jsonify({"ok": False, "error": "No archived market-memory session found"}), 404
    return jsonify({"ok": True, "replay": row, "lookahead_protection": True})


@app.route("/api/position/market-memory/missed-opportunity", methods=["GET", "POST"])
def api_position_market_memory_missed_opportunity():
    """Record or list opportunities intentionally passed by the trader."""
    if not TRADE_DIRECTOR_PHASE12_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 12 market memory unavailable"}), 503
    if request.method == "POST":
        payload = request.get_json(silent=True) or {}
        if not payload.get("setup") and not payload.get("opportunity"):
            return jsonify({"ok": False, "error": "setup or opportunity is required"}), 400
        return jsonify({"ok": True, "record": td12_record_missed(payload)})
    return jsonify({"ok": True, "opportunities": td12_missed_opportunities(request.args.get("limit", 50))})


@app.route("/api/position/policy")
def api_position_policy():
    """Return the current Phase 8 policy without executing any order."""
    if not TRADE_DIRECTOR_PHASE8_AVAILABLE:
        return jsonify({"ok": False, "error": "Phase 8 policy engine unavailable"}), 503
    with ACTIVE_POSITION_LOCK:
        is_open = bool(ACTIVE_POSITION and ACTIVE_POSITION.get("status") == "OPEN")
        last_policy = dict(ACTIVE_POSITION.get("phase8_last_policy") or {})
        audit = list(ACTIVE_POSITION.get("phase8_policy_audit") or [])[-20:]
    if is_open:
        monitor = monitor_active_position()
        last_policy = monitor.get("management_policy") or last_policy
    return jsonify({"ok": True, "status": "MONITORING" if is_open else "NO_POSITION", "policy": last_policy, "audit": audit})


@app.route("/api/position/policy/decision", methods=["POST"])
def api_position_policy_decision():
    """Audit a trader acknowledgement or override; never place a broker order."""
    body = request.get_json(silent=True) or {}
    decision = str(body.get("decision") or "").upper().strip()
    selected = str(body.get("selected_action") or "").upper().strip()
    reason = str(body.get("reason") or "").strip()[:500]
    if decision not in {"ACKNOWLEDGE", "OVERRIDE"}:
        return jsonify({"ok": False, "error": "decision must be ACKNOWLEDGE or OVERRIDE"}), 400
    allowed = {"HOLD", "PROTECT_PROFIT", "TRIM_25", "TRIM_50", "TRIM_75", "EXIT"}
    if decision == "OVERRIDE" and selected not in allowed:
        return jsonify({"ok": False, "error": "selected_action is invalid"}), 400
    with ACTIVE_POSITION_LOCK:
        if not ACTIVE_POSITION or ACTIVE_POSITION.get("status") != "OPEN":
            return jsonify({"ok": False, "error": "no open manual position"}), 409
        policy = dict(ACTIVE_POSITION.get("phase8_last_policy") or {})
        record = {
            "time": now_et().strftime("%H:%M:%S"),
            "timestamp": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
            "decision": decision,
            "policy_action": policy.get("policy_action"),
            "selected_action": selected or policy.get("policy_action"),
            "reason": reason,
        }
        audit = list(ACTIVE_POSITION.get("phase8_policy_audit") or [])
        audit.append(record)
        ACTIVE_POSITION["phase8_policy_audit"] = audit[-100:]
        timeline = list(ACTIVE_POSITION.get("recommendation_timeline") or [])
        timeline.append({
            "time": record["time"], "timestamp": record["timestamp"], "kind": "POLICY_DECISION",
            "recommendation": record["selected_action"], "trade_health": policy.get("trade_health"),
            "confidence": policy.get("confidence"),
            "summary": ("Trader acknowledged Phase 8 policy." if decision == "ACKNOWLEDGE" else "Trader overrode Phase 8 policy: " + (reason or "reason not entered")),
            "snapshot": record,
        })
        ACTIVE_POSITION["recommendation_timeline"] = timeline[-120:]
    return jsonify({"ok": True, "record": record, "execution_note": "Audit recorded only; no broker order was sent."})


@app.route("/api/performance")
def api_performance():
    """Performance dashboard — win rate, hold time, best setup from tracking DB."""
    try:
        return jsonify({"ok": True, "version": VERSION_45, **build_performance_dashboard()})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/decay")
def api_decay():
    """Confidence decay for the current signal."""
    with TRADE_ASSISTANT_LOCK:
        last_signal = TRADE_ASSISTANT_STATE.get("last_signal")
    alignment = safe_float(
        (TRADE_ASSISTANT_STATE.get("last_decision") or {}).get("institutional_alignment") or
        TRADE_ASSISTANT_STATE.get("institutional_alignment"), 50.0
    )
    age = signal_age_seconds(last_signal) or 0
    decay = confidence_decay(alignment, age, ASSISTANT_SIGNAL_VALID_SECONDS)
    return jsonify({"ok": True, "version": VERSION_45, "decay": decay,
                    "last_signal": last_signal, "ttl_seconds": ASSISTANT_SIGNAL_VALID_SECONDS})


@app.route("/api/nine_engines")
def api_nine_engines():
    """
    Raw nine-engine pipeline output — faster than /api/institutional_os
    because it skips the heatmap. Designed for high-frequency dashboard polling.
    Returns all nine engine outputs plus consensus and story.
    Requires apex_engines.py to be deployed alongside app.py.
    """
    if not APEX_ENGINES_AVAILABLE:
        return jsonify({
            "ok": False,
            "error": "apex_engines.py not found. Deploy it alongside app.py.",
            "apex_engines_available": False,
        }), 503

    ticker = request.args.get("ticker", ASSISTANT_TICKER).upper()
    try:
        with TRADE_ASSISTANT_LOCK:
            last_signal = TRADE_ASSISTANT_STATE.get("last_signal")
        session_ctx = market_session_context()

        with ThreadPoolExecutor(max_workers=6, thread_name_prefix="apex-9e-fetch") as pool:
            f_flow  = pool.submit(quantdata_flow_snapshot, ticker)
            f_spy   = pool.submit(get_daily_bars, "SPY", 260)
            f_qqq   = pool.submit(get_daily_bars, "QQQ", 260)
            f_daily = pool.submit(get_daily_bars, ticker, 260)
            f_intra = pool.submit(get_live_intraday_bars, ticker, 5, 3)
            f_vix   = pool.submit(get_vix_price)

        _fb_flow,  _ = _safe_result(f_flow,  "fb_flow",  {})
        _fb_spy,   _ = _safe_result(f_spy,   "fb_spy",   [])
        _fb_qqq,   _ = _safe_result(f_qqq,   "fb_qqq",   [])
        _fb_daily, _ = _safe_result(f_daily, "fb_daily", [])
        _fb_intra, _ = _safe_result(f_intra, "fb_intra", [])
        _fb_vix,   _ = _safe_result(f_vix,   "fb_vix",   None)

        result = _build_institutional_decision(
            ticker=ticker,
            flow_snapshot=_fb_flow,
            spy_bars=_fb_spy,
            qqq_bars=_fb_qqq,
            daily_bars=_fb_daily,
            intraday_bars=_fb_intra,
            signal=last_signal,
            vix_price=_fb_vix,
            default_risk_points=ASSISTANT_DEFAULT_RISK_POINTS,
            target1_r_mult=ASSISTANT_TARGET1_R_MULT,
            target2_r_mult=ASSISTANT_TARGET2_R_MULT,
            strike_step_spx=ASSISTANT_STRIKE_STEP_SPX,
            strike_step_etf=ASSISTANT_STRIKE_STEP_ETF,
            signal_ttl_seconds=ASSISTANT_SIGNAL_VALID_SECONDS,
            session_is_tradeable=session_ctx.get("is_tradeable_session", False),
        )
        result["session"] = session_ctx
        result["version"] = VERSION_45
        return jsonify({"ok": True, **result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/v45/status")
def api_v45_status():
    """v4.5 feature availability status."""
    return jsonify({
        "ok": True,
        "version": VERSION_45,
        "base_version": VERSION,
        "apex_engines_available": APEX_ENGINES_AVAILABLE,
        "features": {
            "nine_engine_pipeline": APEX_ENGINES_AVAILABLE,
            "institutional_os": True,
            "story_engine": STORY_ENABLED,
            "heatmap": True,
            "daily_gameplan": True,
            "confidence_decay": True,
            "position_monitor": POSITION_MONITOR_ENABLED,
            "performance_dashboard": TRACKING_AVAILABLE,
            "backtest_tracking": TRACKING_ENABLED,
            "vix_fetch": True,
            "breadth_score": True,
            "flow_divergence": APEX_ENGINES_AVAILABLE,
            "gamma_regime": APEX_ENGINES_AVAILABLE,
            "market_structure_poc": APEX_ENGINES_AVAILABLE,
            "adaptive_weights": APEX_ENGINES_AVAILABLE,
            "consensus_engine": APEX_ENGINES_AVAILABLE,
        },
        "config": {
            "assistant_ticker": ASSISTANT_TICKER,
            "heatmap_tickers": HEATMAP_TICKERS,
            "gameplan_tickers": GAMEPLAN_TICKERS,
            "signal_ttl_seconds": ASSISTANT_SIGNAL_VALID_SECONDS,
            "default_risk_points": ASSISTANT_DEFAULT_RISK_POINTS,
            "strike_step_spx": ASSISTANT_STRIKE_STEP_SPX,
        },
        "active_position": bool(ACTIVE_POSITION),
        "updated_at": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
    })


# =============================================================================
# APEX 5.0 — MARKET INTELLIGENCE TERMINAL
# Live ES and SPX side-by-side candlestick charts with EMA 8/21, VWAP,
# HVBO zone, gamma levels, and key price levels sidebar.
# Data source: Polygon.io (already configured in APEX).
# Routes: GET /chart  →  dashboard HTML
#         GET /api/chart_data?ticker=ES1!&days=3  →  JSON payload
# =============================================================================

def _chart_ema(values: List[float], period: int) -> List[Optional[float]]:
    """EMA returning a value for every bar (None for warm-up bars)."""
    if not values or len(values) < period:
        return [None] * len(values)
    k = 2.0 / (period + 1)
    out: List[Optional[float]] = [None] * (period - 1)
    e = sum(values[:period]) / period
    out.append(round(e, 4))
    for v in values[period:]:
        e = v * k + e * (1 - k)
        out.append(round(e, 4))
    return out


def _chart_vwap_multiday(bars: List[dict]) -> List[float]:
    """VWAP that resets each calendar day (matches original dashboard logic)."""
    out: List[float] = []
    cpv = cv = 0.0
    current_day: Optional[str] = None
    for b in bars:
        ts = safe_float(b.get("t"), 0.0)
        day_key = dt.datetime.utcfromtimestamp(ts / 1000).strftime("%Y-%m-%d") if ts else None
        if day_key != current_day:
            cpv = cv = 0.0
            current_day = day_key
        tp = (safe_float(b.get("h")) + safe_float(b.get("l")) + safe_float(b.get("c"))) / 3
        vol = safe_float(b.get("v"), 0.0)
        cpv += tp * vol
        cv += vol
        out.append(round(cpv / cv if cv > 0 else safe_float(b.get("c")), 4))
    return out


def _resolve_polygon_futures_ticker(symbol: str) -> str:
    """
    Resolve a futures symbol to the correct Polygon.io ticker format.

    Polygon futures use specific contract month codes, e.g. ESU26 = ES September 2026.
    Month codes: F=Jan G=Feb H=Mar J=Apr K=May M=Jun N=Jul Q=Aug U=Sep V=Oct X=Nov Z=Dec

    ES rolls quarterly (Mar/Jun/Sep/Dec). We compute the current active front-month.
    Returns the front-month contract ticker (e.g. ESU26).
    """
    MONTH_CODES = {3:'H', 6:'M', 9:'U', 12:'Z'}
    BASE_MAP = {
        "ES": "ES", "ES1!": "ES", "/ES": "ES",
        "NQ": "NQ", "NQ1!": "NQ", "/NQ": "NQ",
        "MES": "MES", "MNQ": "MNQ",
    }
    upper = symbol.upper().strip()
    base = BASE_MAP.get(upper)
    if not base:
        return upper

    now = now_et()
    m = now.month
    y = now.year

    quarterly = [3, 6, 9, 12]
    exp_month = None
    exp_year = y
    for qm in quarterly:
        if m <= qm:
            exp_month = qm
            exp_year = y
            break
    if exp_month is None:
        exp_month = 3
        exp_year = y + 1

    from calendar import monthcalendar
    cal = monthcalendar(exp_year, exp_month)
    fridays = [week[4] for week in cal if week[4] != 0]
    third_friday = fridays[2] if len(fridays) >= 3 else fridays[-1]
    roll_date = dt.date(exp_year, exp_month, third_friday) - dt.timedelta(days=14)
    if now.date() >= roll_date:
        qidx = quarterly.index(exp_month)
        if qidx < 3:
            exp_month = quarterly[qidx + 1]
        else:
            exp_month = quarterly[0]
            exp_year += 1

    code = MONTH_CODES.get(exp_month, 'U')
    year1 = str(exp_year)[-1:]   # Single digit: ESU6 not ESU26 (per Massive docs format)
    return f"{base}{code}{year1}"  # e.g. ESU6, ESZ6, ESH7


def _futures_fetch_bars(ticker: str, days: int, multiplier: int) -> List[dict]:
    """
    Fetch intraday bars from the Massive/Polygon Futures API.

    Endpoint: GET https://api.polygon.io/futures/v1/aggs/{ticker}

    Per Massive docs (https://massive.com/docs/rest/futures/aggregates):
      resolution: number + unit with no space — e.g. "5min", "1min", "15min"
                  NOT "5", NOT "minute", NOT "5 min"
      window_start: YYYY-MM-DD date string OR nanosecond Unix timestamp

    Plan notes:
      Futures Basic (free): 8-hour historical delay, 2 years history.
      Data will be empty if called during or within 8 hours of the session.
      Futures Starter+: 10-min delayed or real-time.

    Response fields: open/high/low/close/volume/window_start (nanoseconds).
    Response key: "results"
    """
    if not POLYGON_API_KEY:
        return []

    today = now_et().date()
    day_buffer = max(days * 4, 20) if multiplier >= 5 else max(days * 3, 10)
    start_date = today - dt.timedelta(days=day_buffer)
    end_date   = today + dt.timedelta(days=1)

    url = f"https://api.polygon.io/futures/v1/aggs/{ticker}"
    params = {
        # Correct format per Massive docs: number+unit, no space
        "resolution":       f"{multiplier}min",
        "window_start.gte": str(start_date),
        "window_start.lte": str(end_date),
        "limit":            50000,
        "sort":             "window_start.asc",
    }
    data = safe_get_json(url, params=params, timeout=20)
    if not data:
        return []

    raw_results = data.get("results") or data.get("data") or []
    if not isinstance(raw_results, list):
        raw_results = []

    if not raw_results:
        status = data.get("status", "")
        error  = data.get("error", "") or data.get("message", "")
        print(
            f"[futures] {ticker} returned 0 bars. "
            f"status={status!r} error={error!r} keys={list(data.keys())} "
            f"(Futures Basic has 8-hour delay — no intraday data during market hours)",
            flush=True,
        )
        return []

    bars = []
    for r in raw_results:
        ws = r.get("window_start")
        if not ws:
            continue
        try:
            t_ms = int(ws) // 1_000_000
        except (TypeError, ValueError):
            continue
        bars.append({
            "t": t_ms,
            "o": r.get("open"),
            "h": r.get("high"),
            "l": r.get("low"),
            "c": r.get("close"),
            "v": r.get("volume", 0),
        })
    return bars


def _resolve_es_bars_with_probe(days: int, multiplier: int) -> tuple:
    """
    Fetch ES futures bars using the correct Polygon Futures API endpoint,
    with fallback to SPX cash if the futures API returns nothing.

    Polygon/Massive Futures Basic plan ($0/m) uses:
      GET /futures/v1/aggs/{ticker}?resolution=5min&window_start.gte=...
    NOT the stocks /v2/aggs endpoint — that endpoint returns empty for futures tickers.

    Returns (bars, ticker_used, display_name, is_futures, is_fallback)
    """
    front_month = _resolve_polygon_futures_ticker("ES")  # e.g. ESU26
    mes_front   = "MES" + front_month[2:]               # e.g. MESU26

    # Try front-month ES via the futures-specific API
    bars = _futures_fetch_bars(front_month, days=days, multiplier=multiplier)
    if bars:
        return bars, front_month, f"ES Futures ({front_month})", True, False

    # Try MES micro via the futures API (same price scale as ES)
    bars = _futures_fetch_bars(mes_front, days=days, multiplier=multiplier)
    if bars:
        return bars, mes_front, f"MES Micro Futures ({mes_front})", True, False

    # Futures API returned nothing — fall back to SPX cash index
    spx_bars = _chart_fetch_bars("I:SPX", days=days, multiplier=multiplier)
    if spx_bars:
        return spx_bars, "I:SPX", "ES panel — SPX Cash (futures API returned no data)", False, True

    return [], front_month, f"ES Futures unavailable ({front_month})", False, True


def _chart_fetch_bars(polygon_ticker: str, days: int = 3, multiplier: int = 15) -> List[dict]:
    """
    Fetch bars for the last N trading days via Polygon.io.
    Supports 1-min, 5-min, and 15-min bars via the multiplier param.

    Important: end date is set to today + 7 days so that when the market is
    closed (weekends, after hours, holidays) Polygon still returns the most
    recent completed session rather than an empty result. Polygon's intraday
    aggregate endpoint treats the end date as exclusive, so a future end date
    simply means "give me everything up to now."
    """
    today = now_et().date()
    end   = today + dt.timedelta(days=7)   # always ahead of today — captures last closed session
    day_buffer = max(days * 4, 20) if multiplier >= 5 else max(days * 3, 10)
    start = today - dt.timedelta(days=day_buffer)
    url = (f"https://api.polygon.io/v2/aggs/ticker/{polygon_ticker}/range/"
           f"{multiplier}/minute/{start}/{end}")
    data = safe_get_json(url, params={"adjusted": "true", "sort": "asc", "limit": 50000}, timeout=20)
    return (data or {}).get("results", [])


def build_chart_data(symbol: str, days: int = 3, multiplier: int = 15) -> dict:
    """
    Build the full Market Intelligence Terminal payload for one symbol.

    Ported from the original training dashboard's build_market_intelligence()
    and fetch_multi_day_bars(). Data comes from Polygon.io, which is already
    configured in APEX.

    SPX is proxied via SPY (10× scale labels shown in UI).
    ES uses ES1! futures ticker.
    multiplier: bar size in minutes — 1, 5, or 15.
    """
    # Clamp multiplier to supported values
    multiplier = multiplier if multiplier in (1, 5, 15) else 15

    symbol_upper = symbol.upper().strip()
    if symbol_upper in ("SPX", "$SPX"):
        polygon_ticker = "I:SPX"   # Polygon cash index — real SPX prices
        display_name = "SPX (Cash Index)"
        is_futures = False
        spx_proxy = False
        raw_bars = _chart_fetch_bars(polygon_ticker, days=days, multiplier=multiplier)
    elif symbol_upper == "SPY":
        polygon_ticker = "SPY"
        display_name = "SPY"
        is_futures = False
        spx_proxy = True
        raw_bars = _chart_fetch_bars(polygon_ticker, days=days, multiplier=multiplier)
    elif symbol_upper in ("ES", "ES1!", "/ES"):
        # Use the probe chain — tries ESU26, ES1!, MESU26, then I:SPX in order
        raw_bars, polygon_ticker, display_name, is_futures, spx_proxy = \
            _resolve_es_bars_with_probe(days, multiplier)
    else:
        polygon_ticker = symbol_upper
        display_name = symbol_upper
        is_futures = False
        spx_proxy = False
        raw_bars = _chart_fetch_bars(polygon_ticker, days=days, multiplier=multiplier)

    # Final fallback to SPY if I:SPX also fails (non-ES path)
    if not raw_bars and not is_futures and polygon_ticker == "I:SPX":
        polygon_ticker = "SPY"
        display_name = display_name.replace("SPX proxy", "SPY proxy")
        raw_bars = _chart_fetch_bars(polygon_ticker, days=days, multiplier=multiplier)
    if not raw_bars:
        return {"error": f"No data returned for {polygon_ticker}", "symbol": symbol}

    # Group bars by trading day, keep last N days
    from collections import defaultdict
    days_map: dict = defaultdict(list)
    for b in raw_bars:
        ts = safe_float(b.get("t"), 0.0)
        if ts:
            # Use ET date so overnight futures bars (e.g. 00:00 UTC = 20:00 ET prev day)
            # group with the correct trading session rather than rolling to tomorrow UTC
            try:
                dt_et = dt.datetime.fromtimestamp(ts / 1000, tz=EASTERN)
                day_key = dt_et.strftime("%Y-%m-%d")
            except Exception:
                day_key = dt.datetime.utcfromtimestamp(ts / 1000).strftime("%Y-%m-%d")
        else:
            day_key = "unknown"
        days_map[day_key].append(b)

    sorted_days = sorted(days_map.keys())[-days:]
    bars: List[dict] = []
    for d in sorted_days:
        bars.extend(days_map[d])

    if not bars:
        return {"error": "No bars after day filtering", "symbol": symbol}

    # Compute indicators
    closes  = [safe_float(b.get("c")) for b in bars]
    highs   = [safe_float(b.get("h")) for b in bars]
    lows    = [safe_float(b.get("l")) for b in bars]
    volumes = [safe_float(b.get("v"), 0.0) for b in bars]

    ema8v  = _chart_ema(closes, 8)
    ema21v = _chart_ema(closes, 21)
    vwapv  = _chart_vwap_multiday(bars)
    avg_vol = sum(volumes) / max(len(volumes), 1)

    # Build chart array (matches original dashboard shape)
    chart = []
    for i, b in enumerate(bars):
        ts = safe_float(b.get("t"), 0.0)
        dt_utc = dt.datetime.utcfromtimestamp(ts / 1000) if ts else dt.datetime.utcnow()

        # Convert to ET for display label
        try:
            import zoneinfo
            tz_et = zoneinfo.ZoneInfo("America/New_York")
            dt_et = dt.datetime.fromtimestamp(ts / 1000, tz=tz_et)
        except Exception:
            # Fallback: manual EDT offset (UTC-4)
            dt_et = dt_utc - dt.timedelta(hours=4)

        try:
            label = dt_et.strftime("%-I:%M %p")
        except ValueError:
            label = dt_et.strftime("%I:%M %p").lstrip("0")
        day_label = dt_et.strftime("%b %d")

        # ts_et: Unix seconds shifted to ET so Lightweight Charts x-axis renders ET times.
        # Lightweight Charts treats the time field as UTC seconds for display — by shifting
        # the timestamp to ET we make it render the correct local session time on the axis.
        ts_et_sec = int(dt_et.replace(tzinfo=None).timestamp()) if hasattr(dt_et, 'replace') else int(ts / 1000) - 14400

        chart.append({
            "ts":     int(ts),
            "ts_et":  ts_et_sec,
            "time":   f"{day_label} {label}",
            "day":    day_label,
            "open":   round(safe_float(b.get("o")), 2),
            "high":   round(safe_float(b.get("h")), 2),
            "low":    round(safe_float(b.get("l")), 2),
            "close":  round(safe_float(b.get("c")), 2),
            "volume": round(volumes[i], 0),
            "ema8":   ema8v[i],
            "ema21":  ema21v[i],
            "vwap":   round(vwapv[i], 2),
            "relVol": round(volumes[i] / avg_vol, 2) if avg_vol > 0 else 1.0,
        })

    if not chart:
        return {"error": "Chart array empty after processing", "symbol": symbol}

    current_close = closes[-1]
    recent_high   = max(highs)
    recent_low    = min(lows)

    # HVBO zone — bars where volume ≥ 1.5× average
    hv_bars = [chart[i] for i, v in enumerate(volumes) if v >= avg_vol * 1.5]
    if hv_bars:
        hv_prices = [b["close"] for b in hv_bars]
        hvbo_low  = round(min(hv_prices), 2)
        hvbo_high = round(max(hv_prices), 2)
    else:
        hvbo_low  = round(current_close - 1.0, 2)
        hvbo_high = round(current_close + 1.0, 2)

    # Gamma levels — estimated from price structure
    # (Real GEX comes from QuantData; these are the same approximations the original uses)
    gamma_flip   = round((recent_high + current_close) / 2, 2)
    step = 5 if is_futures else 1  # SPY $1 steps, ES 5-point steps
    call_wall    = round(round(current_close / step) * step + step, 2)
    put_wall     = round(round(current_close / step) * step - step, 2)

    # Try to get real gamma levels from QuantData if available
    gamma_diagnostics = {}
    try:
        # SPX and ES panels should both use SPX/SPXW gamma because the active
        # 0DTE options book is SPX. Do not request ES gamma for the ES panel.
        gex_ticker = "SPX" if symbol_upper in ("SPX", "$SPX", "SPY", "ES", "ES1!", "/ES") else symbol_upper
        flow_snap  = quantdata_flow_snapshot(gex_ticker)
        normalized = normalize_gamma_levels({
            "callWall": flow_snap.get("call_wall"),
            "putWall": flow_snap.get("put_wall"),
            "gammaFlip": flow_snap.get("zero_gamma"),
            "stock_price": flow_snap.get("stock_price"),
        }, current_close, gex_ticker)
        if normalized.get("callWall"):
            call_wall  = safe_float(normalized["callWall"], call_wall)
        if normalized.get("putWall"):
            put_wall   = safe_float(normalized["putWall"], put_wall)
        if normalized.get("gammaFlip"):
            gamma_flip = safe_float(normalized["gammaFlip"], gamma_flip)
        gamma_diagnostics = {
            "gexTicker": gex_ticker,
            "raw": {
                "callWall": flow_snap.get("call_wall"),
                "putWall": flow_snap.get("put_wall"),
                "zeroGamma": flow_snap.get("zero_gamma"),
                "activeGammaFlip": flow_snap.get("active_gamma_flip"),
                "rawZeroGamma": flow_snap.get("raw_zero_gamma"),
                "zeroGammaMethod": flow_snap.get("zero_gamma_method"),
                "zeroGammaConfidence": flow_snap.get("zero_gamma_confidence"),
                "stockPrice": flow_snap.get("stock_price"),
            },
            "normalized": {
                "callWall": call_wall,
                "putWall": put_wall,
                "zeroGamma": gamma_flip,
                "rawZeroGamma": flow_snap.get("raw_zero_gamma"),
                "activeGammaFlip": flow_snap.get("active_gamma_flip"),
                "zeroGammaMethod": flow_snap.get("zero_gamma_method"),
                "zeroGammaConfidence": flow_snap.get("zero_gamma_confidence"),
                "referencePrice": current_close,
            },
        }
    except Exception as gamma_exc:
        gamma_diagnostics = {"error": str(gamma_exc)}

    major_support     = round(recent_low, 2)
    secondary_support = round(recent_low - (step * 3), 2)
    resistance        = round(recent_high, 2)

    # Regime detection
    last = chart[-1]
    above_vwap  = current_close > last["vwap"]
    trend_ok    = (last["ema8"] or 0) > (last["ema21"] or 0) and current_close > (last["ema8"] or 0)
    below_gamma = current_close < gamma_flip

    if trend_ok and above_vwap:
        regime = "Bullish Continuation"
        regime_color = "bullish"
    elif trend_ok and not above_vwap:
        regime = "Bullish — Momentum Fading"
        regime_color = "caution"
    elif not above_vwap and not trend_ok:
        regime = "Bearish / Weak Structure"
        regime_color = "bearish"
    elif below_gamma:
        regime = "Below Gamma Flip — Cautious"
        regime_color = "caution"
    else:
        regime = "Balanced / Range"
        regime_color = "neutral"

    strength = sum([trend_ok, above_vwap, not below_gamma,
                    current_close > major_support, current_close > secondary_support])
    strength_label = (
        "Very Strong" if strength == 5 else
        "Strong"      if strength >= 4 else
        "Moderate"    if strength >= 3 else
        "Weak"        if strength >= 2 else "Very Weak"
    )

    return {
        "symbol":          display_name,
        "rawSymbol":       symbol_upper,
        "polygonTicker":   polygon_ticker,
        "isFutures":       is_futures,
        "spxProxy":        spx_proxy,
        "tradingDays":     sorted_days,
        "barInterval":     f"{multiplier}-min",
        "currentClose":    round(current_close, 2),
        "recentHigh":      round(recent_high, 2),
        "recentLow":       round(recent_low, 2),
        "gammaFlip":       gamma_flip,
        "callWall":        call_wall,
        "putWall":         put_wall,
        "hvboLow":         hvbo_low,
        "hvboHigh":        hvbo_high,
        "majorSupport":    major_support,
        "secondarySupport":secondary_support,
        "resistance":      resistance,
        "regime":          regime,
        "regimeColor":     regime_color,
        "strength":        strength,
        "strengthLabel":   strength_label,
        "chart":           chart,
        "barsCount":       len(chart),
        # Tight y-axis bounds: 0.3% padding around the actual price range
        "yMin":            round(recent_low  * 0.997, 2),
        "yMax":            round(recent_high * 1.003, 2),
        "updatedAt":       now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        "gammaDiagnostics": gamma_diagnostics,
    }


@app.route("/api/chart_data")
def api_chart_data():
    """
    Market Intelligence Terminal data endpoint.
    GET /api/chart_data?ticker=SPX&days=3&tf=15
    GET /api/chart_data?ticker=ES&days=1&tf=1
    tf = timeframe in minutes: 1, 5, or 15 (default 15)
    """
    ticker     = request.args.get("ticker", "SPX").strip().upper()
    days       = max(1, min(int(request.args.get("days", "3")), 5))
    multiplier = int(request.args.get("tf", "15"))
    multiplier = multiplier if multiplier in (1, 5, 15) else 15
    try:
        data = build_chart_data(ticker, days=days, multiplier=multiplier)
        if "error" in data:
            return jsonify({"ok": False, **data}), 500
        return jsonify({"ok": True, **data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "ticker": ticker}), 500


@app.route("/api/market_state")
def api_market_state():
    """APEX 6.0.1 unified Data Bus endpoint.

    Returns one validated market_state object separating ES futures from SPX cash,
    anchoring gamma to SPX, and exposing diagnostics for raw→normalized→display values.
    """
    days = max(1, min(int(request.args.get("days", "1")), 5))
    multiplier = int(request.args.get("tf", "5"))
    multiplier = multiplier if multiplier in (1, 5, 15) else 5
    try:
        es_chart = build_chart_data("ES", days=days, multiplier=multiplier)
        spx_chart = build_chart_data("SPX", days=days, multiplier=multiplier)
        spx_flow = quantdata_flow_snapshot("SPX")
        spx_gamma = {
            "stock_price": spx_flow.get("stock_price"),
            "call_wall": spx_flow.get("call_wall"),
            "put_wall": spx_flow.get("put_wall"),
            "zero_gamma": spx_flow.get("zero_gamma"),
            "active_gamma_flip": spx_flow.get("active_gamma_flip"),
            "raw_zero_gamma": spx_flow.get("raw_zero_gamma"),
            "zero_gamma_method": spx_flow.get("zero_gamma_method"),
            "zero_gamma_confidence": spx_flow.get("zero_gamma_confidence"),
            "gex_score": spx_flow.get("gex_score"),
            "gex_status": spx_flow.get("gex_status"),
            "quality_flags": spx_flow.get("quality_flags", []),
            "diagnostics": spx_flow.get("gamma_diagnostics"),
        }
        if build_market_state_v6 is not None:
            state = build_market_state_v6(
                es_chart=es_chart,
                spx_chart=spx_chart,
                spx_gamma=spx_gamma,
                spx_flow=spx_flow,
                session=session_status(),
            )
        else:
            state = {
                "version": VERSION,
                "session": session_status(),
                "instruments": {"ES": es_chart, "SPX": spx_chart},
                "gamma": spx_gamma,
                "flow": spx_flow,
                "diagnostics": {"error": "APEX 6.0.1 data bus unavailable"},
            }
        return jsonify({"ok": True, "market_state": state})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/diagnostics/gamma")
def api_gamma_diagnostics():
    """Developer diagnostics for SPX gamma scaling and wall selection."""
    ticker = request.args.get("ticker", "SPX").strip().upper()
    try:
        snap = quantdata_flow_snapshot("SPX" if ticker in {"ES", "ES1!", "/ES", "$SPX", "I:SPX"} else ticker)
        return jsonify({
            "ok": True,
            "ticker": ticker,
            "gamma": {
                "stock_price": snap.get("stock_price"),
                "raw_stock_price": snap.get("raw_stock_price"),
                "call_wall": snap.get("call_wall"),
                "put_wall": snap.get("put_wall"),
                "zero_gamma": snap.get("zero_gamma"),
                "active_gamma_flip": snap.get("active_gamma_flip"),
                "raw_zero_gamma": snap.get("raw_zero_gamma"),
                "zero_gamma_method": snap.get("zero_gamma_method"),
                "zero_gamma_confidence": snap.get("zero_gamma_confidence"),
                "gex_score": snap.get("gex_score"),
                "gex_status": snap.get("gex_status"),
                "quality_flags": snap.get("quality_flags", []),
            },
            "diagnostics": snap.get("gamma_diagnostics"),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "ticker": ticker}), 500



@app.route("/api/diagnostics/es_ticker")
def api_es_ticker_diagnostics():
    """
    Probe ES ticker sources and report which return data.
    GET /api/diagnostics/es_ticker?tf=5&days=1

    Tests the Polygon Futures API (/futures/v1/aggs/) — the correct endpoint
    for Futures Basic plan holders — as well as the SPX cash fallback.
    """
    multiplier = int(request.args.get("tf", "5"))
    multiplier = multiplier if multiplier in (1, 5, 15) else 5
    days = max(1, min(int(request.args.get("days", "1")), 2))

    front_month = _resolve_polygon_futures_ticker("ES")
    mes_front   = "MES" + front_month[2:]

    candidates = [
        ("ES futures API (front-month)", front_month, True,  "futures_api"),
        ("MES futures API (micro)",      mes_front,   True,  "futures_api"),
        ("SPX cash index (I:SPX)",       "I:SPX",     False, "stocks_api"),
    ]

    results = []
    winning_ticker = None
    for label, ticker, is_fut, api_type in candidates:
        try:
            if api_type == "futures_api":
                bars = _futures_fetch_bars(ticker, days=days, multiplier=multiplier)
            else:
                bars = _chart_fetch_bars(ticker, days=days, multiplier=multiplier)
            bar_count = len(bars)
            has_data  = bar_count > 0
            last_close = bars[-1].get("c") if bars else None
            if has_data and winning_ticker is None:
                winning_ticker = ticker
        except Exception:
            bar_count  = 0
            has_data   = False
            last_close = None
        results.append({
            "label":      label,
            "ticker":     ticker,
            "api":        f"GET /futures/v1/aggs/{ticker}" if api_type == "futures_api" else f"GET /v2/aggs/ticker/{ticker}",
            "is_futures": is_fut,
            "bars":       bar_count,
            "has_data":   has_data,
            "last_close": last_close,
        })

    any_futures = any(r["has_data"] and r["is_futures"] for r in results)

    # Build a raw probe for direct inspection — shows exactly what Polygon returned
    raw_probe: Dict[str, Any] = {}
    try:
        today = now_et().date()
        start_iso = f"{today - dt.timedelta(days=5)}T00:00:00Z"
        end_iso   = f"{today + dt.timedelta(days=1)}T00:00:00Z"
        probe_params_base = {
            "resolution": "5",
            "window_start.gte": start_iso,
            "window_start.lte": end_iso,
            "limit": 5,
            "sort": "window_start.asc",
            "apiKey": POLYGON_API_KEY,
        }

        probe_attempts = []
        for base_url in [
            f"https://api.polygon.io/futures/v1/aggs/{front_month}",
            f"https://futures.polygon.io/v1/aggs/{front_month}",
        ]:
            try:
                import requests as _req
                _r = _req.get(base_url, params=probe_params_base, timeout=10)
                attempt = {
                    "url":        base_url.replace(POLYGON_API_KEY, "***") if POLYGON_API_KEY in base_url else base_url,
                    "http_status": _r.status_code,
                    "body_preview": _r.text[:300],
                }
                try:
                    j = _r.json()
                    attempt["keys"]        = list(j.keys())
                    attempt["status"]      = j.get("status")
                    attempt["error"]       = j.get("error") or j.get("message")
                    attempt["results_len"] = len(j.get("results") or j.get("data") or [])
                    attempt["first_result"]= (j.get("results") or j.get("data") or [None])[0]
                except Exception:
                    pass
                probe_attempts.append(attempt)
            except Exception as _e:
                probe_attempts.append({"url": base_url, "error": str(_e)})

        raw_probe = {"attempts": probe_attempts}
    except Exception as _pe:
        raw_probe = {"error": str(_pe)}

    return jsonify({
        "ok":                   True,
        "resolved_front_month": front_month,
        "winning_ticker":       winning_ticker,
        "futures_available":    any_futures,
        "diagnosis": (
            f"Futures data AVAILABLE via /futures/v1/aggs/ endpoint. Using {winning_ticker}."
            if any_futures else
            "Futures API returned no data for ES or MES. "
            "ES panel will use SPX Cash (I:SPX) as fallback. "
            "Futures Basic plan is active — data may be end-of-day only outside market hours."
        ),
        "api_note": (
            "Polygon futures bars use GET /futures/v1/aggs/{ticker}?resolution=5 "
            "NOT /v2/aggs/ticker/{ticker}/range/{multiplier}/{timespan}. "
            "Response fields: open/high/low/close/volume/window_start(nanoseconds)."
        ),
        "raw_probe":    raw_probe,
        "candidates":   results,
        "updated_at":   now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
    })

def _chart_payload_for_lightweight(symbol: str, days: int, multiplier: int) -> Dict[str, Any]:
    """Convert existing APEX chart data into Lightweight Charts payload."""
    data = build_chart_data(symbol, days=days, multiplier=multiplier)
    if data.get("error"):
        return {
            "symbol": data.get("symbol", symbol),
            "rawSymbol": symbol,
            "polygonTicker": data.get("polygonTicker"),
            "isFutures": False,
            "dataAvailable": False,
            "currentClose": None,
            "candles": [],
            "levels": {},
            "message": data.get("error"),
        }
    candles = []
    for row in data.get("chart", []):
        ts = safe_float(row.get("ts"), 0.0)
        if ts <= 0:
            continue
        candles.append({
            "time": int(ts / 1000),
            "ts": int(ts),
            "open": safe_float(row.get("open")),
            "high": safe_float(row.get("high")),
            "low": safe_float(row.get("low")),
            "close": safe_float(row.get("close")),
            "volume": safe_float(row.get("volume"), 0.0),
            "ema8": row.get("ema8"),
            "ema21": row.get("ema21"),
            "vwap": row.get("vwap"),
        })
    return {
        "symbol": data.get("symbol", symbol),
        "rawSymbol": data.get("rawSymbol", symbol),
        "polygonTicker": data.get("polygonTicker"),
        "isFutures": bool(data.get("isFutures")),
        "dataAvailable": bool(candles) and not data.get("error"),
        "currentClose": data.get("currentClose"),
        "recentHigh": data.get("recentHigh"),
        "recentLow": data.get("recentLow"),
        "barInterval": data.get("barInterval"),
        "candles": candles,
        "levels": {
            "vwap": candles[-1].get("vwap") if candles else None,
            "hvbo_low": data.get("hvboLow"),
            "hvbo_high": data.get("hvboHigh"),
            "resistance": data.get("resistance"),
            "support": data.get("majorSupport"),
        },
        "message": None,
    }


def _bars_from_lightweight_payload(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return bars in the generic shape expected by the volume profile engine."""
    out: List[Dict[str, Any]] = []
    for b in (payload or {}).get("candles", []) or []:
        out.append({
            "open": b.get("open"),
            "high": b.get("high"),
            "low": b.get("low"),
            "close": b.get("close"),
            "volume": b.get("volume", 0.0),
            "ts": b.get("ts") or (safe_float(b.get("time"), 0.0) * 1000),
        })
    return out


def _regular_session(bars: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """Group bars by ET date, keeping only regular trading hours.

    SPY prints from midnight to 20:00 ET. Counting those bars as part of the
    session put its midpoint before the open for most of the day.
    """
    from engine.canonical_market_calendar import session_schedule
    windows: Dict[str, Optional[Tuple[str, str]]] = {}
    out: Dict[str, List[Dict[str, Any]]] = {}
    for bar in bars:
        ts = safe_float(bar.get("ts"), 0.0)
        if ts <= 0:
            continue
        when = dt.datetime.fromtimestamp(ts / 1000.0, tz=EASTERN)
        day = when.date().isoformat()
        if day not in windows:
            plan = session_schedule(when)
            if plan["trading_day"]:
                windows[day] = (plan["open_et"], plan["close_et"])
            else:  # a year the calendar does not cover yet uses normal hours
                windows[day] = None if plan["calendar_supported"] else ("09:30", "16:00")
        window = windows[day]
        if window and window[0] <= when.strftime("%H:%M") < window[1]:
            out.setdefault(day, []).append(bar)
    return out


def _scaled_proxy_bars(proxy_bars: List[Dict[str, Any]], anchor_bars: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Optional[float]]:
    """Put SPY bars on the SPX price scale, keeping SPY volume.

    Each SPY bar uses the SPX bar from the same minutes. Using each symbol's last
    price instead mixed different times, because SPY trades when SPX does not.
    Returns (bars, latest ratio); SPY bars without an SPX partner are dropped.
    """
    closes = {int(b["ts"]): safe_float(b.get("close"), 0.0) for b in anchor_bars}
    ratio: Optional[float] = None
    bars = []
    for b in proxy_bars:
        proxy_close, anchor_close = safe_float(b.get("close"), 0.0), closes.get(int(b["ts"]), 0.0)
        if proxy_close <= 0 or anchor_close <= 0:
            continue
        ratio = anchor_close / proxy_close
        bars.append({
            **{side: safe_float(b.get(side), 0.0) * ratio for side in ("open", "high", "low", "close")},
            "volume": b.get("volume", 0.0),
            "ts": b.get("ts"),
        })
    return bars, ratio


# POC migration compares the two halves of today's regular session. Each half
# needs this much trading before a direction means anything.
POC_MIGRATION_HALF_MINUTES = 30


def _volume_profile_bundle(ticker: str = "SPX", days: int = 1, multiplier: int = 5) -> Dict[str, Any]:
    """Build the APEX 6.3 market auction profile bundle.

    For SPX, prefer SPX price scale. If SPX has no real volume, use SPY volume
    scaled into SPX price coordinates and label it honestly.

    Only regular-hours bars are used (futures keep their full session for the
    levels). Early-session fallback: with less than an hour of bars, the levels
    also include the prior session; POC migration waits for today's own data.
    """
    MIN_PROFILE_BARS = 12   # require at least 12 bars (~1 hour at 5m) for a useful profile
    symbol = (ticker or "SPX").upper()
    anchor_symbol = "SPX" if symbol in {"SPX", "SPXW", "I:SPX", "$SPX"} else symbol
    quality_flags: List[str] = []

    # One extra day covers the early-session fallback without a second request.
    anchor_payload = _chart_payload_for_lightweight(anchor_symbol, days + 1, multiplier)
    if anchor_symbol == "SPX" and anchor_payload.get("polygonTicker") not in (None, "I:SPX"):
        # The chart falls back to SPY, whose prices are a tenth of SPX's.
        anchor_payload = {}
        quality_flags.append("SPX_INDEX_BARS_UNAVAILABLE")
    all_bars = _bars_from_lightweight_payload(anchor_payload)
    sessions = _regular_session(all_bars)
    dates = sorted(sessions)[-days:]
    if days == 1 and dates and len(sessions[dates[-1]]) < MIN_PROFILE_BARS and len(sessions) > 1:
        dates = sorted(sessions)[-2:]
        quality_flags.append("EXTENDED_TO_PRIOR_DAY_EARLY_SESSION")
    anchor_bars = [b for day in dates for b in sessions[day]]
    session_bars = sessions[dates[-1]] if dates else []
    profile_bars = all_bars if anchor_payload.get("isFutures") else anchor_bars
    source = anchor_symbol
    source_note = "anchor_bars"
    proxy_ratio = None

    if anchor_symbol == "SPX" and anchor_bars and sum(safe_float(b.get("volume"), 0.0) for b in anchor_bars) <= 0:
        # SPY's extra calendar days (overnight and pre-market prints) can sit
        # after the SPX sessions, so fetch a few more and match by time.
        spy_payload = _chart_payload_for_lightweight("SPY", days + 6, multiplier)
        scaled, ratio = _scaled_proxy_bars(_bars_from_lightweight_payload(spy_payload), anchor_bars)
        spy_vol = sum(safe_float(b.get("volume"), 0.0) for b in scaled)
        if scaled and spy_vol > 0:
            profile_bars = scaled
            session_start = safe_float(session_bars[0].get("ts"))
            session_bars = [b for b in scaled if safe_float(b.get("ts")) >= session_start]
            source = "SPY_VOLUME_PROXY_SCALED_TO_SPX"
            source_note = "SPX index volume unavailable; SPY volume scaled to SPX price coordinates."
            proxy_ratio = ratio
            quality_flags.append("SPY_VOLUME_PROXY_SCALED_TO_SPX")
        else:
            quality_flags.append("NO_REAL_VOLUME_USING_ACTIVITY_PROFILE")
            source_note = "SPX index volume unavailable; using activity profile fallback."

    current_profile = build_volume_profile(profile_bars, ticker=anchor_symbol, profile_range="session") if build_volume_profile else {}
    if quality_flags:
        current_profile["quality_flags"] = list(dict.fromkeys((current_profile.get("quality_flags") or []) + quality_flags))
    current_profile["source"] = source
    current_profile["source_note"] = source_note
    current_profile["proxy_ratio"] = round(proxy_ratio, 6) if proxy_ratio else None

    # Segment profiles for POC migration: first and second half of the latest
    # regular session, or neither while there is too little of it.
    prior_profile: Dict[str, Any] = {}
    latest_profile: Dict[str, Any] = {}
    mid = len(session_bars) // 2
    if build_volume_profile and mid >= max(2, math.ceil(POC_MIGRATION_HALF_MINUTES / multiplier)):
        prior_profile = build_volume_profile(session_bars[:mid], ticker=anchor_symbol, profile_range="prior_segment")
        latest_profile = build_volume_profile(session_bars[mid:], ticker=anchor_symbol, profile_range="latest_segment")
    migration_status = "READY" if latest_profile else "NOT_ENOUGH_REGULAR_SESSION_DATA"

    current_price = anchor_payload.get("currentClose")
    auction = build_auction_state(
        current_price=current_price,
        current_profile=current_profile,
        latest_profile=latest_profile,
        prior_profile=prior_profile,
        previous_day_profile=None,
    ) if build_auction_state else {}
    auction["poc_migration_status"] = migration_status

    return {
        "ok": True,
        "version": VERSION,
        "ticker": anchor_symbol,
        "requested_ticker": ticker,
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "updated_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        "session": session_status(),
        "session_date": dates[-1] if dates else None,
        "session_bar_count": len(session_bars),
        "profile": current_profile,
        "latest_profile": latest_profile,
        "prior_profile": prior_profile,
        "auction": auction,
    }


@app.route("/api/volume_profile")
def api_volume_profile():
    """APEX 6.3 Volume Profile + Auction endpoint.

    GET /api/volume_profile?ticker=SPX&range=session&tf=5&days=1
    Returns POC, VAH, VAL, HVN/LVN and auction/POC migration context.
    """
    ticker = request.args.get("ticker", "SPX").strip().upper()
    days = max(1, min(int(request.args.get("days", "1")), 5))
    multiplier = int(request.args.get("tf", "5"))
    multiplier = multiplier if multiplier in (1, 5, 15) else 5
    try:
        return jsonify(_volume_profile_bundle(ticker=ticker, days=days, multiplier=multiplier))
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "version": VERSION, "ticker": ticker}), 500


# APEX 45.1 — On-demand Institutional Morning Brief API.
# The Execution OS page calls this exact path; keep the route in app.py so it is
# registered by the same Flask process serving the dashboard.
_MORNING_BRIEF_CACHE: Dict[str, dict] = {}
_MORNING_NARRATIVE_CACHE: Dict[str, dict] = {}
_MORNING_BRIEF_LOCK = threading.Lock()


def _morning_brief_market_state(flow_snapshot: dict, volume_bundle: dict) -> dict:
    """Build the Daily Key Levels canonical subset without running a second OS scan."""
    with STATE_LOCK:
        last_result = STATE.get("last_result") or {}
    existing = (last_result.get("market_state") or {}) if isinstance(last_result, dict) else {}
    if isinstance(existing, dict) and existing:
        state = dict(existing)
    else:
        state = {}

    profile = (volume_bundle or {}).get("profile") or {}
    levels = profile.get("levels") or {}
    auction = (volume_bundle or {}).get("auction") or {}
    state.update({
        "price": state.get("price") or flow_snapshot.get("stock_price"),
        "poc": state.get("poc") or levels.get("poc") or auction.get("poc"),
        "vah": state.get("vah") or levels.get("vah") or auction.get("vah"),
        "val": state.get("val") or levels.get("val") or auction.get("val"),
        "hvn": state.get("hvn") or levels.get("hvn") or [],
        "lvn": state.get("lvn") or levels.get("lvn") or [],
        "call_wall": state.get("call_wall") or flow_snapshot.get("call_wall"),
        "put_wall": state.get("put_wall") or flow_snapshot.get("put_wall"),
        "zero_gamma": state.get("zero_gamma") or flow_snapshot.get("zero_gamma"),
        "gamma_regime": state.get("gamma_regime") or flow_snapshot.get("gamma_regime") or "UNAVAILABLE",
    })
    return state



def _morning_es_context() -> dict:
    """Fetch and isolate the current ES Globex session for APEX 50.

    Uses the existing Massive/Polygon futures adapter and returns only bars from
    18:00 ET on the prior calendar day through 09:29 ET today.  No SPX cash
    fallback is accepted for overnight levels because that would fabricate a
    futures session.
    """
    front = _resolve_polygon_futures_ticker("ES")
    bars = _futures_fetch_bars(front, days=3, multiplier=5)
    now = now_et()
    start = dt.datetime.combine(now.date() - dt.timedelta(days=1), dt.time(18, 0), tzinfo=now.tzinfo)
    end = dt.datetime.combine(now.date(), dt.time(9, 30), tzinfo=now.tzinfo)
    selected = []
    prior = []
    for row in bars:
        try:
            when = dt.datetime.fromtimestamp(float(row.get("t")) / 1000.0, tz=dt.timezone.utc).astimezone(now.tzinfo)
        except Exception:
            continue
        if start <= when < end:
            selected.append(row)
        elif when < start:
            prior.append(row)
    latest = selected[-1].get("c") if selected else None
    # The most recent completed RTH date is identified from observed bars,
    # never by taking the last arbitrary Globex bar. Holidays/partial sessions
    # fail closed rather than supplying a misleading close or range.
    prior_rth_by_day = {}
    for row in prior:
        if not isinstance(row, dict):
            continue
        try:
            ts = dt.datetime.fromtimestamp(float(row["t"]) / 1000, tz=dt.timezone.utc).astimezone(now.tzinfo)
        except (ValueError, TypeError, OverflowError, OSError, KeyError):
            continue
        if dt.time(9, 30) <= ts.time() < dt.time(16) and ts.date() < now.date():
            prior_rth_by_day.setdefault(ts.date(), []).append(row)
    prior_day = max(prior_rth_by_day) if prior_rth_by_day else None
    prior_rth = sorted(prior_rth_by_day.get(prior_day, []), key=lambda r: r["t"])
    # 5-minute ES RTH close proxy: require the actual 15:55 ET bar, not a
    # 17:55 Globex bar or a bar from an older session.
    closing = []
    for row in prior_rth:
        ts = dt.datetime.fromtimestamp(float(row["t"]) / 1000, tz=dt.timezone.utc).astimezone(now.tzinfo)
        if ts.time() == dt.time(15, 55):
            closing.append(row)
    close_bar = closing[0] if len(closing) == 1 else None
    close_proxy = safe_float((close_bar or {}).get("c"), 0.0) or None
    return {
        "ticker": front,
        "bars": selected,
        "daily_bars": [close_bar] if close_bar else [],
        "prior_rth_bars": prior_rth,
        "spot": safe_float(latest, 0.0) or None,
        "prev_settlement": close_proxy,
        "prev_settlement_bar_at": (close_bar or {}).get("t"),
        "settlement_method": "previous_session_close_proxy" if close_proxy else None,
        "status": "ok" if selected else "unavailable",
        "reason": None if selected else "Massive returned no ES Globex bars for the current overnight window",
    }


_APEX50_LAST_DATA_QUALITY = {}

def _premarket_records_with_diagnostics(futures_context, *, decision_at, target_session_date):
    """Attach bounded read-only availability reasons to the frozen research snapshot."""
    from engine.premarket_feature_provider import derive_es_features
    from engine.premarket_availability_diagnostics import diagnose
    records = derive_es_features(futures_context, decision_at=decision_at,
                                 target_session_date=target_session_date)
    records['_availability_diagnostics'] = diagnose(
        futures_context, decision_at=decision_at,
        target_session_date=target_session_date, available=records)
    return records


@app.route("/api/morning-brief", methods=["GET"])
def api_morning_brief():
    """Generate or return the cached SPX institutional morning brief.

    Query: ?refresh=1 bypasses the ET-session cache. Missing optional feeds or
    ANTHROPIC_API_KEY degrade to deterministic output instead of returning 404.
    """
    force = str(request.args.get("refresh", "")).strip().lower() in {"1", "true", "yes", "on"}
    refresh_narrative = str(request.args.get("refresh_narrative", "")).strip().lower() in {"1", "true", "yes", "on"}
    ticker = request.args.get("ticker", "SPX").strip().upper() or "SPX"
    try:
        from engine.session_intelligence import classify_session
        session_context = classify_session().to_dict()
    except Exception:
        session_context = {"state": "UNKNOWN", "brief_mode": "PREMARKET", "label": "Unknown", "market_open": False, "narrative_policy": "FALLBACK"}
    validation_started = time.perf_counter()
    stage_started = validation_started
    provider_timings = {}
    stage_timings = {}
    try:
        from engine.morning_brief import generate_morning_brief
        from engine.daily_key_levels_adapters import compute_atm_straddle_iv_details
        from engine.options.polygon_chain import fetch_expirations, fetch_chain
        from engine.options.options_data_bus import normalize_chain

        # Bound the independent provider calls and fetch them concurrently.
        pool = ThreadPoolExecutor(max_workers=5, thread_name_prefix="morning-brief")
        futures = {
            "flow": pool.submit(quantdata_flow_snapshot, ticker),
            "daily": pool.submit(get_daily_bars, ticker, 260),
            "intraday": pool.submit(get_intraday_bars, ticker, 1, 3),
            "volume": pool.submit(_volume_profile_bundle, ticker, 2, 5),
            "futures": pool.submit(_morning_es_context),
        }
        fetched = {}
        for name, future in futures.items():
            provider_started = time.perf_counter()
            try:
                fetched[name] = future.result(timeout=20)
                provider_timings[name] = {"status": "ok", "latency_ms": round((time.perf_counter() - provider_started) * 1000, 1)}
            except Exception as exc:
                future.cancel()
                fetched[name] = {} if name in {"flow", "volume", "futures"} else []
                provider_timings[name] = {"status": "degraded", "latency_ms": round((time.perf_counter() - provider_started) * 1000, 1), "error": f"{type(exc).__name__}: {exc}"}
                print(f"[MORNING_BRIEF] {name} unavailable: {type(exc).__name__}: {exc}", flush=True)
        pool.shutdown(wait=False, cancel_futures=True)
        stage_timings["providers"] = round((time.perf_counter() - stage_started) * 1000, 1)
        stage_started = time.perf_counter()

        flow = fetched["flow"] if isinstance(fetched["flow"], dict) else {}
        daily = fetched["daily"] if isinstance(fetched["daily"], list) else []
        intraday = fetched["intraday"] if isinstance(fetched["intraday"], list) else []
        volume = fetched["volume"] if isinstance(fetched["volume"], dict) else {}
        futures_context = fetched["futures"] if isinstance(fetched["futures"], dict) else {}
        canonical = _morning_brief_market_state(flow, volume)

        ranges = [
            safe_float(b.get("h")) - safe_float(b.get("l"))
            for b in daily[-20:]
            if safe_float(b.get("h")) > 0 and safe_float(b.get("l")) > 0
        ]
        adr_val = (sum(ranges) / len(ranges)) if ranges else None

        # Expected Move feed: Polygon/Massive SPX option snapshots. Select the
        # nearest expiration whose 16:00 ET settlement is still in the future,
        # normalize the ATM call/put quotes, then derive straddle + mean ATM IV.
        # The Daily Key Levels engine prefers the straddle-implied move and uses
        # IV as an agreement check/fallback.
        straddle = None
        atm_iv = None
        time_to_expiry_frac = None
        options_feed = {
            "source": "polygon",
            "expiration": None,
            "call_contracts": 0,
            "put_contracts": 0,
            "status": "unavailable",
            "error": None,
        }
        try:
            spot = safe_float(canonical.get("price") or flow.get("stock_price"), 0.0)
            if not POLYGON_API_KEY:
                raise RuntimeError("POLYGON_API_KEY is not configured")
            if spot <= 0:
                raise RuntimeError("SPX spot is unavailable")

            underlying = os.getenv("POLYGON_OPTIONS_UNDERLYING", "I:SPX").strip() or "I:SPX"
            expirations = fetch_expirations(
                safe_get_json,
                underlying=underlying,
                side="CALL",
                next_page=_polygon_next_page,
            )
            now = now_et()
            expiration = None
            expiry_dt = None
            for exp in expirations:
                try:
                    exp_date = dt.date.fromisoformat(str(exp))
                    candidate = dt.datetime.combine(exp_date, dt.time(16, 0), tzinfo=now.tzinfo)
                except Exception:
                    continue
                if candidate > now:
                    expiration, expiry_dt = str(exp), candidate
                    break
            if not expiration or expiry_dt is None:
                raise RuntimeError("no unexpired SPX option expiration returned")

            raw_calls = fetch_chain(
                safe_get_json, expiration, "CALL",
                underlying=underlying,
                next_page=_polygon_next_page,
                spot=spot,
                window_pct=0.03,
            )
            raw_puts = fetch_chain(
                safe_get_json, expiration, "PUT",
                underlying=underlying,
                next_page=_polygon_next_page,
                spot=spot,
                window_pct=0.03,
            )
            calls = normalize_chain(raw_calls, symbol="SPX", source="polygon")
            puts = normalize_chain(raw_puts, symbol="SPX", source="polygon")
            straddle, atm_iv, em_diag = compute_atm_straddle_iv_details(calls, puts, spot)

            # IV expected move uses annualized calendar time to the selected
            # expiration. The straddle remains authoritative when available.
            seconds_left = max(0.0, (expiry_dt - now).total_seconds())
            time_to_expiry_frac = seconds_left / (365.0 * 24.0 * 60.0 * 60.0)
            options_feed.update({
                "expiration": expiration,
                "call_contracts": len(calls),
                "put_contracts": len(puts),
                "status": "ok" if straddle is not None and straddle != "[FEED REQUIRED]" else "incomplete",
                "diagnostics": em_diag,
                "fallback_used": em_diag.get("price_method") == "last_trade_fallback",
            })
        except Exception as exc:
            options_feed["error"] = f"{type(exc).__name__}: {exc}"
            print(f"[MORNING_BRIEF] options expected-move feed unavailable: {options_feed['error']}", flush=True)
        stage_timings["expected_move"] = round((time.perf_counter() - stage_started) * 1000, 1)
        stage_started = time.perf_counter()

        # APEX 50.2: load persisted prior/composite profile context before
        # building the deterministic brief. Current-session profile is saved
        # after generation so later sessions can reference it.
        profile_context = {}
        try:
            from engine.profile_history import load_profile_context
            profile_context = load_profile_context(ticker, now_et().date().isoformat())
        except Exception as profile_load_exc:
            print(f"[APEX50.2] profile history load unavailable: {type(profile_load_exc).__name__}: {profile_load_exc}", flush=True)
        live_profile_levels = (volume.get("profile") or {}).get("levels") or {}
        vp_extra = {**live_profile_levels, **profile_context}
        stage_timings["profile_history_load"] = round((time.perf_counter() - stage_started) * 1000, 1)
        stage_started = time.perf_counter()

        from engine.premarket_feature_provider import derive_es_features
        with _MORNING_BRIEF_LOCK:
            payload = generate_morning_brief(
                cache=_MORNING_BRIEF_CACHE,
                narrative_cache=_MORNING_NARRATIVE_CACHE,
                force=force,
                refresh_narrative=refresh_narrative,
                async_narrative=True,
                defer_async_enqueue=True,
                session_context=session_context,
                canonical_ms=canonical,
                flow_snapshot=flow,
                daily_bars=daily,
                intraday_1m_bars=intraday,
                straddle=straddle,
                iv=atm_iv,
                time_to_close_frac=time_to_expiry_frac,
                atr_val=atr(daily),
                adr_val=adr_val,
                vp_extra=vp_extra,
                expected_move_confidence=(options_feed.get("diagnostics") or {}).get("confidence"),
                expected_move_source_evidence={
                    "provider": options_feed.get("source"),
                    "expiration": options_feed.get("expiration"),
                    "quote_selection": options_feed.get("diagnostics"),
                    "atm_straddle_premium": straddle,
                    "atm_iv": atm_iv,
                    "time_to_expiry_year_fraction": time_to_expiry_frac,
                    "captured_at": now_et().isoformat(),
                },
                decision_time_futures_context=futures_context,
                premarket_provider_records=_premarket_records_with_diagnostics(
                    futures_context, decision_at=now_et().isoformat(),
                    target_session_date=str(session_context.get("target_session_date") or now.date().isoformat())),
                overnight_bars=futures_context.get("bars") or [],
                es_daily_bars=futures_context.get("daily_bars") or [],
                es_spot=futures_context.get("spot"),
                proxy_instrument=futures_context.get("ticker") or "ES",
            )
        stage_timings["brief_generation"] = round((time.perf_counter() - stage_started) * 1000, 1)
        for timing_name, timing_value in ((payload.get("generation_timing") or {}).items()):
            stage_timings[f"brief_{timing_name}"] = timing_value
        stage_started = time.perf_counter()
        payload["options_feed"] = options_feed
        payload["futures_feed"] = {k: v for k, v in futures_context.items() if k not in {"bars", "daily_bars", "prior_rth_bars"}}
        payload["session_context"] = session_context
        # APEX 50.4.2: unknown gamma is explicitly unconfirmed and reference-only.
        structured = payload.get("structured") or {}
        gamma_regime = str(structured.get("gamma_regime") or "unknown").lower()
        gamma_directional = gamma_regime not in {"unknown", "unavailable", "none", ""}
        structured["gamma_semantics"] = {
            "regime": gamma_regime,
            "status": "CONFIRMED" if gamma_directional else "UNCONFIRMED",
            "confidence": 1.0 if gamma_directional else 0.0,
            "directional_logic_enabled": gamma_directional,
            "reference_only": not gamma_directional,
        }
        if not gamma_directional:
            for item in structured.get("trade_map") or []:
                if isinstance(item, dict):
                    item["condition"] = str(item.get("condition") or "").replace("confirmed Gamma Flip", "reported zero-gamma reference")
                    item["implication"] = str(item.get("implication") or "").replace(
                        "Local zero-crossing reference; use with the dealer gamma regime.",
                        "Reference only; directional dealer-gamma interpretation is unavailable."
                    )
            payload["markdown"] = str(payload.get("markdown") or "").replace(
                "Below confirmed Gamma Flip", "Below reported zero-gamma reference"
            ).replace(
                "Local zero-crossing reference; use with the dealer gamma regime.",
                "Reference only; directional dealer-gamma interpretation is unavailable."
            )
        payload["structured"] = structured
        try:
            from engine.profile_history import save_profile
            save_profile(now_et().date().isoformat(), ticker, volume.get("profile") or {})
            payload["profile_history"] = {
                "saved": True,
                "prior_sessions_loaded": int(profile_context.get("profile_history_sessions") or 0),
            }
        except Exception as profile_save_exc:
            payload["profile_history"] = {"saved": False, "error": f"{type(profile_save_exc).__name__}: {profile_save_exc}"}
        stage_timings["profile_history_save"] = round((time.perf_counter() - stage_started) * 1000, 1)
        stage_started = time.perf_counter()

        try:
            from engine.data_quality import build_morning_registry
            registry = build_morning_registry(
                structured=payload.get("structured") or {},
                options_feed=options_feed,
                flow=flow,
                overnight_meta=futures_context,
                provider_flags={
                    "polygon": bool(POLYGON_API_KEY),
                    "massive": bool(MASSIVE_API_KEY or POLYGON_API_KEY),
                    "quantdata": bool(QUANTDATA_API_KEY),
                    "tradingview": bool(os.getenv("TV_WEBHOOK_SECRET") or os.getenv("TRADINGVIEW_SECRET")),
                    "benzinga": bool(BENZINGA_API_KEY or MASSIVE_API_KEY),
                },
            )
            payload["data_quality"] = registry.report()
            # APEX 65.6.5: application_version now means the deployed runtime.
            # Preserve the data-quality engine version separately instead of
            # presenting an old Morning Brief patch name as the application.
            payload["data_quality"]["legacy_application_version"] = "50.4.2.1_NARRATIVE_CACHE_TARGET_SESSION_HOTFIX"
            payload["data_quality"]["application_version"] = VERSION
            payload["data_quality"]["component_version"] = payload["data_quality"].get("version")
            payload["data_quality"]["schema_version"] = payload["data_quality"].get("version")
            payload["data_quality"]["stabilization_build"] = APEX_STABILIZATION_BUILD
            payload["data_quality"]["runtime_release_version"] = VERSION
            if not gamma_directional:
                gamma_point = ((payload["data_quality"].get("points") or {}).get("gamma_regime") or {})
                if gamma_point:
                    gamma_point.update({
                        "confidence": 0.0,
                        "status": "UNCONFIRMED",
                        "reason": "Provider did not supply a directional dealer gamma regime",
                    })
            global _APEX50_LAST_DATA_QUALITY
            _APEX50_LAST_DATA_QUALITY = payload["data_quality"]
        except Exception as dq_exc:
            payload["data_quality"] = {"score": 0.0, "error": f"{type(dq_exc).__name__}: {dq_exc}"}
        stage_timings["data_quality"] = round((time.perf_counter() - stage_started) * 1000, 1)
        stage_started = time.perf_counter()

        # APEX 50.4.1: make raw ES and SPX-normalized settlement explicit.
        raw_es_settlement = safe_float(futures_context.get("prev_settlement"), 0.0) or None
        normalized_spx_settlement = None
        for level in ((payload.get("structured") or {}).get("levels") or []):
            if isinstance(level, dict) and level.get("kind") == "prev_settlement":
                normalized_spx_settlement = safe_float(level.get("price"), 0.0) or None
                break
        payload["settlement_normalization"] = {
            "raw_es_settlement": raw_es_settlement,
            "normalized_spx_settlement": normalized_spx_settlement,
            "basis_adjustment": round(normalized_spx_settlement - raw_es_settlement, 2) if raw_es_settlement is not None and normalized_spx_settlement is not None else None,
            "normalization_method": "ES_TO_SPX_BASIS" if raw_es_settlement is not None and normalized_spx_settlement is not None else None,
        }
        payload["ticker"] = ticker
        try:
            from engine.version import MORNING_BRIEF_VERSION
        except Exception:
            MORNING_BRIEF_VERSION = "50.4.2.1_NARRATIVE_CACHE_TARGET_SESSION_HOTFIX"
        payload["version"] = MORNING_BRIEF_VERSION
        payload["version_scope"] = "component"
        if apex65_apply_build_identity is not None:
            apex65_apply_build_identity(
                payload, component_name="morning_brief",
                component_version=MORNING_BRIEF_VERSION,
                runtime_release_version=VERSION,
            )
        else:
            payload["runtime_release_version"] = VERSION
            payload["component_version"] = MORNING_BRIEF_VERSION
            payload["stabilization_build"] = APEX_STABILIZATION_BUILD
        payload["section_profile"] = "EXECUTIVE_5"
        payload["operational_status"] = {
            "session": session_context,
            "brief_mode": session_context.get("brief_mode"),
            "narrative": payload.get("narrative_status"),
            "narrative_source": payload.get("narrative_source"),
            "data_quality": (payload.get("data_quality") or {}).get("score"),
            "latency_ms": round((time.perf_counter() - validation_started) * 1000, 1),
            "providers_healthy": all(v.get("status") == "ok" for v in provider_timings.values()),
        }
        total_before_validation = round((time.perf_counter() - validation_started) * 1000, 1)
        try:
            from engine.morning_brief_validation import derive_status, validate_payload, record
            validation = validate_payload(payload, duration_ms=total_before_validation)
            stage_timings["validation"] = round((time.perf_counter() - stage_started) * 1000, 1)
            stage_timings["total"] = round((time.perf_counter() - validation_started) * 1000, 1)
            record({
                "ok": not validation["errors"],
                "status": derive_status(validation["errors"], validation["warnings"]),
                "duration_ms": stage_timings["total"],
                "timing": stage_timings,
                "providers": provider_timings,
                "warnings": validation["warnings"],
                "errors": validation["errors"],
                "sections": validation["sections"],
                "section_profile": validation["section_profile"],
                "required_sections": validation["required_sections"],
                "missing_required_sections": validation["missing_required_sections"],
                "profile_history_state": validation["profile_history_state"],
                "gamma_state": {
                    "regime": (payload.get("structured") or {}).get("gamma_regime"),
                    "directional_logic_enabled": str((payload.get("structured") or {}).get("gamma_regime") or "unknown").lower() not in {"unknown", "unavailable", "none", ""},
                },
                "settlement_normalization": payload["settlement_normalization"],
                "cache": {"forced_refresh": force, "refresh_narrative": refresh_narrative, "payload_cached": bool(payload.get("cached")), "narrative_source": payload.get("narrative_source")},
                "data_quality_score": (payload.get("data_quality") or {}).get("score"),
                "fallback_count": len((payload.get("data_quality") or {}).get("fallbacks") or []),
                "missing_count": len((payload.get("data_quality") or {}).get("missing") or []),
            })
        except Exception as validation_exc:
            print(f"[APEX50.4] validation recorder unavailable: {type(validation_exc).__name__}: {validation_exc}", flush=True)
        # APEX 49: persist the exact morning evidence so the evening review can
        # survive deploys/restarts and validate against what was actually shown.
        # APEX 50.6.2.2: persist a minimal canonical session context on durable storage
        # before the forecast archive so LTPE can recover after deploy/restart.
        try:
            from engine.canonical_session_context import save_from_morning_brief
            payload["canonical_session_context"] = save_from_morning_brief(payload, symbol=ticker)
        except Exception as context_store_exc:
            payload["canonical_session_context"] = {
                "ok": False, "error": f"{type(context_store_exc).__name__}: {context_store_exc}"
            }
            print(f"[APEX50.6.2.2] canonical context persistence unavailable: {type(context_store_exc).__name__}: {context_store_exc}", flush=True)
        # APEX 50.6.4.1: resolve LTPE from the exact Morning Brief payload so the
        # dashboard cannot mix a different live/session snapshot into next levels.
        # This also removes the fragile second browser request from the critical UI path.
        try:
            from engine.level_transition_probability import current_transition_path
            payload["next_level_path"] = current_transition_path(
                payload, direction="UP", max_steps=6,
            )
            payload["next_level_path"]["integration_mode"] = "MORNING_BRIEF_CANONICAL"
        except Exception as path_exc:
            payload["next_level_path"] = {
                "ok": False,
                "error": "LTPE_EMBEDDED_PATH_FAILURE",
                "exception_type": type(path_exc).__name__,
                "steps": [],
                "integration_mode": "MORNING_BRIEF_CANONICAL",
                "probability_policy": "EVIDENCE_ONLY_NO_FABRICATION",
            }

        archive_started = time.perf_counter()
        try:
            from engine.evening_recap_service import save_morning_snapshot
            payload["forecast_archive"] = save_morning_snapshot(payload, ticker=ticker)
        except Exception as recap_store_exc:
            payload["forecast_archive"] = {
                "archived": False,
                "error": f"{type(recap_store_exc).__name__}: {recap_store_exc}",
            }
            print(f"[APEX49.1] morning snapshot persistence unavailable: {type(recap_store_exc).__name__}: {recap_store_exc}", flush=True)
        archive_ms = round((time.perf_counter() - archive_started) * 1000, 1)

        # APEX 50.6.5.4: Anthropic persistence + worker scheduling is launched only
        # after the deterministic payload and official archive are ready, and the
        # launcher performs no SQLite/network work on this request thread.
        async_request = payload.pop("_async_narrative_request", None)
        enqueue_started = time.perf_counter()
        enqueue_state = None
        if isinstance(async_request, dict):
            try:
                from engine.async_narrative import enqueue_nonblocking
                enqueue_state = enqueue_nonblocking(**async_request)
            except Exception as enqueue_exc:
                enqueue_state = {
                    "status": "ENQUEUE_FAILED",
                    "error": f"{type(enqueue_exc).__name__}: {enqueue_exc}",
                    "nonblocking": True,
                }
        async_enqueue_ms = round((time.perf_counter() - enqueue_started) * 1000, 1)
        if enqueue_state is not None:
            payload["async_narrative_enqueue"] = enqueue_state

        response_ready_ms = round((time.perf_counter() - validation_started) * 1000, 1)
        payload["response_timing"] = {
            "providers_ms": stage_timings.get("providers"),
            "deterministic_generation_ms": stage_timings.get("brief_generation"),
            "archive_ms": archive_ms,
            "async_enqueue_ms": async_enqueue_ms,
            "response_ready_ms": response_ready_ms,
            "anthropic_waited_inline": False,
            "version": "50.6.5.4_NONBLOCKING_MORNING_BRIEF",
        }
        if isinstance(payload.get("operational_status"), dict):
            payload["operational_status"]["latency_ms"] = response_ready_ms
        return jsonify(payload)
    except Exception as exc:
        print(f"[MORNING_BRIEF] generation failed: {type(exc).__name__}: {exc}", flush=True)
        try:
            from engine.morning_brief_validation import record
            record({"ok": False, "status": "FAILED", "duration_ms": round((time.perf_counter() - validation_started) * 1000, 1), "timing": stage_timings, "providers": provider_timings, "warnings": [], "errors": [f"{type(exc).__name__}: {exc}"], "sections": {}, "cache": {"forced_refresh": force}})
        except Exception:
            pass
        try:
            from engine.version import MORNING_BRIEF_VERSION as _brief_error_version
        except Exception:
            _brief_error_version = "50.4.2.3_ANALYTICS_TYPE_INTEGRITY_HOTFIX"
        return jsonify({
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "ticker": ticker,
            "version": _brief_error_version,
        }), 500





@app.route("/api/morning-brief/narrative-status", methods=["GET"])
def api_morning_brief_narrative_status():
    """APEX 50.6.5.3: read persisted asynchronous Anthropic narrative state."""
    try:
        from engine.async_narrative import job_key, get_job
        target = str(request.args.get("target_session_date") or "").strip()
        mode = str(request.args.get("brief_mode") or "NEXT_SESSION_PREP").strip().upper()
        if not target:
            try:
                from engine.session_intelligence import classify_session
                sc = classify_session().to_dict()
                target = str(sc.get("target_session_date") or sc.get("source_session_date") or now_et().date().isoformat())
                mode = str(sc.get("brief_mode") or mode).upper()
            except Exception:
                target = now_et().date().isoformat()
        key = job_key(target, mode)
        job = get_job(key)
        if not job:
            return jsonify({"ok": True, "status": "NOT_FOUND", "job_key": key, "target_session_date": target, "brief_mode": mode, "version": "50.6.5.4_NONBLOCKING_MORNING_BRIEF"})
        job["ok"] = True
        return jsonify(job)
    except Exception as exc:
        return jsonify({"ok": False, "status": "UNAVAILABLE", "error": f"{type(exc).__name__}: {exc}", "version": "50.6.5.4_NONBLOCKING_MORNING_BRIEF"}), 200

@app.route("/api/morning-brief/validation", methods=["GET"])
def api_morning_brief_validation():
    """APEX 50.4 production validation snapshot for the latest Morning Brief."""
    try:
        from engine.morning_brief_validation import latest
        return jsonify(latest())
    except Exception as exc:
        return jsonify({"ok": False, "status": "FAILED", "error": f"{type(exc).__name__}: {exc}", "version": VERSION}), 500

@app.route("/api/data-quality", methods=["GET"])
def api_data_quality():
    """APEX 50 last Morning Brief data-completeness evidence."""
    return jsonify({"ok": True, **(_APEX50_LAST_DATA_QUALITY or {
        "version": "50.0.0_INSTITUTIONAL_DATA_FUSION",
        "score": 0.0,
        "status": "WAITING_FOR_MORNING_BRIEF",
        "providers": {},
        "missing": [],
    })})

@app.route("/api/morning-brief/history", methods=["GET"])
def api_morning_brief_history():
    """Review index for immutable Morning Brief forecasts."""
    try:
        from engine.evening_recap_service import morning_history
        return jsonify(morning_history(request.args.get("limit", 60)))
    except Exception as exc:
        return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}", "version": VERSION}), 500

@app.route("/api/morning-brief/archive/<session_date>", methods=["GET"])
def api_morning_brief_archive_detail(session_date):
    """Return the immutable official Morning Brief for a historical session."""
    try:
        dt.date.fromisoformat(session_date)
        from engine.evening_recap_service import get_morning_snapshot
        payload = get_morning_snapshot(session_date)
        if payload is None:
            return jsonify({"ok": False, "status": "NOT_FOUND", "session_date": session_date}), 404
        return jsonify({**payload, "cached": True, "archive_review": True})
    except ValueError as exc:
        return jsonify({"ok": False, "error": f"invalid date: {exc}", "version": VERSION}), 400

@app.route("/api/morning-brief/archive-status", methods=["GET"])
def api_morning_brief_archive_status():
    """Return whether an immutable official forecast exists for a session."""
    try:
        from engine.evening_recap_service import morning_archive_status
        requested = request.args.get("date", "").strip()
        session_date = dt.date.fromisoformat(requested).isoformat() if requested else now_et().date().isoformat()
        return jsonify(morning_archive_status(session_date))
    except ValueError as exc:
        return jsonify({"ok": False, "error": f"invalid date: {exc}", "version": VERSION}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}", "version": VERSION}), 500


@app.route("/api/evening-recap", methods=["GET"])
def api_evening_recap():
    """APEX 49 completed-session validation of the persisted Morning Brief.

    Query:
      date=YYYY-MM-DD  session to review (defaults to latest completed ET session)
      refresh=1        rebuild instead of returning the persisted recap
      ticker=SPX       underlying (SPX is canonical for this build)
    """
    ticker = request.args.get("ticker", "SPX").strip().upper() or "SPX"
    force = str(request.args.get("refresh", "")).strip().lower() in {"1", "true", "yes", "on"}
    try:
        from engine.evening_recap_service import generate_evening_recap, get_morning_snapshot
        now = now_et()
        requested = request.args.get("date", "").strip()
        if requested:
            session_date = dt.date.fromisoformat(requested).isoformat()
        else:
            # Before the close, recap the prior weekday; after 16:05 ET, use today.
            candidate = now.date() if now.time() >= dt.time(16, 5) else now.date() - dt.timedelta(days=1)
            while candidate.weekday() >= 5:
                candidate -= dt.timedelta(days=1)
            session_date = candidate.isoformat()
        morning = get_morning_snapshot(session_date)
        if not morning:
            return jsonify({
                "ok": False,
                "status": "MORNING_BRIEF_REQUIRED",
                "error": f"No official Morning Brief was archived for {session_date}",
                "detail": (
                    "The Evening Recap requires the first Morning Brief generated for the session. "
                    "Generate the Morning Brief before the next market session; APEX 49.1 will archive it automatically."
                ),
                "session_date": session_date,
                "ticker": ticker,
                "version": VERSION,
            }), 404
        # Use the same Polygon aggregate provider as the Morning Brief, but
        # request only the selected session. The prior 21-day/1-minute request
        # could exceed Polygon's 5,000-row limit and omit the newest bars.
        bars = get_intraday_bars_for_date(ticker, session_date, 1)
        payload = generate_evening_recap(
            morning=morning,
            intraday_bars=bars,
            session_date=session_date,
            ticker=ticker,
            force=force,
        )
        payload["application_version"] = VERSION
        return jsonify(payload)
    except ValueError as exc:
        return jsonify({"ok": False, "error": f"invalid date: {exc}", "version": VERSION}), 400
    except Exception as exc:
        # Preserve the complete traceback in production logs.  APEX 69.10.36.1
        # keeps route imports behind evening_recap_service so concurrent Morning
        # Brief / Evening Recap requests cannot directly initialize the heavy
        # implementation module from two Flask route paths.
        app.logger.exception("[APEX49] evening recap failed")
        return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}", "version": VERSION}), 500


@app.route("/api/evening-recap/history", methods=["GET"])
def api_evening_recap_history():
    """APEX 49 rolling forecast-validation record."""
    try:
        from engine.evening_recap_service import recap_history
        return jsonify(recap_history(request.args.get("limit", 30)))
    except Exception as exc:
        return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}", "version": VERSION}), 500


@app.route("/api/auction_state")
def api_auction_state():
    """Compact auction-state endpoint for Ribbon/Story/Trade Coach integration."""
    ticker = request.args.get("ticker", "SPX").strip().upper()
    days = max(1, min(int(request.args.get("days", "1")), 5))
    multiplier = int(request.args.get("tf", "5"))
    multiplier = multiplier if multiplier in (1, 5, 15) else 5
    try:
        bundle = _volume_profile_bundle(ticker=ticker, days=days, multiplier=multiplier)
        return jsonify({
            "ok": True,
            "version": VERSION,
            "ticker": bundle.get("ticker"),
            "updated_at": bundle.get("updated_at"),
            "updated_at_et": bundle.get("updated_at_et"),
            "profile_levels": (bundle.get("profile") or {}).get("levels", {}),
            "auction": bundle.get("auction"),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "version": VERSION, "ticker": ticker}), 500


@app.route("/api/charts/state")
def api_charts_state():
    """APEX 6.0.2 chart-state endpoint for the Lightweight Charts frontend."""
    days = max(1, min(int(request.args.get("days", "2")), 5))  # default 2 — shows prior RTH + overnight
    multiplier = int(request.args.get("tf", "5"))
    multiplier = multiplier if multiplier in (1, 5, 15) else 5
    dev_mode = request.args.get("dev", "0") in {"1", "true", "yes", "on"}
    try:
        es_payload = _chart_payload_for_lightweight("ES", days, multiplier)
        spx_payload = _chart_payload_for_lightweight("SPX", days, multiplier)
        spx_flow = quantdata_flow_snapshot("SPX")
        spx_gamma = {
            "stock_price": spx_flow.get("stock_price"),
            "call_wall": spx_flow.get("call_wall"),
            "put_wall": spx_flow.get("put_wall"),
            "zero_gamma": spx_flow.get("zero_gamma"),
            "active_gamma_flip": spx_flow.get("active_gamma_flip"),
            "raw_zero_gamma": spx_flow.get("raw_zero_gamma"),
            "zero_gamma_method": spx_flow.get("zero_gamma_method"),
            "zero_gamma_confidence": spx_flow.get("zero_gamma_confidence"),
            "gex_score": spx_flow.get("gex_score"),
            "gex_status": spx_flow.get("gex_status"),
            "quality_flags": spx_flow.get("quality_flags", []),
            "diagnostics": spx_flow.get("gamma_diagnostics"),
        }
        if build_market_state_v6 is not None:
            market_state = build_market_state_v6(
                es_chart={**es_payload, "currentClose": es_payload.get("currentClose")},
                spx_chart={**spx_payload, "currentClose": spx_payload.get("currentClose")},
                spx_gamma=spx_gamma,
                spx_flow=spx_flow,
                session=session_status(),
            )
        else:
            market_state = {"version": VERSION, "session": session_status(), "gamma": spx_gamma, "flow": spx_flow}

        gamma_levels = {
            "call_wall": spx_gamma.get("call_wall"),
            "put_wall": spx_gamma.get("put_wall"),
            "active_gamma_flip": spx_gamma.get("active_gamma_flip") or spx_gamma.get("zero_gamma"),
        }
        if dev_mode:
            gamma_levels["raw_zero_gamma"] = spx_gamma.get("raw_zero_gamma")

        volume_bundle = _volume_profile_bundle(ticker="SPX", days=days, multiplier=multiplier)
        profile_levels = ((volume_bundle.get("profile") or {}).get("levels") or {})
        auction_state = volume_bundle.get("auction") or {}
        vp_levels = {
            "poc": profile_levels.get("poc"),
            "vah": profile_levels.get("vah"),
            "val": profile_levels.get("val"),
        }

        spx_payload["levels"] = {**spx_payload.get("levels", {}), **gamma_levels, **vp_levels}
        spx_payload["volumeProfile"] = volume_bundle.get("profile")
        spx_payload["auction"] = auction_state

        # ES levels: apply basis offset to all SPX-derived levels so they
        # align correctly on the ES price scale (~+40 to +55 pts above SPX).
        es_close  = safe_float(es_payload.get("currentClose") or 0, 0.0)
        spx_close = safe_float(spx_payload.get("currentClose") or 0, 0.0)
        basis_pts = round(es_close - spx_close, 2) if es_close > 0 and spx_close > 0 else 0.0

        def _shift(v):
            """Add basis to a numeric level value; pass through None."""
            try:
                f = float(v)
                return round(f + basis_pts, 2)
            except (TypeError, ValueError):
                return v

        es_gamma_levels = {k: _shift(v) for k, v in gamma_levels.items()}
        es_vp_levels    = {k: _shift(v) for k, v in vp_levels.items()}
        es_payload["levels"]  = {**es_payload.get("levels", {}), **es_gamma_levels, **es_vp_levels}
        es_payload["basis"]   = basis_pts
        es_payload["volumeProfile"] = volume_bundle.get("profile")
        es_payload["auction"] = auction_state
        es_payload["includeRawZeroGamma"] = False
        spx_payload["includeRawZeroGamma"] = dev_mode
        market_state["volume_profile"] = volume_bundle.get("profile")
        market_state["auction"] = auction_state

        return jsonify({
            "ok": True,
            "version": VERSION,
            "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "updated_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
            "market_state": market_state,
            "volume_profile": volume_bundle.get("profile"),
            "auction": auction_state,
            "charts": {"ES": es_payload, "SPX": spx_payload},
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "version": VERSION}), 500



@app.route("/api/confidence_timeline")
def api_confidence_timeline():
    ticker = request.args.get("ticker", ASSISTANT_TICKER).upper()
    return jsonify(_confidence_timeline_payload(ticker))


@app.route("/api/confidence_timeline/reset", methods=["POST"])
def api_confidence_timeline_reset():
    ticker = request.args.get("ticker", ASSISTANT_TICKER).upper()
    with CONFIDENCE_TIMELINE_LOCK:
        CONFIDENCE_TIMELINE[ticker] = []
    return jsonify({
        "ok": True,
        "version": VERSION,
        "ticker": ticker,
        "message": "Confidence timeline reset",
        "updated_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
    })


@app.route("/api/market_health")
def api_market_health():
    """Readiness report for live/pre-market/closed-session diagnostics."""
    try:
        session_ctx = market_session_context()
        charts = api_charts_state().get_json(silent=True) if hasattr(api_charts_state(), "__call__") else None
    except Exception:
        charts = None
        session_ctx = market_session_context()

    try:
        flow = quantdata_flow_snapshot("SPX")
    except Exception as e:
        flow = {"error": str(e)}

    gamma_ok = bool(flow.get("call_wall") and flow.get("put_wall") and flow.get("zero_gamma"))
    flow_ok = flow.get("flow_score") is not None and flow.get("order_flow_score") is not None
    chart_payload = charts or {}
    chart_spx = ((chart_payload.get("charts") or {}).get("SPX") or {}) if isinstance(chart_payload, dict) else {}
    chart_es = ((chart_payload.get("charts") or {}).get("ES") or {}) if isinstance(chart_payload, dict) else {}
    spx_candles = len(chart_spx.get("candles") or [])
    es_available = bool(chart_es.get("isFutures") and chart_es.get("dataAvailable"))
    spx_chart_ok = spx_candles > 0

    market_open = bool(session_ctx.get("is_tradeable_session"))
    trend_status = "OK" if market_open and spx_chart_ok else "WAITING_FOR_SESSION" if not market_open else "DATA_MISSING"
    structure_status = "OK" if market_open and spx_chart_ok else "WAITING_FOR_SESSION" if not market_open else "DATA_MISSING"
    execution_status = "WAITING_FOR_PINE" if market_open else "MARKET_CLOSED"
    risk_status = "OK" if safe_float(flow.get("stock_price"), 0) > 0 else "PRICE_MISSING"

    checks = {
        "session": session_ctx.get("session"),
        "gamma": "OK" if gamma_ok else "DATA_MISSING",
        "flow": "OK" if flow_ok else "DATA_MISSING",
        "charts_spx": "OK" if spx_chart_ok else "DATA_MISSING",
        "es_feed": "OK" if es_available else "ES_UNAVAILABLE",
        "risk": risk_status,
        "trend": trend_status,
        "structure": structure_status,
        "execution": execution_status,
    }
    blocking = [k for k, v in checks.items() if v in {"DATA_MISSING", "PRICE_MISSING"}]
    overall = "READY_FOR_OPEN" if not market_open and gamma_ok and flow_ok and spx_chart_ok else "READY" if market_open and not blocking else "CHECK_WARNINGS"
    return jsonify({
        "ok": True,
        "version": VERSION,
        "overall": overall,
        "checks": checks,
        "session_context": session_ctx,
        "notes": [
            "Closed-market nulls are expected for opening range, session POC, fresh Pine execution, and live session structure.",
            "ES_UNAVAILABLE means Polygon futures data is unavailable and the ES panel may use SPX fallback.",
        ],
        "data": {
            "spx_price": flow.get("stock_price") or chart_spx.get("currentClose"),
            "call_wall": flow.get("call_wall"),
            "put_wall": flow.get("put_wall"),
            "zero_gamma": flow.get("zero_gamma"),
            "spx_candles": spx_candles,
            "es_symbol": chart_es.get("symbol"),
        },
        "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "updated_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
    })


# CHART_HTML replaced by templates/chart.html

# =============================================================================
# APEX 6.3.2 — INSTITUTIONAL FLOW TAPE
# =============================================================================

FLOW_TAPE_DEFAULT_TICKERS = ["SPY", "QQQ", "SPX", "NVDA", "TSLA"]
FLOW_TAPE_DEFAULT_MIN_PREMIUM = 250_000


from engine.scanner_entrypoint_policy import quantdata_consolidated_size


def _fetch_flow_tape_rows(tickers: List[str], size_per_ticker: int = 50) -> List[dict]:
    """Fetch raw QuantData consolidated order-flow rows for a list of tickers."""
    if not QUANTDATA_API_KEY or not ORDER_FLOW_ENABLED:
        return []
    headers = {"Authorization": f"Bearer {QUANTDATA_API_KEY}", "Content-Type": "application/json"}
    all_rows: List[dict] = []
    for ticker in tickers:
        if BREAKER.is_open("quantdata_order_flow"):
            break
        qd_ticker = "SPX" if ticker.upper() in {"SPXW", "$SPX", "I:SPX"} else ticker.upper()
        payload = {
            "filter": {"ticker": qd_ticker},
            "size": quantdata_consolidated_size(size_per_ticker),
            "sort": {"field": "tradeTime", "direction": "DESCENDING"},
        }
        data = safe_post_json(
            f"{QUANTDATA_BASE_URL}/options/tool/order-flow/consolidated",
            payload, headers=headers, timeout=20,
        )
        BREAKER.record_failure("quantdata_order_flow") if data is None else BREAKER.record_success("quantdata_order_flow")
        rows = rows_from_tool_response(data)
        for r in rows:
            if isinstance(r, dict):
                if not r.get("ticker"):
                    r["ticker"] = qd_ticker
                all_rows.append(r)
    return all_rows


def _compute_engine_health(last: dict) -> tuple:
    """Shared engine health computation (APEX 8.0).

    Returns (health_rows, counts) where counts = {green, yellow, red, total}.
    Used by /api/engine_health and /api/mission_control.
    """
    engines_checked = [
        ("gamma",                   "gamma_regime"),
        ("auction_intelligence",    "auction_intelligence"),
        ("dealer_positioning",      "dealer_positioning"),
        ("flow_intelligence_2",     "flow_intelligence_2"),
        ("options_chain",           "options_chain"),
        ("volatility",              "volatility"),
        ("rotation",                "rotation"),
        ("market_drivers",          "market_drivers"),
        ("strike_magnets",          "strike_magnets"),
        ("institutional_intelligence", "institutional_intelligence"),
        ("execution_intelligence",  "execution_intelligence"),
        ("story",                   "story"),
        ("trade_coach",             "trade_coach"),
        ("playbook",                "playbook"),
    ]

    health_rows = []
    available_count = 0
    for label, key in engines_checked:
        obj = last.get(key)
        if isinstance(obj, dict) and obj.get("available"):
            status   = "GREEN"
            qflags   = obj.get("quality_flags") or []
            status   = "YELLOW" if qflags else "GREEN"
            exec_ms  = obj.get("execution_ms") or 0
            err      = obj.get("error")
            available_count += 1
        elif isinstance(obj, dict):
            status   = "YELLOW"
            qflags   = obj.get("quality_flags") or ["AVAILABLE_KEY_MISSING"]
            exec_ms  = 0
            err      = obj.get("error")
        elif obj is None:
            status   = "RED"
            qflags   = ["NOT_IN_LAST_RESULT"]
            exec_ms  = 0
            err      = "Engine output missing from last scan"
        else:
            status   = "YELLOW"
            qflags   = ["UNEXPECTED_TYPE"]
            exec_ms  = 0
            err      = None

        health_rows.append({
            "engine":   label,
            "status":   status,
            "error":    err,
            "flags":    qflags[:3],
            "exec_ms":  exec_ms,
        })

    timed_out = last.get("timed_out_components") or []
    for row in health_rows:
        if row["engine"] in timed_out:
            row["status"] = "YELLOW"
            row["flags"].append("TIMED_OUT_LAST_RUN")

    counts = {
        "green":  sum(1 for r in health_rows if r["status"] == "GREEN"),
        "yellow": sum(1 for r in health_rows if r["status"] == "YELLOW"),
        "red":    sum(1 for r in health_rows if r["status"] == "RED"),
        "total":  len(health_rows),
        "available": available_count,
    }
    return health_rows, counts


@app.route("/api/engine_health")
def api_engine_health():
    """GET /api/engine_health — per-engine health dashboard (APEX 8.0).

    Returns Green/Yellow/Red status for every engine based on last run.
    Reads from STATE["last_result"] populated by /api/institutional_os.
    """
    with STATE_LOCK:
        last = STATE.get("last_result") or {}

    health_rows, counts = _compute_engine_health(last)
    timed_out = last.get("timed_out_components") or []

    return jsonify({
        "ok":               True,
        "version":          VERSION,
        "engines_total":    counts["total"],
        "engines_available": counts["available"],
        "engines_red":      counts["red"],
        "engines_yellow":   counts["yellow"],
        "timed_out_last":   timed_out,
        "last_response_ms": last.get("response_ms"),
        "last_partial":     last.get("partial", False),
        "engines":          health_rows,
    })


@app.route("/api/execution_intelligence")
def api_execution_intelligence():
    """GET /api/execution_intelligence?ticker=SPX — is NOW the moment to enter?"""
    ticker = normalize_signal_ticker(request.args.get("ticker", ASSISTANT_TICKER))
    with STATE_LOCK:
        cached = STATE.get("last_result") or {}
    eie = cached.get("execution_intelligence")
    if eie and isinstance(eie, dict):
        return jsonify({"ok": True, "ticker": ticker, **eie})
    return jsonify({
        "ok": False, "available": False,
        "reason": "Execution intelligence not yet computed. Run a scan first.",
        "quality_flags": ["NOT_YET_COMPUTED"],
    })


@app.route("/api/market_drivers")
def api_market_drivers():
    """GET /api/market_drivers?ticker=SPX — which stocks are moving the index."""
    ticker = normalize_signal_ticker(request.args.get("ticker", ASSISTANT_TICKER))
    with STATE_LOCK:
        cached = STATE.get("last_result") or {}
    md = cached.get("market_drivers")
    if md and isinstance(md, dict):
        return jsonify({"ok": True, "ticker": ticker, **md})
    return jsonify({"ok": False, "available": False,
                    "reason": "Market drivers not yet computed. Run a scan first.",
                    "quality_flags": ["NOT_YET_COMPUTED"]})


@app.route("/api/strike_magnets")
def api_strike_magnets():
    """GET /api/strike_magnets?ticker=SPX — price magnet map."""
    ticker = normalize_signal_ticker(request.args.get("ticker", ASSISTANT_TICKER))
    with STATE_LOCK:
        cached = STATE.get("last_result") or {}
    sm = cached.get("strike_magnets")
    if sm and isinstance(sm, dict):
        return jsonify({"ok": True, "ticker": ticker, **sm})
    # Try live build if gamma data available
    gamma = cached.get("gamma_regime") or {}
    ms    = cached.get("market_state") or {}
    if gamma and STRIKE_MAGNET_AVAILABLE and build_strike_magnets is not None:
        try:
            sm = build_strike_magnets(gamma_regime=gamma, market_state=ms, dte=0.0)
            return jsonify({"ok": True, "ticker": ticker, **sm})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)})
    return jsonify({"ok": False, "available": False,
                    "reason": "Strike magnets require a completed scan cycle.",
                    "quality_flags": ["NOT_YET_COMPUTED"]})


@app.route("/api/dealer_positioning")
def api_dealer_positioning():
    """GET /api/dealer_positioning?ticker=SPX — full dealer positioning object."""
    ticker = normalize_signal_ticker(request.args.get("ticker", ASSISTANT_TICKER))
    with STATE_LOCK:
        cached = STATE.get("last_result") or {}
    dp = cached.get("dealer_positioning")
    if dp and isinstance(dp, dict):
        return jsonify({"ok": True, "ticker": ticker, **dp})
    return jsonify({"ok": False, "available": False,
                    "reason": "Dealer positioning not yet computed.",
                    "quality_flags": ["NOT_YET_COMPUTED"]})


@app.route("/api/options_chain_intelligence")
def api_options_chain_intelligence():
    """GET /api/options_chain_intelligence?ticker=SPX — options chain intel."""
    ticker = normalize_signal_ticker(request.args.get("ticker", ASSISTANT_TICKER))
    with STATE_LOCK:
        cached = STATE.get("last_result") or {}
    oc = cached.get("options_chain")
    if oc and isinstance(oc, dict):
        return jsonify({"ok": True, "ticker": ticker, **oc})
    return jsonify({"ok": False, "available": False,
                    "reason": "Options chain intelligence not yet computed.",
                    "quality_flags": ["NOT_YET_COMPUTED"]})


@app.route("/api/institutional_intelligence")
def api_institutional_intelligence():
    """GET /api/institutional_intelligence?ticker=SPX — canonical intelligence object."""
    ticker = normalize_signal_ticker(request.args.get("ticker", ASSISTANT_TICKER))
    with STATE_LOCK:
        cached = STATE.get("last_result") or {}
    ii = cached.get("institutional_intelligence")
    if ii and isinstance(ii, dict):
        return jsonify({"ok": True, "ticker": ticker, **ii})
    return jsonify({"ok": False, "available": False,
                    "reason": "Institutional intelligence not yet computed. Run a scan first.",
                    "quality_flags": ["NOT_YET_COMPUTED"]})


# =============================================================================
# APEX 8.0 — MISSION CONTROL (composite decision endpoint)
# =============================================================================

def _build_expected_path(last: dict) -> dict:
    """Compose the Expected Path block from already-computed engine outputs.

    Zero new math — pure composition of strike magnets, dealer walls,
    volume profile levels, and the II highest-probability scenario.
    """
    ms  = last.get("market_state") or {}
    sm  = last.get("strike_magnets") or {}
    ii  = last.get("institutional_intelligence") or {}
    dp  = last.get("dealer_positioning") or {}

    def _f(v, d=0.0):
        try:
            return float(v)
        except (TypeError, ValueError):
            return d

    price = _f(ms.get("price")) or _f(sm.get("price"))
    if not price:
        return {"available": False, "reason": "No price in last scan."}

    levels = []
    seen = set()

    def _add(strike, label, kind, note=""):
        s = _f(strike)
        if s <= 0:
            return
        key = round(s, 1)
        # Dedupe levels within 2 pts, keep first (higher-priority) label
        for k in seen:
            if abs(k - key) < 2:
                return
        seen.add(key)
        levels.append({
            "level":    round(s, 2),
            "label":    label,
            "kind":     kind,
            "note":     note,
            "distance": round(s - price, 2),
            "side":     "ABOVE" if s > price else "BELOW",
        })

    # Magnets first (already ranked by score in the engine)
    for m in (sm.get("magnets") or []):
        if isinstance(m, dict):
            _add(m.get("strike"), (m.get("type") or "MAGNET").replace("_", " ").title(),
                 "MAGNET", m.get("role") or "")

    # Dealer walls (may duplicate magnets — dedupe handles it)
    d_gamma = dp.get("gamma") or {}
    _add(d_gamma.get("call_wall"),  "Call Wall",  "DEALER", "Dealer resistance")
    _add(d_gamma.get("put_wall"),   "Put Wall",   "DEALER", "Dealer support")
    _add(d_gamma.get("zero_gamma"), "Zero Gamma", "DEALER", "Regime flip level")

    # Value area
    _add(ms.get("vah"), "VAH", "VALUE", "Value area high")
    _add(ms.get("poc"), "POC", "VALUE", "Point of control")
    _add(ms.get("val"), "VAL", "VALUE", "Value area low")

    above = sorted([l for l in levels if l["side"] == "ABOVE"], key=lambda l: l["level"])[:5]
    below = sorted([l for l in levels if l["side"] == "BELOW"], key=lambda l: -l["level"])[:5]

    pin_prob = _f(ii.get("pin_probability"))
    return {
        "available":      True,
        "current_price":  round(price, 2),
        "scenario":       ii.get("highest_probability_scenario") or "",
        "institutional_bias": ii.get("institutional_bias") or "NEUTRAL",
        "pin": {
            "level":       sm.get("nearest_magnet"),
            "type":        sm.get("nearest_type"),
            "probability": round(pin_prob, 1),
            "risk":        sm.get("pin_risk") or "LOW",
            "watch":       sm.get("watch") or "",
        },
        "levels_above":   above,
        "levels_below":   below,
    }


@app.route("/api/mission_control")
def api_mission_control():
    """GET /api/mission_control?ticker=SPX — APEX 8.0 composite decision payload.

    One lightweight call answering: What are institutions doing? Should I trade?
    Is now the moment? What is the expected path?

    Pure composition from STATE["last_result"] — never triggers a scan, never
    calls external APIs. Stable contract for the Mission Control workspace,
    Telegram, and future clients.
    """
    ticker = normalize_signal_ticker(request.args.get("ticker", ASSISTANT_TICKER))

    with STATE_LOCK:
        last = STATE.get("last_result") or {}
        exec_hist = list(SCANNER_STATE.get("exec_score_history", []))

    if not last:
        return jsonify({
            "ok": False, "available": False, "version": VERSION,
            "reason": "No scan completed yet. Mission Control populates after the first /api/institutional_os cycle.",
            "quality_flags": ["NOT_YET_COMPUTED"],
        })

    ii   = last.get("institutional_intelligence") or {}
    eie  = last.get("execution_intelligence") or {}
    cons = last.get("consensus") or {}
    ici  = last.get("ici") or {}
    risk = last.get("risk") or {}
    ms   = last.get("market_state") or {}
    fi2  = last.get("flow_intelligence_2") or {}
    ai   = last.get("auction_intelligence") or {}
    dp   = last.get("dealer_positioning") or {}
    coach = last.get("trade_coach") or {}

    health_rows, health_counts = _compute_engine_health(last)

    # Freshness
    updated_at = last.get("updated_at_et") or last.get("updated_at") or ""
    session_state = str(ii.get("session_state") or last.get("session_state") or session_status())

    # Decision block
    exec_prob   = eie.get("exec_probability")
    stage       = eie.get("stage") or "WATCH"
    n_bull      = int(cons.get("n_bullish") or 0)
    n_bear      = int(cons.get("n_bearish") or 0)
    n_engines   = int(cons.get("n_engines") or 0)
    aligned     = max(n_bull, n_bear)

    decision = {
        "institutional_bias":       ii.get("institutional_bias") or "NEUTRAL",
        "overall_score":            ii.get("overall_score"),
        "execution_score":          exec_prob,
        "stage":                    stage,
        "stage_color":              eie.get("stage_color"),
        "stage_description":        eie.get("stage_description"),
        "trigger_active":           bool(eie.get("trigger_active")),
        "timing":                   eie.get("timing"),
        "timing_note":              eie.get("timing_note"),
        "institutional_confidence": ici.get("ici"),
        "confidence_label":         ici.get("ici_label"),
        "confidence_color":         ici.get("ici_color"),
        "engine_agreement": {
            "aligned":  aligned,
            "total":    n_engines,
            "bullish":  n_bull,
            "bearish":  n_bear,
            "neutral":  int(cons.get("n_neutral") or 0),
            "label":    cons.get("consensus_label") or "",
        },
        "decision_state":           ii.get("decision_state") or last.get("decision_state") or "NO_TRADE",
        "recommendation":           cons.get("recommendation") or last.get("recommendation") or "",
        "action":                   cons.get("action") or "",
        "narrative":                ii.get("executive_summary") or last.get("executive_summary") or "",
        "pine_confirmed":           bool(eie.get("pine_confirmed") or ii.get("pine_confirmed")),
    }

    # Trade card — active when exec stage is ARMED/EXECUTE or trigger fired
    card_active = bool(eie.get("trigger_active")) or stage in ("ARMED", "EXECUTE")
    approved    = risk.get("approved_side") or ""
    trade_card = {
        "active":        card_active and bool(risk.get("entry_zone")),
        "direction":     approved,
        "probability":   exec_prob,
        "entry_zone":    risk.get("entry_zone"),
        "stop":          risk.get("stop"),
        "target1":       risk.get("target1"),
        "target2":       risk.get("target2"),
        "rr_to_t1":      risk.get("rr_to_t1"),
        "rr_to_t2":      risk.get("rr_to_t2"),
        "contract_hint": risk.get("contract_hint"),
        "invalidation":  eie.get("invalidation") or "",
        "coach_state":   coach.get("state") or "",
    }

    payload = {
        "ok":              True,
        "available":       True,
        "version":         VERSION,
        "ticker":          ticker,
        "updated_at_et":   updated_at,
        "session_state":   session_state,
        "stale":           bool(last.get("stale")),
        "partial":         bool(last.get("partial")),
        "engine_health":   health_counts,
        "engine_health_rows": [
            {"engine": r["engine"], "status": r["status"]} for r in health_rows
        ],
        "decision":        decision,
        "trade_card":      trade_card,
        "expected_path":   _build_expected_path(last),
        "consensus":       [
            {"engine": v.get("engine"), "vote": v.get("vote"),
             "strength": v.get("strength"), "skipped": v.get("skipped", False)}
            for v in (cons.get("vote_table") or []) if isinstance(v, dict)
        ],
        "why_bullets":     eie.get("why_bullets") or [],
        "primary_risk":    ii.get("primary_risk") or "",
        "exec_score_history": exec_hist,
        "flow": {
            "bias":       ii.get("flow_bias") or ms.get("flow_bias") or "MIXED",
            "conviction": ii.get("flow_conviction"),
            "urgency":    ii.get("flow_urgency") or fi2.get("urgency") or "LOW",
            "contradictions": ii.get("flow_contradictions") or [],
        },
        "dealer": {
            "gamma_regime": ii.get("gamma_regime") or "NEUTRAL_GAMMA",
            "bias":         ii.get("dealer_bias") or "NEUTRAL",
            "pin_probability": ii.get("pin_probability"),
        },
        "auction": {
            "state":      ii.get("auction_state") or "UNKNOWN",
            "acceptance": ii.get("acceptance") or "",
        },
        "price": ms.get("price"),
    }

    # APEX 11.0C — surface the live decision modules on Mission Control. Both are
    # pure read-only reads of the same composed `last` bus; neither triggers a scan
    # or an external call, so they respect the endpoint's "pure composition"
    # contract. Failures are non-fatal: a missing module degrades its own panel to
    # unavailable rather than 500-ing the whole workspace.
    try:
        from engine.probability_distribution import build_probability_distribution
        payload["probability_distribution"] = build_probability_distribution(last)
    except Exception as _pd_err:
        payload["probability_distribution"] = {"available": False, "error": str(_pd_err)}

    try:
        from engine.confirmation_scanner import scan_confirmation
        # SPX direction is an INPUT the scanner confirms — read it off the decision
        # already made, never let the scanner form one.
        _spx_dir = (last.get("approved_side") or cons.get("leading_side")
                    or (last.get("flow") or {}).get("approved_side")
                    or (last.get("flow") or {}).get("bias"))
        _rot = last.get("rotation") if isinstance(last.get("rotation"), dict) else {}
        _assets = dict(last.get("confirmation_assets") or {})
        if _rot:
            _assets.setdefault("rotation", _rot.get("regime") or _rot.get("state"))
        payload["confirmation_scan"] = scan_confirmation(spx_direction=_spx_dir, assets=_assets)
    except Exception as _cs_err:
        payload["confirmation_scan"] = {"available": False, "error": str(_cs_err)}

    return jsonify(payload)


@app.route("/api/flow_tape")
def api_flow_tape():
    """APEX 6.3.2 Institutional Flow Tape endpoint.

    GET /api/flow_tape?tickers=SPY,QQQ,SPX,NVDA,TSLA&min_premium=250000&size=50

    Returns normalized, classified, importance-scored tape rows plus a summary.
    """
    raw_tickers = request.args.get("tickers", ",".join(FLOW_TAPE_DEFAULT_TICKERS))
    tickers = [t.strip().upper() for t in raw_tickers.split(",") if t.strip()]
    if not tickers:
        tickers = list(FLOW_TAPE_DEFAULT_TICKERS)
    min_premium = float(request.args.get("min_premium", str(FLOW_TAPE_DEFAULT_MIN_PREMIUM)))
    size = int(request.args.get("size", "50"))
    size = quantdata_consolidated_size(size)

    if not FLOW_TAPE_AVAILABLE or build_flow_tape is None:
        return jsonify({
            "ok": False,
            "error": "Flow tape engine not available",
            "version": VERSION,
            "tickers": tickers,
            "rows": [],
        }), 503

    if not QUANTDATA_API_KEY or not ORDER_FLOW_ENABLED:
        return jsonify({
            "ok": True,
            "status": "NOT_CONFIGURED",
            "version": VERSION,
            "tickers": tickers,
            "rows": [],
            "summary": {
                "buy_premium": 0, "sell_premium": 0, "net_premium": 0,
                "sweep_count": 0, "block_count": 0, "row_count": 0,
                "tape_bias": "MIXED",
            },
            "message": "Set QUANTDATA_API_KEY and ORDER_FLOW_ENABLED=true to enable the flow tape.",
            "updated_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        })

    try:
        raw_rows = _fetch_flow_tape_rows(tickers, size_per_ticker=size)
        with STATE_LOCK:
            _flow_last = STATE.get("last_result") or {}
        _flow_market = _flow_last.get("market_state") if isinstance(_flow_last.get("market_state"), dict) else {}
        _flow_prices = {}
        _spx_price = _flow_market.get("price") or _flow_last.get("price")
        if _spx_price:
            _flow_prices["SPX"] = _spx_price
            _flow_prices["SPXW"] = _spx_price
        tape = build_flow_tape(
            raw_rows, tickers, min_premium=min_premium,
            current_prices=_flow_prices,
        )
        tape["version"] = VERSION
        tape["updated_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        tape["updated_at_et"] = now_et().strftime("%Y-%m-%d %H:%M:%S ET")
        return jsonify(tape)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "version": VERSION, "tickers": tickers}), 500


# =============================================================================
# APEX 6.4.0 — REPLAY & POST-TRADE ANALYTICS
# =============================================================================

REVIEW_DB_PATH = os.getenv("REVIEW_DB_PATH", DB_PATH)
REPLAY_STORE_LOCK = threading.RLock()

# In-memory replay store indexed by session date string (YYYY-MM-DD)
# Structure: { "2026-06-28": [frame_dict, ...] }
REPLAY_STORE: Dict[str, List[Dict[str, Any]]] = {}
REPLAY_MAX_FRAMES_PER_SESSION = int(os.getenv("REPLAY_MAX_FRAMES", "480"))


def _init_review_db() -> None:
    """Create post-trade review tables if they don't exist."""
    try:
        db_dir = os.path.dirname(REVIEW_DB_PATH)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        conn = canonical_sqlite_connect(REVIEW_DB_PATH, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS trade_reviews (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticker TEXT NOT NULL,
                    side TEXT,
                    entry_time TEXT,
                    exit_time TEXT,
                    entry_price REAL,
                    exit_price REAL,
                    contract TEXT,
                    pnl REAL,
                    reason_entered TEXT,
                    reason_exited TEXT,
                    followed_plan INTEGER DEFAULT 1,
                    mistakes TEXT,
                    lesson TEXT,
                    screenshot_url TEXT,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS replay_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_date TEXT NOT NULL,
                    frame_time TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    snapshot_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_replay_session ON replay_snapshots (session_date, ticker, frame_time)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_review_ticker ON trade_reviews (ticker, entry_time)")
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        print(f"APEX 6.4.0 review DB init failed (non-fatal): {e}", flush=True)


def _store_replay_frame(session_date: str, frame_time: str, ticker: str, snapshot: Dict[str, Any]) -> None:
    """Persist a replay frame to SQLite (best-effort; never raises)."""
    try:
        import json
        conn = canonical_sqlite_connect(REVIEW_DB_PATH, timeout=5)
        try:
            conn.execute(
                "INSERT INTO replay_snapshots (session_date, frame_time, ticker, snapshot_json) VALUES (?,?,?,?)",
                (session_date, frame_time, ticker, json.dumps(snapshot, default=str))
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def _record_replay_frame(ticker: str, snapshot: Dict[str, Any]) -> None:
    """Called by the background scanner on each cycle to build the intraday replay store."""
    import json
    session_key = now_et().strftime("%Y-%m-%d")
    frame_time = now_et().strftime("%H:%M:%S")
    frame = {
        "session_date": session_key,
        "frame_time": frame_time,
        "ticker": ticker,
        "snapshot": snapshot,
    }
    with REPLAY_STORE_LOCK:
        session_frames = REPLAY_STORE.setdefault(session_key, [])
        # Evict oldest frames beyond the cap
        if len(session_frames) >= REPLAY_MAX_FRAMES_PER_SESSION:
            del session_frames[0]
        session_frames.append(frame)
    # Best-effort persist to DB
    _store_replay_frame(session_key, frame_time, ticker, snapshot)


# APEX 24.2 — the canonical /api/replay/session route is owned by the
# institutional replay engine, which delegates here for the legacy intraday
# session index contract (?ticker=&date=). This helper is intentionally not
# route-decorated to avoid a duplicate registration.
def api_replay_session():
    """APEX 6.4.0 — Legacy intraday replay session index (helper).

    GET /api/replay/session?ticker=SPX&date=YYYY-MM-DD

    Returns summary of available replay frames for the requested session date.
    Pulls from in-memory store (today) or SQLite (historical).
    """
    import json
    ticker = request.args.get("ticker", "SPX").upper()
    date_str = request.args.get("date", now_et().strftime("%Y-%m-%d"))
    try:
        # Try in-memory first (today's session)
        with REPLAY_STORE_LOCK:
            frames = [f for f in REPLAY_STORE.get(date_str, [])
                      if f.get("ticker", "").upper() == ticker]
        if not frames:
            # Fallback: query SQLite for historical
            try:
                conn = canonical_sqlite_connect(REVIEW_DB_PATH, timeout=5)
                conn.row_factory = sqlite3.Row
                try:
                    rows = conn.execute(
                        "SELECT frame_time, snapshot_json FROM replay_snapshots "
                        "WHERE session_date=? AND ticker=? ORDER BY frame_time ASC LIMIT 480",
                        (date_str, ticker)
                    ).fetchall()
                    frames = [
                        {"session_date": date_str, "frame_time": r["frame_time"],
                         "ticker": ticker,
                         "snapshot": json.loads(r["snapshot_json"]) if r["snapshot_json"] else {}}
                        for r in rows
                    ]
                finally:
                    conn.close()
            except Exception:
                frames = []

        return jsonify({
            "ok": True,
            "version": VERSION,
            "ticker": ticker,
            "session_date": date_str,
            "frame_count": len(frames),
            "frames": [
                {
                    "frame_index": i,
                    "frame_time": f.get("frame_time", ""),
                    "decision_state": (f.get("snapshot") or {}).get("decision_state", ""),
                    "ici": (f.get("snapshot") or {}).get("confidence", None),
                    "price": (f.get("snapshot") or {}).get("stock_price", None),
                }
                for i, f in enumerate(frames)
            ],
            "updated_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "version": VERSION}), 500


@app.route("/api/replay/frame")
def api_replay_frame():
    """APEX 6.4.0 — Single replay frame.

    GET /api/replay/frame?ticker=SPX&date=YYYY-MM-DD&time=HH:MM

    Returns the full APEX snapshot for the nearest frame matching the requested time.
    """
    import json
    ticker = request.args.get("ticker", "SPX").upper()
    date_str = request.args.get("date", now_et().strftime("%Y-%m-%d"))
    time_str = request.args.get("time", "")

    try:
        # In-memory first
        with REPLAY_STORE_LOCK:
            day_frames = [f for f in REPLAY_STORE.get(date_str, [])
                          if f.get("ticker", "").upper() == ticker]

        if not day_frames:
            conn = canonical_sqlite_connect(REVIEW_DB_PATH, timeout=5)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    "SELECT frame_time, snapshot_json FROM replay_snapshots "
                    "WHERE session_date=? AND ticker=? ORDER BY frame_time ASC LIMIT 480",
                    (date_str, ticker)
                ).fetchall()
                day_frames = [
                    {"frame_time": r["frame_time"],
                     "snapshot": json.loads(r["snapshot_json"]) if r["snapshot_json"] else {}}
                    for r in rows
                ]
            finally:
                conn.close()

        if not day_frames:
            return jsonify({
                "ok": True,
                "status": "NO_FRAMES",
                "ticker": ticker,
                "session_date": date_str,
                "frame": None,
                "message": f"No replay data available for {ticker} on {date_str}.",
            })

        # Find nearest frame by time
        if time_str:
            target = time_str[:5]  # HH:MM
            best = min(day_frames, key=lambda f: abs(
                _time_to_minutes(f.get("frame_time", "00:00")) - _time_to_minutes(target)
            ))
        else:
            best = day_frames[-1]

        return jsonify({
            "ok": True,
            "version": VERSION,
            "ticker": ticker,
            "session_date": date_str,
            "frame_time": best.get("frame_time"),
            "frame": best.get("snapshot") or {},
            "total_frames": len(day_frames),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "version": VERSION}), 500


def _time_to_minutes(t: str) -> int:
    """Convert HH:MM or HH:MM:SS to total minutes since midnight."""
    parts = (t or "00:00").replace(":", "").ljust(6, "0")
    try:
        return int(parts[:2]) * 60 + int(parts[2:4])
    except Exception:
        return 0


@app.route("/api/review/trade", methods=["POST"])
def api_review_trade_post():
    """APEX 6.4.0 — Log a trade review.

    POST /api/review/trade
    Body (JSON):
    {
      "ticker": "SPX",
      "side": "CALL",
      "entry_time": "09:47",
      "exit_time": "10:12",
      "entry_price": 7352.0,
      "exit_price": 7365.0,
      "contract": "SPX 7350C 0DTE",
      "pnl": 420.0,
      "reason_entered": "Pine ENTER_CALL, POC support, bullish tape sweeps",
      "reason_exited": "Hit T1 target",
      "followed_plan": true,
      "mistakes": "",
      "lesson": "Entry near VWAP/POC confluence was ideal.",
      "screenshot_url": ""
    }
    """
    try:
        body = request.get_json(force=True, silent=True) or {}
        ticker = str(body.get("ticker", "SPX")).upper()
        side = str(body.get("side", "")).upper()
        entry_time = str(body.get("entry_time", ""))
        exit_time = str(body.get("exit_time", ""))
        entry_price = body.get("entry_price")
        exit_price = body.get("exit_price")
        contract = str(body.get("contract", ""))
        pnl = body.get("pnl")
        reason_entered = str(body.get("reason_entered", ""))
        reason_exited = str(body.get("reason_exited", ""))
        followed_plan = int(bool(body.get("followed_plan", True)))
        mistakes = str(body.get("mistakes", ""))
        lesson = str(body.get("lesson", ""))
        screenshot_url = str(body.get("screenshot_url", ""))

        conn = canonical_sqlite_connect(REVIEW_DB_PATH, timeout=10)
        try:
            cursor = conn.execute(
                """INSERT INTO trade_reviews
                   (ticker,side,entry_time,exit_time,entry_price,exit_price,
                    contract,pnl,reason_entered,reason_exited,followed_plan,
                    mistakes,lesson,screenshot_url)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (ticker, side, entry_time, exit_time, entry_price, exit_price,
                 contract, pnl, reason_entered, reason_exited, followed_plan,
                 mistakes, lesson, screenshot_url)
            )
            conn.commit()
            new_id = cursor.lastrowid
        finally:
            conn.close()

        return jsonify({
            "ok": True,
            "version": VERSION,
            "id": new_id,
            "message": f"Trade review #{new_id} saved.",
            "updated_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "version": VERSION}), 500


@app.route("/api/review/trades")
def api_review_trades():
    """APEX 6.4.0 — List trade reviews.

    GET /api/review/trades?ticker=SPX&limit=50
    """
    try:
        ticker = request.args.get("ticker", "").upper()
        limit = max(1, min(int(request.args.get("limit", "100")), 500))
        conn = canonical_sqlite_connect(REVIEW_DB_PATH, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            if ticker:
                rows = conn.execute(
                    "SELECT * FROM trade_reviews WHERE ticker=? ORDER BY id DESC LIMIT ?",
                    (ticker, limit)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM trade_reviews ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
        finally:
            conn.close()
        trades = [dict(r) for r in rows]
        return jsonify({
            "ok": True,
            "version": VERSION,
            "ticker": ticker or "ALL",
            "count": len(trades),
            "trades": trades,
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "version": VERSION}), 500


@app.route("/api/review/summary")
def api_review_summary():
    """APEX 6.4.0 — Post-trade review analytics summary.

    GET /api/review/summary?ticker=SPX
    """
    try:
        ticker = request.args.get("ticker", "").upper()
        conn = canonical_sqlite_connect(REVIEW_DB_PATH, timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            if ticker:
                rows = conn.execute(
                    "SELECT * FROM trade_reviews WHERE ticker=? ORDER BY id ASC", (ticker,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM trade_reviews ORDER BY id ASC"
                ).fetchall()
        finally:
            conn.close()

        trades = [dict(r) for r in rows]
        if not trades:
            return jsonify({
                "ok": True,
                "version": VERSION,
                "ticker": ticker or "ALL",
                "trade_count": 0,
                "summary": {"message": "No trade reviews logged yet."},
            })

        total = len(trades)
        with_pnl = [t for t in trades if t.get("pnl") is not None]
        winners = [t for t in with_pnl if (t.get("pnl") or 0) > 0]
        losers  = [t for t in with_pnl if (t.get("pnl") or 0) <= 0]
        win_rate = round(len(winners) / max(len(with_pnl), 1) * 100, 1)
        avg_pnl  = round(sum(t["pnl"] for t in with_pnl) / max(len(with_pnl), 1), 2) if with_pnl else None
        avg_win  = round(sum(t["pnl"] for t in winners) / max(len(winners), 1), 2) if winners else None
        avg_loss = round(sum(t["pnl"] for t in losers) / max(len(losers), 1), 2) if losers else None
        followed = sum(1 for t in trades if t.get("followed_plan"))
        plan_rate = round(followed / total * 100, 1)

        # Common mistakes
        mistake_counts: Dict[str, int] = {}
        for t in trades:
            for m in (t.get("mistakes") or "").split(";"):
                m = m.strip()
                if m:
                    mistake_counts[m] = mistake_counts.get(m, 0) + 1
        top_mistakes = sorted(mistake_counts.items(), key=lambda x: -x[1])[:5]

        # Lessons
        lessons = [t.get("lesson", "").strip() for t in trades if (t.get("lesson") or "").strip()]

        # Average R (if available: avg_win / abs(avg_loss))
        avg_r = None
        if avg_win and avg_loss and avg_loss < 0:
            avg_r = round(avg_win / abs(avg_loss), 2)

        return jsonify({
            "ok": True,
            "version": VERSION,
            "ticker": ticker or "ALL",
            "trade_count": total,
            "summary": {
                "win_rate_pct":     win_rate,
                "winner_count":     len(winners),
                "loser_count":      len(losers),
                "avg_pnl":          avg_pnl,
                "avg_win":          avg_win,
                "avg_loss":         avg_loss,
                "avg_r":            avg_r,
                "followed_plan_pct": plan_rate,
                "top_mistakes":     [{"mistake": m, "count": c} for m, c in top_mistakes],
                "recent_lessons":   lessons[-5:],
            },
            "updated_at_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
        })
    except Exception as e:
        return jsonify({"ok": False, "error": str(e), "version": VERSION}), 500


@app.route("/chart")
def chart_dashboard():
    """Market Intelligence Terminal — ES and SPX side by side."""
    return render_template("chart.html", version=VERSION, asset_version=STATIC_ASSET_VERSION)


# APEX 24.2.1: web imports are side-effect free by default; start_render.sh launches scanner_worker.py.
# Placed after all route registrations so direct `python app.py` and Gunicorn
# expose the same endpoints.
try:
    init_tracking_db()
except Exception as e:
    print(f"Unexpected error during tracking init (app continues, tracking disabled): {e}", flush=True)
try:
    _init_review_db()
except Exception as e:
    print(f"APEX 6.4.0 review DB init error (non-fatal): {e}", flush=True)
try:
    init_signal_spine()
except Exception as e:
    print(f"APEX signal spine init error (non-fatal): {e}", flush=True)
try:
    import signal_evaluator as _sigeval
    _sigeval.init_signal_eval_db()
    SIGEVAL_AVAILABLE = True
    # APEX 7.6.1 — rehydrate the in-memory Pine signal log from the durable table.
    # /api/signal_log serves SCANNER_STATE["signal_log"], which starts empty on every
    # boot, so before this the dashboard's Pine Signal Log looked empty after each
    # restart/deploy even though /tv_signal had persisted every signal to SQLite.
    try:
        _restored = _sigeval.recent_signals(50)
        if _restored:
            with STATE_LOCK:
                SCANNER_STATE["signal_log"] = _restored
            print(f"signal_evaluator: rehydrated {len(_restored)} signal(s) from disk.", flush=True)
    except Exception as _hyd_err:
        print(f"signal log rehydrate skipped (non-fatal): {_hyd_err}", flush=True)
except Exception as e:
    SIGEVAL_AVAILABLE = False
    print(f"APEX signal_evaluator init error (non-fatal): {e}", flush=True)
try:
    # Trade Command Center + E*TRADE sandbox adapter (isolated module).
    # Non-fatal: if anything here fails to import or register, the rest of APEX
    # is completely unaffected — the trade routes simply won't be available.
    from engine.execution.trade_routes import register_trade_routes

    from engine.options.spx_quote import SpxQuote as _SpxQuote
    _SPX_QUOTE = _SpxQuote(
        lambda *a, **k: safe_get_json(*a, **k),
        lambda: get_intraday_bars_for_date("SPX", now_et().date().isoformat()))

    def _spx_spot_provider():
        """SPX price for choosing which strikes to load. It may be an old one."""
        try:
            with STATE_LOCK:
                lr = STATE.get("last_result") or {}
            price = safe_float((lr.get("market_state") or {}).get("price"), 0.0)
        except Exception:
            price = 0.0
        # The dashboard's result is empty after every worker restart.
        return price if price > 0 else _SPX_QUOTE.get(minute_bars=False).get("price")

    def _spx_expected_path_provider():
        try:
            with STATE_LOCK:
                lr = STATE.get("last_result") or {}
            r = lr.get("risk") or {}
            return r.get("target1") or r.get("target2")
        except Exception:
            return None

    def _spx_candles_provider(days, tf):
        # Reuse APEX's existing SPX cash fetch (I:SPX) — real index bars.
        return _chart_fetch_bars("I:SPX", days=days, multiplier=tf)

    # Real SPX option chain + expirations from Polygon (feeds the OptionsDataBus,
    # ahead of the E*TRADE sandbox fallback).
    from engine.options import polygon_chain as _polygon_chain
    _POLY_UNDERLYING = os.getenv("POLYGON_OPTIONS_UNDERLYING", "I:SPX").strip() or "I:SPX"
    try:
        _POLY_STRIKE_WINDOW = float(os.getenv("POLYGON_STRIKE_WINDOW_PCT", "0.05"))
    except Exception:
        _POLY_STRIKE_WINDOW = 0.05

    def _poly_chain_fetcher(symbol, expiration, side):
        if not POLYGON_API_KEY:
            return None
        try:
            spot = _spx_spot_provider()
        except Exception:
            spot = None
        return _polygon_chain.fetch_chain(
            safe_get_json, expiration, side,
            underlying=_POLY_UNDERLYING, next_page=_polygon_next_page,
            spot=spot, window_pct=_POLY_STRIKE_WINDOW)

    def _poly_expirations_provider():
        if not POLYGON_API_KEY:
            return None
        return _polygon_chain.fetch_expirations(
            safe_get_json, underlying=_POLY_UNDERLYING, next_page=_polygon_next_page)

    def _premium_canonical_chain_fetcher(symbol, expiration, side):
        """Canonical premium-pricing feed: Polygon first, E*TRADE fallback."""
        rows = _poly_chain_fetcher(symbol, expiration, side)
        if rows:
            return rows
        try:
            from engine.brokers.etrade_adapter import ETradeAdapter
            result = ETradeAdapter().get_option_chain(symbol, expiration, side)
            return ((result.data or {}).get("contracts") or []) if result.ok else []
        except Exception:
            return []

    def _canonical_decision_for_governance():
        # APEX 66.4.0 — build the current authoritative canonical decision from the
        # warm institutional bus so entry previews carry a governance snapshot.
        # Returns None when no snapshot/decision is available; the execution
        # boundary then fails closed on opening new risk.
        try:
            with STATE_LOCK:
                last = dict(STATE.get("last_result") or {})
            if not last:
                return None
            from engine.institutional_decision_object import build_canonical_institutional_decision
            decision = build_canonical_institutional_decision(
                last, session_state=(last.get("session") or (last.get("market_state") or {}).get("session_state")))
            # The decision object is stamped when it is built, so an old result
            # always looked new. Its age is the age of the market data behind it.
            return {**decision, "timestamp": last.get("composed_at_epoch"),
                    "generated_at": last.get("composed_at_epoch"), "narrative": {}}
        except Exception as _gov_err:
            _observe_degradation("execution_governance", "canonical_decision_provider", _gov_err,
                                 fallback="FAIL_CLOSED_NO_DECISION", suppressed=True)
            print(f"APEX 66.4.0 governance decision unavailable (non-fatal): {_gov_err}", flush=True)
            return None

    register_trade_routes(
        app,
        spot_provider=_spx_spot_provider,
        spot_quote_provider=_SPX_QUOTE.get,
        expected_path_provider=_spx_expected_path_provider,
        spx_candles_provider=_spx_candles_provider,
        polygon_chain_fetcher=_poly_chain_fetcher,
        polygon_expirations_provider=_poly_expirations_provider,
        decision_provider=_canonical_decision_for_governance,
        alert=send_telegram,
    )
    print("APEX Trade Command Center routes registered (sandbox).", flush=True)
except Exception as e:
    print(f"Trade Command Center unavailable (non-fatal): {e}", flush=True)

# APEX 8.0 — Active Trade Director routes (isolated, non-fatal).
# Registered independently of the Trade Command Center so a failure in either
# leaves the other unaffected. All inputs are injected from existing globals —
# the Director never fetches data itself and never bypasses execution controls.
try:
    if ACTIVE_TRADE_DIRECTOR_AVAILABLE and register_director_routes is not None:

        def _atd_last_result():
            try:
                with STATE_LOCK:
                    return dict(STATE.get("last_result") or {})
            except Exception as _atd_last_err:
                _observe_degradation("active_trade_director", "last_result_provider", _atd_last_err,
                                     fallback="EMPTY_RESULT", suppressed=True)
                return {}

        def _atd_flow_snapshot(ticker):
            try:
                return quantdata_flow_snapshot(ticker)
            except Exception as _atd_flow_err:
                _observe_degradation("active_trade_director", "flow_snapshot_provider", _atd_flow_err,
                                     fallback="EMPTY_FLOW", suppressed=True)
                return {}

        def _atd_session():
            try:
                return market_session_context()
            except Exception as _atd_session_err:
                _observe_degradation("active_trade_director", "session_provider", _atd_session_err,
                                     fallback="EMPTY_SESSION", suppressed=True)
                return {}

        def _atd_signal():
            try:
                with TRADE_ASSISTANT_LOCK:
                    dec = TRADE_ASSISTANT_STATE.get("last_decision") or {}
                    sig = TRADE_ASSISTANT_STATE.get("last_signal") or {}
                return {"fresh_signal": bool(dec.get("fresh_signal")), **({} if not isinstance(sig, dict) else sig)}
            except Exception as _atd_signal_err:
                _observe_degradation("active_trade_director", "signal_provider", _atd_signal_err,
                                     fallback="EMPTY_SIGNAL", suppressed=True)
                return {}

        def _atd_open_brackets():
            try:
                from engine.execution.order_manager import manager as _order_manager
                _orders = _order_manager()
                return _orders.open_trades() if _orders else []
            except Exception as _atd_bracket_err:
                _observe_degradation("active_trade_director", "open_brackets_provider", _atd_bracket_err,
                                     fallback="EMPTY_BRACKETS", suppressed=True)
                return []

        def _atd_broker_positions():
            try:
                from engine.execution.trade_routes import _adapter as _broker_in_use
                adapter = _broker_in_use()
                if not getattr(adapter, "configured", False):
                    return []
                r = adapter.get_positions(adapter.account_id_key)
                return (r.data or {}).get("positions", []) if getattr(r, "ok", False) else []
            except Exception as _atd_broker_err:
                _observe_degradation("active_trade_director", "broker_positions_provider", _atd_broker_err,
                                     fallback="EMPTY_BROKER_POSITIONS", suppressed=True)
                return []

        def _atd_manual_position():
            try:
                with ACTIVE_POSITION_LOCK:
                    return dict(ACTIVE_POSITION)
            except Exception as _atd_manual_err:
                _observe_degradation("active_trade_director", "manual_position_provider", _atd_manual_err,
                                     fallback="EMPTY_MANUAL_POSITION", suppressed=True)
                return {}

        register_director_routes(
            app,
            last_result_provider=_atd_last_result,
            flow_snapshot_provider=_atd_flow_snapshot,
            session_provider=_atd_session,
            signal_provider=_atd_signal,
            broker_positions_provider=_atd_broker_positions,
            open_brackets_provider=_atd_open_brackets,
            manual_position_provider=_atd_manual_position,
            default_ticker=ASSISTANT_TICKER,
        )
        print(f"APEX Active Trade Director routes registered ({DIRECTOR_VERSION}).", flush=True)
except Exception as e:
    print(f"Active Trade Director unavailable (non-fatal): {e}", flush=True)

# APEX 7.2 — Range Intelligence routes (isolated, non-fatal).
# Consumes the already-composed Data Bus object (STATE["last_result"]); never
# re-fetches or recomputes existing engine output.
try:
    if RANGE_INTELLIGENCE_AVAILABLE and register_range_routes is not None:

        def _ri_last_result():
            try:
                with STATE_LOCK:
                    return dict(STATE.get("last_result") or {})
            except Exception as _ri_last_err:
                _observe_degradation("range_intelligence", "last_result_provider", _ri_last_err,
                                     fallback="EMPTY_RESULT", suppressed=False)
                return {}

        def _ri_session():
            try:
                return market_session_context()
            except Exception as _ri_session_err:
                _observe_degradation("range_intelligence", "session_provider", _ri_session_err,
                                     fallback="EMPTY_SESSION", suppressed=False)
                return {}

        def _ri_canonical(ticker="SPX"):
            """Authoritative session spot + expected-move from the Morning Brief.

            Range Intelligence and the Morning Brief must read the same canonical
            context; this returns {spot, em_low, em_high} from the cached brief
            (no provider I/O), or None so the engine falls back to VIX (flagged).
            """
            try:
                import datetime as _dt
                now = _dt.datetime.now(EASTERN) if "EASTERN" in globals() else _dt.datetime.now()
                cand = now.date() if now.time() >= _dt.time(16, 5) else now.date() - _dt.timedelta(days=1)
                while cand.weekday() >= 5:
                    cand -= _dt.timedelta(days=1)
                snapshot = None
                try:
                    from engine.evening_recap_service import get_morning_snapshot
                    snapshot = get_morning_snapshot(now.date().isoformat()) or get_morning_snapshot(cand.isoformat())
                except Exception:
                    snapshot = None
                if not snapshot and "_MORNING_BRIEF_CACHE" in globals():
                    snapshot = _MORNING_BRIEF_CACHE.get(now.date().isoformat()) or _MORNING_BRIEF_CACHE.get(cand.isoformat())
                if not isinstance(snapshot, dict):
                    return None
                structured = snapshot.get("structured") or {}
                spot = structured.get("spot") if isinstance(structured, dict) else None
                if not isinstance(structured, dict) or not structured:
                    return None
                em = structured.get("expected_move") or {}
                em_low = em.get("low") if em.get("low") is not None else em.get("lower")
                em_high = em.get("high") if em.get("high") is not None else em.get("upper")
                sp = spot if spot is not None else structured.get("spot")
                if sp is None and em_low is None and em_high is None:
                    return None
                return {"spot": sp, "em_low": em_low, "em_high": em_high}
            except Exception as _ri_canonical_err:
                _observe_degradation("range_intelligence", "canonical_provider", _ri_canonical_err,
                                     fallback="VIX_FALLBACK_OR_DATA_LIMITED", suppressed=False)
                return None

        def _ri_runtime():
            """Lightweight runtime health for degraded gating."""
            try:
                snap = _apex65_component_health_snapshot() if "_apex65_component_health_snapshot" in globals() else {}
                degraded = False
                if isinstance(snap, dict):
                    states = [str(v.get("state", "")).upper() for v in snap.values() if isinstance(v, dict)]
                    degraded = any(s in ("DEGRADED", "FAILED", "STALE") for s in states)
                sess = market_session_context() if "market_session_context" in globals() else {}
                fresh = bool((sess or {}).get("is_tradeable_session")) and not degraded
                return {"degraded": degraded, "data_fresh": fresh,
                        "state": "DEGRADED" if degraded else ("LIVE" if fresh else "PRE_OPEN")}
            except Exception as _ri_runtime_err:
                _observe_degradation("range_intelligence", "runtime_provider", _ri_runtime_err,
                                     fallback="UNKNOWN_RUNTIME_HEALTH", suppressed=True)
                return None

        register_range_routes(
            app,
            last_result_provider=_ri_last_result,
            session_provider=_ri_session,
            canonical_provider=_ri_canonical,
            runtime_provider=_ri_runtime,
            default_ticker=ASSISTANT_TICKER,
        )
        print(f"APEX Range Intelligence routes registered ({RANGE_VERSION}).", flush=True)
except Exception as e:
    print(f"Range Intelligence unavailable (non-fatal): {e}", flush=True)

# APEX 7.5.3 — Confluence route (isolated, non-fatal, read-only over the Data Bus).
try:
    if CONFLUENCE_AVAILABLE and register_confluence_routes is not None:

        def _cf_last_result():
            try:
                with STATE_LOCK:
                    return dict(STATE.get("last_result") or {})
            except Exception:
                return {}

        register_confluence_routes(app, last_result_provider=_cf_last_result)
        print(f"APEX Confluence route registered ({CONFLUENCE_VERSION}).", flush=True)
except Exception as e:
    print(f"Confluence unavailable (non-fatal): {e}", flush=True)

# APEX 7.5.4 — Event Intelligence route (isolated, non-fatal, self-contained).
try:
    if EVENT_INTEL_AVAILABLE and register_event_routes is not None:
        register_event_routes(app)
        print(f"APEX Event Intelligence route registered ({EVENT_VERSION}).", flush=True)
except Exception as e:
    print(f"Event Intelligence unavailable (non-fatal): {e}", flush=True)

# APEX 7.5.7 — Decision Intelligence route (isolated, non-fatal, read-only).
try:
    if DECISION_INTEL_AVAILABLE and register_decision_routes is not None:

        def _dc_last_result():
            try:
                with STATE_LOCK:
                    return dict(STATE.get("last_result") or {})
            except Exception:
                return {}

        register_decision_routes(app, last_result_provider=_dc_last_result)
        print(f"APEX Decision Intelligence route registered ({DECISION_VERSION}).", flush=True)
except Exception as e:
    print(f"Decision Intelligence unavailable (non-fatal): {e}", flush=True)

# APEX 7.6.0 — Premium Strategy route (isolated, non-fatal, read-only over the Data Bus).
# Consumes the already-composed bus + confluence + events; recommends the options
# STRUCTURE (debit/credit spread, iron condor, or no trade). Never re-fetches.
try:
    if PREMIUM_STRATEGY_AVAILABLE and register_premium_strategy_routes is not None:

        def _ps_last_result():
            try:
                with STATE_LOCK:
                    return dict(STATE.get("last_result") or {})
            except Exception:
                return {}

        register_premium_strategy_routes(
            app,
            last_result_provider=_ps_last_result,
            default_ticker=ASSISTANT_TICKER,
            # Reuse the SAME Polygon chain fetcher flow_pl already prices with.
            # Without it the premium engine cannot price a structure, and will
            # publish the strikes as a candidate with no economics rather than a
            # modelled credit that reads as fact.
            # Use the same canonical failover path as Trade Command Center:
            # Polygon/Massive first, E*TRADE fallback. This prevents the premium
            # strategy from declaring a structure unpriceable while the chain UI
            # already has executable quotes from another registered provider.
            chain_fetcher=globals().get("_premium_canonical_chain_fetcher"),
        )
        print(f"APEX Premium Strategy routes registered ({PREMIUM_STRATEGY_VERSION}).", flush=True)
except Exception as e:
    print(f"Premium Strategy unavailable (non-fatal): {e}", flush=True)

# APEX 18.0.8 — Premium Discipline Command Center routes (read-only, advisory).
try:
    if PREMIUM_DISCIPLINE_AVAILABLE and register_premium_discipline_routes is not None:

        def _pd_last_result():
            try:
                with STATE_LOCK:
                    return dict(STATE.get("last_result") or {})
            except Exception:
                return {}

        register_premium_discipline_routes(
            app,
            last_result_provider=_pd_last_result,
            # Same canonical Polygon/Massive-first failover the premium engine
            # prices with, so the command center never declares a structure
            # unpriceable while the chain UI already has executable quotes.
            chain_fetcher=globals().get("_premium_canonical_chain_fetcher"),
            get_intraday_bars=get_intraday_bars,
            db_path=DB_PATH,
        )
        print("APEX Premium Discipline Command Center routes registered (18.0.8).", flush=True)
except Exception as e:
    print(f"Premium Discipline unavailable (non-fatal): {e}", flush=True)

# APEX 11.2/11.3 — Institutional narrative and replay routes.
try:
    if INSTITUTIONAL_NARRATIVE_AVAILABLE and register_institutional_intelligence_routes is not None:
        def _iin_last_result():
            try:
                with STATE_LOCK:
                    return dict(STATE.get("last_result") or {})
            except Exception:
                return {}
        register_institutional_intelligence_routes(app, last_result_provider=_iin_last_result)
        print("APEX Institutional Narrative/Replay routes registered (11.2/11.3).", flush=True)
except Exception as e:
    INSTITUTIONAL_NARRATIVE_AVAILABLE = False
    print(f"Institutional Narrative/Replay registration unavailable (non-fatal): {e}", flush=True)

# APEX 11.0C Module 3 — Probability Distribution. Read-only consumer of the bus;
# derives a live scenario distribution, makes no historical claims.
try:
    from engine.probability_distribution_routes import register_probability_distribution_routes

    def _pd_last_result():
        try:
            with STATE_LOCK:
                return dict(STATE.get("last_result") or {})
        except Exception:
            return {}

    register_probability_distribution_routes(app, last_result_provider=_pd_last_result)
    print("APEX Probability Distribution route registered (11.0.0).", flush=True)
except Exception as e:
    print(f"Probability Distribution unavailable (non-fatal): {e}", flush=True)

# APEX 11.0C Module 8 — Confirmation Scanner. Read-only; STRENGTHENS or WEAKENS
# confidence in the SPX decision only, never originates a direction or replaces SPX.
try:
    from engine.confirmation_scanner_routes import register_confirmation_scanner_routes

    def _cs_last_result():
        try:
            with STATE_LOCK:
                return dict(STATE.get("last_result") or {})
        except Exception:
            return {}

    register_confirmation_scanner_routes(app, last_result_provider=_cs_last_result)
    print("APEX Confirmation Scanner route registered (11.0.0).", flush=True)
except Exception as e:
    print(f"Confirmation Scanner unavailable (non-fatal): {e}", flush=True)

# APEX 9 Step 2 — Flow Classifier routes. Read-only: the flow source is injected
# as a closure over the app's EXISTING tape path (_fetch_flow_tape_rows +
# build_flow_tape), so the classifier never talks to a provider itself and
# /api/flow_tape keeps its current shape.
try:
    if FLOW_CLASSIFIER_AVAILABLE and register_flow_classifier_routes is not None:

        def _fc_flow_tape(tickers, min_premium):
            """Reuse the existing tape path; return its payload unchanged."""
            if not FLOW_TAPE_AVAILABLE or build_flow_tape is None:
                return {"status": "UNAVAILABLE", "rows": [],
                        "message": "Flow tape engine not available."}
            if not QUANTDATA_API_KEY or not ORDER_FLOW_ENABLED:
                return {"status": "NOT_CONFIGURED", "rows": [],
                        "message": "Set QUANTDATA_API_KEY and ORDER_FLOW_ENABLED=true "
                                   "to enable flow classification."}
            raw = _fetch_flow_tape_rows(list(tickers), size_per_ticker=100)
            return build_flow_tape(raw, list(tickers), min_premium=min_premium or 0.0)

        def _fc_last_result():
            try:
                with STATE_LOCK:
                    return dict(STATE.get("last_result") or {})
            except Exception:
                return {}

        register_flow_classifier_routes(
            app,
            flow_tape_provider=_fc_flow_tape,
            last_result_provider=_fc_last_result,
            default_ticker=ASSISTANT_TICKER,
        )
        print(f"APEX Flow Classifier routes registered ({FLOW_CLASSIFIER_VERSION}).", flush=True)
except Exception as e:
    print(f"Flow Classifier registration unavailable (non-fatal): {e}", flush=True)

# APEX 9 Step 3 — Flow Clusters routes. Same injected, read-only tape closure as
# the classifier; the route pipes tape -> classifier -> clusterer in-process.
try:
    if FLOW_CLUSTERS_AVAILABLE and register_flow_clusters_routes is not None:

        def _fcl_flow_tape(tickers, min_premium):
            if not FLOW_TAPE_AVAILABLE or build_flow_tape is None:
                return {"status": "UNAVAILABLE", "rows": [],
                        "message": "Flow tape engine not available."}
            if not QUANTDATA_API_KEY or not ORDER_FLOW_ENABLED:
                return {"status": "NOT_CONFIGURED", "rows": [],
                        "message": "Set QUANTDATA_API_KEY and ORDER_FLOW_ENABLED=true "
                                   "to enable flow clustering."}
            raw = _fetch_flow_tape_rows(list(tickers), size_per_ticker=100)
            return build_flow_tape(raw, list(tickers), min_premium=min_premium or 0.0)

        def _fcl_last_result():
            try:
                with STATE_LOCK:
                    return dict(STATE.get("last_result") or {})
            except Exception:
                return {}

        register_flow_clusters_routes(
            app,
            flow_tape_provider=_fcl_flow_tape,
            last_result_provider=_fcl_last_result,
            default_ticker=ASSISTANT_TICKER,
        )
        print(f"APEX Flow Clusters routes registered ({FLOW_CLUSTER_VERSION}).", flush=True)
except Exception as e:
    print(f"Flow Clusters registration unavailable (non-fatal): {e}", flush=True)

# APEX 69.10.48.2 — live-evidence schema alignment closure. This route
# reuses the existing normalized QuantData tape and the canonical cluster
# tracker.  It is GET-only, fail-closed, and has no broker/order side effects.
try:
    from engine.quantdata_confirmation_risk_routes import register_quantdata_confirmation_risk_routes
    from engine.flow_classifier import classify_flow_events as _qd_classify
    from engine.flow_clusters import build_flow_clusters as _qd_cluster
    from engine.flow_confirmation import TRACKER as _QD_TRACKER, market_snapshot as _qd_market_snapshot
    from engine.quantdata_runtime_context import build_runtime_context as _qd_runtime_context

    def _qd_closure_context():
        try:
            with STATE_LOCK:
                lr = dict(STATE.get("last_result") or {})
            with TRADE_ASSISTANT_LOCK:
                assistant_state = dict(TRADE_ASSISTANT_STATE)
            with ACTIVE_POSITION_LOCK:
                active_position = dict(ACTIVE_POSITION)
        except Exception:
            lr, assistant_state, active_position = {}, {}, {}

        clusters = []
        flow_observed_at = None
        quantdata_snapshot = {}
        try:
            flow_observed_at = dt.datetime.now(dt.timezone.utc).isoformat()
            quantdata_snapshot = quantdata_flow_snapshot(ASSISTANT_TICKER) or {}
            tape = _fcl_flow_tape([ASSISTANT_TICKER], 0.0)
            rows = tape.get("rows") or []
            spot = safe_float((lr.get("market_state") or {}).get("price"), None)
            classified = _qd_classify(rows, spot=spot)
            built = _qd_cluster(classified.get("events") or [])
            events = {e.get("event_id"): e for e in classified.get("events") or []}
            clusters = _QD_TRACKER.observe(
                built.get("clusters") or [], events, _qd_market_snapshot(lr)
            )
        except Exception:
            clusters = []
        return _qd_runtime_context(
            last_result=lr, assistant_state=assistant_state,
            active_position=active_position, flow_clusters=clusters,
            quantdata_snapshot=quantdata_snapshot,
            flow_observed_at=flow_observed_at,
        )

    register_quantdata_confirmation_risk_routes(app, context_provider=_qd_closure_context)
    print("APEX Live Evidence Schema Alignment Closure route registered (69.10.48.2).", flush=True)
except Exception as e:
    print(f"QuantData Confirmation/Risk Closure unavailable (non-fatal): {e}", flush=True)

# APEX 9 Step 4 — Flow P/L routes. Reuses the SAME Polygon chain fetcher already
# wired for the Trade Command Center (one chain per expiration+side, cached per
# request) rather than opening a second path to the provider.
try:
    if FLOW_PL_AVAILABLE and register_flow_pl_routes is not None:

        def _fpl_flow_tape(tickers, min_premium):
            if not FLOW_TAPE_AVAILABLE or build_flow_tape is None:
                return {"status": "UNAVAILABLE", "rows": [],
                        "message": "Flow tape engine not available."}
            if not QUANTDATA_API_KEY or not ORDER_FLOW_ENABLED:
                return {"status": "NOT_CONFIGURED", "rows": [],
                        "message": "Set QUANTDATA_API_KEY and ORDER_FLOW_ENABLED=true "
                                   "to enable flow P/L."}
            raw = _fetch_flow_tape_rows(list(tickers), size_per_ticker=100)
            return build_flow_tape(raw, list(tickers), min_premium=min_premium or 0.0)

        def _fpl_last_result():
            try:
                with STATE_LOCK:
                    return dict(STATE.get("last_result") or {})
            except Exception:
                return {}

        # The chain fetcher lives inside the Trade Command Center block; if that
        # failed to wire, P/L degrades to unmarkable rather than raising.
        _fpl_chain = globals().get("_poly_chain_fetcher")
        if _fpl_chain is None:
            print("APEX Flow P/L: no chain fetcher wired — marks will be unavailable.",
                  flush=True)

        register_flow_pl_routes(
            app,
            flow_tape_provider=_fpl_flow_tape,
            chain_fetcher=_fpl_chain,
            last_result_provider=_fpl_last_result,
            default_ticker=ASSISTANT_TICKER,
        )
        print(f"APEX Flow P/L routes registered ({_FLOW_PL_VERSION}).", flush=True)

        # Publish the sampler's data paths for scanner_loop. Set here (not at
        # import) because these closures depend on the chain fetcher wired above.
        _FLOW_PL_SAMPLE_ARGS = dict(
            tickers=[ASSISTANT_TICKER],
            flow_tape_provider=_fpl_flow_tape,
            chain_fetcher=_fpl_chain,
            last_result_provider=_fpl_last_result,
            default_ticker=ASSISTANT_TICKER,
        )
        if SAMPLE_FLOW_PL_IN_SCANNER and FLOW_PL_SAMPLER_AVAILABLE:
            print(f"APEX Flow P/L scanner sampling ENABLED "
                  f"(sessions: {','.join(sorted(FLOW_PL_SAMPLE_SESSIONS))}).", flush=True)
except Exception as e:
    print(f"Flow P/L registration unavailable (non-fatal): {e}", flush=True)

# APEX 9 Step 5a — feature store diagnostics. Health only; there is deliberately
# no endpoint serving features joined to labels.
try:
    if FEATURE_STORE_AVAILABLE and register_feature_store_routes is not None:
        register_feature_store_routes(app)
        print(f"APEX Feature Store routes registered ({_FS_VERSION}).", flush=True)
except Exception as e:
    print(f"Feature Store registration unavailable (non-fatal): {e}", flush=True)

# APEX 10 Sprints 1-8 — register the APIs that were previously shipped as
# modules but never attached to the production Flask app.
def _apex10_last_result():
    try:
        with STATE_LOCK:
            return dict(STATE.get("last_result") or {})
    except Exception:
        return {}

try:
    if PROVENANCE_ROUTES_AVAILABLE and register_provenance_routes is not None:
        register_provenance_routes(app)
        print("APEX 10 provenance routes registered.", flush=True)
except Exception as e:
    PROVENANCE_ROUTES_AVAILABLE = False
    print(f"APEX 10 provenance registration unavailable (non-fatal): {e}", flush=True)

try:
    if SIMILARITY_ROUTES_AVAILABLE and register_similarity_routes is not None:
        register_similarity_routes(app)
        print("APEX 10 similarity routes registered.", flush=True)
except Exception as e:
    SIMILARITY_ROUTES_AVAILABLE = False
    print(f"APEX 10 similarity registration unavailable (non-fatal): {e}", flush=True)

try:
    if RECOMMENDATION_LEDGER_ROUTES_AVAILABLE and register_recommendation_ledger_routes is not None:
        register_recommendation_ledger_routes(app)
        print("APEX recommendation ledger routes registered.", flush=True)
except Exception as e:
    RECOMMENDATION_LEDGER_ROUTES_AVAILABLE = False
    print(f"APEX recommendation ledger registration unavailable (non-fatal): {e}", flush=True)

try:
    if LEARNING_ROUTES_AVAILABLE and register_learning_routes is not None:
        register_learning_routes(app)
        print("APEX 10 learning routes registered.", flush=True)
except Exception as e:
    LEARNING_ROUTES_AVAILABLE = False
    print(f"APEX 10 learning registration unavailable (non-fatal): {e}", flush=True)

try:
    if DASHBOARD_EVIDENCE_ROUTES_AVAILABLE and register_dashboard_evidence_routes is not None:
        register_dashboard_evidence_routes(app, last_result_provider=_apex10_last_result)
        print("APEX 10 dashboard evidence route registered.", flush=True)
except Exception as e:
    DASHBOARD_EVIDENCE_ROUTES_AVAILABLE = False
    print(f"APEX 10 dashboard evidence registration unavailable (non-fatal): {e}", flush=True)

try:
    if INSTITUTIONAL_STATE_ROUTES_AVAILABLE and register_institutional_state_routes is not None:
        register_institutional_state_routes(app, last_result_provider=_apex10_last_result)
        print("APEX 10 institutional state routes registered.", flush=True)
except Exception as e:
    INSTITUTIONAL_STATE_ROUTES_AVAILABLE = False
    print(f"APEX 10 institutional state registration unavailable (non-fatal): {e}", flush=True)

def _apex10_capabilities():
    return {
        "feature_store": bool(FEATURE_STORE_AVAILABLE),
        "decision_provenance": bool(PROVENANCE_ROUTES_AVAILABLE),
        "historical_similarity": bool(SIMILARITY_ROUTES_AVAILABLE),
        "learning_calibration": bool(LEARNING_ROUTES_AVAILABLE),
        "dashboard_evidence": bool(DASHBOARD_EVIDENCE_ROUTES_AVAILABLE),
        "institutional_state": bool(INSTITUTIONAL_STATE_ROUTES_AVAILABLE),
    }

try:
    if INSTITUTIONAL_ROADMAP_AVAILABLE and register_institutional_compatibility_routes is not None:
        register_institutional_compatibility_routes(app, last_result_provider=_apex10_last_result)
        print("APEX 65.5 institutional compatibility routes registered through canonical boundary.", flush=True)
except Exception as e:
    INSTITUTIONAL_ROADMAP_AVAILABLE = False
    print(f"APEX 11.4-12.3 route registration unavailable (non-fatal): {e}", flush=True)

try:
    if PRODUCTION_ROUTES_AVAILABLE and register_production_routes is not None:
        register_production_routes(app, capability_provider=_apex10_capabilities)

    if RELEASE_ROUTES_AVAILABLE and register_release_manager_routes is not None:
        register_release_manager_routes(app)
        print(f"APEX Release Manager routes registered ({VERSION}) — "
              f"/api/system/{{version,build,features,migrations,integrity,release}}.",
              flush=True)
        print("APEX 10 production readiness routes registered.", flush=True)

    if CONFIGURATION_GOVERNANCE_AVAILABLE and register_configuration_governance_routes is not None:
        register_configuration_governance_routes(app)
    if DEPENDENCY_GOVERNANCE_AVAILABLE and register_dependency_governance_routes is not None:
        register_dependency_governance_routes(app)
        _configuration_startup_result = safe_startup_validation() if safe_startup_validation else None
        print(f"APEX Configuration Governance routes registered ({VERSION}).", flush=True)

    if INSTITUTIONAL_INTELLIGENCE_ENGINE_AVAILABLE and register_institutional_intelligence_engine_routes is not None:
        def _iie_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_intelligence_engine_routes(app, last_result_provider=_iie_last_result)
        print("APEX 19.0 Institutional Intelligence routes registered.", flush=True)

    if INSTITUTIONAL_INTELLIGENCE_SUITE_AVAILABLE and register_institutional_intelligence_suite_routes is not None:
        def _iis_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_intelligence_suite_routes(app, last_result_provider=_iis_last_result)
        print("APEX 19.2-19.5 Institutional Intelligence Suite routes registered.", flush=True)

    if INSTITUTIONAL_DECISION_ENGINE_AVAILABLE and register_institutional_decision_engine_routes is not None:
        def _ide_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_decision_engine_routes(app, last_result_provider=_ide_last_result)
        print("APEX 20.0 Institutional Decision Engine routes registered.", flush=True)

    if INSTITUTIONAL_DECISION_SUITE_AVAILABLE and register_institutional_decision_suite_routes is not None:
        def _ids_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_decision_suite_routes(app, last_result_provider=_ids_last_result)
        print("APEX 20.1-20.3 Institutional Decision Suite routes registered.", flush=True)

    if INSTITUTIONAL_WORKSPACE_AVAILABLE and register_institutional_workspace_routes is not None:
        def _iw_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_workspace_routes(
            app,
            last_result_provider=_iw_last_result,
            configuration_status_provider=configuration_status if CONFIGURATION_GOVERNANCE_AVAILABLE else None,
            dependency_status_provider=dependency_status if DEPENDENCY_GOVERNANCE_AVAILABLE else None,
        )
        print("APEX 21.1-21.3 Institutional Trading Workspace routes registered.", flush=True)

    if INSTITUTIONAL_TRADING_BRAIN_AVAILABLE and register_institutional_trading_brain_routes is not None:
        def _itb_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_trading_brain_routes(app, last_result_provider=_itb_last_result)
        print("APEX 23.0 Institutional Trading Brain routes registered.", flush=True)

    if INSTITUTIONAL_REGIME_INTELLIGENCE_AVAILABLE and register_institutional_regime_intelligence_routes is not None:
        def _iri_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_regime_intelligence_routes(app, last_result_provider=_iri_last_result)
        print("APEX 23.1 Institutional Regime Intelligence routes registered.", flush=True)

    if BREADTH_REGIME_AVAILABLE and register_breadth_regime_routes is not None:
        def _bre_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_breadth_regime_routes(app, last_result_provider=_bre_last_result)
        print("APEX 66.5.0 Breadth Regime Engine routes registered.", flush=True)

    if CARRY_FORWARD_LADDER_AVAILABLE and register_carry_forward_ladder_routes is not None:
        def _cfl_structured(ticker="SPX"):
            """Latest already-computed Daily Key Levels for the session, cheaply.

            Reads the archived/in-process Morning Brief snapshot (no provider I/O,
            no LLM). Returns (structured_levels, spot) or ({}, None) if no brief
            has been generated for the session yet.
            """
            try:
                import datetime as _dt
                now = _dt.datetime.now(EASTERN) if "EASTERN" in globals() else _dt.datetime.now()
                candidate = now.date() if now.time() >= _dt.time(16, 5) else now.date() - _dt.timedelta(days=1)
                while candidate.weekday() >= 5:
                    candidate -= _dt.timedelta(days=1)
                # Prefer today's brief if one exists; else the recap candidate.
                snapshot = None
                try:
                    from engine.evening_recap_service import get_morning_snapshot
                    snapshot = get_morning_snapshot(now.date().isoformat()) or get_morning_snapshot(candidate.isoformat())
                except Exception:
                    snapshot = None
                if not snapshot:
                    snapshot = _MORNING_BRIEF_CACHE.get(now.date().isoformat()) or _MORNING_BRIEF_CACHE.get(candidate.isoformat())
                if not isinstance(snapshot, dict):
                    return {}, None
                structured = snapshot.get("structured") or {}
                spot = None
                if isinstance(structured, dict):
                    sp = structured.get("spot")
                    spot = sp if isinstance(sp, (int, float)) else None
                return structured, spot
            except Exception:
                return {}, None
        register_carry_forward_ladder_routes(app, structured_provider=_cfl_structured)
        print("APEX 66.7.0 Carry-Forward Ladder routes registered.", flush=True)

    if DYNAMIC_STATE_AVAILABLE and register_dynamic_state_routes is not None:
        def _ds_last_result():
            try:
                with STATE_LOCK:
                    return dict(STATE.get("last_result") or {})
            except Exception:
                return {}

        def _ds_scanner_state():
            try:
                return dict(SCANNER_STATE)
            except Exception:
                return {}
        register_dynamic_state_routes(app, last_result_provider=_ds_last_result,
                                      scanner_state_provider=_ds_scanner_state)
        print("APEX 66.7.0 Dynamic State routes registered.", flush=True)

    if TICK_MOMENTUM_69_5_AVAILABLE and register_tick_momentum_routes is not None:
        def _tick_momentum_diagnostic_probe():
            from engine.tick_momentum_feed import probe_futures_trade_access
            ticker = _resolve_polygon_futures_ticker("ES")
            massive_key = MASSIVE_API_KEY
            polygon_key = POLYGON_API_KEY
            return probe_futures_trade_access(
                safe_get_json_diagnostic,
                base_url=MASSIVE_BASE_URL,
                api_key=massive_key or polygon_key,
                ticker=ticker,
                credential_source="MASSIVE_API_KEY" if massive_key else ("POLYGON_API_KEY" if polygon_key else "NONE"),
            )
        app.config["APEX_TICK_MOMENTUM_DIAGNOSTIC_PROBE"] = _tick_momentum_diagnostic_probe
        register_tick_momentum_routes(app)
        print("APEX 69.6.2 Tick Momentum diagnostic-probe import fix routes registered.", flush=True)

    if MARKET_MICROSTRUCTURE_68_9_AVAILABLE and register_market_microstructure_routes is not None:
        register_market_microstructure_routes(app)
        print("APEX 68.9.0 Market Microstructure Calibration routes registered.", flush=True)
        # APEX 68.5.3: controlled writer-side initialization.  Read/GET routes
        # remain strictly non-mutating; this idempotent startup boundary ensures
        # a fresh Render deployment has the governance schema before observability
        # reads begin.  Failure is visible but does not prevent safe app boot.
        try:
            from engine.evidence_pipeline import DEFAULT_DB as _calibration_governance_db
            from engine.calibration_activation import initialize_governance_store
            _cal_init = initialize_governance_store(_calibration_governance_db)
            print(
                "APEX 68.5.3 Calibration Governance Store initialized "
                f"(status={_cal_init.get('status')}, path={_cal_init.get('path')}, "
                f"persistent={_cal_init.get('persistent_render_path')}).",
                flush=True,
            )
        except Exception as _cal_init_exc:
            print(
                "APEX 68.5.3 Calibration Governance Store initialization DEGRADED "
                f"({type(_cal_init_exc).__name__}: {_cal_init_exc}).",
                flush=True,
            )

    if FAILED_BREAKDOWN_69_7_AVAILABLE and register_failed_breakdown_lifecycle_routes is not None:
        register_failed_breakdown_lifecycle_routes(app)
        try:
            _fbd_init = initialize_failed_breakdown_store()
            print(
                "APEX 69.7.0 Failed Breakdown Lifecycle initialized "
                f"(status={_fbd_init.get('status')}, execution_authority=False).",
                flush=True,
            )
        except Exception as _fbd_init_exc:
            print(
                "APEX 69.7.0 Failed Breakdown Lifecycle initialization DEGRADED "
                f"({type(_fbd_init_exc).__name__}: {_fbd_init_exc}).",
                flush=True,
            )

    if TRIGGER_OBSERVATORY_69_8_0_AVAILABLE and register_trigger_observatory_routes is not None:
        register_trigger_observatory_routes(app)
        try:
            _to_init = initialize_trigger_observatory_store()
            print(
                "APEX 69.8.2 Universal Trigger Observatory initialized "
                f"(status={_to_init.get('status')}, broker_mutation=False).",
                flush=True,
            )
        except Exception as _to_init_exc:
            print(
                "APEX 69.8.2 Universal Trigger Observatory initialization DEGRADED "
                f"({type(_to_init_exc).__name__}: {_to_init_exc}).",
                flush=True,
            )

    if ABSTENTION_CAUSALITY_69_10_30_AVAILABLE and register_abstention_causality_routes is not None:
        register_abstention_causality_routes(app)
        print("APEX 69.10.30 Abstention Causality routes registered.", flush=True)

    if COUNTERFACTUAL_CLUSTER_DISCRIMINATION_69_10_31_AVAILABLE and register_counterfactual_cluster_discrimination_routes is not None:
        register_counterfactual_cluster_discrimination_routes(app)
        print("APEX 69.10.31 Counterfactual Cluster Discrimination routes registered.", flush=True)

    if OPEN_DISCOVERY_SHADOW_ELIGIBILITY_69_10_33_AVAILABLE and register_open_discovery_shadow_eligibility_routes is not None:
        register_open_discovery_shadow_eligibility_routes(app)
        print("APEX 69.10.33 Open Discovery Shadow Eligibility routes registered.", flush=True)

    if OPEN_DISCOVERY_FORWARD_VALIDATION_69_10_34_AVAILABLE and register_open_discovery_forward_validation_routes is not None:
        register_open_discovery_forward_validation_routes(app)
        print("APEX 69.10.34 Open Discovery Forward Validation routes registered.", flush=True)

    if SESSION_PHASE_EXCURSION_ATTRIBUTION_69_10_32_AVAILABLE and register_session_phase_excursion_attribution_routes is not None:
        register_session_phase_excursion_attribution_routes(app)
        print("APEX 69.10.32 Canonical Excursion / Session Phase routes registered.", flush=True)

    if DECISION_OUTCOME_ATTRIBUTION_68_6_AVAILABLE and register_decision_outcome_attribution_routes is not None:
        register_decision_outcome_attribution_routes(app)
        print("APEX 68.6.0 Decision Outcome Attribution routes registered.", flush=True)
        try:
            from engine.decision_outcome_attribution import initialize_store as _initialize_attribution_store
            _attr_init = _initialize_attribution_store()
            print(
                "APEX 68.6.0 Decision Outcome Attribution store initialized "
                f"(status={_attr_init.get('status')}, path={_attr_init.get('path')}).",
                flush=True,
            )
        except Exception as _attr_init_exc:
            print(
                "APEX 68.6.0 Decision Outcome Attribution store initialization DEGRADED "
                f"({type(_attr_init_exc).__name__}: {_attr_init_exc}).", flush=True,
            )

    if INSTITUTIONAL_FORECAST_ENGINE_AVAILABLE and register_institutional_forecast_routes is not None:
        def _ife_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_forecast_routes(app, last_result_provider=_ife_last_result)
        print("APEX 23.2 Institutional Forecast Engine routes registered.", flush=True)

    if INSTITUTIONAL_PLAYBOOK_ENGINE_AVAILABLE and register_institutional_playbook_routes is not None:
        def _ipe_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_playbook_routes(app, last_result_provider=_ipe_last_result)
        print("APEX 23.3 Institutional Playbook Engine routes registered.", flush=True)

    if CONTINUOUS_LEARNING_CALIBRATION_AVAILABLE and register_continuous_learning_routes is not None:
        def _clc_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_continuous_learning_routes(app, last_result_provider=_clc_last_result)
        print("APEX 23.4 Continuous Learning & Confidence Calibration routes registered.", flush=True)

    if INSTITUTIONAL_AI_TRADING_COACH_AVAILABLE and register_institutional_ai_trading_coach_routes is not None:
        def _iatc_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_ai_trading_coach_routes(app, last_result_provider=_iatc_last_result)
        print("APEX 23.5 Institutional AI Trading Coach routes registered.", flush=True)

    if INSTITUTIONAL_EXECUTION_INTELLIGENCE_AVAILABLE and register_institutional_execution_intelligence_routes is not None:
        def _iei_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_execution_intelligence_routes(app, last_result_provider=_iei_last_result)
        print("APEX 24.0 Institutional Execution Intelligence routes registered.", flush=True)

    if PRE23_HARDENING_AVAILABLE and register_pre23_hardening_routes is not None:
        def _pre23_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_pre23_hardening_routes(app, last_result_provider=_pre23_last_result)
        print("APEX 22.5 Pre-23 Hardening routes registered.", flush=True)

    if MARKET_MEMORY_AVAILABLE and register_market_memory_routes is not None:
        def _mm_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_market_memory_routes(app, last_result_provider=_mm_last_result)
        print("APEX 22.0 Market Memory Engine routes registered.", flush=True)

    if HLCE_AVAILABLE and register_calibration_routes is not None:
        def _hlce_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_calibration_routes(app, last_result_provider=_hlce_last_result)
        print("APEX 50.5.0 Historical Level Calibration Engine registered.", flush=True)

    if INSTITUTIONAL_MARKET_STRUCTURE_AVAILABLE and register_institutional_market_structure_routes is not None:
        def _ims_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}
        register_institutional_market_structure_routes(app, last_result_provider=_ims_last_result)
        print("APEX 19.1 Institutional Market Structure routes registered.", flush=True)

    if EVIDENCE_ACCUMULATION_AVAILABLE and register_evidence_accumulation_routes is not None:
        register_evidence_accumulation_routes(app)
        print("APEX 65.8 Evidence Accumulation Observatory routes registered.", flush=True)

    if HISTORICAL_EFFECTIVENESS_AVAILABLE and register_historical_effectiveness_routes is not None:
        register_historical_effectiveness_routes(app)
        print("APEX 66.7.0 Historical Effectiveness Observatory routes registered.", flush=True)

    if CONFIDENCE_CALIBRATION_AUDIT_AVAILABLE and register_confidence_calibration_audit_routes is not None:
        register_confidence_calibration_audit_routes(app)
        print("APEX 66.8.0 Confidence Calibration Audit routes registered.", flush=True)

    if QUANTITATIVE_EDGE_VALIDATION_AVAILABLE and register_quantitative_edge_validation_routes is not None:
        register_quantitative_edge_validation_routes(app)
        print("APEX Quantitative Edge Validation research routes registered.", flush=True)

    if SILENT_DEGRADATION_OBSERVABILITY_AVAILABLE and register_silent_degradation_observability_routes is not None:
        register_silent_degradation_observability_routes(app)
        print("APEX 67.1.0 Silent-Degradation Observability routes registered.", flush=True)

    if ARCHITECTURE_INTEGRITY_AVAILABLE and register_architecture_integrity_routes is not None:
        register_architecture_integrity_routes(app)
        print("APEX 67.2.0 Architecture Integrity routes registered.", flush=True)

    if POST_PERSISTENCE_ARCHITECTURE_AUDIT_AVAILABLE and register_post_persistence_architecture_audit_routes is not None:
        register_post_persistence_architecture_audit_routes(app)
        print("APEX 67.9.0 Post-Persistence Architecture Audit routes registered.", flush=True)

    if OPERATIONS_ROUTES_AVAILABLE and register_operations_routes is not None:
        register_operations_routes(app)
        print("APEX Operations Center routes registered (11.0D).", flush=True)

    if EXECUTION_OS_ROUTES_AVAILABLE and register_execution_os_routes is not None:
        def _execution_os_last_result():
            with STATE_LOCK:
                value = STATE.get("last_result") or {}
                return dict(value) if isinstance(value, dict) else {}

        def _execution_os_session():
            # Reuse the canonical session detector — no duplicate session logic.
            try:
                return system_mode()
            except Exception:
                return None

        def _execution_os_risk_config():
            # Global (system-level) risk limits loaded at boot. Presence of these
            # limits is what the Morning Readiness "Risk" row reports as READY.
            cfg = {
                "account_size": ACCOUNT_SIZE,
                "max_risk_per_trade": MAX_RISK_PER_TRADE,
                "max_contracts": os.getenv("APEX_MAX_CONTRACTS", "3"),
                "max_daily_loss": os.getenv("APEX_MAX_DAILY_LOSS", "1000"),
            }
            cfg["configured"] = bool(
                (MAX_RISK_PER_TRADE and MAX_RISK_PER_TRADE > 0)
                and (ACCOUNT_SIZE and ACCOUNT_SIZE > 0)
            )
            return cfg

        register_execution_os_routes(
            app,
            last_result_provider=_execution_os_last_result,
            session_provider=_execution_os_session,
            risk_config_provider=_execution_os_risk_config,
        )
        print("APEX Institutional Execution OS routes registered (11.1).", flush=True)
except Exception as e:
    PRODUCTION_ROUTES_AVAILABLE = False
    print(f"APEX 10 production route registration unavailable (non-fatal): {e}", flush=True)

# APEX 24.1 — Institutional Portfolio & Risk Intelligence registration.
# Portfolio Intelligence is a REQUIRED surface, so its registration lives
# OUTSIDE the broad non-fatal try/except above. Registration failures (including
# duplicate-route / endpoint conflicts) are logged explicitly and re-raised so
# startup fails loudly rather than silently dropping the routes.
if not INSTITUTIONAL_PORTFOLIO_RISK_V241_AVAILABLE or register_institutional_portfolio_risk_v241_routes is None:
    raise RuntimeError(
        "APEX 24.1 Portfolio & Risk Intelligence routes are required but the "
        "module failed to import. See the earlier import diagnostic.")
else:
    def _ipr_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_institutional_portfolio_risk_v241_routes(app, last_result_provider=_ipr_last_result)
    except (AssertionError, ValueError) as e:
        # Flask raises when a rule or endpoint name collides with an existing one.
        raise RuntimeError(
            "APEX 24.1 Portfolio & Risk Intelligence route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _ipr_missing = _ipr_verify_registered(app)
    if _ipr_missing:
        raise RuntimeError(
            "APEX 24.1 Portfolio & Risk Intelligence failed to register required "
            f"routes: {', '.join(_ipr_missing)}")
    print(f"APEX 24.1 Institutional Portfolio & Risk Intelligence routes registered "
          f"({len(_IPR_REQUIRED)} canonical routes verified).", flush=True)

# APEX 24.2 — Institutional Replay & Simulator registration (required surface,
# outside the broad non-fatal block; fails loudly on missing/duplicate routes).
if not INSTITUTIONAL_REPLAY_V242_AVAILABLE or register_institutional_replay_v242_routes is None:
    raise RuntimeError(
        "APEX 24.2 Institutional Replay & Simulator routes are required but the "
        "module failed to import. See the earlier import diagnostic.")
else:
    def _irp_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_institutional_replay_v242_routes(
            app, last_result_provider=_irp_last_result,
            legacy_session_provider=api_replay_session)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 24.2 Institutional Replay & Simulator route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _irp_missing = _irp_verify_registered(app)
    if _irp_missing:
        raise RuntimeError(
            "APEX 24.2 Institutional Replay & Simulator failed to register required "
            f"routes: {', '.join(_irp_missing)}")
    print(f"APEX 24.2 Institutional Replay & Simulator routes registered "
          f"({len(_IRP_REQUIRED)} canonical routes verified).", flush=True)

# APEX 24.3 — Strategy Research Laboratory registration (required surface,
# outside the broad non-fatal block; fails loudly on missing/duplicate routes).
if not INSTITUTIONAL_RESEARCH_LAB_V243_AVAILABLE or register_institutional_research_lab_v243_routes is None:
    raise RuntimeError(
        "APEX 24.3 Strategy Research Laboratory routes are required but the module "
        "failed to import. See the earlier import diagnostic.")
else:
    def _research_legacy_status():
        # Preserves the pre-24.3 /api/research/status payload (research findings +
        # similarity + governed research status) so existing consumers keep their
        # fields under the canonical route.
        from engine import institutional_governance as _gov
        from engine import institutional_similarity as _sim
        from engine import institutional_research as _res
        try:
            return {**_gov.research_status(), "institutional_similarity": _sim.status(),
                    "institutional_research": _res.status()}
        except Exception:
            return {}
    try:
        register_institutional_research_lab_v243_routes(
            app, legacy_status_provider=_research_legacy_status)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 24.3 Strategy Research Laboratory route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _irl_missing = _irl_verify_registered(app)
    if _irl_missing:
        raise RuntimeError(
            "APEX 24.3 Strategy Research Laboratory failed to register required "
            f"routes: {', '.join(_irl_missing)}")
    print(f"APEX 24.3 Strategy Research Laboratory routes registered "
          f"({len(_IRL_REQUIRED)} canonical routes verified).", flush=True)

# APEX 24.4 — Multi-Timeframe Intelligence registration (required surface,
# outside the broad non-fatal block; fails loudly on missing/duplicate routes).
if not INSTITUTIONAL_MULTI_TIMEFRAME_V244_AVAILABLE or register_institutional_multi_timeframe_v244_routes is None:
    raise RuntimeError(
        "APEX 24.4 Multi-Timeframe Intelligence routes are required but the module "
        "failed to import. See the earlier import diagnostic.")
else:
    def _mtf_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_institutional_multi_timeframe_v244_routes(app, last_result_provider=_mtf_last_result)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 24.4 Multi-Timeframe Intelligence route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _mtf_missing = _mtf_verify_registered(app)
    if _mtf_missing:
        raise RuntimeError(
            "APEX 24.4 Multi-Timeframe Intelligence failed to register required "
            f"routes: {', '.join(_mtf_missing)}")
    print(f"APEX 24.4 Multi-Timeframe Intelligence routes registered "
          f"({len(_MTF_REQUIRED)} canonical routes verified).", flush=True)


# APEX 25.0 — Institutional Decision Integrity registration. This governance
# surface is required and fails loudly if route registration is incomplete.
if not INSTITUTIONAL_DECISION_INTEGRITY_V250_AVAILABLE or register_institutional_decision_integrity_routes is None:
    raise RuntimeError(
        "APEX 25.0 Institutional Decision Integrity routes are required but the "
        "module failed to import. See the earlier import diagnostic.")
else:
    def _idi_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_institutional_decision_integrity_routes(app, last_result_provider=_idi_last_result)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 25.0 Institutional Decision Integrity route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _idi_missing = _idi_verify_registered(app)
    if _idi_missing:
        raise RuntimeError(
            "APEX 25.0 Institutional Decision Integrity failed to register required "
            f"routes: {', '.join(_idi_missing)}")
    print(f"APEX 25.0 Institutional Decision Integrity routes registered "
          f"({len(_IDI_REQUIRED)} canonical routes verified).", flush=True)


# APEX 25.1 — Institutional Reasoning registration. Required and fail-loud.
if not INSTITUTIONAL_REASONING_V251_AVAILABLE or register_institutional_reasoning_v251_routes is None:
    raise RuntimeError(
        "APEX 25.1 Institutional Reasoning routes are required but the module "
        "failed to import. See the earlier import diagnostic.")
else:
    def _ir251_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_institutional_reasoning_v251_routes(app, last_result_provider=_ir251_last_result)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 25.1 Institutional Reasoning route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _ir251_missing = _ir251_verify_registered(app)
    if _ir251_missing:
        raise RuntimeError(
            "APEX 25.1 Institutional Reasoning failed to register required "
            f"routes: {', '.join(_ir251_missing)}")
    print(f"APEX 25.1 Institutional Reasoning routes registered "
          f"({len(_IR251_REQUIRED)} canonical routes verified).", flush=True)


# APEX 25.2 — Decision Outcome Forecast registration. Required and fail-loud.
if not DECISION_OUTCOME_FORECAST_V252_AVAILABLE or register_decision_outcome_forecast_routes is None:
    raise RuntimeError(
        "APEX 25.2 Decision Outcome Forecast routes are required but the module "
        "failed to import. See the earlier import diagnostic.")
else:
    def _dof252_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_decision_outcome_forecast_routes(app, last_result_provider=_dof252_last_result)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 25.2 Decision Outcome Forecast route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _dof252_missing = _dof252_verify_registered(app)
    if _dof252_missing:
        raise RuntimeError(
            "APEX 25.2 Decision Outcome Forecast failed to register required "
            f"routes: {', '.join(_dof252_missing)}")
    print(f"APEX 25.2 Decision Outcome Forecast routes registered "
          f"({len(_DOF252_REQUIRED)} canonical routes verified, shadow-mode).", flush=True)


# APEX 25.3 — Adaptive Confidence Calibration registration. Required and fail-loud.
if not ADAPTIVE_CONFIDENCE_CALIBRATION_V253_AVAILABLE or register_adaptive_confidence_calibration_routes is None:
    raise RuntimeError(
        "APEX 25.3 Adaptive Confidence Calibration routes are required but the "
        "module failed to import. See the earlier import diagnostic.")
else:
    def _acc253_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_adaptive_confidence_calibration_routes(app, last_result_provider=_acc253_last_result)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 25.3 Adaptive Confidence Calibration route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _acc253_missing = _acc253_verify_registered(app)
    if _acc253_missing:
        raise RuntimeError(
            "APEX 25.3 Adaptive Confidence Calibration failed to register required "
            f"routes: {', '.join(_acc253_missing)}")
    print(f"APEX 25.3 Adaptive Confidence Calibration routes registered "
          f"({len(_ACC253_REQUIRED)} canonical routes verified, shadow-mode).", flush=True)


# APEX 25.4 — Institutional Decision Review & Learning registration. Required and fail-loud.
if not INSTITUTIONAL_DECISION_REVIEW_V254_AVAILABLE or register_institutional_decision_review_routes is None:
    raise RuntimeError(
        "APEX 25.4 Institutional Decision Review routes are required but the "
        "module failed to import. See the earlier import diagnostic.")
else:
    def _idr254_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_institutional_decision_review_routes(app, last_result_provider=_idr254_last_result)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 25.4 Institutional Decision Review route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _idr254_missing = _idr254_verify_registered(app)
    if _idr254_missing:
        raise RuntimeError(
            "APEX 25.4 Institutional Decision Review failed to register required "
            f"routes: {', '.join(_idr254_missing)}")
    print(f"APEX 25.4 Institutional Decision Review routes registered "
          f"({len(_IDR254_REQUIRED)} canonical routes verified, advisory-only).", flush=True)


# APEX 25.5 — Institutional Validation & Promotion Gate registration. Required and fail-loud.
if not INSTITUTIONAL_VALIDATION_PROMOTION_V255_AVAILABLE or register_institutional_validation_promotion_v255_routes is None:
    raise RuntimeError(
        "APEX 25.5 Institutional Validation & Promotion routes are required but "
        "the module failed to import. See the earlier import diagnostic.")
else:
    def _ivp255_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_institutional_validation_promotion_v255_routes(app, last_result_provider=_ivp255_last_result)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 25.5 Institutional Validation & Promotion route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _ivp255_missing = _ivp255_verify_registered(app)
    if _ivp255_missing:
        raise RuntimeError(
            "APEX 25.5 Institutional Validation & Promotion failed to register required "
            f"routes: {', '.join(_ivp255_missing)}")
    print(f"APEX 25.5 Institutional Validation & Promotion routes registered "
          f"({len(_IVP255_REQUIRED)} canonical routes verified, supervisory).", flush=True)


# APEX 26.0 — Execution Intelligence Core registration. Required and fail-loud.
if not EXECUTION_INTELLIGENCE_CORE_V260_AVAILABLE or register_execution_intelligence_core_v260_routes is None:
    raise RuntimeError(
        "APEX 26.0 Execution Intelligence Core routes are required but the module "
        "failed to import. See the earlier import diagnostic.")
else:
    def _eic260_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_execution_intelligence_core_v260_routes(app, last_result_provider=_eic260_last_result)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 26.0 Execution Intelligence Core route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _eic260_missing = _eic260_verify_registered(app)
    if _eic260_missing:
        raise RuntimeError(
            "APEX 26.0 Execution Intelligence Core failed to register required "
            f"routes: {', '.join(_eic260_missing)}")
    print(f"APEX 26.0 Execution Intelligence Core routes registered "
          f"({len(_EIC260_REQUIRED)} canonical routes verified, advisory-only).", flush=True)


# APEX 26.1-26.5 — Execution Intelligence Suite registration. Required and fail-loud.
if not EXECUTION_SUITE_V26X_AVAILABLE or register_execution_suite_v26x_routes is None:
    raise RuntimeError(
        "APEX 26.1-26.5 Execution Intelligence Suite routes are required but the "
        "module failed to import. See the earlier import diagnostic.")
else:
    def _es26x_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_execution_suite_v26x_routes(app, last_result_provider=_es26x_last_result)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 26.1-26.5 Execution Intelligence Suite route registration failed "
            f"(likely a duplicate route or endpoint conflict): {e}") from e
    _es26x_missing = _es26x_verify_registered(app)
    if _es26x_missing:
        raise RuntimeError(
            "APEX 26.1-26.5 Execution Intelligence Suite failed to register required "
            f"routes: {', '.join(_es26x_missing)}")
    print(f"APEX 26.1-26.5 Execution Intelligence Suite routes registered "
          f"({len(_ES26X_REQUIRED)} canonical routes verified, advisory-only).", flush=True)


# APEX 26.6-26.10 — Execution Intelligence Suite part 2 registration. Required and fail-loud.
if not EXECUTION_SUITE_V26X_PART2_AVAILABLE or register_execution_suite_v26x_part2_routes is None:
    raise RuntimeError(
        "APEX 26.6-26.10 Execution Intelligence Suite part 2 routes are required "
        "but the module failed to import. See the earlier import diagnostic.")
else:
    def _es26x2_last_result():
        with STATE_LOCK:
            value = STATE.get("last_result") or {}
            return dict(value) if isinstance(value, dict) else {}
    try:
        register_execution_suite_v26x_part2_routes(app, last_result_provider=_es26x2_last_result)
    except (AssertionError, ValueError) as e:
        raise RuntimeError(
            "APEX 26.6-26.10 Execution Intelligence Suite part 2 route registration "
            f"failed (likely a duplicate route or endpoint conflict): {e}") from e
    _es26x2_missing = _es26x2_verify_registered(app)
    if _es26x2_missing:
        raise RuntimeError(
            "APEX 26.6-26.10 Execution Intelligence Suite part 2 failed to register "
            f"required routes: {', '.join(_es26x2_missing)}")
    print(f"APEX 26.6-26.10 Execution Intelligence Suite part 2 routes registered "
          f"({len(_ES26X2_REQUIRED)} canonical routes verified, advisory-only).", flush=True)

# APEX 65.0 — canonical runtime route diagnostics. Registered after all required
# suites so this endpoint reflects the final Flask URL map used in production.
def _apex65_route_audit():
    route_methods = {}
    endpoint_rules = {}
    for rule in app.url_map.iter_rules():
        methods = sorted(m for m in (rule.methods or set()) if m not in {"HEAD", "OPTIONS"})
        for method in methods:
            route_methods.setdefault((method, str(rule)), []).append(rule.endpoint)
        endpoint_rules.setdefault(rule.endpoint, []).append(str(rule))
    duplicates = [
        {"method": method, "path": path, "endpoints": endpoints}
        for (method, path), endpoints in sorted(route_methods.items()) if len(endpoints) > 1
    ]
    critical = [
        ("GET", "/api/position/market-memory"),
        ("GET", "/api/position/cross-asset-intelligence"),
        ("GET", "/api/position/strategy-orchestration"),
        ("GET", "/api/evidence/status"),
        ("GET", "/api/command-center/status"),
        ("GET", "/api/runtime/health"),
        ("GET", "/api/runtime/dependency-map"),
        ("GET", "/api/runtime/consolidation"),
        ("POST", "/tv_signal"),
    ]
    missing = [{"method": m, "path": p} for m, p in critical if (m, p) not in route_methods]
    payload = {
        "ok": not duplicates and not missing,
        "status": "HEALTHY" if not duplicates and not missing else "DEGRADED",
        "version": VERSION,
        "route_count": len(route_methods),
        "duplicate_route_count": len(duplicates),
        "duplicates": duplicates,
        "critical_missing": missing,
        "auth_layer_available": bool(AUTH_LAYER_AVAILABLE),
        "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    if apex65_apply_build_identity is not None:
        apex65_apply_build_identity(payload, component_name="runtime_route_audit", component_version="65.0.1", runtime_release_version=VERSION)
    return payload

@app.get("/api/runtime/route-audit")
def api_apex65_route_audit():
    return jsonify(_apex65_route_audit())


def _apex65_runtime_health_payload():
    """Build canonical runtime health from existing telemetry only."""
    generated_dt = dt.datetime.now(dt.timezone.utc)
    generated_at = generated_dt.isoformat()
    if not APEX65_RUNTIME_HEALTH_AVAILABLE or apex65_build_runtime_health is None:
        return {
            "ok": False, "status": "FAILED", "version": VERSION,
            "generated_at": generated_at, "runtime_ready": False,
            "tradeable_runtime": False, "tradeability_reason": "RUNTIME_BLOCKED",
            "blockers": ["Runtime Health Aggregator"], "warnings": [],
            "components": [], "error": "Runtime health aggregator unavailable",
        }

    _scanner_runtime = _effective_scanner_runtime(generated_dt)
    _process_completion = dict(_scanner_runtime.get("process_scan_completion") or {})
    _process_authoritative = _scanner_runtime.get("authority") == "SCANNER_PROCESS" and bool(_scanner_runtime.get("heartbeat_fresh"))
    with STATE_LOCK:
        _local_scan_at = SCANNER_STATE.get("updated_at") or STATE.get("updated_at")
        _local_duration = SCANNER_STATE.get("last_scan_duration_seconds") or STATE.get("last_scan_duration_seconds")
        scan_updated_at = (_scanner_runtime.get("process_last_scan_at") if _process_authoritative else None) or _local_scan_at
        scan_duration = (_scanner_runtime.get("process_last_scan_duration_seconds") if _process_authoritative else None) or _local_duration
        raw_sources = dict(SCANNER_STATE.get("data_sources") or STATE.get("data_sources") or {})
        scan_in_progress = bool(SCANNER_STATE.get("scan_in_progress") or STATE.get("scan_in_progress"))
        last = dict(STATE.get("last_result") or {})
    session = session_status()
    hstate = _resolve_health_state(
        session=session, scan_in_progress=scan_in_progress, updated_at=scan_updated_at,
        last_scan_duration=scan_duration, scanner_started=bool(_scanner_runtime.get("effective_started")), now=generated_dt,
        scanner_heartbeat_fresh=bool(_scanner_runtime.get("heartbeat_fresh")),
        scan_completion_runtime=_process_completion,
    )
    engine_rows, engine_counts = _compute_engine_health(last)
    engine_counts["expected"] = bool(session == "MARKET_OPEN" or last)
    sources = _source_observability(raw_sources, generated_at)
    td_health = _apex65_component_health_snapshot()
    payload = apex65_build_runtime_health(
        version=VERSION, route_audit=_apex65_route_audit(),
        scanner={
            "state": hstate.get("state"), "detail": hstate.get("detail"),
            "session": session, "data_fresh": hstate.get("data_fresh"),
            "scanner_expected": hstate.get("scanner_expected"),
            "scanner_state": hstate.get("scanner_state"),
            "last_scan_at": scan_updated_at,
            "last_scan_age_seconds": _iso_age_seconds(scan_updated_at, generated_dt),
            "last_scan_duration_seconds": scan_duration,
            "scan_in_progress": scan_in_progress,
            "scan_completion_runtime": _process_completion if _process_authoritative else scanner_completion_runtime_status(),
        },
        sources=sources, engine_health=engine_counts, trade_director=td_health,
        auth_layer_available=bool(AUTH_LAYER_AVAILABLE), generated_at=generated_at,
    )
    engines_expected = bool(engine_counts.get("expected"))
    if apex65_apply_build_identity is not None:
        apex65_apply_build_identity(payload, component_name="runtime_health", component_version="65.2.1", runtime_release_version=VERSION)
    payload["engine_health_rows"] = [
        {
            "engine": row.get("engine"),
            "status": ("STANDBY" if not engines_expected and str(row.get("status") or "").upper() == "RED" else row.get("status")),
            "raw_status": row.get("status"),
            "reason": ("Scheduled standby; no live scan required." if not engines_expected and str(row.get("status") or "").upper() == "RED" and not row.get("reason") else row.get("reason")),
        }
        for row in engine_rows
    ]
    return payload




@app.get("/api/admin/storage/audit")
def api_admin_storage_audit():
    """APEX 69.10.8 read-only persistent-storage capacity-governance audit.

    This route is protected by the application-wide APEX auth layer. It may
    inspect SQLite metadata and file sizes but never invokes maintenance
    mutators (prune, cleanup, checkpoint, VACUUM, or unlink).
    """
    try:
        payload = dict(apex_storage_retention_audit())
        payload["schema_version"] = "apex.storage_audit.v2"
        payload["endpoint"] = "/api/admin/storage/audit"
        payload["read_only"] = True
        payload["authenticated_by"] = "APEX_APPLICATION_AUTH"
        payload["maintenance_applied"] = False
        payload.setdefault("guardrails", {}).update({
            "endpoint_read_only": True,
            "maintenance_mutators_invoked": False,
            "vacuum_performed": False,
        })
        return jsonify(payload)
    except Exception as exc:
        app.logger.exception("APEX 69.10.8 storage audit failed")
        return jsonify({
            "ok": False,
            "schema_version": "apex.storage_audit.v2",
            "endpoint": "/api/admin/storage/audit",
            "read_only": True,
            "maintenance_applied": False,
            "version": VERSION,
            "error": type(exc).__name__,
        }), 500

@app.get("/api/runtime/health")
def api_apex65_runtime_health():
    """APEX 65.2 canonical runtime health without triggering engine work."""
    payload = _apex65_runtime_health_payload()
    return jsonify(payload)


@app.get("/api/runtime/dependency-map")
def api_apex65_runtime_dependency_map():
    """APEX 65.3 static runtime/engine dependency inventory."""
    if not APEX65_DEPENDENCY_MAP_AVAILABLE or apex65_build_dependency_map is None:
        return jsonify({
            "ok": False, "status": "FAILED", "schema_version": "65.5",
            "error": "Runtime dependency mapper unavailable",
        }), 503
    try:
        payload = dict(apex65_build_dependency_map())
        payload["version"] = VERSION
        if apex65_apply_build_identity is not None:
            apex65_apply_build_identity(payload, component_name="runtime_dependency_map", component_version=str(payload.get("schema_version") or "65.5"), runtime_release_version=VERSION)
        return jsonify(payload)
    except Exception as exc:
        app.logger.exception("APEX 65.5 dependency map failed")
        return jsonify({
            "ok": False, "status": "FAILED", "schema_version": "65.5",
            "version": VERSION, "error": type(exc).__name__,
        }), 500


@app.get("/api/runtime/consolidation")
def api_apex65_runtime_consolidation():
    """APEX 65.5 conservative second-level cleanup audit."""
    if not APEX65_CONSOLIDATION_AUDIT_AVAILABLE or apex65_build_consolidation_audit is None:
        return jsonify({
            "ok": False, "status": "FAILED", "schema_version": "65.5",
            "version": VERSION, "error": "Runtime consolidation auditor unavailable",
        }), 503
    try:
        payload = dict(apex65_build_consolidation_audit())
        payload["version"] = VERSION
        if apex65_apply_build_identity is not None:
            apex65_apply_build_identity(payload, component_name="runtime_consolidation", component_version=str(payload.get("schema_version") or "65.5"), runtime_release_version=VERSION)
        else:
            payload["stabilization_build"] = APEX_STABILIZATION_BUILD
        payload["composition_boundary"] = "engine.application_composition:create_app"
        return jsonify(payload)
    except Exception as exc:
        app.logger.exception("APEX 65.5 consolidation audit failed")
        return jsonify({
            "ok": False, "status": "FAILED", "schema_version": "65.5",
            "version": VERSION, "error": type(exc).__name__,
        }), 500


@app.get("/api/runtime/monday-readiness")
def api_apex65_monday_readiness():
    """APEX 65.6.1 side-effect-free Monday critical-path preflight."""
    if not APEX65_MONDAY_READINESS_AVAILABLE or apex65_build_monday_readiness is None:
        return jsonify({
            "ok": False, "status": "BLOCKED", "schema_version": "65.6.1",
            "version": VERSION, "monday_ready": False,
            "blockers": [{"step": "readiness_aggregator", "detail": "Monday readiness aggregator unavailable"}],
        }), 503
    try:
        runtime_health = _apex65_runtime_health_payload()
        dependency_map = dict(apex65_build_dependency_map()) if APEX65_DEPENDENCY_MAP_AVAILABLE and apex65_build_dependency_map else {
            "summary": {"monday_critical_missing": ["dependency_map_unavailable"], "monday_critical_not_active": []}
        }
        route_methods = set()
        for rule in app.url_map.iter_rules():
            path = str(rule.rule)
            for method in rule.methods:
                if method not in {"HEAD", "OPTIONS"}:
                    route_methods.add((method, path))
        broker_fields = (
            "ETRADE_CONSUMER_KEY", "ETRADE_CONSUMER_SECRET", "ETRADE_OAUTH_TOKEN",
            "ETRADE_OAUTH_TOKEN_SECRET", "ETRADE_ACCOUNT_ID_KEY",
        )
        broker_freshness = {
            "issued_at": os.getenv("ETRADE_OAUTH_TOKEN_ISSUED_AT"),
            "refreshed_at": os.getenv("ETRADE_OAUTH_TOKEN_REFRESHED_AT") or os.getenv("ETRADE_OAUTH_TOKEN_UPDATED_AT"),
            "expires_at": os.getenv("ETRADE_OAUTH_TOKEN_EXPIRES_AT"),
            "max_age_seconds": os.getenv("ETRADE_OAUTH_TOKEN_MAX_AGE_SECONDS"),
            "warn_before_expiry_seconds": os.getenv("ETRADE_OAUTH_TOKEN_WARN_BEFORE_EXPIRY_SECONDS", "7200"),
            "source": "render_env_local_metadata",
        }
        payload = apex65_build_monday_readiness(
            version=VERSION, runtime_health=runtime_health, dependency_map=dependency_map,
            registered_routes=route_methods,
            tv_webhook_secret_configured=bool(os.getenv("TV_WEBHOOK_SECRET") or os.getenv("TRADINGVIEW_SECRET")),
            broker_credentials_configured=all(bool(os.getenv(k)) for k in broker_fields),
            live_trading_enabled=os.getenv("ETRADE_ENABLE_TRADING", "false").strip().lower() == "true",
            broker_credential_freshness=broker_freshness,
        )
        if apex65_apply_build_identity is not None:
            apex65_apply_build_identity(payload, component_name="monday_readiness", component_version=str(payload.get("schema_version") or "65.6.1"), runtime_release_version=VERSION)
        else:
            payload["stabilization_build"] = APEX_STABILIZATION_BUILD
        return jsonify(payload), (200 if payload.get("monday_ready") else 503)
    except Exception as exc:
        app.logger.exception("APEX 65.6.1 Monday readiness failed")
        return jsonify({
            "ok": False, "status": "BLOCKED", "schema_version": "65.6.1",
            "version": VERSION, "monday_ready": False, "error": type(exc).__name__,
        }), 500


# APEX 65.7.5 — unavoidable production process bootstrap.
#
# Render may override render.yaml/start_render.sh and may bypass wsgi.py. Every
# production serving path observed in APEX still imports this legacy app module,
# because it owns the Flask application and route registry. Ensure the dedicated
# scanner subprocess here, after route registration, so scanner startup no longer
# depends on a particular Gunicorn target or Flask request hook. The scanner child
# sets APEX_SCANNER_PROCESS=true before importing this module, preventing recursion.
try:
    from engine.scanner_process_supervisor import ensure_scanner_process as _apex6575_ensure_scanner_process
    _APEX6575_SCANNER_BOOTSTRAP = _apex6575_ensure_scanner_process(source="app_module_import")
    app.config["APEX_SCANNER_SUPERVISOR"] = _APEX6575_SCANNER_BOOTSTRAP
except Exception as _apex6575_scanner_bootstrap_err:
    _APEX6575_SCANNER_BOOTSTRAP = {
        "enabled": True,
        "last_ensure_source": "app_module_import",
        "last_error": f"{type(_apex6575_scanner_bootstrap_err).__name__}: {_apex6575_scanner_bootstrap_err}",
    }
    app.config["APEX_SCANNER_SUPERVISOR_ERROR"] = _APEX6575_SCANNER_BOOTSTRAP["last_error"]
    print(f"APEX 65.7.5 scanner bootstrap failed open for web: {_apex6575_scanner_bootstrap_err}", flush=True)

_APEX65_STARTUP_ROUTE_AUDIT = _apex65_route_audit()
if not _APEX65_STARTUP_ROUTE_AUDIT["ok"]:
    app.logger.warning("APEX65 runtime route audit degraded: %s", _APEX65_STARTUP_ROUTE_AUDIT)
else:
    print(f"APEX 65.0 runtime route audit healthy ({_APEX65_STARTUP_ROUTE_AUDIT['route_count']} method/routes).", flush=True)

# Warm the cache after Gunicorn has finished importing routes. This uses an
# isolated daemon thread and never delays the health check or first HTTP request.
if os.getenv("WARM_IOS_ON_IMPORT", "true").lower() == "true":
    _ios_warm_timer = threading.Timer(
        float(os.getenv("IOS_WARM_DELAY_SECONDS", "12")),
        lambda: _schedule_ios_refresh(ASSISTANT_TICKER),
    )
    _ios_warm_timer.daemon = True
    _ios_warm_timer.start()

if RUN_SCANNER_ON_IMPORT:
    start_background_scanner()

if __name__ == "__main__":
    print(f"Starting APEX {VERSION}", flush=True)
    if os.getenv("RUN_SCANNER_ON_IMPORT", "false").lower() != "true":
        print("Background scanner disabled for direct app.py execution. Set RUN_SCANNER_ON_IMPORT=true to enable it.", flush=True)
    port = int(os.getenv("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
