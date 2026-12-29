#!/usr/bin/env python3
"""Pstock daily market screener. Stdlib only; informational watchlist, not trade orders.

Daily official TWSE/TPEx snapshots define the universe and the last price.
Yahoo daily OHLCV initializes per-stock history; subsequent runs use a GHA cache
and merge official snapshots. Never score stale, short, or missing series.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import gzip
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import statistics
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from trade_quality import assess_quality, quality_score, run_self_test as quality_self_test
from staged_retest import apply_staged_retest, scan_retest
from history_integrity import (
    recent_continuous_history, recent_reference_is_verified,
    refresh_prices, clean_reference_days, missing_volume_days, valid_bar, VERIFIED_CLOSURES, self_test as history_self_test
)

TZ = timezone(timedelta(hours=8))
USER_AGENT = "Mozilla/5.0 (compatible; Pstock-Screener/1.0)"
TWSE = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TPEX = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
CACHE_PATH = Path(os.getenv("SCREENER_HISTORY_PATH", "/tmp/pstock-screener-history.json.gz"))
OUTPUT = Path("data/screener.json")
MIN_BARS = 70
MAX_BOOTSTRAP = int(os.getenv("SCREENER_REFRESH_LIMIT",
                                os.getenv("SCREENER_BOOTSTRAP_LIMIT", "650")))


def num(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(str(value).replace(",", "").strip())
        return f if math.isfinite(f) else None
    except (ValueError, TypeError):
        return None


def iso_date(raw):
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 7:
        return f"{int(digits[:3])+1911:04d}-{digits[3:5]}-{digits[5:]}"
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    if len(digits) >= 9 and "/" in str(raw):
        parts = str(raw).strip().split("/")
        if len(parts) == 3 and all(s.isdigit() for s in parts):
            y = int(parts[0])
            return f"{y+1911 if y<1911 else y:04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
    return None


def get_json(url, attempts=2, timeout=26):
    last = None
    for attempt in range(attempts):
        try:
            req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urlopen(req, timeout=timeout) as res:
                raw = res.read()
            obj = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(obj, (list, dict)):
                raise ValueError("unexpected payload")
            return obj
        except Exception as exc:
            last = exc
            if attempt < attempts - 1:
                time.sleep(1.2 * (attempt + 1))
    raise RuntimeError(f"{type(last).__name__}: {last}")


def keep_missing_volume(partial, code, name, market, day, o, high, low, close, volume):
    """Separate display-only evidence. Never count it toward snapshot readiness."""
    if (partial is not None and volume is None
            and valid_bar([day, o, high, low, close, None], allow_missing_volume=True)):
        partial[code] = dict(code=code, name=name, market=market, date=day,
                             open=o, high=high, low=low, close=close, volume=None)


def normalize_snapshot(raw_rows, market, partial=None):
    """Return only four-digit ordinary-stock codes, valid OHLCV, and dates."""
    result = {}
    for r in raw_rows:
        code = str(r.get("Code") if market == "上市" else r.get("SecuritiesCompanyCode", "")).strip()
        if not re.fullmatch(r"[1-9]\d{3}", code) or code.startswith("91"):
            continue
        if code.startswith("28"):  # preserve original non-financial stock universe
            continue
        name = str(r.get("Name") if market == "上市" else r.get("CompanyName", "")).strip()
        day = iso_date(r.get("Date"))
        keys = (("OpeningPrice", "HighestPrice", "LowestPrice", "ClosingPrice", "TradeVolume")
                if market == "上市" else ("Open", "High", "Low", "Close", "TradingShares"))
        vals = [num(r.get(k)) for k in keys]
        if not day or any(v is None for v in vals):
            keep_missing_volume(partial, code, name, market, day, *vals)
            continue
        o, h, lo, c, v = vals
        if not (c > 0 and o > 0 and h >= max(o, c, lo) and lo <= min(o, c, h) and v >= 0):
            continue
        result[code] = {
            "code": code, "name": name, "market": market,
            "date": day, "open": o, "high": h, "low": lo,
            "close": c, "volume": int(v)
        }
    return result



def fetch_twse_recent(include_etf=False, asof=None, partial=None):
    """TWSE MI_INDEX daily table: fallback when STOCK_DAY_ALL is a day behind.

    The source is date-scoped, unlike the latest-only OpenAPI. Require a valid
    all-stocks table and a plausible number of rows before accepting it.
    """
    today = (asof or datetime.now(TZ)).date()
    for ago in range(4):
        day = today - timedelta(days=ago)
        if day.weekday() >= 5:
            continue
        query = urlencode({"date": day.strftime("%Y%m%d"),
                           "type": "ALLBUT0999", "response": "json"})
        url = f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?{query}"
        try:
            payload = get_json(url, attempts=1, timeout=23)
            if payload.get("stat") != "OK":
                continue
            output = {}
            for table in payload.get("tables", []):
                fields = [re.sub(r"<[^>]+>", "", str(f)).replace(" ", "") for f in table.get("fields", [])]
                required = ("證券代號", "證券名稱", "成交股數", "開盤價", "最高價", "最低價", "收盤價")
                if not all(field in fields for field in required):
                    continue
                pos = {name: fields.index(name) for name in required}
                for row in table.get("data", []):
                    try:
                        code = str(row[pos["證券代號"]]).strip()
                        if not re.fullmatch(r"\d{4,6}", code):
                            continue
                        if not include_etf and (not re.fullmatch(r"[1-9]\d{3}", code)
                                                or code.startswith(("28", "91"))):
                            continue
                        name = str(row[pos["證券名稱"]]).strip()
                        o, hi, lo, close, vol = [num(row[pos[k]]) for k in
                            ("開盤價", "最高價", "最低價", "收盤價", "成交股數")]
                        if any(v is None for v in (o, hi, lo, close, vol)):
                            keep_missing_volume(partial, code, name, "上市", day.isoformat(), o, hi, lo, close, vol)
                            continue
                        if o <= 0 or close <= 0 or hi < max(o, lo, close) or lo > min(o, hi, close):
                            continue
                        output[code] = {
                            "code": code, "name": name, "market": "上市",
                            "date": day.isoformat(), "open": o, "high": hi,
                            "low": lo, "close": close, "volume": int(vol)
                        }
                    except (IndexError, ValueError, TypeError):
                        continue
                if len(output) >= 200:
                    return output
        except (ValueError, TypeError, RuntimeError):
            continue
    return {}


class TpexDailyTable(HTMLParser):
    """Read the named OHLCV columns and the response's own market date."""
    def __init__(self):
        super().__init__()
        self.parts, self.rows, self.row = [], [], None
        self.cell = None
    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
    def handle_data(self, text):
        self.parts.append(text)
        if self.cell is not None:
            self.cell.append(text)
    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None:
            if self.row is not None:
                self.row.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row, self.cell = None, None


def parse_tpex_daily_html(html, expected_day, include_etf=False, partial=None):
    parser = TpexDailyTable()
    parser.feed(html)
    dates = {iso_date(d) for d in re.findall(
        r"資料日期\s*[:：]?\s*(\d{2,4}/\d{1,2}/\d{1,2})", " ".join(parser.parts))}
    # Never substitute the requested date when the exchange doesn't confirm it.
    if dates != {expected_day}:
        return {}
    required = ("代號", "名稱", "開盤", "最高", "最低", "收盤", "成交股數")
    pos, output = None, {}
    for row in parser.rows:
        fields = [re.sub(r"\s+", "", x) for x in row]
        if all(x in fields for x in required):
            pos = {k: fields.index(k) for k in required}
            continue
        if pos is None or len(row) <= max(pos.values()):
            continue
        code = row[pos["代號"]].strip()
        if not re.fullmatch(r"\d{4,6}", code):
            continue
        if not include_etf and (not re.fullmatch(r"[1-9]\d{3}", code) or code.startswith(("28", "91"))):
            continue
        o, h, lo, close, vol = [num(row[pos[k]]) for k in ("開盤", "最高", "最低", "收盤", "成交股數")]
        if any(x is None for x in (o, h, lo, close, vol)):
            keep_missing_volume(partial, code, row[pos["名稱"]].strip(), "上櫃",
                                expected_day, o, h, lo, close, vol)
            continue
        if not (o > 0 and close > 0 and h >= max(o, lo, close) and lo <= min(o, h, close) and vol >= 0):
            continue
        output[code] = {"code": code, "name": row[pos["名稱"]].strip(),
                        "market": "上櫃", "date": expected_day,
                        "open": o, "high": h, "low": lo, "close": close, "volume": int(vol)}
    return output


def latest_closed_weekday(now):
    day = now.date()
    if now.hour*60+now.minute < 13*60+30:
        day -= timedelta(days=1)
    while day.weekday() >= 5 or day.isoformat() in VERIFIED_CLOSURES:
        day -= timedelta(days=1)
    return day.isoformat()


def fetch_tpex_recent(include_etf=False, asof=None, min_rows=500, partial=None):
    now = asof or datetime.now(TZ)
    expected = latest_closed_weekday(now)
    # Official date-scoped dailyQuotes table includes odd lots and after-hours
    # trading; do not substitute the regular-lot-only 'otc' endpoint.
    qs = urlencode({"date": expected.replace("-", "/"), "response": "html", "type": "DailyClose"})
    urls = ["https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?"+qs,
            "https://www.tpex.org.tw/web/stock/aftertrading/daily_close_quotes/stk_quote_result.php?l=zh-tw&o=htm"]
    for url in urls:
        try:
            req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
            with urlopen(req, timeout=26) as res:
                html = res.read().decode(res.headers.get_content_charset() or "utf-8")
            rows = parse_tpex_daily_html(html, expected, include_etf=include_etf, partial=partial)
            ordinary = sum(bool(re.fullmatch(r"[1-9]\d{3}", k)) and not k.startswith(("28","91")) for k in rows)
            if ordinary >= min_rows:
                print(f"TPEx official daily table {expected}: {ordinary} ordinary shares", flush=True)
                return rows
        except Exception as exc:
            print(f"TPEx daily table unavailable: {type(exc).__name__}: {exc}", flush=True)
    return {}


