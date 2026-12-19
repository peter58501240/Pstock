"""Published daily watch ranking. Signal checks never contribute to the rank."""
from collections import Counter
from statistics import mean

import opportunity_lab as lab
import swing_benchmark as swing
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


def describe_plan(item, is_swing, price, atr):
    p = item if is_swing else item["execution_plan"]
    reference = price if is_swing else p["reference"]
    stop, target = p["stop"], p["target"]
    confirmed = item["ready"] if is_swing else item["is_confirmed"]
    state = item["state"]
    level = reference if state == "等待回踩" else p["trigger"]
    near = (not confirmed and state in ("等待回踩", "等待觸發", "等待收盤確認")
            and stop < price and abs(level-price) <= min(atr, .03*price))
    if confirmed:
        action = "次日複核價格與風控"
    elif state == "等待回踩":
        action = f"等回踩 {level:.2f} 守穩"
    elif state in ("等待觸發", "等待收盤確認"):
        action = f"看 {level:.2f} 附近量價確認"
    else:
        action = item["action"]

    def rr(entry):
        if target is not None and entry > stop and target > entry:
            return round((target-entry)/(entry-stop), 2)
        return None

    return dict(source="日線波段" if is_swing else "交易機會",
                setup=item["setup"], state=state, action=action,
                stage="confirmed" if confirmed else "near" if near else "wait",
                trigger=p["trigger"], stop=stop, reference=reference, target=target,
                ceiling=p["cap"] if is_swing else p["ceiling"],
                risk_atr=round((price-stop)/atr, 2) if atr else None,
                rr=rr(reference), close_rr=rr(price))


def classify(x, s, l, rejected):
    plans = [describe_plan(item, is_swing, x["close"], x["atr"])
             for item, is_swing in ((s, True), (l, False)) if item]
    plans.sort(key=lambda p: ("confirmed", "near", "wait").index(p["stage"]))
    x["plans"] = plans
    x["stage"] = plans[0]["stage"] if plans else "wait"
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
    if not l:
        reasons.add("機會未形成計畫")
        reasons.update(r.split("：")[-1] for r in rejected)
    elif not l["is_confirmed"]:
        reasons.add("機會：" + l["state"])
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


def build(inputs, day, calendar, snapshots):
    # Never compare to the future, an earlier build of today, or a stale session.
    dates = sorted({d for d in calendar if d < day})[-9:]
    history = {d: snapshots[d] for d in dates if d in snapshots}
    previous = history.get(dates[-1], {}).get("tracked", {}) if dates else {}
    rows = []
    blocked = Counter()
    for stock, bars in inputs:
        if len(bars) < 70 or bars[-1][0] != day:
            continue
        x = features(stock, bars)
        diagnostic = []
        s = swing.identify(stock, bars, diagnostic=diagnostic)
        l, rejected = lab.find_opportunities(stock, bars)
        reasons = classify(x, s, l, rejected)
        if x["stage"] != "confirmed":
            blocked.update(sorted(reasons.union(diagnostic)))
        rows.append(x)
    rank(rows)
    tracked = {x["code"]: track(x, previous) for x in rows}
    states = Counter(x["stage"] for x in rows)
    top = rows[:50]
    # A confirmed setup outside the visible top 50 must still be discoverable.
    signals = [x for x in rows if x["stage"] == "confirmed"]
    nearby = [x for x in rows if x["stage"] == "near"]
    summary = dict(day=day, pool=len(rows), confirmed=len(signals), near=states["near"],
                   above=sum(x["above"] for x in rows), up=sum(x["rising"] for x in rows),
                   down=sum(x["falling"] for x in rows),
                   both_missing=sum(not x["plans"] for x in rows),
                   volume=sum(x["volume"] for x in rows), blocked=dict(blocked.most_common()))
    history[day] = dict(summary=summary, tracked=tracked)
    return dict(version=1, candidates=top, signals=signals, nearby=nearby,
                sessions=[h["summary"] for h in history.values()]), history
