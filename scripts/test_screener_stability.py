"""Offline deterministic regression for the real Pstock run and swing engine."""
import json, tempfile, contextlib, io
from datetime import date, timedelta, datetime
from pathlib import Path
from unittest.mock import patch
from statistics import mean
import swing_benchmark as swing
import opportunity_lab as lab
import opportunity_validation as validation
import swing_sensitivity as sensitivity
import history_integrity as hi


def fixture_bars():
    dates=[(date(2026,1,1)+timedelta(days=i)).isoformat() for i in range(160) if (date(2026,1,1)+timedelta(days=i)).weekday()<5][-90:]
    closes=[40+i*.1 for i in range(85)]+[48.4]*4+[48.7]
    return [[d,c-.05,c+(.2 if i>=84 else 1),c-(.2 if i>=84 else 1),c,1_000_000] for i,(d,c) in enumerate(zip(dates,closes))]


def stock_for(code, bars):
    b=bars[-1]
    return dict(code=code,name='測試'+code,market='上市' if int(code)%2 else '上櫃',date=b[0],open=b[1],high=b[2],low=b[3],close=b[4],volume=b[5])


def yahoo_fixture(rs, bars):
    quote={k:[b[i] for b in bars] for i,k in enumerate(('open','high','low','close','volume'),1)}
    return {'chart':{'result':[{'timestamp':[int(datetime.fromisoformat(b[0]).replace(tzinfo=rs.TZ).timestamp()) for b in bars], 'indicators':{'quote':[quote], 'adjclose':[{'adjclose':quote['close']}]}}]}}


def run_fixture(rs, *, fail_replay, include_missing=False, references=None, replay_calendars=None, full_stock_history=False, daily_inputs=None, action_ranges=None):
    histories={}
    for i in range(12):
        bars=fixture_bars()
        bars[-1][5]=1_200_000 if i%2==0 else 1_050_000
        histories[str(2101+i)]=bars
    if include_missing:
        bars=fixture_bars();bars[-1][5]=1_050_000;bars[-10][5]=None
        histories['2199']=bars
        # Latest day's volume can be repaired by the exact official snapshot.
        bars=fixture_bars();bars[-1][5]=None;histories['2198']=bars
    if full_stock_history:
        assert references is not None
        for code,bars in histories.items():
            prefix=[[r[0],35,36,34,35,1_000_000] for r in references["2330"] if r[0]<bars[0][0]]
            histories[code]=prefix+bars
    snapshots={code:stock_for(code,bars) for code,bars in histories.items()}
    if include_missing: snapshots['2198']['volume']=1_200_000
    day=next(iter(snapshots.values()))['date'];calendar=[b[0] for b in fixture_bars()]
    def get_json(url, **kwargs):
        code=url.split('/chart/')[1].split('.')[0]
        return yahoo_fixture(rs, references[code] if references is not None and code in references else histories[code])
    def replay_for(name):
        def replay(*args):
            if replay_calendars is not None:
                replay_calendars[name] = list(args[2])
            if name == "swing" and fail_replay:
                raise RuntimeError('intentional replay failure')
            if name == "swing":
                return {'status':'fixture_ok'}
            if name == "validation" and replay_calendars is not None:
                return {'status':'not_run_fixture','followup':{'status':'not_run_fixture'}}
            if name == "sensitivity" and replay_calendars is not None:
                return {'status':'not_run_fixture','limits':'fixture limits'}
            return {'status':'not_run_fixture'}
        return replay
    actual_select=swing.select
    def observed_select(inputs):
        if daily_inputs is not None and not daily_inputs:
            daily_inputs.extend((stock["code"],[b[0] for b in bars]) for stock,bars in inputs)
        return actual_select(inputs)
    def actions(first,last):
        if action_ranges is not None: action_ranges.append((first,last))
        return {},{}
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        for obj, key, value in [(rs,'CACHE_PATH',Path(tmp)/'cache.gz'),(rs,'OUTPUT',Path(tmp)/'screener.json'),(rs,'fetch_snapshots',lambda partial=None:(snapshots,{'上市':day,'上櫃':day},[])),(rs,'get_json',get_json),(rs,'fetch_official_actions',actions),(swing,'select',observed_select),(lab,'replay',replay_for('lab')),(validation,'replay',replay_for('validation')),(swing,'replay',replay_for('swing')),(sensitivity,'replay',replay_for('sensitivity'))]:
            stack.enter_context(patch.object(obj,key,value))
        if include_missing:
            # A real saved route must survive the strict historical OHLCV gate
            # for display only, without joining the scan or writing a close.
            plan = dict(setup="強勢平台整理", state="等待觸發", is_confirmed=False,
                        execution_plan=dict(stop=45, support=47, reference=48, trigger=48,
                                            target=55, ceiling=49, volume_floor=1.1))
            rs.cache_write({}, "", watch={calendar[-2]:dict(summary={"day":calendar[-2]},
                           lab_origins=dict(markets=["上市"],plans={"上市:2199":[plan]}))})
        if references is None:
            stack.enter_context(patch.object(rs,'fetch_reference_calendar',lambda d,**kw:(calendar,['fixture'],[])))
        with contextlib.redirect_stdout(io.StringIO()) as log:
            report=rs.run()
        assert json.loads(rs.OUTPUT.read_text()) == report, log.getvalue()
        cache=rs.cache_read()[0]
        if include_missing:
            w = report["daily_watch"]
            held = [x for x in w["tracking"] if x["code"]=="2199"]
            assert len(held)==1 and held[0]["volume_pending"] and held[0]["rank"] is None
            assert not any(x["code"]=="2199" for x in w["signals"]+w["nearby"]+w["candidates"])
        return report,cache


