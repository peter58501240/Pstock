"""Published daily watch ranking. Signal checks never contribute to the rank."""
from collections import Counter
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from statistics import mean

import opportunity_lab as lab
import swing_benchmark as swing
import plan_tracker
from opportunity_validation import SLIP
from trade_quality import atr14


def features(stock, bars):
    c = [float(b[4]) for b in bars[-70:]]
    lows = [float(b[3]) for b in bars[-15:]]
    v = [float(b[5]) for b in bars[-21:]]
    price = c[-1]
    atr = atr14(bars) or 0
    scale = atr or price
    ma20 = mean(c[-20:])
    ma10 = mean(c[-10:])
    low = min(lows[-5:])
    old_low = min(lows[:-5])
    slope = ma20 - mean(c[-25:-5])
    # Four independent, bounded contributions. No points for confirmation,
    # stop distance, reward/risk, or being close to the order price.
    def scaled(delta):
        return max(0, min(25, 12.5 * (1 + delta / scale)))

    up = sum(v[i] for i in range(-20, 0) if c[i] > c[i-1])
    down = sum(v[i] for i in range(-20, 0) if c[i] < c[i-1])
    # One capped extension penalty. Never stack two moving-average penalties.
    extension = max(0, price - min(ma10*1.07, ma20*1.08))
    crossed = c[-2] < mean(c[-21:-1])
    today = ("站回月線" if crossed and price >= ma20 else
             "跌破月線" if not crossed and price < ma20 else
             "收越前五日高點" if price > max(float(b[2]) for b in bars[-6:-1]) else
             "跌破前五日低點" if price < min(lows[-6:-1]) else "")
    return dict(code=stock["code"], name=stock["name"], market=stock["market"],
                heat=round(min(10, 5*extension/scale), 2), today=today,
                close=price, change=round(100*(price/c[-2]-1), 2),
                above=price >= ma20, rising=price > c[-2],
                falling=price < c[-2], volume=v[-1], atr=atr,
                ret=price/c[-21]-1, low=low,
                trend=scaled(slope), base=scaled(low-old_low),
                flow=25*up/(up+down) if up+down else 12.5,
                structure="低點墊高" if low > old_low else "低點持平" if low == old_low else "低點下移",
                direction="月線上揚" if slope > 0 else "月線走平" if slope == 0 else "月線下彎",
                position="乖離偏高" if price > min(ma10*1.07, ma20*1.08)
                         else "月線下方" if price < ma20 else "月線之上")


def rank(rows):
    # Midranks give tied returns identical scores, independent of ticker order.
    counts = Counter(x["ret"] for x in rows)
    relative = {}
    seen = 0
    for ret, count in sorted(counts.items()):
        relative[ret] = 25*(seen + count/2)/len(rows)
        seen += count
    for x in rows:
        x["rs"] = relative[x["ret"]]
        x["parts"] = [round(x[k], 2) for k in ("trend", "base", "rs", "flow")]
        x["raw"] = round(sum(x["parts"]), 2)
        x["score"] = round(x["raw"] - x["heat"], 2)
    for i, x in enumerate(sorted(rows, key=lambda x: (-x["raw"], x["code"])), 1):
        x["raw_rank"] = i
    rows.sort(key=lambda x: (-x["score"], x["code"]))
    for i, x in enumerate(rows, 1):
        x["rank"] = i


def open_range(floor, cap, strict):
    """Ordinary stock ticks. Floor applies to the open, cap to the slipped price."""
    def tick(price):
        for bound, step in ((10, "0.01"), (50, "0.05"), (100, "0.1"),
                            (500, "0.5"), (1000, "1")):
            if price < bound:
                return Decimal(step)
        return Decimal(5)
    lower = Decimal(str(floor))
    upper = Decimal(str(cap)) / (1 + Decimal(str(SLIP)))
    lo = (lower / tick(lower)).to_integral_value(rounding=ROUND_CEILING) * tick(lower)
    if strict and lo == lower:
        lo += tick(lo)
    hi = (upper / tick(upper)).to_integral_value(rounding=ROUND_FLOOR) * tick(upper)
    return [float(lo), float(hi)] if lo <= hi else []