def fetch_snapshots(partial=None):
    snapshots, errors, dates = {}, [], {}
    expected = latest_closed_weekday(datetime.now(TZ))
    for market, url in (("上市", TWSE), ("上櫃", TPEX)):
        missing = {}
        parsed, newest, primary_error = {}, None, None
        try:
            rows = get_json(url)
            if not isinstance(rows, list):
                raise ValueError("資料格式不是清單")
            parsed = normalize_snapshot(rows, market, missing)
            if len(parsed) < 200:
                raise ValueError(f"有效普通股僅 {len(parsed)} 檔")
            seen = {}
            for r in parsed.values():
                seen[r["date"]] = seen.get(r["date"], 0) + 1
            newest = max(seen, key=seen.get)
            if seen[newest] < len(parsed) * .90 or newest > expected:
                raise ValueError("同一市場資料日期分歧或尚未收盤")
            parsed = {k: v for k, v in parsed.items() if v["date"] == newest}
        except Exception as exc:
            parsed, newest, primary_error = {}, None, str(exc)
        if not newest or newest < expected:
            # Replace a whole market snapshot, never mix days within one market.
            try:
                fallback_missing = {}
                recent = (fetch_twse_recent(partial=fallback_missing) if market == "上市" else
                          fetch_tpex_recent(min_rows=max(500, int(len(parsed)*.9)), partial=fallback_missing))
                if recent:
                    newer = next(iter(recent.values()))["date"]
                    if newer <= expected and (not newest or newer > newest):
                        print(f"Using official {market} fallback {newer} instead of OpenAPI {newest}", flush=True)
                        newest, parsed = newer, recent
                        missing = fallback_missing
            except Exception as exc:
                print(f"{market} fallback unavailable: {exc}", flush=True)
        if not newest or not parsed:
            errors.append(f"{market}行情取得失敗：{primary_error or '無有效官方行情'}")
            continue
        dates[market] = newest
        snapshots.update(parsed)
        if partial is not None:
            partial.update({k:v for k,v in missing.items() if k not in parsed and v["date"] == newest})
    return snapshots, dates, errors


def decode_price_basis(payload):
    """Ignore corrupt optional adjustment records, never invalidate raw history."""
    out = {}
    if not isinstance(payload, dict):
        return out
    for code, record in payload.items():
        try:
            factors, dates, valid = record
            if not isinstance(factors, dict) or not isinstance(dates, list) or type(valid) is not bool:
                continue
            if not all(isinstance(d, str) for d in dates):
                continue
            cleaned = {}
            for day, pair in factors.items():
                quote, factor = pair
                quote, factor = float(quote), float(factor)
                if isinstance(day, str) and math.isfinite(quote) and quote > 0 and math.isfinite(factor) and factor > 0:
                    cleaned[day] = (quote, factor)
            if cleaned:
                out[code] = (cleaned, set(dates), valid)
        except (ValueError, TypeError, OverflowError):
            continue
    return out


def cache_read(watch=None):
    try:
        with gzip.open(CACHE_PATH, "rt", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("schema") != 1:
            return {}, "", {}
        if watch is not None and isinstance(data.get("watch_v1"), dict):
            watch.update(data["watch_v1"])
        return data.get("tickers", {}), str(data.get("refresh_cursor", "")), decode_price_basis(data.get("price_basis", {}))
    except (OSError, ValueError, TypeError):
        return {}, "", {}


def cache_write(history, refresh_cursor, price_basis=None, watch=None):
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_PATH.with_suffix(".tmp")
    # Keep the existing raw cache schema; adjustment records are optional.
    # Only retain factors attached to actual cached dates and known symbols.
    stored = {}
    for code, (factors, splits, valid) in (price_basis or {}).items():
        dates = {b[0] for b in history.get(code, [])}
        kept = {d:p for d,p in factors.items() if d in dates}
        if kept:
            stored[code] = (kept, sorted(d for d in splits if d >= min(dates)), valid)
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=5) as f:
        json.dump({"schema": 1, "tickers": history, "refresh_cursor": refresh_cursor,
                   "price_basis": stored, "watch_v1": watch or {}}, f, ensure_ascii=False, separators=(",", ":"))
    tmp.replace(CACHE_PATH)


def fetch_yahoo(stock, price_basis=None, *, reference_gaps=None):
    code, market = stock["code"], stock["market"]
    suffix = "TW" if market == "上市" else "TWO"
    now = int(time.time())
    qs = urlencode({"period1": now - 440 * 86400, "period2": now + 86400,
                    "interval": "1d", "events": "div,splits", "includeAdjustedClose": "true" if price_basis is not None else "false"})
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{code}.{suffix}?{qs}"
    j = get_json(url, attempts=1, timeout=18)
    result = ((j.get("chart") or {}).get("result") or [None])[0]
    if not result:
        raise ValueError("Yahoo 沒有日 K 資料")
    timestamps = result.get("timestamp") or []
    quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    adj = ((result.get("indicators") or {}).get("adjclose") or [{}])[0].get("adjclose") or []
    factors = {}
    bars = []
    volumes = quote.get("volume")
    if not isinstance(volumes, list):
        volumes = []
    for i, stamp in enumerate(timestamps):
        # Calendar-only evidence: a timestamp is not proof of an open market.
        # Keep its date even when the quote arrays are blank or truncated.
        if reference_gaps is not None:
            try:
                if isinstance(stamp, bool):
                    continue
                reference_gaps.add(datetime.fromtimestamp(stamp, TZ).date().isoformat())
            except (TypeError, ValueError, OverflowError, OSError):
                continue
        try:
            v = [num((quote.get(k) or [])[i]) for k in ("open", "high", "low", "close")]
            if any(z is None for z in v):
                continue
            o, h, lo, c = v
            volume = num(volumes[i]) if i < len(volumes) else None
            # Unknown or malformed share counts are not zero-volume sessions.
            volume = int(volume) if volume is not None and volume >= 0 and volume.is_integer() else None
            if c <= 0 or h < max(o, c, lo) or lo > min(o, c, h):
                continue
            day = datetime.fromtimestamp(stamp, TZ).date().isoformat()
            bars.append([day, round(o, 4), round(h, 4), round(lo, 4), round(c, 4), volume])
            if price_basis is not None and i < len(adj):
                adjusted = num(adj[i])
                if adjusted is not None and adjusted > 0:
                    factors[day] = (c, adjusted / c)
        except (IndexError, TypeError, ValueError):
            continue
    if reference_gaps is not None:
        # Compare against all parsed rows, before the 260-bar retention limit.
        # Usable OHLC with null/zero volume is handled by the existing calendar
        # rules. A missing OHLC date stays separate from the actual K-line list.
        reference_gaps.difference_update(b[0] for b in bars
                                         if valid_bar(b, allow_missing_volume=True))
    # A recently listed stock can have a perfectly valid short history.
    # Retain it and let later official daily bars accumulate until MIN_BARS.
    if len(bars) < 2:
        raise ValueError(f"有效日 K 僅 {len(bars)} 根，無法建立歷史序列")
    if price_basis is not None:
        split_dates = set()
        split_valid = True
        splits = (result.get("events") or {}).get("splits") or {}
        if not isinstance(splits, dict):
            split_valid = False
        else:
            for event in splits.values():
                try:
                    split_dates.add(datetime.fromtimestamp(event["date"], TZ).date().isoformat())
                except (KeyError, TypeError, ValueError, OverflowError, OSError):
                    split_valid = False
        price_basis[code] = (factors, split_dates, split_valid)
    return bars[-260:]


def adjusted_signal_bars(bars, basis):
    """Read-only signal-day OHLC view; current official prices and volume stay intact.

    Require a complete aligned adjustment series through the verified signal day.
    Yahoo quotes may already be split-adjusted; split windows are not certified
    without official corporate-action reconciliation. Never guess missing factors.
    """
    if not bars or not basis:
        return None, "adjustment_unavailable"
    factors, split_dates, split_valid = basis
    first, last = bars[0][0], bars[-1][0]
    if not split_valid or any(first <= d <= last for d in split_dates):
        return None, "split_reconciliation_required"
    if last not in factors:
        return None, "adjustment_stale"
    anchor = factors[last][1]
    if not math.isfinite(anchor) or anchor <= 0:
        return None, "adjustment_invalid"
    adjusted = []
    for d, o, h, lo, c, v in bars:
        pair = factors.get(d)
        if pair is None:
            return None, "adjustment_gap"
        quote, factor = pair
        if not math.isfinite(factor) or factor <= 0 or not math.isclose(c, quote, rel_tol=1e-5, abs_tol=.001):
            return None, "quote_mismatch"
        k = factor / anchor
        if not math.isfinite(k) or k <= 0:
            return None, "adjustment_invalid"
        adjusted.append([d, o*k, h*k, lo*k, c*k, v])
    return adjusted, "ready"


def official_action_date(value):
    """Parse ROC and Gregorian dates without guessing from concatenated digits."""
    from datetime import date
    raw=str(value).strip()
    m=re.fullmatch(r"(\d{2,4})[年/.-](\d{1,2})[月/.-](\d{1,2})日?",raw)
    if m:
        y,mo,d=map(int,m.groups())
    elif re.fullmatch(r"\d{7,8}",raw):
        y,mo,d=int(raw[:-4]),int(raw[-4:-2]),int(raw[-2:])
    else:
        return None
    try:
        return date(y+1911 if y<1911 else y,mo,d).isoformat()
    except ValueError:
        return None


NOTICE_FEEDS = {
    "上市": ("https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL", "Code", "Date"),
    "上櫃": ("https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost",
             "SecuritiesCompanyCode", "ExRrightsExDividendDate"),
}


def planned_sessions(day, count):
    """Scheduled exchange sessions for notices only, not historical bars."""
    cursor = datetime.fromisoformat(day).date()
    holidays, sessions = {}, []
    for _ in range(count + 30):
        cursor += timedelta(days=1)
        if cursor.weekday() >= 5:
            continue
        year = cursor.year
        if year not in holidays:
            data = get_json("https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule"
                            f"?response=json&date={year}0101", attempts=1, timeout=8)
            if (data.get("stat") != "ok" or str(data.get("queryYear")) != str(year)
                    or not data.get("data") or data["fields"][:2] != ["日期", "名稱"]):
                raise ValueError("unverified holiday schedule")
            holidays[year] = set()
            for row in data["data"]:
                d = official_action_date(row[0])
                if not d:
                    raise ValueError("invalid holiday date")
                if not any(s in row[1] for s in ("開始交易", "最後交易")):
                    holidays[year].add(d)
        if cursor.isoformat() not in holidays[year]:
            sessions.append(cursor.isoformat())
            if len(sessions) == count:
                return sessions
    raise ValueError("incomplete schedule")


def upcoming_notices(day, now):
    """Latest bulletin as seen at build time, never evidence for past signals."""
    from opportunity_validation import CONFIRM_DAYS
    result = dict(observed_at=None, sessions=[], markets={})
    if day != latest_closed_weekday(now):
        return result
    result["observed_at"] = now.isoformat(timespec="seconds")
    try:
        sessions = planned_sessions(day, CONFIRM_DAYS + 1)
    except Exception as exc:
        result["calendar_error"] = str(exc)[:120]
        return result
    if sessions[0] <= now.date().isoformat() and now.hour >= 9:
        return result
    result["sessions"] = sessions
    for market, (url, symbol, date_field) in NOTICE_FEEDS.items():
        dates = {}
        status = result["markets"][market] = dict(ok=False, dates=dates)
        try:
            rows = get_json(url, attempts=1, timeout=8)
            if not isinstance(rows, list) or not rows:
                raise ValueError("empty bulletin")
            bad = 0
            for row in rows:
                if not isinstance(row, dict) or not row.get(symbol):
                    bad += 1
                    continue
                code = str(row[symbol]).strip()
                if not re.fullmatch(r"[1-9]\d{3}", code):
                    continue
                d = official_action_date(row.get(date_field))
                if not d:
                    bad += 1
                elif d in sessions:
                    dates[code] = min(d, dates.get(code, d))
            status.update(ok=not bad, rejected=bad)
        except Exception as exc:
            status["error"] = str(exc)[:120]
    listed, otc = (result["markets"][market]["dates"] for market in ("上市", "上櫃"))
    result["conflicts"] = sorted(code for code in listed.keys() & otc.keys()
                                 if listed[code] != otc[code])
    return result