def timestamp_calendar_test(rs):
    """Feed actual Yahoo JSON shape, not already-parsed daily bars."""
    end = date.fromisoformat(fixture_bars()[-1][0])
    days = sorted((end-timedelta(days=i)).isoformat() for i in range(200)
                  if (end-timedelta(days=i)).weekday()<5)[-120:]
    assert len(days)==120
    day, gap = days[-1], days[-10]
    subject = [[d,100,111,99,110 if d==gap else 100,1_000_000] for d in days]

    def refs(indices=(), codes=("2330","0050")):
        out = {k:[[d,50,51,49,50,1_000_000] for d in days] for k in ("2330","0050")}
        for code in codes:
            for i in indices:
                out[code][i][1:] = [None]*5
        return out

    def calendar_for(rows, trade_day=day):
        audit = {}
        def feed(url, **kw):
            return yahoo_fixture(rs, rows[url.split('/chart/')[1].split('.')[0]])
        with patch.object(rs,"get_json",feed):
            try:
                calendar,_,_ = rs.fetch_reference_calendar(trade_day,audit=audit)
            except RuntimeError as exc:
                return None,audit,str(exc)
        return calendar,audit,None

    def signature(report):
        return {k:v for k,v in report["swing_benchmark"].items()
                if k not in ("replay","sensitivity")}

    normal_rows = refs()
    normal_cal, audit, error = calendar_for(normal_rows)
    assert normal_cal==days and audit["status"]=="ready" and error is None
    normal, _ = run_fixture(rs,fail_replay=False,references=normal_rows,full_stock_history=True)
    assert normal["status"]=="ready"
    assert (normal["swing_benchmark"]["qualified"],normal["swing_benchmark"]["confirmed"])==(12,6)
    cases = {"timestamp-normal":normal}
    # Codex reproduction: a complete third stock's 110 close must not disappear.
    for name, rows in (("normal", normal_rows),("single-empty",refs((-10,), ("2330",)))):
        calendar,audit,error = calendar_for(rows)
        assert calendar==days and audit["status"]=="ready" and error is None
        status,tail,_ = hi.recent_continuous_history(subject,calendar,day)
        assert status=="ready" and len(tail)==120 and mean(b[4] for b in tail[-20:])==100.5
        if name=="single-empty":
            assert audit["volume_date_evidence"]==[{"date":gap,"references":{"2330":"missing_ohlc"},"resolution":"positive_reference"}]
            single,_=run_fixture(rs,fail_replay=False,references=rows,full_stock_history=True)
            assert signature(single)==signature(normal)
            cases["timestamp-single-empty"]=single
    dual = refs((-10,))
    calendar,audit,error = calendar_for(dual)
    assert calendar is None and audit["status"]=="blocked" and audit["safe_sessions"]==9
    assert audit["unresolved_dates"]==[gap] and gap in error
    assert audit["volume_date_evidence"]==[{"date":gap,"references":{"2330":"missing_ohlc","0050":"missing_ohlc"},"resolution":"unresolved"}]
    # Timestamp metadata must never turn into an actual candle or price factor.
    st = {"code":"2330","market":"上市"}; missing_dates=set(); basis={}
    with patch.object(rs,"get_json",lambda *a,**kw:yahoo_fixture(rs,dual["2330"])):
        plain=rs.fetch_yahoo(st)
        parsed=rs.fetch_yahoo(st,basis,reference_gaps=missing_dates)
    assert parsed==plain and len(parsed)==119 and missing_dates=={gap}
    assert gap not in basis["2330"][0] and all(b[0]!=gap for b in parsed)
    # A complete array shorter than timestamps is also evidence of missing OHLC.
    short = yahoo_fixture(rs,normal_rows["2330"])
    short["chart"]["result"][0]["indicators"]["quote"][0]["close"].pop()
    trailing=set()
    with patch.object(rs,"get_json",lambda *a,**kw:short):
        assert len(rs.fetch_yahoo(st,reference_gaps=trailing))==119
    assert trailing=={day}
    # Timestamp dates preceding the retained 260 valid bars must not be
    # misclassified just because the valid-bar return value is truncated.
    long_days=[(date.fromisoformat(days[0])-timedelta(days=i)).isoformat()
               for i in range(200,0,-1)]+days
    long_rows=[[d,50,51,49,50,1_000_000] for d in long_days]
    truncated=set()
    with patch.object(rs,"get_json",lambda *a,**kw:yahoo_fixture(rs,long_rows)):
        assert len(rs.fetch_yahoo(st,reference_gaps=truncated))==260
    assert not truncated
    # Exact boundaries, contiguous gaps, and the first source day.
    for name, indices, safe_count, blocked in (
        ("dual-empty",(-10,),9,True),
        ("consecutive-recent",(-11,-10),9,True),
        ("window-first",(0,),119,False),
        ("consecutive-old",(-95,-94),93,False),
        ("boundary-93",(-94,),93,False),
        ("boundary-92",(-93,),92,True),
    ):
        rows = refs(indices); calls={}; inputs=[]
        report,cache = run_fixture(rs,fail_replay=False,references=rows,
                                  full_stock_history=True,replay_calendars=calls,daily_inputs=inputs)
        a=report["calendar_audit"]; expected=sorted(days[i] for i in indices)
        assert a["safe_sessions"]==safe_count and a["unresolved_dates"]==expected
        assert all(x["resolution"]=="unresolved" and set(x["references"].values())=={"missing_ohlc"} for x in a["volume_date_evidence"])
        if blocked:
            assert report["status"]=="unavailable" and a["status"]=="blocked"
            assert "swing_benchmark" not in report and not calls and not inputs
            assert all(d in "".join(report["errors"]) for d in expected)
        else:
            assert report["status"]=="ready" and a["status"]=="limited_history"
            assert signature(report)==signature(normal)
            assert len(calls)==4 and all(v==days[-safe_count:] for v in calls.values())
            assert len(inputs)==12 and all(ds==days[-safe_count:] for _,ds in inputs)
            assert all(len(v)==120 for v in cache.values())
            assert report["swing_benchmark"]["replay"]["calendar_scope"]["used_sessions"]==safe_count
            assert report["swing_benchmark"]["replay"]["calendar_scope"]["status"]=="limited"
        cases["timestamp-"+name]=report
    # An exact official snapshot establishes the last session, even if both
    # reference bars are blank. It does not insert a fictitious benchmark bar.
    latest = refs((-1,))
    calendar,audit,error = calendar_for(latest)
    assert calendar==days and error is None and audit["status"]=="ready"
    assert audit["volume_date_evidence"]==[{"date":day,"references":{"2330":"missing_ohlc","0050":"missing_ohlc"},"resolution":"official_snapshot"}]
    opened,_=run_fixture(rs,fail_replay=False,references=latest,full_stock_history=True)
    assert signature(opened)==signature(normal) and opened["market_date"]==day
    cases["timestamp-latest-official"]=opened
    # trade_day is obtained ONLY from official snapshots in run(). Without
    # any snapshot, a Yahoo timestamp cannot declare today a trading session.
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        def forbidden(*a,**kw):
            raise AssertionError("no official snapshot: must not start selection")
        for key,value in (("OUTPUT",Path(tmp)/"screener.json"),("CACHE_PATH",Path(tmp)/"cache.gz"),
                          ("fetch_snapshots",lambda partial=None:({}, {}, ["fixture official unavailable"])),
                          ("fetch_reference_calendar",forbidden),("get_json",forbidden)):
            stack.enter_context(patch.object(rs,key,value))
        with contextlib.redirect_stdout(io.StringIO()):
            unavailable=rs.run()
        assert unavailable["status"]=="unavailable" and unavailable["market_date"] is None
        assert "swing_benchmark" not in unavailable and not rs.CACHE_PATH.exists()
        assert json.loads(rs.OUTPUT.read_text())==unavailable
    cases["timestamp-no-official"]=unavailable
    # Stale snapshots can only produce a report for their actual earlier date.
    # Feed a later all-null timestamp from both sources; it must not become
    # the report date or a fabricated K. The previous official day is unchanged.
    next_day=(end+timedelta(days=1)).isoformat()
    stale_rows=refs()
    for rows in stale_rows.values(): rows.append([next_day,None,None,None,None,None])
    stale, _ = run_fixture(rs,fail_replay=False,references=stale_rows,full_stock_history=True)
    assert stale["market_date"]==day and stale["market_date"]!=next_day
    assert stale["calendar_audit"]["safe_end"]==day and signature(stale)==signature(normal)
    cases["timestamp-stale-official"]=stale
    # Verified closures still override timestamp-only observations.
    closure=sorted(hi.VERIFIED_CLOSURES)[0]
    end2=date.fromisoformat(closure)+timedelta(days=5)
    closure_days=sorted((end2-timedelta(days=i)).isoformat() for i in range(200)
                        if (end2-timedelta(days=i)).weekday()<5)[-120:]
    closed={k:[[d,None,None,None,None,None] if d in hi.VERIFIED_CLOSURES else
               [d,50,51,49,50,1_000_000] for d in closure_days] for k in ("2330","0050")}
    calendar,audit,error=calendar_for(closed,closure_days[-1])
    assert error is None and calendar==[d for d in closure_days if d not in hi.VERIFIED_CLOSURES]
    assert not audit["unresolved_dates"] and all(x["resolution"]=="verified_closed" for x in audit["volume_date_evidence"])
    print("TIMESTAMP CALENDAR SELF TEST PASS: 120/100.5 single; dual blocked; consecutive; first; 93/92; official/latest/stale; closure; no fake bars/factors")
    return cases


