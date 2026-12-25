"""engine/execution/trade_routes.py — Trade Command Center routes.

register_trade_routes(app, **hooks) attaches every /api/trade, /api/broker and the
/apex_os/trade_command route to the existing Flask app. Isolated here so app.py's
delta is one non-fatal call. All broker-specific logic stays behind the adapter; all
order-changing endpoints run the risk guard and audit the event.

Every JSON response uses the shared envelope:
  { ok, mode, data, warnings, errors, timestamp }
"""
from __future__ import annotations

import datetime as dt
import os
import secrets
import time
from typing import Any, Callable, Dict, Optional

from flask import request, render_template, jsonify

from engine.brokers.etrade_adapter import ETradeAdapter
from engine.options.options_data_bus import OptionsDataBus
from engine.execution.broker_interface import OrderIntent, ChangeIntent, envelope
from engine.execution.complex_options import ComplexLeg, ComplexOrderIntent, build_ticket, validate_ticket
from engine.execution.bracket_manager import get_bracket_manager
from engine.execution import trade_risk_guard as guard
from engine.execution.trade_audit import audit, read_audit
from engine.execution.canonical_execution import get_execution_boundary
from engine.execution import canonical_governance as _gov
from engine.canonical_market_calendar import rth_open
from zoneinfo import ZoneInfo

def _server_spx_session() -> str:
    """Server-authoritative entry state. Fail closed on calendar errors."""
    try:
        return "MARKET_OPEN" if rth_open(dt.datetime.now(ZoneInfo("America/New_York"))) else "CLOSED"
    except Exception:
        return "CLOSED"

# Module state (single trader, single active plan in V1).
_ADAPTER: Optional[ETradeAdapter] = None
_BUS: Optional[OptionsDataBus] = None
_LAST_ORDER_EPOCH: Dict[str, float] = {}


def _adapter() -> ETradeAdapter:
    global _ADAPTER
    if _ADAPTER is None:
        _ADAPTER = ETradeAdapter()
    return _ADAPTER


def _bus() -> OptionsDataBus:
    global _BUS
    if _BUS is None:
        _BUS = OptionsDataBus()
    return _BUS


