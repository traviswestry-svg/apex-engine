"""A practice broker that fills only from live option quotes.

It implements the same interface as the E*TRADE adapter, so a paper trade goes
through the same risk checks, order ledger, stops and time limits as a real one.
It never makes a network request to a broker and has its own database.

Fill rules, none better than the market shown:

* Buys fill at the ask, sells at the bid. A limit fills only when that price
  satisfies it. The whole order fills at once; sizes here are at most a few lots.
* A stop triggers when the bid is at or below it, and then sells at that bid.
* Nothing fills without a two-sided quote that is fresh, or outside market hours.
* Every contract costs APEX_PAPER_COST_PER_CONTRACT per side.

Prices are seen only when APEX looks (every few seconds), so a dip through the
stop that lasts less than that can be missed.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional
from zoneinfo import ZoneInfo

from engine.canonical_market_calendar import rth_open
from engine.canonical_persistence import connect
from engine.execution.broker_interface import BrokerInterface, BrokerResult, OrderIntent
from engine.execution.osi import canonical, parse
from engine.execution.safety_state import paper_db_path, today_et

EASTERN = ZoneInfo("America/New_York")
_SIGN = {"BUY_OPEN": 1, "BUY_CLOSE": 1, "SELL_OPEN": -1, "SELL_CLOSE": -1}


def cost_per_contract() -> float:
    try:
        value = float(os.getenv("APEX_PAPER_COST_PER_CONTRACT", "1.20"))
    except ValueError:
        return 1.20
    return value if math.isfinite(value) and value >= 0 else 1.20


def _day(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, EASTERN).date().isoformat()


class PaperAdapter(BrokerInterface):
    name = "paper"
    mode = "paper"
    simulated = True
    trading_enabled = True
    configured = True
    account_id_key = "PAPER"
    base = "paper"

    def __init__(self, quote: Callable[[str], Optional[Dict[str, Any]]], *,
                 max_quote_age: Callable[[], float] = lambda: 20.0) -> None:
        self._quote, self._max_quote_age = quote, max_quote_age
        self._lock = threading.RLock()
        self._previews: Dict[str, Dict[str, Any]] = {}
        self._seen: Dict[str, Any] = {}

    # ── storage ───────────────────────────────────────────────────────────
    @contextmanager
    def _db(self) -> Iterator[Any]:
        path = paper_db_path()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        conn = connect(path, heal=False)
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS paper_orders(id INTEGER PRIMARY KEY AUTOINCREMENT, "
                         "client_id TEXT UNIQUE NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL)")
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _load(conn: Any, where: str = "1=1", args: tuple = ()) -> List[Dict[str, Any]]:
        rows = conn.execute(f"SELECT id,status,body FROM paper_orders WHERE {where} ORDER BY id", args).fetchall()
        return [{**json.loads(r["body"]), "order_id": str(r["id"]), "status": r["status"]} for r in rows]

    @staticmethod
    def _save(conn: Any, order: Dict[str, Any]) -> None:
        body = {k: v for k, v in order.items() if k not in ("order_id", "status")}
        conn.execute("UPDATE paper_orders SET status=?, body=? WHERE id=?",
                     (order["status"], json.dumps(body), int(order["order_id"])))

    # ── fills ─────────────────────────────────────────────────────────────
    def _market(self, key: str) -> Optional[tuple]:
        """(bid, ask) from a fresh, uncrossed quote; None when there is none."""
        seen = self._seen.get(key)
        if not seen or not 0 <= time.time() - seen[0] < 1.0:
            try:
                row = self._quote(key) or {}
            except Exception:
                row = {}
            seen = self._seen[key] = (time.time(), row)
        try:
            bid, ask, age = (float(seen[1][name]) for name in ("bid", "ask", "quote_age_seconds"))
        except (KeyError, TypeError, ValueError):
            return None
        if not all(math.isfinite(v) for v in (bid, ask, age)) or not 0 <= age <= self._max_quote_age():
            return None
        return (bid, ask) if 0 <= bid <= ask and ask > 0 else None

    def _fill_prices(self, order: Dict[str, Any]) -> Optional[List[float]]:
        """What each leg would trade at right now, or None if the order would not fill."""
        prices = []
        for leg in order["legs"]:
            market = self._market(leg["osi"])
            if market is None:
                return None
            price = market[1] if _SIGN[leg["action"]] > 0 else market[0]
            if price <= 0:
                return None                 # nobody is bidding
            prices.append(price)
        kind, limit, stop = order["price_type"], order["limit_price"], order["stop_price"]
        if kind in ("NET_DEBIT", "NET_CREDIT"):
            paid = sum(_SIGN[leg["action"]] * price for leg, price in zip(order["legs"], prices))
            ok = paid <= limit + 1e-9 if kind == "NET_DEBIT" else -paid >= limit - 1e-9
        elif kind == "LIMIT":
            ok = prices[0] <= limit + 1e-9 if _SIGN[order["legs"][0]["action"]] > 0 else prices[0] >= limit - 1e-9
        elif kind == "STOP":
            ok = prices[0] <= stop + 1e-9
        else:
            ok = kind == "MARKET"
        return prices if ok else None

    def _look(self, legs: List[Dict[str, Any]] = ()) -> None:
        """Fetch the quotes first, so no database lock is held during a web request."""
        with self._db() as conn:
            keys = {leg["osi"] for o in self._load(conn, "status='WORKING'") for leg in o["legs"]}
        for key in keys | {leg["osi"] for leg in legs}:
            self._market(key)

    def _match(self, conn: Any) -> None:
        """Give every working order its chance against the current quotes."""
        now = time.time()
        moment = dt.datetime.fromtimestamp(now, EASTERN)
        for order in self._load(conn, "status='WORKING'"):
            if _day(order["placed_epoch"]) != _day(now) or (moment.hour >= 9 and not rth_open(moment)
                                                             and now - order["placed_epoch"] > 60):
                order["status"] = "EXPIRED"     # day orders do not survive the close
                self._save(conn, order)
                continue
            if not rth_open(moment):
                continue
            prices = self._fill_prices(order)
            if prices is None:
                continue
            for leg, price in zip(order["legs"], prices):
                leg.update(filled=leg["quantity"], avg_price=price,
                           costs=round(cost_per_contract() * leg["quantity"], 2))
            order.update(status="FILLED", executed_epoch=now)
            self._save(conn, order)

    # ── reads ─────────────────────────────────────────────────────────────
    def status(self) -> BrokerResult:
        return BrokerResult(ok=True, mode=self.mode, data={
            "broker": "paper", "env": "paper", "base_url": "none", "configured": True, "trading_enabled": True,
            "account_id_key_set": True, "cost_per_contract": cost_per_contract()})

    def list_accounts(self) -> BrokerResult:
        return BrokerResult(ok=True, mode=self.mode, data={"accounts": [
            {"account_id_key": "PAPER", "account_id": "PAPER", "type": "PRACTICE",
             "description": "APEX paper account", "status": "ACTIVE"}]})

    def _failed(self, exc: Exception) -> BrokerResult:
        return BrokerResult(ok=False, mode=self.mode, outcome="NOT_SENT",
                            errors=[f"Paper broker error: {type(exc).__name__}: {exc}"[:300]])

    def orders(self, from_day: str = "", to_day: str = "9999") -> List[Dict[str, Any]]:
        """Stored orders, without looking for new fills."""
        with self._lock, self._db() as conn:
            return [o for o in self._load(conn) if from_day <= _day(o["placed_epoch"]) <= to_day]

    def list_orders(self, from_date: dt.date, to_date: dt.date) -> BrokerResult:
        try:
            with self._lock:
                self._look()
                with self._db() as conn:
                    self._match(conn)
                    stored = self._load(conn)
                rows = [o for o in stored
                        if from_date.isoformat() <= _day(o["placed_epoch"]) <= to_date.isoformat()]
            return BrokerResult(ok=True, mode=self.mode,
                                data={"orders": [{**o, "broker_status": o["status"]} for o in rows]})
        except Exception as exc:
            return self._failed(exc)

    def get_positions(self, account_id_key: str = "") -> BrokerResult:
        try:
            held: Dict[str, int] = {}
            for order in self.orders():
                for leg in order["legs"]:
                    held[leg["osi"]] = held.get(leg["osi"], 0) + _SIGN[leg["action"]] * leg["filled"]
            today = _day(time.time())
            rows = [{"symbol": "SPX", "security_type": "OPTN", "osi_key": key, "quantity": count,
                     "market_value": None, "cost_basis": None, "side": "LONG" if count > 0 else "SHORT"}
                    for key, count in held.items() if count and parse(key).expiration >= today]
            return BrokerResult(ok=True, mode=self.mode, data={"positions": rows})
        except Exception as exc:
            return self._failed(exc)

    # ── orders ────────────────────────────────────────────────────────────
    def _refused(self, message: str) -> BrokerResult:
        return BrokerResult(ok=False, mode=self.mode, errors=[message], outcome="REJECTED")

    def _preview(self, order: Dict[str, Any], client_id: str) -> BrokerResult:
        problem = self._problem(order)
        if problem:
            return self._refused(problem)
        preview_id = "PAPER-" + uuid.uuid4().hex[:16]
        with self._lock:
            self._previews = {**dict(list(self._previews.items())[-200:]), preview_id: {**order, "client_id": client_id}}
        return BrokerResult(ok=True, mode=self.mode, data={"preview_id": preview_id, "paper": True})

    @staticmethod
    def _problem(order: Dict[str, Any]) -> str:
        if not order["legs"] or any(not leg["osi"] for leg in order["legs"]):
            return "Not a full option contract key."
        if any(leg["quantity"] <= 0 or leg["action"] not in _SIGN for leg in order["legs"]):
            return "Every leg needs a quantity and a valid action."
        kind = order["price_type"]
        price = order["stop_price"] if kind == "STOP" else order["limit_price"]
        if kind not in ("LIMIT", "MARKET", "STOP", "NET_DEBIT", "NET_CREDIT"):
            return f"Paper trading does not support {kind} orders."
        if kind != "MARKET" and not (price and price > 0):
            return f"A {kind} order needs a price above zero."
        if kind == "STOP" and order["legs"][0]["action"] != "SELL_CLOSE":
            return "Only sell stops are supported."
        return ""

    def _place(self, preview_id: str, order: Dict[str, Any], client_id: str) -> BrokerResult:
        with self._lock:
            preview = self._previews.pop(str(preview_id), None)
            if preview is None or preview != {**order, "client_id": client_id}:
                return self._refused("This order does not match a paper preview.")
            try:
                with self._db() as conn:
                    for leg in order["legs"]:
                        if leg["action"].endswith("_CLOSE") and self._uncovered(conn, leg):
                            return self._refused(f"Not enough open contracts to close {leg['quantity']}.")
                    body = {**order, "legs": [{**leg, "symbol": "SPX", "filled": 0, "avg_price": None, "costs": 0.0}
                                              for leg in order["legs"]],
                            "placed_epoch": time.time(), "executed_epoch": None}
                    number = conn.execute("INSERT INTO paper_orders(client_id,status,body) VALUES(?,?,?)",
                                          (client_id, "WORKING", json.dumps(body))).lastrowid
            except Exception as exc:
                return self._failed(exc)
            try:
                self._look(order["legs"])
                with self._db() as conn:
                    self._match(conn)
            except Exception as exc:        # the order is saved; it is matched on the next look
                print(f"paper match failed: {type(exc).__name__}: {exc}", flush=True)
        return BrokerResult(ok=True, mode=self.mode, data={"order_id": str(number), "paper": True}, outcome="ACCEPTED")

    def _uncovered(self, conn: Any, leg: Dict[str, Any]) -> bool:
        """Like a real broker, working closing orders reserve the contracts."""
        long_side, held, reserved = leg["action"] == "SELL_CLOSE", 0, 0
        for order in self._load(conn):
            for other in order["legs"]:
                if other["osi"] != leg["osi"]:
                    continue
                held += _SIGN[other["action"]] * other["filled"]
                if order["status"] == "WORKING" and other["action"] == leg["action"]:
                    reserved += other["quantity"]
        return leg["quantity"] > (held if long_side else -held) - reserved

    @staticmethod
    def _single(intent: OrderIntent) -> Dict[str, Any]:
        return {"price_type": intent.order_type, "limit_price": intent.limit_price, "stop_price": intent.stop_price,
                "legs": [{"osi": canonical(intent.osi_key), "action": intent.action, "quantity": int(intent.quantity)}]}

    @staticmethod
    def _complex(intent: Any) -> Dict[str, Any]:
        return {"price_type": intent.price_effect, "limit_price": intent.limit_price, "stop_price": None,
                "legs": [{"osi": canonical(leg.osi_key), "action": leg.action, "quantity": int(leg.quantity)}
                         for leg in intent.legs]}

    def preview_order(self, order_intent: OrderIntent) -> BrokerResult:
        return self._preview(self._single(order_intent), order_intent.client_order_id)

    def place_order(self, preview_id: str, order_intent: OrderIntent) -> BrokerResult:
        return self._place(preview_id, self._single(order_intent), order_intent.client_order_id)

    def preview_complex_order(self, order_intent: Any) -> BrokerResult:
        return self._preview(self._complex(order_intent), order_intent.client_order_id)

    def place_complex_order(self, preview_id: str, order_intent: Any) -> BrokerResult:
        return self._place(preview_id, self._complex(order_intent), order_intent.client_order_id)

    def cancel_order(self, order_id: str) -> BrokerResult:
        try:
            with self._lock:
                self._look()
                with self._db() as conn:
                    self._match(conn)       # a price already there fills before the cancel arrives
                    rows = self._load(conn, "id=?", (int(order_id),))
                    working = bool(rows) and rows[0]["status"] == "WORKING"
                    if working:
                        self._save(conn, {**rows[0], "status": "CANCELED"})
            if not working:
                return self._refused("This paper order is no longer working.")
            return BrokerResult(ok=True, mode=self.mode, data={"order_id": str(order_id)})
        except Exception as exc:
            return self._failed(exc)


def results(ledger: Any, orders: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Every paper trade after spread and fees, and whether they add up to an edge."""
    by_id = {o["order_id"]: o for o in orders}
    trades, unfilled = [], 0
    for row in ledger.orders("kind IN ('ENTRY','STRATEGY')"):
        if not row["filled_qty"]:
            unfilled += row["status"] in ("CANCELED", "EXPIRED")
            continue
        kids = [k for k in ledger.children(row["client_order_id"]) if k["filled_qty"]]
        used = [by_id[r["order_id"]] for r in (row, *kids) if r["order_id"] in by_id]
        legs = [leg for order in used for leg in order["legs"] if leg["filled"]]
        still_open: Dict[str, int] = {}
        for leg in legs:
            still_open[leg["osi"]] = still_open.get(leg["osi"], 0) + _SIGN[leg["action"]] * leg["filled"]
        fees = sum(leg["costs"] for leg in legs)
        cash = -sum(_SIGN[leg["action"]] * leg["avg_price"] * leg["filled"] for leg in legs) * 100
        done = not any(still_open.values())
        ended = max((o["executed_epoch"] or 0 for o in used), default=0)
        single = row["kind"] == "ENTRY"
        sold = sum(k["filled_qty"] for k in kids)
        trades.append({
            "day": row["trade_date"], "contract": " / ".join(parse(leg["osi"]).label for leg in row["legs"]),
            "quantity": row["filled_qty"], "status": "CLOSED" if done else "OPEN" if not row["closed"] and row["trade_date"] >= today_et() else "UNRESOLVED",
            "entry": row["avg_price"],
            "exit": round(sum(k["avg_price"] * k["filled_qty"] for k in kids) / sold, 4) if single and sold else None,
            "fees": round(fees, 2), "pnl": round(cash - fees, 2) if done else None,
            "held_seconds": round(ended - row["filled_epoch"], 1) if done and row["filled_epoch"] else None,
            "closed_by": kids[-1]["kind"] if kids else None})
    closed = [t for t in trades if t["pnl"] is not None]
    wins, losses = [t["pnl"] for t in closed if t["pnl"] > 0], [-t["pnl"] for t in closed if t["pnl"] <= 0]
    average = lambda values: round(sum(values) / len(values), 2) if values else None
    win, loss = average(wins), average(losses)
    return {"trades": trades[::-1], "summary": {
        "sessions": len({t["day"] for t in closed}), "closed": len(closed), "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(100 * len(wins) / len(closed), 1) if closed else None,
        "breakeven_win_rate_pct": round(100 * loss / (win + loss), 1) if win and loss is not None else None,
        "average_win": win, "average_loss": loss, "total_pnl": round(sum(t["pnl"] for t in closed), 2),
        "average_pnl": average([t["pnl"] for t in closed]), "fees": round(sum(t["fees"] for t in closed), 2),
        "open": sum(t["status"] == "OPEN" for t in trades), "unresolved": sum(t["status"] == "UNRESOLVED" for t in trades),
        "entries_not_filled": unfilled}}