def plan_test():
    import daily_watch as watch
    import plan_tracker as tracker
    prior = [bar for bar in fixture_bars() if bar[0] < "2026-06-01"]
    stock = stock_for("2200", prior)
    p = dict(stop=46, support=47, reference=47.5, ceiling=48, trigger=50,
             target=53, volume_floor=.9)
    wait = dict(state="等待回踩", is_confirmed=False, setup="強勢支撐回踩",
                execution_plan=p, score=90)
    bars = [["2026-06-01", 48, 49, 47, 47.2, 600000],
            ["2026-06-02", 47.2, 49, 47.1, 48.1, 1500000]]
    original = prior[-1][0]
    pending = tracker.advance(wait, prior, bars[:1], False)
    assert pending["touched"] == bars[0][0] and not pending["is_confirmed"]
    ok = tracker.advance(wait, prior, bars, True)
    assert ok["is_confirmed"] and ok["origin"] == original and ok["rebuilt"]
    assert tracker.advance(wait, prior, bars + [bars[-1]], False) is None
    assert tracker.advance(wait, prior, [bars[0], ["2026-06-02",47,49,46,48,1500000]], False) is None
    assert tracker.advance(wait, prior, [bars[0]]*5, False) is None
    assert tracker.advance(wait, prior, [bars[0]]*4 + [bars[1]], False)["is_confirmed"]
    assert tracker.advance(wait, prior, [bars[0]]*5 + [bars[1]], False) is None
    assert tracker.advance(wait, prior, [bars[1]], False)["is_confirmed"] is False
    frozen = {original: {"summary":{"day":original}, "lab_origins": {"markets": ["上櫃"], "plans": {"上櫃:2200": [wait]}}}}
    dates = [original, bars[0][0]]
    found = tracker.follow(stock, prior+bars, dates, frozen, lambda *_:False, lambda *_:({},None))
    assert len(found)==1 and not found[0]["rebuilt"] and found[0]["is_confirmed"]
    assert tracker.follow(stock, prior+bars[1:], dates, frozen, lambda *_:False)==[]
    x = watch.features(stock, prior+bars)
    blocked = dict(setup="初期轉強", state="等待收盤確認", ready=False,
                   stop=46, trigger=49, floor=47, cap=48.9, target=55, support=47)
    watch.classify(x, blocked, [], [], prior+bars)
    assert x["stage"]=="wait" and x["plans"][0]["label"]=="風控不符"
    watch.classify(x, blocked, [wait], [], prior+bars)
    assert x["stage"]=="near" and x["plans"][0]["label"]=="等待回踩"
    watch.classify(x, blocked, [wait,dict(ok, score=1)], [], prior+bars)
    assert x["stage"]=="confirmed" and x["plans"][0]["origin"]==original
    plan = x["plans"][0]
    assert plan["above_cap"] and plan["elapsed"] == 2 and "超出原風控上限" in plan["action"]
    assert plan["reference_gap_pct"] == 1.26 and plan["stop_gap_pct"] == 4.37
    assert watch.open_range(76.4, 76.83095238095238, False) == [76.4, 76.7]
    assert watch.open_range(50, 50.3, True) == [50.1, 50.2]
    assert watch.open_range(49.99, 50.05, False) == []
    assert watch.open_range(99.98, 100.6, False) == [100, 100]
    # Only the next open may fill. A later lower open cannot rescue this plan.
    high_open = ["2026-06-03", 48, 49, 47, 48, 1200000]
    later = ["2026-06-04", 47.2, 55, 47, 54, 1500000]
    miss = validation.simulate(wait, prior, bars+[high_open,later])
    assert miss == {"status":"open_over_cap"}
    assert validation.summarize([miss])["entered"] == 0

    # Same plan, different corporate action evidence; never rewrite its prices.
    market, code = stock["market"], stock["code"]
    sources = {market: {"parsed_windows":1, "errors":[]}}
    event_day = bars[-1][0]
    clean = {code: ({},set(),True)}
    index = tracker.action_index({market:{(code,original):{"kind":"息"}}}, sources, clean)
    verified = tracker.follow(stock,prior+bars,dates,frozen,lambda *_:False,index)
    assert verified[0]["is_confirmed"] and not verified[0]["incomplete"]
    unknown = tracker.action_index({}, {}, {})
    unverified = tracker.follow(stock,prior+bars,dates,frozen,lambda *_:False,unknown)[0]
    assert unverified["gap_reason"] == "首次回踩" and not unverified["is_confirmed"]
    outage = tracker.action_index({}, {market:{"parsed_windows":1,
        "errors":[{"start":event_day, "end":event_day}]}}, clean)
    uncertain = tracker.follow(stock,prior+bars,dates,frozen,lambda *_:False,outage)
    assert uncertain[0]["gap_reason"] == "收盤確認" and uncertain[0]["touched"] == bars[0][0]
    watch.classify(x,None,uncertain,[],prior+bars)
    assert x["stage"] == "wait" and x["needs_review"] and x["plans"][0]["opening"] is None
    assert x["plans"][0]["label"] == "事件來源待核" and not x["plans"][0]["action_day"]
    assert tracker.advance(wait,prior,bars+[later],False,gap_from=later[0]) is None
    # Dot's paired counterexample: the identical low must not delete the plan
    # on a missing feed or be stored as proof of a corporate action.
    old = dict(wait,execution_plan=dict(p,stop=99.5,reference=100,support=99.8,
                                      trigger=101,ceiling=101,target=105))
    prev = prior[:-1]+[[original,100,101,100,100,1000000]]
    down = [[bars[0][0],99.2,99.7,99.1,99.4,1000000]]
    assert tracker.advance(old,prev,down,False) is None
    assert tracker.advance(old,prev,down,False,{bars[0][0]:"息"})["action_kind"] == "息"
    lost = tracker.advance(old,prev,down,False,gap_from=original)
    assert lost["gap_reason"] == "觸及失敗線" and not lost["is_confirmed"]
    quiet = [[bars[0][0],48,49,48,48.2,1000000]]
    assert not tracker.advance(wait,prior,quiet,False,gap_from=original).get("gap_day")
    report, saved = watch.build([],event_day,dates,frozen,eligible_at=lambda *_:False,
                                follow_only=[(stock,prior+bars)],actions=outage)
    assert report["tracking"][0]["needs_review"] and not report["signals"] and not saved[event_day]["events"]
    restored, _ = watch.build([],event_day,dates,saved,eligible_at=lambda *_:False,
                              follow_only=[(stock,prior+bars)],actions=index)
    assert restored["signals"][0]["plans"][0]["opening"]
    for official, basis in (({market:{(code,event_day):{"kind":"息"}}},clean),
                            ({}, {code:({}, {event_day}, True)})):
        index = tracker.action_index(official, sources, basis)
        held = tracker.follow(stock,prior+bars,dates,frozen,lambda *_:False,index)
        watch.classify(x,None,held,[],prior+bars)
        assert x["needs_review"] and x["stage"] == "wait"
        assert x["plans"][0]["stage"] == "review" and x["plans"][0]["close_rr"] is None
        assert held[0]["execution_plan"] == p and held[0]["action_day"] == event_day
        remembered = {**frozen, event_day: {"events": {"上櫃:2200":{event_day:"息"}}}}
        assert tracker.follow(stock,prior+bars+[later],dates+[event_day],remembered,lambda *_:False,unknown)[0]["action_day"] == event_day
        gap = [bars[0], [event_day, 30, 32, 29, 30, 1200000]]
        assert tracker.follow(stock,prior+gap,dates,frozen,lambda *_:False,index)[0]["action_day"] == event_day
        watch.classify(x,None,held+[ok],[],prior+bars)
        assert x["stage"] == "confirmed" and x["needs_review"]
    assert tracker.advance(wait,prior,bars+[later],False,{later[0]:"息"}) is None


