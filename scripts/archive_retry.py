"""Persist attempts after each completed workflow, including failed builds."""
import os
from datetime import datetime,timedelta
from pathlib import Path
from archive_guard import fetch, published_ok, read, write, audit
from refresh_gate import TZ, target_session, check_live
from run_screener import planned_sessions, VERIFIED_CLOSURES

STATE = Path("data/archive/retry.json")


def due(prev, day, now):
    if prev.get("day")!=day:
        return True
    if prev["status"] in ("ok","failed") or prev["attempt"]>=4:
        return False
    return now>=datetime.fromisoformat(prev["next"])


def begin(day, prev, now):
    count = prev["attempt"]+1 if prev.get("day")==day and prev.get("status")!="ok" else 1
    return dict(day=day, attempt=min(count,4), status="running",
                next=(now+timedelta(hours=1)).isoformat(timespec="seconds"))


def end(state, success, now):
    status = "ok" if success else "failed" if state["attempt"]>=4 else "waiting"
    return dict(state,status=status, next=(now+timedelta(hours=1)).isoformat(timespec="seconds")
                if status=="waiting" else None)


def target(now):
    day = target_session(now)
    if day in VERIFIED_CLOSURES:
        return None
    try:
        before = (datetime.fromisoformat(day)-timedelta(days=1)).date().isoformat()
        if planned_sessions(before,1)[0]!=day:
            return None
    except Exception:
        print("::warning::Holiday list unavailable; checking actual report")
    return day


def plan(now):
    day = target(now)
    prev = read(STATE)
    scheduled = os.getenv("EVENT_NAME")=="schedule"
    run = not scheduled
    if scheduled and day:
        if prev.get("day")==day and prev["status"]=="ok":
            try:
                run = not audit(STATE.parent,day)["ok"]
            except Exception:
                run = True
        elif due(prev,day,now):
            run = prev.get("day")==day or check_live(os.environ["GITHUB_SHA"], now)
    # An explicit deployment on a holiday must not create a false failure.
    tracked = day if day and run else ""
    with open(os.environ["GITHUB_OUTPUT"],"a") as f:
        print("refresh="+str(run).lower(),file=f)
        print("target="+tracked,file=f)


def finish(now):
    state=begin(os.environ["TARGET_DAY"],read(STATE),now)
    success=False
    if os.getenv("PERSIST")=="success":
        try:
            m=fetch("refresh_manifest.json")
            success=(m["commit"]==os.environ["GITHUB_SHA"] and m["market_date"]==state["day"]
                     and m.get("sources_ok") and published_ok(m,STATE.parent))
        except Exception as exc:
            print("::warning::Cannot confirm archive:",exc)
    state=end(state,success,now)
    write(STATE,state)
    message = {"waiting":"等待重試","ok":"更新完成","failed":"更新失敗（已補跑三次）"}[state["status"]]
    print(message,state)
    with open(os.environ["GITHUB_STEP_SUMMARY"],"a") as f:
        print(f"{state['day']} {message} · 第 {state['attempt']} 次執行",file=f)


if __name__=="__main__":
    import sys
    {"plan":plan, "finish":finish}[sys.argv[1]](datetime.now(TZ))

