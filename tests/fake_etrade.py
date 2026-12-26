"""In-memory E*TRADE that answers at the HTTP level, so APEX's real parsing runs."""
import datetime as dt
from zoneinfo import ZoneInfo

import requests

from engine.execution import osi

ET = ZoneInfo("America/New_York")


class Clock:
    def __init__(self, when):
        self.now = when.timestamp()

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Reply:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body
        self.headers = {"content-type": "application/json"}
        self.text = "" if body is None else str(body)

    def json(self):
        return self._body


class FakeETrade:
    def __init__(self, clock):
        self.clock, self.orders, self.previews = clock, {}, {}
        self.calls, self.sent_after = [], []
        self.fill = lambda order: 0            # contracts filled at placement
        self.price = 10.0
        self.fail_place = None                 # None | "timeout" | "lost" | "500" | "no_id"
        self.reject_stop_preview = self.reject_stops = self.reject_all = False
        self.cancel_works = True
        self.down = False
        self.carried = {}                      # positions opened on an earlier day
        self.position_lag = 0.0

    # ── what really exists ────────────────────────────────────────────────
    def held(self, key, settled=False):
        sign = {"BUY_OPEN": 1, "SELL_CLOSE": -1, "SELL_OPEN": -1, "BUY_CLOSE": 1}
        return self.carried.get(key, 0) + sum(
            sign[leg["action"]] * leg["filled"] for o in self.orders.values() for leg in o["legs"]
            if leg["osi"] == key and not (settled and self.clock() - (o["executed"] or 0) < self.position_lag))

    def stop_cover(self, key):
        return sum(leg["quantity"] - leg["filled"] for o in self.orders.values() for leg in o["legs"]
                   if leg["osi"] == key and o["priceType"] == "STOP" and o["status"] == "OPEN")

    def of(self, kind=None, action=None):
        return [o for o in self.orders.values() if (kind is None or o["priceType"] == kind)
                and (action is None or o["legs"][0]["action"] == action)]

    def execute(self, order_id, count=None, price=None):
        order = self.orders[order_id]
        for leg in order["legs"]:
            leg["filled"] += (leg["quantity"] - leg["filled"]) if count is None else count
            leg["avg"] = price or self.price
        order["executed"] = self.clock()
        if all(leg["filled"] >= leg["quantity"] for leg in order["legs"]):
            order["status"] = "EXECUTED"

    def add(self, action, key, quantity, price, minutes_ago=30, costs=0.0):
        """An order the user placed directly in Power E*TRADE."""
        oid = str(9000 + len(self.orders))
        when = self.clock() - minutes_ago * 60
        self.orders[oid] = {"id": oid, "status": "EXECUTED", "priceType": "LIMIT", "limit": price, "stop": None,
                            "placed": when, "executed": when, "client": "", "legs": [
                                {"osi": key, "action": action, "quantity": quantity, "filled": quantity,
                                 "avg": price, "costs": costs}]}
        return oid

    # ── HTTP ──────────────────────────────────────────────────────────────
    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        path = url.split(".com", 1)[1]
        self.calls.append((method, path, json))
        if self.down:
            raise requests.exceptions.ReadTimeout("down")
        if path.endswith("/orders/preview.json"):
            return self._preview(json["PreviewOrderRequest"])
        if path.endswith("/orders/place.json"):
            return self._place(json["PlaceOrderRequest"])
        if path.endswith("/orders/cancel.json"):
            order = self.orders[str(json["CancelOrderRequest"]["orderId"])]
            if order["status"] != "OPEN":
                return Reply(400, {"Error": {"message": "Order cannot be cancelled"}})
            if self.cancel_works:
                order["status"] = "CANCELLED"
            return Reply(200, {"CancelOrderResponse": {}})
        if path.endswith("/orders.json"):
            return self._list()
        if path.endswith("/portfolio.json"):
            return self._portfolio()
        raise AssertionError(f"unexpected call {method} {path}")

    def _preview(self, body):
        order = body["Order"][0]
        for leg in order["Instrument"]:
            product = leg["Product"]
            assert {"callPut", "expiryYear", "expiryMonth", "expiryDay", "strikePrice"} <= set(product)
        if self.reject_all or (self.reject_stop_preview and order["priceType"] == "STOP"):
            return Reply(400, {"Error": {"code": 1, "message": "Order type not allowed"}})
        for leg in order["Instrument"]:
            key = osi.canonical(leg["osiKey"])
            if leg["orderAction"] == "SELL_CLOSE":
                reserved = sum(x["quantity"] - x["filled"] for o in self.orders.values() if o["status"] == "OPEN"
                               for x in o["legs"] if x["osi"] == key and x["action"] == "SELL_CLOSE")
                if leg["quantity"] > self.held(key) - reserved:
                    return Reply(400, {"Error": {"message": "Insufficient contracts to close"}})
            if leg["orderAction"] == "BUY_CLOSE" and leg["quantity"] > -self.held(key):
                return Reply(400, {"Error": {"message": "Insufficient short contracts"}})
        pid = 5000 + len(self.previews)
        self.previews[pid] = (body["clientOrderId"], order)
        return Reply(200, {"PreviewOrderResponse": {"PreviewIds": [{"previewId": pid}]}})

    def _place(self, body):
        client, previewed = self.previews[body["PreviewIds"][0]["previewId"]]
        order = body["Order"][0]
        assert body["clientOrderId"] == client and order == previewed, "placed order differs from its preview"
        if self.fail_place == "lost":
            raise requests.exceptions.ReadTimeout("never arrived")
        if self.reject_stops and order["priceType"] == "STOP":
            return Reply(400, {"Error": {"message": "Stop orders not accepted"}})
        oid = str(1000 + len(self.orders))
        self.orders[oid] = {
            "id": oid, "status": "OPEN", "priceType": order["priceType"], "limit": order.get("limitPrice"),
            "stop": order.get("stopPrice"), "placed": self.clock(), "executed": None, "client": client,
            "legs": [{"osi": osi.canonical(i["osiKey"]), "action": i["orderAction"], "quantity": i["quantity"],
                      "filled": 0, "avg": None, "costs": 0.0} for i in order["Instrument"]]}
        self.sent_after.append(oid)
        count = min(self.fill(self.orders[oid]), order["Instrument"][0]["quantity"])
        if count:
            self.execute(oid, count)
        if self.fail_place == "timeout":
            raise requests.exceptions.ReadTimeout("read timed out")
        if self.fail_place == "500":
            return Reply(500, {"Error": {"message": "Internal error"}})
        if self.fail_place == "no_id":
            return Reply(200, {"PlaceOrderResponse": {}})
        return Reply(200, {"PlaceOrderResponse": {"OrderIds": [{"orderId": int(oid)}]}})

    def _list(self):
        rows = []
        for o in self.orders.values():
            detail = {"status": o["status"], "priceType": o["priceType"], "limitPrice": o["limit"] or 0,
                      "stopPrice": o["stop"] or 0, "placedTime": int(o["placed"] * 1000), "Instrument": [
                          {"Product": {"symbol": "SPX", "securityType": "OPTN"}, "osiKey": leg["osi"],
                           "orderAction": leg["action"], "orderedQuantity": leg["quantity"],
                           "filledQuantity": float(leg["filled"]), "estimatedCommission": leg.get("costs", 0),
                           **({"averageExecutionPrice": leg["avg"]} if leg["avg"] else {})} for leg in o["legs"]]}
            if o["executed"]:
                detail["executedTime"] = int(o["executed"] * 1000)
            if len(o["legs"]) == 1:  # E*TRADE's single-order sample uses objects, not lists
                detail["Instrument"] = detail["Instrument"][0]
            rows.append({"orderId": int(o["id"]), "OrderDetail": [detail]})
        return Reply(200, {"OrdersResponse": {"Order": rows}}) if rows else Reply(204)

    def _portfolio(self):
        keys = {leg["osi"] for o in self.orders.values() for leg in o["legs"]} | set(self.carried)
        rows = [{"Product": {"symbol": "SPX", "securityType": "OPTN"}, "osiKey": k, "quantity": self.held(k, True)}
                for k in sorted(keys) if self.held(k, True)]
        return Reply(200, {"PortfolioResponse": {"AccountPortfolio": [{"totalPages": 1, "Position": rows}]}}) \
            if rows else Reply(204)