def closure_test(rs):
    """Two frozen routes on one symbol; a later full outage cannot reopen one."""
    import daily_watch as watch
    import plan_tracker as tracker
    prior = fixture_bars()[:-1] + [["2026-12-14",100,101,100,100,1000000]]
    sessions = ["2026-12-15","2026-12-16","2026-12-17","2026-12-18","2026-12-21","2026-12-22"]
    bars = [[d,99.2,99.7,99.1,99.4,1200000] for d in sessions]
    bars[2][3] = 97
    stock = stock_for("2200",prior)
    origin = prior[-1][0]
    def route(stop):
        return dict(state="等待觸發", setup="強勢平台整理", is_confirmed=False,
                    execution_plan=dict(stop=stop, support=100, reference=101, ceiling=102,
                                        trigger=101, target=110, volume_floor=1.1))
    plans = [route(99.5),route(98)]
    history = {origin:dict(summary=dict(day=origin),lab_origins=dict(
        markets=["上櫃"],plans={"上櫃:2200":plans}))}
    complete = tracker.action_index({}, {"上櫃":{"parsed_windows":1}}, {"2200":({},set(),True)})
    outage = tracker.action_index({}, {"上櫃":{"parsed_windows":0}}, {})
    def run(n, snapshots, source):
        return watch.build([],sessions[n-1],[origin]+sessions,snapshots,eligible_at=lambda *_:False,
                           follow_only=[(stock,prior+bars[:n])],actions=source)
    first, history = run(1, history, complete)
    assert first["sessions"][-1]["closed_reasons"] == {"invalidated":1}
    with tempfile.TemporaryDirectory() as tmp, patch.object(rs, "CACHE_PATH", Path(tmp)/"test.gz"):
        rs.cache_write({}, "", watch=history)
        history = {}
        rs.cache_read(history)
    for n in (1,2,3,4,5):
        result, history = run(n,history,outage)
        assert not result["signals"] and len(result["tracking"]) == 1
        remaining = result["tracking"][0]["plans"]
        assert len(remaining) == 1 and remaining[0]["stop"] == 98
        assert remaining[0]["elapsed"] == n and remaining[0]["origin"] == origin
        if n >= 3:
            assert remaining[0]["label"] == "事件來源待核" and remaining[0]["gap_day"] == sessions[2]
    assert result["sessions"][-1]["closed_reasons"] == {"expired_source_review":1}
    assert not run(6,history,outage)[0]["tracking"]
    # A confirmed signal belongs to its own close only, even if the next feed fails.
    bars[0] = [sessions[0],100,103,100,102,1500000]
    past = {origin:history[origin]}
    result, past = run(1,past,complete)
    assert result["signals"] and result["sessions"][-1]["closed_reasons"] == {"confirmed":2}
    repeated, past = run(1,past,outage)
    assert repeated["signals"] and not repeated["signals"][0]["needs_review"]
    assert not run(2,past,outage)[0]["tracking"]
    # Partial quotes can display an original plan, never confirm or close it.
    def held(n, saved):
        return watch.build([],sessions[n-1],[origin]+sessions,saved,
                           volume_review=[(stock,[sessions[0]])],actions=complete)
    base = {origin:history[origin]}
    first, saved = held(1,base)
    assert not first["signals"] and not first["nearby"] and not first["candidates"]
    assert first["tracking"][0]["plans"][0]["label"] == "成交量待核"
    assert not saved[sessions[0]]["closed"] and first["tracking"][0]["rank"] is None
    fixed, _ = run(1,saved,complete)
    assert fixed["signals"] and not fixed["signals"][0]["needs_review"]
    assert not run(2,saved,complete)[0]["signals"]  # no retroactive signal
    assert not held(2,past)[0]["tracking"]  # verified closed plans stay closed
    assert not held(1,{})[0]["tracking"]  # no invented plans
    for n in (2,3,4,5):
        result,saved = held(n,saved)
        assert result["tracking"][0]["plans"][0]["elapsed"] == n
        assert not saved[sessions[n-1]]["closed"]
    assert not held(6,saved)[0]["tracking"]


