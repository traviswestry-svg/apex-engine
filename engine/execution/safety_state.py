"""Durable execution safety state.

The web worker is recycled about every 80 requests, on every deploy and on every
crash. A kill switch, open position or unanswered order kept only in memory was
forgotten each time. All of it now lives in one SQLite file.

Failure rule: if this file cannot be read, opening risk is refused. Closing risk
is never refused because of it.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional
from zoneinfo import ZoneInfo

from engine.canonical_persistence import connect
from engine.persistent_store import persistent_sqlite_path

try:
    import fcntl
except ImportError:  # non-POSIX development machine: one process only
    fcntl = None  # type: ignore[assignment]

EASTERN = ZoneInfo("America/New_York")

# Order lifecycle. LIVE rows may still change at the broker.
LIVE = ("SENDING", "UNKNOWN", "WORKING")
UNRESOLVED = ("SENDING", "UNKNOWN")
NEVER_OPENED = ("REJECTED", "NOT_SENT", "NOT_FOUND")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS safety_kv(
  key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_epoch REAL NOT NULL);
CREATE TABLE IF NOT EXISTS execution_orders(
  client_order_id TEXT PRIMARY KEY, parent_id TEXT, kind TEXT NOT NULL,
  osi TEXT NOT NULL DEFAULT '', side TEXT, action TEXT, quantity INTEGER NOT NULL,
  price_type TEXT, limit_price REAL, stop_price REAL, stop_plan REAL,
  legs TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL, order_id TEXT,
  filled_qty INTEGER NOT NULL DEFAULT 0, avg_price REAL,
  clean_reads INTEGER NOT NULL DEFAULT 0, cancel_requested INTEGER NOT NULL DEFAULT 0,
  protection TEXT NOT NULL DEFAULT '', closed INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT '', trade_date TEXT NOT NULL,
  created_epoch REAL NOT NULL, updated_epoch REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_execution_orders_status ON execution_orders(status, closed);
"""
_COLUMNS = {"parent_id", "status", "order_id", "filled_qty", "avg_price", "clean_reads",
            "cancel_requested", "protection", "closed", "note", "stop_plan", "filled_epoch", "legs"}

KILL_OFF = {"active": False, "scope": "GLOBAL", "reason": "", "changed_at": None}


def new_client_order_id() -> str:
    """E*TRADE limit: 20 alphanumeric characters, unique per account."""
    return uuid.uuid4().hex[:20]


def today_et(epoch: Optional[float] = None) -> str:
    return dt.datetime.fromtimestamp(time.time() if epoch is None else epoch, EASTERN).date().isoformat()


