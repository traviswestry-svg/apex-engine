"""Owns every live order from the moment it is sent until the position is flat.

Rules this module enforces:

* An order is written to disk before it is sent. If the reply is lost the row is
  UNKNOWN, and nothing new opens until E*TRADE's own order list settles it.
* Filled contracts get a resting stop at E*TRADE. If the stop is refused, the
  position is sold at once. If the user cancels the stop at E*TRADE, they are
  alerted and a closing order is prepared for them to confirm.
* An entry that has not filled within TRADE_ENTRY_TTL_SEC is cancelled.
* No APEX position outlives its time limit (TRADE_MAX_HOLD_SEC, TRADE_FLAT_BY_ET).
* Closing risk is never blocked by the kill switch, loss limit or trade count.
* "Flat" is only reported when E*TRADE shows zero contracts.

All broker mutations go through ``canonical_execution``; this module only decides.
"""
from __future__ import annotations

import datetime as dt
import os
import threading
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from engine.canonical_market_calendar import rth_open
from engine.execution import osi as osi_mod
from engine.execution import trade_risk_guard as guard
from engine.execution.broker_interface import BrokerResult, OrderIntent
from engine.execution.safety_state import (
    EASTERN, LIVE, NEVER_OPENED, UNRESOLVED, SafetyStore, kill_switch, new_client_order_id,
    set_kill_switch, ledger as default_store, paper_trading_enabled, store as real_store, today_et,
)
from engine.execution.trade_audit import audit

INDEX_ROOTS = {"SPX", "SPXW"}
CLEAN_READS_FOR_NOT_FOUND = 3      # order-list reads without the order ...
NOT_FOUND_MIN_AGE = 60.0           # ... and this many seconds, before "never arrived"
FILL_SETTLE_SECONDS = 15.0         # positions may trail fills by this long
FILL_LAG_LIMIT = 120.0             # still disagreeing after this: trust positions
EXIT_WORKING_SECONDS = 45.0        # an unfilled exit is cancelled and the stop restored
FLATTEN_REPRICE_SECONDS = 6.0
STOP_SEND_ATTEMPTS = 3
CANCEL_POLLS = 8

_OPENING = {"BUY_OPEN", "SELL_OPEN"}


def _max_trades_per_day() -> int:
    try:
        return max(0, int(float(os.getenv("TRADE_MAX_TRADES_PER_DAY", "3"))))
    except ValueError:
        return 0  # unreadable limit: allow nothing


def _max_hold_seconds() -> float:
    try:
        value = float(os.getenv("TRADE_MAX_HOLD_SEC", "300"))
    except ValueError:
        value = 0.0
    return value if value > 0 else 300.0


def _entry_ttl_seconds() -> float:
    """How long an unfilled entry may wait. Unreadable or zero falls back to 2 minutes."""
    try:
        value = float(os.getenv("TRADE_ENTRY_TTL_SEC", "120"))
    except ValueError:
        value = 0.0
    return value if 0 < value < float("inf") else 120.0


def _flat_by_minutes() -> int:
    """Minutes after midnight ET; an unreadable setting falls back to 11:55."""
    try:
        hour, minute = os.getenv("TRADE_FLAT_BY_ET", "11:55").split(":")
        if 0 <= int(hour) < 24 and 0 <= int(minute) < 60:
            return int(hour) * 60 + int(minute)
    except ValueError:
        pass
    return 11 * 60 + 55


class Book:
    """One reading of E*TRADE's orders and positions."""

    def __init__(self, orders: List[Dict[str, Any]], positions: Optional[List[Dict[str, Any]]], now: float) -> None:
        self.orders, self.now = orders, now
        self.positions_ok = positions is not None
        self.positions: Dict[str, int] = {}
        for row in positions or []:
            key = osi_mod.canonical(row.get("osi_key"))
            if key:
                self.positions[key] = self.positions.get(key, 0) + int(float(row.get("quantity") or 0))

    def _legs(self, key: str) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
        return [(o, leg) for o in self.orders for leg in o["legs"] if leg["osi"] == key]

    def net(self, key: str) -> int:
        """Contracts opened minus closed by the listed orders. Negative means short."""
        sign = {"BUY_OPEN": 1, "SELL_CLOSE": -1, "SELL_OPEN": -1, "BUY_CLOSE": 1}
        return sum(sign.get(leg["action"], 0) * leg["filled"] for _, leg in self._legs(key))

    def _last_fill_age(self, key: str) -> float:
        times = [o["executed_epoch"] or o["placed_epoch"] or self.now for o, leg in self._legs(key) if leg["filled"]]
        return self.now - max(times) if times else float("inf")

    def held(self, key: str) -> Tuple[int, bool]:
        """(signed contracts to act on, whether E*TRADE's two answers still disagree)."""
        position, net, age = self.positions.get(key, 0), self.net(key), self._last_fill_age(key)
        opened = any(leg["filled"] and leg["action"] in _OPENING for _, leg in self._legs(key))
        if not self.positions_ok:
            return (net if opened else 0), True
        if opened and age < FILL_SETTLE_SECONDS:
            return net, position != net
        if opened and age < FILL_LAG_LIMIT and (position == 0) != (net == 0):
            return net, True
        return position, False

    def working_on(self, key: str) -> List[Dict[str, Any]]:
        return [o for o in self.orders if o["status"] == "WORKING" and any(leg["osi"] == key for leg in o["legs"])]

    def day_result(self, day: str) -> Tuple[float, int, List[str]]:
        """(realized P&L in dollars, opening trades, contracts whose cost is unknown)."""
        realized, trades, unknown = 0.0, 0, []
        lots: Dict[Tuple[str, bool], List[List[float]]] = {}
        filled = [o for o in self.orders if self._index_order(o)]
        filled.sort(key=lambda o: o["executed_epoch"] or o["placed_epoch"] or 0)
        for order in filled:
            when = order["executed_epoch"] or order["placed_epoch"]
            today = when is None or today_et(when) == day
            opening = any(leg["action"] in _OPENING for leg in order["legs"])
            if opening and today and (order["status"] == "WORKING" or any(leg["filled"] for leg in order["legs"])):
                trades += 1
            # Closing legs of a multi-leg order never depend on its opening legs.
            for leg in order["legs"]:
                if not leg["filled"]:
                    continue
                price, count = leg["avg_price"], leg["filled"]
                if today:
                    realized -= leg["costs"]
                long_side = leg["action"] in {"BUY_OPEN", "SELL_CLOSE"}
                book = lots.setdefault((leg["osi"], long_side), [])
                if price is None or not leg["osi"]:
                    unknown.append(leg["osi"] or leg["symbol"])
                elif leg["action"] in _OPENING:
                    book.append([count, price])
                else:
                    while count and book:
                        used = min(count, book[0][0])
                        gain = (price - book[0][1]) * (1 if long_side else -1) * used * 100
                        realized += gain if today else 0.0
                        count -= used
                        book[0][0] -= used
                        if not book[0][0]:
                            book.pop(0)
                    if count and today:
                        unknown.append(leg["osi"])
        return round(realized, 2), trades, sorted(set(unknown))

    @staticmethod
    def _index_order(order: Mapping[str, Any]) -> bool:
        return any((osi_mod.parse(leg["osi"]) or osi_mod.Contract("", "", "", 0)).root in INDEX_ROOTS
                   or leg["symbol"] in INDEX_ROOTS for leg in order["legs"])