def notice_test(rs):
    import daily_watch as watch
    now = datetime(2026,12,19,12,tzinfo=rs.TZ)
    def feed(url, **kw):
        if "holidaySchedule" in url:
            return dict(stat="ok", queryYear=2026, fields=["日期","名稱"],
                        data=[["2026-12-25","行憲紀念日"], ["2026-12-21","開始交易日"]])
        if "twse" in url:
            return [dict(Code="1111",Date=d) for d in ["1151218","1151223","1151221","1151230"]]
        return [dict(SecuritiesCompanyCode="2222",ExRrightsExDividendDate="1151228")]
    with patch.object(rs,"get_json",side_effect=feed) as request:
        assert not rs.upcoming_notices("2026-12-17",now)["markets"]
        request.assert_not_called()
        n = rs.upcoming_notices("2026-12-18",now)
    assert n["sessions"] == ["2026-12-"+d for d in ("21","22","23","24","28","29")]
    assert n["markets"]["上市"]["dates"] == {"1111":"2026-12-21"}
    assert n["markets"]["上櫃"]["dates"] == {"2222":"2026-12-28"}
    with patch.object(rs,"get_json",side_effect=lambda url,**kw:
                      [dict(SecuritiesCompanyCode="1111",ExRrightsExDividendDate="1151228")]
                      if "tpex" in url else feed(url)):
        conflict = rs.upcoming_notices("2026-12-18",now)
    assert conflict["conflicts"] == ["1111"]
    x = dict(plans=[dict(stage="confirmed",opening=[99,100])],stage="confirmed",market="上市",code="1111")
    watch.annotate_notices(x,conflict)
    assert x["notice_conflict"] and not x["notice_checked"] and "不可" in x["next"]
    assert not x.get("notice_day") and x["plans"][0]["opening"] is None
    with patch.object(rs,"get_json",side_effect=feed):
        assert rs.planned_sessions("2026-12-24",1) == ["2026-12-28"]
    with patch.object(rs,"get_json",side_effect=lambda url,**kw:
                      [] if "tpex" in url else feed(url)):
        partial = rs.upcoming_notices("2026-12-18",now)
        assert not partial["markets"]["上櫃"]["ok"] and partial["markets"]["上市"]["ok"]
    for market,code in [("上市","1111"),("上櫃","2222")]:
        plan = dict(stage="confirmed", opening=[99,100], action="check")
        x = dict(plans=[plan], market=market, code=code, stage="confirmed")
        watch.annotate_notices(x,n)
        assert x["stage"] == "confirmed" and x["notice_checked"]
        if market == "上市":
            assert x["open_review"] and plan["opening"] is None and "待核" in x["next"]
        else:
            assert not x.get("open_review") and plan["opening"] == [99,100]