def register_trade_routes(
    app,
    *,
    quantdata_chain_fetcher: Optional[Callable] = None,
    polygon_chain_fetcher: Optional[Callable] = None,
    polygon_expirations_provider: Optional[Callable[[], Any]] = None,
    spot_provider: Optional[Callable[[], float]] = None,
    expected_path_provider: Optional[Callable[[], Optional[float]]] = None,
    spx_candles_provider: Optional[Callable[[int, int], Any]] = None,
    decision_provider: Optional[Callable[[], Any]] = None,
) -> None:
    """Attach all trade routes. Optional hooks let app.py inject its existing
    QuantData / Polygon chain fetchers and SPX spot; failover order is
    QuantData → Polygon/Massive → E*TRADE."""
    bus = _bus()

    def _governance_snapshot() -> Optional[Dict[str, Any]]:
        # APEX 66.4.0 — capture the current canonical decision governance summary
        # at PREVIEW time so the boundary can enforce it at placement. Returns an
        # explicit unavailable snapshot (not None) when no decision can be built,
        # so the boundary fails closed on opening new risk rather than silently
        # skipping governance.
        if decision_provider is None:
            return None
        try:
            return _gov.governance_snapshot_from_decision(decision_provider())
        except Exception:
            return {"available": False}

    if quantdata_chain_fetcher:
        bus.register("quantdata", quantdata_chain_fetcher)
    if polygon_chain_fetcher:
        bus.register("polygon", polygon_chain_fetcher)
    # E*TRADE market API is always the final fallback.
    bus.register("etrade", lambda sym, exp, side: (
        (_adapter().get_option_chain(sym, exp, side).data or {}).get("contracts")))

    def _spot() -> Optional[float]:
        try:
            return float(spot_provider()) if spot_provider else None
        except Exception:
            return None

    def _expected_path() -> Optional[float]:
        try:
            return expected_path_provider() if expected_path_provider else None
        except Exception:
            return None

    # APEX 69.10.39 — segregated paper webhook, no broker adapter mutation.
    @app.route("/api/paper/traderspost/status")
    def _tp_paper_status():
        return jsonify({"ok": True, "mode": os.getenv("APEX_TRADERSPOST_MODE", "disabled"),
                        "send_enabled": os.getenv("APEX_TRADERSPOST_SEND_ENABLED", "false").lower() == "true",
                        "live_etrade_order_routing_enabled": os.getenv("APEX_LIVE_ORDER_ROUTING_ENABLED", "false").lower() == "true",
                        "fill_confirmation_supported": False})

    def _tp_paper_authorized() -> bool:
        """One shared operator authentication check for paper-only routes."""
        configured = os.getenv("APEX_TRADERSPOST_OPERATOR_TOKEN", "")
        supplied = request.headers.get("X-APEX-Paper-Token", "")
        return len(configured) >= 24 and secrets.compare_digest(configured, supplied)

    @app.route("/api/paper/traderspost/auth-check", methods=["GET"])
    def _tp_paper_auth_check():
        """Read-only operator-token probe; never transmits an order or a secret."""
        if not _tp_paper_authorized():
            return jsonify({"ok": False, "authorized": False}), 403
        return jsonify({
            "ok": True,
            "authorized": True,
            "mode": os.getenv("APEX_TRADERSPOST_MODE", "disabled"),
            "send_enabled": os.getenv("APEX_TRADERSPOST_SEND_ENABLED", "false").lower() == "true",
        }), 200

    @app.route("/api/paper/traderspost/readiness", methods=["GET"])
    def _tp_paper_readiness():
        if not _tp_paper_authorized():
            return jsonify({"ok": False, "authorized": False}), 403
        from engine.execution.traderspost_paper import readiness
        return jsonify(readiness()), 200

    @app.route("/api/paper/traderspost/connectivity-test", methods=["POST"])
    def _tp_paper_connectivity_test():
        if not _tp_paper_authorized():
            return jsonify({"ok": False, "authorized": False}), 403
        from engine.execution.traderspost_paper import connectivity_test
        try:
            result = connectivity_test()
            return jsonify(result), 200 if result["ok"] else 502
        except ValueError:
            return jsonify({"ok": False, "error": "invalid connectivity test request"}), 400

    # APEX paper Control Panel: read-only, protected by engine.auth's existing
    # application-wide browser-session/API-key authentication. No operator token
    # is required for read-only data, and no trading endpoint is exposed here.
    @app.route("/apex_os/traderspost", methods=["GET"])
    def _tp_paper_control_panel():
        return render_template("traderspost_paper_panel.html")

    @app.route("/api/paper/traderspost/panel-summary", methods=["GET"])
    def _tp_paper_panel_summary():
        from engine.execution.traderspost_paper import panel_summary
        response = jsonify(panel_summary())
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/api/paper/traderspost/foundation", methods=["GET"])
    def _tp_paper_foundation():
        # Session/API authentication is applied by the existing APEX global guard.
        # No operator token is needed for redacted read-only readiness.
        from engine.execution.paper_execution_foundation import snapshot
        response = jsonify(snapshot())
        response.headers["Cache-Control"] = "no-store"
        return response

    # Initialize once at registration after the durable /data mount is visible.
    # Failure is reported read-only and NEVER changes execution authority.
    from engine.execution.paper_execution_foundation import initialize_ledger
    try:
        initialize_ledger()
        app.config["PAPER_LEDGER_INIT_ERROR"] = None
    except (OSError, RuntimeError, __import__("sqlite3").Error) as exc:
        app.config["PAPER_LEDGER_INIT_ERROR"] = type(exc).__name__ + ":" + str(exc)

    from engine.execution.paper_reconciliation import initialize_reconciliation
    try:
        initialize_reconciliation()
        app.config["PAPER_RECONCILIATION_INIT_ERROR"] = None
    except (OSError, RuntimeError, __import__("sqlite3").Error) as exc:
        app.config["PAPER_RECONCILIATION_INIT_ERROR"] = type(exc).__name__ + ":" + str(exc)

    # CSV evidence is staged only through offline trusted code; no upload or trade route.
    from engine.execution.traderspost_export_evidence import initialize_export_inbox
    try:
        initialize_export_inbox()
        app.config["PAPER_EXPORT_INBOX_INIT_ERROR"] = None
    except (OSError, RuntimeError, __import__("sqlite3").Error) as exc:
        app.config["PAPER_EXPORT_INBOX_INIT_ERROR"] = type(exc).__name__

    @app.route("/api/paper/traderspost/ledger-health", methods=["GET"])
    def _tp_paper_ledger_health():
        # Existing global session/API authentication applies; no write operations.
        from engine.execution.paper_execution_foundation import snapshot
        from engine.execution.paper_execution_foundation import canonical_binding_health
        data = snapshot()
        binding = canonical_binding_health()
        from engine.execution.paper_reconciliation import reconciliation_health
        reconciliation = reconciliation_health()
        from engine.execution.traderspost_export_evidence import export_inbox_health
        export_inbox = export_inbox_health()
        response = jsonify({"ok": data.get("ok", False),
                            "ledger_state": data.get("ledger_state"),
                            "ledger_initialization_error": app.config.get("PAPER_LEDGER_INIT_ERROR"),
                            "records": data.get("records", 0),
                            "unresolved": data.get("unresolved", 0),
                            "ready_for_unattended_orders": False,
                            "canonical_binding_operational": binding["operational"],
                            "canonical_binding_detail": binding["reason"],
                            "broker_reconciliation_operational": False,
                            "broker_reconciliation_detail": "TRADERSPOST_DEVELOPER_API_UNAVAILABLE",
                            "evidence_source": "MANUAL_CSV_EXPORT_QUARANTINED",
                            "export_inbox_state": export_inbox["state"],
                            "quarantined_csv_events": export_inbox["quarantined_csv_events"],
                            "export_inbox_initialization_error": app.config.get("PAPER_EXPORT_INBOX_INIT_ERROR"),
                            "reconciliation_journal": reconciliation["journal_state"],
                            "quarantined_events": reconciliation["quarantined_events"],
                            "reconciliation_initialization_error": app.config.get("PAPER_RECONCILIATION_INIT_ERROR")})
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/api/paper/traderspost/order-preflight", methods=["GET", "POST"])
    def _tp_paper_order_preflight():
        # Diagnostics only. POST evaluates proposed input but NEVER transmits it.
        # Reuse the operator token for candidate evaluation; status GET requires
        # only the existing global authenticated dashboard session.
        from engine.execution.paper_order_preflight import inspect
        if request.method == "POST" and not _tp_paper_authorized():
            return jsonify({"ok": False, "error": "unauthorized"}), 403
        candidate = request.get_json(silent=True) if request.method == "POST" else None
        if request.method == "POST" and not isinstance(candidate, dict):
            return jsonify({"ok": False, "error": "candidate JSON object required"}), 400
        response = jsonify(inspect(candidate))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/api/paper/traderspost/supervised-preview", methods=["POST"])
    def _tp_paper_supervised_preview():
        if not _tp_paper_authorized():
            return jsonify({"ok": False, "error": "unauthorized"}), 403
        candidate = request.get_json(silent=True)
        if not isinstance(candidate, dict):
            return jsonify({"ok": False, "error": "candidate JSON object required"}), 400
        from engine.execution.supervised_paper_preview import preview
        response = jsonify(preview(candidate))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/api/paper/traderspost/dispatch", methods=["POST"])
    def _tp_paper_dispatch():
        # Same operator-token enforcement as the read-only probe.
        if not _tp_paper_authorized():
            return jsonify({"ok": False, "error": "unauthorized"}), 403
        from engine.execution.traderspost_paper import dispatch
        try:
            return jsonify({"ok": True, **dispatch(request.get_json(silent=True) or {})})
        except (ValueError, OSError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400

    # ── broker status / accounts ─────────────────────────────────────────
    @app.route("/api/broker/etrade/status")
    def _etrade_status():
        r = _adapter().status()
        return jsonify(envelope(r.ok, r.data, mode=r.mode, warnings=r.warnings, errors=r.errors))

    @app.route("/api/broker/etrade/diagnostics")
    def _etrade_diagnostics():
        from engine.broker_integration_completion import build_diagnostics
        exp = request.args.get("expiration", "")
        side = request.args.get("side", "CALL").upper()
        def fetch(symbol, expiration, option_side):
            started = time.perf_counter()
            result = _bus().get_chain(symbol, expiration, option_side)
            result["latency_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
            return result
        data = build_diagnostics(adapter=_adapter(), chain_fetcher=fetch,
                                 expiration=exp, side=side)
        return jsonify(envelope(True, data, mode=_adapter().mode))

    @app.route("/api/broker/etrade/accounts")
    def _etrade_accounts():
        r = _adapter().list_accounts()
        audit("ACCOUNTS_LISTED", {"ok": r.ok})
        return jsonify(envelope(r.ok, r.data, mode=r.mode, warnings=r.warnings, errors=r.errors))

    # ── chain / contract selection ───────────────────────────────────────
    @app.route("/api/trade/spx/expirations")
    def _spx_expirations():
        # Prefer Polygon's real SPX expirations; fall back to the E*TRADE adapter.
        if polygon_expirations_provider:
            try:
                exps = polygon_expirations_provider() or []
                if exps:
                    return jsonify(envelope(True, {"expirations": exps, "source": "polygon"}))
            except Exception as e:
                # fall through to E*TRADE
                pass
        r = _adapter().get_option_expirations("SPX")
        data = dict(r.data or {})
        data.setdefault("source", "etrade")
        return jsonify(envelope(r.ok, data, mode=r.mode, warnings=r.warnings, errors=r.errors))

    @app.route("/api/trade/spx/chain")
    def _spx_chain():
        exp = request.args.get("expiration", "")
        side = request.args.get("side", "CALL").upper()
        if not exp:
            return jsonify(envelope(False, errors=["expiration is required (YYYY-MM-DD)"]))
        res = _bus().get_chain("SPX", exp, side)
        audit("QUOTE_SNAPSHOT", {"expiration": exp, "side": side,
                                 "source": res.get("source"), "n": len(res.get("contracts", []))})
        contracts = res.get("contracts", [])
        res["field_sources"] = {
            "bid": res.get("source"), "ask": res.get("source"),
            "mid": "apex_calculated", "spread_pct": "apex_calculated",
            "liquidity_score": "apex_calculated",
            "volume": res.get("source"), "open_interest": res.get("source"),
            "delta": res.get("source"), "gamma": res.get("source"),
            "theta": res.get("source"), "vega": res.get("source"), "iv": res.get("source"),
        }
        res["coverage"] = {
            "contracts": len(contracts),
            "two_sided_quotes": sum(1 for c in contracts if c.get("bid") is not None and c.get("ask") is not None),
            "greeks": sum(1 for c in contracts if any(c.get(k) is not None for k in ("delta", "gamma", "theta", "vega"))),
            "iv": sum(1 for c in contracts if c.get("iv") is not None),
        }
        return jsonify(envelope(bool(contracts), res,
                                warnings=res.get("warnings", [])))

    @app.route("/api/trade/spx/recommended-contracts")
    def _spx_recommended():
        exp = request.args.get("expiration", "")
        side = request.args.get("side", "CALL").upper()
        if not exp:
            return jsonify(envelope(False, errors=["expiration is required"]))
        res = _bus().get_chain("SPX", exp, side)
        spot = _spot()
        recs = _bus().recommend_contracts(res.get("contracts", []), spot=spot or 0,
                                          expected_path=_expected_path(), side=side)
        return jsonify(envelope(True, {"recommended": recs, "spot": spot,
                                       "source": res.get("source")}))

    @app.route("/api/trade/spx/select-contract", methods=["POST"])
    def _spx_select():
        body = request.get_json(silent=True) or {}
        audit("CONTRACT_SELECTED", {"osi_key": body.get("osi_key"), "strike": body.get("strike"),
                                    "side": body.get("side")})
        return jsonify(envelope(True, {"selected": body}))

    @app.route("/api/trade/spx/candles")
    def _spx_candles():
        """SPX cash candles for the command-center chart, in Lightweight Charts shape.
        Reuses APEX's existing SPX fetch (I:SPX). Returns UTC-second timestamps."""
        try:
            days = max(1, min(5, int(request.args.get("days", 1))))
        except Exception:
            days = 1
        try:
            tf = int(request.args.get("tf", 5))
        except Exception:
            tf = 5
        tf = tf if tf in (1, 5, 15) else 5
        if not spx_candles_provider:
            return jsonify(envelope(False, errors=["SPX candle feed not wired on this deployment."]))
        try:
            raw = spx_candles_provider(days, tf) or []
        except Exception as e:
            return jsonify(envelope(False, errors=[f"candle fetch failed: {e}"]))
        candles = []
        for b in raw:
            t = b.get("t")
            if t is None:
                continue
            candles.append({
                "time": int(float(t) / 1000.0),
                "open": b.get("o"), "high": b.get("h"),
                "low": b.get("l"), "close": b.get("c"),
            })
        candles.sort(key=lambda c: c["time"])
        # de-dup identical timestamps (Lightweight Charts requires strictly ascending)
        deduped = []
        seen = set()
        for c in candles:
            if c["time"] in seen:
                continue
            seen.add(c["time"])
            deduped.append(c)
        # The underlying fetch over-fetches (~20 calendar days) so it can fall back
        # to the last completed session when markets are closed. Trim to the last
        # `days` ET trading sessions so the chart shows a clean intraday view.
        try:
            try:
                from zoneinfo import ZoneInfo
                _ET = ZoneInfo("America/New_York")
            except Exception:
                _ET = dt.timezone.utc
            by_day = {}
            order = []
            for c in deduped:
                d = dt.datetime.fromtimestamp(c["time"], _ET).strftime("%Y-%m-%d")
                if d not in by_day:
                    by_day[d] = []
                    order.append(d)
                by_day[d].append(c)
            keep = order[-days:]
            deduped = [c for d in keep for c in by_day[d]]
            sessions = keep
        except Exception:
            sessions = []
        last = deduped[-1]["close"] if deduped else None
        return jsonify(envelope(bool(deduped), {"candles": deduped, "count": len(deduped),
                                                "sessions": sessions,
                                                "last": last, "tf": tf, "days": days}))

    @app.route("/api/trade/spx/project-levels", methods=["POST"])
    def _spx_project_levels():
        """Server-side source of truth for the dual chart. Projects trade lines between
        the SPX index axis and the option premium axis. Body:
          { spot, base_premium, delta, gamma?, source_axis: 'spx'|'premium',
            levels: {ENTRY,STOP,BREAKEVEN,TP1,TP2,TP3}, suggest?: bool }"""
        from engine.execution import price_mapper as pm
        body = request.get_json(silent=True) or {}
        try:
            spot = float(body.get("spot"))
            base_premium = float(body.get("base_premium"))
            delta = float(body.get("delta"))
        except (TypeError, ValueError):
            return jsonify(envelope(False, errors=["spot, base_premium and delta are required numbers"]))
        gamma = float(body.get("gamma") or 0.0)
        source_axis = str(body.get("source_axis", "premium")).lower()
        data: Dict[str, Any] = {}
        if body.get("suggest"):
            data["suggested"] = pm.suggest_bracket(base_premium, spot=spot, delta=delta, gamma=gamma)
        levels = body.get("levels") or {}
        if levels:
            try:
                data["projected"] = pm.project_levels(levels, source_axis, spot=spot,
                                                      base_premium=base_premium, delta=delta, gamma=gamma)
            except ValueError as e:
                return jsonify(envelope(False, errors=[str(e)]))
        return jsonify(envelope(True, data))

    # ── entry preview / place ────────────────────────────────────────────
    @app.route("/api/trade/spx/preview-entry", methods=["POST"])
    def _preview_entry():
        body = request.get_json(silent=True) or {}
        contract = body.get("contract") or {}
        qty = int(body.get("quantity") or 0)
        entry = body.get("entry_premium")
        stop = body.get("stop_premium")
        decision = guard.validate_entry(
            contract=contract, quantity=qty, entry_premium=entry, stop_premium=stop,
            session_state=_server_spx_session(),
            last_order_epoch=_LAST_ORDER_EPOCH.get("SPX"), now_epoch=time.time(),
        )
        audit("PREVIEW_REQUEST", {"contract": contract.get("osi_key"), "qty": qty,
                                  "entry": entry, "stop": stop, "risk": decision.to_dict()})
        if not decision.allow:
            audit("RISK_REJECTION", {"stage": "preview_entry", "reasons": decision.reasons})
            return jsonify(envelope(False, {"risk": decision.to_dict()},
                                    errors=decision.reasons))
        intent = OrderIntent(symbol="SPX", osi_key=contract.get("osi_key", ""),
                             side=contract.get("side", "CALL"), action="BUY_OPEN",
                             quantity=qty, order_type="LIMIT", limit_price=entry, tag="ENTRY")
        r = _adapter().preview_order(intent)
        preview_id = (r.data or {}).get("preview_id")
        if r.ok and preview_id:
            get_execution_boundary().register_preview(
                preview_id, contract=contract, quantity=qty, entry_premium=entry,
                stop_premium=stop, session_state=_server_spx_session(),
                intent=intent, governance=_governance_snapshot(),
            )
        audit("PREVIEW_RESPONSE", {"ok": r.ok, "preview_id": preview_id})
        data = {"risk": decision.to_dict(), "broker": r.data,
                "preview_id": preview_id, "intent": intent.to_dict()}
        return jsonify(envelope(r.ok, data, mode=r.mode, warnings=decision.warnings, errors=r.errors))

    @app.route("/api/trade/spx/place-entry", methods=["POST"])
    def _place_entry():
        if os.getenv("APEX_LIVE_ORDER_ROUTING_ENABLED", "false").lower() != "true":
            return jsonify(envelope(False, errors=["Live E*TRADE order routing disabled; paper gateway is separate."])), 403
        body = request.get_json(silent=True) or {}
        if not body.get("confirmed") and guard.RiskLimits.from_env().require_confirmation:
            return jsonify(envelope(False, errors=["Confirmation required (confirmed=true)."]))
        contract = body.get("contract") or {}
        qty = int(body.get("quantity") or 0)
        entry = body.get("entry_premium")
        preview_id = body.get("preview_id")
        intent = OrderIntent(symbol="SPX", osi_key=contract.get("osi_key", ""),
                             side=contract.get("side", "CALL"), action="BUY_OPEN",
                             quantity=qty, order_type="LIMIT", limit_price=entry, tag="ENTRY")
        r = get_execution_boundary().execute_single_leg(
            adapter=_adapter(), preview_id=preview_id, intent=intent, contract=contract,
            quantity=qty, entry_premium=entry, stop_premium=body.get("stop_premium"),
            session_state=_server_spx_session(),
            last_order_epoch=_LAST_ORDER_EPOCH.get("SPX"),
        )
        if r.ok:
            _LAST_ORDER_EPOCH["SPX"] = time.time()
        elif (r.data or {}).get("risk"):
            audit("RISK_REJECTION", {"stage": "place_entry", "risk": (r.data or {}).get("risk")})
        bracket = None
        if r.ok:
            bm = get_bracket_manager()
            b = bm.create(symbol="SPX", osi_key=intent.osi_key, side=intent.side, quantity=qty,
                          entry_price=entry, stop_price=body.get("stop_premium") or 0,
                          tp_prices=body.get("tp_prices") or [])
            bm.transition(b.bracket_id, "PREVIEWED"); bm.transition(b.bracket_id, "SENT")
            bracket = b.bracket_id
        audit("ORDER_PLACED", {"ok": r.ok, "preview_id": preview_id, "bracket": bracket})
        audit("BROKER_RESPONSE", {"ok": r.ok, "data": r.data})
        return jsonify(envelope(r.ok, {"broker": r.data, "bracket_id": bracket},
                                mode=r.mode, errors=r.errors))

    # ── APEX 18.0.1 strategy arming / complex order preview and placement ──
    @app.route("/api/trade/spx/arm-strategy", methods=["POST"])
    def _arm_strategy():
        body = request.get_json(silent=True) or {}
        recommendation = body.get("recommendation") or {}
        expiration = str(body.get("expiration") or "")
        if not recommendation or not expiration:
            return jsonify(envelope(False, errors=["recommendation and expiration are required."]))
        calls = _bus().get_chain("SPX", expiration, "CALL")
        puts = _bus().get_chain("SPX", expiration, "PUT")
        ticket = build_ticket(
            recommendation=recommendation, expiration=expiration,
            call_contracts=calls.get("contracts", []), put_contracts=puts.get("contracts", []),
            quantity=int(body.get("quantity") or 1), limit_price=body.get("limit_price"),
        )
        audit("STRATEGY_ARMED", {"strategy": recommendation.get("strategy"), "expiration": expiration,
                                 "state": ticket.get("state"), "legs": len((ticket.get("intent") or {}).get("legs", []))})
        return jsonify(envelope(ticket.get("ready_for_preview", False), ticket,
                                warnings=ticket.get("warnings", []), errors=ticket.get("errors", [])))

    def _complex_intent(payload):
        raw = payload.get("intent") or payload
        legs = tuple(ComplexLeg(**{k: v for k, v in leg.items() if k in ComplexLeg.__dataclass_fields__})
                     for leg in (raw.get("legs") or []))
        return ComplexOrderIntent(
            symbol=str(raw.get("symbol") or "SPX"), strategy=str(raw.get("strategy") or "CUSTOM"),
            legs=legs, quantity=int(raw.get("quantity") or 1),
            price_effect=str(raw.get("price_effect") or "NET_DEBIT"),
            limit_price=float(raw.get("limit_price") or 0),
            time_in_force=str(raw.get("time_in_force") or "DAY"),
            order_type=str(raw.get("order_type") or "LIMIT"),
            all_or_none=bool(raw.get("all_or_none", False)),
            recommendation_id=str(raw.get("recommendation_id") or ""),
        )

    @app.route("/api/trade/spx/preview-strategy", methods=["POST"])
    def _preview_strategy():
        body = request.get_json(silent=True) or {}
        errors = validate_ticket(body)
        max_loss = ((body.get("economics") or {}).get("max_loss"))
        if max_loss is not None and float(max_loss) > guard.RiskLimits.from_env().max_risk_dollars:
            errors.append(f"Maximum loss ${float(max_loss):.2f} exceeds APEX risk limit.")
        if errors:
            audit("COMPLEX_PREVIEW_REJECTED", {"errors": errors})
            return jsonify(envelope(False, {"state": "ARMED_EXECUTION_BLOCKED"}, errors=errors))
        intent = _complex_intent(body)
        # Preview is not an execution authorization. Still validate RTH before
        # any broker-facing complex preview. Placement repeats this validation.
        precheck = guard.validate_complex_entry(
            intent=intent, economics=body.get("economics") or {},
            session_state=_server_spx_session())
        if not precheck.allow:
            return jsonify(envelope(False, {"risk": precheck.to_dict()},
                                    errors=precheck.reasons))
        r = _adapter().preview_complex_order(intent)
        preview_id = (r.data or {}).get("preview_id")
        if r.ok and preview_id:
            get_execution_boundary().register_complex_preview(
                str(preview_id), intent=intent, economics=body.get("economics") or {},
                session_state=_server_spx_session(),
                governance=_governance_snapshot())
        data = {"state": "PREVIEWED" if r.ok else "ARMED_EXECUTION_BLOCKED",
                "intent": intent.to_dict(), "broker": r.data,
                "preview_id": preview_id, "economics": body.get("economics") or {}}
        audit("COMPLEX_PREVIEW_RESPONSE", {"ok": r.ok, "strategy": intent.strategy,
                                           "preview_id": data.get("preview_id"), "legs": len(intent.legs)})
        return jsonify(envelope(r.ok, data, mode=r.mode, warnings=r.warnings, errors=r.errors))

    @app.route("/api/trade/spx/place-strategy", methods=["POST"])
    def _place_strategy():
        if os.getenv("APEX_LIVE_ORDER_ROUTING_ENABLED", "false").lower() != "true":
            return jsonify(envelope(False, errors=["Live E*TRADE order routing disabled; paper gateway is separate."])), 403
        body = request.get_json(silent=True) or {}
        if not body.get("confirmed"):
            return jsonify(envelope(False, errors=["Explicit human confirmation is required."]))
        if not body.get("preview_id"):
            return jsonify(envelope(False, errors=["A valid broker preview_id is required."]))
        errors = validate_ticket(body)
        if errors:
            return jsonify(envelope(False, errors=errors))
        intent = _complex_intent(body)
        r = get_execution_boundary().execute_complex(
            adapter=_adapter(), preview_id=str(body.get("preview_id")), intent=intent,
            economics=body.get("economics") or {},
            session_state=_server_spx_session(),
            last_order_epoch=_LAST_ORDER_EPOCH.get("SPX"))
        if r.ok:
            _LAST_ORDER_EPOCH["SPX"] = time.time()
        audit("COMPLEX_ORDER_PLACED", {"ok": r.ok, "strategy": intent.strategy,
                                       "legs": len(intent.legs), "preview_id": body.get("preview_id")})
        return jsonify(envelope(r.ok, {"state": "SUBMITTED" if r.ok else "BLOCKED", "broker": r.data},
                                mode=r.mode, warnings=r.warnings, errors=r.errors))

    @app.route("/api/trade/spx/active-position")
    def _active_position():
        bm = get_bracket_manager()
        brackets = [b.to_dict() for b in bm.open_brackets()]
        pos = _adapter().get_positions(_adapter().account_id_key) if _adapter().configured else None
        return jsonify(envelope(True, {"brackets": brackets,
                                       "positions": (pos.data if pos and pos.ok else {})}))

    # ── change (drag stop / TP) ──────────────────────────────────────────
    @app.route("/api/trade/spx/preview-change", methods=["POST"])
    def _preview_change():
        body = request.get_json(silent=True) or {}
        line = str(body.get("line", "")).upper()
        new_price = body.get("new_price")
        decision = guard.validate_line_drag(
            line=line, new_price=new_price,
            entry_premium=body.get("entry_premium"), current_premium=body.get("current_premium"),
            levels=body.get("levels") or {}, side=body.get("side", "CALL"),
            position_qty=int(body.get("position_qty") or 0),
            exit_qty=body.get("exit_qty"),
            breakeven_armed=bool(body.get("breakeven_armed")),
        )
        audit("DRAG_EVENT", {"line": line, "new_price": new_price, "risk": decision.to_dict()})
        if not decision.allow:
            audit("DRAG_REJECTED", {"line": line, "reasons": decision.reasons})
            return jsonify(envelope(False, {"risk": decision.to_dict()}, errors=decision.reasons))
        order_id = body.get("order_id")
        ci = ChangeIntent(order_id=order_id or "",
                          new_limit_price=new_price if line != "STOP" else None,
                          new_stop_price=new_price if line == "STOP" else None, tag=line)
        r = _adapter().preview_change_order(order_id, ci) if order_id else None
        preview_id = ((r.data or {}).get("preview_id") if r else None)
        risk_context = {
            "line": line, "new_price": new_price,
            "entry_premium": body.get("entry_premium"), "current_premium": body.get("current_premium"),
            "levels": body.get("levels") or {}, "side": body.get("side", "CALL"),
            "position_qty": int(body.get("position_qty") or 0), "exit_qty": body.get("exit_qty"),
            "breakeven_armed": bool(body.get("breakeven_armed")),
        }
        if r and r.ok and preview_id and order_id:
            get_execution_boundary().register_change_preview(
                str(preview_id), order_id=str(order_id), change_intent=ci, risk_context=risk_context)
        data = {"risk": decision.to_dict(),
                "broker": (r.data if r else {}), "preview_id": preview_id,
                "change": ci.to_dict()}
        ok = decision.allow and (r.ok if r else True)
        return jsonify(envelope(ok, data, warnings=decision.warnings,
                                errors=(r.errors if r else [])))

    @app.route("/api/trade/spx/place-change", methods=["POST"])
    def _place_change():
        if os.getenv("APEX_LIVE_ORDER_ROUTING_ENABLED", "false").lower() != "true":
            return jsonify(envelope(False, errors=["Live E*TRADE order routing disabled; paper gateway is separate."])), 403
        body = request.get_json(silent=True) or {}
        if not body.get("confirmed") and guard.RiskLimits.from_env().require_confirmation:
            return jsonify(envelope(False, errors=["Confirmation required (confirmed=true)."]))
        line = str(body.get("line", "")).upper()
        new_price = body.get("new_price")
        order_id = body.get("order_id")
        preview_id = body.get("preview_id")
        ci = ChangeIntent(order_id=order_id or "",
                          new_limit_price=new_price if line != "STOP" else None,
                          new_stop_price=new_price if line == "STOP" else None, tag=line)
        risk_context = {
            "line": line, "new_price": new_price,
            "entry_premium": body.get("entry_premium"), "current_premium": body.get("current_premium"),
            "levels": body.get("levels") or {}, "side": body.get("side", "CALL"),
            "position_qty": int(body.get("position_qty") or 0), "exit_qty": body.get("exit_qty"),
            "breakeven_armed": bool(body.get("breakeven_armed")),
        }
        r = get_execution_boundary().execute_change(
            adapter=_adapter(), preview_id=str(preview_id or ""), order_id=str(order_id or ""),
            change_intent=ci, risk_context=risk_context)
        audit("CHANGE_ORDER", {"ok": r.ok, "line": line, "new_price": new_price, "order_id": order_id})
        return jsonify(envelope(r.ok, {"broker": r.data}, mode=r.mode, errors=r.errors))

    @app.route("/api/trade/spx/cancel-order", methods=["POST"])
    def _cancel_order():
        if os.getenv("APEX_LIVE_ORDER_ROUTING_ENABLED", "false").lower() != "true":
            return jsonify(envelope(False, errors=["Live E*TRADE order routing disabled; paper gateway is separate."])), 403
        body = request.get_json(silent=True) or {}
        order_id = body.get("order_id")
        if not order_id:
            return jsonify(envelope(False, errors=["order_id required"]))
        if not body.get("confirmed") and guard.RiskLimits.from_env().require_confirmation:
            return jsonify(envelope(False, errors=["Confirmation required to cancel an order (confirmed=true)."]))
        r = get_execution_boundary().execute_cancel(adapter=_adapter(), order_id=str(order_id))
        audit("CANCEL_ORDER", {"ok": r.ok, "order_id": order_id})
        return jsonify(envelope(r.ok, {"broker": r.data}, mode=r.mode, errors=r.errors))

    @app.route("/api/trade/spx/flatten", methods=["POST"])
    def _flatten():
        if os.getenv("APEX_LIVE_ORDER_ROUTING_ENABLED", "false").lower() != "true":
            return jsonify(envelope(False, errors=["Live E*TRADE order routing disabled; paper gateway is separate."])), 403
        body = request.get_json(silent=True) or {}
        if not body.get("confirmed") and guard.RiskLimits.from_env().require_confirmation:
            return jsonify(envelope(False, errors=["Confirmation required to flatten (confirmed=true)."]))
        bracket_id = body.get("bracket_id")
        bm = get_bracket_manager()
        result: Dict[str, Any] = {"flattened": None}
        if bracket_id and bm.get(bracket_id):
            b = bm.flatten(bracket_id)
            result["flattened"] = b.to_dict()
        audit("FLATTEN_REQUEST", {"bracket_id": bracket_id})
        return jsonify(envelope(True, result))

    @app.route("/api/trade/spx/audit-log")
    def _audit_log():
        day = request.args.get("day")
        try:
            limit = min(1000, int(request.args.get("limit", 200)))
        except Exception:
            limit = 200
        return jsonify(envelope(True, {"records": read_audit(day, limit)}))

    # ── page ─────────────────────────────────────────────────────────────
    @app.route("/apex_os/trade_command")
    def _trade_command_page():
        try:
            return render_template("trade_command.html")
        except Exception as e:
            # Never 500 the route just because a template is missing.
            return (f"<h2>APEX Trade Command Center</h2><p>Backend online. "
                    f"UI template pending (Phase 2). {e}</p>", 200)
