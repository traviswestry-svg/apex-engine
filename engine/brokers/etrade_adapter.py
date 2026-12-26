"""engine/brokers/etrade_adapter.py — E*TRADE (sandbox-first) broker adapter.

Implements BrokerInterface for E*TRADE. OAuth 1.0a request signing is done with the
standard library (HMAC-SHA1) so no extra dependency is required; the signing routine
is validated against the canonical OAuth test vector in tests/test_trade_command.py.

Safety: defaults to the sandbox base URL. Trading is gated by ETRADE_ENABLE_TRADING;
when false, preview still works but place_* refuse. Credentials come only from env —
nothing is hardcoded, and the adapter reports `configured=False` when keys are absent
rather than raising, so the rest of APEX is unaffected.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import os
import time
import urllib.parse as up
import uuid
from typing import Any, Dict, List, Optional

import requests

from engine.execution.broker_interface import (
    BrokerInterface, BrokerResult, OrderIntent, ChangeIntent,
)
from engine.execution.osi import Contract, canonical, parse
from engine.log_redaction import redact
from engine.options.options_data_bus import normalize_chain

_SANDBOX_BASE = "https://apisb.etrade.com"
_PROD_BASE = "https://api.etrade.com"


def _pct(s: Any) -> str:
    """RFC 3986 percent-encoding as required by OAuth 1.0a."""
    return up.quote(str(s), safe="~")


def oauth1_signature_base_string(method: str, url: str, params: Dict[str, str]) -> str:
    """Build the OAuth 1.0a signature base string (public for testing)."""
    norm = "&".join(f"{_pct(k)}={_pct(v)}" for k, v in sorted(params.items()))
    return "&".join([method.upper(), _pct(url), _pct(norm)])


def oauth1_sign(method: str, url: str, params: Dict[str, str],
                consumer_secret: str, token_secret: str = "") -> str:
    """Return the base64 HMAC-SHA1 OAuth signature for the given request."""
    base = oauth1_signature_base_string(method, url, params)
    key = f"{_pct(consumer_secret)}&{_pct(token_secret)}"
    digest = hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


# ── response reading ──────────────────────────────────────────────────────────
# E*TRADE's own samples disagree: one record may be an object instead of a list,
# numbers may be strings, and the first letter of a name may be either case.

def _get(row: Any, *names: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        for name in names:
            for key in (name, name[:1].lower() + name[1:], name[:1].upper() + name[1:]):
                if row.get(key) not in (None, ""):
                    return row[key]
    return default


def _rows(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, dict):
        return [value]
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _num(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _epoch(value: Any) -> Optional[float]:
    number = _num(value)
    return None if not number else number / 1000.0 if number > 1e11 else number


def _error_text(data: Dict[str, Any]) -> str:
    error = _get(data, "Error") or _get(_get(data, "Messages"), "Message")
    for row in _rows(error):
        text = _get(row, "message", "description")
        if text:
            return redact(text)[:240]
    return ""


def _contract_of(row: Dict[str, Any]) -> str:
    """Contract key of an order leg or a position."""
    product = _get(row, "Product", default={})
    for raw in (_get(row, "osiKey"), _get(product, "osiKey"), _get(product, "symbol"), _get(row, "symbolDescription")):
        key = canonical(raw)
        if key:
            return key
    try:
        root = str(_get(product, "symbol") or "").upper()
        year = int(_get(product, "expiryYear"))
        return Contract("SPXW" if root == "SPX" else root,
                        dt.date(year + 2000 if year < 100 else year, int(_get(product, "expiryMonth")),
                                int(_get(product, "expiryDay"))).isoformat(),
                        "CALL" if str(_get(product, "callPut") or "").upper().startswith("C") else "PUT",
                        float(_get(product, "strikePrice"))).osi
    except (TypeError, ValueError):
        return ""


_STATUS = {"EXECUTED": "FILLED", "CANCELLED": "CANCELED", "CANCELED": "CANCELED",
           "EXPIRED": "EXPIRED", "REJECTED": "REJECTED"}


def _order_row(order: Dict[str, Any]) -> Dict[str, Any]:
    details = _rows(_get(order, "OrderDetail", default=[]))
    detail = details[0] if details else {}
    raw_status = str(_get(detail, "status") or "").upper()
    legs = [{
        "osi": _contract_of(leg),
        "symbol": str(_get(_get(leg, "Product", default={}), "symbol") or "").upper(),
        "action": str(_get(leg, "orderAction") or "").upper().replace(" ", "_").replace("_TO_", "_"),
        "quantity": int(_num(_get(leg, "orderedQuantity", "quantity")) or 0),
        "filled": int(_num(_get(leg, "filledQuantity")) or 0),
        "avg_price": _num(_get(leg, "averageExecutionPrice")),
        "costs": sum(abs(_num(_get(leg, name)) or 0.0) for name in ("estimatedCommission", "estimatedFees")),
    } for d in details for leg in _rows(_get(d, "Instrument", default=[]))]
    return {
        "order_id": str(_get(order, "orderId") or ""),
        # Anything not known to be finished still counts as able to trade.
        "status": _STATUS.get(raw_status, "WORKING"), "broker_status": raw_status or "MISSING",
        "price_type": str(_get(detail, "priceType") or "").upper(),
        "limit_price": _num(_get(detail, "limitPrice")), "stop_price": _num(_get(detail, "stopPrice")),
        "placed_epoch": _epoch(_get(detail, "placedTime")), "executed_epoch": _epoch(_get(detail, "executedTime")),
        "legs": legs,
    }


def _wire_id(value: Any) -> Any:
    """E*TRADE ids are numbers; APEX carries them as text."""
    return int(value) if str(value).isdigit() else value


class ETradeAdapter(BrokerInterface):
    name = "etrade"

    def __init__(self) -> None:
        self.env = os.getenv("ETRADE_ENV", "sandbox").strip().lower()
        self.mode = "sandbox" if self.env != "production" else "production"
        self.base = _SANDBOX_BASE if self.mode == "sandbox" else _PROD_BASE
        self.consumer_key = os.getenv("ETRADE_CONSUMER_KEY", "").strip()
        self.consumer_secret = os.getenv("ETRADE_CONSUMER_SECRET", "").strip()
        self.oauth_token = os.getenv("ETRADE_OAUTH_TOKEN", "").strip()
        self.oauth_token_secret = os.getenv("ETRADE_OAUTH_TOKEN_SECRET", "").strip()
        self.account_id_key = os.getenv("ETRADE_ACCOUNT_ID_KEY", "").strip()
        self.trading_enabled = os.getenv("ETRADE_ENABLE_TRADING", "false").strip().lower() == "true"
        self.timeout = float(os.getenv("ETRADE_HTTP_TIMEOUT", "12"))

    # ── config / auth ──────────────────────────────────────────────────────
    @property
    def configured(self) -> bool:
        return bool(self.consumer_key and self.consumer_secret and
                    self.oauth_token and self.oauth_token_secret)

    def _auth_header(self, method: str, url: str, extra: Optional[Dict[str, str]] = None) -> str:
        oauth = {
            "oauth_consumer_key": self.consumer_key,
            "oauth_nonce": uuid.uuid4().hex,
            "oauth_signature_method": "HMAC-SHA1",
            "oauth_timestamp": str(int(time.time())),
            "oauth_token": self.oauth_token,
            "oauth_version": "1.0",
        }
        all_params = dict(oauth)
        if extra:
            all_params.update(extra)
        sig = oauth1_sign(method, url, all_params, self.consumer_secret, self.oauth_token_secret)
        oauth["oauth_signature"] = sig
        header = "OAuth " + ", ".join(f'{_pct(k)}="{_pct(v)}"' for k, v in sorted(oauth.items()))
        return header

    def _send(self, method: str, url: str, query: Dict[str, str],
              json_body: Optional[Dict[str, Any]]) -> "requests.Response":
        headers = {"Authorization": self._auth_header(method, url, query if method == "GET" else None),
                   "Accept": "application/json"}
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        return requests.request(method, url, headers=headers, params=query,
                                json=json_body, timeout=self.timeout)

    def _renew_token(self) -> bool:
        """Reactivate a token E*TRADE paused after two idle hours."""
        try:
            return self._send("GET", _PROD_BASE + "/oauth/renew_access_token", {}, None).status_code == 200
        except Exception:
            return False

    def _request(self, method: str, path: str, *, params: Optional[Dict[str, str]] = None,
                 json_body: Optional[Dict[str, Any]] = None) -> BrokerResult:
        """One broker call. ``outcome`` says whether a failed call could have taken effect."""
        if not self.configured:
            return BrokerResult(ok=False, mode=self.mode, outcome="NOT_SENT",
                                errors=["E*TRADE not configured — set ETRADE_* env vars."])
        url = self.base + path
        query = params or {}
        try:
            resp = self._send(method, url, query, json_body)
            # 401 means E*TRADE did not process the call, so one repeat is safe.
            if resp.status_code == 401 and self._renew_token():
                resp = self._send(method, url, query, json_body)
        except Exception as e:
            never_left = isinstance(e, requests.exceptions.ConnectTimeout) or "NewConnectionError" in repr(e)
            return BrokerResult(ok=False, mode=self.mode, outcome="NOT_SENT" if never_left else "UNKNOWN",
                                errors=[redact(f"request failed: {type(e).__name__}: {e}")[:400]])
        if resp.status_code == 204:
            return BrokerResult(ok=True, mode=self.mode, data={"no_content": True})
        try:
            data = resp.json() if "json" in resp.headers.get("content-type", "") else {"raw": resp.text}
            if not isinstance(data, dict):
                data = {"raw": data}
        except ValueError:
            data = {"raw": resp.text}
        if resp.status_code >= 400:
            maybe_processed = resp.status_code >= 500 or resp.status_code == 408
            detail = _error_text(data)
            return BrokerResult(ok=False, mode=self.mode, data=data,
                                outcome="UNKNOWN" if maybe_processed else "REJECTED",
                                errors=[f"E*TRADE {resp.status_code}" + (f": {detail}" if detail else "")])
        return BrokerResult(ok=True, mode=self.mode, data=data)

    def _refused(self, message: str) -> BrokerResult:
        return BrokerResult(ok=False, mode=self.mode, errors=[message], outcome="NOT_SENT")

    # ── interface methods ──────────────────────────────────────────────────
    def status(self) -> BrokerResult:
        return BrokerResult(ok=True, mode=self.mode, data={
            "broker": "etrade", "env": self.env, "base_url": self.base,
            "configured": self.configured, "trading_enabled": self.trading_enabled,
            "account_id_key_set": bool(self.account_id_key),
        })

    def list_accounts(self) -> BrokerResult:
        r = self._request("GET", "/v1/accounts/list.json")
        if not r.ok:
            return r
        accts = (((r.data or {}).get("AccountListResponse") or {}).get("Accounts") or {}).get("Account") or []
        norm = [{
            "account_id_key": a.get("accountIdKey"),
            "account_id": a.get("accountId"),
            "type": a.get("accountType"),
            "description": a.get("accountDesc"),
            "status": a.get("accountStatus"),
        } for a in accts]
        return BrokerResult(ok=True, mode=self.mode, data={"accounts": norm})

    def get_positions(self, account_id_key: str) -> BrokerResult:
        key = account_id_key or self.account_id_key
        if not key:
            return BrokerResult(ok=False, mode=self.mode, errors=["No account_id_key."])
        out: List[Dict[str, Any]] = []
        page, pages = 1, 1
        while page <= pages:
            r = self._request("GET", f"/v1/accounts/{key}/portfolio.json",
                              params={"count": "50", "pageNumber": str(page)})
            if not r.ok:
                return r
            root = _get(r.data, "PortfolioResponse")
            if root is None:
                if r.data.get("no_content"):  # nothing held
                    break
                return BrokerResult(ok=False, mode=self.mode, errors=["Unreadable E*TRADE portfolio response."])
            for acct in _rows(_get(root, "AccountPortfolio", default=[])):
                pages = min(20, max(pages, int(_num(_get(acct, "totalPages")) or 1)))
                for p in _rows(_get(acct, "Position", default=[])):
                    prod = _get(p, "Product", default={})
                    quantity = _num(_get(p, "quantity")) or 0.0
                    if str(_get(p, "positionType") or "").upper() == "SHORT":
                        quantity = -abs(quantity)
                    out.append({
                        "symbol": _get(prod, "symbol"),
                        "security_type": _get(prod, "securityType"),
                        "osi_key": _contract_of(p),
                        "quantity": int(quantity) if quantity.is_integer() else quantity,
                        "market_value": _num(_get(p, "marketValue")),
                        "cost_basis": _num(_get(p, "totalCost")),
                        "side": "LONG" if quantity >= 0 else "SHORT",
                    })
            page += 1
        return BrokerResult(ok=True, mode=self.mode, data={"positions": out})

    def list_orders(self, from_date: dt.date, to_date: dt.date) -> BrokerResult:
        """Every order in the range. Incomplete or unreadable answers are failures."""
        key = self.account_id_key
        if not key:
            return self._refused("No ETRADE_ACCOUNT_ID_KEY.")
        params = {"count": "100", "fromDate": from_date.strftime("%m%d%Y"), "toDate": to_date.strftime("%m%d%Y")}
        out: List[Dict[str, Any]] = []
        for _ in range(20):
            r = self._request("GET", f"/v1/accounts/{key}/orders.json", params=params)
            if not r.ok:
                return r
            root = _get(r.data, "OrdersResponse")
            if root is None:
                if r.data.get("no_content"):
                    return BrokerResult(ok=True, mode=self.mode, data={"orders": out})
                return BrokerResult(ok=False, mode=self.mode, errors=["Unreadable E*TRADE order list."])
            out.extend(_order_row(o) for o in _rows(_get(root, "Order", default=[])))
            marker = _get(root, "marker")
            if not marker or str(marker) == params.get("marker"):
                return BrokerResult(ok=True, mode=self.mode, data={"orders": out})
            params["marker"] = str(marker)
        return BrokerResult(ok=False, mode=self.mode, errors=["E*TRADE order list has too many pages."])

    def get_option_expirations(self, symbol: str = "SPX") -> BrokerResult:
        r = self._request("GET", "/v1/market/optionexpiredate.json", params={"symbol": symbol})
        if not r.ok:
            return r
        dates = (((r.data or {}).get("OptionExpireDateResponse") or {}).get("ExpirationDate") or [])
        out = []
        for d in dates:
            try:
                out.append(f"{int(d['year']):04d}-{int(d['month']):02d}-{int(d['day']):02d}")
            except Exception:
                continue
        return BrokerResult(ok=True, mode=self.mode, data={"expirations": sorted(set(out))})

    def get_option_chain(self, symbol: str, expiration, side: str) -> BrokerResult:
        if isinstance(expiration, str):
            try:
                expiration = dt.date.fromisoformat(expiration)
            except Exception:
                return BrokerResult(ok=False, mode=self.mode, errors=["bad expiration date"])
        params = {
            "symbol": symbol, "expiryYear": str(expiration.year),
            "expiryMonth": str(expiration.month), "expiryDay": str(expiration.day),
            "optionType": "CALL" if side.upper() == "CALL" else "PUT",
            "includeWeekly": "true",
        }
        r = self._request("GET", "/v1/market/optionchains.json", params=params)
        if not r.ok:
            return r
        pairs = (((r.data or {}).get("OptionChainResponse") or {}).get("OptionPair") or [])
        raw: List[Dict[str, Any]] = []
        want = side.upper()
        for pair in pairs:
            leg = pair.get("Call") if want == "CALL" else pair.get("Put")
            if not leg:
                continue
            g = leg.get("OptionGreeks", {})
            raw.append({
                "osiKey": leg.get("osiKey"), "symbol": leg.get("symbol"),
                "strikePrice": leg.get("strikePrice"), "side": want,
                "bid": leg.get("bid"), "ask": leg.get("ask"), "lastPrice": leg.get("lastPrice"),
                "volume": leg.get("volume"), "openInterest": leg.get("openInterest"),
                "expiration": expiration.isoformat(),
                "greeks": {"delta": g.get("delta"), "gamma": g.get("gamma"),
                           "theta": g.get("theta"), "vega": g.get("vega"), "iv": g.get("iv")},
                "quoteTime": leg.get("timeStamp"),
            })
        contracts = [c.to_dict() for c in normalize_chain(raw, symbol=symbol, source="etrade")]
        return BrokerResult(ok=True, mode=self.mode, data={"contracts": contracts})

    # ── orders ─────────────────────────────────────────────────────────────
    @staticmethod
    def _instrument(symbol: str, osi_key: str, action: str, quantity: int) -> Dict[str, Any]:
        product: Dict[str, Any] = {"securityType": "OPTN", "symbol": symbol}
        contract = parse(osi_key)
        if contract:
            year, month, day = (int(x) for x in contract.expiration.split("-"))
            product.update(callPut=contract.side, expiryYear=year, expiryMonth=month, expiryDay=day,
                           strikePrice=contract.strike)
        return {"Product": product, "orderAction": action, "quantityType": "QUANTITY",
                "quantity": quantity, "osiKey": contract.osi if contract else osi_key}

    def _finish_preview(self, r: BrokerResult) -> BrokerResult:
        if r.ok:
            ids = _rows(_get(_get(r.data, "PreviewOrderResponse"), "PreviewIds", default=[]))
            r.data["preview_id"] = _get(ids[0], "previewId") if ids else None
            if not r.data["preview_id"]:
                return BrokerResult(ok=False, mode=self.mode, data=r.data, outcome="REJECTED",
                                    errors=["E*TRADE returned no preview id. " + _error_text(r.data)])
        return r

    def _finish_place(self, r: BrokerResult) -> BrokerResult:
        """A reply without an order id proves nothing either way."""
        if not r.ok:
            return r
        root = _get(r.data, "PlaceOrderResponse", default={})
        ids = _rows(_get(root, "OrderIds", default=[]))
        order_id = (_get(ids[0], "orderId") if ids else None) or _get(root, "orderId")
        if not order_id:
            return BrokerResult(ok=False, mode=self.mode, data=r.data, outcome="UNKNOWN",
                                errors=["E*TRADE replied without an order id; the order may exist."])
        r.data["order_id"] = str(order_id)
        r.outcome = "ACCEPTED"
        return r

    def _unusable(self, *osi_keys: str) -> Optional[BrokerResult]:
        if not self.account_id_key:
            return self._refused("No ETRADE_ACCOUNT_ID_KEY.")
        bad = [k for k in osi_keys if parse(k) is None]
        return self._refused(f"Not a full option contract key: {bad[0]!r}") if bad else None

    def _order_payload(self, intent: OrderIntent, preview: bool, *,
                       preview_id: Optional[str] = None) -> Dict[str, Any]:
        instrument = self._instrument(intent.symbol, intent.osi_key, intent.action, intent.quantity)
        order = {
            "allOrNone": "false",
            "priceType": intent.order_type,   # LIMIT / MARKET / STOP / STOP_LIMIT
            "orderTerm": "GOOD_FOR_DAY" if intent.time_in_force == "DAY" else "GOOD_UNTIL_CANCEL",
            "marketSession": "REGULAR",
            "Instrument": [instrument],
        }
        if intent.limit_price is not None:
            order["limitPrice"] = intent.limit_price
        if intent.stop_price is not None:
            order["stopPrice"] = intent.stop_price
        client_id = intent.client_order_id or uuid.uuid4().hex[:20]
        body: Dict[str, Any] = {
            ("PreviewOrderRequest" if preview else "PlaceOrderRequest"): {
                "orderType": "OPTN",
                "clientOrderId": client_id,
                "Order": [order],
            }
        }
        if not preview and preview_id:
            body["PlaceOrderRequest"]["PreviewIds"] = [{"previewId": _wire_id(preview_id)}]
        return body

    def preview_order(self, order_intent: OrderIntent) -> BrokerResult:
        refusal = self._unusable(order_intent.osi_key)
        if refusal:
            return refusal
        body = self._order_payload(order_intent, preview=True)
        return self._finish_preview(self._request(
            "POST", f"/v1/accounts/{self.account_id_key}/orders/preview.json", json_body=body))

    def place_order(self, preview_id: str, order_intent: OrderIntent) -> BrokerResult:
        if not self.trading_enabled:
            return self._refused("Order placement blocked — ETRADE_ENABLE_TRADING is not true.")
        refusal = self._unusable(order_intent.osi_key)
        if refusal:
            return refusal
        body = self._order_payload(order_intent, preview=False, preview_id=preview_id)
        return self._finish_place(self._request(
            "POST", f"/v1/accounts/{self.account_id_key}/orders/place.json", json_body=body))

    def _complex_order_payload(self, intent, preview: bool, *, preview_id: Optional[str] = None) -> Dict[str, Any]:
        instruments = []
        for leg in intent.legs:
            instruments.append(self._instrument(intent.symbol, leg.osi_key, leg.action, leg.quantity))
        order = {
            "allOrNone": "true" if intent.all_or_none else "false",
            "priceType": "NET_CREDIT" if intent.price_effect == "NET_CREDIT" else ("NET_DEBIT" if intent.price_effect == "NET_DEBIT" else "LIMIT"),
            "orderTerm": "GOOD_FOR_DAY" if intent.time_in_force == "DAY" else "GOOD_UNTIL_CANCEL",
            "marketSession": "REGULAR",
            "limitPrice": intent.limit_price,
            "Instrument": instruments,
        }
        root = "PreviewOrderRequest" if preview else "PlaceOrderRequest"
        shorts = [leg.strike for leg in intent.legs if leg.action.startswith("SELL")]
        order_type = {2: "SPREADS", 4: "IRON_BUTTERFLY" if len(set(shorts)) == 1 else "IRON_CONDOR"}.get(
            len(instruments), "OPTN")
        client_id = intent.client_order_id or uuid.uuid4().hex[:20]
        body = {root: {"orderType": order_type, "clientOrderId": client_id, "Order": [order]}}
        if not preview and preview_id:
            body[root]["PreviewIds"] = [{"previewId": _wire_id(preview_id)}]
        return body

    def preview_complex_order(self, order_intent) -> BrokerResult:
        refusal = self._unusable(*[leg.osi_key for leg in order_intent.legs])
        if refusal:
            return refusal
        return self._finish_preview(self._request(
            "POST", f"/v1/accounts/{self.account_id_key}/orders/preview.json",
            json_body=self._complex_order_payload(order_intent, True)))

    def place_complex_order(self, preview_id: str, order_intent) -> BrokerResult:
        if not self.trading_enabled:
            return self._refused("Order placement blocked — ETRADE_ENABLE_TRADING is not true.")
        refusal = self._unusable(*[leg.osi_key for leg in order_intent.legs])
        if refusal:
            return refusal
        return self._finish_place(self._request(
            "POST", f"/v1/accounts/{self.account_id_key}/orders/place.json",
            json_body=self._complex_order_payload(order_intent, False, preview_id=preview_id)))

    def cancel_order(self, order_id: str) -> BrokerResult:
        """Ask for a cancel. E*TRADE only acknowledges the request: poll list_orders."""
        if not self.trading_enabled:
            return self._refused("Cancel blocked — ETRADE_ENABLE_TRADING is not true.")
        body = {"CancelOrderRequest": {"orderId": _wire_id(order_id)}}
        return self._request("PUT", f"/v1/accounts/{self.account_id_key}/orders/cancel.json", json_body=body)

    def preview_change_order(self, order_id: str, change_intent: ChangeIntent) -> BrokerResult:
        key = self.account_id_key
        order: Dict[str, Any] = {"priceType": "LIMIT", "orderTerm": "GOOD_FOR_DAY", "marketSession": "REGULAR"}
        if change_intent.new_limit_price is not None:
            order["limitPrice"] = change_intent.new_limit_price
        if change_intent.new_stop_price is not None:
            order["priceType"] = "STOP"
            order["stopPrice"] = change_intent.new_stop_price
        body = {"PreviewOrderRequest": {"orderType": "OPTN", "Order": [order]}}
        r = self._request("PUT", f"/v1/accounts/{key}/orders/{order_id}/change/preview.json", json_body=body)
        if r.ok:
            pid = (((r.data or {}).get("PreviewOrderResponse") or {}).get("PreviewIds") or [{}])[0].get("previewId")
            r.data["preview_id"] = pid
        return r

    def place_change_order(self, order_id: str, preview_id: str, change_intent: ChangeIntent) -> BrokerResult:
        if not self.trading_enabled:
            return BrokerResult(ok=False, mode=self.mode,
                                errors=["Change placement blocked — ETRADE_ENABLE_TRADING is not true."])
        key = self.account_id_key
        order: Dict[str, Any] = {"priceType": "LIMIT", "orderTerm": "GOOD_FOR_DAY", "marketSession": "REGULAR"}
        if change_intent.new_limit_price is not None:
            order["limitPrice"] = change_intent.new_limit_price
        if change_intent.new_stop_price is not None:
            order["priceType"] = "STOP"
            order["stopPrice"] = change_intent.new_stop_price
        body = {"PlaceOrderRequest": {"orderType": "OPTN", "PreviewIds": [{"previewId": _wire_id(preview_id)}],
                                      "Order": [order]}}
        return self._request("PUT", f"/v1/accounts/{key}/orders/{order_id}/change/place.json", json_body=body)
