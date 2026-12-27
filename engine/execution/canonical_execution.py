"""APEX 65.7 canonical live execution boundary.

All single-leg broker submissions must pass here. Preview registration creates a
short-lived execution record; placement re-validates risk immediately before the
irreversible broker call and enforces idempotency.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from engine.execution.broker_interface import BrokerResult, OrderIntent, ChangeIntent
from engine.execution import trade_risk_guard as guard
from engine.execution import canonical_governance as gov
from engine.execution import osi as osi_mod


def _mode(adapter: Any) -> str:
    return getattr(adapter, "mode", "sandbox")


def _preview_ttl() -> float:
    try:
        return max(1.0, float(os.getenv("APEX_EXECUTION_PREVIEW_TTL_SECONDS", "30")))
    except Exception:
        return 30.0


def _governance_enabled() -> bool:
    # APEX 66.4.0 — canonical decision governs OPENING risk. Default on; the
    # escape hatch exists for controlled rollout, never for weakening exits.
    return os.getenv("APEX_EXECUTION_GOVERNANCE_ENABLED", "true").strip().lower() != "false"


def _decision_max_age_seconds() -> float:
    try:
        return max(1.0, float(os.getenv("APEX_CANONICAL_DECISION_MAX_AGE_SECONDS", "180")))
    except Exception:
        return 180.0


def _governance_rejection(adapter: Any, result: "gov.GovernanceResult") -> BrokerResult:
    return BrokerResult(
        ok=False, mode=_mode(adapter),
        data={"governance": result.to_dict()},
        errors=[f"{b['code']}: {b['detail']}" for b in result.blockers],
    )


@dataclass
class PreviewRecord:
    created_at: float
    contract: Dict[str, Any]
    quantity: int
    entry_premium: float
    stop_premium: float
    session_state: str
    intent: OrderIntent
    consumed: bool = False
    governance: Optional[Dict[str, Any]] = None  # APEX 66.4.0 open-risk snapshot


@dataclass
class ComplexPreviewRecord:
    created_at: float
    intent: Any
    economics: Dict[str, Any]
    session_state: str
    consumed: bool = False
    governance: Optional[Dict[str, Any]] = None  # APEX 66.4.0 open-risk snapshot


@dataclass
class ChangePreviewRecord:
    created_at: float
    order_id: str
    change_intent: ChangeIntent
    risk_context: Dict[str, Any]
    consumed: bool = False


@dataclass
class ManagementPreviewRecord:
    created_at: float
    intent: OrderIntent
    held_quantity: int
    consumed: bool = False


def _real_money(adapter: Any) -> bool:
    return bool(getattr(adapter, "trading_enabled", False)) and getattr(adapter, "simulated", False) is not True


def _single_identity(intent: Any) -> tuple:
    """What the user approved in the preview, independent of key spelling."""
    raw = str(getattr(intent, "osi_key", ""))
    limit, stop = getattr(intent, "limit_price", None), getattr(intent, "stop_price", None)
    return (osi_mod.canonical(raw) or raw, intent.symbol, intent.side, intent.action, int(intent.quantity),
            intent.order_type, intent.time_in_force, None if limit is None else round(float(limit), 4),
            None if stop is None else round(float(stop), 4))


def _complex_identity(intent: Any) -> tuple:
    return (intent.symbol, intent.strategy, int(intent.quantity), intent.price_effect,
            round(float(intent.limit_price), 4), intent.time_in_force, intent.order_type, intent.all_or_none,
            tuple((leg.action, osi_mod.canonical(leg.osi_key) or leg.osi_key, leg.side, float(leg.strike),
                   leg.expiration, int(leg.quantity)) for leg in intent.legs))


def _record_result(store: Any, client_order_id: str, result: BrokerResult) -> None:
    order_id = str((result.data or {}).get("order_id") or "")
    if result.ok and order_id:
        store.update_order(client_order_id, status="WORKING", order_id=order_id)
        return
    status = result.outcome if result.outcome in {"REJECTED", "NOT_SENT"} else "UNKNOWN"
    store.update_order(client_order_id, status=status, note="; ".join(result.errors))


class CanonicalExecutionBoundary:
    """``safety`` returns the order manager that holds the limits and the order ledger.

    The process-wide boundary always has one; without it nothing can be opened.
    """

    def __init__(self, safety: Optional[Callable[[], Any]] = None) -> None:
        self._safety = safety
        self._lock = threading.Lock()
        self._previews: Dict[str, PreviewRecord] = {}
        self._complex_previews: Dict[str, ComplexPreviewRecord] = {}
        self._change_previews: Dict[str, ChangePreviewRecord] = {}
        self._management_previews: Dict[str, ManagementPreviewRecord] = {}

    @staticmethod
    def _governed(rec: Any, current: Optional[Dict[str, Any]], side: Any, now_epoch: float) -> Any:
        """The decision must allow this trade at preview and still allow it now."""
        result = None
        for snapshot in (getattr(rec, "governance", None), current):
            if snapshot is None and result is not None:
                continue
            result = gov.evaluate_open_risk(snapshot, proposed_side=side, now_epoch=now_epoch,
                                            max_age_seconds=_decision_max_age_seconds())
            if not result.allow:
                break
        return result

    def _open_risk(self, *, adapter: Any, kind: str, intent: Any, legs: List[Dict[str, Any]],
                   send: Callable[[], BrokerResult], risk: Optional[float],
                   stop_plan: Optional[float] = None) -> BrokerResult:
        """Last gate, ledger write and broker call for an opening order, as one step."""
        if self._safety is None:
            return send()

        def refuse(reasons: List[str]) -> BrokerResult:
            return BrokerResult(ok=False, mode=_mode(adapter), data={"safety": {"blockers": reasons}},
                                errors=reasons, outcome="NOT_SENT")

        safety = self._safety()
        if safety is None:
            return refuse(["Order safety is not running; refusing to open risk."])
        if risk is None:
            return refuse(["The most this order can lose is unknown; refusing to open risk."])
        sent = False
        try:
            with safety.store.exclusive():
                blockers = safety.entry_blockers(adapter, risk=risk)
                if blockers:
                    return refuse(blockers)
                cid = intent.client_order_id
                if not cid:
                    return refuse(["The previewed order has no client order id; preview it again."])
                first = legs[0] if len(legs) == 1 else {}
                safety.store.begin_order(
                    client_order_id=cid, kind=kind, quantity=intent.quantity, legs=legs, stop_plan=stop_plan,
                    osi=first.get("osi", ""), side=getattr(intent, "side", ""), action=first.get("action", ""),
                    price_type=getattr(intent, "price_effect", intent.order_type), limit_price=intent.limit_price)
                sent = True
                try:
                    result = send()
                except Exception as exc:
                    result = BrokerResult(ok=False, mode=_mode(adapter), outcome="UNKNOWN",
                                          errors=[f"{type(exc).__name__} while sending"])
                _record_result(safety.store, cid, result)
        except Exception as exc:
            if not sent:
                return refuse([f"Safety state could not be written ({type(exc).__name__}); nothing was sent."])
            # The ledger row still says SENDING, which keeps new entries blocked.
            result = BrokerResult(ok=False, mode=_mode(adapter), outcome="UNKNOWN",
                                  errors=[f"Result could not be saved ({type(exc).__name__})."])
        if not result.ok and result.outcome not in {"REJECTED", "NOT_SENT"}:
            result.outcome = "UNKNOWN"
            result.errors = ["E*TRADE did not confirm this order, so it may exist. Do not send it again. "
                             "New entries stay blocked until APEX finds the answer.", *result.errors]
        return result

    def register_preview(self, preview_id: str, *, contract: Dict[str, Any], quantity: int,
                         entry_premium: float, stop_premium: float, session_state: str,
                         intent: OrderIntent, governance: Optional[Dict[str, Any]] = None) -> None:
        if not preview_id:
            return
        with self._lock:
            self._previews[str(preview_id)] = PreviewRecord(
                created_at=time.time(), contract=dict(contract), quantity=int(quantity),
                entry_premium=float(entry_premium), stop_premium=float(stop_premium),
                session_state=str(session_state), intent=intent,
                governance=dict(governance) if governance else None,
            )


    def register_complex_preview(self, preview_id: str, *, intent: Any, economics: Dict[str, Any],
                                 session_state: str, governance: Optional[Dict[str, Any]] = None) -> None:
        if not preview_id:
            return
        with self._lock:
            self._complex_previews[str(preview_id)] = ComplexPreviewRecord(
                created_at=time.time(), intent=intent, economics=dict(economics or {}),
                session_state=str(session_state),
                governance=dict(governance) if governance else None,
            )

    def execute_complex(self, *, adapter: Any, preview_id: str, intent: Any,
                        economics: Dict[str, Any], session_state: str,
                        last_order_epoch: Optional[float],
                        governance: Optional[Dict[str, Any]] = None) -> BrokerResult:
        if not preview_id:
            return BrokerResult(ok=False, mode=_mode(adapter), errors=["Missing preview_id; strategy must be previewed before placement."])
        now_epoch = time.time()
        with self._lock:
            rec = self._complex_previews.get(str(preview_id))
            if rec is None:
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Unknown strategy preview_id; create a fresh preview before placement."])
            if rec.consumed:
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Strategy preview already consumed; duplicate submission blocked."])
            if now_epoch - rec.created_at > _preview_ttl():
                self._complex_previews.pop(str(preview_id), None)
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Strategy preview expired; create a fresh preview before placement."])
            if rec.intent is not intent and _complex_identity(rec.intent) != _complex_identity(intent):
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Strategy intent changed after preview; create a fresh preview."])

        decision = guard.validate_complex_entry(
            intent=intent, economics=economics, session_state=session_state,
            last_order_epoch=last_order_epoch, now_epoch=now_epoch,
            live_trading_enabled=_real_money(adapter),
        )
        if not decision.allow:
            return BrokerResult(ok=False, mode=_mode(adapter), data={"risk": decision.to_dict()},
                                errors=decision.reasons, warnings=decision.warnings)

        # APEX 66.4.0 — canonical decision governs OPENING new risk (multi-leg).
        # Direction agreement is only enforced when the strategy expresses a
        # direction; delta-neutral structures still require an ACTIONABLE thesis.
        if _governance_enabled():
            # Direction comes from the legs. A direction sent with the request is used
            # only when the legs cannot be read.
            proposed_dir = guard.strategy_direction(rec.intent) \
                or (economics.get("direction") if isinstance(economics, dict) else None) \
                or getattr(intent, "direction", None)
            g = self._governed(rec, governance, proposed_dir, now_epoch)
            if not g.allow:
                self._complex_previews.pop(str(preview_id), None)
                return _governance_rejection(adapter, g)

        with self._lock:
            rec = self._complex_previews.get(str(preview_id))
            if rec is None or rec.consumed:
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Strategy preview is no longer executable."])
            rec.consumed = True
        approved = rec.intent
        result = self._open_risk(
            adapter=adapter, kind="STRATEGY", intent=approved, risk=guard.strategy_max_loss(approved)[0],
            legs=[{"osi": osi_mod.canonical(leg.osi_key), "action": leg.action, "quantity": leg.quantity}
                  for leg in approved.legs],
            send=lambda: adapter.place_complex_order(preview_id, approved))
        if not result.ok:
            with self._lock:
                self._complex_previews.pop(str(preview_id), None)
        return result


    def register_management_preview(self, preview_id: str, *, intent: OrderIntent,
                                    held_quantity: int) -> None:
        """Bind a risk-reducing management/exit intent to a broker preview."""
        if not preview_id:
            return
        with self._lock:
            self._management_previews[str(preview_id)] = ManagementPreviewRecord(
                created_at=time.time(), intent=intent, held_quantity=int(held_quantity or 0),
            )

    def execute_management_exit(self, *, adapter: Any, preview_id: str, intent: OrderIntent,
                                held_quantity: int, confirmed: bool,
                                parent_id: Optional[str] = None) -> BrokerResult:
        """Canonical boundary for closing orders / risk-reducing position management.

        Management exits intentionally do not inherit new-entry time/cooldown rules,
        but they still require a live bound preview, exact intent immutability,
        configured human confirmation, quantity validation, duplicate protection, and
        a final risk-reduction check immediately before broker I/O.
        """
        limits = guard.RiskLimits.from_env()
        if limits.require_confirmation and not confirmed:
            return BrokerResult(ok=False, mode=_mode(adapter), errors=["Explicit human confirmation is required."])
        if not preview_id:
            return BrokerResult(ok=False, mode=_mode(adapter), errors=["Missing preview_id; management order must be previewed before placement."])
        if str(getattr(intent, "action", "")).upper() not in {"SELL_CLOSE", "BUY_CLOSE"}:
            return BrokerResult(ok=False, mode=_mode(adapter), errors=["Management boundary only accepts closing intents."])
        now_epoch = time.time()
        with self._lock:
            rec = self._management_previews.get(str(preview_id))
            if rec is None:
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Unknown management preview_id; create a fresh broker preview."])
            if rec.consumed:
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Management preview already consumed; duplicate submission blocked."])
            if now_epoch - rec.created_at > _preview_ttl():
                self._management_previews.pop(str(preview_id), None)
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Management preview expired; create a fresh broker preview."])
            if rec.intent.to_dict() != intent.to_dict():
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Management intent changed after preview; create a fresh broker preview."])
            if int(rec.held_quantity) != int(held_quantity or 0):
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Held quantity changed after preview; create a fresh broker preview."])

        decision = guard.validate_exit_quantity(int(getattr(intent, "quantity", 0) or 0), int(held_quantity or 0))
        if not decision.allow:
            return BrokerResult(ok=False, mode=_mode(adapter), data={"risk": decision.to_dict()},
                                errors=decision.reasons, warnings=decision.warnings)
        with self._lock:
            rec = self._management_previews.get(str(preview_id))
            if rec is None or rec.consumed:
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Management preview is no longer executable."])
            rec.consumed = True
        # Journal the exit when possible. A ledger problem must never stop an exit.
        safety = self._safety() if self._safety else None
        journaled = False
        if safety is not None and intent.client_order_id:
            try:
                key = osi_mod.canonical(intent.osi_key)
                safety.store.begin_order(
                    client_order_id=intent.client_order_id, kind=intent.tag or "EXIT", quantity=intent.quantity,
                    legs=[{"osi": key, "action": intent.action, "quantity": intent.quantity}], osi=key,
                    side=intent.side, action=intent.action, price_type=intent.order_type,
                    limit_price=intent.limit_price, stop_price=intent.stop_price, parent_id=parent_id)
                journaled = True
            except Exception as exc:
                print(f"exit not journaled: {type(exc).__name__}: {exc}", flush=True)
        try:
            result = adapter.place_order(preview_id, intent)
        except Exception as exc:
            result = BrokerResult(ok=False, mode=_mode(adapter), outcome="UNKNOWN",
                                  errors=[f"{type(exc).__name__} while sending"])
        if journaled:
            try:
                _record_result(safety.store, intent.client_order_id, result)
            except Exception as exc:
                print(f"exit result not journaled: {type(exc).__name__}: {exc}", flush=True)
        if not result.ok:
            with self._lock:
                self._management_previews.pop(str(preview_id), None)
        return result

    def register_change_preview(self, preview_id: str, *, order_id: str, change_intent: ChangeIntent,
                                risk_context: Dict[str, Any]) -> None:
        if not preview_id:
            return
        with self._lock:
            self._change_previews[str(preview_id)] = ChangePreviewRecord(
                created_at=time.time(), order_id=str(order_id or ""), change_intent=change_intent,
                risk_context=dict(risk_context or {}),
            )

    def execute_change(self, *, adapter: Any, preview_id: str, order_id: str,
                       change_intent: ChangeIntent, risk_context: Dict[str, Any]) -> BrokerResult:
        if not preview_id or not order_id:
            return BrokerResult(ok=False, mode=_mode(adapter), errors=["order_id and preview_id are required for order changes."])
        with self._lock:
            rec = self._change_previews.get(str(preview_id))
            if rec is None:
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Unknown change preview_id; preview the change again."])
            if rec.consumed:
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Change preview already consumed; duplicate mutation blocked."])
            if time.time() - rec.created_at > _preview_ttl():
                self._change_previews.pop(str(preview_id), None)
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Change preview expired; preview the change again."])
            if rec.order_id != str(order_id) or rec.change_intent.to_dict() != change_intent.to_dict():
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Change intent differs from preview; preview the change again."])

        decision = guard.validate_line_drag(**risk_context)
        if not decision.allow:
            return BrokerResult(ok=False, mode=_mode(adapter), data={"risk": decision.to_dict()}, errors=decision.reasons)
        with self._lock:
            rec = self._change_previews.get(str(preview_id))
            if rec is None or rec.consumed:
                return BrokerResult(ok=False, mode=_mode(adapter), errors=["Change preview is no longer executable."])
            rec.consumed = True
        result = adapter.place_change_order(order_id, preview_id, change_intent)
        if not result.ok:
            with self._lock:
                self._change_previews.pop(str(preview_id), None)
        return result

    def execute_cancel(self, *, adapter: Any, order_id: str) -> BrokerResult:
        if not order_id:
            return BrokerResult(ok=False, mode=_mode(adapter), errors=["order_id required"])
        return adapter.cancel_order(order_id)

    def execute_single_leg(self, *, adapter: Any, preview_id: str, intent: OrderIntent,
                           contract: Dict[str, Any], quantity: int, entry_premium: float,
                           stop_premium: float, session_state: str,
                           last_order_epoch: Optional[float],
                        governance: Optional[Dict[str, Any]] = None) -> BrokerResult:
        if not preview_id:
            return BrokerResult(ok=False, mode=getattr(adapter, "mode", "sandbox"),
                                errors=["Missing preview_id; order must be previewed before placement."])
        now_epoch = time.time()
        with self._lock:
            rec = self._previews.get(str(preview_id))
            if rec is None:
                return BrokerResult(ok=False, mode=getattr(adapter, "mode", "sandbox"),
                                    errors=["Unknown preview_id; create a fresh preview before placement."])
            if rec.consumed:
                return BrokerResult(ok=False, mode=getattr(adapter, "mode", "sandbox"),
                                    errors=["Preview already consumed; duplicate order submission blocked."])
            if now_epoch - rec.created_at > _preview_ttl():
                self._previews.pop(str(preview_id), None)
                return BrokerResult(ok=False, mode=getattr(adapter, "mode", "sandbox"),
                                    errors=["Preview expired; create a fresh preview before placement."])
            approved = rec.intent
            same_prices = (abs(float(entry_premium or 0) - rec.entry_premium) < 1e-6
                           and abs(float(stop_premium or 0) - rec.stop_premium) < 1e-6)
            contract_key = str(contract.get("osi_key") or "")
            if (_single_identity(approved) != _single_identity(intent) or int(quantity or 0) != rec.quantity
                    or not same_prices or (contract_key and (osi_mod.canonical(contract_key) or contract_key)
                                           != (osi_mod.canonical(approved.osi_key) or approved.osi_key))):
                return BrokerResult(ok=False, mode=getattr(adapter, "mode", "sandbox"),
                                    errors=["Order changed after preview; create a fresh preview before placement."])

        # Re-run the full risk guard at the last irreversible boundary using the
        # current placement payload. Never trust preview-time approval alone.
        decision = guard.validate_entry(
            contract=contract,
            quantity=quantity,
            entry_premium=entry_premium,
            stop_premium=stop_premium,
            session_state=session_state,
            last_order_epoch=last_order_epoch,
            now_epoch=now_epoch,
            live_trading_enabled=_real_money(adapter),
        )
        if not decision.allow:
            return BrokerResult(ok=False, mode=getattr(adapter, "mode", "sandbox"),
                                data={"risk": decision.to_dict()}, errors=decision.reasons,
                                warnings=decision.warnings)

        # APEX 66.4.0 — canonical decision governs OPENING new risk. This is the
        # risk-opening executor, so the reasoning layer's NO_TRADE is authoritative
        # here. Risk-reducing / protective executors never reach this gate.
        if _governance_enabled():
            g = self._governed(rec, governance, getattr(intent, "side", None), now_epoch)
            if not g.allow:
                self._previews.pop(str(preview_id), None)
                return _governance_rejection(adapter, g)

        with self._lock:
            rec = self._previews.get(str(preview_id))
            if rec is None or rec.consumed:
                return BrokerResult(ok=False, mode=getattr(adapter, "mode", "sandbox"),
                                    errors=["Preview is no longer executable."])
            # Reserve before broker I/O so concurrent duplicate requests cannot pass.
            rec.consumed = True
        # Send exactly what was previewed, never the copy that came with this request.
        result = self._open_risk(
            adapter=adapter, kind="ENTRY", intent=approved, stop_plan=rec.stop_premium,
            risk=rec.entry_premium * 100.0 * rec.quantity,
            legs=[{"osi": osi_mod.canonical(approved.osi_key), "action": approved.action,
                   "quantity": approved.quantity}],
            send=lambda: adapter.place_order(preview_id, approved))
        if not result.ok:
            # Broker rejection is safe to retry only through a new broker preview.
            with self._lock:
                self._previews.pop(str(preview_id), None)
        return result


def _order_safety() -> Any:
    from engine.execution.order_manager import manager
    return manager()


_BOUNDARY = CanonicalExecutionBoundary(safety=_order_safety)


def get_execution_boundary() -> CanonicalExecutionBoundary:
    return _BOUNDARY
