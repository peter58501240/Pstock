"""Conditional-entry replay for the opportunity lab, isolated from production.

V1 and V2 share exactly the same candidate identification, stop and reward rules.
V2 is a predeclared equal-rank experiment, NOT a fitted improvement:
one third plan quality, one third 10-session RS, one third 20-session RS.
Daily bars cannot establish actual fills or intraday order. This is an
independent fixed-notional signal study, not a portfolio equity curve.
"""
from bisect import bisect_left, bisect_right
from collections import Counter
from statistics import mean
from history_integrity import valid_bar
from opportunity_lab import select

VERSION = "conditional_validation_v3_exit_audit"
CONFIRM_DAYS = 5
HOLD_DAYS = 10
LOOK_FORWARD = CONFIRM_DAYS + HOLD_DAYS
FEE = .001425
TAX = .003
SLIP = .0015
LIMIT = 10


def compare_ranks(inputs, qualified):
    """Ranks relative to the common date's actual eligible population."""
    rets = {}
    for stock,bars in inputs:
        c = [float(b[4]) for b in bars]
        rets[stock["code"]] = (c[-1]/c[-11]-1,c[-1]/c[-21]-1)
    r10 = sorted(v[0] for v in rets.values())
    r20 = sorted(v[1] for v in rets.values())
    quality = sorted(x["score"] for x in qualified)
    def percentile(value, values):
        return (bisect_left(values,value)+bisect_right(values,value))/(2*len(values))
    v2=[]
    for x in qualified:
        s10,s20=rets[x["code"]]
        a,b=percentile(s10,r10),percentile(s20,r20)
        score=(percentile(x["score"],quality)+a+b)/3*100
        v2.append({**x,"context_score":round(score,2),
                   "rs10_percentile":round(a*100,1),"rs20_percentile":round(b*100,1)})
    v2.sort(key=lambda x:(-x["context_score"],-x["score"],x["risk_pct"],x["code"]))
    return qualified[:LIMIT],v2[:LIMIT]


def available_bar(future, idx):
    """Check only a required session; never compress the calendar across gaps."""
    return 0 <= idx < len(future) and valid_bar(future[idx])


def original_confirmed(item):
    return item.get("is_confirmed") is True and item.get("state") == "確認待複核"


def confirm_later_close(p, pullback, touched, opened, close, prev, volume, vr):
    """Identical post-signal confirmation and liquidity rules for both policies."""
    bullish = close > max(opened, prev)
    ok = (touched and close >= float(p["support"]) and bullish
          if pullback else close > float(p["trigger"]) and bullish
          and vr >= p["volume_floor"])
    return ok and volume >= 700000 and volume * close >= 20000000


def follow_close(p, pullback, touched, bar, prev, volumes):
    """One completed session, shared by the published tracker and simulation."""
    o, _, low, close, volume = map(float, bar[1:])
    if low <= p["stop"]:
        return "invalidated", touched
    vr = volume / max(1, mean(volumes[-20:]))
    touched = touched or (pullback and low <= p["reference"] and vr <= 1)
    ok = confirm_later_close(p, pullback, touched, o, close, prev, volume, vr)
    return ("confirmed" if ok else "pending"), touched