def official_action_request(market, begin, finish):
    """TWSE and TPEx use distinct start-date query keys."""
    if market=="上市":
        return ("https://www.twse.com.tw/rwd/zh/exRight/TWT49U",
                {"startDate":begin.strftime("%Y%m%d"),"endDate":finish.strftime("%Y%m%d"),"response":"json"})
    if market=="上櫃":
        return ("https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ",
                {"startDate":begin.strftime("%Y/%m/%d"),"endDate":finish.strftime("%Y/%m/%d"),"response":"json"})
    raise ValueError("unsupported exchange")


def parse_official_actions(payload, first, last):
    """Normalize official ex-right/dividend calculation tables by named columns.
    A successful HTTP response is not proof of requested dates or coverage.
    Only positive event matches are used; absence is never certification.
    """
    if not isinstance(payload, dict):
        raise ValueError("official action response is not an object")
    if str(payload.get("stat","")).strip().lower() != "ok":
        raise ValueError("official action response not OK: "+str(payload.get("stat", "<missing stat>"))[:160])
    tables = payload.get("tables") or [payload]
    results = {}
    parsed_table = False
    seen_headers = []
    for table in tables:
        fields = [re.sub(r"\s+", "", str(x)) for x in table.get("fields", [])]
        seen_headers.extend(fields)
        aliases = [
            ("資料日期","日期","除權息日期","除權除息日期","除權息日"),
            ("股票代號","證券代號","代號"),
            ("除權息前收盤價","除權息前收盤價格","除權除息前收盤價"),
            ("除權息參考價","除權息參考價格","除權除息參考價"),
            ("權/息","權息","權／息","除權息別","權息別","除權除息別"),
        ]
        indices = [next((fields.index(x) for x in choices if x in fields), None) for choices in aliases]
        if any(i is None for i in indices):
            continue
        parsed_table = True
        rows = table.get("data")
        if not isinstance(rows,list):
            raise ValueError("official action rows unavailable")
        for row in rows:
            if not isinstance(row,list) or len(row) <= max(indices):
                raise ValueError("malformed official action row")
            d, code, before, reference, kind = [row[i] for i in indices]
            day=official_action_date(d)
            if day is None or not first <= day <= last:
                raise ValueError("official action date outside request")
            code=str(code).strip()
            if not re.fullmatch(r"\d{4,6}",code):
                continue
            prev, ref=num(before),num(reference)
            key=(code,day)
            raw_kind=re.sub(r"\s+", "", str(kind))
            # Exact allow-list, never infer a cash dividend from a mixed event.
            cash_only=raw_kind in ("息","除息","現金股利","除息(現金股利)","除息（現金股利）")
            record={"date":day,"code":code,"previous_close":prev,"reference_price":ref,
                    "kind":"息" if cash_only else raw_kind,"raw_kind":raw_kind}
            if key in results and results[key] != record:
                raise ValueError("conflicting official action records")
            results[key]=record
    if not parsed_table:
        raise ValueError("official action table headers not recognized: "+repr(seen_headers)[:300])
    return results


def fetch_official_actions(first,last):
    """Read official public historical tables, bounded quarterly-size requests."""
    results, sources = {}, {}
    for market in ("上市","上櫃"):
        data, errors, windows = {}, [], 0
        begin=datetime.fromisoformat(first).date()
        end=datetime.fromisoformat(last).date()
        while begin <= end:
            finish=min(end,begin+timedelta(days=89))
            endpoint, params=official_action_request(market,begin,finish)
            try:
                payload=get_json(endpoint+"?"+urlencode(params),attempts=1,timeout=12)
                rows=parse_official_actions(payload,begin.isoformat(),finish.isoformat())
                data.update(rows)
                windows+=1
            except Exception as exc:
                errors.append({"start":begin.isoformat(),"end":finish.isoformat(),"error":str(exc)[:160]})
            begin=finish+timedelta(days=1)
            # Avoid bursts against the public TWSE service; no parallel calls.
            if market=="上市" and begin<=end:
                time.sleep(2)
        results[market]=data
        raw_kinds={}
        for event in data.values():
            kind=event["raw_kind"]
            raw_kinds[kind]=raw_kinds.get(kind,0)+1
        sources[market]={"endpoint":endpoint,"parsed_windows":windows,"rows":len(data),
                         "raw_kind_counts":raw_kinds,"errors":errors}
    return results,sources


def verify_action_factors(stock,bars,basis,official):
    """Compare positive official cash-dividend events to Yahoo relative factors.
    Compare the pre-event quote to official previous close as a price-basis check.
    Stock rights, reductions/splits and absent official events stay unverified.
    """
    if not basis or len(bars)<2:
        return []
    factors, splits, valid=basis
    market=stock["market"]
    code=stock["code"]
    events=official.get(market,{})
    records=[]
    for prev, today in zip(bars,bars[1:]):
        key=(code,today[0])
        event=events.get(key)
        a,b=factors.get(prev[0]),factors.get(today[0])
        ratio=a[1]/b[1] if a and b and b[1]>0 else None
        # Include official events even if Yahoo fails to report a factor jump.
        if event is None and (ratio is None or abs(ratio-1)<.001):
            continue
        result={"code":code,"date":today[0],"market":market,"yahoo_factor":round(ratio,6) if ratio is not None else None}
        result["previous_date"]=prev[0]
        result["raw_previous_close"]=float(prev[4])
        result["yahoo_previous_close"]=a[0] if a else None
        result["split_dates_in_window"]=sorted(d for d in splits if bars[0][0]<=d<=bars[-1][0])
        if event is not None:
            result["official_kind"]=event["raw_kind"]
            result["official_previous_close"]=event["previous_close"]
            result["official_reference_price"]=event["reference_price"]
        if event is None:
            result["status"]="official_event_unmatched"
        elif event["kind"] != "息":
            result["status"]="non_cash_action_requires_review"
        elif not valid or today[0] in splits:
            result["status"]="split_requires_review"
        elif ratio is None:
            result["status"]="yahoo_factor_missing"
        else:
            p,r=event["previous_close"],event["reference_price"]
            if p is None or r is None or not 0<r<=p:
                result["status"]="official_price_invalid"
            else:
                expected=r/p
                result["official_factor"]=round(expected,6)
                result["factor_error_pct_points"]=round(100*(ratio-expected),6)
                if not math.isclose(float(prev[4]),p,rel_tol=1e-5,abs_tol=.001):
                    result["status"]="previous_close_mismatch"
                elif abs(ratio-expected)>.0005:
                    result["status"]="factor_mismatch"
                else:
                    result["status"]="cash_event_matched"
        records.append(result)
    return records


def official_reference_bars(stock,bars,basis,official,sources):
    """Research-only OHLC series anchored to the signal date.

    For ordinary cash and rights events use the official reference/previous
    close ratio, but only when raw previous close matches. Cross-check pure
    cash against Yahoo; rights may be absent from Yahoo adjusted close.
    No split windows or unrecognized actions are accepted. Do not use the
    series for actual execution, dividend cash flows or volume adjustment.
    """
    _,status=adjusted_signal_bars(bars,basis)
    if status!="ready":
        return None,status
    source=sources.get(stock["market"],{})
    if not source.get("parsed_windows") or source.get("errors"):
        return None,"official_source_incomplete"
    factors,_,_=basis
    events=official.get(stock["market"],{})
    daily={}
    for prev,today in zip(bars,bars[1:]):
        d=today[0]
        a,b=factors[prev[0]],factors[d]
        ratio=a[1]/b[1]
        event=events.get((stock["code"],d))
        if not event:
            if abs(ratio-1)>=.001:
                return None,"unmatched_factor_change"
            # This is ordinary reference-price research, not certification
            # that there were no unreported capital actions.
            continue
        kind=event["kind"]
        if kind not in ("息","權","除權","權息","除權息"):
            return None,"unknown_action_kind"
        p,r=event["previous_close"],event["reference_price"]
        if p is None or r is None or not 0<r<=p:
            return None,"official_price_invalid"
        if not math.isclose(float(prev[4]),p,rel_tol=1e-5,abs_tol=.001):
            return None,"previous_close_mismatch"
        expected=r/p
        if kind=="息" and abs(ratio-expected)>.0005:
            return None,"cash_factor_mismatch"
        if kind!="息" and abs(ratio-1)>=.001 and abs(ratio-expected)>.0005:
            return None,"rights_factor_mismatch"
        daily[d]=expected
    # Walk backward so only events through this anchor affect the historical
    # signal prices. Current price and volume are unchanged.
    scale=1.
    out=[]
    for d,o,h,lo,c,v in reversed(bars):
        out.append([d,o*scale,h*scale,lo*scale,c*scale,v])
        scale*=daily.get(d,1.)
    return list(reversed(out)),"ready_reference_research"


def compare_signal_basis(stock, raw, adjusted, legacy_ok):
    """Same production definitions, paired inputs; diagnostic only."""
    a = evaluate(stock, raw, include_unclassified=True)
    b = evaluate(stock, adjusted, include_unclassified=True)
    if not a or not b:
        return None
    def snapshot(item):
        return {"group": item["group"], "entry_pool": entry_pool(item)[0],
                "classic": bool(item["classic_all_match"]), "ma20_distance": item["dist_ma20"],
                "ret20": item["ret20"]}
    return {"code":stock["code"], "name":stock["name"], "legacy_liquid":legacy_ok,
            "raw":snapshot(a), "adjusted":snapshot(b)}


def upsert_bar(bars, stock):
    today = [stock["date"], stock["open"], stock["high"], stock["low"],
             stock["close"], stock["volume"]]
    # Discard any future/intraday Yahoo bar. The verified official daily OHLCV
    # is the single authority for the latest date.
    merged = {b[0]: b for b in bars
              if isinstance(b, list) and len(b) == 6 and b[0] < stock["date"]}
    merged[today[0]] = today
    return [merged[d] for d in sorted(merged)][-260:]


def update_cached_official_quotes(history, all_market_stocks):
    """Keep existing history current regardless of today's liquidity screen."""
    updated = 0
    for stock in all_market_stocks:
        code = stock["code"]
        if history.get(code):
            history[code] = upsert_bar(history[code], stock)
            updated += 1
    return updated


