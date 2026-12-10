"""Fixed-rule sensitivity study of the existing EOD swing benchmark.
No production signals or trade execution changes. Not a portfolio backtest.
"""
from bisect import bisect_right
from collections import Counter
from statistics import mean, median
from history_integrity import valid_bar
from swing_benchmark import identify, simulate, HOLD, LIMIT

VERSION = "swing_sensitivity_v4"
WINDOW = 60
ARMS = ("base","ret5","ret10","ret20")
HORIZONS = (5,10,20)


def rank_variants(rows, distributions):
    """Same eligible names, setup, confirmation, stops and exits for all arms.
    Ready first. Alternatives add a fixed 20-point cross-sectional percentile
    to the unchanged base score. This tests one ranking input, not new gates.
    """
    result = {}
    for arm in ARMS:
        def key(x):
            extra = 0.0
            if arm != "base":
                n = int(arm[3:])
                dist = distributions[n]
                extra = 20*bisect_right(dist,x["returns"][n])/len(dist) if dist else 0
            return (not x["ready"], -(x["score"]+extra), x["code"])
        result[arm] = sorted(rows,key=key)[:LIMIT]
    return result


def summarize(records):
    fills = [x for x in records if x["status"]=="filled"]
    v = [x["return"] for x in fills]
    by_day = {}
    for x in fills:
        by_day.setdefault(x["signal_date"],[]).append(x["return"])
    # Remove the day contributing the largest summed trade profit, not just
    # the best single stock. This exposes dependence on one market episode.
    best = max(by_day,key=lambda k:sum(by_day[k])) if by_day else None
    rest = [x["return"] for x in fills if x["signal_date"]!=best]
    pending=[x for x in records if x["status"]!="filled" and x.get("entered")]
    marked=[x["mark_net_pct"] for x in pending if x.get("mark_net_pct") is not None]
    delayed=[x for x in fills if x.get("blocked_exit_days",0)>0]
    # A mark is not a realized sale. Report open exposure separately; do not
    # silently assume a zero return for an entered but unresolved position.
    return {"signals":len(records),"trades":len(v),
            "entered":len(v)+len(pending),"pending_exits":len(pending),
            "delayed_exits":len(delayed),
            "worst_pending_mark_pct":round(min(marked),3) if marked else None,
            "pending_mark_count":len(marked),
            "mean":round(mean(v),3) if v else None,
            "median":round(median(v),3) if v else None,
            "win_pct":round(100*sum(x>0 for x in v)/len(v),2) if v else None,
            "worst":round(min(v),3) if v else None,
            "best_contribution_day":best,
            "without_best_day":round(mean(rest),3) if rest else None,
            "without_best_day_n":len(rest),
            "filled_days":len(by_day),
            "positive_days":sum(mean(z)>0 for z in by_day.values()),
            "statuses":dict(Counter(x["status"] for x in records))}