def watch_test(rs):
    import daily_watch as watch
    bars = fixture_bars()
    dates = [b[0] for b in bars]
    inputs = [(stock_for(str(2200+i), bars), bars) for i in range(55)]
    inputs[-1] = (inputs[-1][0], [*bars[:-1], [*bars[-1][:5], 1_200_000]])
    first, saved = watch.build(inputs, dates[-1], dates, {})
    assert len(first["candidates"]) == 50
    assert any(x["rank"] > 50 and x["code"] == "2254" for x in first["signals"])
    assert watch.build(inputs, dates[-1], dates, saved)[0] == first
    prior = [(s, b[:-1]) for s,b in inputs]
    _, yesterday = watch.build(prior, dates[-2], dates, {})
    with tempfile.TemporaryDirectory() as tmp, patch.object(rs, "CACHE_PATH", Path(tmp)/"test.gz"):
        rs.cache_write({}, "", watch=yesterday)
        loaded = {}
        rs.cache_read(loaded)
        assert loaded == yesterday
    today, _ = watch.build(inputs, dates[-1], dates, loaded)
    assert len(today["sessions"]) == 2
    assert today["signals"][-1]["update"] == "新確認"
    with patch.object(swing, "identify", return_value=None), patch.object(lab, "find_opportunities", return_value=(None, [])):
        empty, _ = watch.build(inputs, dates[-1], dates, loaded)
    assert not empty["signals"] and not empty["nearby"]
    assert [(r["code"], r["score"]) for r in empty["candidates"]] == [
        (r["code"], r["score"]) for r in today["candidates"]]
    assert all(0 <= r["heat"] <= 10 for r in today["candidates"])