# The existing minimum remains 70 consecutive sessions per stock. When a
# reference date is ambiguous, protect every fixed daily lookback: swing/ABC
# resistance uses 90 prior-index candidates + two preceding neighbours (92
# bars); the opportunity branch calls that function on bars[:-1] (93 bars).
# EMA also consumes the whole available contiguous tail. Do not cut a healthy
# calendar to either 70 or 93; restart that tail only at an unresolved date.
DAILY_CALENDAR_LOOKBACK = 93


def fetch_reference_calendar(trade_day, *, audit=None):
    """Return the full *verified* calendar; record uncertainty separately.

    The official trade_day proves a market session, positive benchmark volume
    proves historical sessions, and VERIFIED_CLOSURES proves named closures.
    Zero/null volume or a timestamp without usable OHLC proves neither open
    nor closure. Keep such dates as explicit uncertainty barriers.
    No new historical calendar API or weekday inference is introduced.
    """
    if trade_day in VERIFIED_CLOSURES:
        raise RuntimeError("官方快照日期落於已確認休市日")
    dates = {trade_day}
    sources = []
    errors = []
    uncertain = {}
    for code in ("2330", "0050"):
        reference_gaps = set()
        try:
            bars = fetch_yahoo({"code": code, "market": "上市"},
                               reference_gaps=reference_gaps)
            for row in bars:
                if (not valid_bar(row, allow_missing_volume=True)
                        or row[0] > trade_day):
                    continue
                volume = row[5]
                if volume is None or float(volume) == 0:
                    uncertain.setdefault(row[0], {})[code] = "missing" if volume is None else "zero"
            reference = clean_reference_days(bars, trade_day)
            if len(reference) < MIN_BARS:
                raise ValueError("歷史交易日曆不足 70 日")
            if not recent_reference_is_verified(reference[-1], trade_day):
                raise ValueError(
                    "基準股日期落後，最近可能存在未驗證交易日；禁止直接拼接今日行情")
            dates.update(reference)
            sources.append(code)
        except Exception as exc:
            errors.append(f"交易日曆 {code} 取得失敗：{exc}")
        finally:
            # Even a source with too few usable bars may have timestamp-only
            # evidence. Never turn it into a candle or a verified session.
            for day in reference_gaps:
                if day <= trade_day:
                    uncertain.setdefault(day, {})[code] = "missing_ohlc"
    verified = sorted(dates)
    unresolved = sorted(set(uncertain) - dates - VERIFIED_CLOSURES)
    # Retain earlier verified dates for audit and official-action queries. No
    # consumer of consecutive sessions may bridge the last unresolved date.
    safe = [d for d in verified if not unresolved or d > unresolved[-1]]
    details = [{"date": d, "references": uncertain[d],
                "resolution": ("verified_closed" if d in VERIFIED_CLOSURES else
                               "official_snapshot" if d == trade_day else
                               "positive_reference" if d in dates else "unresolved")}
               for d in sorted(uncertain)]
    blocked = bool(unresolved and len(safe) < DAILY_CALENDAR_LOOKBACK)
    if audit is not None:
        audit.update({"status": "blocked" if blocked or not sources or len(dates)<MIN_BARS else
                                 "limited_history" if unresolved else "ready",
                      "minimum_stock_sessions": MIN_BARS,
                      "daily_fixed_lookback": DAILY_CALENDAR_LOOKBACK,
                      "verified_sessions": len(verified),
                      "safe_sessions": len(safe),
                      "safe_start": safe[0] if safe else None,
                      "safe_end": safe[-1] if safe else None,
                      "unresolved_dates": unresolved,
                      "volume_date_evidence": details})
    if blocked:
        raise RuntimeError("交易日曆行情不完整（OHLC 缺漏、成交量缺漏或零量）且缺乏開休市證據，無法驗證交易日："
                           + "、".join(unresolved)
                           + f"；最近完整 {len(safe)} 日，固定日線區間需 {DAILY_CALENDAR_LOOKBACK} 日")
    if not sources or len(dates) < MIN_BARS:
        raise RuntimeError("無法取得可信交易日曆，停止選股評分")
    if unresolved:
        errors.append("交易日曆較舊日期未驗證：" + "、".join(unresolved)
                      + f"；當日使用最近完整 {len(safe)} 日，歷史回放不得跨越缺口")
    return verified, sources, errors


def limit_calendar_replay(result, audit):
    """Keep the replay's original status/metrics and disclose its safe scope.

    This is applied only when a calendar gap actually shortened the input.
    A failed replay still has its own status; it cannot erase today's list.
    """
    if not audit.get("unresolved_dates"):
        return result
    scope = {"status":"limited", "unresolved_dates":audit["unresolved_dates"],
             "verified_sessions":audit["verified_sessions"], "used_sessions":audit["safe_sessions"],
             "first":audit["safe_start"], "last":audit["safe_end"]}
    note = ("交易日曆較舊缺口：" + "、".join(scope["unresolved_dates"])
            + f"；僅使用最後缺口後 {scope['used_sessions']} 個已驗證交易日"
              "，較早訊號、暖機或持倉期間可能不足，不與完整期間直接比較。")
    # The sensitivity renderer uses `limits`; other reports use `limitations`.
    key = "limits" if "limits" in result and "limitations" not in result else "limitations"
    return {**result, "calendar_scope":scope,
            key: (result.get(key) or "") + note}


def avg(vals):
    return sum(vals) / len(vals)


def ema(values, length):
    alpha = 2 / (length + 1)
    out = []
    v = values[0]
    for x in values:
        v = alpha * x + (1 - alpha) * v
        out.append(v)
    return out


def legacy_liquidity(stock):
    return (stock["close"] >= 10 and stock["volume"] >= 700_000
            and stock["close"] * stock["volume"] >= 20_000_000)


def research_prefilter(stock):
    # A modest current-day tradability floor; the main liquidity test uses 20 sessions.
    return (stock["close"] >= 10 and stock["volume"] >= 100_000
            and stock["close"] * stock["volume"] >= 3_000_000)


def research_liquidity(stock, bars):
    if not research_prefilter(stock) or len(bars) < 20:
        return False
    recent = bars[-20:]
    return (avg([float(b[5]) for b in recent]) >= 700_000 and
            avg([float(b[4])*float(b[5]) for b in recent]) >= 20_000_000)


def evaluate(stock, bars, include_unclassified=False, *, staged_a=True, research_a=True):
    """Compute only from complete, daily bars ending on today's official trade date."""
    if len(bars) < MIN_BARS or bars[-1][0] != stock["date"]:
        return None
    c = [float(b[4]) for b in bars]
    h = [float(b[2]) for b in bars]
    lo = [float(b[3]) for b in bars]
    v = [float(b[5]) for b in bars]
    if c[-21] <= 0 or c[-61] <= 0:
        return None
    ma5, ma10, ma20, ma60 = (avg(c[-n:]) for n in (5, 10, 20, 60))
    ma20_old = avg(c[-23:-3])
    wclose = [(h[i] + lo[i] + 2*c[i])/4 for i in range(len(c))]
    d = [a-b for a, b in zip(ema(wclose, 12), ema(wclose, 26))]
    hist = [a-b for a, b in zip(d, ema(d, 9))]
    mid = ma20
    width = 4 * statistics.pstdev(c[-20:]) / mid * 100
    old_mid = avg(c[-21:-1])
    old_width = 4 * statistics.pstdev(c[-21:-1]) / old_mid * 100
    # Display-only one-session change; never use it to alter the ranking.
    ret1 = (c[-1]/c[-2]-1)*100 if c[-2] > 0 else None
    ret20 = (c[-1]/c[-21]-1)*100
    dist = (c[-1]/ma20-1)*100
    volume_lots = v[-1]/1000
    vol_ratio = v[-1]/max(avg(v[-21:-1]), 1)
    break3 = c[-1] > max(h[-4:-1])
    recovery = hist[-1] > hist[-2] >= hist[-3]
    ma20_up = ma20 > ma20_old
    prior_low = min(lo[-11:-1])
    recent_low = min(lo[-5:])
    structure_good = recent_low >= prior_low * .98
    ret5 = (c[-1]/c[-6]-1)*100

    # A = existing leader; B = confirmed short-term turn; C = early watch.
    group = None
    reasons = []
    if c[-1] > ma20 and ma20_up and hist[-1] > 0 and (break3 or c[-1] >= ma10):
        group = "A"
        reasons = ["站上上揚 MA20", "MACD 動能為正", "維持短線趨勢結構"]
    elif c[-1] > ma5 and c[-1] > ma10 and recovery and structure_good and (break3 or ret5 > 2):
        group = "B"
        reasons = ["收復 MA5／MA10", "MACD 柱狀體連續改善", "低點結構改善"]
    elif c[-1] >= ma5*.99 and hist[-1] > hist[-2] and structure_good and ret5 > -3:
        group = "C"
        reasons = ["短線賣壓減弱", "MACD 柱狀體改善", "觀察是否突破"]
    # Keep B/C and the standalone legacy strategy intact. Add A research
    # candidates that are temporarily below MA10 or have negative MACD.
    # An established upward trend must remain intact; do not buy falling knives.
    if staged_a and research_a and group not in ("A", "B", "C"):
        trend_intact = (ma20_up and ma20 >= ma60 and c[-1] >= ma20 * .97
                        and ret20 > 0 and structure_good)
        if trend_intact:
            group = "A"
            reasons = ["月線上揚且波段趨勢仍在", "正常整理或回踩觀察"]
            if hist[-1] > 0:
                reasons.append("MACD 動能為正")
            if c[-1] >= ma10:
                reasons.append("站上 MA10")
    if not group and not include_unclassified:
        return None
    # O = original-three-condition signal outside the ABC classification.
    if not group:
        group = "O"
    quality = assess_quality(bars, group, ma10, ma20, vol_ratio, break3)
    if staged_a:
        quality = apply_staged_retest(quality, bars, group)
    if staged_a and group == "A":
        # Separate setup discovery from execution. Retain a stock with
        # poor current entry economics without turning it into a buy signal.
        quality.update(a_research_details(quality, c[-1], ma10, ma20, ma60,
                                          ma20_old, hist[-1], structure_good,
                                          vol_ratio, stock, bars))
    momentum = "剛翻正" if hist[-1] > 0 and hist[-2] <= 0 else ("正值" if hist[-1] > 0 else "改善中")
    bb_expanding = width > old_width
    sigma = statistics.pstdev(c[-20:])
    old_sigma = statistics.pstdev(c[-21:-1])
    bb_true_open = (bb_expanding
                    and mid + 2*sigma > old_mid + 2*old_sigma
                    and mid - 2*sigma < old_mid - 2*old_sigma)
    classic = {
        "macd_flip": hist[-1] > 0 and hist[-2] <= 0,
        "bb_true_open": bb_true_open,
        "ma20_rising": c[-1] > ma20 and ma20 > old_mid
    }
    if bb_expanding:
        reasons.append("布林帶寬擴大")
    return {
        "code": stock["code"], "name": stock["name"], "market": stock["market"],
        "group": group, "close": round(c[-1], 2), "ret20": round(ret20, 2),
        "ret1": round(ret1, 2) if ret1 is not None else None,
        "ret5": round(ret5, 2), "volume_lots": round(volume_lots),
        "vol_ratio": round(vol_ratio, 2), "ma20": round(ma20, 2),
        "ma60": round(ma60, 2), "dist_ma20": round(dist, 2),
        "macd": momentum, "macd_hist": round(hist[-1], 4),
        "bb_width": round(width, 2), "bb_expanding": bb_expanding,
        "classic": classic, "classic_match_count": sum(classic.values()),
        "classic_all_match": all(classic.values()),
        "breakout": break3, "reasons": reasons,
        "_ret20": ret20, "_hist_rise": recovery, "_ma20_up": ma20_up,
        **quality
    }


