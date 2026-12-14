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
        for obj, key, value in [(rs,'CACHE_PATH',Path(tmp)/'cache.gz'),(rs,'OUTPUT',Path(tmp)/'screener.json'),(rs,'fetch_snapshots',lambda:(snapshots,{'上市':day,'上櫃':day},[])),(rs,'get_json',get_json),(rs,'fetch_official_actions',actions),(swing,'select',observed_select),(lab,'replay',replay_for('lab')),(validation,'replay',replay_for('validation')),(swing,'replay',replay_for('swing')),(sensitivity,'replay',replay_for('sensitivity'))]:
            stack.enter_context(patch.object(obj,key,value))
        if references is None:
            stack.enter_context(patch.object(rs,'fetch_reference_calendar',lambda d,**kw:(calendar,['fixture'],[])))
        with contextlib.redirect_stdout(io.StringIO()) as log:
            report=rs.run()
        assert json.loads(rs.OUTPUT.read_text()) == report, log.getvalue()
        cache=rs.cache_read()[0]
        return report,cache

def run_self_test(rs, preview_dir=None):
    """Exercise real parser, gzip cache, production run/select, and error isolation.

    All stock/date/market inputs are synthetic and network-free. Other historical
    replay functions are stubbed so this is not a market scan or six-round replay.
    """
    good, _ = run_fixture(rs, fail_replay=False)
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
    with patch.object(rs,"fetch_yahoo",lambda s:parsed if s["code"]=="2330" else bars):
        calendar,_,_=rs.fetch_reference_calendar(dates[-1])
        assert calendar==dates
    with patch.object(rs,"fetch_yahoo",lambda _:parsed):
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
    with patch.object(rs,"fetch_yahoo",lambda st:old_refs[st["code"]]):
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
    with patch.object(rs,"fetch_yahoo",lambda _:close_rows):
        closed_calendar,_,_=rs.fetch_reference_calendar(cd[-1],audit=closure_audit)
    assert closed_calendar==[d for d in cd if d not in hi.VERIFIED_CLOSURES]
    assert not closure_audit["unresolved_dates"] and all(x["resolution"]=="verified_closed" for x in closure_audit["volume_date_evidence"])
    calendar_cases={"calendar-normal":normal,"calendar-old-null":old,"calendar-recent-null":blocked,
                    "calendar-old-replay-error":old_error,"calendar-old-zero":old_zero,
                    "calendar-recent-zero":zero_blocked,"calendar-official-open":zero_open}
    print("CALENDAR SELF TEST PASS: 240/239 verified, 199 safe; 12 qualified/6 confirmed, unchanged top10; 93-bar boundary; zero/open/closure; replay scoped")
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