class SafetyStore:
    def __init__(self, path: Optional[str] = None) -> None:
        self._explicit = path
        self._ready: Optional[str] = None
        self._thread_lock = threading.RLock()
        self._depth = 0
        self._handle: Any = None

    @property
    def path(self) -> str:
        return self._explicit or persistent_sqlite_path(
            "APEX_EXECUTION_SAFETY_DB", "apex_execution_safety.db", migrate_legacy=False)

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        # heal=False: a damaged file must raise, not be replaced by an empty one
        # that would silently switch the kill switch off.
        path = self.path
        conn = connect(path, heal=False)
        try:
            conn.execute("PRAGMA synchronous=FULL")
            if self._ready != path:
                conn.executescript(_SCHEMA)
                have = {r["name"] for r in conn.execute("PRAGMA table_info(execution_orders)")}
                if "filled_epoch" not in have:  # files created before time exits existed
                    conn.execute("ALTER TABLE execution_orders ADD COLUMN filled_epoch REAL")
                self._ready = path
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """One order operation at a time, across threads and overlapping workers."""
        with self._thread_lock:
            if self._depth == 0:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                self._handle = open(self.path + ".lock", "a+")
                if fcntl is not None:
                    fcntl.flock(self._handle, fcntl.LOCK_EX)
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
                if self._depth == 0:
                    handle, self._handle = self._handle, None
                    handle.close()

    # ── key/value ─────────────────────────────────────────────────────────
    def put(self, key: str, value: Any) -> None:
        with self._tx() as conn:
            conn.execute("INSERT INTO safety_kv VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET "
                         "value=excluded.value, updated_epoch=excluded.updated_epoch",
                         (key, json.dumps(value, default=str), time.time()))

    def get(self, key: str, default: Any = None) -> Any:
        with self._tx() as conn:
            row = conn.execute("SELECT value FROM safety_kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def delete(self, key: str) -> None:
        with self._tx() as conn:
            conn.execute("DELETE FROM safety_kv WHERE key=?", (key,))

    def items(self, prefix: str) -> Dict[str, Any]:
        with self._tx() as conn:
            rows = conn.execute("SELECT key,value FROM safety_kv WHERE substr(key,1,?)=?",
                                (len(prefix), prefix)).fetchall()
        return {r["key"][len(prefix):]: json.loads(r["value"]) for r in rows}

    # ── order ledger ──────────────────────────────────────────────────────
    def begin_order(self, *, client_order_id: str, kind: str, quantity: int,
                    legs: Iterable[Mapping[str, Any]], osi: str = "", side: str = "", action: str = "",
                    price_type: str = "LIMIT", limit_price: Optional[float] = None,
                    stop_price: Optional[float] = None, stop_plan: Optional[float] = None,
                    parent_id: Optional[str] = None, status: str = "SENDING", note: str = "") -> None:
        """Written before the request leaves, so a lost reply is never a lost order."""
        now = time.time()
        with self._tx() as conn:
            conn.execute(
                "INSERT INTO execution_orders(client_order_id,parent_id,kind,osi,side,action,quantity,price_type,"
                "limit_price,stop_price,stop_plan,legs,status,note,trade_date,created_epoch,updated_epoch) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (client_order_id, parent_id, kind, osi, side, action, int(quantity), price_type, limit_price,
                 stop_price, stop_plan, json.dumps(list(legs)), status, note[:400], today_et(now), now, now))

    def update_order(self, client_order_id: str, **fields: Any) -> None:
        unknown = set(fields) - _COLUMNS
        if unknown:
            raise ValueError(f"unknown ledger columns {sorted(unknown)}")
        if "note" in fields:
            fields["note"] = str(fields["note"] or "")[:400]
        if "legs" in fields:
            fields["legs"] = json.dumps(fields["legs"])
        sets = ",".join(f"{k}=?" for k in fields)
        with self._tx() as conn:
            conn.execute(f"UPDATE execution_orders SET {sets},updated_epoch=? WHERE client_order_id=?",
                         (*fields.values(), time.time(), client_order_id))

    def orders(self, where: str = "1=1", args: Iterable[Any] = ()) -> List[Dict[str, Any]]:
        with self._tx() as conn:
            rows = conn.execute(f"SELECT * FROM execution_orders WHERE {where} ORDER BY created_epoch, rowid",
                                tuple(args)).fetchall()
        return [{**dict(r), "legs": json.loads(r["legs"])} for r in rows]

    def order(self, client_order_id: str) -> Optional[Dict[str, Any]]:
        rows = self.orders("client_order_id=?", (client_order_id,))
        return rows[0] if rows else None

    def live_orders(self) -> List[Dict[str, Any]]:
        return self.orders("status IN ('SENDING','UNKNOWN','WORKING')")

    def unresolved(self) -> List[Dict[str, Any]]:
        return self.orders("status IN ('SENDING','UNKNOWN')")

    def open_entries(self) -> List[Dict[str, Any]]:
        """Single-contract entries whose contracts APEX must still watch."""
        return self.orders("kind='ENTRY' AND closed=0 AND (filled_qty>0 OR status IN ('SENDING','UNKNOWN','WORKING'))")

    def open_strategies(self) -> List[Dict[str, Any]]:
        """Multi-leg entries that may still hold contracts."""
        return self.orders("kind='STRATEGY' AND closed=0 AND (filled_qty>0 OR status IN ('SENDING','UNKNOWN','WORKING'))")

    def children(self, parent_id: str) -> List[Dict[str, Any]]:
        return self.orders("parent_id=?", (parent_id,))

    def entries_on(self, day: str) -> List[Dict[str, Any]]:
        return self.orders("kind IN ('ENTRY','STRATEGY') AND trade_date=? AND "
                           "status NOT IN ('REJECTED','NOT_SENT','NOT_FOUND') AND "
                           "NOT (status IN ('CANCELED','EXPIRED') AND filled_qty=0)", (day,))

    def last_entry_epoch(self) -> Optional[float]:
        rows = self.entries_on(today_et())
        return max((r["created_epoch"] for r in rows), default=None)


