"""Offline production gate, including a synthetic replay of run 245 counts."""
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import refresh_gate as gate
import run_screener as rs
from test_screener_stability import fixture_bars, run_fixture


class CoverageTests(unittest.TestCase):
    def setUp(self):
        day = "2026-12-29"
        short = [dict(code=c, available=n, required=70)
                 for c,n in zip(["7710","7867","7901","8058"], [44,39,5,17])]
        codes = [x["code"] for x in short] + [str(i) for i in range(3000,4004)]
        self.proof = dict(day=day, eligible=codes, downloaded=codes[:426],
                          verified_cache=dict.fromkeys(codes[426:], day))
        self.refresh = dict(attempted=426, success=426, failed=0, same_day_verified_cache=582,
                            adjustment_refresh_eligible=426, coverage=self.proof)
        self.scan = dict(market_date=day, market_dates={"上市":day,"上櫃":day},
                         market_scope_complete=True, calendar_sources=["fixture"],
                         status="partial", eligible=1008, history_ready=1004,
                         insufficient_history=short, history_refresh=self.refresh)
        self.prices = dict(market_date=day, prices={c:dict(market_date=day,source="TWSE",close=100) for c in gate.PRICE_SYMBOLS})
        self.charts = dict(tickers={c:dict(last_date=day) for c in gate.CHART_SYMBOLS})

    def manifest(self):
        inputs = {"prices.json":self.prices, "history.json":self.charts, "screener.json":self.scan}
        with patch.object(Path,"read_text",lambda path,**kw: json.dumps(inputs[path.name])), \
                patch("archive_guard.audit",return_value={"ok":True}), \
                patch.object(gate,"MANIFEST") as output, redirect_stdout(io.StringIO()):
            gate.write_manifest("fixture")
        return json.loads(output.write_text.call_args.args[0])

    def test_245_short_is_not_failure(self):
        m = self.manifest()
        self.assertEqual(m["reasons"], [])
        self.assertTrue(m["sources_ok"] and m["complete"])
        self.assertEqual(rs.MIN_BARS,70)
        self.assertIn("99.60%",rs.history_coverage_warning(1004,1008))

    def test_independent_quote_gate(self):
        self.prices["prices"] = {}
        m = self.manifest()
        self.assertFalse(m["sources_ok"])
        self.assertFalse(m["complete"])
        self.assertEqual(m["reasons"], ["庫存／已實現股價不完整或過期"])

    def test_failed(self):
        self.refresh.update(failed=1, success=425)
        m = self.manifest()
        self.assertFalse(m["sources_ok"])
        self.assertIn("下載失敗",m["reasons"][0])

    def test_overlap_duplicate_and_foreign(self):
        for code in ("3422","3001","9999"):
            self.proof["downloaded"][4] = code
            self.assertIsNotNone(gate.refresh_issue(self.scan))

    def test_unverified_or_wrong_day(self):
        for stamp in (None,"2026-12-28","2026-12-30"):
            self.proof["verified_cache"]["3422"] = stamp
            self.assertIsNotNone(gate.refresh_issue(self.scan))
        del self.refresh["coverage"]
        self.assertIsNotNone(gate.refresh_issue(self.scan))

    def test_missing_download(self):
        self.proof["downloaded"].pop()
        self.refresh.update(attempted=425,success=425)
        self.assertIn("待補抓",gate.refresh_issue(self.scan))

    def test_legacy_full_download_only(self):
        self.scan["history_refresh"] = dict(attempted=1008, failed=0)
        self.assertIsNone(gate.refresh_issue(self.scan))
        self.scan["history_refresh"]["attempted"] = 426
        self.assertIsNotNone(gate.refresh_issue(self.scan))

    def test_actual_screener_checks_factors_before_certifying(self):
        bars = fixture_bars()
        day = bars[-1][0]
        factors = {b[0]:(b[4],1.) for b in bars}
        cache = {code:fixture_bars() for code in ("2101","2102","2103")}
        basis = {"2101":(factors,[],True),
                 "2102":({d:p for d,p in factors.items() if d!=day},[],True)}
        with patch.object(rs,"cache_read",return_value=(cache,"",basis)):
            report,_ = run_fixture(rs,fail_replay=False)
        proof = report["history_refresh"]["coverage"]
        self.assertEqual(proof["verified_cache"],{"2101":day})
        self.assertTrue({"2102","2103"} <= set(proof["downloaded"]))
        self.assertIsNone(gate.refresh_issue(report))
        mixed,_ = run_fixture(rs,fail_replay=False,include_missing=True)
        self.assertTrue(any("92.86%" in w for w in mixed["warnings"]))
