"""Freeze each Lab plan on its own date; evaluate only the following sessions."""
import json
from opportunity_lab import find_opportunities
from opportunity_validation import CONFIRM_DAYS, follow_close


def action_index(official, sources, basis, remembered=None):
    """Index positive matches only. A missing event is not a clean bill of health."""
    def lookup(stock, origin, end):
        market, code = stock["market"], stock["code"]
        source = sources.get(market, {})
        gaps = [window["start"] for window in source.get("errors", [])
                if window["start"] <= end and window["end"] > origin]
        _, splits, valid = basis.get(code, ({}, set(), False))
        events = {d:kind for d,kind in (remembered or {}).get(market+":"+code, {}).items()
                  if origin < d <= end}
        for (symbol, day), row in official.get(market, {}).items():
            if symbol == code and origin < day <= end:
                events[day] = row.get("kind") or "除權息"
        for day in splits:
            if origin < day <= end:
                events[day] = "分割／合併"
        # A later outage must not bring an already closed plan back to life.
        if not source.get("parsed_windows") or not valid:
            gaps.append(origin)
        return events, min(gaps, default=None)
    return lookup


def pending(routes):
    return [item for item in routes
            if not item["is_confirmed"] and item["execution_plan"]["target"] is not None]


def advance(item, prior, future, rebuilt, events=None, gap_from=None, on_close=None):
    """Return only plans still pending or first confirmed on the report date."""
    if not 1 <= len(future) <= CONFIRM_DAYS:
        return None
    volumes = [float(b[5]) for b in prior[-20:]]
    prev = float(prior[-1][4])
    pullback = item["state"] == "等待回踩"
    touch = None
    for i, b in enumerate(future, 1):
        incomplete = bool(gap_from and b[0] >= gap_from)
        # Check before the day's low/close. Do not resurrect a plan that
        # already failed or confirmed on a session before the event.
        event = min((d for d in events or {} if d <= b[0]), default=None)
        if event:
            return dict(item, origin=prior[-1][0], touched=touch, rebuilt=rebuilt,
                        elapsed=len(future), is_confirmed=False, action_day=event,
                        action_kind=events[event], incomplete=incomplete)
        result, touched = follow_close(item["execution_plan"], pullback,
                                       touch is not None, b, prev, volumes)
        # Don't commit a price-driven change on an unverifiable basis. This is
        # NOT an event: re-evaluate from the frozen plan when evidence returns.
        if incomplete and (result != "pending" or (touched and not touch)):
            # A gap must not erase a known later event from the plan's history.
            known = min((d for d in events or {} if d <= future[-1][0]), default=None)
            if known:
                return dict(item, origin=prior[-1][0], touched=touch, rebuilt=rebuilt,
                            elapsed=len(future), is_confirmed=False, action_day=known,
                            action_kind=events[known], incomplete=True)
            return dict(item, origin=prior[-1][0], touched=touch, rebuilt=rebuilt,
                        elapsed=len(future), is_confirmed=False, incomplete=True,
                        gap_day=b[0], gap_reason={"confirmed":"收盤確認",
                        "invalidated":"觸及失敗線", "pending":"首次回踩"}[result])
        if result in ("invalidated", "confirmed") and on_close:
            on_close(b[0], result)
        if result == "invalidated" or (result == "confirmed" and i < len(future)):
            return None
        if touched and not touch:
            touch = b[0]
        volumes.append(float(b[5]))
        prev = float(b[4])
    if result == "pending" and len(future) == CONFIRM_DAYS:
        if on_close:
            on_close(future[-1][0], "expired_unconfirmed")
        return None
    return dict(item, origin=prior[-1][0], touched=touch, rebuilt=rebuilt,
                elapsed=len(future), pullback=pullback, incomplete=incomplete,
                is_confirmed=result == "confirmed")


def plan_key(key, day, item):
    # Score, rebuilding and order can change without changing the actual plan.
    return json.dumps([key, day, item["setup"], item["state"], item["execution_plan"]],
                      sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def volume_holds(stock, dates, history, closed, actions, end, missing):
    """Only saved plans: partial bars must never reach advance() or indicators."""
    key = stock["market"] + ":" + stock["code"]
    live = []
    for elapsed, day in enumerate(reversed(dates[-CONFIRM_DAYS:]), 1):
        routes = history.get(day, {}).get("lab_origins", {}).get("plans", {}).get(key, [])
        for item in routes:
            identity = plan_key(key, day, item)
            if identity in closed or any(identity in history.get(s, {}).get("closed", {})
                                         for s in dates if s > day):
                continue
            events, _ = actions(stock, day, end) if actions else ({}, day)
            for session in dates:
                for d, kind in history.get(session, {}).get("events", {}).get(key, {}).items():
                    if day < d <= end:
                        events.setdefault(d, kind)
            event = min(events, default=None)
            p = item["execution_plan"]
            live.append(dict(source="交易機會", setup=item["setup"], stage="review",
                             label="成交量待核", origin=day, elapsed=elapsed, rebuilt=False,
                             action="、".join(missing)+" 缺成交量，暫停判定"+
                                    (f"；{event} 另有公司行動待核" if event else ""),
                             action_day=event, action_kind=events.get(event), missing_volume=missing,
                             reference=p["reference"], stop=p["stop"], opening=None,
                             close_rr=None, risk_atr=None))
    return live


def follow(stock, bars, dates, history, eligible_at, actions=None, closed=None):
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
        if not routes:
            continue
        events, gap_from = actions(stock, day, bars[-1][0]) if actions else ({}, day)
        for session in dates[len(dates)-offset+1:]:
            for d, kind in history.get(session, {}).get("events", {}).get(key, {}).items():
                if day < d <= bars[-1][0]:
                    events.setdefault(d, kind)
        for item in routes:
            identity = plan_key(key, day, item)
            if any(identity in history.get(session, {}).get("closed", {})
                   for session in dates[len(dates)-offset+1:]):
                continue
            # Re-run the current close for a same-day confirmed signal. Never
            # promote an outage to a confirmation or revive a prior failure.
            prior_close = (closed or {}).get(identity)
            if prior_close and prior_close["day"] < bars[-1][0]:
                continue
            same_bars = prior_close and prior_close.get("bars") == future
            if same_bars and prior_close["reason"] == "invalidated" and not events:
                continue
            if prior_close:
                closed.pop(identity)

            def finish(when, reason):
                if closed is not None:
                    closed[identity] = {"day":when, "reason":reason, "bars":future}

            # Reuse a verified same-day close only for the identical frozen
            # route. A positive event still takes priority over cached evidence.
            verified = same_bars and prior_close["reason"] in ("confirmed", "expired_unconfirmed")
            active = advance(item, prior, future, rebuilt, events, None if verified else gap_from, finish)
            if active and verified and gap_from:
                active["incomplete"] = True
            if active:
                if offset == CONFIRM_DAYS and not active["is_confirmed"]:
                    finish(future[-1][0], "expired_event_review" if active.get("action_day")
                           else "expired_source_review")
                live.append(active)
    return live
