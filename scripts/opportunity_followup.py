"""V3: daily review of an existing setup, not looser entry rules.

Same initial candidate pool and ranking as V1/V2. Original stop is a
permanent invalidation level; never widen it. Recompute the entry
ceiling from completed daily bars. Do not skip an unbroken resistance.
A failed open can be reconsidered after that day's completed close, but
only during the original five-session confirmation window.
"""
from collections import Counter
from statistics import mean
from math import isfinite
from history_integrity import valid_bar
from trade_quality import atr14, overhead_resistance, confirmed_pivot_lows
from opportunity_validation import (CONFIRM_DAYS, HOLD_DAYS, LOOK_FORWARD, SLIP,
                                    simulate, simulate_exit, summarize, available_bar,
                                    original_confirmed, confirm_later_close)

VERSION = "rolling_followup_v2"


def review(item, bars, touched=False):
    """Evaluate at a completed close only; original stop/trigger are fixed.

    For a support retest, require a prior or current low-volume touch
    followed by a bullish close above support. For breakout, require
    a bullish close beyond the original trigger on sufficient volume.
    An initially confirmed V1 plan may be checked at its signal close.
    """
    p=item["execution_plan"]
    close=float(bars[-1][4])
    opened=float(bars[-1][1])
    volume=float(bars[-1][5])
    stop=float(p["stop"])
    support=float(p["support"])
    trigger=float(p["trigger"])
    pullback=item["state"]=="等待回踩"
    a=atr14(bars)
    if not a or not isfinite(a) or a<=0:
        return None
    c=[float(b[4]) for b in bars]
    ma10,ma20=mean(c[-10:]),mean(c[-20:])
    vr=volume/max(1,mean(float(b[5]) for b in bars[-21:-1]))
    if not confirm_later_close(p,pullback,touched,opened,close,c[-2],volume,vr):
        return None
    # A confirmed pivot since the original setup may tighten the stop,
    # never widen it. Pivot requires two completed newer bars. Only
    # use new pivots within this setup's actual tracking period.
    signal_index=len(bars)-1-item["elapsed"]
    for i,low in confirmed_pivot_lows(bars,lookback=20):
        if i>signal_index and stop<low<close:
            stop=max(stop,low-.25*a)
    if not 0<stop<close:
        return None
    # The original target remains an obstacle until a completed close
    # clears it. The next nearest historical confirmed high is considered.
    target=overhead_resistance(bars,close,a)
    original=p.get("target")
    if original is not None and original>close:
        target=min(target,original) if target is not None else original
    if target is None:
        return {"status":"unknown_target"}
    cap=min(stop/.92,ma10*1.07,ma20*1.08,(target+2*stop)/3)
    floor=max(support,stop) if pullback else max(trigger,stop)
    if cap<=floor or close>cap or (close-stop)/close>.08+1e-9:
        return {"status":"close_over_cap"}
    return {"status":"ready","stop":stop,"floor":floor,"cap":cap,
            "target":target,"pullback":pullback}


def simulate_rolling(item,prior,future):
    """Replay at most five confirmation closes, then next-session open.

    Every decision uses only the bars available at the decision time.
    An unfilled opening order is discarded, not chased during the day.
    If the setup remains intact, that day's close can generate a new
    conditional plan, with the same deadline and original invalidation.
    """
    if len(prior)<70:
        return {"status":"missing_data"}
    p=item.get("execution_plan") or {}
    try:
        stop,support,trigger,ref=(float(p[k]) for k in ("stop","support","trigger","reference"))
    except (KeyError,TypeError,ValueError):
        return {"status":"invalid_plan"}
    if not 0<stop<support<=trigger:
        return {"status":"invalid_plan"}
    bars=list(prior)
    touched=False
    seen=Counter()
    # step=0 is the original signal close; step=5 is final review close.
    for step in range(CONFIRM_DAYS+1):
        if step:
            if not available_bar(future,step-1):
                return {"status":"missing_data","review_counts":dict(seen)}
            b=future[step-1]
            if float(b[3])<=stop:
                return {"status":"invalidated","review_counts":dict(seen)}
            vr=float(b[5])/max(1,mean(float(z[5]) for z in bars[-20:]))
            if item["state"]=="等待回踩" and float(b[3])<=ref and vr<=1:
                touched=True
            bars.append(b)
        if step==0:
            if not original_confirmed(item):
                continue
            # The original close has already been evaluated by the detector.
            # No extra bullish/volume condition or revised plan before new data.
            target=p.get("target")
            if target is None:
                seen["unknown_target"]+=1
                continue
            try:
                cap,target=float(p["ceiling"]),float(target)
            except (KeyError,TypeError,ValueError):
                return {"status":"invalid_plan","review_counts":dict(seen)}
            if not stop<cap<target:
                return {"status":"invalid_plan","review_counts":dict(seen)}
            plan={"status":"ready","stop":stop,"floor":trigger,
                  "cap":cap,"target":target,"pullback":False}
        else:
            plan=review({**item,"elapsed":step},bars,touched)
        if plan is None:
            seen["no_confirmation"]+=1
            continue
        if plan["status"]!="ready":
            seen[plan["status"]]+=1
            continue
        # A close-confirmed plan can only be entered at the next open.
        if not available_bar(future,step):
            return {"status":"missing_data","review_counts":dict(seen)}
        entry_bar=future[step]
        op=float(entry_bar[1])
        entry=op*(1+SLIP)
        floor=plan["floor"]
        if op<floor or (not plan["pullback"] and op<=floor) or entry<=plan["stop"]:
            seen["open_below_trigger"]+=1
            continue
        if entry>plan["cap"] or (entry-plan["stop"])/entry>.08+1e-9 or (plan["target"]-entry)/(entry-plan["stop"])<2-1e-9:
            seen["open_over_cap"]+=1
            continue
        if float(entry_bar[5])<=0 or float(entry_bar[2])==float(entry_bar[3]):
            # No known fill; cannot safely retry a possibly filled order.
            return {"status":"uncertain_fill","review_counts":dict(seen)}
        result=simulate_exit(entry,plan["stop"],plan["target"],step,future)
        return {**result,"review_counts":dict(seen)}
    # Final reason priority gives a stable summary; event counts are also kept.
    status=next((k for k in ("open_over_cap","open_below_trigger","close_over_cap","unknown_target")
                 if seen[k]),"no_confirmation")
    return {"status":status,"review_counts":dict(seen)}