def a_research_details(q, close, ma10, ma20, ma60, ma20_old, macd_hist,
                       structure_good, vol_ratio, stock, bars):
    stop, resistance = q.get("stop"), q.get("resistance")
    support = q.get("structure_support")
    stage = q.get("retest_state")
    fresh_breakout = q.get("entry_type") == "突破確認"
    # A failed breakout is excluded only when no new breakout exists.
    broken = (stage == "invalid" and not fresh_breakout)
    if not structure_good and close < ma20:
        broken = True
    ceiling = None
    if stop is not None and 0 < stop < close and support is not None:
        limits = [stop / .92, ma20 * 1.08, ma10 * 1.07]
        if resistance is not None and resistance > stop:
            limits.append((resistance + 2 * stop) / 3)
        cap = math.floor(min(limits)*100)/100
        # A price below the identified support is not a plausible entry.
        if cap > stop and cap >= support:
            ceiling = cap
    # Use the validated final K-line, including in standalone strategy tests.
    today = {"close": close, "volume": float(bars[-1][5])} if bars else stock
    liquid_today = legacy_liquidity(today)
    state = q.get("quality_status")
    # Current-day thin trading cannot be labeled executable merely because
    # the 20-day averages are healthy. Preserve it as research.
    if state == "watch" and not liquid_today:
        q.update(quality_status="wait", entry_quality="wait",
                 quality_state="當日量縮，待成交活絡及確認")
        state = "wait"
    if state == "watch" and q.get("rr") is None:
        q.update(quality_status="wait", entry_quality="wait",
                 quality_state="創高或壓力不明，待確認風報比")
        state = "wait"
    if state == "watch" and stage == "already_confirmed" and not fresh_breakout:
        q.update(quality_status="wait", entry_quality="wait",
                 quality_state="回踩已確認過，等待新訊號")
        state = "wait"
    if state == "avoid" and not broken:
        # Preserve the exact risk diagnosis and avoid status. Never override it.
        label = "等待合理價位" if ceiling is not None and close > ceiling else "暫不進場，持續觀察"
    elif state == "watch":
        label = "優先關注，非買進指令"
    else:
        label = "等待回踩／止跌"
    return {
        "research_excluded": bool(broken),
        "research_state": label,
        "entry_ceiling": ceiling,
        "entry_ceiling_note": ("僅風控價格上限，仍需止跌確認" if resistance is not None
                               else "壓力未知，僅停損／乖離上限"),
        "research_features": {
            "ma20_up": ma20 > ma20_old, "above_ma60": close >= ma60,
            "above_ma20": close >= ma20, "above_ma10": close >= ma10,
            "macd_positive": macd_hist > 0, "structure_good": structure_good,
            "support_distance": max(0, (close/support-1)*100) if support and support > 0 else None,
            "liquid_today": liquid_today,
        },
    }


def a_watch_exclusion(item):
    # This is a research-list exclusion, not an execution risk veto.
    return bool(item.get("research_excluded"))


def entry_pool(item):
    """Separate executable-close research from unconfirmed setups and hard vetoes.
    The independent original-three-condition strategy does not use this gate.
    """
    def finite(value):
        return isinstance(value, (int, float)) and math.isfinite(value)

    status = item.get("quality_status")
    stop, close, sp, rr = (item.get(k) for k in ("stop", "close", "stop_pct", "rr"))
    d10, d20 = item.get("dist_ma10"), item.get("dist_ma20")
    if item.get("research_excluded") or (item.get("retest_state") == "invalid"
            and item.get("entry_type") != "突破確認"):
        return "excluded", "回踩／趨勢結構失敗"
    if status == "avoid":
        return "excluded", item.get("quality_state") or "現價風控不合格"
    if not finite(d10) or not finite(d20):
        return "excluded", "缺乏有效均線乖離資料"
    if d20 > 8 or d10 > 7:
        return "excluded", "乖離過大，不追價"
    if not all(finite(v) for v in (stop, close, sp)) or not (0 < stop < close and 0 < sp <= 8):
        return "excluded", "結構停損超過 8% 或失敗線不可用"
    if rr is not None and (not finite(rr) or rr < 2):
        return "excluded", "已知盈虧比不足 2"
    if item.get("group") == "C":
        return "observe", "築底觀察，尚未確認"
    if rr is None:
        return "observe", "壓力未知，待確認盈虧比"
    resistance = item.get("resistance")
    if not finite(resistance) or resistance <= close:
        return "observe", "缺乏有效上方壓力，待確認盈虧比"
    if item.get("group") == "A" and not item.get("research_features", {}).get("liquid_today"):
        return "observe", "當日流動性待確認"
    if "待確認" in str(item.get("stop_source", "")):
        return "observe", "支撐尚未確認"
    if status != "watch" or item.get("entry_confirmed_at_close") is not True:
        return "observe", item.get("quality_state") or "等待進場型態確認"
    return "primary", "收盤條件合格，隔日重新核對成交價與風險"


def rank_candidates(items, market_returns=None, mode="ABC", legacy_returns=None, observations=None):
    if not items:
        return []
    returns = sorted(market_returns if market_returns else [x["_ret20"] for x in items])
    for item in items:
        basis = legacy_returns if mode == "ABC" and item["group"] != "A" and legacy_returns else returns
        pct_rank = sum(r <= item["_ret20"] for r in basis) / len(basis)
        if mode == "ABC":
            pool, reason = entry_pool(item)
            item["entry_pool"] = pool
            item["entry_gate_reason"] = reason
            if pool != "primary":
                item["quality_status"] = item["entry_quality"] = "avoid" if pool == "excluded" else "wait"
                item["quality_state"] = reason
                if item["group"] == "A":
                    item["research_state"] = "不列入今日候選" if pool == "excluded" else "獨立觀察，非進場名單"
            else:
                item["quality_state"] = reason
                if item["group"] == "A":
                    item["research_state"] = "隔日優先研究，非直接買進"
        item["score"] = quality_score(item, pct_rank, staged_a=mode == "ABC")
        item["rs_percentile"] = round(pct_rank * 100)
        item["state"] = item.get("quality_state", "觀察")
        for k in ("_ret20", "_hist_rise", "_ma20_up"):
            item.pop(k, None)
    items.sort(key=lambda x: (-x["score"], x["code"]))
    if mode == "original":
        return items[:20]
    # A/B main candidates are never filled with waiting or rejected stocks.
    # C is observation only. Each independent pool has at most five per group.
    result = []
    for group in "AB":
        result.extend([x for x in items if x["group"] == group
                       and x["entry_pool"] == "primary"][:5])
    if observations is not None:
        for group in "ABC":
            observations.extend([x for x in items if x["group"] == group
                                 and x["entry_pool"] == "observe"][:5])
        observations.sort(key=lambda x: (-x["score"], x["code"]))
    return sorted(result, key=lambda x: (-x["score"], x["code"]))


def history_coverage_warning(ready, eligible):
    return (f"完整交易日序列僅 {ready}／{eligible} 檔"
            f"（{ready/max(1, eligible):.2%}），未通過者不參與排名")


