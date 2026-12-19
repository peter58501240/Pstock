"""Independent opportunity research; no change to production ABC or original strategy.
All decisions use bars ending at the signal close. Proposed prices are conditional,
not orders. Thresholds are exploratory, not optimized to a desired daily count.
"""
from collections import Counter
from math import isfinite
from statistics import mean
from trade_quality import atr14, overhead_resistance, confirmed_pivot_lows
from history_integrity import recent_continuous_history, valid_bar

VERSION = "opportunity_lab_v1"
MAX_NAMES = 10


def old_diagnostics(items):
    """Non-exclusive reasons: reveal overlap instead of just the first veto."""
    counts = {}
    for group in "ABC":
        rows = [x for x in items if x.get("group") == group]
        flags = Counter()
        first = Counter()
        for x in rows:
            first[x.get("entry_gate_reason") or x.get("quality_state") or "未分類"] += 1
            d20, d10 = x.get("dist_ma20"), x.get("dist_ma10")
            sp, rr = x.get("stop_pct"), x.get("rr")
            if (d20 is not None and d20 > 8) or (d10 is not None and d10 > 7):
                flags["均線正乖離過大"] += 1
            if sp is None or not 0 < sp <= 8:
                flags["停損無效或超過8%"] += 1
            if rr is None:
                flags["上方壓力未知"] += 1
            elif rr < 2:
                flags["現價盈虧比不足2R"] += 1
            if x.get("research_excluded") or x.get("retest_state") == "invalid":
                flags["舊回踩結構失效"] += 1
            if not x.get("entry_confirmed_at_close"):
                flags["進場型態未確認"] += 1
            if "待確認" in str(x.get("stop_source", "")):
                flags["舊支撐未確認"] += 1
            if group == "A" and not x.get("research_features", {}).get("liquid_today"):
                flags["當日流動性不足"] += 1
        counts[group] = {"total": len(rows), "first_reason": dict(first), "overlap": dict(flags)}
    return counts


