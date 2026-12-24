"""Read-only checks on published data; repair from original evidence, never by rescoring."""
import gzip
import json
import os
import time
from datetime import date
from pathlib import Path
from urllib.request import urlopen

from selection_archive import read, capture

SITE = "https://peter58501240.github.io/Pstock/data/"
FIRST = "2026-12-22"


def fetch(name):
    with urlopen(SITE+name+"?check="+str(time.time_ns()), timeout=15) as r:
        return json.load(r)


def valid(day, snap):
    try:
        rows = snap["rows"]
        lists = snap["lists"]
        codes = {c for key in ("candidates","signals","nearby","tracking","swing","lab")
                 for c in lists[key]}
        return (day == snap["day"] == snap["summary"]["day"] and bool(rows)
                and len(lists["signals"]) == snap["summary"]["confirmed"]
                and len(lists["nearby"]) == snap["summary"]["near"]
                and len(lists["candidates"]) == min(50,snap["summary"]["pool"])
                and codes == set(rows) and all(r["code"]==c and r["close"]>0 for c,r in rows.items()))
    except (KeyError, TypeError, ValueError):
        return False


def check(root, days, remote=False):
    index = read(root/"index.json")
    public = fetch("archive/index.json") if remote else None
    missing = []
    for month in sorted({d[:7] for d in days}):
        name = month+".json"
        local = read(root/name)
        live = fetch("archive/"+name) if remote else None
        for d in days:
            if d[:7] != month:
                continue
            snap = local.get(d)
            if (not valid(d,snap) or index.get(d)!=len(snap["rows"])
                    or remote and (public.get(d)!=index.get(d) or live.get(d)!=snap)):
                missing.append(d)
    return missing


def audit(root, day):
    state = read(root/"coverage.json")
    days = state.get("days",[])
    missing = check(root, days)
    return dict(days=days, missing=missing, ok=bool(days and days[-1]==day and not missing))


def published_ok(manifest, root):
    info = manifest.get("archive",{})
    days = info.get("days",[])
    return bool(info.get("ok") and days and days[-1]==manifest["market_date"]
                and not check(root,days,True))


def repair(root, days):
    index = read(root/"index.json")
    for month in sorted({d[:7] for d in days}):
        path = root/(month+".json")
        data = read(path)
        live = None
        for d in days:
            if d[:7]!=month:
                continue
            if not valid(d,data.get(d)):
                if live is None:
                    try:
                        live = fetch("archive/"+path.name)
                    except Exception:
                        live = {}
                if valid(d,live.get(d)):
                    data[d] = live[d]
                else:
                    original = root/"originals"/(d+".json.gz")
                    if original.exists():
                        with gzip.open(original,"rt",encoding="utf8") as f:
                            stored = json.load(f)
                    else:
                        try:
                            meta = fetch("refresh_manifest.json")
                            if meta["market_date"]!=d:
                                continue
                            stored = dict(commit=meta["commit"], report=fetch("screener.json"))
                        except Exception:
                            continue
                    if stored["report"]["market_date"]!=d:
                        continue
                    from tempfile import TemporaryDirectory
                    with TemporaryDirectory() as tmp:
                        capture(Path(tmp),stored["report"],[d],{},stored["commit"])
                        restored = read(Path(tmp)/path.name).get(d)
                    if not valid(d,restored):
                        continue
                    data[d] = restored
            index[d] = len(data[d]["rows"])
        write(path,data)
    write(root/"index.json",index)


def write(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj,ensure_ascii=False,separators=(",",":"),allow_nan=False),encoding="utf8")
    tmp.replace(path)


def protect(root, report, calendar, history):
    day = report["market_date"]
    if date.fromisoformat(day).isoformat()!=day or not calendar or calendar[-1]!=day:
        return
    days = [d for d in calendar[-21:] if d>=FIRST]
    if not days:
        return
    root.mkdir(exist_ok=True,parents=True)
    write(root/"coverage.json",{"days":days})
    # Restore the last published day even if its post-deploy push failed.
    if (root/"originals"/(day+".json.gz")).exists() and check(root,[day]):
        repair(root,[day])
    if day not in read(root/"index.json"):
        try:
            if day in fetch("archive/index.json") or fetch("refresh_manifest.json").get("market_date")==day:
                repair(root,[day])
        except Exception as exc:
            print("::warning::Prior publication check:",exc)
    repair(root,days[:-1])
    if day in read(root/"index.json") and check(root,[day]):
        repair(root,[day])
    # Keep a recoverable report even when snapshot generation itself fails.
    original = root/"originals"/(day+".json.gz")
    if (day not in read(root/"index.json") and not original.exists()
            and report.get("market_scope_complete") and not report.get("errors")
            and report.get("daily_watch",{}).get("sessions")
            and report["daily_watch"]["sessions"][-1]["day"]==day
            and report["daily_watch"]["sessions"][-1]["pool"]
            and all(report.get(k,{}).get("status")=="ready" for k in ("opportunity_lab","swing_benchmark"))):
        original.parent.mkdir(exist_ok=True)
        tmp = original.with_suffix(".tmp")
        with gzip.open(tmp,"wt",encoding="utf8") as f:
            json.dump(dict(commit=os.environ["GITHUB_SHA"],report=report),f,ensure_ascii=False)
        tmp.replace(original)
    for attempt in range(3):
        try:
            capture(root,report,calendar,history)
            if check(root,[day]):
                raise ValueError("no valid snapshot: "+day)
            break
        except Exception:
            if attempt==2:
                raise
            time.sleep(2**attempt)
    missing = check(root,days)
    if missing:
        print("::warning::Missing original selections:",missing)

