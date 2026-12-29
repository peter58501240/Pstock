"""Official close pairs for the portfolio only; never feed the screener or charts."""
import math
import re
from datetime import date, timedelta
from urllib.parse import urlencode


def iso_day(value):
    if not isinstance(value, (str, int)):
        return None
    s = str(value).strip()
    m = re.fullmatch(r"(\d{2,4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        y, mo, d = map(int, m.groups())
    elif re.fullmatch(r"\d{7,8}", s):
        y, mo, d = int(s[:-4]), int(s[-4:-2]), int(s[-2:])
    else:
        return None
    try:
        return date(y + 1911 if y < 1911 else y, mo, d).isoformat()
    except ValueError:
        return None


def positive(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(str(value).replace(",", "").strip())
        return n if math.isfinite(n) and n > 0 else None
    except (TypeError, ValueError):
        return None


def field(value):
    return re.sub(r"\s+", "", re.sub(r"<[^>]*>", "", str(value)))


def columns(fields, aliases):
    matches = [i for i, f in enumerate(fields) if field(f) in aliases]
    return matches[0] if len(matches) == 1 else None


def daily_rows(payload, day, symbols, source, *, legacy=False):
    """Accept only a response that confirms the requested date and unique codes."""
    if not isinstance(payload, dict):
        return {}
    if str(payload.get("stat", "OK")).upper() != "OK":
        return {}
    dates = {iso_day(payload[k]) for k in ("date", "reportDate", "report_date") if k in payload and payload[k] not in (None, "")}
    if dates != {day}:
        return {}
    tables = payload.get("tables") or [payload]
    out, seen, duplicate = {}, set(), set()
    for table in tables:
        fields = table.get("fields") or table.get("columnNames") or []
        rows = table.get("data") or table.get("aaData") or []
        if legacy and not fields and "aaData" in table:
            # Documented regular-lot daily quote layout; take close only, not volume.
            fields = ["代號", "名稱", "收盤"]
        ci = columns(fields, {"證券代號", "代號", "股票代號"})
        ni = columns(fields, {"證券名稱", "名稱", "股票名稱"})
        pi = columns(fields, {"收盤價", "收盤"})
        if None in (ci, ni, pi):
            continue
        for row in rows:
            if not isinstance(row, list) or len(row) <= max(ci, ni, pi):
                continue
            code = str(row[ci]).strip()
            if code not in symbols:
                continue
            if code in seen:
                duplicate.add(code)
            seen.add(code)
            close = positive(row[pi])
            if close is not None:
                out[code] = {"close": close, "name": str(row[ni]).strip(), "source": source, "market_date": day}
    return {code: item for code, item in out.items() if code not in duplicate}


def previous_session(day, get):
    """Two official monthly trading histories must agree on the adjacent date."""
    current = date.fromisoformat(day)
    month = current.replace(day=1)
    prior_month = (month - timedelta(days=1)).replace(day=1)
    previous = []
    for code in ("2330", "0050"):
        sessions = set()
        for m in (month, prior_month):
            url = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?" + urlencode({"response": "json", "date": m.strftime("%Y%m%d"), "stockNo": code})
            payload = get(url)
            title = str(payload.get("title", ""))
            if payload.get("stat") != "OK" or not re.search(r"(?<!\d)" + code + r"(?!\d)", title):
                raise ValueError(f"{code} 官方交易日曆無法核對")
            fields = payload.get("fields", [])
            di, ci = columns(fields, {"日期"}), columns(fields, {"收盤價", "收盤"})
            if di is None or ci is None:
                raise ValueError("官方交易日曆欄位不完整")
            for row in payload.get("data", []):
                if len(row) <= max(di, ci):
                    continue
                d = iso_day(row[di])
                if d and d[:7] == m.isoformat()[:7] and d <= day and positive(row[ci]) is not None:
                    sessions.add(d)
            earlier = sorted(d for d in sessions if d < day)
            if day in sessions and earlier:
                break
        if day not in sessions or not earlier:
            raise ValueError(f"{code} 無法證實當日及前一交易日")
        previous.append(earlier[-1])
    if len(set(previous)) != 1:
        raise ValueError("兩支官方基準的前一交易日不一致")
    return previous[0]


OFFICIAL_SOURCES = {"TWSE", "TPEx", "TPEx official DailyClose", "TWSE MI_INDEX JSON", "TPEx DailyClose JSON", "TPEx regular-lot JSON (close only)"}
BASIS = "official_unadjusted_close"


def matches_code(code, item):
    return isinstance(item, dict) and all(item.get(k, code) == code for k in ("symbol", "code"))


def cache_rows(day, symbols, rows):
    """Only exact symbol/date, positive, official unadjusted closes are reusable."""
    if not day or iso_day(day) != day or not isinstance(rows, dict):
        return {}
    return {code: {**item, "close": positive(item["close"])}
            for code, item in rows.items()
            if code in symbols and matches_code(code, item) and item.get("market_date") == day
            and isinstance(item.get("source"), str) and item["source"] in OFFICIAL_SOURCES
            and positive(item.get("close")) is not None}


def merge_cache(cache, payload, symbols):
    """Import previously verified daily pairs or a saved cache, never generic history."""
    if not isinstance(payload, dict) or payload.get("basis") != BASIS:
        return
    days = payload.get("days")
    if isinstance(days, dict):
        entries = days.items()
    else:
        entries = [(payload.get("trade_date"), payload.get("prices")),
                   (payload.get("previous_date"), payload.get("previous_prices"))]
    for day, rows in entries:
        valid = cache_rows(day, symbols, rows)
        if valid:
            cache.setdefault(day, {}).update(valid)


def collect_day(day, symbols, get, initial=None, cache=None):
    """Fill symbol+date gaps with official JSON, never stale prices or volume."""
    # Only accept old source rows with response-confirmed dates. The legacy
    # MI_INDEX helper labels rows with its request date, so re-query it here.
    out = {code: item for code, item in cache_rows(day, symbols, initial).items()
           if item["source"] in {"TWSE", "TPEx", "TPEx official DailyClose"}}
    for code, item in cache_rows(day, symbols, (cache or {}).get(day)).items():
        out.setdefault(code, item)
    errors = []
    roc = str(int(day[:4])-1911) + day[4:].replace("-", "/")
    urls = [
        ("TWSE MI_INDEX JSON", "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?" + urlencode({"response": "json", "date": day.replace("-", ""), "type": "ALLBUT0999"}), False),
        ("TPEx DailyClose JSON", "https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?" + urlencode({"date": day.replace("-", "/"), "response": "json"}), False),
        ("TPEx regular-lot JSON (close only)", "https://www.tpex.org.tw/web/stock/aftertrading/otc_quotes_no1430/stk_wn1430_result.php?" + urlencode({"l": "zh-tw", "o": "json", "d": roc, "s": "0,asc,0", "se": "EW"}), True),
    ]
    for source, url, legacy in urls:
        missing = set(symbols) - out.keys()
        if not missing:
            break
        try:
            found = daily_rows(get(url), day, missing, source, legacy=legacy)
            if not found:
                errors.append(f"{day} {source}: 無相符缺項")
            out.update(found)
        except Exception as exc:
            errors.append(f"{day} {source}: {type(exc).__name__}: {exc}")
    return out, errors


def build_daily(merged, symbols, expected, get, cache=None):
    cache = {} if cache is None else cache
    current, errors = collect_day(expected, symbols, get, merged, cache)
    day = expected if current else max((v.get("market_date") for v in merged.values() if iso_day(v.get("market_date")) and v["market_date"] <= expected), default=None)
    if not current:
        cached_day = max((d for d, rows in cache.items() if iso_day(d) == d and d <= expected and cache_rows(d, symbols, rows)), default=None)
        day = max((d for d in (day, cached_day) if d), default=None)
    if day == expected and not current:
        day = None
    if day and day != expected:
        current, extra = collect_day(day, symbols, get, merged, cache)
        errors.extend(extra)
        if not current:
            day = None
    previous, prior = None, {}
    if day:
        try:
            # If the immediately preceding calendar date has verified official
            # closes, there cannot be an intervening market session. Otherwise
            # use the two official monthly histories (weekends/closures/gaps).
            adjacent = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
            prior, extra = collect_day(adjacent, symbols, get, cache=cache)
            if prior:
                previous = adjacent
                errors.extend(extra)
            else:
                previous = previous_session(day, get)
                if previous == adjacent:
                    errors.extend(extra)
                else:
                    prior, extra = collect_day(previous, symbols, get, cache=cache)
                    errors.extend(extra)
        except Exception as exc:
            errors.append(f"前一交易日未驗證: {exc}")
    for code, item in current.items():
        if item["market_date"] >= (merged.get(code, {}).get("market_date") or ""):
            merged[code] = item
    result = {"trade_date": day, "previous_date": previous, "expected_date": expected, "prices": current, "previous_prices": prior, "errors": errors, "basis": BASIS}
    merge_cache(cache, result, symbols)
    return result