def find_opportunities(stock, bars, *, routes=None):
    """Return best distinct plan for a stock and diagnostic reasons for each route."""
    if len(bars) < 70:
        return None, ["歷史不足"]
    c = [float(b[4]) for b in bars]
    h = [float(b[2]) for b in bars]
    l = [float(b[3]) for b in bars]
    v = [float(b[5]) for b in bars]
    close = c[-1]
    a = atr14(bars)
    if not a or not isfinite(a) or a <= 0:
        return None, ["波動資料無效"]
    ma5, ma10, ma20, ma60 = (mean(c[-n:]) for n in (5,10,20,60))
    old20 = mean(c[-23:-3])
    trend = ma20 > old20 and ma20 >= ma60 and close >= ma20*.97
    # A nearby trigger is a research criterion, not a promise of next-day movement.
    near = min(a, close*.03)
    vol_ratio = v[-1]/max(1, mean(v[-21:-1]))
    plans, rejected = [], []
    # All route stops are derived from the actual local lows, not an arbitrary
    # 1.2 ATR minimum. Buffer 0.25 ATR acknowledges normal noise.
    def plan(kind, group, support, trigger, stop, confirmed, evidence, pullback=False):
        if not 0 < stop < trigger or support <= stop or not 0 < support <= trigger:
            rejected.append(kind+"：支撐或失敗線無效")
            return
        entry = max(close, trigger)
        # For a conditional breakout, the trigger itself is an obstacle to clear,
        # not a profit target. Inspect the next confirmed high beyond entry.
        resistance = overhead_resistance(bars[:-1], entry, a)
        rr = (resistance-entry)/(entry-stop) if resistance is not None else None
        max_price = min(stop/.92, ma20*1.08, ma10*1.07)
        if resistance is not None:
            max_price = min(max_price, (resistance+2*stop)/3)
        state = "確認待複核" if confirmed and close >= trigger else "等待觸發"
        action = "隔日重新核對價格及型態" if state == "確認待複核" else "收盤突破觸發價並確認量價"
        # Alternative conditional pullback requires an observed support zone.
        # Do not invent a cheap entry below support or below a breakout trigger.
        if entry > max_price or abs(entry-close) > near:
            if not pullback:
                rejected.append(kind+"：觸發價過遠或風控不符")
                return
            # Existing pressure above today's close may be the target for a
            # support-based pullback; include ALL confirmed obstacles above entry.
            p = min(close, support+.35*a, stop/.92, ma20*1.08, ma10*1.07)
            if p < support or close-p > near:
                rejected.append(kind+"：無鄰近可行回踩區")
                return
            pressure = overhead_resistance(bars[:-1], p, a)
            if pressure is not None:
                p = min(p,(pressure+2*stop)/3)
            if p < support or close-p > near or p <= stop:
                rejected.append(kind+"：回踩區風報比不合格")
                return
            entry = p
            resistance = overhead_resistance(bars[:-1], entry, a)
            rr = (resistance-entry)/(entry-stop) if resistance is not None else None
            max_price = min(stop/.92, ma20*1.08, ma10*1.07)
            if resistance is not None:
                max_price = min(max_price,(resistance+2*stop)/3)
            state = "等待回踩"
            action = "回到參考區且支撐未破，再等止跌收盤確認；不可直接掛單"
        risk = (entry-stop)/entry*100
        if not 0 < risk <= 8 or entry > max_price+1e-8 or (rr is not None and rr < 2-1e-8):
            rejected.append(kind+"：計畫風控不合格")
            return
        if rr is None and state == "確認待複核":
            state = "壓力未知"
            action = "型態已確認，但上方空間未能估算；僅研究"
        if state == "確認待複核" and (v[-1]<700000 or v[-1]*close<20000000):
            state = "等待量價"
            action = "當日流動性不足，待成交活絡"
        # Rank by proximity and risk economics, not past 20-day price appreciation.
        distance = abs(entry-close)/a
        score = ({"確認待複核":35,"等待觸發":25,"等待回踩":25,"壓力未知":20,"等待量價":15}[state]
                 + max(0,25*(1-distance))
                 + max(0,20*(1-risk/8))
                 + (min(15,rr*4) if rr is not None else 0)
                 + (5 if trend else 2))
        # Keep an unrounded risk calculation; display prices are illustrative.
        plans.append(dict(code=stock["code"], name=stock["name"], market=stock["market"],
                          group=group, setup=kind, state=state, action=action,
                          close=round(close,2), support=round(support,3),
                          trigger=round(trigger,3), reference=round(entry,3),
                          stop=round(stop,3), risk_pct=round(risk,2),
                          resistance=round(resistance,3) if resistance is not None else None,
                          rr=round(rr,2) if rr is not None else None,
                          distance_pct=round((entry/close-1)*100,2),
                          dist_ma20=round((close/ma20-1)*100,2),
                          vol_ratio=round(vol_ratio,2), score=round(score,1),
                          evidence=evidence, is_confirmed=state=="確認待複核",
                          execution_plan={"stop":stop,"support":support,"trigger":trigger,
                              "reference":entry,"ceiling":max_price,"target":resistance,
                              "volume_floor":1.1 if kind=="強勢平台整理" else .9}))

    # 1. Actual touch of MA10/MA20 or confirmed price support in last five bars.
    # A moving average is not itself a structural stop; use observed pullback low.
    if trend:
        tested = []
        pivots = confirmed_pivot_lows(bars[:-1],20)
        for j in range(len(bars)-5,len(bars)):
            for n in (10,20):
                level = mean(c[j-n+1:j+1])
                if abs(l[j]-level) <= .5*a and close >= level and min(l[j:]) >= level-.75*a:
                    tested.append((j,level,"回測 MA"+str(n)))
            for idx, level in pivots:
                if idx < j-1 and abs(l[j]-level) <= .5*a and close >= level and min(l[j:]) >= level-.75*a:
                    tested.append((j,level,"回測已確認低點"))
        if tested:
            j,support,evidence=max(tested,key=lambda x:(x[0],x[1]))
            trigger=max(h[-3:-1])
            confirmed=close>trigger and close>float(bars[-1][1]) and close>=ma10
            plan("強勢支撐回踩","A",support,max(trigger,support),min(min(l[j:]),support)-.25*a,
                 confirmed,evidence+"；以實際回踩低點作風險基準",True)
        else:
            rejected.append("強勢支撐回踩：最近未實際測試支撐")
        # 2. Six prior bars form a contracted range; today's bar may break it.
        top, bottom=max(h[-7:-1]),min(l[-7:-1])
        previous_range=max(h[-17:-7])-min(l[-17:-7])
        if top-bottom<=3*a and top-bottom<previous_range and bottom>=ma20-1.0*a and close>=bottom:
            confirmed=close>top and vol_ratio>=1.1 and close>c[-2]
            plan("強勢平台整理","A",bottom,top,bottom-.25*a,confirmed,
                 "前6日區間較前10日收斂；突破須量價確認")
        else:
            rejected.append("強勢平台整理：未形成收斂平台")
    else:
        rejected.append("A：上升趨勢未成立")

    # 3. Early recovery: rising short averages, improving lows; no MA20-up mandate.
    prior_low=min(l[-15:-5]); recent_low=min(l[-5:])
    turn=(close>=max(ma5,ma10) and ma5>mean(c[-7:-2])
          and recent_low>=prior_low and close>c[-6] and close>=ma20-1.5*a)
    if turn and not trend:
        trigger=max(h[-4:-1])
        confirmed=close>trigger and close>float(bars[-1][1]) and vol_ratio>=.9
        plan("初期止跌轉強","B",recent_low,max(trigger,recent_low),recent_low-.25*a,confirmed,
             "近5日低點未再破底，短均線改善",True)
    elif not trend:
        rejected.append("初期止跌轉強：低點或短均線未改善")
    # 4. Early base: only observation, no automatic upgrade.
    if not trend and not turn:
        top,bottom=max(h[-7:-1]),min(l[-7:-1])
        if top-bottom<=2.5*a and top-bottom<max(h[-17:-7])-min(l[-17:-7]) and recent_low>=prior_low and close>=ma5 and close>=ma20-1.5*a:
            plan("低位收斂觀察","C",bottom,top,bottom-.25*a,False,
                 "區間收斂且低點未破；尚無轉強確認")
        else:
            rejected.append("低位收斂：結構尚未改善")
    if not plans:
        return None,rejected
    plans.sort(key=lambda x:(x["is_confirmed"],x["score"],-x["risk_pct"],x["setup"]), reverse=True)
    if routes is not None:
        routes.extend(plans)
    return plans[0],rejected