def run():
    now = datetime.now(TZ)
    report = {"schema": 1, "a_strategy": "entry_first_v3",
              "updated_at": now.isoformat(timespec="seconds"),
              "market_date": None, "market_dates": {}, "status": "unavailable",
              "universe": 0, "eligible": 0, "history_ready": 0,
              "scanned": 0, "candidates": [], "observations": [], "classic_candidates": [],
              "entry_summary": {}, "entry_exclusions": [],
              "classic_total": 0, "insufficient_history": [],
              "history_gaps": [], "history_unavailable": [], "history_volume_missing": [],
              "history_refresh": {}, "calendar_sources": [],
              "warnings": [], "errors": []}
    try:
        partial = {}
        snapshots, dates, errors = fetch_snapshots(partial)
        report["errors"].extend(errors)
        report["market_dates"] = dates
        if not snapshots:
            raise RuntimeError("上市與上櫃行情皆無法取得")
        trade_day = max(dates.values())
        report["market_date"] = trade_day
        report["universe"] = len(snapshots)
        report["scanned_markets"] = [m for m, d in dates.items() if d == trade_day]
        report["market_scope_complete"] = set(dates) == {"上市", "上櫃"} and all(d == trade_day for d in dates.values())
        if len(dates) != 2 or any(x != trade_day for x in dates.values()):
            report["warnings"].append("上市、上櫃資料日期不同；只計算最新交易日市場")
        stocks = [s for s in snapshots.values() if s["date"] == trade_day]
        # Broader A research pool. Exact original B/C and independent strategy
        # still require the original daily liquidity threshold.
        eligible = [s for s in stocks if research_prefilter(s)]
        report["eligible"] = len(eligible)
        report["legacy_eligible"] = sum(legacy_liquidity(s) for s in stocks)
        report["research_liquid"] = 0
        # An independent exchange calendar is mandatory. Neither length-only
        # tests nor two distant snapshot dates can prove a continuous series.
        calendar_audit = report["calendar_audit"] = {}
        calendar, sources, calendar_warnings = fetch_reference_calendar(trade_day, audit=calendar_audit)
        # Preserve the full verified calendar for official-action audit; daily
        # and historical consecutive calculations use a safe suffix only when
        # an explicitly unresolved date exists. With no gap the input is identical.
        unresolved = calendar_audit.get("unresolved_dates", [])
        daily_calendar = [d for d in calendar if not unresolved or d > unresolved[-1]]
        replay_calendar = daily_calendar
        report["calendar_sources"] = sources
        report["warnings"].extend(calendar_warnings)

        watch_history = {}
        history, refresh_cursor, cached_basis = cache_read(watch_history)
        # Update existing cache for ALL current stocks, even those below
        # today's volume/turnover filter. The historical backfill is still
        # repeated on EVERY future eligible day (below).
        report["cache_updated_all_stocks"] = update_cached_official_quotes(
            history, stocks)
        # Keep an explicit null for tomorrow's gap check, never a fabricated
        # zero. A partial retry must not replace a complete same-day quote.
        for code, quote in partial.items():
            cached = history.get(code)
            if (quote["date"] == trade_day and code not in snapshots and cached
                    and not any(valid_bar(b) and b[0] == trade_day for b in cached)):
                history[code] = upsert_bar(cached, quote)

        # Collect adjustment factors in the same requests. The raw cache and
        # historical replay remain unchanged until official action/return validation.
        # On a repeat build for the same verified trading day, avoid downloading
        # symbols whose complete raw series AND adjustment view are already valid.
        # A cached factor without today's date cannot certify today's adjustment.
        price_basis = {}
        refresh_eligible = []
        verified_dates = {}
        for stock in eligible:
            code = stock["code"]
            status, tail, _ = recent_continuous_history(history.get(code, []), daily_calendar, trade_day, min_bars=MIN_BARS)
            adjusted, _ = adjusted_signal_bars(tail, cached_basis.get(code)) if status == "ready" else (None, None)
            if adjusted is not None:
                verified_dates[code] = tail[-1][0]
            else:
                refresh_eligible.append(stock)
        refreshed, failures, attempted, next_cursor = refresh_prices(
            refresh_eligible, history, lambda stock: fetch_yahoo(stock, price_basis), MAX_BOOTSTRAP,
            cursor=refresh_cursor, workers=4)
        # Never merge factors from different Yahoo responses (their bases can
        # differ). A fresh response replaces its entire previous factor set.
        all_basis = {**cached_basis, **price_basis}
        report["history_refresh"] = {
            "attempted": attempted, "success": len(refreshed),
            "failed": len(failures),
            "limit": MAX_BOOTSTRAP,
            "cache_fallbacks": 0,
            "rotation_cursor": next_cursor,
            "same_day_verified_cache": len(verified_dates),
            "adjustment_refresh_eligible": len(refresh_eligible),
            "coverage": {
                "day": trade_day,
                "eligible": sorted(stock["code"] for stock in eligible),
                "downloaded": sorted(refreshed),
                "verified_cache": verified_dates,
            },
        }
        if attempted < len(refresh_eligible):
            report["warnings"].append(
                f"本次重新補抓上限 {MAX_BOOTSTRAP} 檔，仍有 {len(refresh_eligible)-attempted} 檔待刷新")
        if failures:
            report["warnings"].append(
                f"Yahoo 歷史下載失敗 {len(failures)} 檔；只有快取交易日完整者才能繼續評分")
            for code, why in failures[:2]:
                report["warnings"].append(f"{code} 下載異常：{why}")

        items = []
        lab_inputs = []
        basis_raw_inputs, basis_adjusted_inputs = [], []
        basis_counts = {}
        basis_sources = {"fresh":0,"same_day_cache":0}
        basis_changes = []
        basis_metrics = {"group_changed":0,"entry_pool_changed":0,"classic_changed":0,"ma20_distance_changed":0}
        originals = []
        market_returns = []
        legacy_returns = []
        for stock in eligible:
            code = stock["code"]
            bars = history.get(code, [])
            if not bars:
                report["history_unavailable"].append(code)
                continue
            # The official snapshot is verified for this stock/date and already
            # replaces the latest complete OHLCV row. Do not guess older volume
            # from a legacy cache whose zero/positive share-count provenance is unknown.
            bars = upsert_bar(bars, stock)
            history[code] = bars
            status, continuous, gaps = recent_continuous_history(
                bars, daily_calendar, trade_day, min_bars=MIN_BARS)
            missing = missing_volume_days(bars)
            if missing:
                report["history_volume_missing"].append({
                    "code":code, "name":stock["name"], "dates":missing,
                    "history_status":status, "continuous_bars":len(continuous)})
            if status != "ready":
                if status == "short":
                    report["insufficient_history"].append({
                        "code": code, "name": stock["name"],
                        "available": len(continuous), "required": MIN_BARS,
                        "status": "新掛牌／歷史交易資料累積中"
                    })
                elif status == "gap":
                    report["history_gaps"].append({
                        "code": code, "name": stock["name"],
                        "missing": gaps[:3],
                        "continuous_bars": len(continuous)
                    })
                else:
                    report["history_unavailable"].append(code)
                continue

            if code not in refreshed:
                report["history_refresh"]["cache_fallbacks"] += 1
            # Only the calendar-verified, uninterrupted series enters MA,
            # MACD, Bollinger, ATR and relative-strength calculations.
            report["history_ready"] += 1
            legacy_ok = legacy_liquidity(stock)
            research_ok = research_liquidity(stock, continuous)
            if not (legacy_ok or research_ok):
                continue
            report["research_liquid"] += 1
            lab_inputs.append((stock, continuous))
            adjusted, basis_status = adjusted_signal_bars(continuous, all_basis.get(code))
            basis_counts[basis_status] = basis_counts.get(basis_status, 0) + 1
            if adjusted is not None:
                basis_sources["fresh" if code in price_basis else "same_day_cache"] += 1
                basis_raw_inputs.append((stock, continuous))
                basis_adjusted_inputs.append((stock, adjusted))
                paired = compare_signal_basis(stock, continuous, adjusted, legacy_ok)
                if paired:
                    a, b = paired["raw"], paired["adjusted"]
                    differences = {"group_changed": a["group"] != b["group"],
                                   "entry_pool_changed": a["entry_pool"] != b["entry_pool"],
                                   "classic_changed": legacy_ok and a["classic"] != b["classic"],
                                   "ma20_distance_changed": abs(a["ma20_distance"]-b["ma20_distance"]) >= .1}
                    for key, changed in differences.items():
                        basis_metrics[key] += int(changed)
                    if any(differences.values()):
                        basis_changes.append(paired)
            ret = (float(continuous[-1][4])/float(continuous[-21][4])-1)*100
            market_returns.append(ret)
            if legacy_ok:
                legacy_returns.append(ret)
                original = evaluate(stock, continuous, include_unclassified=True, staged_a=False)
                if original and original["classic_all_match"]:
                    originals.append(dict(original))
            evaluated = evaluate(stock, continuous, include_unclassified=True)
            if evaluated and (evaluated["group"] == "A" or legacy_ok):
                items.append(evaluated)
        # Reuse the existing diagnostic feeds before evaluating frozen plans.
        # An unavailable feed must not be interpreted as proof of no events.
        first = calendar[max(0, len(calendar)-260)]
        official, sources = {}, {}
        try:
            official, sources = fetch_official_actions(first, trade_day)
        except Exception as exc:
            report["warnings"].append("公司行動來源未核實：" + str(exc))
        try:
            import daily_watch
            import plan_tracker
            def eligible_at(stock, bars):
                prior = dict(stock, close=float(bars[-1][4]), volume=float(bars[-1][5]))
                return legacy_liquidity(prior) or research_liquidity(prior, bars)

            # Track prior plans even when today's volume no longer passes the scan.
            scanned_codes = {s["code"] for s, _ in lab_inputs}
            follow_only = []
            volume_review = [(s, [trade_day]) for code, s in partial.items()
                             if s["date"] == trade_day and code not in snapshots]
            for stock in stocks:
                if stock["code"] in scanned_codes:
                    continue
                status, tail, _ = recent_continuous_history(
                    history.get(stock["code"], []), daily_calendar, trade_day, min_bars=MIN_BARS)
                if status == "ready":
                    follow_only.append((stock, tail))
                elif status == "gap":
                    missing = sorted(set(missing_volume_days(history.get(stock["code"], [])))
                                     .intersection(daily_calendar[-MIN_BARS:]))
                    if missing:
                        volume_review.append((stock, missing))
            notices = report["upcoming_notices"] = upcoming_notices(trade_day, datetime.now(TZ))
            print("Upcoming notices:", {m:(v["ok"], len(v["dates"])) for m,v in notices["markets"].items()},
                  notices["sessions"], flush=True)
            report["daily_watch"], watch_history = daily_watch.build(
                lab_inputs, trade_day, daily_calendar, watch_history,
                notices=notices, volume_review=volume_review,
                eligible_at=eligible_at, follow_only=follow_only,
                actions=plan_tracker.action_index(official, sources, all_basis,
                                                  watch_history.get(trade_day, {}).get("events")))
        except Exception as exc:
            report["warnings"].append("觀察排行暫無法更新")
            print("Daily watch unavailable: " + str(exc), flush=True)
        cache_write(history, next_cursor, all_basis, watch_history)
        # Official action validation is diagnostic and cannot stop the existing
        # raw-price scanner or change its ranking if an exchange is unavailable.
        official_audit={"status":"unavailable"}
        reference_raw_inputs,reference_adjusted_inputs=[],[]
        try:
            if not sources:
                raise ValueError("official action sources unavailable")
            event_rows=[]
            reference_counts={}
            reference_changes=[]
            for stock,bars in lab_inputs:
                basis=all_basis.get(stock["code"])
                event_rows.extend(verify_action_factors(stock,bars,basis,official))
                corrected,status=official_reference_bars(stock,bars,basis,official,sources)
                reference_counts[status]=reference_counts.get(status,0)+1
                if corrected is None:
                    continue
                reference_raw_inputs.append((stock,bars))
                reference_adjusted_inputs.append((stock,corrected))
                paired=compare_signal_basis(stock,bars,corrected,legacy_liquidity(stock))
                if paired:
                    a,b=paired["raw"],paired["adjusted"]
                    if a["group"]!=b["group"] or a["entry_pool"]!=b["entry_pool"] or a["classic"]!=b["classic"] or abs(a["ma20_distance"]-b["ma20_distance"])>=.1:
                        reference_changes.append(paired)
            event_counts={}
            for event in event_rows:
                status=event["status"]
                event_counts[status]=event_counts.get(status,0)+1
            official_audit={"status":"diagnostic","first":first,"last":trade_day,
                "sources":sources,"event_counts":event_counts,"events":len(event_rows),
                "exceptions":[x for x in event_rows if x["status"] not in ("cash_event_matched","non_cash_action_requires_review")],
                "non_cash_events":[x for x in event_rows if x["status"]=="non_cash_action_requires_review"],
                "reference_research":{"status_counts":reference_counts,"paired":len(reference_raw_inputs),
                    "eligible":len(lab_inputs),"changed_signals":len(reference_changes),
                    "examples":sorted(reference_changes,key=lambda x:-abs(x["raw"]["ma20_distance"]-x["adjusted"]["ma20_distance"]))[:20]},
                "limitations":"僅逐筆核對可取得的官方事件；缺列不代表無事件。官方參考價序列僅供技術研究，非成交價格或含息績效；分割、減資與完整歷史母體仍需核實。"}
        except Exception as exc:
            official_audit={"status":"error","error":str(exc)}
        report["price_basis_audit"] = {"version":"paired_signal_basis_v4", "official_action_audit":official_audit, "production_basis":"raw",
            "historical_replay_basis":"raw", "scope":"same-day liquid candidates with matching complete Yahoo factors",
            "status_counts":basis_counts, "paired":len(basis_adjusted_inputs),
            "eligible_for_comparison":len(lab_inputs), "factor_sources":basis_sources,
            "coverage_pct":round(100*len(basis_adjusted_inputs)/max(1,len(lab_inputs)),2),
            "comparisons":basis_metrics, "examples":sorted(basis_changes,key=lambda x: -abs(x["raw"]["ma20_distance"]-x["adjusted"]["ma20_distance"]))[:20],
            "limitations":"Yahoo 還原因子僅供研究；分割／減資及官方除權息資料尚未完整核對，不改正式名單與原始回測。"}
        report["scanned"] = report["research_liquid"]
        report["classic_total"] = len(originals)
        report["classic_candidates"] = rank_candidates(originals, legacy_returns, mode="original")
        abc = [x for x in items if x["group"] in "ABC"]
        report["candidates"] = rank_candidates(
            abc, market_returns, legacy_returns=legacy_returns,
            observations=report["observations"])
        report["entry_summary"] = {
            g: {
                "trend_pool": sum(x["group"] == g for x in abc),
                "primary": sum(x["group"] == g and x["entry_pool"] == "primary" for x in abc),
                "observe": sum(x["group"] == g and x["entry_pool"] == "observe" for x in abc),
                "excluded": sum(x["group"] == g and x["entry_pool"] == "excluded" for x in abc),
                "listed": sum(x["group"] == g for x in report["candidates"]),
                "observations_listed": sum(x["group"] == g for x in report["observations"]),
            } for g in "ABC"
        }
        report["entry_exclusions"] = [
            {k: x.get(k) for k in ("code", "name", "group", "entry_type", "quality_state")}
            for x in sorted(abc, key=lambda x: (-x["score"], x["code"]))
            if x["entry_pool"] == "excluded"
        ]
        # Compatibility for consumers of the previous report's A summary.
        aa = report["entry_summary"]["A"]
        report["a_summary"] = {"trend_pool": aa["trend_pool"],
            "research_pool": aa["primary"]+aa["observe"], "watch": aa["primary"],
            "wait": aa["observe"], "avoid": aa["excluded"], "listed": aa["listed"]}
        report["a_exclusions"] = [x for x in report["entry_exclusions"] if x["group"] == "A"]
        # Independent experimental branch; failures cannot alter the existing ranking.
        try:
            import opportunity_lab as lab
            import opportunity_validation as validation
            qualified, diagnostics = lab.select(lab_inputs, all_candidates=True)
            plans, context_plans = validation.compare_ranks(lab_inputs, qualified)
            report["opportunity_lab"] = {
                "version": lab.VERSION, "status": "ready", "candidates": plans,
                "diagnostics": diagnostics, "old_diagnostics": lab.old_diagnostics(abc),
                "context_candidates": context_plans}
            print("Opportunity lab "+json.dumps(diagnostics, ensure_ascii=False), flush=True)
            print("Old gate diagnostics "+json.dumps(report["opportunity_lab"]["old_diagnostics"], ensure_ascii=False), flush=True)
            try:
                comparison = lab.replay(history, stocks, replay_calendar, evaluate, rank_candidates,
                                        research_prefilter, research_liquidity, legacy_liquidity)
                comparison = limit_calendar_replay(comparison, calendar_audit)
                report["opportunity_lab"]["replay"] = comparison
                print("Opportunity replay "+json.dumps(comparison, ensure_ascii=False), flush=True)
            except Exception as exc:
                report["opportunity_lab"]["replay"] = limit_calendar_replay({"status":"error","error":str(exc)}, calendar_audit)
            try:
                execution = validation.replay(history, stocks, replay_calendar, research_prefilter,
                                              research_liquidity, legacy_liquidity)
                execution = limit_calendar_replay(execution, calendar_audit)
                if "followup" in execution:
                    execution["followup"] = limit_calendar_replay(execution["followup"], calendar_audit)
                report["opportunity_lab"]["execution_replay"] = execution
                # Keep logs compact: daily full cohort comparison is in the JSON report.
                print("Conditional replay "+json.dumps({k:v for k,v in execution.items() if k!="followup"}, ensure_ascii=False), flush=True)
                print("Rolling followup "+json.dumps(execution.get("followup",{}).get("groups",{}), ensure_ascii=False), flush=True)
            except Exception as exc:
                report["opportunity_lab"]["execution_replay"] = limit_calendar_replay({"status":"error","error":str(exc)}, calendar_audit)
                print("Conditional replay error "+str(exc), flush=True)
        except Exception as exc:
            report["opportunity_lab"] = {"status":"error","error":str(exc)}
            print("Opportunity lab error: "+str(exc), flush=True)

        # Independent EOD benchmark. No changes to existing ABC or V1/V2/V3.
        try:
            import swing_benchmark as swing
            swing_rows = swing.select(lab_inputs)
            # Publish today independently of all historical research.
            benchmark = {
                "version": swing.VERSION, "status": "ready",
                "evaluated": len(lab_inputs), "qualified": len(swing_rows),
                "confirmed": sum(x["ready"] for x in swing_rows),
                "candidates": swing_rows[:10]}
            report["swing_benchmark"] = benchmark
            # Same verified cohort for both arms: compare today’s default EOD list.
            try:
                raw_rows = swing.select(basis_raw_inputs)
                adj_rows = swing.select(basis_adjusted_inputs)
                raw_top = [x["code"] for x in raw_rows[:10]]
                adj_top = [x["code"] for x in adj_rows[:10]]
                report["price_basis_audit"]["swing"] = {"raw_qualified":len(raw_rows), "adjusted_qualified":len(adj_rows),
                    "raw_confirmed":sum(x["ready"] for x in raw_rows), "adjusted_confirmed":sum(x["ready"] for x in adj_rows),
                    "raw_top10":raw_top,"adjusted_top10":adj_top,"overlap":len(set(raw_top)&set(adj_top))}
            except Exception as exc:
                report["price_basis_audit"]["swing"] = {"error":str(exc)}
            # Evaluate the same reference-price-eligible cohort on both bases.
            if official_audit.get("reference_research") is not None:
                try:
                    raw_ref=swing.select(reference_raw_inputs)
                    adjusted_ref=swing.select(reference_adjusted_inputs)
                    rt=[x["code"] for x in raw_ref[:10]]
                    at=[x["code"] for x in adjusted_ref[:10]]
                    official_audit["reference_research"]["swing"]={"raw_qualified":len(raw_ref),
                        "adjusted_qualified":len(adjusted_ref),"raw_confirmed":sum(x["ready"] for x in raw_ref),
                        "adjusted_confirmed":sum(x["ready"] for x in adjusted_ref),"raw_top10":rt,
                        "adjusted_top10":at,"overlap":len(set(rt)&set(at))}
                except Exception as exc:
                    official_audit["reference_research"]["swing"]={"error":str(exc)}
            # Preserve full exception detail in the published JSON; keep logs
            # compact except for unresolved anomalies needed for reconciliation.
            log_audit={**report["price_basis_audit"],"official_action_audit":{k:v for k,v in official_audit.items() if k!="non_cash_events"}}
            print("Price basis audit "+json.dumps(log_audit,ensure_ascii=False),flush=True)
            try:
                benchmark["replay"] = swing.replay(history, stocks, replay_calendar, research_prefilter,
                                                  research_liquidity, legacy_liquidity)
                benchmark["replay"] = limit_calendar_replay(benchmark["replay"], calendar_audit)
            except Exception as exc:
                benchmark["replay"] = limit_calendar_replay({"status":"error","error":str(exc)}, calendar_audit)
                print("EOD swing replay error: "+str(exc), flush=True)
            try:
                import swing_sensitivity as sensitivity
                audit = sensitivity.replay(history, stocks, replay_calendar, research_prefilter,
                                           research_liquidity, legacy_liquidity)
                audit = limit_calendar_replay(audit, calendar_audit)
                benchmark["sensitivity"] = audit
                print("Swing sensitivity "+json.dumps(audit, ensure_ascii=False), flush=True)
            except Exception as exc:
                benchmark["sensitivity"] = limit_calendar_replay({"status":"error","error":str(exc)}, calendar_audit)
                print("Swing sensitivity error "+str(exc), flush=True)
            print("EOD swing "+json.dumps({k:v for k,v in benchmark.items() if k not in ("candidates","sensitivity")}, ensure_ascii=False), flush=True)
        except Exception as exc:
            if report.get("swing_benchmark", {}).get("status") == "ready":
                # A later diagnostic/logging failure must not erase a valid list.
                report["swing_benchmark"]["diagnostics_error"] = str(exc)
            else:
                report["swing_benchmark"] = {"status":"error","error":str(exc)}
            print("EOD swing error "+str(exc), flush=True)

        fresh = len(dates) == 2 and all(x == trade_day for x in dates.values())
        if report["history_ready"] < report["eligible"]:
            report["warnings"].append(history_coverage_warning(report["history_ready"], report["eligible"]))
        if report["insufficient_history"]:
            report["warnings"].append(
                f"{len(report['insufficient_history'])} 檔連續歷史不足 {MIN_BARS} 個交易日，已排除；不等同下載失敗")
        if report["history_volume_missing"]:
            report["warnings"].append(
                f"{len(report['history_volume_missing'])} 檔歷史成交量缺漏（非零量）；"
                "含缺量的日K不得進入連續策略序列，明細見 history_volume_missing")
        if report["history_gaps"]:
            report["warnings"].append(
                f"{len(report['history_gaps'])} 檔發現交易日缺漏，已排除其策略計算")
        # Never publish an apparently full-market 'ready' label while
        # a listing, outage, skipped refresh or market date remains unverified.
        report["status"] = (
            "ready" if fresh and report["eligible"] > 0
            and report["history_ready"] == report["eligible"] and not report["errors"]
            else "partial")
        print(f"Snapshot {dates}; ready {report['history_ready']}/{report['eligible']}; "
              f"candidates {len(report['candidates'])}; status {report['status']}; A summary {report['a_summary']}", flush=True)
    except Exception as exc:
        report["errors"].append(str(exc))
        print(f"ERROR: {exc}", flush=True)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {OUTPUT}", flush=True)
    # Optional post-run export only. Never feed archived information into scoring.
    if os.getenv("PSTOCK_ARCHIVE") and report.get("daily_watch"):
        try:
            from archive_guard import protect
            protect(Path(os.environ["PSTOCK_ARCHIVE"]), report, daily_calendar, history)
        except Exception as exc:
            print(f"::warning::Selection archive unavailable: {exc}", flush=True)
    return report


