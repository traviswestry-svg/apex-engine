"""Prepare a read-only, exact-contract SPXW paper order review."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo

from engine.execution.paper_order_preflight import inspect


CAP = Decimal("1000")  # one trade may not cost more than the daily loss limit
BASE_ENTRY_FEE = Decimal("0.65")
ET = ZoneInfo("America/New_York")
OSI = re.compile(r"SPXW(\d{6})([CP])(\d{8})")


def _decimal(value):
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def preview(candidate, *, clock=None, decision_reader=None):
    moment = clock or datetime.now(timezone.utc)
    result = inspect(candidate, clock=moment, decision_reader=decision_reader)
    blockers = set(result["blockers"])
    contract = candidate.get("contract")
    contract = contract if isinstance(contract, dict) else {}
    raw_symbol = contract.get("osi_key") or contract.get("option_symbol")
    symbol = str(raw_symbol or "").upper().removeprefix("O:").replace(" ", "")
    match = OSI.fullmatch(symbol)
    day = moment.astimezone(ET).date()
    expected_right = {"CALL": "C", "PUT": "P"}.get(contract.get("side"))
    if (not match or match[1] != day.strftime("%y%m%d")
            or contract.get("expiry") != day.isoformat()
            or match[2] != expected_right
            or Decimal(match[3]) / 1000 != _decimal(contract.get("strike"))):
        blockers.add("EXACT_SAME_DAY_SPXW_IDENTITY_REQUIRED")
    if type(candidate.get("quantity")) is not int or candidate["quantity"] != 1:
        blockers.add("SUPERVISED_QUANTITY_MUST_BE_ONE")
    price = _decimal(candidate.get("entry_limit"))
    fee = _decimal(candidate.get("estimated_entry_fees"))
    if fee is None or fee < BASE_ENTRY_FEE:
        blockers.add("ENTRY_FEE_ESTIMATE_REQUIRED")
    if price is None or not Decimal("0") < price <= CAP:
        blockers.add("VALID_ENTRY_LIMIT_REQUIRED")
    debit = None
    if price is not None and 0 < price <= CAP and fee is not None and BASE_ENTRY_FEE <= fee <= CAP:
        debit = price * 100 + fee
        if debit > CAP:
            blockers.add("ENTRY_DEBIT_EXCEEDS_1000")
    elif fee is not None and fee > CAP:
        blockers.add("ENTRY_DEBIT_EXCEEDS_1000")

    return {
        **result,
        "mode": "SUPERVISED_PAPER_REVIEW_ONLY",
        "blockers": sorted(blockers),
        "entry_review": {
            "contract_symbol": symbol if match else None,
            "decision_id": candidate.get("decision_id"),
            "action": "BUY_TO_OPEN",
            "quantity": 1,
            "order_type": "LIMIT",
            "entry_limit": str(price) if price is not None else None,
            "estimated_entry_fees": str(fee) if fee is not None else None,
            "estimated_entry_debit": str(debit) if debit is not None else None,
            "maximum_entry_debit": str(CAP),
            "maximum_hold_seconds_from_confirmed_fill": 300,
        },
        "operator_approval_recorded": False,
        "may_send_order": False,
        "warning": "Review only. Broker reconciliation and paper dispatch authorization are unavailable.",
    }