def select(inputs, all_candidates=False):
    reasons=Counter()
    result=[]
    for stock,bars in inputs:
        best,rejected=find_opportunities(stock,bars)
        reasons.update(rejected)
        if best:
            result.append(best)
    result.sort(key=lambda x:(-x["score"],x["risk_pct"],x["code"]))
    return (result if all_candidates else result[:MAX_NAMES]), {"evaluated":len(inputs),"qualified":len(result),
                                "types":dict(Counter(x["setup"] for x in result)),
                                "states":dict(Counter(x["state"] for x in result)),
                                "route_rejections":dict(reasons)}


def replay(history, stocks, calendar, evaluate, rank_candidates, research_prefilter,
           research_liquidity, legacy_liquidity):
    """Exploratory paired snapshot replay, NOT a portfolio/strategy backtest.
    Current listed/cached universe => survivorship and coverage bias. Historical
    signal date uses only prior bars; both versions use identical eligible inputs.
    Forward returns measure selection quality at next open, not execution of plans.
    Missing forward bars never become zero returns. No optimization in this run.
    """
    days=sorted(set(calendar))
    # Eight weekly signal dates, each with ten subsequent trading days available.
    indices=list(range(len(days)-11,max(68,len(days)-51),-5))
    if not indices:
        return {"status":"insufficient_history","days":[]}
    names={x["code"]:x for x in stocks if x["code"] in history}
    by_code={code:{b[0]:b for b in history[code] if valid_bar(b)} for code in names}
    rows=[]
    for i in reversed(indices):
        day=days[i]
        inputs=[]
        baseline=[]
        market_returns=[]
        legacy_returns=[]
        for code,meta in names.items():
            mapping=by_code[code]
            # Collect consecutive bars backwards; never use future bars as features.
            tail=[]
            for d in reversed(days[max(0,i-259):i+1]):
                if d not in mapping:
                    break
                tail.append(mapping[d])
            if len(tail)<70:
                continue
            tail.reverse()
            bar=tail[-1]
            stock={**meta,"date":day,"open":bar[1],"high":bar[2],"low":bar[3],"close":bar[4],"volume":bar[5]}
            if not research_prefilter(stock):
                continue
            legacy=legacy_liquidity(stock)
            if not (legacy or research_liquidity(stock,tail)):
                continue
            inputs.append((stock,tail))
            ret=(bar[4]/tail[-21][4]-1)*100
            market_returns.append(ret)
            if legacy:
                legacy_returns.append(ret)
            e=evaluate(stock,tail,include_unclassified=True)
            if e and e["group"] in "ABC" and (e["group"]=="A" or legacy):
                baseline.append(e)
        obs=[]
        old=rank_candidates(baseline,market_returns,legacy_returns=legacy_returns,observations=obs)
        new,_=select(inputs)
        def outcomes(items):
            vals={5:[],10:[]}
            for x in items:
                mapping=by_code[x["code"]]
                for horizon in vals:
                    future=days[i+1:i+horizon+1]
                    if not all(d in mapping for d in future):
                        continue
                    entry=mapping[future[0]][1]
                    if entry>0:
                        vals[horizon].append((mapping[future[-1]][4]/entry-1)*100)
            return {"count":len(items), **{str(h):{"n":len(v),"mean":round(mean(v),3) if v else None,
                "positive":sum(x>0 for x in v)} for h,v in vals.items()}}
        rows.append({"date":day,"eligible":len(inputs),"old_primary":outcomes(old),
                     "old_research":outcomes((old+obs)[:MAX_NAMES]),"new_research":outcomes(new)})
    return {"status":"exploratory","days":rows,"limitations":"現存股票與快取樣本；非歷史完整母體。次日開盤至第5/10日收盤的價格變動，未模擬觸發、停損、費稅或資金部位；非策略報酬。樣本可能重疊，尚未作樣本外驗證。"}