def self_test():
    assert iso_date("1151116") == "2026-11-16"
    assert iso_date("115/11/16") == "2026-11-16"
    assert num("1,230") == 1230
    # Response date and exact named fields are mandatory; volume is in shares.
    fixture = "<p>資料日期:115/12/04</p><table><tr><th>代號</th><th>名稱</th><th>收盤</th><th>開盤</th><th>最高</th><th>最低</th><th>成交股數</th></tr><tr><td>6147</td><td>頎邦</td><td>50</td><td>49</td><td>51</td><td>48</td><td>1,234,567</td></tr></table>"
    assert parse_tpex_daily_html(fixture, "2026-12-04")["6147"]["volume"] == 1234567
    assert not parse_tpex_daily_html(fixture, "2026-12-03")
    assert not parse_tpex_daily_html(fixture.replace("成交股數", "成交張數"), "2026-12-04")
    assert latest_closed_weekday(datetime(2026,12,7,9,0,tzinfo=TZ)) == "2026-12-04"
    sample = {"Date": "1151116", "Code": "2330", "Name": "範例",
              "OpeningPrice": "50", "HighestPrice": "52", "LowestPrice": "49",
              "ClosingPrice": "51", "TradeVolume": "1000000"}
    assert len(normalize_snapshot([sample], "上市")) == 1
    partial = {}
    assert not normalize_snapshot([dict(sample,TradeVolume=None)], "上市", partial)
    assert partial["2330"]["volume"] is None
    assert normalize_snapshot([dict(sample,TradeVolume="0")], "上市")["2330"]["volume"] == 0
    assert not parse_tpex_daily_html(fixture.replace("1,234,567","--"),"2026-12-04",partial=partial)
    assert partial["6147"]["volume"] is None
    sample["Code"] = "0050"
    assert not normalize_snapshot([sample], "上市")
    end = datetime(2026, 11, 16).date()
    closes = [20 + i*.2 for i in range(90)]
    bars = [[(end-timedelta(days=89-i)).isoformat(), x, x+1, x-1, x, 1400000]
            for i, x in enumerate(closes)]
    stock = {"code": "2330", "name": "測試", "market": "上市", "date": bars[-1][0]}
    evaluated = evaluate(stock, bars)
    assert evaluated is not None and evaluated["group"] == "A", evaluated
    assert evaluated["ret1"] == round((closes[-1]/closes[-2]-1)*100, 2)
    assert evaluated["ret20"] == round((closes[-1]/closes[-21]-1)*100, 2)
    # Reproduce the distinct one-session and 20-session changes of 2504.
    sample_bars = [b[:] for b in bars]
    sample_bars[-21][4] = 30.80
    sample_bars[-2][4] = 32.10
    sample_bars[-1][4] = 32.05
    for bar in (sample_bars[-21], sample_bars[-2], sample_bars[-1]):
        bar[2] = max(bar[2], bar[4]); bar[3] = min(bar[3], bar[4])
    example = evaluate(stock, sample_bars, include_unclassified=True)
    assert example["ret1"] == -0.16 and example["ret20"] == 4.06, example
    primary = rank_candidates([dict(evaluated)])
    assert bool(primary) == (entry_pool(evaluated)[0] == "primary")
    assert rank_candidates([dict(evaluated)], mode="original")[0]["score"] >= 0
    # A stock below the liquidity threshold still records today's official
    # market bar if it has already been cached.
    old = bars[:-1]
    cache = {"2330": old}
    low_liquidity = {
        "code": "2330", "date": bars[-1][0], "open": bars[-1][1],
        "high": bars[-1][2], "low": bars[-1][3], "close": bars[-1][4],
        "volume": 1000,  # would be screened out today
    }
    assert update_cached_official_quotes(cache, [low_liquidity]) == 1
    assert cache["2330"][-1][0] == bars[-1][0]
    assert cache["2330"][-1][5] == 1000
    assert quality_self_test()
    import opportunity_lab
    assert opportunity_lab.self_test()
    import opportunity_validation
    assert opportunity_validation.self_test()
    import opportunity_followup
    assert opportunity_followup.self_test()
    import swing_benchmark
    assert swing_benchmark.self_test()
    import swing_sensitivity
    assert swing_sensitivity.self_test()
    history_self_test()
    assert set(evaluated["classic"]) == {"macd_flip", "bb_true_open", "ma20_rising"}
    assert evaluated["classic_match_count"] == sum(evaluated["classic"].values())
    # A newly listed security with valid <70 historical bars must be
    # classified as waiting for history, not an API failure.
    original_get_json = globals()["get_json"]
    base_stamp = int(datetime(2026, 9, 3, tzinfo=TZ).timestamp())
    mock = {"chart": {"result": [{
        "timestamp": [base_stamp + i*86400 for i in range(50)],
        "indicators": {"quote": [{
            "open": [40.0 + i*.1 for i in range(50)],
            "high": [40.8 + i*.1 for i in range(50)],
            "low": [39.4 + i*.1 for i in range(50)],
            "close": [40.2 + i*.1 for i in range(50)],
            "volume": [1_100_000 for _ in range(50)]
        }]}
    }]}}
    globals()["get_json"] = lambda url, **kwargs: mock
    try:
        short = fetch_yahoo({"code": "3718", "market": "上櫃"})
    finally:
        globals()["get_json"] = original_get_json
    assert len(short) == 50
    # Corporate action fixture: raw 100 -> 92, adjusted 92 -> 92;
    # anchor to verified official latest OHLC, preserve shares and raw source.
    raw = [["2026-07-01",99,101,98,100,1000],["2026-07-02",92,93,91,92,2000]]
    factors = {"2026-07-01":(100,.92),"2026-07-02":(92,1.)}
    corrected, status = adjusted_signal_bars(raw,(factors,set(),True))
    assert status == "ready" and abs(corrected[0][4]-92)<1e-9
    assert corrected[-1] == raw[-1] and corrected[0][5] == raw[0][5] and raw[0][4] == 100
    assert adjusted_signal_bars(raw,({"2026-07-01":(100,.92)},set(),True))[1]=="adjustment_stale"
    assert adjusted_signal_bars(raw,(factors,{"2026-07-02"},True))[1]=="split_reconciliation_required"
    assert adjusted_signal_bars(raw,({**factors,"2026-07-02":(91,1)},set(),True))[1]=="quote_mismatch"
    assert adjusted_signal_bars(raw,({"2026-07-02":(92,1)},set(),True))[1]=="adjustment_gap"
    assert official_action_date("115/7/2")=="2026-07-02"
    assert official_action_date("115年12月1日")=="2026-12-01"
    assert official_action_date("2026/7/2")=="2026-07-02"
    assert official_action_date("115/2/30") is None
    request_day=datetime(2026,7,2).date()
    assert official_action_request("上市",request_day,request_day)[1]["startDate"]=="20260702"
    assert "/rwd/zh/exRight/" in official_action_request("上市",request_day,request_day)[0]
    assert official_action_request("上櫃",request_day,request_day)[1]["startDate"]=="2026/07/02"
    official_fixture={"stat":"OK","fields":["資料日期","股票代號","除權息前收盤價","除權息參考價","權/息"],
                      "data":[["115年7月2日","2330","100","92","息"]]}
    official_rows=parse_official_actions(official_fixture,"2026-07-01","2026-07-02")
    assert official_rows[("2330","2026-07-02")]["reference_price"]==92
    for label in ("除息","現金股利"," 除 息 "):
        fixture={**official_fixture,"data":[["115年7月2日","2330","100","92",label]]}
        assert parse_official_actions(fixture,"2026-07-01","2026-07-02")[("2330","2026-07-02")]["kind"]=="息"
    mixed={**official_fixture,"data":[["115年7月2日","2330","100","92","除權息"]]}
    assert parse_official_actions(mixed,"2026-07-01","2026-07-02")[("2330","2026-07-02")]["kind"]!="息"
    event_stock={"code":"2330","market":"上市"}
    check=verify_action_factors(event_stock,raw,(factors,set(),True),{"上市":official_rows})
    assert len(check)==1 and check[0]["status"]=="cash_event_matched",check
    source_ok={"上市":{"parsed_windows":1,"errors":[]}}
    ref,status=official_reference_bars(event_stock,raw,(factors,set(),True),{"上市":official_rows},source_ok)
    assert status=="ready_reference_research" and ref==corrected
    # Yahoo does not always adjust for stock rights: a verified official
    # reference ratio can be used in a separate technical research view.
    rights={**official_fixture,"data":[["115年7月2日","2330","100","92","權"]]}
    rights_rows=parse_official_actions(rights,"2026-07-01","2026-07-02")
    unity={"2026-07-01":(100,1.),"2026-07-02":(92,1.)}
    assert official_reference_bars(event_stock,raw,(unity,set(),True),{"上市":rights_rows},source_ok)==(corrected,"ready_reference_research")
    assert official_reference_bars(event_stock,raw,(factors,set(),True),{},source_ok)[1]=="unmatched_factor_change"
    assert official_reference_bars(event_stock,raw,(factors,{"2026-07-02"},True),{"上市":official_rows},source_ok)[1]=="split_reconciliation_required"
    assert official_reference_bars(event_stock,raw,(factors,set(),True),{"上市":official_rows},{"上市":{"parsed_windows":1,"errors":["failed"]}})[1]=="official_source_incomplete"
    wrong={**official_fixture,"data":[["115年7月2日","2330","101","92","權"]]}
    assert official_reference_bars(event_stock,raw,(unity,set(),True),{"上市":parse_official_actions(wrong,"2026-07-01","2026-07-02")},source_ok)[1]=="previous_close_mismatch"
    assert verify_action_factors(event_stock,raw,(factors,set(),True),{})[0]["status"]=="official_event_unmatched"
    bad_factors={**factors,"2026-07-01":(100,.90)}
    assert verify_action_factors(event_stock,raw,(bad_factors,set(),True),{"上市":official_rows})[0]["status"]=="factor_mismatch"
    try:
        parse_official_actions(official_fixture,"2026-07-03","2026-07-04")
    except ValueError:
        pass
    else:
        raise AssertionError("out-of-range exchange response accepted")
    # Optional factor cache is compatible with schema 1; malformed records
    # must not invalidate raw prices. Round-trip through the actual gzip cache.
    import tempfile
    global CACHE_PATH
    old_cache_path = CACHE_PATH
    try:
        with tempfile.TemporaryDirectory() as directory:
            CACHE_PATH = Path(directory) / "test.json.gz"
            cache_write({"test":raw}, "test", {"test":(factors,set(),True)})
            saved, cursor, saved_basis = cache_read()
            assert saved == {"test":raw} and cursor == "test"
            assert adjusted_signal_bars(raw,saved_basis["test"]) == (corrected,"ready")
            next_day = raw + [["2026-07-03",93,95,92,94,3000]]
            assert adjusted_signal_bars(next_day,saved_basis["test"])[1]=="adjustment_stale"
            with gzip.open(CACHE_PATH,"wt",encoding="utf-8") as fh:
                json.dump({"schema":1,"tickers":{"test":raw},"refresh_cursor":"old","price_basis":{"test":[None,[],True]}},fh)
            assert cache_read() == ({"test":raw},"old",{})
    finally:
        CACHE_PATH = old_cache_path
    assert evaluate({"code": "3718", "date": short[-1][0], "name": "測試"}, short) is None
    # CI exercises the same offline regression as the acceptance preview.
    import sys
    from test_screener_stability import run_self_test as stability_self_test
    assert stability_self_test(sys.modules[__name__])
    print("SELF TEST PASS")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--self-test", action="store_true")
    args = p.parse_args()
    self_test() if args.self_test else run()