def replay(history,stocks,calendar,research_prefilter,research_liquidity,legacy_liquidity):
    days=sorted(set(calendar))
    end=len(days)-HOLD-2
    start=max(69,end-WINDOW+1)
    if end<start:
        return {"status":"insufficient_history"}
    names={s["code"]:s for s in stocks if s["code"] in history}
    maps={code:{b[0]:b for b in history[code] if valid_bar(b)} for code in names}
    cut=start+(end-start+1)*2//3
    records={a:[] for a in ARMS}
    daily=[]
    exit_pairs=[]
    for i in range(start,end+1):
        tails={}
        rows=[]
        dist={n:[] for n in HORIZONS}
        above=0
        for code,meta in names.items():
            m=maps[code]
            tail=[]
            for d in reversed(days[max(0,i-259):i+1]):
                if d not in m: break
                tail.append(m[d])
            if len(tail)<70: continue
            tail.reverse()
            b=tail[-1]
            stock={**meta,"date":b[0],"open":b[1],"high":b[2],"low":b[3],"close":b[4],"volume":b[5]}
            if not research_prefilter(stock) or not (legacy_liquidity(stock) or research_liquidity(stock,tail)):
                continue
            c=[float(z[4]) for z in tail]
            returns={n:c[-1]/c[-n-1]-1 for n in HORIZONS}
            for n in HORIZONS: dist[n].append(returns[n])
            above+=int(c[-1]>=mean(c[-20:]))
            x=identify(stock,tail)
            if x is not None:
                tails[code]=tail
                rows.append({**x,"returns":returns})
        for n in HORIZONS: dist[n].sort()
        eligible=len(dist[5])
        # A zero-coverage date is a data failure, not a no-candidate market.
        breadth=above/eligible if eligible else None
        regime=("unknown" if breadth is None else "weak" if breadth<.4 else "strong" if breadth>.6 else "mixed")
        split="early" if i<cut else "late"
        ranked=rank_variants(rows,dist)
        daily.append({"date":days[i],"eligible":eligible,"research":len(rows),"confirmed":sum(x["ready"] for x in rows),
                      "breadth":round(breadth*100,2) if breadth is not None else None,"regime":regime})
        for arm,chosen in ranked.items():
            for x in chosen:
                code=x["code"]
                future=[maps[code].get(d) for d in days[i+1:i+HOLD+2]]
                trade=simulate(x,tails[code],future,False)
                record={**trade,"signal_date":days[i],"regime":regime,"split":split,"code":code}
                records[arm].append(record)
                if arm=="base":
                    other=simulate(x,tails[code],future,False,exit_on_ma10=False)
                    exit_pairs.append((record,{**other,"signal_date":days[i],"regime":regime,"split":split,"code":code}))
    groups={}
    for arm,rs in records.items():
        groups[arm]={"all":summarize(rs)}
        for key,field in (("early","split"),("late","split"),("weak","regime"),("mixed","regime"),("strong","regime")):
            groups[arm][key]=summarize([x for x in rs if x[field]==key])
        # Non-overlapping sensitivity per stock: conservative 11-session cooldown
        # after each resolved trade, regardless of actual exit day.
        seen={}
        unique=[]
        index={d:i for i,d in enumerate(days)}
        for x in rs:
            if x["status"]!="filled": continue
            i=index[x["signal_date"]]
            if i<seen.get(x["code"],-1): continue
            seen[x["code"]]=i+HOLD+2
            unique.append(x)
        groups[arm]["cooldown"]=summarize(unique)
    exits={}
    for key in ("all","weak","mixed","strong","early","late"):
        cohort=[(x,y) for x,y in exit_pairs if key=="all" or x["regime"]==key or x["split"]==key]
        # Paired comparisons must use exactly the same known entries and
        # resolved exits. Report unresolved pairs rather than silently favoring an arm.
        matched=[(x,y) for x,y in cohort if x["status"]==y["status"]=="filled"]
        diffs=[y["return"]-x["return"] for x,y in matched]
        exits[key]={"ma10":summarize([x for x,y in cohort]),"structure":summarize([y for x,y in cohort]),
                    "matched":len(matched),"matched_ma10":summarize([x for x,y in matched]),
                    "matched_structure":summarize([y for x,y in matched]),
                    "mean_difference":round(mean(diffs),3) if diffs else None,
                    "median_difference":round(median(diffs),3) if diffs else None,
                    "improved":sum(v>0 for v in diffs),"worsened":sum(v<0 for v in diffs),
                    "unresolved_pairs":sum((x["status"]=="filled")!=(y["status"]=="filled") for x,y in cohort)}
    return {"status":"exploratory","version":VERSION,"days":daily,"groups":groups,
            "data_quality":{"zero_coverage_dates":[x["date"] for x in daily if x["eligible"]==0],
                            "valid_signal_days":sum(x["eligible"]>0 for x in daily)},
            "exit_comparison":exits,
            "limits":"近60個可完整觀察後續行情的連續訊號日；相同型態、進場與MA10/結構/8%退出，5/10/20日版本僅加20分相對排名。強弱以當日符合流動性母體站上MA20比例（低於40%／高於60%）分類，非大盤指數。前後段僅時間切片，非真正樣本外。現存母體、除權息與流動性限制、重疊訊號仍可能偏誤；冷卻組僅檢查重複股票，非組合回測。無法估算成交另列，不當零報酬；已進場未退出另列筆數及最後可見持倉估值，非實現報酬；無量／單一價退出日以保守延後成交情境模擬。未選定最佳參數。退出比較只改MA10收盤退出是否啟用；兩版均保留結構、8%收盤及10日持有上限，次日開盤執行。比較只屬歷史研究，可能出現超過8%的虧損。"}

def self_test():
    d={n:[-.1,0,.1] for n in HORIZONS}
    rows=[{"code":"A","ready":True,"score":80,"returns":{5:-.1,10:.1,20:0}},
          {"code":"B","ready":True,"score":79,"returns":{5:.1,10:-.1,20:.1}},
          {"code":"C","ready":False,"score":100,"returns":{5:.1,10:.1,20:.1}}]
    r=rank_variants(rows,d)
    assert [x["code"] for x in r["base"]]==["A","B","C"]
    assert r["ret5"][0]["code"]=="B" and r["ret10"][0]["code"]=="A"
    s=summarize([{"status":"filled","return":10,"signal_date":"a"},{"status":"filled","return":-2,"signal_date":"b"},{"status":"waiting","signal_date":"b"}])
    assert s["signals"]==3 and s["trades"]==2 and s["mean"]==4 and s["without_best_day"]==-2
    assert summarize([])["mean"] is None
    exposure=summarize([{"status":"filled","return":-20,"signal_date":"a","blocked_exit_days":2},{"status":"uncertain_exit","entered":True,"mark_net_pct":-30,"signal_date":"b"},{"status":"waiting","signal_date":"c"}])
    assert exposure["entered"]==2 and exposure["pending_exits"]==1 and exposure["delayed_exits"]==1
    assert exposure["worst_pending_mark_pct"]==-30 and exposure["mean"]==-20
    return True