def simulate(item, prior, future):
    """Frozen end-of-day plan; no fill just because an intraday low touched it.

    Observe at most five future closes, then order at following open. A stop
    breach before entry invalidates the setup. Opening prices must remain
    inside the original risk ceiling and clear the applicable support/trigger.
    The entry day cannot be sold intraday: if stop touched, exit next open.
    Later stop/target collisions use stop first. An adverse opening gap exits
    at the open; a favorable gap at target is conservatively capped at target.
    """
    p=item.get("execution_plan") or {}
    if p.get("target") is None:
        return {"status":"unknown_target"}
    if len(prior)<20:
        return {"status":"missing_data"}
    stop,support,trigger,reference,cap,target = (float(p[k]) for k in
        ("stop","support","trigger","reference","ceiling","target"))
    if not 0<stop<support<=trigger or not stop<cap<target:
        return {"status":"invalid_plan"}
    state=item["state"]
    pullback=state=="等待回踩"
    confirmed=original_confirmed(item)
    when=-1 if confirmed else None
    touched=False
    volumes=[float(b[5]) for b in prior[-20:]]
    prev=float(prior[-1][4])
    if not confirmed:
        for j in range(CONFIRM_DAYS):
            if not available_bar(future,j):
                return {"status":"missing_data"}
            b=future[j]
            result,touched = follow_close(p,pullback,touched,b,prev,volumes)
            if result=="invalidated":
                return {"status":"invalidated"}
            if result=="confirmed":
                when=j
                break
            volumes.append(float(b[5]))
            prev=float(b[4])
        if when is None:
            return {"status":"no_confirmation"}
    idx=when+1
    if not available_bar(future,idx):
        return {"status":"missing_data"}
    entry_bar=future[idx]
    op=float(entry_bar[1])
    entry=op*(1+SLIP)
    floor=support if pullback else trigger
    if op<floor or (not pullback and op<=trigger) or entry<=stop:
        return {"status":"open_below_trigger"}
    if entry>cap or (entry-stop)/entry>.08+1e-9 or (target-entry)/(entry-stop)<2-1e-9:
        return {"status":"open_over_cap"}
    if float(entry_bar[5])<=0:
        return {"status":"uncertain_fill"}
    if float(entry_bar[2])==float(entry_bar[3]):
        return {"status":"uncertain_fill"}
    return simulate_exit(entry, stop, target, idx, future)


def simulate_exit(entry, stop, target, idx, future):
    """Shared frozen/rolling exit model, with explicit open exposure.

    Ordinary sessions retain the historical intraday stop-first assumptions.
    On a one-price or no-volume session, conservatively assume an exit order
    cannot execute. If triggered, carry it to the next observable open.
    Never bridge missing data or report a mark as a realized sale.
    """
    if not available_bar(future,idx):
        return {"status":"missing_data"}
    entry_bar=future[idx]
    forced_exit=float(entry_bar[3])<=stop
    deadline=idx+HOLD_DAYS-1
    last_mark=float(entry_bar[4])
    pending_reason="entry_day_stop" if forced_exit else None
    blocked=0
    def unresolved(status):
        return {"status":status,"entered":True,"entry":entry,"entry_delay":idx+1,
                "exit_reason":pending_reason,"blocked_exit_days":blocked,
                "mark_price":last_mark,
                "mark_net_pct":(last_mark*(1-FEE-TAX)/(entry*(1+FEE))-1)*100}
    for j in range(idx+1,len(future)):
        if not available_bar(future,j):
            return unresolved("missing_data")
        o,h,l,c,v=map(float,future[j][1:])
        tradable=v>0 and h>l
        # Once an exit is due, it remains due. A favorable target gap
        # still uses the conservative target cap from the original model.
        if pending_reason:
            reason=pending_reason
            price=min(o,target) if reason=="target" else o
        elif o<=stop:
            reason,price="gap_stop",o
        elif l<=stop:
            reason,price="stop",stop
        elif h>=target:
            reason,price="target",target
        elif j>=deadline:
            reason,price="time",c
        else:
            last_mark=c
            continue
        if not tradable:
            if not pending_reason:
                pending_reason=reason
            blocked+=1
            last_mark=c
            continue
        exit_price=price*(1-SLIP)
        net=(exit_price*(1-FEE-TAX)/(entry*(1+FEE))-1)*100
        return {"status":"filled","return":net,"exit_reason":reason,
                "entry_delay":idx+1,"entry":entry,"exit":exit_price,
                "holding_days":j-idx+1,"entered":True,"blocked_exit_days":blocked}
    return unresolved("uncertain_exit" if blocked else "missing_data")


def summarize(records):
    counts=Counter(x["status"] for x in records)
    fills=[x for x in records if x["status"]=="filled"]
    values=[x["return"] for x in fills]
    pending=[x for x in records if x["status"]!="filled" and x.get("entered")]
    marked=[x["mark_net_pct"] for x in pending if x.get("mark_net_pct") is not None]
    entered=len(fills)+len(pending)
    return {"signals":len(records),"resolved_trades":len(fills),
            "entered":entered,"pending_exits":len(pending),
            "entry_conversion_pct":round(100*entered/len(records),2) if records else None,
            "resolved_conversion_pct":round(100*len(fills)/len(records),2) if records else None,
            "delayed_exits":sum(x.get("blocked_exit_days",0)>0 for x in fills),
            "pending_mark_count":len(marked),
            "worst_pending_mark_pct":round(min(marked),3) if marked else None,
            "status_counts":dict(counts),
            "mean_net_pct":round(mean(values),3) if values else None,
            "win_pct":round(sum(v>0 for v in values)/len(values)*100,2) if values else None,
            "worst_pct":round(min(values),3) if values else None,
            "exit_reasons":dict(Counter(x["exit_reason"] for x in fills)),
            "mean_delay":round(mean(x["entry_delay"] for x in fills),2) if fills else None}