def describe_plan(item, is_swing, price, atr, bars):
    p = item if is_swing else item["execution_plan"]
    reference = price if is_swing else p["reference"]
    stop, target = p["stop"], p["target"]
    confirmed = item["ready"] if is_swing else item["is_confirmed"]
    state = item["state"]
    pullback = state == "等待回踩"
    level = reference if pullback else p["trigger"]
    cap = p["cap"] if is_swing else p["ceiling"]
    floor = p["floor"] if is_swing else p["support"] if pullback else p["trigger"]
    breakout = not pullback and (not is_swing or item["setup"] != "趨勢回踩")
    if breakout:
        floor = max(floor, p["trigger"])
    no_room = floor*(1+SLIP) > cap or (breakout and level*(1+SLIP) >= cap)
    review = item.get("action_day") or item.get("gap_day")
    opening = open_range(floor, cap, not is_swing and breakout) if confirmed and not review else None
    above_cap = price > cap
    near = (not confirmed and not no_room and state in ("等待回踩", "等待觸發", "等待收盤確認")
            and stop < price and abs(level-price) <= min(atr, .03*price))
    if no_room:
        label = "風控不符"
        action = f"進場下限 {floor:.3f} 計入滑價後無可行區間，上限 {cap:.3f}"
    elif confirmed:
        label = "回踩已確認" if pullback else "跨日確認" if item.get("origin") else "收盤確認"
        if not opening:
            action = "收盤確認，但原風控區間無有效開盤價位"
        elif above_cap:
            action = f"收盤已超出原風控上限 {cap:.3f}，次日開盤須重核"
        elif price > opening[1]:
            action = "按收盤價計入滑價會超限，次日開盤須重核"
        elif price < opening[0]:
            action = "收盤未達原開盤下限，次日開盤須重核"
        else:
            action = f"次日開盤須重核，含滑價上限 {cap:.3f}"
    elif pullback:
        label = "等待轉強" if item.get("touched") else "等待回踩"
        action = (f"已回踩，等收紅轉強並守住 {p['support']:.2f}" if item.get("touched")
                  else f"等縮量回踩 {level:.2f} 並止跌")
    elif state in ("等待觸發", "等待收盤確認"):
        only = item.get("only_breakout", False)
        if not is_swing:
            vol = float(bars[-1][5])
            vr = vol / max(1, mean(float(b[5]) for b in bars[-21:-1]))
            opened, prev = float(bars[-1][1]), float(bars[-2][4])
            if item.get("origin"):
                other = price > max(prev, opened) and vr >= p["volume_floor"]
            elif item["setup"] == "強勢平台整理":
                other = price > prev and vr >= 1.1
            elif item["setup"] == "強勢支撐回踩":
                other = price > opened and price >= mean(float(b[4]) for b in bars[-10:])
            else:
                other = item["setup"] == "初期止跌轉強" and price > opened and vr >= .9
            only = (price <= level and vol >= 700000 and vol*price >= 20000000
                    and other and target is not None)
        label = "僅差突破" if only else "等待轉強"
        action = (f"等收盤突破 {level:.2f}" if only else
                  f"等回踩轉強，觀察 {level:.2f} 或收復五日線" if not breakout else
                  f"看 {level:.2f} 附近量價確認")
    else:
        label = state
        action = item["action"]
    if not is_swing and item["setup"] == "低位收斂觀察" and not item.get("origin") and not no_room:
        near = False
        label, action = "等待轉強", "收斂觀察，尚未確認轉強"
    if not is_swing and target is None and not no_room:
        near = False
        label, action = "風控待核", "壓力未知，無法核對盈虧比"
    if item.get("gap_day"):
        label = "事件來源待核"
        action = f"{review} {item['gap_reason']}涉及未核實價位，事件來源待核"
    elif review:
        label = "公司行動待核"
        action = f"{review} {item['action_kind']}，原價位待核，暫停判定"

    def rr(entry):
        if target is not None and entry > stop and target > entry:
            return round((target-entry)/(entry-stop), 2)
        return None

    return dict(source="日線波段" if is_swing else "交易機會",
                setup=item["setup"], state=label if review else "收盤確認" if confirmed else state, action=action,
                label=label, pullback=pullback, support=p["support"], origin=item.get("origin"),
                touched=item.get("touched"), rebuilt=item.get("rebuilt", False),
                stage="review" if review else "blocked" if no_room else "confirmed" if confirmed else "near" if near else "wait",
                elapsed=item.get("elapsed"), incomplete=item.get("incomplete", False),
                action_day=item.get("action_day"), action_kind=item.get("action_kind"),
                gap_day=item.get("gap_day"), opening=opening, slip_pct=SLIP*100,
                above_cap=above_cap if not review else None,
                reference_gap_pct=None if review else round(100*(price/reference-1), 2),
                stop_gap_pct=None if review else round(100*(price-stop)/price, 2),
                trigger=p["trigger"], stop=stop, reference=reference, target=target,
                ceiling=p["cap"] if is_swing else p["ceiling"],
                risk_atr=round((price-stop)/atr, 2) if atr and not review else None,
                rr=rr(reference), close_rr=None if review else rr(price))


