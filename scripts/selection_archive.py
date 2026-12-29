"""Archive published fields and a bounded path of verified subsequent sessions."""
import json
import os
from datetime import date
from statistics import mean

from history_integrity import valid_bar, recent_continuous_history
from trade_quality import atr14

RETURN_SESSIONS = 60


def read(path):
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else {}


def indicators(bars):
    from run_screener import ema
    c = [float(b[4]) for b in bars]
    v = [float(b[5]) for b in bars]
    weighted = [(b[2]+b[3]+2*b[4])/4 for b in bars]
    dif = [a-b for a,b in zip(ema(weighted,12), ema(weighted,26))]
    delta = [b-a for a,b in zip(c,c[1:])]
    gain = mean(max(d,0) for d in delta[:14])
    loss = mean(max(-d,0) for d in delta[:14])
    for d in delta[14:]:
        gain = (gain*13+max(d,0))/14
        loss = (loss*13+max(-d,0))/14
    ma = {f"ma{n}": mean(c[-n:]) for n in (5, 10, 20, 60)}
    return dict(**ma, slope=ma["ma20"]-mean(c[-25:-5]), atr=atr14(bars),
                avg=mean(v[-21:-1]), volume=v[-1], ret=c[-1]/c[-21]-1,
                macd_hist=dif[-1]-ema(dif,9)[-1],
                rsi=100*gain/(gain+loss) if gain+loss else None,
                obv20=sum((1 if c[i]>c[i-1] else -1 if c[i]<c[i-1] else 0)*v[i]
                          for i in range(-20, 0)),
                trend_ok=ma["ma20"]>mean(c[-23:-3]) and ma["ma20"]>=ma["ma60"]
                and c[-1]>=ma["ma20"]*.97)


def breakdown(x, m, key):
    # Mirror published formulas for display only; never infer a missing input.
    if key == "swing":
        kind = 10 if x["setup"] != "初期轉強" else 0
        ready = 20 if x["ready"] else 0
        return {"基礎":50, "距十日線":round(x["score"]-50-kind-ready, 2),
                "型態":kind, "確認":ready}
    if not m or not m["atr"]:
        return {}
    p = x["execution_plan"]
    entry, stop = p["reference"], p["stop"]
    rr = (p["target"]-entry)/(entry-stop) if p.get("target") else 0
    parts = {"狀態":{"確認待複核":35,"等待觸發":25,"等待回踩":25,"壓力未知":20,
                     "等待量價":15}[x["state"]],
             "距離":max(0,25*(1-abs(entry-x["close"])/m["atr"])),
             "風險":max(0,20*(1-(entry-stop)/entry*100/8)),
             "風報":min(15,rr*4), "趨勢":5 if m["trend_ok"] else 2}
    return {k:round(v,2) for k,v in parts.items()} if round(sum(parts.values()),1)==x["score"] else {}


def snapshot(p, calendar, history, version):
    w = p["daily_watch"]
    lists, rows = {}, {}
    for key in ("candidates","nearby","signals","tracking"):
        lists[key] = [x["code"] for x in w[key]]
        for x in w[key]:
            rows.setdefault(x["code"], dict(x))
    for key, name in (("swing","swing_benchmark"), ("lab","opportunity_lab")):
        lists[key] = []
        for x in p[name]["candidates"]:
            code = x["code"]
            lists[key].append(code)
            row = rows.setdefault(code, {k:x[k] for k in ("code","name","market","close")})
            row[key] = dict(x)
    enrich(rows, calendar, history, p["market_date"])
    return dict(day=p["market_date"], updated=p["updated_at"], version=version,
                status=p["status"], summary=w["sessions"][-1], lists=lists, rows=rows)


def enrich(rows, calendar, history, day, supplement=False):
    count = 0
    for code, row in rows.items():
        if "metrics" in row:
            continue
        status, tail, _ = recent_continuous_history(history.get(code, []), calendar, day)
        m = {}
        if status=="ready" and tail[-1][4]==row["close"]:
            m = indicators(tail)
            if (row.get("volume",m["volume"])!=m["volume"]
                    or abs((row.get("atr") or m["atr"])-m["atr"])>1e-6
                    or abs(row.get("ret",m["ret"])-m["ret"])>1e-6):
                continue
            row["metrics"] = m
            count += 1
            if supplement:
                row["supplement"] = True
        for key in ("lab","swing"):
            if key in row and not row[key].get("points"):
                x = row[key]
                x["points"] = breakdown(x, m, key)
    print(f"Verified {count} indicator sets for {day}")


def capture(root, p, calendar, history, version=None):
    day = p["market_date"]
    assert date.fromisoformat(day).isoformat() == day
    w = p["daily_watch"]
    if (not calendar or calendar[-1]!=day or not p.get("market_scope_complete")
            or any(p["market_dates"].get(k)!=day for k in ("上市","上櫃"))
            or not w["sessions"] or w["sessions"][-1]["day"]!=day
            or not w["sessions"][-1]["pool"] or p.get("errors")
            or any(p.get(k,{}).get("status")!="ready" for k in ("opportunity_lab","swing_benchmark"))):
        print("::warning::Incomplete selection; kept existing history")
        return
    index = read(root/"index.json")
    files = {}

    def load(name):
        if name not in files:
            files[name] = read(root/name)
        return files[name]

    if day not in index:
        snap = snapshot(p, calendar, history, version or os.environ["GITHUB_SHA"])
        load(day[:7]+".json")[day] = snap
        index[day] = len(snap["rows"])
    # The first two releases predate indicator export. Fill missing display
    # fields only from a matching as-of window. Never re-select or re-rank.
    for old in sorted(index)[-20:]:
        if old in calendar and not load(old[:7]+".json")[old].get("indicator_schema"):
            enrich(load(old[:7]+".json")[old]["rows"], calendar, history, old, True)
            if any("metrics" in x for x in load(old[:7]+".json")[old]["rows"].values()):
                load(old[:7]+".json")[old]["indicator_schema"] = 1
    # Separate price paths: dates come exclusively from the verified session calendar.
    # Never overwrite a captured quote or manufacture a bar on a suspended day.
    for start in sorted(index):
        if start not in calendar or start>=day:
            continue
        i = calendar.index(start)
        dates = calendar[i+1:i+1+RETURN_SESSIONS]
        file = start[:7]+"-returns.json"
        record = load(file).setdefault(start, {"dates":[], "bars":{}})
        if record["dates"] != dates[:len(record["dates"])]:
            print("::warning::Calendar mismatch: "+start)
            continue
        if len(record["dates"]) == RETURN_SESSIONS and dates[-1] < day:
            continue
        record["dates"] = dates
        for code in load(start[:7]+".json")[start]["rows"]:
            bars = {b[0]:b[1:5] for b in history.get(code,[]) if b[0] in dates and valid_bar(b)}
            path = record["bars"].setdefault(code, [])
            record["bars"][code] = [path[j] if j<len(path) and path[j] else bars.get(d)
                                    for j,d in enumerate(dates)]
    files["index.json"] = index
    data = {name:json.dumps(obj,ensure_ascii=False,separators=(",",":"),allow_nan=False)
            for name,obj in files.items()}
    root.mkdir(exist_ok=True,parents=True)
    for name,body in data.items():
        if not (root/name).exists() or (root/name).read_text(encoding="utf8")!=body:
            (root/name).write_text(body,encoding="utf8")

