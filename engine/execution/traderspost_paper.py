"""APEX 69.10.39: isolated, fail-closed TradersPost paper-signal gateway.

Webhook HTTP acceptance is NOT evidence of a broker fill. Independent grading
requires separately supplied, timestamped option bid/ask observations.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import urllib.parse
import urllib.request
import urllib.error
from zoneinfo import ZoneInfo
from engine.options.spxo_contract_lifecycle import execution_blockers
from engine.canonical_market_calendar import rth_open

VERSION = '69.10.39'
ET = ZoneInfo('America/New_York')


def now_utc():
    return datetime.now(timezone.utc)


def database_path():
    return os.getenv('APEX_TRADERSPOST_LEDGER_DB', '/data/apex_traderspost_paper.sqlite3')


def connect(path=None):
    db = sqlite3.connect(str(path or database_path()), timeout=10)
    db.execute('PRAGMA busy_timeout=10000')
    db.execute('''CREATE TABLE IF NOT EXISTS paper_signals (
        signal_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, status TEXT NOT NULL,
        payload_json TEXT NOT NULL, decision_id TEXT NOT NULL, response_code INTEGER,
        response_hash TEXT, error_code TEXT)''')
    db.execute('''CREATE TABLE IF NOT EXISTS paper_quotes (
        signal_id TEXT NOT NULL, role TEXT NOT NULL, observed_at TEXT NOT NULL,
        bid TEXT NOT NULL, ask TEXT NOT NULL, qty INTEGER NOT NULL,
        source TEXT NOT NULL, PRIMARY KEY(signal_id,role))''')
    db.commit()
    return db


def _positive_decimal(value, name):
    try:
        n = Decimal(str(value))
        if not n.is_finite() or n <= 0:
            raise ValueError(name + ' must be positive and finite')
        return n
    except (InvalidOperation, TypeError):
        raise ValueError(name + ' must be a number') from None


def make_signal(request_data, clock=None):
    """Create exact-contract SPX long option opening/exit signal only."""
    d = dict(request_data)
    # Input may contain a root in the option-symbol field even when ticker=SPX.
    # Never silently recast SPXO or AM settlement into SPXW paper 0DTE.
    contract = dict(d.get("contract") or {}) if isinstance(d.get("contract"), dict) else {}
    for key in ("osi_key", "option_symbol", "contract_symbol", "contract_class", "settlement_type", "settlement_reference", "expiration"):
        if key in d and key not in contract:
            contract[key] = d[key]
    blockers = execution_blockers(contract)
    if blockers:
        raise ValueError("CONTRACT_LIFECYCLE_BLOCKED:" + ",".join(blockers))
    when = clock or now_utc()
    if not isinstance(when, datetime) or when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("timezone-aware signal timestamp required")
    # Treat cash-session authorization as server-only; the request cannot override it.
    # The current strategy has stricter 09:35-11:30/11:55 windows.
    if not rth_open(when):
        raise ValueError("SPX_EXCHANGE_SESSION_CLOSED")
    local = when.astimezone(ET)
    # Exit instructions remain available until 11:55 ET for protective flattening.
    minutes = local.hour * 60 + local.minute
    cutoff = 11 * 60 + (55 if d.get('action') == 'exit' else 30)
    if local.weekday() >= 5 or not 9 * 60 + 35 <= minutes <= cutoff:
        raise ValueError('outside weekday paper signal window')
    if d.get('ticker') != 'SPX':
        raise ValueError('SPX index options only')
    side = d.get('option_type')
    if side not in ('call', 'put'):
        raise ValueError('option_type must be call or put')
    action = d.get('action')
    if action not in ('open', 'exit'):
        raise ValueError('action must be open or exit')
    if not isinstance(d.get('decision_id'), str) or not (1 <= len(d['decision_id']) <= 120):
        raise ValueError('canonical decision_id required')
    if d.get('governance_approved') is not True or d.get('human_approved') is not True:
        raise ValueError('canonical governance and human approval required')
    if not isinstance(d.get('expiration'), str) or len(d['expiration']) != 10:
        raise ValueError('explicit ISO expiration required')
    try:
        exp = datetime.strptime(d['expiration'], '%Y-%m-%d').date()
    except ValueError:
        raise ValueError('invalid expiration') from None
    if exp < local.date():
        raise ValueError('expired contract')
    if action == 'open' and exp != local.date():
        raise ValueError('only contracts expiring today may be opened')
    strike = _positive_decimal(d.get('strike'), 'strike')
    premium = _positive_decimal(d.get('ask'), 'ask')
    bid = _positive_decimal(d.get('bid'), 'bid')
    if bid > premium:
        raise ValueError('crossed option market')
    qty = d.get('quantity')
    if type(qty) is not int or not 1 <= qty <= 3:
        raise ValueError('quantity must be 1–3 contracts')
    if action == 'open' and premium * qty * 100 > 1000:
        raise ValueError('initial debit exceeds $1,000')
    identifier = d.get('signal_id')
    if not isinstance(identifier, str) or not (8 <= len(identifier) <= 120) or not all(c.isalnum() or c in '-_.' for c in identifier):
        raise ValueError('stable unique signal_id required')
    # action=exit applies to this strategy's SPX position; avoid opening another direction.
    payload = {'ticker': 'SPX', 'action': 'exit' if action == 'exit' else ('buy' if side == 'call' else 'sell'),
               'expiration': d['expiration'], 'optionType': side,
               'strikePrice': float(strike), 'quantity': qty, 'time': when.isoformat(),
               'signalPrice': float(premium), 'extras': {'apex_signal_id': identifier, 'apex_decision_id': d['decision_id'], 'paper_only': True}}
    return payload


def dispatch(d, *, db_path=None, sender=None, clock=None):
    """No sending unless explicitly armed. Never accept a live-mode override."""
    if os.getenv('APEX_LIVE_ORDER_ROUTING_ENABLED', 'false').lower() == 'true':
        raise ValueError('paper-only mode forbids live E*TRADE order routing')
    if os.getenv('APEX_TRADERSPOST_MODE', 'disabled') != 'paper':
        raise ValueError('paper gateway disabled')
    if os.getenv('APEX_TRADERSPOST_PAPER_CONFIRMED', 'false').lower() != 'true':
        raise ValueError('paper-only subscription not confirmed')
    if os.getenv('APEX_TRADERSPOST_SEND_ENABLED', 'false').lower() != 'true':
        raise ValueError('webhook sends disabled')
    url = os.getenv('APEX_TRADERSPOST_WEBHOOK_URL', '')
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != 'https' or parsed.hostname != 'webhooks.traderspost.io' or not parsed.path.startswith('/trading/webhook/') or len(parsed.path.split('/')) != 5:
        raise ValueError('invalid TradersPost webhook URL')
    # 69.10.40: caller-provided governance assertions do not prove server authority.
    # No trusted canonical decision adapter or confirmed paper broker adapter is
    # wired yet. Prevent ALL real order-like dispatch until both are available.
    raise ValueError('PAPER_EXECUTION_AUTHORITY_NOT_VERIFIED_69_10_40')
    payload = make_signal(d, clock=clock)
    signal_id = d['signal_id']
    with connect(db_path) as db:
        # Limit new entries to three per ET calendar day; count delivery-unknown entries.
        if d['action'] == 'open':
            existing = db.execute('SELECT created_at,payload_json FROM paper_signals').fetchall()
            et_day = (clock or now_utc()).astimezone(ET).date()
            if sum(datetime.fromisoformat(r[0]).astimezone(ET).date() == et_day and
                   json.loads(r[1]).get('action') in ('buy', 'sell') for r in existing) >= 3:
                raise ValueError('daily maximum of 3 paper entries reached')
        try:
            db.execute('INSERT INTO paper_signals(signal_id,created_at,status,payload_json,decision_id) VALUES(?,?,?,?,?)',
                       (signal_id, (clock or now_utc()).isoformat(), 'PENDING', json.dumps(payload, sort_keys=True), d['decision_id']))
            db.commit()
        except sqlite3.IntegrityError:
            return {'signal_id': signal_id, 'status': 'DUPLICATE_SUPPRESSED', 'fill_confirmed': False}
        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'}, method='POST')
            if sender is None:
                with urllib.request.urlopen(req, timeout=5) as response:
                    status_code = response.status
                    body = response.read(8192)
            else:
                status_code, body = sender(req)
            status_code = int(status_code)
            status = 'WEBHOOK_ACCEPTED_UNCONFIRMED' if 200 <= status_code < 300 else 'WEBHOOK_REJECTED'
            db.execute('UPDATE paper_signals SET status=?,response_code=?,response_hash=? WHERE signal_id=?',
                       (status, status_code, hashlib.sha256(body if isinstance(body, bytes) else str(body).encode()).hexdigest(), signal_id))
        except Exception:
            # Network failures can mean the remote request was processed: do not retry automatically.
            status = 'DELIVERY_UNKNOWN'
            db.execute('UPDATE paper_signals SET status=?,error_code=? WHERE signal_id=?', (status, 'DELIVERY_EXCEPTION', signal_id))
        db.commit()
    return {'signal_id': signal_id, 'status': status, 'fill_confirmed': False}


def record_quote(signal_id, role, *, observed_at, bid, ask, quantity, source, db_path=None):
    """Strict external quote evidence; never infer it from TradersPost paper fills."""
    if role not in ('entry', 'exit') or not source or source.lower() in ('traderspost_paper', 'synthetic'):
        raise ValueError('independent external quote source required')
    b, a = _positive_decimal(bid, 'bid'), _positive_decimal(ask, 'ask')
    if b > a or type(quantity) is not int or not 1 <= quantity <= 3:
        raise ValueError('invalid spread or size')
    parsed = datetime.fromisoformat(observed_at.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('timestamp must be timezone aware')
    if parsed > now_utc():
        raise ValueError('future quote')
    with connect(db_path) as db:
        if not db.execute('SELECT 1 FROM paper_signals WHERE signal_id=?', (signal_id,)).fetchone():
            raise ValueError('unknown signal')
        db.execute('INSERT INTO paper_quotes VALUES(?,?,?,?,?,?,?)', (signal_id, role, observed_at, str(b), str(a), quantity, source))
        db.commit()


def grade(signal_id, *, db_path=None, fee_per_contract=Decimal('0.00')):
    with connect(db_path) as db:
        rows = db.execute('SELECT role, observed_at,bid,ask,qty,source FROM paper_quotes WHERE signal_id=?', (signal_id,)).fetchall()
    quotes = {r[0]: r for r in rows}
    if len(quotes) != 2:
        return {'signal_id': signal_id, 'status': 'PENDING_INDEPENDENT_QUOTES', 'missing': [r for r in ('entry','exit') if r not in quotes]}
    entry, exit_ = quotes['entry'], quotes['exit']
    if datetime.fromisoformat(exit_[1].replace('Z','+00:00')) <= datetime.fromisoformat(entry[1].replace('Z','+00:00')):
        raise ValueError('exit precedes entry')
    if entry[4] != exit_[4]:
        raise ValueError('quantity mismatch; partial fills must be reconciled separately')
    # Conservative long-option gross P&L: pay ask, liquidate at bid.
    debit = Decimal(entry[3]) * entry[4] * 100
    credit = Decimal(exit_[2]) * exit_[4] * 100
    fees = _positive_decimal(fee_per_contract, 'fee') * 2 * entry[4] if fee_per_contract else Decimal(0)
    return {'signal_id': signal_id, 'status': 'INDEPENDENT_QUOTE_MODEL', 'actual_fill_verified': False,
            'model': 'long_option_entry_ask_exit_bid', 'entry_debit': float(debit),
            'exit_credit': float(credit), 'estimated_net_pnl': float(credit - debit - fees),
            'fees': float(fees), 'quote_sources': [entry[5], exit_[5]]}


# APEX 69.10.39 paper integration diagnostic patch.
# This probe is deliberately separate from dispatch(), creates no paper_signal rows,
# and hardcodes the documented TradersPost test flag. It cannot be converted to
# an order request through caller-controlled fields.
def readiness():
    """Read-only, redacted deployment readiness report (not approval to trade)."""
    url = os.getenv('APEX_TRADERSPOST_WEBHOOK_URL', '')
    parsed = urllib.parse.urlparse(url)
    webhook_valid = (parsed.scheme == 'https'
                     and parsed.hostname == 'webhooks.traderspost.io'
                     and parsed.port is None
                     and len(parsed.path.split('/')) == 5
                     and parsed.path.startswith('/trading/webhook/')
                     and all(parsed.path.split('/')[3:]))
    flags = {
        'paper_mode': os.getenv('APEX_TRADERSPOST_MODE', 'disabled') == 'paper',
        'paper_account_attested': os.getenv('APEX_TRADERSPOST_PAPER_CONFIRMED', 'false').lower() == 'true',
        'webhook_configured': webhook_valid,
        'operator_token_configured': len(os.getenv('APEX_TRADERSPOST_OPERATOR_TOKEN', '')) >= 24,
        'live_order_routing_disabled': os.getenv('APEX_LIVE_ORDER_ROUTING_ENABLED', 'false').lower() != 'true',
        'send_enabled': os.getenv('APEX_TRADERSPOST_SEND_ENABLED', 'false').lower() == 'true',
    }
    blockers = [k for k,v in flags.items() if not v]
    blockers.extend(['canonical_decision_authority_not_server_verified',
                     'broker_fill_confirmation_unavailable',
                     'position_exit_reconciliation_unverified',
                     'daily_realized_loss_limit_not_enforced'])
    return {'ok': True, 'mode': 'paper' if flags['paper_mode'] else 'disabled',
            'configuration': flags, 'ready_for_unattended_orders': False,
            'blockers': blockers, 'credentials_exposed': False,
            'test_signal_creates_orders': False}


def connectivity_test(*, sender=None):
    """Send ONLY a fixed TradersPost no-order test signal; never dispatch().

    Not market-hours gated because the destination explicitly receives test=True.
    A successful HTTP response is transport acceptance, not a fill or order.
    """
    info = readiness()
    flags = info['configuration']
    required = ('paper_mode', 'paper_account_attested', 'webhook_configured',
                'operator_token_configured', 'live_order_routing_disabled')
    if not all(flags[k] for k in required):
        raise ValueError('paper test gateway configuration not ready')
    if not flags['send_enabled']:
        raise ValueError('webhook sends disabled')
    url = os.environ['APEX_TRADERSPOST_WEBHOOK_URL']
    payload = {'ticker': 'SPX', 'action': 'buy', 'test': True,
               'message': 'APEX 69.10.39 no-order connectivity probe',
               'extras': {'apex_probe': True, 'paper_only': True}}
    req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'),
                                 headers={'Content-Type': 'application/json'}, method='POST')
    try:
        if sender is None:
            with urllib.request.urlopen(req, timeout=5) as response:
                status_code = int(response.status)
        else:
            status_code, _body = sender(req)
            status_code = int(status_code)
    except urllib.error.HTTPError as exc:
        status_code = int(exc.code)
    except Exception:
        return {'ok': False, 'status': 'DELIVERY_UNKNOWN', 'orders_created': False,
                'fill_confirmed': False, 'test': True}
    return {'ok': 200 <= status_code < 300,
            'status': 'TEST_WEBHOOK_ACCEPTED' if 200 <= status_code < 300 else 'TEST_WEBHOOK_REJECTED',
            'http_status': status_code, 'orders_created': False,
            'fill_confirmed': False, 'test': True}


def panel_summary(*, db_path=None, limit=25):
    """Sanitized read-only panel snapshot; no operator token or webhook contents.

    Missing ledger is reported as unavailable, never created as a side effect.
    A webhook receipt never establishes an execution or fill.
    """
    from pathlib import Path
    info = readiness()
    ledger = Path(str(db_path or database_path()))
    recent = []
    ledger_state = 'NOT_INITIALIZED'
    if ledger.is_file():
        try:
            with sqlite3.connect(f'file:{ledger}?mode=ro', uri=True, timeout=2) as db:
                rows = db.execute(
                    'SELECT signal_id, created_at, status, response_code, error_code '
                    'FROM paper_signals ORDER BY created_at DESC LIMIT ?',
                    (min(50, max(1, int(limit))),)
                ).fetchall()
            recent = [dict(signal_id=str(row[0]), created_at=row[1], status=row[2],
                           http_status=row[3], error_code=row[4], fill_confirmed=False)
                      for row in rows]
            ledger_state = 'AVAILABLE'
        except (sqlite3.Error, OSError, ValueError):
            ledger_state = 'UNAVAILABLE'
    from engine.execution.paper_execution_foundation import snapshot
    foundation = snapshot(db_path=db_path)
    return dict(ok=True, mode=info['mode'], configuration=info['configuration'], foundation=foundation,
                blockers=info['blockers'],
                ready_for_unattended_orders=False,
                fill_confirmation_supported=False,
                ledger_state=ledger_state, recent_signals=recent,
                credentials_exposed=False,
                paper_performance_state='UNVERIFIED_NO_BROKER_FILL_RECONCILIATION')