def classify(x, s, routes, rejected, bars):
    plans = [describe_plan(item, item is s, x["close"], x["atr"], bars)
             for item in ([s] if s else []) + routes]
    plans.sort(key=lambda p: (("confirmed", "near", "wait", "review", "blocked").index(p["stage"]),
                              p["label"] != "僅差突破", not p["origin"]))
    x["plans"] = plans
    x["stage"] = plans[0]["stage"] if plans and plans[0]["stage"] in ("near", "confirmed") else "wait"
    x["needs_review"] = any(p["stage"] == "review" for p in plans)
    x["reason"] = x["structure"] + "・" + x["direction"]
    if plans:
        x["next"] = plans[0]["action"]
        x["invalid"] = plans[0]["stop"]
    else:
        x["next"] = ("等乖離收斂" if x["position"] == "乖離偏高"
                     else "等收復月線" if not x["above"] else "等回踩守穩或放量突破")
        x["invalid"] = x["low"]
    # Distinguish rejected Lab routes from complete absence of a setup.
    reasons = set()
    if not s:
        reasons.add("波段未形成計畫")
    elif not s["ready"]:
        reasons.add("波段待收盤確認")
    if any(p["stage"] == "blocked" for p in plans):
        reasons.add("風控無可行區間")
    if not routes:
        reasons.add("機會未形成計畫")
        reasons.update(r.split("：")[-1] for r in rejected)
    else:
        reasons.update("機會：" + p["label"] for p in plans if p["source"] == "交易機會")
    return reasons


def track(x, previous):
    """Compare observations, not fills. A re-run of the same day is not a new event."""
    key = x["code"]
    setup = [[p["source"], p["setup"], p["stage"]] for p in x["plans"]]
    signature = [x["structure"], x["direction"], x["position"], setup]
    old = previous.get(key)
    if not old:
        label = "首次追蹤" if previous else "尚無前次紀錄"
    elif old["stage"] != x["stage"]:
        label = {"near": "轉為接近", "confirmed": "新確認", "wait": "轉為等待"}[x["stage"]]
    elif signature != old["signature"]:
        label = "型態變化"
    elif x["rank"] <= 5 < old["rank"]:
        label = "新進前五"
    else:
        label = "延續觀察"
    x["update"] = label
    return {"signature": signature, "stage": x["stage"], "rank": x["rank"]}


def annotate_notices(x, notices):
    """Display only: never change ranking, the frozen plan or the close signal."""
    if notices is None:
        return
    market = notices["markets"].get(x["market"], {})
    sessions = notices["sessions"]
    event = market.get("dates", {}).get(x["code"])
    x["notice_asof"] = notices["observed_at"]
    conflict = x["code"] in notices.get("conflicts", [])
    x["notice_checked"] = bool(market.get("ok") and sessions and not conflict)
    if conflict:
        x["notice_conflict"] = True
        event = None
    if event:
        x["notice_day"] = event
    if x["stage"] == "confirmed" and (conflict or (event and event == sessions[0])):
        x["open_review"] = True
        for p in x["plans"]:
            if p["stage"] == "confirmed":
                p["opening"] = None
                p["action"] = ("收盤已超出原風控上限，" if p.get("above_cap") else "") + "保留收盤確認，原開盤區間待核，不可依原計畫掛單"
        x["next"] = x["plans"][0]["action"]