class OrderManager:
    def __init__(self, *, adapter: Callable[[], Any], boundary: Callable[[], Any],
                 quote: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
                 alert: Optional[Callable[[str], Any]] = None,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep) -> None:
        self._adapter, self._boundary, self._quote, self._alert = adapter, boundary, quote, alert
        self._clock, self._sleep = clock, sleep
        self._read_failures = 0

    @property
    def store(self) -> SafetyStore:
        return default_store()

    # ── alerts ────────────────────────────────────────────────────────────
    def _tell(self, key: str, text: str, *, real: bool = False) -> None:
        """Alert once per key. A failed send is repeated on the next pass."""
        try:
            if self.store.get("alert:" + key):
                return
            if not real and getattr(self._adapter(), "simulated", False) is True:
                text = "PAPER " + text.replace("Power E*TRADE", "Trade Command").replace("E*TRADE", "the paper broker")
            audit("ORDER_ALERT", {"key": key, "text": text})
            print(f"ORDER ALERT: {text}", flush=True)
            if self._alert is None or self._alert(text) is not False:
                self.store.put("alert:" + key, True)
        except Exception as exc:
            print(f"order alert failed: {type(exc).__name__}: {exc}", flush=True)

    # ── reading the broker ────────────────────────────────────────────────
    def _read(self, adapter: Any, *, positions: bool = True) -> Tuple[Optional[Book], str]:
        days = [r["trade_date"] for r in self.store.live_orders() + self._open_trades()]
        first = min([*days, today_et(self._clock())])
        listing = adapter.list_orders(dt.date.fromisoformat(first), dt.date.fromisoformat(today_et(self._clock())))
        if not listing.ok:
            return None, "; ".join(listing.errors) or "E*TRADE order list unavailable"
        held = adapter.get_positions(adapter.account_id_key) if positions else None
        rows = (held.data or {}).get("positions") if held is not None and held.ok else None
        return Book(listing.data["orders"], rows, self._clock()), ""

    @staticmethod
    def _same_order(row: Mapping[str, Any], order: Mapping[str, Any]) -> bool:
        mine = sorted((leg["osi"], leg["action"], int(leg["quantity"])) for leg in row["legs"])
        theirs = sorted((leg["osi"], leg["action"], leg["quantity"]) for leg in order["legs"])
        if mine != theirs:
            return False
        for name in ("limit_price", "stop_price"):
            if row[name] is not None and (order[name] is None or abs(order[name] - row[name]) > 0.001):
                return False
        placed = order["placed_epoch"]
        return placed is None or row["created_epoch"] - 10 <= placed <= row["created_epoch"] + 180

    def _apply(self, book: Book) -> None:
        """Bring the ledger in line with what E*TRADE lists."""
        by_id = {o["order_id"]: o for o in book.orders if o["order_id"]}
        for row in self.store.live_orders():
            if row["status"] in UNRESOLVED:
                self._resolve(row, book)
            elif row["order_id"] in by_id:
                self._copy_status(row, by_id[row["order_id"]])
        # An order judged "never arrived" is still watched for the rest of the day.
        for row in self.store.orders("status='NOT_FOUND' AND trade_date=?", (today_et(self._clock()),)):
            self._resolve(row, book)

    def _resolve(self, row: Dict[str, Any], book: Book) -> None:
        claimed = {r["order_id"] for r in self.store.orders("order_id IS NOT NULL")}
        found = [o for o in book.orders if o["order_id"] and o["order_id"] not in claimed and self._same_order(row, o)]
        cid = row["client_order_id"]
        if len(found) == 1:
            self.store.update_order(cid, order_id=found[0]["order_id"], status="WORKING",
                                    note="Found at E*TRADE after an unanswered request.")
            audit("ORDER_RESOLVED", {"client_order_id": cid, "order_id": found[0]["order_id"]})
            self._copy_status({**row, "order_id": found[0]["order_id"]}, found[0])
            return
        if row["status"] == "NOT_FOUND":
            return
        if len(found) > 1:
            self.store.update_order(cid, status="UNKNOWN", clean_reads=0,
                                    note="Several E*TRADE orders match: " + ", ".join(o["order_id"] for o in found))
            self._tell(f"ambiguous:{cid}", "APEX cannot tell which E*TRADE order is its own. New entries stay "
                                           "blocked until you settle it on the Trade Command page.")
            return
        reads = row["clean_reads"] + 1
        gone = reads >= CLEAN_READS_FOR_NOT_FOUND and self._clock() - row["created_epoch"] >= NOT_FOUND_MIN_AGE
        self.store.update_order(cid, status="NOT_FOUND" if gone else "UNKNOWN", clean_reads=reads,
                                note="Not in E*TRADE's order list." if gone else "Waiting for E*TRADE to confirm.")

    def _copy_status(self, row: Mapping[str, Any], order: Mapping[str, Any]) -> None:
        legs = order["legs"]
        if row["osi"]:
            legs = [leg for leg in legs if leg["osi"] == row["osi"]] or legs
        # Any filled leg is a position, even when the other legs have not filled.
        filled = max((leg["filled"] for leg in legs), default=0)
        price = legs[0]["avg_price"] if len(legs) == 1 else None
        by_leg = {(leg["osi"], leg["action"]): leg["filled"] for leg in order["legs"]}
        mine = [{**leg, "filled": by_leg.get((leg["osi"], leg["action"]), 0)} for leg in row["legs"]]
        if (order["status"], filled, price, mine) != (row["status"], row["filled_qty"], row["avg_price"], row["legs"]):
            first_fill = {}
            if filled and not row["filled_epoch"]:
                now = self._clock()
                first_fill["filled_epoch"] = min(now, max(row["created_epoch"], order["executed_epoch"] or now))
            self.store.update_order(row["client_order_id"], status=order["status"], filled_qty=filled,
                                    avg_price=price, legs=mine, **first_fill)
            audit("ORDER_STATUS", {"client_order_id": row["client_order_id"], "order_id": row["order_id"],
                                   "status": order["status"], "filled": filled})

    # ── gate for opening risk ─────────────────────────────────────────────
    def entry_blockers(self, adapter: Any, risk: float = 0.0) -> List[str]:
        """Reasons not to open a trade that can lose ``risk`` dollars. Empty means allowed.

        Runs immediately before the broker call. Whatever cannot be verified blocks.
        """
        out: List[str] = []
        try:
            if self.store.unresolved():
                out.append("The result of an earlier order is unknown; waiting for E*TRADE to confirm it.")
            trades = self.store.open_entries()
            if any(r["filled_qty"] and r["protection"] not in ("STOP_WORKING", "EXIT_WORKING") for r in trades):
                out.append("An open position has no stop at E*TRADE. Close it or set its stop first.")
            if self._open_trades():
                out.append("APEX already has an open position or a working entry; only one at a time.")
            if (self.store.get("flatten") or {}).get("active"):
                out.append("Flatten is in progress.")
            if not out:
                out.extend(self._limit_blockers(adapter, risk))
        except Exception as exc:
            out.append(f"Safety state could not be checked ({type(exc).__name__}); refusing to open risk.")
        # Read last, so a switch thrown while E*TRADE was answering still counts.
        switch = kill_switch()
        if switch.get("active"):
            out.append(f"Kill switch is on ({switch.get('reason') or 'MANUAL'}).")
        return out

    def _open_trades(self) -> List[Dict[str, Any]]:
        return self.store.open_entries() + self.store.open_strategies()

    def _limit_blockers(self, adapter: Any, risk: float) -> List[str]:
        day = today_et(self._clock())
        book, problem = self._read(adapter)
        if book is None:
            return [f"Today's E*TRADE orders could not be read ({problem}); limits cannot be verified."]
        self._apply(book)
        realized, broker_trades, unknown = book.day_result(day)
        listed = {o["order_id"] for o in book.orders}
        trades = broker_trades + sum(1 for r in self.store.entries_on(day) if r["order_id"] not in listed)
        limit = guard.RiskLimits.from_env().max_daily_loss
        out = []
        if unknown:
            out.append(f"Today's result cannot be verified: no opening price for {', '.join(unknown)}.")
        if realized <= -abs(limit):
            out.append(f"Daily loss limit reached: ${realized:,.2f} today, limit ${abs(limit):,.0f}.")
        else:
            # Profits do not enlarge the allowance; losses shrink it.
            left = abs(limit) + min(0.0, realized)
            if risk > left + 0.005:
                out.append(f"This trade can lose ${risk:,.0f}, but only ${left:,.0f} is left of today's "
                           f"${abs(limit):,.0f} loss limit.")
        # The one-position rule includes same-day SPXW trades placed by hand.
        if not book.positions_ok:
            out.append("E*TRADE positions could not be read; open positions cannot be verified.")
        for key in sorted({leg["osi"] for o in book.orders for leg in o["legs"]} | set(book.positions)):
            contract = osi_mod.parse(key)
            if not contract or contract.root not in INDEX_ROOTS or contract.expiration != day:
                continue
            if book.positions.get(key) or book.held(key)[0]:
                out.append(f"A position is already open: {contract.label}. Only one at a time.")
            elif any(leg["osi"] == key and leg["action"] in _OPENING
                     for o in book.working_on(key) for leg in o["legs"]):
                out.append(f"An entry order is already working: {contract.label}. Only one at a time.")
        if trades >= _max_trades_per_day():
            out.append(f"Daily trade limit reached: {trades} of {_max_trades_per_day()}.")
        return out

    # ── closing orders ────────────────────────────────────────────────────
    def _send_close(self, *, kind: str, parent_id: Optional[str], key: str, action: str, quantity: int, held: int,
                    limit: Optional[float] = None, stop: Optional[float] = None) -> Dict[str, Any]:
        """Preview and place one risk-reducing order. Returns its ledger row."""
        contract = osi_mod.parse(key)
        price_type = "STOP" if stop is not None else "LIMIT" if limit is not None else "MARKET"
        intent = OrderIntent(symbol="SPX", osi_key=key, side=contract.side if contract else "", action=action,
                             quantity=quantity, order_type=price_type, limit_price=limit, stop_price=stop,
                             tag=kind, client_order_id=new_client_order_id())
        adapter = self._adapter()
        preview = adapter.preview_order(intent)
        preview_id = str((preview.data or {}).get("preview_id") or "")
        if not preview.ok or not preview_id:
            # A preview never creates an order, so an unanswered one is just "not sent".
            status = "REJECTED" if preview.outcome == "REJECTED" else "NOT_SENT"
            note = "; ".join(preview.errors) or "E*TRADE returned no preview."
            self.store.begin_order(client_order_id=intent.client_order_id, kind=kind, quantity=quantity, osi=key,
                                   side=intent.side, action=action, price_type=price_type, limit_price=limit,
                                   stop_price=stop, parent_id=parent_id, status=status, note=note,
                                   legs=[{"osi": key, "action": action, "quantity": quantity}])
        else:
            boundary = self._boundary()
            boundary.register_management_preview(preview_id, intent=intent, held_quantity=held)
            boundary.execute_management_exit(adapter=adapter, preview_id=preview_id, intent=intent,
                                             held_quantity=held, confirmed=True, parent_id=parent_id)
        row = self.store.order(intent.client_order_id) or {"status": "UNKNOWN", "note": "Ledger row missing."}
        audit("CLOSING_ORDER", {"kind": kind, "contract": key, "action": action, "quantity": quantity,
                                "limit": limit, "stop": stop, "status": row["status"], "note": row["note"]})
        return row

    def _request_cancel(self, row: Mapping[str, Any], *, ours: bool = True) -> None:
        if ours:
            self.store.update_order(row["client_order_id"], cancel_requested=1)
        self._boundary().execute_cancel(adapter=self._adapter(), order_id=row["order_id"])

    def _cancel_and_confirm(self, rows: List[Dict[str, Any]]) -> Tuple[bool, Optional[Book]]:
        """Cancel, then wait until E*TRADE lists every one of them as finished."""
        book: Optional[Book] = None
        if any(r["status"] in UNRESOLVED for r in rows):
            return False, None
        for row in rows:
            self._request_cancel(row)
        ids = [r["client_order_id"] for r in rows]
        for attempt in range(CANCEL_POLLS):
            book, _ = self._read(self._adapter())
            if book is not None:
                self._apply(book)
                if all((self.store.order(i) or {}).get("status") not in LIVE for i in ids):
                    return True, book
            if attempt < CANCEL_POLLS - 1:
                self._sleep(0.75)
        return False, book

    def _closing_limit(self, key: str, action: str, extra: float = 0.0) -> Optional[float]:
        """Marketable limit from the live quote; None when there is no usable quote."""
        try:
            quote = self._quote(key) if self._quote else None
        except Exception:
            quote = None
        age = (quote or {}).get("quote_age_seconds")
        if not quote or age is None or float(age) > 60:
            return None
        if action == "SELL_CLOSE":
            bid = float(quote.get("bid") or 0)
            return max(0.05, osi_mod.round_down(bid * (1 - extra))) if quote.get("bid") is not None else None
        ask = float(quote.get("ask") or 0)
        return osi_mod.round_up(ask * (1 + extra)) if ask > 0 else None

    # ── protection ────────────────────────────────────────────────────────
    def _protect(self, entry: Dict[str, Any], book: Book, *, retry: bool = False,
                 report_refusal: bool = False) -> None:
        """Make resting stop + working exit quantity equal the contracts held.

        A refused stop closes the position, unless ``report_refusal`` leaves the
        next step to the caller.
        """
        eid, key = entry["client_order_id"], entry["osi"]
        if self._expired(entry):
            return
        kids = self.store.children(eid)
        mine = entry["filled_qty"] - sum(k["filled_qty"] for k in kids)
        # Positions can trail fills, so use whichever answer shows more contracts.
        held = max(0, min(mine, max(book.net(key), book.positions.get(key, 0))))
        live = [k for k in kids if k["status"] in LIVE]
        stops = [k for k in live if k["kind"] == "STOP"]
        exits = [k for k in live if k["kind"] != "STOP"]
        if held == 0:
            self._finish(entry, kids)
            return
        if any(k["status"] in UNRESOLVED for k in live):
            return  # a lost reply is settled before anything else is sent
        for row in exits:
            if row["kind"] == "EXIT" and self._clock() - row["created_epoch"] > EXIT_WORKING_SECONDS:
                self._request_cancel(row)
        known = {r["order_id"] for r in self.store.orders("order_id IS NOT NULL")}
        outside = sum(leg["quantity"] - leg["filled"] for o in book.working_on(key) if o["order_id"] not in known
                      for leg in o["legs"] if leg["osi"] == key and leg["action"] == "SELL_CLOSE")
        stopped = sum(k["quantity"] - k["filled_qty"] for k in stops)
        covered = stopped + outside + sum(k["quantity"] - k["filled_qty"] for k in exits)
        if covered == held:
            label = "STOP_WORKING" if stopped == held else "EXIT_WORKING"
            if entry["protection"] != label:
                self.store.update_order(eid, protection=label)
                self.store.delete("prepared:" + eid)
            return
        if covered > held:
            for stop in stops:
                self._request_cancel(stop)  # the next pass places the right size
            return
        past = [k for k in kids if k["kind"] == "STOP" and k["status"] not in LIVE]
        last = past[-1] if past else None
        need = held - covered
        if not retry and last is not None:
            if entry["protection"] == "UNPROTECTED":
                return
            if last["status"] == "REJECTED":
                return self._force_exit(entry, book, f"E*TRADE refused the stop: {last['note'] or 'no reason given'}")
            if last["status"] == "CANCELED" and not last["cancel_requested"]:
                return self._unprotected(entry, need, "The stop was cancelled outside APEX")
            if last["status"] == "EXPIRED" and not rth_open(dt.datetime.fromtimestamp(self._clock(), EASTERN)):
                return None
            misses = 0
            for k in reversed(past):
                if k["status"] not in ("NOT_SENT", "NOT_FOUND"):
                    break
                misses += 1
            if misses >= STOP_SEND_ATTEMPTS:
                return self._force_exit(entry, book, f"The stop could not be sent: {last['note']}")
        stop = entry["stop_plan"]
        if not stop or stop <= 0:
            return self._force_exit(entry, book, "The entry had no stop price")
        row = self._send_close(kind="STOP", parent_id=eid, key=key, action="SELL_CLOSE", quantity=need, held=held,
                               stop=osi_mod.round_down(stop))
        if row["status"] == "REJECTED":
            if not report_refusal:
                self._force_exit(entry, book, f"E*TRADE refused the stop: {row['note']}")
        elif row["status"] == "WORKING":
            self.store.update_order(eid, protection="STOP_WORKING" if need == held else "EXIT_WORKING")
            self.store.delete("prepared:" + eid)
        return None

    def _expired(self, trade: Mapping[str, Any]) -> bool:
        contracts = [osi_mod.parse(leg["osi"]) for leg in trade["legs"]]
        if all(c is not None and c.expiration >= today_et(self._clock()) for c in contracts):
            return False
        self._forget(trade, "EXPIRED")
        return True

    def _forget(self, trade: Mapping[str, Any], label: str) -> None:
        tid = trade["client_order_id"]
        self.store.update_order(tid, closed=1, protection=label)
        self.store.delete("prepared:" + tid)
        self.store.delete("forced:" + tid)

    def _finish(self, trade: Mapping[str, Any], kids: List[Dict[str, Any]]) -> None:
        """Nothing is held any more: clear leftover orders, then close the record."""
        live = [k for k in kids if k["status"] in LIVE]
        for row in live:
            if row["order_id"] and row["status"] == "WORKING":
                self._request_cancel(row)
        if trade["status"] in LIVE or live or not trade["filled_qty"]:
            return
        self._forget(trade, "FLAT")
        last = next((k for k in reversed(kids) if k["filled_qty"]), None)
        how = f"{last['kind'].lower()} filled at ${last['avg_price']}" if last else "closed outside APEX"
        self._tell(f"closed:{trade['client_order_id']}", f"APEX: {self._trade_label(trade)} is closed ({how}).")

    def _trade_label(self, trade: Mapping[str, Any]) -> str:
        return " / ".join(self._label(leg["osi"]) for leg in trade["legs"])

    @staticmethod
    def _held_legs(trade: Mapping[str, Any], kids: List[Dict[str, Any]], book: Book) -> Dict[str, int]:
        """Signed contracts of this trade still open, per leg (negative = short)."""
        out: Dict[str, int] = {}
        for leg in trade["legs"]:
            key, sign = leg["osi"], 1 if leg["action"] == "BUY_OPEN" else -1
            mine = leg.get("filled", 0) - sum(k["filled_qty"] for k in kids if k["osi"] == key)
            shown = max(sign * book.net(key), sign * book.positions.get(key, 0))
            out[key] = sign * max(0, min(mine, shown))
        return out

    def _deadline(self, trade: Mapping[str, Any]) -> Tuple[float, str]:
        """(epoch when this position must be closed, why)."""
        hold = _max_hold_seconds()
        by_hold = (trade["filled_epoch"] or trade["created_epoch"]) + hold
        minutes = _flat_by_minutes()
        day = dt.datetime.fromtimestamp(self._clock(), EASTERN).replace(
            hour=minutes // 60, minute=minutes % 60, second=0, microsecond=0)
        if day.timestamp() < by_hold:
            return day.timestamp(), f"The {minutes // 60}:{minutes % 60:02d} ET cutoff was reached"
        return by_hold, f"The {hold / 60:g}-minute limit was reached"

    def _watch_strategy(self, trade: Dict[str, Any], book: Book) -> None:
        """A spread has no stop, but its legs must stay matched."""
        if self._expired(trade):
            return
        tid, kids = trade["client_order_id"], self.store.children(trade["client_order_id"])
        sizes = {abs(q) for q in self._held_legs(trade, kids, book).values()}
        if sizes == {0}:
            self._finish(trade, kids)
        elif len(sizes) == 1:
            if trade["protection"] != "DEFINED_RISK":
                self.store.update_order(tid, protection="DEFINED_RISK")
        elif trade["protection"] == "LEGS_UNEVEN":  # seen twice, so not a half-updated reading
            self._force_exit(trade, book, "The legs of the spread do not match")
        else:
            self.store.update_order(tid, protection="LEGS_UNEVEN")

    def _force_exit(self, trade: Mapping[str, Any], book: Book, reason: str) -> None:
        """Close this trade now and keep at it, on every pass, until nothing is held."""
        tid = trade["client_order_id"]
        if trade["protection"] != "FORCED_EXIT":
            self.store.update_order(tid, protection="FORCED_EXIT")
            self.store.put("forced:" + tid, reason)
            self.store.delete("prepared:" + tid)
            self._tell(f"forced:{tid}", f"APEX: closing {self._trade_label(trade)} now. {reason}.")
        if trade["status"] == "WORKING":
            self._request_cancel(trade)  # no further fills while closing
        kids = self.store.children(tid)
        held = {k: q for k, q in self._held_legs(trade, kids, book).items() if q}
        if not held:
            self._finish(trade, kids)
            return
        if not rth_open(dt.datetime.fromtimestamp(self._clock(), EASTERN)):
            self._tell(f"forced-closed-market:{tid}", f"APEX: the market is closed, so {self._trade_label(trade)} "
                                                      "cannot be closed. Check Power E*TRADE.")
            return
        live = [k for k in kids if k["status"] in LIVE]
        ledger = {r["order_id"]: r for r in self.store.live_orders() if r["order_id"]}
        # Shorts first: selling the long side first would leave them uncovered.
        shorts = {k: q for k, q in held.items() if q < 0}
        for key, quantity in (shorts or held).items():
            action = "BUY_CLOSE" if quantity < 0 else "SELL_CLOSE"
            waiting = any(k["osi"] == key and k["status"] in UNRESOLVED for k in live)
            for order in book.working_on(key):
                if not any(leg["osi"] == key and leg["action"] == action for leg in order["legs"]):
                    continue
                waiting = True
                row = ledger.get(order["order_id"])
                if row and row["kind"] == "EXIT" and self._clock() - row["created_epoch"] < FLATTEN_REPRICE_SECONDS:
                    continue
                if row:
                    self._request_cancel(row)
                else:  # placed by hand; it reserves the contracts, so it has to go
                    self._boundary().execute_cancel(adapter=self._adapter(), order_id=order["order_id"])
            if waiting or any(k["osi"] == key and k["order_id"] not in {o["order_id"] for o in book.orders} for k in live):
                continue
            tries = [k for k in kids if k["kind"] == "EXIT" and k["osi"] == key]
            if tries and tries[-1]["status"] in NEVER_OPENED:
                self._tell(f"forced-refused:{tid}:{key}",
                           f"APEX: E*TRADE refused the closing order for {self._label(key)}: {tries[-1]['note']}. "
                           "APEX keeps trying. CLOSE IT IN POWER E*TRADE NOW.")
                if self._clock() - tries[-1]["created_epoch"] < FLATTEN_REPRICE_SECONDS:
                    continue
            self._send_close(kind="EXIT", parent_id=tid, key=key, action=action, quantity=abs(quantity),
                             held=abs(quantity),
                             limit=self._closing_limit(key, action, extra=min(0.5, 0.05 * (len(tries) + 1))))

    def _unprotected(self, entry: Mapping[str, Any], quantity: int, reason: str) -> None:
        eid, key = entry["client_order_id"], entry["osi"]
        limit = self._closing_limit(key, "SELL_CLOSE")
        self.store.update_order(eid, protection="UNPROTECTED")
        self.store.put("prepared:" + eid, {"osi_key": key, "label": self._label(key), "quantity": quantity,
                                           "indicative_limit": limit, "reason": reason})
        price = f"about ${limit:.2f}" if limit else "the market price"
        self._tell(f"unprotected:{eid}:{len(self.store.children(eid))}",
                   f"APEX: NO STOP on {quantity} x {self._label(key)}. {reason}. A closing order at {price} is ready: "
                   "open Trade Command and confirm it. New entries are blocked.")

    @staticmethod
    def _label(key: str) -> str:
        contract = osi_mod.parse(key)
        return contract.label if contract else key

    # ── background pass ───────────────────────────────────────────────────
    def pending(self) -> bool:
        return bool(self.store.live_orders() or self._open_trades()
                    or (self.store.get("flatten") or {}).get("active"))

    def watching(self) -> bool:
        """An order that seemed never to arrive is looked for until the day ends."""
        return bool(self.store.orders("status='NOT_FOUND' AND trade_date=?", (today_et(self._clock()),)))

    def sync(self) -> Dict[str, Any]:
        """Reconcile, protect, and continue any flatten. Safe to call at any time."""
        with self.store.exclusive():
            adapter = self._adapter()
            if not getattr(adapter, "trading_enabled", False):
                return {"ok": False, "error": "ETRADE_ENABLE_TRADING is not true."}
            book, problem = self._read(adapter)
            if book is None:
                self._read_failures += 1
                if self._read_failures >= 3 and any(t["filled_qty"] for t in self._open_trades()):
                    self._tell(f"read-failure:{today_et(self._clock())}",
                               f"APEX cannot read E*TRADE while a position is open ({problem}). "
                               "Check it in Power E*TRADE.")
                return {"ok": False, "error": problem}
            self._read_failures = 0
            self._apply(book)
            if (self.store.get("flatten") or {}).get("active"):
                return {"ok": True, "flatten": self._flatten_step(book)}
            self._withdraw_stale_entries()
            for trade in self._open_trades():
                if not trade["filled_qty"]:
                    continue
                due, why = self._deadline(trade)
                if trade["protection"] == "FORCED_EXIT":
                    if not self._expired(trade):
                        self._force_exit(trade, book, "")
                elif self._clock() >= due and not self._expired(trade):
                    self._force_exit(trade, book, why)
                elif trade["kind"] == "STRATEGY":
                    self._watch_strategy(trade, book)
                else:
                    self._protect(trade, book)
            return {"ok": True}

    def _withdraw_stale_entries(self) -> None:
        """An unfilled entry must not fill long after its setup, the switch or the entry cutoff."""
        now = dt.datetime.fromtimestamp(self._clock(), EASTERN)
        cutoff = guard.RiskLimits.from_env().no_new_trades_after_et
        late = guard._now_et_minutes(now) >= guard._hhmm_to_min(cutoff) or not rth_open(now)
        stop_all = late or kill_switch().get("active")
        ttl = _entry_ttl_seconds()
        # A cancel request that had no effect is repeated.
        for row in self.store.orders("kind IN ('ENTRY','STRATEGY') AND status='WORKING' AND "
                                     "(cancel_requested=0 OR updated_epoch<?)", (self._clock() - 15,)):
            if stop_all or row["cancel_requested"] or self._clock() - row["created_epoch"] >= ttl:
                self._request_cancel(row)

    # ── user actions ──────────────────────────────────────────────────────
    def close(self, osi_key: str, quantity: Optional[int] = None,
              fallback_limit: Optional[float] = None) -> Dict[str, Any]:
        """Close long contracts now: release the stop, sell at the live bid, restore cover."""
        key = osi_mod.canonical(osi_key)
        if not key:
            return {"ok": False, "error": "A full option contract key is required."}
        with self.store.exclusive():
            adapter = self._adapter()
            if not getattr(adapter, "trading_enabled", False):
                return {"ok": False, "error": "ETRADE_ENABLE_TRADING is not true, so APEX cannot send this. "
                                              "Close it in Power E*TRADE."}
            book, problem = self._read(adapter)
            if book is None:
                return {"ok": False, "error": f"E*TRADE could not be read ({problem}). Close it in Power E*TRADE."}
            self._apply(book)
            spread = next((s for s in self.store.open_strategies()
                           if s["filled_qty"] and key in {leg["osi"] for leg in s["legs"]}), None)
            if spread:  # one leg alone would leave the other uncovered
                self._force_exit(spread, book, "You asked APEX to close it")
                return {"ok": True, "status": "CLOSING", "message": "Closing every leg of this spread."}
            held, _ = book.held(key)
            if held <= 0:
                return {"ok": False, "error": "E*TRADE shows no long position in this contract.", "held": held}
            entry = next((e for e in reversed(self.store.open_entries()) if e["osi"] == key), None)
            resting = [r for r in self.store.live_orders() if r["osi"] == key and r["action"] == "SELL_CLOSE"]
            if resting:
                confirmed, fresh = self._cancel_and_confirm(resting)
                if not confirmed or fresh is None:
                    return {"ok": False, "error": "The resting order could not be confirmed cancelled, so nothing "
                                                  "else was sent. It may still be working. Try again.", "held": held}
                book = fresh
                held, _ = book.held(key)
                if held <= 0:
                    return {"ok": True, "status": "FLAT", "held": 0, "message": "The stop filled first."}
            size = min(held, int(quantity) if quantity else held)
            limit = self._closing_limit(key, "SELL_CLOSE")
            if limit is None and fallback_limit:
                limit = osi_mod.round_down(float(fallback_limit))
            row = self._send_close(kind="EXIT", parent_id=entry["client_order_id"] if entry else None, key=key,
                                   action="SELL_CLOSE", quantity=size, held=held, limit=limit)
            if entry:
                entry = self.store.order(entry["client_order_id"])
                self._protect(entry, book)
            sent = row["status"] == "WORKING"
            return {"ok": sent, "status": row["status"], "quantity": size, "held": held, "limit": limit,
                    "client_order_id": row.get("client_order_id"), "order_id": row.get("order_id"),
                    **({} if sent else {"error": row["note"] or f"Order state {row['status']}"})}

    def move_stop(self, osi_key: str, new_stop: float, *, allow_lower: bool = False) -> Dict[str, Any]:
        """Replace the resting stop. The old price is restored if the new one is refused."""
        key = osi_mod.canonical(osi_key)
        with self.store.exclusive():
            entry = next((e for e in reversed(self.store.open_entries()) if e["osi"] == key and e["filled_qty"]), None)
            if entry is None:
                return {"ok": False, "error": "APEX has no open position in this contract."}
            if entry["protection"] == "FORCED_EXIT":
                return {"ok": False, "error": "APEX is already closing this position."}
            old, new = entry["stop_plan"], osi_mod.round_down(float(new_stop))
            if new <= 0:
                return {"ok": False, "error": "Stop must be above zero."}
            if old and new < old - 1e-9 and not allow_lower:
                return {"ok": False, "error": f"That lowers the stop from ${old:.2f}. Confirm the extra risk first."}
            try:
                bid = ((self._quote(key) if self._quote else None) or {}).get("bid")
            except Exception:
                bid = None
            if bid is not None and new >= float(bid):
                return {"ok": False, "error": f"Stop ${new:.2f} is not below the bid ${float(bid):.2f}. "
                                              "Close the position instead."}
            adapter = self._adapter()
            book, problem = self._read(adapter)
            if book is None:
                return {"ok": False, "error": f"E*TRADE could not be read ({problem}); the stop was not changed."}
            self._apply(book)
            eid = entry["client_order_id"]
            stops = [k for k in self.store.children(eid) if k["kind"] == "STOP" and k["status"] in LIVE]
            if stops:
                confirmed, fresh = self._cancel_and_confirm(stops)
                if not confirmed or fresh is None:
                    return {"ok": False, "error": "The old stop could not be confirmed cancelled; no new stop was sent."}
                book = fresh
            prices = list(dict.fromkeys(p for p in (new, old) if p))
            for price in prices:
                self.store.update_order(eid, stop_plan=price, protection="")
                self._protect(self.store.order(eid), book, retry=True, report_refusal=price != prices[-1])
                now = self.store.order(eid)
                if now["protection"] in ("STOP_WORKING", "EXIT_WORKING"):
                    return {"ok": price == new, "stop": price, "protection": now["protection"],
                            **({} if price == new else {"error": f"New stop refused; ${price:.2f} was restored."})}
                if any(k["status"] in UNRESOLVED for k in self.store.children(eid)):
                    break
            return {"ok": False, "error": "The stop is not confirmed. If E*TRADE refused it, APEX is closing the position.",
                    "protection": self.store.order(eid)["protection"]}

    def cancel(self, order_id: str) -> Dict[str, Any]:
        """Cancel one order at the user's request and report what E*TRADE then shows."""
        with self.store.exclusive():
            rows = self.store.orders("order_id=? AND status='WORKING'", (str(order_id),))
            result = self._boundary().execute_cancel(adapter=self._adapter(), order_id=str(order_id))
            status = "UNKNOWN"
            for attempt in range(CANCEL_POLLS):
                book, _ = self._read(self._adapter())
                if book is not None:
                    self._apply(book)
                    status = next((o["status"] for o in book.orders if o["order_id"] == str(order_id)), "NOT_FOUND")
                    if status != "WORKING":
                        break
                    if not result.ok:
                        break
                self._sleep(0.75)
            if book is not None:
                for row in rows:
                    entry = self.store.order(row["parent_id"]) if row["parent_id"] else self.store.order(row["client_order_id"])
                    if entry and entry["kind"] == "ENTRY" and entry["filled_qty"] and not entry["closed"]:
                        self._protect(entry, book)
            return {"ok": status == "CANCELED", "status": status,
                    **({} if status == "CANCELED" else {"error": "; ".join(result.errors)
                                                        or f"E*TRADE shows this order as {status}."})}

    def settle_unknown(self, client_order_id: str, order_id: str = "", not_placed: bool = False) -> Dict[str, Any]:
        """User's answer for an order APEX could not identify, checked against E*TRADE."""
        with self.store.exclusive():
            row = self.store.order(client_order_id)
            if not row or row["status"] not in UNRESOLVED:
                return {"ok": False, "error": "That order is not waiting for an answer."}
            book, problem = self._read(self._adapter())
            if book is None:
                return {"ok": False, "error": f"E*TRADE could not be read ({problem})."}
            if order_id:
                match = next((o for o in book.orders if o["order_id"] == str(order_id)), None)
                if match is None:
                    return {"ok": False, "error": "E*TRADE does not list that order id."}
                self.store.update_order(client_order_id, order_id=str(order_id), status="WORKING", note="Set by user.")
                self._apply(book)
                return {"ok": True, "status": self.store.order(client_order_id)["status"]}
            claimed = {r["order_id"] for r in self.store.orders("order_id IS NOT NULL")}
            if any(o["order_id"] not in claimed and self._same_order(row, o) for o in book.orders):
                return {"ok": False, "error": "E*TRADE lists an order that matches. Give its order id instead."}
            if not not_placed:
                return {"ok": False, "error": "Give the order id, or confirm that it was not placed."}
            self.store.update_order(client_order_id, status="NOT_FOUND", note="User confirmed it was not placed.")
            return {"ok": True, "status": "NOT_FOUND"}

    # ── flatten ───────────────────────────────────────────────────────────
    def flatten(self, budget_seconds: float = 25.0) -> Dict[str, Any]:
        """Close every SPX/SPXW contract expiring today plus every APEX position.

        Turns the kill switch on. If time runs out the background worker continues.
        """
        switch = set_kill_switch(True, "FLATTEN")
        if not getattr(self._adapter(), "trading_enabled", False):
            return {"status": "NOT_SENT", "flat": False, "kill_switch": switch,
                    "error": "ETRADE_ENABLE_TRADING is not true, so APEX cannot send orders. "
                             "Close positions in Power E*TRADE."}
        self.store.put("flatten", {"active": True, "requested_epoch": self._clock()})
        audit("FLATTEN_REQUEST", {})
        deadline = self._clock() + budget_seconds
        while True:
            result = self.sync()
            state = result.get("flatten") or {"status": "IN_PROGRESS", "flat": False,
                                              "error": result.get("error", "")}
            if state["flat"] or self._clock() >= deadline:
                return {**state, "kill_switch": switch}
            self._sleep(1.0)

    def _flatten_scope(self, book: Book) -> set:
        today = today_et(self._clock())
        keys = {leg["osi"] for t in self._open_trades() for leg in t["legs"]}
        keys |= {leg["osi"] for r in self.store.orders("kind='STRATEGY' AND trade_date=?", (today,)) for leg in r["legs"]}
        for key in [*book.positions, *(leg["osi"] for o in book.orders for leg in o["legs"])]:
            contract = osi_mod.parse(key)
            if contract and contract.root in INDEX_ROOTS and contract.expiration == today:
                keys.add(key)
        return keys - {""}

    def _flatten_step(self, book: Book) -> Dict[str, Any]:
        scope = self._flatten_scope(book)
        held = {key: book.held(key) for key in sorted(scope)}
        remaining = {self._label(k): q for k, (q, _) in held.items() if q}
        state: Dict[str, Any] = {"status": "IN_PROGRESS", "flat": False, "remaining": remaining}
        if not book.positions_ok:
            return {**state, "error": "E*TRADE positions could not be read."}
        rows = {r["order_id"]: r for r in self.store.live_orders() if r["order_id"]}
        waiting = False
        for order in book.orders:
            if order["status"] != "WORKING" or not any(leg["osi"] in scope for leg in order["legs"]):
                continue
            waiting = True
            row = rows.get(order["order_id"])
            fresh = row and row["kind"] == "FLATTEN" and self._clock() - row["created_epoch"] < FLATTEN_REPRICE_SECONDS
            if not fresh:
                if row:
                    self._request_cancel(row)
                else:
                    self._boundary().execute_cancel(adapter=self._adapter(), order_id=order["order_id"])
        if waiting:
            return {**state, "detail": "Waiting for working orders to fill or cancel."}
        # A contract with an unanswered order waits; the others are still closed.
        unanswered = {leg["osi"] for r in self.store.unresolved() for leg in r["legs"]}
        if unanswered:
            state["detail"] = "Waiting for E*TRADE to confirm an unanswered order."
        if not remaining:
            if unanswered:
                return state
            if any(lagging for _, lagging in held.values()):
                return {**state, "detail": "Waiting for E*TRADE positions to catch up."}
            self.store.put("flatten", {"active": False, "finished_epoch": self._clock()})
            for trade in self._open_trades():
                if {leg["osi"] for leg in trade["legs"]} <= scope:
                    self._forget(trade, "FLAT")
            started = kill_switch().get("changed_at")
            self._tell(f"flat:{started}", "APEX: flat. E*TRADE shows zero contracts. The kill switch is still on.")
            return {**state, "status": "FLAT", "flat": True}
        # Shorts first: selling the long side first would leave them uncovered.
        shorts = {k: q for k, (q, _) in held.items() if q < 0}
        for key, quantity in (shorts or {k: q for k, (q, _) in held.items() if q > 0}).items():
            if key in unanswered:
                continue
            tries = [r for r in self.store.orders("kind='FLATTEN' AND osi=? AND trade_date=?",
                                                  (key, today_et(self._clock())))]
            if tries and tries[-1]["status"] in NEVER_OPENED:
                self._tell(f"flatten-refused:{key}:{today_et(self._clock())}",
                           f"APEX: E*TRADE refused a flatten order for {self._label(key)}: {tries[-1]['note']}. "
                           "APEX keeps trying; check Power E*TRADE.")
                if self._clock() - tries[-1]["created_epoch"] < 10:
                    continue
            action = "BUY_CLOSE" if quantity < 0 else "SELL_CLOSE"
            entry = next((t for t in reversed(self._open_trades()) if key in {leg["osi"] for leg in t["legs"]}), None)
            self._send_close(kind="FLATTEN", parent_id=entry["client_order_id"] if entry else None, key=key,
                             action=action, quantity=abs(quantity), held=abs(quantity),
                             limit=self._closing_limit(key, action, extra=min(0.5, 0.05 * (len(tries) + 1))))
        return state

    # ── views ─────────────────────────────────────────────────────────────
    def snapshot(self) -> Dict[str, Any]:
        """Stored state only; makes no broker call."""
        rows = self.store.orders("trade_date=? OR closed=0 AND kind IN ('ENTRY','STRATEGY') AND filled_qty>0",
                                 (today_et(self._clock()),))
        public = ("client_order_id", "parent_id", "kind", "osi", "action", "quantity", "price_type", "limit_price",
                  "stop_price", "stop_plan", "status", "order_id", "filled_qty", "avg_price", "protection", "closed",
                  "note", "created_epoch", "filled_epoch")
        return {"kill_switch": kill_switch(), "flatten": self.store.get("flatten") or {"active": False},
                "orders": [{**{k: r[k] for k in public}, "label": self._trade_label(r),
                            "close_key": r["legs"][0]["osi"] if r["legs"] else r["osi"],
                            "close_by_epoch": self._deadline(r)[0] if r["kind"] in ("ENTRY", "STRATEGY")
                            and r["filled_qty"] and not r["closed"] else None} for r in rows],
                "forced": self.store.items("forced:"),
                "unresolved": [r["client_order_id"] for r in rows if r["status"] in UNRESOLVED],
                "prepared": list(self.store.items("prepared:").values())}

    def open_trades(self) -> List[Dict[str, Any]]:
        """Open single-contract trades in the shape the Trade Director reads."""
        out = []
        for e in self.store.open_entries():
            contract = osi_mod.parse(e["osi"])
            closed = sum(k["filled_qty"] for k in self.store.children(e["client_order_id"]))
            state = "WORKING" if not e["filled_qty"] else (
                "FILLED" if e["filled_qty"] >= e["quantity"] else "PARTIALLY_FILLED")
            out.append({"bracket_id": e["client_order_id"], "symbol": "SPX", "osi_key": e["osi"], "side": e["side"],
                        "quantity": e["quantity"], "state": state, "protection": e["protection"],
                        "filled_qty": e["filled_qty"], "closed_qty": closed,
                        "entry": {"tag": "ENTRY", "price": e["avg_price"] or e["limit_price"], "order_id": e["order_id"],
                                  "quantity": e["quantity"], "filled_qty": e["filled_qty"], "status": e["status"]},
                        "stop": {"tag": "STOP", "price": e["stop_plan"], "quantity": e["filled_qty"] - closed},
                        "tps": [], "strike": contract.strike if contract else None,
                        "created_at": dt.datetime.fromtimestamp(e["created_epoch"], dt.timezone.utc).isoformat()})
        return out


# ── process singleton and worker ──────────────────────────────────────────
_MANAGER: Optional[OrderManager] = None
_WORKER_PID: Optional[int] = None
_WORKER_LOCK = threading.Lock()


def configure(**kwargs: Any) -> OrderManager:
    global _MANAGER
    _MANAGER = OrderManager(**kwargs)
    return _MANAGER


def manager() -> Optional[OrderManager]:
    return _MANAGER


def _work() -> None:
    last_look = 0.0
    while True:
        busy = False
        try:
            current = manager()
            if current is not None and paper_trading_enabled() and any(
                    r["filled_qty"] for r in real_store().open_entries() + real_store().open_strategies()):
                current._tell(f"real-open:{today_et()}", "APEX: a REAL position is still in the order ledger while "
                              "paper trading is on, so APEX is not protecting it. Check Power E*TRADE.", real=True)
            if current is not None and getattr(current._adapter(), "trading_enabled", False):
                busy = current.pending()
                if busy or (time.time() - last_look >= 60 and current.watching()):
                    last_look = time.time()
                    current.sync()
            elif current is not None and any(t["filled_qty"] for t in current._open_trades()):
                current._tell(f"trading-off:{today_et()}", "APEX: ETRADE_ENABLE_TRADING is off while a position is "
                              "open, so APEX cannot protect or close it. Manage it in Power E*TRADE.")
        except Exception as exc:
            print(f"order worker error: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(3.0 if busy else 5.0)


def ensure_worker() -> bool:
    """Start the follow-up loop once per web process. It is idle unless trading is on."""
    global _WORKER_PID
    with _WORKER_LOCK:
        if _MANAGER is None or _WORKER_PID == os.getpid():
            return False
        threading.Thread(target=_work, name="apex-order-worker", daemon=True).start()
        _WORKER_PID = os.getpid()
        return True