def replay(history,stocks,calendar,research_prefilter,research_liquidity,legacy_liquidity):
    """Non-overlapping 15-session signal windows, up to 12 observations.
    Current cached stock universe; survivorship, historical coverage, raw
    corporate actions and liquidity constraints remain limitations.
    """
    days=sorted(set(calendar))
    indices=list(range(len(days)-LOOK_FORWARD-1,68,-LOOK_FORWARD))[:12]
    if not indices:
        return {"status":"insufficient_history","days":[]}
    names={x["code"]:x for x in stocks if x["code"] in history}
    by_code={code:{b[0]:b for b in history[code] if valid_bar(b)} for code in names}
    rows=[]
    total={"v1":[],"v2":[]}
    types={"v1":{},"v2":{}}
    import opportunity_followup as followup
    cohorts={}
    cohort_days=[]
    for i in reversed(indices):
        day=days[i]
        inputs=[]
        tails={}
        for code,meta in names.items():
            mapping=by_code[code]
            tail=[]
            for d in reversed(days[max(0,i-259):i+1]):
                if d not in mapping:
                    break
                tail.append(mapping[d])
            if len(tail)<70:
                continue
            tail.reverse()
            bar=tail[-1]
            stock={**meta,"date":day,"open":bar[1],"high":bar[2],"low":bar[3],
                   "close":bar[4],"volume":bar[5]}
            if not research_prefilter(stock):
                continue
            if not (legacy_liquidity(stock) or research_liquidity(stock,tail)):
                continue
            inputs.append((stock,tail))
            tails[code]=tail
        qualified,_=select(inputs,all_candidates=True)
        v1,v2=compare_ranks(inputs,qualified)
        row={"date":day,"eligible":len(inputs),"qualified":len(qualified)}
        for key,plans in (("v1",v1),("v2",v2)):
            results=[]
            for x in plans:
                code=x["code"]
                mapping=by_code[code]
                f=[mapping.get(d) for d in days[i+1:i+LOOK_FORWARD+1]]
                # A missing future bar does not remove the original signal.
                out=simulate(x,tails[code],f)
                results.append(out)
                types[key].setdefault(x["setup"],[]).append(out)
            row[key]=summarize(results)
            total[key].extend(results)
        rows.append(row)
        def future_for(code):
            return [by_code[code].get(d) for d in days[i+1:i+LOOK_FORWARD+1]]
        daily=followup.analyze_cohort(qualified,v1,v2,tails,future_for)
        cohort_days.append({"date":day,"groups":followup.summarize_cohorts({k:v for k,v in daily.items() if k in ("all","v1_top","v2_top")})})
        for key,policies in daily.items():
            bucket=cohorts.setdefault(key,{"frozen":[],"rolling":[]})
            for policy,records in policies.items():
                bucket[policy].extend(records)
    return {"status":"exploratory","version":VERSION,"days":rows,
            "followup":{"version":followup.VERSION,"groups":followup.summarize_cohorts(cohorts),"days":cohort_days},
            "summary":{key:summarize(v) for key,v in total.items()},
            "by_type":{key:{kind:summarize(v) for kind,v in groups.items()}
                       for key,groups in types.items()},
            "parameters":{"confirm_days":CONFIRM_DAYS,"holding_days":HOLD_DAYS,
                          "fee_pct":FEE*100,"tax_pct":TAX*100,"slippage_pct":SLIP*100},
            "limitations":"現存股票與歷史快取，非完整歷史母體；除權息、停牌、漲跌停排隊、最低手續費及成交量限制未完整模擬。日K無法證明實際成交；不確定進場另列；已進場後無量或單一價的退出日保守延後，資料中斷或觀察窗口結束仍未退出另列持倉估值，非實現報酬。僅逐日驗證至交易完成，退出後缺漏不剔除已完成交易。各訊號等額、可重複股票，非投資組合績效；未作樣本外驗證。"}