def build(inputs, day, calendar, snapshots, *, eligible_at=None, follow_only=(), actions=None,
          notices=None, volume_review=()):
    # Never compare to the future, an earlier build of today, or a stale session.
    dates = sorted({d for d in calendar if d < day})[-9:]
    history = {d: snapshots[d] for d in dates if d in snapshots}
    closed = dict(snapshots.get(day, {}).get("closed", {}))
    previous = history.get(dates[-1], {}).get("tracked", {}) if dates else {}
    rows = []
    blocked = Counter()
    origins = {"markets": sorted({st["market"] for st, _ in inputs}), "plans": {}}
    for stock, bars in inputs:
        if len(bars) < 70 or bars[-1][0] != day:
            continue
        x = features(stock, bars)
        diagnostic = []
        s = swing.identify(stock, bars, diagnostic=diagnostic)
        routes = []
        _, rejected = lab.find_opportunities(stock, bars, routes=routes)
        pending = plan_tracker.pending(routes)
        if pending:
            origins["plans"][stock["market"] + ":" + stock["code"]] = pending
        routes.extend(plan_tracker.follow(stock, bars, dates, history, eligible_at, actions, closed))
        reasons = classify(x, s, routes, rejected, bars)
        annotate_notices(x, notices)
        if x["stage"] != "confirmed":
            blocked.update(sorted(reasons.union(diagnostic)))
        rows.append(x)
    rank(rows)
    tracked = {x["code"]: track(x, previous) for x in rows}
    top = rows[:50]
    # A confirmed setup outside the visible top 50 must still be discoverable.
    signals = [x for x in rows if x["stage"] == "confirmed"]
    nearby = [x for x in rows if x["stage"] == "near"]
    tracking = [x for x in rows if (x["plans"] and (x.get("notice_day") or x.get("notice_conflict")))
                or any(p["origin"] or p["stage"] == "blocked" for p in x["plans"])]
    for stock, bars in follow_only:
        carried = plan_tracker.follow(stock, bars, dates, history, eligible_at, actions, closed)
        if not carried:
            continue
        x = features(stock, bars)
        classify(x, None, carried, [], bars)
        annotate_notices(x, notices)
        x.update(rank=None, update="今日未入掃描池")
        tracking.append(x)
        if x["stage"] == "confirmed":
            signals.append(x)
        elif x["stage"] == "near":
            nearby.append(x)
    for stock, missing in volume_review:
        holds = plan_tracker.volume_holds(stock, dates, history, closed, actions, day, missing)
        if not holds:
            continue
        x = dict(code=stock["code"], name=stock["name"], market=stock["market"],
                 close=stock["close"], stage="wait", rank=None, plans=holds, needs_review=True,
                 position="成交量待核", reason="只追蹤原計畫，不列入排名", next=holds[0]["action"],
                 volume_pending=True)
        annotate_notices(x, notices)
        tracking.append(x)
    summary = dict(day=day, pool=len(rows), confirmed=len(signals), near=len(nearby),
                   above=sum(x["above"] for x in rows), up=sum(x["rising"] for x in rows),
                   down=sum(x["falling"] for x in rows),
                   both_missing=sum(not x["plans"] for x in rows),
                   volume=sum(x["volume"] for x in rows), blocked=dict(blocked.most_common()))
    events = {}
    for x in tracking:
        for plan in x["plans"]:
            if plan["action_day"]:
                key = x["market"] + ":" + x["code"]
                events.setdefault(key, {})[plan["action_day"]] = plan["action_kind"]
    summary["closed_reasons"] = dict(Counter(record["reason"] for record in closed.values()))
    history[day] = dict(summary=summary, tracked=tracked, lab_origins=origins, events=events, closed=closed)
    return dict(version=1, candidates=top, signals=signals, nearby=nearby, tracking=tracking,
                sessions=[h["summary"] for h in history.values()]), history
