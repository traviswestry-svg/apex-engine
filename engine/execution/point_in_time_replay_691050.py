"""Offline long-SPXW quote replay: executable-price *simulation*, never a broker fill."""
from datetime import timedelta
from engine.point_in_time_691050 import timestamp
from engine.execution.osi import parse
from engine.execution.safety_policy_691050 import SafetyPolicy, ET, number

def replay(*, contract_osi, signal_at, quotes, stop, target, fee_per_side,
           daily_realized_pnl, reserved_exposure, trades_today, open_positions):
    def blocked(reason):
        return {"status": reason, "simulated_only": True, "realized_pnl": None, "execution_authority": False}
    contract, start = parse(contract_osi), timestamp(signal_at)
    stop, target, fee = map(number, (stop, target, fee_per_side))
    if not contract or contract.root != "SPXW" or start is None or contract.expiration != start.astimezone(ET).date().isoformat():
        return blocked("INVALID_CONTRACT_OR_CLOCK")
    if None in (stop,target,fee) or not 0 < stop < target or fee < 0:
        return blocked("INVALID_PRICE_OR_COST")
    from engine.canonical_market_calendar import rth_open
    local = start.astimezone(ET)
    if not rth_open(start) or not 575 <= local.hour*60+local.minute < 690:
        return blocked("ENTRY_WINDOW_CLOSED")
    valid = []
    for row in quotes:
        if parse(row.get("osi")) != contract:
            continue
        t, arrival = timestamp(row.get("event_at")), timestamp(row.get("received_at"))
        bid, ask, bs, az = [number(row.get(k)) for k in ("bid","ask","bid_size","ask_size")]
        if t is None or arrival is None or not start <= t <= arrival or (arrival-t).total_seconds() > 2:
            continue
        if None in (bid,ask,bs,az) or not 0 < bid <= ask or bs < 1 or az < 1:
            continue
        valid.append((arrival,t,bid,ask))
    valid.sort()
    # Ambiguous events with the same arrival time are not ordered by price.
    if len({x[0] for x in valid}) != len(valid):
        return blocked("AMBIGUOUS_QUOTE_ORDER")
    if not valid or valid[0][0]>start+timedelta(seconds=20):
        return blocked("NO_ENTRY_QUOTE")
    fill_at,_,bid,entry = valid[0]
    if not stop < entry < target:
        return blocked("INVALID_BRACKET")
    try:
        policy = SafetyPolicy.from_env()
        reasons = policy.budget(proposed=entry*100+fee*2, daily_realized_pnl=daily_realized_pnl,
                                reserved_exposure=reserved_exposure, trades_today=trades_today, open_positions=open_positions)
    except ValueError:
        return blocked("INVALID_POLICY")
    if reasons:
        return blocked(reasons[0])
    deadline = fill_at+timedelta(seconds=policy.max_hold_seconds)
    previous_arrival, previous_event = fill_at, valid[0][1]
    for arrival,event,bid,ask in valid[1:]:
        if arrival > deadline + timedelta(seconds=5):
            return blocked("EXIT_LIQUIDITY_UNVERIFIED")
        if event <= previous_event or (arrival-previous_arrival).total_seconds() > 15:
            return blocked("QUOTE_PATH_GAP_OR_OUT_OF_ORDER")
        previous_arrival, previous_event = arrival,event
        due = arrival>=deadline
        if due and arrival>deadline+timedelta(seconds=5):
            return blocked("EXIT_LIQUIDITY_UNVERIFIED")
        reason = "TIME" if due else "STOP" if bid<=stop else "TARGET" if bid>=target else None
        if reason:
            return {"status":"SIMULATED_CLOSED","reason":reason,"entry_at":fill_at.isoformat(),
                    "exit_at":arrival.isoformat(),"entry_ask":str(entry),"exit_bid":str(bid),
                    "simulated_pnl":str((bid-entry)*100-fee*2),"realized_pnl":None,
                    "simulated_only":True,"execution_authority":False}
    return blocked("EXIT_LIQUIDITY_UNVERIFIED")
