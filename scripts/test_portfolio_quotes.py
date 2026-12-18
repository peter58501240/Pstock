"""Offline tests of official closing pairs and exact-date fallback."""
import unittest
from urllib.parse import urlparse, parse_qs
from portfolio_quotes import BASIS, build_daily, collect_day, daily_rows, merge_cache, previous_session

DAY, PREV = "2026-12-16", "2026-12-15"
SYMBOLS = {"00935", "3491", "5347", "6147"}
CLOSES = {DAY: {"00935": 42.29, "3491": 1470, "5347": 111.5, "6147": 129.5},
          PREV: {"00935": 40.92, "3491": 1430, "5347": 106, "6147": 119.5}}


def daily(day, codes):
    return {"date": day.replace("-", ""), "stat": "OK", "tables": [{"fields": ["證券代號", "證券名稱", "成交股數", "收盤價"], "data": [[c, c, 1, CLOSES[day][c]] for c in codes]}]}


def fixture(url):
    q = parse_qs(urlparse(url).query)
    if "STOCK_DAY?" in url:
        code = q["stockNo"][0]
        return {"stat": "OK", "title": f"115年12月 {code} 日成交資訊", "fields": ["日期", "收盤價"], "data": [["115/12/14", 100], ["115/12/15", 100], ["115/12/16", 101]]}
    if "MI_INDEX?" in url:
        return daily(DAY if q["date"][0]=="20261216" else PREV, {"00935"})
    if "dailyQuotes?" in url:
        d = DAY if q["date"][0]=="2026/12/16" else PREV
        return {"date": d.replace("-", "/"), "stat": "ok", "tables": [{"fields": ["代號", "名稱", "收盤"], "data": [[c,c,CLOSES[d][c]] for c in SYMBOLS-{"00935"}]}]}
    raise AssertionError(url)


class PortfolioTests(unittest.TestCase):
    def test_exact_pair_repairs_missing_otc_and_etf_previous(self):
        merged={"00935":{"close":42.29,"market_date":DAY,"source":"TWSE MI_INDEX"}}
        d=build_daily(merged,SYMBOLS,DAY,fixture)
        self.assertEqual((d["trade_date"],d["previous_date"]),(DAY,PREV))
        self.assertEqual({c:r["close"] for c,r in d["prices"].items()},CLOSES[DAY])
        self.assertEqual({c:r["close"] for c,r in d["previous_prices"].items()},CLOSES[PREV])
        self.assertAlmostEqual(d["prices"]["00935"]["close"]-d["previous_prices"]["00935"]["close"],1.37)
        self.assertEqual(set(merged),SYMBOLS)

    def test_wrong_date_duplicate_invalid_and_missing_columns_rejected(self):
        p=daily(DAY,{"00935"})
        self.assertEqual(daily_rows(p,PREV,SYMBOLS,"test"),{})
        p["tables"][0]["data"].append(p["tables"][0]["data"][0])
        self.assertEqual(daily_rows(p,DAY,SYMBOLS,"test"),{})
        p["tables"][0]["data"]=[["00935","ETF",1,"--"]]
        self.assertEqual(daily_rows(p,DAY,SYMBOLS,"test"),{})
        self.assertEqual(daily_rows({"tables":p["tables"]},DAY,SYMBOLS,"test"),{})

    def test_same_day_one_missing_fills_legacy_close_only(self):
        def get(url):
            if "dailyQuotes?" in url:
                return {"date":DAY,"tables":[{"fields":["代號","名稱","收盤"],"data":[["3491","A",1470],["5347","B",111.5]]}]}
            if "stk_wn1430" in url:
                return {"reportDate":"115/12/16","aaData":[["6147","C","129.50","+10.00", "irrelevant volume"]]}
            return fixture(url)
        prices,_=collect_day(DAY,SYMBOLS,get)
        self.assertEqual(prices["6147"]["close"],129.5)
        self.assertNotIn("volume",prices["6147"])
        self.assertEqual(set(prices),SYMBOLS)

    def test_failures_no_fabricated_previous(self):
        def get(url):
            if "STOCK_DAY?" in url or "20261215" in url or "12%2F15" in url: raise TimeoutError("calendar or prior quotes")
            return fixture(url)
        d=build_daily({},SYMBOLS,DAY,get)
        self.assertIsNone(d["previous_date"])
        self.assertEqual(d["previous_prices"],{})
        self.assertTrue(d["errors"])

    def test_cached_exact_prior_closes_survive_tpex_timeout(self):
        import json
        from pathlib import Path
        seed = json.loads((Path(__file__).resolve().parents[1] / "data/portfolio_close_seed.json").read_text(encoding="utf-8"))
        cache = {}
        codes = {"00935", "2030", "3481", "3491", "4919", "5347", "5471", "6147", "6442", "6706"}
        merge_cache(cache, seed, codes)
        today = "2026-12-17"
        fresh = dict(cache[today])
        # Reproduce run #207: current official quotes work; prior endpoints time out.
        def timeout(url):
            raise TimeoutError(url)
        d = build_daily(fresh, codes, today, timeout, cache)
        self.assertEqual(d["previous_date"], DAY)
        self.assertEqual(set(d["prices"]), codes)
        self.assertEqual(set(d["previous_prices"]), codes)
        self.assertEqual([d["previous_prices"][c]["close"] for c in ("3491", "5347", "6147")], [1470, 111.5, 129.5])
        qty = dict(zip(("00935", "2030", "3481", "3491", "4919", "5347", "5471", "6147", "6442", "6706"), (550,1000,1000,10,300,200,320,200,10,300)))
        before = sum(qty[c]*d["previous_prices"][c]["close"] for c in codes)
        after = sum(qty[c]*d["prices"][c]["close"] for c in codes)
        self.assertAlmostEqual(before, 219437.5)
        self.assertAlmostEqual(after, 228423.0)
        self.assertEqual(d["errors"], [])
        self.assertEqual(cache[DAY]["3491"]["source"], "TPEx official DailyClose")

    def test_cache_wrong_date_and_nonofficial_rejected(self):
        cache = {}
        merge_cache(cache, {"basis": BASIS, "days": {DAY: {
            "3491": {"close": 1470, "market_date": PREV, "source": "TPEx official DailyClose"},
            "5347": {"close": 111.5, "market_date": DAY, "source": "Yahoo"},
            "6147": {"close": 129.5, "market_date": DAY, "source": "TPEx official DailyClose"}}}}, SYMBOLS)
        self.assertEqual(set(cache[DAY]), {"6147"})
        prices, _ = collect_day(DAY, SYMBOLS, fixture, cache=cache)
        self.assertEqual(set(prices), SYMBOLS)
        self.assertEqual(prices["3491"]["close"], 1470)

    def test_fresh_official_supersedes_same_day_cache(self):
        cache = {DAY: {"3491": {"close": 1400, "market_date": DAY, "source": "TPEx official DailyClose"}}}
        fresh = {"3491": {"close": 1470, "market_date": DAY, "source": "TPEx official DailyClose"}}
        prices, _ = collect_day(DAY, {"3491"}, fixture, fresh, cache)
        self.assertEqual(prices["3491"]["close"], 1470)

    def test_calendar_weekend_and_disagreement(self):
        def monday(url):
            code=parse_qs(urlparse(url).query)["stockNo"][0]
            return {"stat":"OK","title":f"115年12月 {code} 成交資訊","fields":["日期","收盤價"],"data":[["115/12/11",100],["115/12/14",101]]}
        self.assertEqual(previous_session("2026-12-14",monday),"2026-12-11")
        def disagree(url):
            d=fixture(url)
            if "stockNo=0050" in url:d["data"].pop(1)
            return d
        with self.assertRaises(ValueError):previous_session(DAY,disagree)

