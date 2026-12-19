"""Freeze each Lab plan on its own date; evaluate only the following sessions."""
from opportunity_lab import find_opportunities
from opportunity_validation import CONFIRM_DAYS, follow_close


def pending(routes):
    return [item for item in routes
            if not item["is_confirmed"] and item["execution_plan"]["target"] is not None]


def advance(item, prior, future, rebuilt):
    """Return only plans still pending or first confirmed on the report date."""
    if not 1 <= len(future) <= CONFIRM_DAYS:
        return None
    volumes = [float(b[5]) for b in prior[-20:]]
    prev = float(prior[-1][4])
    pullback = item["state"] == "等待回踩"
    touch = None
    for i, b in enumerate(future, 1):
        result, touched = follow_close(item["execution_plan"], pullback,
                                       touch is not None, b, prev, volumes)
        if result == "invalidated" or (result == "confirmed" and i < len(future)):
            return None
        if touched and not touch:
            touch = b[0]
        volumes.append(float(b[5]))
        prev = float(b[4])
    if result == "pending" and len(future) == CONFIRM_DAYS:
        return None
    return dict(item, origin=prior[-1][0], touched=touch, rebuilt=rebuilt,
                elapsed=len(future), pullback=pullback,
                is_confirmed=result == "confirmed")


def follow(stock, bars, dates, history, eligible_at):
    if eligible_at is None:
        return []
    live = []
    for offset, day in enumerate(reversed(dates[-CONFIRM_DAYS:]), 1):
        if len(bars) < offset + 21 or bars[-offset-1][0] != day:
            continue
        prior, future = bars[:-offset], bars[-offset:]
        if [b[0] for b in future[:-1]] != dates[len(dates)-offset+1:]:
            continue
        key = stock["market"] + ":" + stock["code"]
        stored = history.get(day, {}).get("lab_origins")
        if stored is not None and stock["market"] in stored["markets"]:
            routes = stored["plans"].get(key, [])
            rebuilt = False
        else:
            # Cold start or missed build: no data from after day enters identification.
            if len(prior) < 70 or not eligible_at(stock, prior):
                continue
            o, h, l, c, v = prior[-1][1:]
            past = dict(stock, date=day, open=o, high=h, low=l, close=c, volume=v)
            routes = []
            find_opportunities(past, prior, routes=routes)
            routes = pending(routes)
            rebuilt = True
        for item in routes:
            active = advance(item, prior, future, rebuilt)
            if active:
                live.append(active)
    return live
