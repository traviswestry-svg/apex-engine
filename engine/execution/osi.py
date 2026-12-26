"""Option contract identity: one parser for every OSI/OCC spelling APEX meets.

Polygon sends ``O:SPXW260706C07485000``, chains use ``SPXW  260706C07485000`` and
E*TRADE uses ``SPXW--260706C07485000``. Comparing those as raw text made a held
contract look like no position at all.
"""
from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass
from typing import Any, List, Mapping, Optional

_OSI = re.compile(r"^(?:O:)?([A-Z]{1,6})[\s\-_]*(\d{6})([CP])(\d{8})$")


@dataclass(frozen=True)
class Contract:
    root: str
    expiration: str      # YYYY-MM-DD
    side: str            # CALL | PUT
    strike: float

    @property
    def osi(self) -> str:
        """E*TRADE spelling: root dash-padded to six characters."""
        ymd = self.expiration[2:].replace("-", "")
        return f"{self.root.ljust(6, '-')}{ymd}{self.side[0]}{round(self.strike * 1000):08d}"

    @property
    def label(self) -> str:
        return f"{self.root} {self.expiration} {self.strike:g} {self.side}"


def parse(value: Any) -> Optional[Contract]:
    match = _OSI.match(str(value or "").strip().upper())
    if not match:
        return None
    root, ymd, side, strike = match.groups()
    try:
        expiration = dt.date(2000 + int(ymd[:2]), int(ymd[2:4]), int(ymd[4:])).isoformat()
    except ValueError:
        return None
    return Contract(root, expiration, "CALL" if side == "C" else "PUT", int(strike) / 1000.0)


def canonical(value: Any) -> str:
    """Comparable key, or ``""`` when the text is not a full contract key."""
    contract = parse(value)
    return contract.osi if contract else ""


def mismatches(row: Mapping[str, Any]) -> List[str]:
    """Reasons why a contract's typed fields disagree with its own key."""
    raw = row.get("osi_key") or row.get("osiKey")
    if not raw:
        return []
    contract = parse(raw)
    if contract is None:
        return [f"Contract key {raw!s:.40} is not a full option symbol."]
    out: List[str] = []
    side = str(row.get("side") or "").upper()
    if side and side != contract.side:
        out.append(f"Side {side} does not match contract {contract.label}.")
    expiration = str(row.get("expiration") or "")[:10]
    if expiration and expiration != contract.expiration:
        out.append(f"Expiration {expiration} does not match contract {contract.label}.")
    strike = row.get("strike")
    if strike not in (None, ""):
        try:
            if abs(float(strike) - contract.strike) > 0.001:
                out.append(f"Strike {strike} does not match contract {contract.label}.")
        except (TypeError, ValueError):
            out.append("Strike is not a number.")
    return out


def tick(price: float) -> float:
    """SPX option price increment: $0.05 under $3, $0.10 from $3 up."""
    return 0.05 if price < 3.0 - 1e-9 else 0.10


def round_down(price: float) -> float:
    step = tick(price)
    return round(math.floor(price / step + 1e-6) * step, 2)


def round_up(price: float) -> float:
    step = tick(price)
    return round(math.ceil(price / step - 1e-6) * step, 2)