class ChartFallbackTests(unittest.TestCase):
    def setUp(self):
        from datetime import date, timedelta
        self.rows = [dict(date=str(date(2026, 12, 17)-timedelta(days=n)), open=98,
                          high=102, low=96, close=100, volume=1000) for n in range(120, -1, -1)]

    def choose(self, yahoo, finmind, saved=None):
        from unittest.mock import patch
        import update_history as h
        daily = {"prices": {"1234": {"market_date": "2026-12-17", "close": 100}}}
        with patch.object(h, "fetch_yahoo", return_value=yahoo), patch.object(
                h, "fetch_finmind", return_value=finmind) as backup:
            result = h.chart_history("1234", "2026-12-17", daily,
                                     lambda: {"1234": {"bars": saved or []}})
            return result, backup.call_count

    def test_missing_or_conflicting_close_uses_checked_daily_bars(self):
        for rows in (self.rows[:-1], self.rows[:-1]+[dict(self.rows[-1], close=99)]):
            (out, _, source), calls = self.choose(rows, self.rows)
            self.assertEqual((source, out[-1]["close"], calls), ("FinMind", 100, 1))
        self.assertEqual(self.choose(self.rows, [])[1], 0)

    def test_prior_publication_and_no_future_or_missing_volume(self):
        import update_history as h
        missing = self.rows[:-1]+[dict(self.rows[-1], volume=None),
                                 dict(self.rows[-1], date="2026-12-18")]
        (out, _, source), _ = self.choose(missing, [], self.rows)
        self.assertEqual((source, out[-1]["date"]), ("previous publication", "2026-12-17"))
        (out, _, _), _ = self.choose(missing, [])
        self.assertEqual(out[-1]["date"], "2026-12-16")
        self.assertEqual(h.valid_bars([dict(self.rows[-1], volume=0)], "2026-12-17")[0]["volume"], 0)


if __name__=="__main__":unittest.main()