def self_test():
    from datetime import date,timedelta
    # Rising trend followed by a tight platform. No future-bar inputs.
    bars=[]
    for i in range(80):
        p=60+i*.25
        bars.append([(date(2026,1,1)+timedelta(days=i)).isoformat(),p-.1,p+.7,p-.7,p,1000000])
    for i,p in enumerate([79.6,79.9,79.7,80,79.8,79.9,80.1],80):
        bars.append([(date(2026,1,1)+timedelta(days=i)).isoformat(),p-.1,p+.25,p-.25,p,1000000])
    stock={"code":"1234","name":"TEST","market":"上市"}
    x,diag=find_opportunities(stock,bars)
    assert isinstance(diag,list)
    # Confirmed high above entry is never bypassed; no invented reward.
    if x:
        assert 0<x["risk_pct"]<=8 and (x["rr"] is None or x["rr"]>=2)
        assert x["stop"]<x["reference"]
    assert select([])[0]==[]
    assert old_diagnostics([{"group":"A","dist_ma20":11.53,"rr":None,"stop_pct":7.58}])["A"]["overlap"]["均線正乖離過大"]==1
    # Extended prices must not be returned as a reasonable plan.
    stretched=[b[:] for b in bars]
    stretched[-1][1:5]=[100,102,99,101]
    assert find_opportunities(stock,stretched)[0] is None
    return True