_STORE = SafetyStore()
_PAPER_STORES: Dict[str, SafetyStore] = {}


def store() -> SafetyStore:
    """Kill switch, monitored position and the real order ledger."""
    return _STORE


def paper_trading_enabled() -> bool:
    """Paper mode needs both real-order switches off, so the two can never mix."""
    def on(name: str) -> bool:
        return os.getenv(name, "false").strip().lower() == "true"
    return on("APEX_PAPER_TRADING") and not on("ETRADE_ENABLE_TRADING") and not on("APEX_LIVE_ORDER_ROUTING_ENABLED")


def paper_db_path() -> str:
    return persistent_sqlite_path("APEX_PAPER_DB", "apex_paper_trading.db", migrate_legacy=False)


def paper_ledger() -> SafetyStore:
    path = paper_db_path()
    return _PAPER_STORES.setdefault(path, SafetyStore(path))


def ledger() -> SafetyStore:
    """Orders of the broker in use. Paper orders never enter the real ledger."""
    return paper_ledger() if paper_trading_enabled() else store()


# ── kill switch ───────────────────────────────────────────────────────────
# Set only when a request to switch on could not be saved.
_UNSAVED_KILL: Dict[str, Any] = {}


def kill_switch() -> Dict[str, Any]:
    """Current switch. Unreadable state counts as on (this only blocks entries)."""
    try:
        saved = store().get("kill_switch", dict(KILL_OFF))
    except Exception as exc:
        return {"active": True, "scope": "GLOBAL", "reason": "SAFETY_STATE_UNREADABLE",
                "changed_at": None, "error": type(exc).__name__}
    return dict(_UNSAVED_KILL) if _UNSAVED_KILL and not saved.get("active") else saved


def set_kill_switch(active: bool, reason: str = "MANUAL", scope: str = "GLOBAL") -> Dict[str, Any]:
    if not isinstance(active, bool):
        raise TypeError("kill switch value must be true or false")
    value = {"active": active, "scope": str(scope or "GLOBAL").upper(),
             "reason": str(reason or "MANUAL").upper()[:200],
             "changed_at": dt.datetime.now(dt.timezone.utc).isoformat()}
    try:
        store().put("kill_switch", value)
        _UNSAVED_KILL.clear()
        return {**value, "persisted": True}
    except Exception as exc:
        print(f"KILL SWITCH NOT SAVED: {type(exc).__name__}: {exc}", flush=True)
        if active:
            _UNSAVED_KILL.update(value)
        return {**kill_switch(), "persisted": False}


# ── monitored position ────────────────────────────────────────────────────
# Per-refresh analysis is rebuilt on the next read; it is not worth storing.
_DERIVED = re.compile(r"^phase(1[1-9]|2\d|3\d)_last_|^health_history$")
_LAST_SAVED: Dict[str, str] = {}


def is_scanner_process() -> bool:
    return (os.getenv("APEX_SCANNER_PROCESS", "").strip().lower() in {"1", "true", "yes", "on"}
            or os.path.basename(sys.argv[0] or "") == "scanner_worker.py")


def save_position(position: Mapping[str, Any]) -> bool:
    core = {k: v for k, v in position.items() if not _DERIVED.match(k)}
    text = json.dumps(core, sort_keys=True, default=str)
    if _LAST_SAVED.get(store().path) == text:
        return True
    try:
        store().put("active_position", core)
        _LAST_SAVED[store().path] = text
        return True
    except Exception as exc:
        print(f"active position not saved: {type(exc).__name__}: {exc}", flush=True)
        return False


def load_position(today: Optional[str] = None) -> Dict[str, Any]:
    """Saved position, unless its contract has already expired."""
    from engine.execution.osi import parse
    try:
        position = dict(store().get("active_position", {}) or {})
    except Exception as exc:
        print(f"active position not loaded: {type(exc).__name__}: {exc}", flush=True)
        return {}
    contract = parse(position.get("option_symbol"))
    if contract and contract.expiration < (today or today_et()):
        return {}
    if position:
        position["restored_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    return position