def analyze_cohort(qualified, v1, v2, tails, future_for):
    """Both execution policies on the identical initial full cohort.

    This diagnoses ranking quality as well as executable conversion. No
    use of future outcomes in candidate selection or ranking.
    """
    by_code={}
    for x in qualified:
        code=x["code"]
        prior=tails[code]
        future=future_for(code)
        a=atr14(prior)
        risk_atr=(x["execution_plan"]["reference"]-x["execution_plan"]["stop"])/a if a else None
        frozen=simulate(x,prior,future)
        rolling=simulate_rolling(x,prior,future)
        by_code[code]=(x,frozen,rolling,risk_atr)
    v1_codes={x["code"] for x in v1}
    v2_codes={x["code"] for x in v2}
    groups={
        "all":list(by_code.values()),
        "v1_top": [z for k,z in by_code.items() if k in v1_codes],
        "v1_rest":[z for k,z in by_code.items() if k not in v1_codes],
        "v2_top": [z for k,z in by_code.items() if k in v2_codes],
        "v2_rest":[z for k,z in by_code.items() if k not in v2_codes],
    }
    # Descriptive risk/ATR bands, not optimized thresholds.
    for z in by_code.values():
        a=z[3]
        if a is not None:
            key="risk_atr_lt_0_5" if a<.5 else "risk_atr_0_5_to_1" if a<1 else "risk_atr_ge_1"
            groups.setdefault(key,[]).append(z)
        groups.setdefault("type:"+z[0]["setup"],[]).append(z)
    return {k:{"frozen":[z[1] for z in rows],"rolling":[z[2] for z in rows]}
            for k,rows in groups.items()}


def summarize_cohorts(groups):
    result={}
    for key,policies in groups.items():
        result[key]={}
        for policy,records in policies.items():
            s=summarize(records)
            s["conversion_pct"]=round(s["resolved_trades"]/s["signals"]*100,2) if s["signals"] else None
            events=Counter()
            for rec in records:
                events.update(rec.get("review_counts",{}))
            s["review_events"]=dict(events)
            result[key][policy]=s
    return result


def self_test():
    from datetime import date,timedelta
    def bar(i,o,h,l,c,v=1000000):
        return [(date(2026,1,1)+timedelta(days=i)).isoformat(),o,h,l,c,v]
    prior=[bar(i,100,101,99,100) for i in range(70)]
    p={"stop":96,"support":99,"trigger":101,"reference":100,
       "ceiling":103,"target":117,"volume_floor":.9}
    item={"state":"等待回踩","execution_plan":p,"is_confirmed":False}
    # Touch on quiet day, confirmation next close, next open too high;
    # new close gives another chance under the same structural risk.
    future=[bar(70,100,101,99,100,700000),bar(71,100,102,99,101),
            bar(72,105,106,101,102),bar(73,101,104,100,103),
            bar(74,103,105,102,104)]
    future += [bar(i,104,118,103,116) for i in range(75,85)]
    out=simulate_rolling(item,prior,future)
    assert out["status"]=="filled" and out["entry_delay"]==5,out
    assert out["review_counts"].get("open_over_cap",0)==1,out
    after=[b[:] for b in future];after[-1]=None
    assert simulate_rolling(item,prior,after)==out
    before=[b[:] for b in future];before[4]=None
    assert simulate_rolling(item,prior,before)["status"]=="missing_data"
    # Codex reproduction: 0.4 relative volume but 800k shares on an already
    # confirmed support retest. Both policies must accept the original plan.
    quiet=[bar(i,100,101,99,100,2000000) for i in range(70)]
    quiet[-1]=bar(69,100,103,99,102,800000)
    initial={**item,"setup":"強勢支撐回踩","state":"確認待複核","is_confirmed":True}
    f=[bar(70,102,104,101,103),bar(71,102,104,95,97)]
    f += [bar(i,100,101,99,100) for i in range(72,85)]
    frozen=simulate(initial,quiet,f)
    rolling=simulate_rolling(initial,quiet,f)
    assert frozen["status"]=="filled" and frozen["entry_delay"]==1 and frozen["exit_reason"]=="stop",frozen
    assert {k:v for k,v in rolling.items() if k!="review_counts"}==frozen,rolling
    assert rolling["review_counts"]=={}
    f[-1]=None
    assert simulate(initial,quiet,f)==frozen
    assert simulate_rolling(initial,quiet,f)==rolling
    assert simulate_rolling(initial,quiet,f[:2])==rolling
    f[1]=None
    assert simulate_rolling(initial,quiet,f)["status"]=="missing_data"
    bad=[b[:] for b in future];bad[2][3]=95
    assert simulate_rolling(item,prior,bad)["status"]=="invalidated"
    # Unknown target never becomes a fabricated numeric return.
    unknown={**item,"execution_plan":{**p,"target":None}}
    u=simulate_rolling(unknown,prior,future)
    assert u["status"]!="filled",u
    assert summarize_cohorts({"x":{"frozen":[],"rolling":[]}})["x"]["rolling"]["conversion_pct"] is None
    return True
