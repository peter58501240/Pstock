#!/usr/bin/env python3
import json
import re
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import Request, urlopen
from run_screener import fetch_twse_recent, fetch_tpex_recent, latest_closed_weekday
from portfolio_quotes import BASIS, build_daily, merge_cache, matches_code, cache_rows, positive
from collections import Counter

SYMBOLS = {
    # Current holdings
    "00935", "2030", "3481", "3491", "4919",
    "5347", "5471", "6147", "6442", "6706",
    # Realized ranking: keep latest official closing prices visible
    "0050", "0052", "8240", "2851", "2409", "4958", "4938",
    "6290", "3016", "5011", "2353", "6443", "3013", "2504",
    "6456", "1612", "6133", "2610"
}
UA = "Mozilla/5.0 (compatible; Pstock/1.0; +https://github.com/peter58501240/Pstock)"
TZ = timezone(timedelta(hours=8))

def get_text(url, timeout=30):
    req = Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json,text/html,*/*",
        "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.7",
    })
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
    try:
        return raw.decode(charset)
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")

def roc_date_to_iso(s):
    s = re.sub(r"\D", "", str(s))
    if len(s) < 7:
        return None
    y = int(s[:-4]) + 1911
    m = int(s[-4:-2])
    d = int(s[-2:])
    return f"{y:04d}-{m:02d}-{d:02d}"

def clean_price(s):
    s = str(s).replace(",", "").strip()
    if not s or s in {"--", "---", "----", "N/A"}:
        return None
    return positive(s)

class TableParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.in_cell = False
        self.cell_parts = []
        self.row = []

    def handle_starttag(self, tag, attrs):
        if tag in ("td", "th"):
            self.in_cell = True
            self.cell_parts = []
        elif tag == "tr":
            self.row = []

    def handle_data(self, data):
        if self.in_cell:
            self.cell_parts.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.in_cell:
            txt = " ".join("".join(self.cell_parts).split())
            self.row.append(txt)
            self.in_cell = False
        elif tag == "tr":
            if self.row:
                self.rows.append(self.row)
            self.row = []

def fetch_twse():
    url = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
    text = get_text(url)
    items = json.loads(text)
    out = {}
    seen = set()
    for item in items:
        code = str(item.get("Code", "")).strip()
        if code not in SYMBOLS:
            continue
        if code in seen:
            out.pop(code, None)
            continue
        seen.add(code)
        price = clean_price(item.get("ClosingPrice"))
        if price is None:
            continue
        market_date = roc_date_to_iso(item.get("Date"))
        out[code] = {
            "close": price,
            "name": str(item.get("Name", "")).strip(),
            "source": "TWSE",
            "market_date": market_date,
        }
    # STOCK_DAY_ALL occasionally publishes later than the official daily index
    # market table. Keep today's newer close, including ETF tickers such as 0050.
    try:
        recent = fetch_twse_recent(include_etf=True)
        for code in SYMBOLS:
            item = recent.get(code)
            if matches_code(code, item) and (code not in out or item["date"] > (out[code].get("market_date") or "")):
                out[code] = {
                    "close": item["close"],
                    "name": item["name"],
                    "source": "TWSE MI_INDEX",
                    "market_date": item["date"],
                }
    except Exception:
        print("WARNING: TWSE MI_INDEX")
    return out

def fetch_tpex():
    url = "https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php?l=zh-tw&o=htm"
    html = get_text(url)

    m = re.search(r"資料日期\s*[:：]?\s*(\d{2,3})/(\d{1,2})/(\d{1,2})", html)
    market_date = None
    if m:
        y, mo, d = map(int, m.groups())
        market_date = f"{y + 1911:04d}-{mo:02d}-{d:02d}"

    parser = TableParser()
    parser.feed(html)
    out = {}
    seen = set()
    for row in parser.rows:
        if len(row) < 3:
            continue
        code = row[0].strip()
        if code not in SYMBOLS:
            continue
        if code in seen:
            out.pop(code, None)
            continue
        seen.add(code)
        price = clean_price(row[2])
        if price is None:
            continue
        out[code] = {
            "close": price,
            "name": row[1].strip() if len(row) > 1 else "",
            "source": "TPEx",
            "market_date": market_date,
        }
    return out

def load_portfolio_cache(path):
    cache = {}
    seed = Path("data/portfolio_close_seed.json")
    for candidate in (seed, path):
        try:
            merge_cache(cache, json.loads(candidate.read_text(encoding="utf-8")), SYMBOLS)
        except (OSError, ValueError):
            print("WARNING: local portfolio cache")
    # Actions cache can be evicted. Recover the previous published, date-keyed cache
    # (or its last official pair) without using adjusted history or generic quotes.
    if not path.exists():
        base = "https://peter58501240.github.io/Pstock/data/"
        for name in ("portfolio_close_cache.json", "prices.json"):
            try:
                payload = json.loads(get_text(base + name, timeout=8))
                merge_cache(cache, payload.get("portfolio_daily", payload), SYMBOLS)
            except Exception:
                print("WARNING: published portfolio cache")
    return cache


def collect_prices(expected, cache):
    merged = {}
    errors = []
    warnings = []

    try:
        merged.update(fetch_twse())
    except Exception:
        warnings.append("TWSE")

    try:
        otc = fetch_tpex()
    except Exception:
        otc = {}
        warnings.append("TPEx")
    if not otc or any(x.get("market_date") != expected for x in otc.values()):
        try:
            recent = fetch_tpex_recent(include_etf=True)
            for code in SYMBOLS:
                item = recent.get(code)
                if matches_code(code, item) and (code not in otc or item["date"] > (otc[code].get("market_date") or "")):
                    otc[code] = {"close": item["close"], "name": item["name"],
                                 "source": "TPEx official DailyClose", "market_date": item["date"]}
        except Exception:
            warnings.append("TPEx official DailyClose")
    overlap = merged.keys() & otc.keys()
    if overlap:
        errors.append(f"市場代碼重疊：{len(overlap)}")
        for code in overlap:
            del merged[code], otc[code]
    merged.update(otc)

    # Independent portfolio-only official pairs; keep chart and screener prices unchanged.
    daily = build_daily(merged, SYMBOLS, expected, lambda url: json.loads(get_text(url, timeout=12)), cache)
    verified = cache_rows(expected, SYMBOLS, daily["prices"])
    if set(verified) != set(SYMBOLS):
        errors.append(f"當日官方報價未驗證：{len(SYMBOLS - verified.keys())}")
    now = datetime.now(TZ)
    found_dates = sorted({
        v.get("market_date") for v in merged.values() if v.get("market_date")
    })
    missing = sorted(SYMBOLS - set(merged))
    # Never represent a mixed-date payload as if every stock is up to date.
    stale_codes = sorted(
        code for code, item in merged.items()
        if item.get("market_date") != expected
    )
    if stale_codes:
        errors.append(
            f"市場資料日期不一致：{len(stale_codes)} 檔仍停留較早日期，"
            "可在網站開啟時嘗試即時報價"
        )

    payload = {
        "updated_at": now.isoformat(timespec="seconds"),
        "market_date": found_dates[0] if found_dates else None,
        "latest_available_date": found_dates[-1] if found_dates else None,
        "stale_codes": stale_codes,
        "prices": merged,
        "portfolio_daily": daily,
        "missing": missing,
        "errors": errors,
        "source_warnings": warnings,
    }
    return payload


def quote_summary(payload, symbols, day):
    """Anonymous counts only. Previous closes never complete today's coverage."""
    daily = payload.get("portfolio_daily") or {}
    rows = payload.get("prices") or {}
    current = cache_rows(day, symbols, rows)
    stale = sum(isinstance(rows.get(c), dict) and rows[c].get("market_date") != day
                for c in symbols)
    prior = daily.get("previous_date")
    previous = cache_rows(prior, symbols, daily.get("previous_prices"))
    return dict(date=day, required=len(symbols), verified=len(current),
                unverified=len(symbols - current.keys()), missing=len(symbols - rows.keys()),
                wrong_date=stale, previous_date=prior,
                previous_count=len(previous),
                sources=dict(Counter(row["source"] for row in current.values())),
                warnings=[s for s in payload.get("source_warnings", [])
                          if s in ("TWSE","TPEx","TPEx official DailyClose")])


def main():
    cache_path = Path("data/portfolio_close_cache.json")
    cache = load_portfolio_cache(cache_path)
    expected = latest_closed_weekday(datetime.now(TZ))
    payload = collect_prices(expected, cache)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"basis": BASIS, "days": cache}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(cache_path)

    out_path = Path("data/prices.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps(quote_summary(payload, SYMBOLS, expected), ensure_ascii=False))

    # Do not fail deployment if one source is temporarily unavailable.
    # The website keeps a last-known fallback price for any missing symbol.
    if not payload["prices"]:
        print("WARNING: no prices fetched; website will use fallback prices.")

if __name__ == "__main__":
    main()
