"""Independent EOD swing benchmark; experimental, not a production strategy.
No fitting to past cohort outcomes. Separate research watchlist from
confirmed close signals. Compare identical signals with and without an
additional known 2R resistance requirement; same MA10 close exit.
"""
from collections import Counter
from math import isfinite
from statistics import mean
from trade_quality import atr14, overhead_resistance
from history_integrity import valid_bar
from opportunity_validation import FEE, TAX, SLIP, summarize

VERSION = "eod_swing_v1_exit_audit"
HOLD = 10
LIMIT = 10

def identify(stock,bars, *, diagnostic=None):
    def miss(reason):
        if diagnostic is not None:
            diagnostic.append("波段：" + reason)
        return None
    if len(bars)<70:
        return None
    c=[float(b[4]) for b in bars]
    h=[float(b[2]) for b in bars]
    l=[float(b[3]) for b in bars]
    v=[float(b[5]) for b in bars]
    a=atr14(bars)
    if not a or not isfinite(a) or a<=0:
        return miss("波動不足")
    close=c[-1]
    ma5,ma10,ma20,ma60=(mean(c[-n:]) for n in (5,10,20,60))
    trend=ma20>mean(c[-23:-3]) and ma20>=ma60
    vr=v[-1]/max(1,mean(v[-21:-1]))
    bullish=close>max(c[-2],float(bars[-1][1]))
    # Research only when price is near the short average, not far from support.
    # These are explicit exploratory structural definitions, not optimized cutoffs.
    if close>min(ma10*1.07,ma20*1.08) or close<ma10-a:
        return miss("乖離過高" if close>ma10 else "低於短線支撐")
    if abs(close-ma10)>1.5*a:
        return miss("距十日線過遠")
    liquid=v[-1]>=700000 and v[-1]*close>=20000000
    kind=None
    support=None
    trigger=None
    confirmed=False
    top,bottom=max(h[-6:-1]),min(l[-6:-1])
    # Platform before the signal candle, not including a possible breakout.
    if trend and bottom>=ma20-a and top-bottom<=3*a and top-bottom<max(h[-16:-6])-min(l[-16:-6]) and close>=bottom and abs(close-top)<=a:
        kind="強勢平台"
        support=bottom
        trigger=top
        confirmed=bullish and close>top and vr>=1.1
    elif trend:
        touches=[]
        for j in range(len(c)-5,len(c)):
            for n in (10,20):
                level=mean(c[j-n+1:j+1])
                if abs(l[j]-level)<=.5*a and min(l[j:])>=level-.75*a:
                    touches.append((j,level))
        if touches and close>=ma20-.5*a:
            j,level=max(touches)
            kind="趨勢回踩"
            support=min(l[j:])
            trigger=max(h[-3:-1])
            confirmed=close>=ma10 and bullish and (close>trigger or (c[-2]<=mean(c[-6:-1]) and close>ma5))
    else:
        higher_low=min(l[-5:])>min(l[-15:-5])
        turning=ma5>mean(c[-7:-2]) and ma10>=mean(c[-13:-3]) and close>=ma20-a
        if higher_low and turning and close>=ma5-.5*a:
            kind="初期轉強"
            support=min(l[-5:])
            trigger=max(h[-4:-1])
            confirmed=bullish and close>trigger and close>=max(ma5,ma10) and vr>=.9
    if kind is None:
        return miss("未形成型態")
    # At least one ATR from reference close AND below actual local low.
    # This is a volatility-aware initial stop, not a guarantee of execution.
    stop=min(support-.25*a,close-a)
    if not 0<stop<close:
        return miss("失敗線無效")
    risk=(close-stop)/close
    if risk>.08:
        return miss("風險超過 8%")
    cap=min(stop/.92,ma10*1.07,ma20*1.08)
    if close>cap+1e-9:
        return miss("超過價格上限")
    floor=max(ma10,support,stop)
    if confirmed and kind in ("強勢平台","初期轉強"):
        floor=max(floor,trigger)
    target=overhead_resistance(bars,close,a)
    rr=(target-close)/(close-stop) if target is not None else None
    ready=bool(confirmed and liquid and close>=floor and cap>=floor)
    state="收盤確認" if ready else "等待收盤確認"
    # Score measures proximity and trend, not mechanically favoring tiny stops.
    score=50+20*max(0,1-abs(close-ma10)/(1.5*a))+10*(kind!="初期轉強")+20*ready
    return {"code":stock["code"],"name":stock["name"],"market":stock["market"],
            "setup":kind,"state":state,"ready":ready,"score":round(score,2),
            "only_breakout":bool(kind!="趨勢回踩" and close<=trigger and bullish and liquid
                                and close>=floor and (kind!="初期轉強" or close>=ma5)
                                and vr>=(1.1 if kind=="強勢平台" else .9)),
            "close":close,"ma10":ma10,"ma20":ma20,"support":support,
            "trigger":trigger,"stop":stop,"cap":cap,"floor":floor,
            "risk_pct":risk*100,"risk_atr":(close-stop)/a,
            "target":target,"rr":rr,
            "action":"次日開盤重新核對風控" if ready else "等待收盤確認，並非直接買點"}