def self_test():
    from datetime import date,timedelta
    def bar(i,o,h,l,c,v=1000000):
        return [(date(2026,1,1)+timedelta(days=i)).isoformat(),o,h,l,c,v]
    prior=[bar(i,100,101,99,100) for i in range(20)]
    p={"stop":96,"support":99,"trigger":101,"reference":101.5,
       "ceiling":103,"target":117,"volume_floor":.9}
    item={"state":"等待觸發","execution_plan":p,"is_confirmed":False}
    # Breakout at first close, buy next open, not the trigger price.
    future=[bar(20,100,103,99,102),bar(21,102,104,101,103)]
    future += [bar(i,104,118,103,116) for i in range(22,35)]
    got=simulate(item,prior,future)
    assert got["status"]=="filled" and got["entry_delay"]==2 and got["exit_reason"]=="target",got
    assert got["entry"]>102 and got["return"]<15,got
    both=[b[:] for b in future]
    both[2][1:5]=[104,118,95,110]
    assert simulate(item,prior,both)["exit_reason"]=="stop"
    gap=[b[:] for b in future]
    gap[1][1:5]=[105,106,104,105]
    assert simulate(item,prior,gap)["status"]=="open_over_cap"
    bad=[b[:] for b in future]
    bad[0][3]=95
    assert simulate(item,prior,bad)["status"]=="invalidated"
    day0=[b[:] for b in future]
    day0[1][3]=95
    assert simulate(item,prior,day0)["exit_reason"]=="entry_day_stop"
    no=[bar(i,100,101,99,100) for i in range(20,35)]
    assert simulate(item,prior,no)["status"]=="no_confirmation"
    # A completed exit is independent of all later data, including truncation.
    missing=[b[:] for b in both]
    missing[14]=None
    stopped=simulate(item,prior,both)
    assert stopped["status"]=="filled" and stopped["return"]<0
    assert simulate(item,prior,missing)==stopped
    assert simulate(item,prior,both[:3])==stopped
    missing[2]=None
    unresolved=simulate(item,prior,missing)
    assert unresolved["status"]=="missing_data" and unresolved["entered"] and "return" not in unresolved
    assert simulate(item,prior,future[:1])["status"]=="missing_data"
    # Two blocked stop sessions, then a tradable open; no invented fills.
    locked=[b[:] for b in future]
    locked[2][1:]=[92,92,92,92,0]
    locked[3][1:]=[83,83,83,83,1000]
    locked[4][1:]=[75,78,74,76,1000000]
    delayed=simulate(item,prior,locked)
    assert delayed["status"]=="filled" and delayed["blocked_exit_days"]==2 and delayed["exit"]<76,delayed
    pending=simulate(item,prior,locked[:4])
    assert pending["status"]=="uncertain_exit" and pending["entered"] and pending["mark_net_pct"]<-18,pending
    stats=summarize([delayed,pending,{"status":"no_confirmation"}])
    assert stats["entered"]==2 and stats["resolved_trades"]==1 and stats["pending_exits"]==1 and stats["delayed_exits"]==1
    assert stats["mean_net_pct"]==round(delayed["return"],3)
    assert stats["worst_pending_mark_pct"]==round(pending["mark_net_pct"],3)
    # A locked session without a triggered exit need not terminate the trade.
    quiet=[b[:] for b in future]
    quiet[2][1:]=[105,105,105,105,1000]
    assert simulate(item,prior,quiet)["exit_reason"]=="target"
    assert simulate(item,prior,quiet)["blocked_exit_days"]==0
    assert simulate(item,prior,no[:4])["status"]=="missing_data"
    assert simulate(item,prior,no[:5])["status"]=="no_confirmation"
    unknown={**item,"execution_plan":{**p,"target":None}}
    assert simulate(unknown,prior,future)["status"]=="unknown_target"
    pull={**item,"state":"等待回踩","execution_plan":{**p,"reference":100}}
    wait=[bar(20,100,101,99,100,700000),bar(21,100,102,99.5,101,1000000),
          bar(22,101,104,100,103)]+[bar(i,104,118,103,116) for i in range(23,35)]
    got=simulate(pull,prior,wait)
    assert got["status"]=="filled" and got["entry_delay"]==3,got
    assert compare_ranks([],[])==([],[])
    return True
