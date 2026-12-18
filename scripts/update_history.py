#!/usr/bin/env python3
import json
import math
import time
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from run_screener import latest_closed_weekday

SYMBOLS = {
    "00935": "野村臺灣新科技50",
    "2030": "彰源",
    "3481": "群創",
    "3491": "昇達科",
    "4919": "新唐",
    "5347": "世界",
    "5471": "松翰",
    "6147": "頎邦",
    "6442": "光聖",
    "6706": "惠特",
}
UA = "Mozilla/5.0 (compatible; Pstock/1.0; +https://github.com/peter58501240/Pstock)"
TZ = timezone(timedelta(hours=8))

def get_json(url, timeout=30):
    req = Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json,text/plain,*/*",
        "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.7",
    })
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))

def fetch_yahoo(symbol, suffix):
    now = int(time.time())
    start = now - 800 * 86400
    q = urlencode({
        "period1": start,
        "period2": now + 86400,
        "interval": "1d",
        "events": "history",
        "includeAdjustedClose": "false",
    })
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}.{suffix}?{q}"
    data = get_json(url)
    result = (data.get("chart") or {}).get("result")
    if not result:
        err = (data.get("chart") or {}).get("error")
        raise RuntimeError(f"Yahoo no result: {err}")
    r = result[0]
    if r.get("meta", {}).get("symbol") != f"{symbol}.{suffix}":
        raise ValueError("Yahoo symbol mismatch")
    ts = r.get("timestamp") or []
    quote = ((r.get("indicators") or {}).get("quote") or [{}])[0]
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    volumes = quote.get("volume") or []

    rows = []
    for i, t in enumerate(ts):
        vals = []
        for arr in (opens, highs, lows, closes, volumes):
            vals.append(arr[i] if i < len(arr) else None)
        o, h, l, c, v = vals
        if None in (o, h, l, c, v):
            continue
        day = datetime.fromtimestamp(t, TZ).strftime("%Y-%m-%d")
        rows.append({
            "date": day,
            "open": round(float(o), 4),
            "high": round(float(h), 4),
            "low": round(float(l), 4),
            "close": round(float(c), 4),
            "volume": v,
        })
    if len(rows) < 120:
        raise RuntimeError(f"Only {len(rows)} rows")
    return rows

def valid_bars(rows, cutoff):
    """Keep only dated OHLCV candles, never turn missing volume into zero."""
    out = {}
    for b in rows:
        try:
            day = date.fromisoformat(b["date"]).isoformat()
            if day > cutoff or day != b["date"]:
                continue
            o, h, low, c, v = (float(b[k]) for k in ("open", "high", "low", "close", "volume"))
            if not all(map(math.isfinite, (o, h, low, c, v))) or v < 0 or not v.is_integer():
                continue
            if not (0 < low <= min(o, c) <= max(o, c) <= h):
                continue
            if day in out:
                raise RuntimeError(f"duplicate candle: {day}")
            out[day] = dict(date=day, open=o, high=h, low=low, close=c, volume=int(v))
        except (TypeError, KeyError, ValueError):
            continue
    return [out[d] for d in sorted(out)]


def fetch_finmind(code, cutoff):
    query = urlencode({"dataset": "TaiwanStockPrice", "data_id": code,
                       "start_date": date.fromisoformat(cutoff)-timedelta(days=800),
                       "end_date": cutoff})
    data = get_json("https://api.finmindtrade.com/api/v4/data?" + query, timeout=12)
    if data.get("status") != 200:
        raise RuntimeError("FinMind unavailable")
    return [dict(date=b.get("date"), open=b.get("open"), high=b.get("max"), low=b.get("min"),
                 close=b.get("close"), volume=b.get("Trading_Volume"))
            for b in data.get("data", []) if str(b.get("stock_id")) == code]


def chart_history(code, cutoff, daily, published):
    # Choose a whole series, not an invented candle made from a closing price.
    official = daily.get("prices", {}).get(code, {})
    expected = official.get("close") if official.get("market_date") == cutoff else None
    best, market, source = [], "台股", ""
    def consider(rows, label, provider):
        nonlocal best, market, source
        bars = valid_bars(rows, cutoff)
        if bars and expected and bars[-1]["date"] == cutoff and abs(bars[-1]["close"]-expected) > .005:
            bars.pop()
        if len(bars) >= 120 and (not best or bars[-1]["date"] > best[-1]["date"]):
            best, market, source = bars, label, provider

    for suffix, label in (("TW", "上市"), ("TWO", "上櫃")):
        try:
            consider(fetch_yahoo(code, suffix), label, "Yahoo Finance")
            if best:
                break
        except Exception as exc:
            print(f"{code}.{suffix} Yahoo: {type(exc).__name__}")
    if not best or best[-1]["date"] < cutoff:
        try:
            consider(fetch_finmind(code, cutoff), market, "FinMind")
        except Exception as exc:
            print(f"{code} FinMind: {type(exc).__name__}")
    if not best or best[-1]["date"] < cutoff:
        try:
            old = published().get(code, {})
            consider(old.get("bars", []), old.get("market", market), "previous publication")
        except Exception as exc:
            print(f"{code} published: {type(exc).__name__}")
    return best, market, source


def main():
    tickers = {}
    errors = []
    cutoff = latest_closed_weekday(datetime.now(TZ))
    daily = json.loads(Path("data/prices.json").read_text(encoding="utf-8")).get("portfolio_daily", {})
    old = {}
    def published():
        if "tickers" not in old:
            old["tickers"] = {}
            old["tickers"] = get_json("https://peter58501240.github.io/Pstock/data/history.json",
                                      timeout=12).get("tickers", {})
        return old["tickers"]

    for code, name in SYMBOLS.items():
        rows, market, source = chart_history(code, cutoff, daily, published)
        if rows:
            if rows[-1]["date"] < cutoff:
                errors.append(f"{code}: 截至 {rows[-1]['date']}，目標 {cutoff}")
            tickers[code] = {
                "name": name,
                "market": market,
                "source": source,
                "bars": rows,
                "last_date": rows[-1]["date"],
            }
            print(f"{code} {name}: {len(rows)} bars ({market}, {source}, {rows[-1]['date']})")
        else:
            errors.append(f"{code}: 無可核對的日 K")

    payload = {
        "updated_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "source": "Daily OHLCV (per ticker)",
        "expected_date": cutoff,
        "tickers": tickers,
        "errors": errors,
    }
    out = Path("data/history.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {out} with {len(tickers)} tickers")

if __name__ == "__main__":
    main()
