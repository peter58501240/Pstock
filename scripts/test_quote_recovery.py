"""No account data, disk writes or network calls."""
import json
import io
from contextlib import redirect_stdout
import unittest
from unittest.mock import patch

import refresh_gate as gate
import update_prices as prices
import portfolio_quotes as pq


DAY, PREV = "2026-12-29", "2026-12-28"
CODES = {"TEST_A", "TEST_B"}


def pair(day):
    return {code: dict(market_date=day, source=source, close=100)
            for code, source in zip(sorted(CODES), ("TWSE", "TPEx"))}


class QuoteRecovery(unittest.TestCase):
    def setUp(self):
        for module, key, value in [(prices,"SYMBOLS",CODES),(gate,"PRICE_SYMBOLS",CODES),
                                   (gate,"CHART_SYMBOLS",set())]:
            self.enterContext(patch.object(module,key,value))
        self.enterContext(patch.object(prices,"get_text",side_effect=OSError("offline")))
        self.enterContext(patch.object(prices,"fetch_tpex_recent",return_value={}))
        self.tw = self.enterContext(patch.object(prices,"fetch_twse",return_value={"TEST_A":pair(DAY)["TEST_A"]}))
        self.otc = self.enterContext(patch.object(prices,"fetch_tpex",return_value={"TEST_B":pair(DAY)["TEST_B"]}))
        self.cache = {PREV:pair(PREV)}
        self.scan = dict(market_date=DAY,market_dates={"上市":DAY,"上櫃":DAY},
                         calendar_sources=["mock"],status="ready",history_ready=2,eligible=2,
                         history_refresh={"attempted":2,"failed":0})

    def collect(self):
        return prices.collect_prices(DAY,self.cache)

    def check_gate(self,payload,ok):
        m = gate.manifest_for(payload,{},self.scan,"mock")
        self.assertEqual(m["complete"],ok,m["reasons"])
        self.assertNotIn("TEST_",json.dumps(m))
        return m["quote_summary"]

    def test_normal(self):
        self.assertEqual(self.check_gate(self.collect(),True)["verified"],2)

    def test_main_only_logs_aggregate_counts(self):
        self.tw.side_effect = OSError("TEST_A")
        self.cache[DAY] = pair(DAY)
        with patch.object(prices,"Path"), patch.object(prices,"load_portfolio_cache",return_value=self.cache), \
             patch.object(prices,"latest_closed_weekday",return_value=DAY), redirect_stdout(io.StringIO()) as log:
            prices.main()
        self.assertNotIn("TEST_",log.getvalue())
        self.assertEqual(json.loads(log.getvalue())["warnings"],["TWSE"])

    def test_primary_outage_recovered(self):
        self.tw.side_effect = OSError("TEST_A")
        self.cache[DAY] = pair(DAY)
        p = self.collect()
        self.assertEqual(p["errors"],[])
        self.assertEqual(self.check_gate(p,True)["warnings"],["TWSE"])

    def test_missing_stale_future_or_mismatched_backup(self):
        self.tw.side_effect = OSError()
        for bad in ({},{"market_date":PREV},{"market_date":"2026-12-30"},
                    {"symbol":"TEST_B"},{"code":"TEST_B"},{"source":"unverified"},
                    {"close":0},{"close":float("nan")},{"close":True}):
            with self.subTest(bad=bad):
                self.cache = {PREV:pair(PREV), DAY:{"TEST_A":{**pair(DAY)["TEST_A"],**bad}} if bad else {}}
                self.assertEqual(self.check_gate(self.collect(),False)["unverified"],1)

    def test_market_overlap(self):
        self.otc.return_value = pair(DAY)
        self.check_gate(self.collect(),False)

    def test_secondary_outage_recovered(self):
        self.otc.side_effect = OSError()
        self.cache[DAY] = pair(DAY)
        self.assertEqual(self.check_gate(self.collect(),True)["warnings"],["TPEx"])

    def test_mixed_days(self):
        self.otc.return_value = {"TEST_B":pair(PREV)["TEST_B"]}
        p = self.collect()
        self.assertEqual(len(p["stale_codes"]),1)
        self.assertEqual(self.check_gate(p,False)["wrong_date"],1)

    def test_previous_independent(self):
        del self.cache[PREV]["TEST_A"]
        s = self.check_gate(self.collect(),True)
        self.assertEqual((s["previous_date"],s["previous_count"]),(PREV,1))

    def test_cross_holiday(self):
        prior = "2026-12-24"
        with patch.object(pq,"previous_session",return_value=prior) as verify:
            daily = pq.build_daily(pair(PREV),CODES,PREV,prices.get_text,{prior:pair(prior)})
        verify.assert_called_once()
        self.assertEqual(daily["previous_date"],prior)
        self.assertEqual(daily["previous_prices"],pair(prior))

    def test_gate_rechecks_final_quotes(self):
        p = self.collect()
        for bad in ({"source":"Yahoo"},{"market_date":PREV},{"close":-1},{"symbol":"TEST_B"}):
            p["prices"]["TEST_A"] = {**pair(DAY)["TEST_A"],**bad}
            self.check_gate(p,False)
        p["prices"] = {**pair(DAY),"TEST_EXTRA":pair(DAY)["TEST_A"]}
        self.check_gate(p,False)