def run_self_test(rs, preview_dir=None):
    """Exercise real parser, gzip cache, production run/select, and error isolation.

    All stock/date/market inputs are synthetic and network-free. Other historical
    replay functions are stubbed so this is not a market scan or six-round replay.
    """
    plan_test()
    closure_test(rs)
    notice_test(rs)
    watch_test(rs)
    good, _ = run_fixture(rs, fail_replay=False)
    assert len(good["daily_watch"]["candidates"]) == 12
    failed, _ = run_fixture(rs, fail_replay=True)
    g, f = good["swing_benchmark"], failed["swing_benchmark"]
    expected_codes = ["2101", "2103", "2105", "2107", "2109", "2111",
                      "2102", "2104", "2106", "2108"]
    assert good["status"] == failed["status"] == "ready"
    assert g["status"] == f["status"] == "ready"
    assert (g["evaluated"], g["qualified"], g["confirmed"]) == (12, 12, 6)
    assert [x["code"] for x in g["candidates"]] == expected_codes
    assert {k:v for k,v in g.items() if k!="replay"} == {k:v for k,v in f.items() if k!="replay"}
    assert f["replay"] == {"status":"error", "error":"intentional replay failure"}
    # Every other field in the complete daily report is preserved (timestamps
    # may differ when the two local calls cross a second boundary).
    assert {k:v for k,v in good.items() if k not in ("updated_at","swing_benchmark")} == {k:v for k,v in failed.items() if k not in ("updated_at","swing_benchmark")}

    bars = fixture_bars(); bars[-1][5] = 1_050_000
    stock = stock_for("2199", bars)
    dates = [b[0] for b in bars]
    assert swing.identify(stock,bars)["ready"] is False
    assert bars[-1][5]/mean(b[5] for b in bars[-21:-1]) == 1.05
    # Genuine zero is preserved even at the same position as the null fixture.
    zero = [b[:] for b in bars]; zero[-10][5] = 0
    with patch.object(rs,"get_json",lambda *a,**kw:yahoo_fixture(rs,zero)):
        parsed_zero = rs.fetch_yahoo(stock)
    assert parsed_zero[-10][5] == 0 and hi.valid_bar(parsed_zero[-10])
    assert hi.recent_continuous_history(parsed_zero,dates,dates[-1])[0] == "ready"
    assert swing.identify(stock,parsed_zero)["ready"] is True
    assert abs(parsed_zero[-1][5]/mean(b[5] for b in parsed_zero[-21:-1])-1.1052631579)<1e-8
    # Missing shares must be retained as null, never enter select or its volume mean.
    missing = [b[:] for b in bars]; missing[-10][5] = None
    with patch.object(rs,"get_json",lambda *a,**kw:yahoo_fixture(rs,missing)):
        parsed = rs.fetch_yahoo(stock)
    assert parsed[-10][5] is None and not hi.valid_bar(parsed[-10])
    assert hi.valid_bar(parsed[-10],allow_missing_volume=True)
    assert hi.missing_volume_days(parsed)==[dates[-10]]
    assert hi.recent_continuous_history(parsed,dates,dates[-1]) == ("gap",parsed[-9:],[dates[-10]])
    # The same date in the original zero cache is NOT bulk converted. If the
    # source now explicitly reports null, that particular refreshed row is replaced.
    cached={stock["code"]:parsed_zero}
    done,fail,n,_=hi.refresh_prices([stock],cached,lambda _:parsed,1,workers=1)
    assert done=={stock["code"]} and not fail and n==1
    assert cached[stock["code"]][-10][5] is None
    with tempfile.TemporaryDirectory() as tmp,patch.object(rs,"CACHE_PATH",Path(tmp)/"test.gz"):
        rs.cache_write({"known_zero":parsed_zero,"known_missing":parsed},"")
        loaded,_,_=rs.cache_read()
        assert loaded["known_zero"][-10][5]==0 and loaded["known_missing"][-10][5] is None
    # Array absence and truncation are missing volume, not missing OHLC or zero.
    short = yahoo_fixture(rs,bars)
    short["chart"]["result"][0]["indicators"]["quote"][0]["volume"] = [1_000_000]
    with patch.object(rs,"get_json",lambda *a,**kw:short):
        truncated=rs.fetch_yahoo(stock)
    assert len(truncated)==len(bars) and truncated[0][5]==1_000_000 and all(b[5] is None for b in truncated[1:])
    absent = yahoo_fixture(rs,bars)
    del absent["chart"]["result"][0]["indicators"]["quote"][0]["volume"]
    with patch.object(rs,"get_json",lambda *a,**kw:absent):
        no_volume=rs.fetch_yahoo(stock)
    assert len(no_volume)==len(bars) and all(b[5] is None for b in no_volume)
    # A later verified complete tail is still usable; old missing data must not
    # permanently disqualify a stock with 70 consecutive valid sessions.
    ancient=[b[:] for b in bars]; ancient[0][5]=None
    assert hi.recent_continuous_history(ancient,dates,dates[-1])[0]=="ready"
    # Actual run: one current-day null is repaired from the verified official
    # same-stock snapshot; one historical null stays null and is excluded.
    mixed,cache=run_fixture(rs,fail_replay=True,include_missing=True)
    assert mixed["status"]=="partial" and (mixed["history_ready"],mixed["eligible"])==(13,14)
    assert cache["2198"][-1][5]==1_200_000 and cache["2199"][-10][5] is None
    assert mixed["history_volume_missing"]==[{"code":"2199","name":"測試2199","dates":[dates[-10]],"history_status":"gap","continuous_bars":9}]
    assert any(x["code"]=="2199" and x["missing"]==[dates[-10]] for x in mixed["history_gaps"])
    assert (mixed["swing_benchmark"]["qualified"],mixed["swing_benchmark"]["confirmed"])==(13,7)
    assert any(x["code"]=="2198" and x["ready"] for x in mixed["swing_benchmark"]["candidates"])
    assert all(x["code"]!="2199" for x in mixed["swing_benchmark"]["candidates"])
    # Calendar must not compress away a missing-volume market session if both
    # benchmark feeds have no positive-volume proof of that date.
    with patch.object(rs,"fetch_yahoo",lambda s,**kw:parsed if s["code"]=="2330" else bars):
        calendar,_,_=rs.fetch_reference_calendar(dates[-1])
        assert calendar==dates
    with patch.object(rs,"fetch_yahoo",lambda _,**kw:parsed):
        try:
            rs.fetch_reference_calendar(dates[-1])
        except RuntimeError as exc:
            assert dates[-10] in str(exc) and "成交量缺漏" in str(exc)
        else:
            raise AssertionError("missing benchmark session silently compressed")
    # Actual fetch_reference_calendar -> daily run -> the unchanged select().
    # Two synthetic benchmark histories with 240 sessions ending on the same
    # trade_day. Gap at -200 leaves 40 earlier verified and 199 later sessions.
    end = date.fromisoformat(dates[-1])
    ref_dates = sorted((end-timedelta(days=i)).isoformat() for i in range(400)
                       if (end-timedelta(days=i)).weekday()<5)[-240:]
    assert len(ref_dates)==240 and ref_dates[-1]==dates[-1]
    def refs_at(index=None, volume=None):
        out={k:[[d,50,51,49,50,1_000_000] for d in ref_dates] for k in ("2330","0050")}
        if index is not None:
            for bars in out.values(): bars[index][5]=volume
        return out
    normal_refs=refs_at()
    normal_calls={}
    normal,_=run_fixture(rs,fail_replay=False,references=normal_refs,replay_calendars=normal_calls)
    assert normal["calendar_audit"]["safe_sessions"]==240
    assert all(v==ref_dates for v in normal_calls.values()) and len(normal_calls)==4
    def daily_signature(report):
        return {k:v for k,v in report["swing_benchmark"].items() if k not in ("replay","sensitivity")}
    assert daily_signature(normal)==daily_signature(good)
    assert normal["candidates"]==good["candidates"] and normal["entry_summary"]==good["entry_summary"]
    old_refs=refs_at(-200,None)
    old_date=ref_dates[-200]
    old_audit={}
    with patch.object(rs,"fetch_yahoo",lambda st,**kw:old_refs[st["code"]]):
        full,src,warnings=rs.fetch_reference_calendar(dates[-1],audit=old_audit)
    assert full==[d for d in ref_dates if d!=old_date] and len(full)==239
    assert old_audit["safe_sessions"]==199 and old_audit["unresolved_dates"]==[old_date]
    assert old_audit["safe_start"]==ref_dates[-199] and old_date in warnings[0]
    old_calls={}
    old,_=run_fixture(rs,fail_replay=False,references=old_refs,replay_calendars=old_calls)
    assert old["status"]=="ready" and daily_signature(old)==daily_signature(normal)
    assert all(v==ref_dates[-199:] for v in old_calls.values()) and len(old_calls)==4
    assert old_date in "".join(old["warnings"])
    for replay in (old["opportunity_lab"]["replay"],old["opportunity_lab"]["execution_replay"],
                   old["opportunity_lab"]["execution_replay"]["followup"],old["swing_benchmark"]["replay"],old["swing_benchmark"]["sensitivity"]):
        assert replay["calendar_scope"]["status"]=="limited"
        assert replay["calendar_scope"]["used_sessions"]==199 and old_date in replay.get("limitations",replay.get("limits",""))
    # Ensure a stock with valid bars on both sides of the calendar uncertainty
    # cannot bridge it, yet the old cache and official audit range stay intact.
    normal_inputs=[]; old_inputs=[]; ranges=[]; old_full_calls={}
    normal_full,_=run_fixture(rs,fail_replay=False,references=normal_refs,
                             full_stock_history=True,daily_inputs=normal_inputs)
    old_full,old_cache=run_fixture(rs,fail_replay=False,references=old_refs,
                                   full_stock_history=True,daily_inputs=old_inputs,
                                   replay_calendars=old_full_calls,action_ranges=ranges)
    assert len(normal_inputs)==len(old_inputs)==12
    assert all(ds==ref_dates for _,ds in normal_inputs)
    assert all(ds==ref_dates[-199:] for _,ds in old_inputs)
    assert all(len(v)==240 for v in old_cache.values())
    assert ranges==[(ref_dates[0],ref_dates[-1])]
    assert daily_signature(normal_full)==daily_signature(old_full)
    assert old_date in old_full["swing_benchmark"]["sensitivity"]["limits"]
    old_error,_=run_fixture(rs,fail_replay=True,references=old_refs)
    assert daily_signature(old_error)==daily_signature(normal)
    assert old_error["swing_benchmark"]["replay"]["status"]=="error"
    assert old_error["swing_benchmark"]["replay"]["calendar_scope"]["status"]=="limited"
    # Inside the actual finite window, do not score on a compressed calendar.
    for index in (-10,-93):
        blocked_calls={}
        blocked,_=run_fixture(rs,fail_replay=False,references=refs_at(index,None),replay_calendars=blocked_calls)
        assert blocked["status"]=="unavailable" and "swing_benchmark" not in blocked
        assert blocked["calendar_audit"]["status"]=="blocked" and ref_dates[index] in blocked["calendar_audit"]["unresolved_dates"]
        assert not blocked_calls
    boundary,_=run_fixture(rs,fail_replay=False,references=refs_at(-94,None))
    assert boundary["status"]=="ready" and boundary["calendar_audit"]["safe_sessions"]==93
    # True zero on BOTH references: unknown old date is explicit (not a
    # holiday); an unknown recent date blocks. Latest official snapshot proves
    # its exact date even if both benchmark volumes are genuinely zero.
    old_zero,_=run_fixture(rs,fail_replay=False,references=refs_at(-200,0))
    assert daily_signature(old_zero)==daily_signature(normal)
    assert old_zero["calendar_audit"]["volume_date_evidence"]==[{"date":old_date,"references":{"2330":"zero","0050":"zero"},"resolution":"unresolved"}]
    zero_blocked,_=run_fixture(rs,fail_replay=False,references=refs_at(-10,0))
    assert zero_blocked["status"]=="unavailable" and zero_blocked["calendar_audit"]["status"]=="blocked"
    zero_open,_=run_fixture(rs,fail_replay=False,references=refs_at(-1,0))
    assert daily_signature(zero_open)==daily_signature(normal)
    assert zero_open["calendar_audit"]["volume_date_evidence"]==[{"date":ref_dates[-1],"references":{"2330":"zero","0050":"zero"},"resolution":"official_snapshot"}]
    assert zero_open["calendar_audit"]["safe_sessions"]==240
    # One positive benchmark establishes a historical session, not a fill.
    one=refs_at(-10,0); one["0050"][-10][5]=1_000_000
    one_open,_=run_fixture(rs,fail_replay=False,references=one)
    assert daily_signature(one_open)==daily_signature(normal)
    assert one_open["calendar_audit"]["volume_date_evidence"][0]["resolution"]=="positive_reference"
    # Verified real closure dates override null/zero observations. Use the
    # existing closure list, not a synthetic inference from weekday/volume.
    closure=sorted(hi.VERIFIED_CLOSURES)[0]
    closure_end=date.fromisoformat(closure)+timedelta(days=5)
    cd=sorted((closure_end-timedelta(days=i)).isoformat() for i in range(400)
              if (closure_end-timedelta(days=i)).weekday()<5)[-200:]
    if cd[-1] in hi.VERIFIED_CLOSURES:
        raise AssertionError("bad closure fixture end")
    close_rows=[[d,50,51,49,50,0 if d in hi.VERIFIED_CLOSURES else 1_000_000] for d in cd]
    closure_audit={}
    with patch.object(rs,"fetch_yahoo",lambda _,**kw:close_rows):
        closed_calendar,_,_=rs.fetch_reference_calendar(cd[-1],audit=closure_audit)
    assert closed_calendar==[d for d in cd if d not in hi.VERIFIED_CLOSURES]
    assert not closure_audit["unresolved_dates"] and all(x["resolution"]=="verified_closed" for x in closure_audit["volume_date_evidence"])
    calendar_cases={"calendar-normal":normal,"calendar-old-null":old,"calendar-recent-null":blocked,
                    "calendar-old-replay-error":old_error,"calendar-old-zero":old_zero,
                    "calendar-recent-zero":zero_blocked,"calendar-official-open":zero_open}
    print("CALENDAR SELF TEST PASS: 240/239 verified, 199 safe; 12 qualified/6 confirmed, unchanged top10; 93-bar boundary; zero/open/closure; replay scoped")
    calendar_cases.update(timestamp_calendar_test(rs))
    if preview_dir is not None:
        p=Path(preview_dir); (p/"data").mkdir(parents=True,exist_ok=True)
        # Same production JSON and actual page entry, but clearly synthetic data.
        for name, payload in (("normal",good),("replay-error",failed),("missing-volume",mixed)):
            (p/"data"/f"{name}.json").write_text(json.dumps(payload,ensure_ascii=False),encoding="utf-8")
        for name,payload in calendar_cases.items():
            (p/"data"/f"{name}.json").write_text(json.dumps(payload,ensure_ascii=False),encoding="utf-8")
        (p/"data"/"screener.json").write_text(json.dumps(old,ensure_ascii=False),encoding="utf-8")
    print("SCREENER STABILITY SELF TEST PASS: 12 qualified, 6 confirmed, 10 unchanged; null/zero/official repair/unknown history/calendar")
    return True


if __name__ == "__main__":
    import argparse, run_screener as rs
    parser=argparse.ArgumentParser()
    parser.add_argument("--preview-dir")
    args=parser.parse_args()
    run_self_test(rs,args.preview_dir)