def select(inputs):
    rows=[]
    for stock,bars in inputs:
        item=identify(stock,bars)
        if item is not None:
            rows.append(item)
    rows.sort(key=lambda x:(not x["ready"],-x["score"],x["code"]))
    return rows

def simulate(item,prior,future,require_known_2r, *, exit_on_ma10=True):
    """Next-open entry; MA10/structure/8% close exit at following open.
    No fabricated target for unknown overhead. No intraday stop assumption.
    Stop loss can exceed 8% on gaps or within-session moves; reported honestly.
    """
    if not item["ready"]:
        return {"status":"waiting"}
    if not future or not valid_bar(future[0]):
        return {"status":"missing_data"}
    op=float(future[0][1])
    entry=op*(1+SLIP)
    if op<item["floor"] or entry>item["cap"] or not 0<(entry-item["stop"])/entry<=.08+1e-9:
        return {"status":"open_outside_plan"}
    # Do not treat an overnight gap through the nearest old pivot as a known
    # 2R target. In the no-target arm it is a trend-following entry instead.
    target=item["target"]
    if require_known_2r and (target is None or (target-entry)/(entry-item["stop"])<2-1e-9):
        return {"status":"known_2r_not_met"}
    if float(future[0][5])<=0 or float(future[0][2])==float(future[0][3]):
        return {"status":"uncertain_fill"}
    closes=[float(b[4]) for b in prior[-10:]]
    exit_reason="time"
    exit_idx=HOLD
    for j in range(HOLD):
        if j>=len(future) or not valid_bar(future[j]):
            last_mark=closes[-1]
            return {"status":"missing_data","entered":True,"entry":entry,"entry_delay":1,
                    "mark_price":last_mark,"mark_net_pct":(last_mark*(1-FEE-TAX)/(entry*(1+FEE))-1)*100}
        bar=future[j]
        close=float(bar[4])
        closes.append(close)
        ma10=mean(closes[-10:])
        if close<=entry*.92:
            exit_reason="hard_loss_close"
        elif close<=item["stop"]:
            exit_reason="structure_close"
        elif exit_on_ma10 and close<ma10:
            exit_reason="ma10_close"
        else:
            continue
        exit_idx=j+1
        break
    # Once entered, an exit order remains pending if a daily bar cannot
    # establish tradability. A one-price bar can be a limit lock OR an
    # ordinary one-price session; use a conservative stress assumption.
    # Do not jump over an absent bar: the first available exit is unknown.
    intended_exit=exit_idx
    last_mark=float(future[exit_idx-1][4])
    def pending(status, idx, mark):
        # Mark is a valuation only, not an assumed sale or realized return.
        return {"status":status,"entry":entry,"entry_delay":1,
                "entered":True,"exit_reason":exit_reason,
                "intended_holding_days":intended_exit,
                "blocked_exit_days":idx-intended_exit,
                "mark_price":mark,
                "mark_net_pct":(mark*(1-FEE-TAX)/(entry*(1+FEE))-1)*100}
    while exit_idx<len(future):
        if not valid_bar(future[exit_idx]):
            return pending("missing_data",exit_idx,last_mark)
        bar=future[exit_idx]
        if float(bar[5])>0 and float(bar[2])>float(bar[3]):
            exit_price=float(bar[1])*(1-SLIP)
            net=(exit_price*(1-FEE-TAX)/(entry*(1+FEE))-1)*100
            return {"status":"filled","return":net,"exit_reason":exit_reason,
                    "entry_delay":1,"holding_days":exit_idx,"entry":entry,"exit":exit_price,
                    "entered":True,"blocked_exit_days":exit_idx-intended_exit}
        last_mark=float(bar[4])
        exit_idx+=1
    return pending("uncertain_exit" if exit_idx>intended_exit else "missing_data",exit_idx,last_mark)

def replay(history,stocks,calendar,research_prefilter,research_liquidity,legacy_liquidity):
    # Same twelve non-overlapping signal dates used in round 2/3.
    days=sorted(set(calendar))
    indices=list(range(len(days)-16,68,-15))[:12]
    if not indices:
        return {"status":"insufficient_history"}
    names={x["code"]:x for x in stocks if x["code"] in history}
    maps={code:{b[0]:b for b in history[code] if valid_bar(b)} for code in names}
    groups={}
    daily=[]
    for i in reversed(indices):
        inputs=[]
        tails={}
        for code,meta in names.items():
            m=maps[code]
            tail=[]
            for day in reversed(days[max(0,i-259):i+1]):
                if day not in m:
                    break
                tail.append(m[day])
            if len(tail)<70:
                continue
            tail.reverse()
            b=tail[-1]
            stock={**meta,"date":b[0],"open":b[1],"high":b[2],"low":b[3],"close":b[4],"volume":b[5]}
            if not research_prefilter(stock) or not (legacy_liquidity(stock) or research_liquidity(stock,tail)):
                continue
            inputs.append((stock,tail))
            tails[code]=tail
        rows=select(inputs)
        current={}
        for rank,x in enumerate(rows):
            code=x["code"]
            f=[maps[code].get(d) for d in days[i+1:i+HOLD+2]]
            pair={"trend":simulate(x,tails[code],f,False),"known2r":simulate(x,tails[code],f,True)}
            for k in ("all","top10" if rank<LIMIT else "rest","type:"+x["setup"]):
                z=current.setdefault(k,{"trend":[],"known2r":[]})
                for arm,res in pair.items():
                    z[arm].append(res)
        for k,z in current.items():
            g=groups.setdefault(k,{"trend":[],"known2r":[]})
            for arm,records in z.items():
                g[arm].extend(records)
        daily.append({"date":days[i],"eligible":len(inputs),"research":len(rows),
                      "confirmed":sum(x["ready"] for x in rows),
                      "top10":{arm:summarize(records) for arm,records in current.get("top10",{"trend":[],"known2r":[]}).items()}})
    return {"status":"exploratory","version":VERSION,"days":daily,
            "groups":{k:{arm:summarize(records) for arm,records in z.items()} for k,z in groups.items()},
            "limitations":"歷史探索、同一批現存股票快取、非樣本外；未完整處理除權息與最低手續費。日K無法證明成交；退出日無量或單一價保守假設無法成交，延至首個可估算開盤，資料缺漏或窗口結束仍未退出則另列持倉估值。隔日開盤退出可能超過8%虧損。每筆等額，非資金組合績效。觀察訊號不模擬買進；兩組均以MA10／結構／8%收盤退出，唯一差別為已知2R進場門檻。"}

def self_test():
    from datetime import date,timedelta
    def bar(i,o,h,l,c,v=1000000):
        return [(date(2026,1,1)+timedelta(days=i)).isoformat(),o,h,l,c,v]
    prior=[bar(i,100,101,99,100) for i in range(70)]
    item={"ready":True,"floor":99,"cap":103,"stop":96,"target":None}
    f=[bar(i,101,104,100,103) for i in range(70,81)]
    assert simulate(item,prior,f,True)["status"]=="known_2r_not_met"
    assert simulate(item,prior,f,False)["status"]=="filled"
    assert simulate({**item,"ready":False},prior,f,False)["status"]=="waiting"
    bad=[b[:] for b in f];bad[0][1:5]=[105,106,104,105]
    assert simulate(item,prior,bad,False)["status"]=="open_outside_plan"
    stop=[b[:] for b in f];stop[0][1:5]=[101,102,89,90];stop[1][1:5]=[88,91,87,89]
    out=simulate(item,prior,stop,False)
    assert out["exit_reason"]=="hard_loss_close" and out["return"]<-8 and out["holding_days"]==1,out
    late=[b[:] for b in stop];late[-1]=None
    for ma10 in (True,False):
        baseline=simulate(item,prior,stop,False,exit_on_ma10=ma10)
        assert simulate(item,prior,late,False,exit_on_ma10=ma10)==baseline
        assert simulate(item,prior,stop[:2],False,exit_on_ma10=ma10)==baseline
    late[1]=None
    assert simulate(item,prior,late,False)["status"]=="missing_data"
    assert simulate(item,prior,f[:-1],False)["status"]=="missing_data"
    target={**item,"target":115}
    assert simulate(target,prior,f,True)==simulate(target,prior,f,False)
    # MA10 breach without a structural or hard-loss breach is the only changed rule.
    dip=[b[:] for b in f];dip[0][1:5]=[101,102,97,98]
    ma=simulate(item,prior,dip,False)
    structure=simulate(item,prior,dip,False,exit_on_ma10=False)
    assert ma["exit_reason"]=="ma10_close" and ma["holding_days"]==1,ma
    assert structure["exit_reason"]=="time" and structure["holding_days"]==HOLD,structure
    assert simulate(item,prior,stop,False,exit_on_ma10=False)["exit_reason"]=="hard_loss_close"
    # An exit that cannot be executed must remain an open exposure.
    locked=[b[:] for b in stop]
    locked[1][1:]=[81,81,81,81,0]
    locked[2][1:]=[73,73,73,73,1000]
    locked[3][1:]=[69,72,68,70,1000000]
    delayed=simulate(item,prior,locked,False)
    assert delayed["status"]=="filled" and delayed["blocked_exit_days"]==2 and delayed["holding_days"]==3,delayed
    assert delayed["return"]<out["return"]
    pending=simulate(item,prior,locked[:3],False)
    assert pending["status"]=="uncertain_exit" and pending["entered"] and pending["blocked_exit_days"]==2,pending
    assert pending["mark_net_pct"]<-20 and "return" not in pending
    gap=[b[:] for b in locked];gap[2]=None
    unknown=simulate(item,prior,gap,False)
    assert unknown["status"]=="missing_data" and unknown["entered"] and unknown["blocked_exit_days"]==1,unknown
    assert select([])==[]
    return True
