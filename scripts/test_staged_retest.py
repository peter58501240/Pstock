"""Regression tests for the production A-class staging and ranking."""
import unittest
from datetime import date, timedelta

from staged_retest import apply_staged_retest, bollinger_position, scan_retest
from run_screener import evaluate, rank_candidates, a_research_details, research_liquidity, entry_pool
from trade_quality import quality_score


def bar(i, opened, high, low, close, volume=1_000_000):
    return [(date(2026,1,1)+timedelta(days=i)).isoformat(),
            opened, high, low, close, volume]


def fixture():
    history = [bar(i, 100, 101, 99, 100) for i in range(70)]
    breakout = bar(70, 101, 104, 100, 103, 1_200_000)
    touch = bar(71, 102, 102.5, 100.8, 101, 800_000)
    confirmation = bar(72, 101.5, 103.5, 101.3, 103, 1_200_000)
    return history, breakout, touch, confirmation


class RetestTest(unittest.TestCase):
    def test_multiday_and_single_confirmation(self):
        history, breach, touch, confirm = fixture()
        self.assertEqual(scan_retest(history + [breach, touch])["retest_state"], "pulling_back")
        bars = history + [breach, touch, confirm]
        result = scan_retest(bars)
        self.assertEqual(result["retest_state"], "confirmed")
        self.assertEqual(result["breakout_level"], 101)
        self.assertEqual(result["breakout_date"], breach[0])
        self.assertLess(result["retest_min_volume_ratio"], 1)
        self.assertTrue(result["retest_at_or_below_5"])
        self.assertGreater(result["retest_close_position"], 5)
        late = bar(73, 103, 103.9, 102.9, 103.2)
        self.assertEqual(scan_retest(bars + [late])["retest_state"], "already_confirmed")
        self.assertEqual(scan_retest(bars)["retest_state"], "confirmed")

    def test_failure_and_hold(self):
        history, breach, touch, confirm = fixture()
        drop = bar(71, 102, 102, 98, 98.5, 800_000)
        self.assertEqual(scan_retest(history+[breach, drop, confirm])["retest_state"], "invalid")
        deep_wick = bar(71, 101, 103.5, 98, 103, 800_000)
        self.assertEqual(scan_retest(history+[breach, deep_wick])["retest_state"], "invalid")
        no_touch = bar(71, 103, 103.9, 102.5, 103, 800_000)
        self.assertEqual(scan_retest(history+[breach, no_touch])["retest_state"], "awaiting_retest")
        self.assertIsNone(bollinger_position(history, 69, 100))

    def test_screener_defaults_to_staged_a_but_preserves_original(self):
        base, *sequence = fixture()
        bars = base + sequence
        stock = dict(code="2330", market="上市", name="TEST", date=bars[-1][0])
        normal = evaluate(stock, bars, staged_a=False)
        experiment = evaluate(stock, bars)
        self.assertEqual(normal["group"], "A")
        self.assertEqual(normal["entry_type"], "回踩轉強")
        self.assertNotIn("retest_state", normal)
        self.assertEqual(experiment["retest_state"], "confirmed")
        self.assertEqual(experiment["entry_type"], "量縮回踩止跌")
        self.assertEqual(normal["classic"], experiment["classic"])

    def test_research_keeps_risk_veto_and_computes_ceiling(self):
        q = {"quality_status": "avoid", "quality_state": "乖離過大，不追價",
             "stop": 97, "resistance": 120, "structure_support": 100,
             "retest_state": "pulling_back"}
        stock = {"close": 110, "volume": 800000}
        research = a_research_details(q, 110, 105, 102, 98, 101, 1, True, .8, stock, [])
        self.assertFalse(research["research_excluded"])
        self.assertEqual(q["quality_status"], "avoid")
        self.assertEqual(research["entry_ceiling"], 104.66)
        self.assertEqual(research["research_state"], "等待合理價位")
        q["retest_state"] = "invalid"
        self.assertTrue(a_research_details(q,110,105,102,98,101,1,True,.8,stock,[])["research_excluded"])
        # Low daily volume can still qualify for research on a liquid 20-day history.
        bars = [bar(i, 50, 51, 49, 50, 1_000_000) for i in range(20)]
        bars[-1][5] = 200_000
        self.assertTrue(research_liquidity({"close":50,"volume":200_000},bars))

    def test_guards_and_ordering(self):
        b, x, y, z = fixture()
        risky = {"entry_type":"回踩轉強","quality_status":"avoid","quality_state":"停損過遠"}
        self.assertEqual(apply_staged_retest(risky, b+[x,y,z], "B"), risky)
        prospect = apply_staged_retest(risky, b+[x,y,z], "A")
        self.assertEqual(prospect["quality_status"], "avoid")
        self.assertEqual(prospect["quality_state"], "停損過遠")
        base = {"group":"A","quality_status":"watch","entry_confirmed_at_close":True,
                "close":100,"stop":96,"stop_pct":4,"rr":2.5,"resistance":110,
                "dist_ma20":3,"dist_ma10":2,"stop_source":"近期確認轉折低點",
                "research_features":{"liquid_today":True}, "_ret20":3}
        high = {**base,"code":"2597","quality_status":"avoid","quality_state":"乖離過大，不追價",
                "dist_ma20":11.53,"_ret20":22.49}
        watch = {**base,"code":"1101"}
        wait = {**base,"code":"2454","quality_status":"wait","entry_confirmed_at_close":False}
        obs = []
        self.assertEqual([i["code"] for i in rank_candidates([high,watch,wait], observations=obs)],
                         ["1101"])
        self.assertEqual([i["code"] for i in obs], ["2454"])
        self.assertLessEqual(high["score"],55)
        self.assertLessEqual(wait["score"],70)
        self.assertEqual(high["entry_pool"],"excluded")
        def candidate(code, **kw):
            return {**base,"code":code,**kw}
        for overrides in (
                {"dist_ma20":8.01}, {"dist_ma10":7.01}, {"stop_pct":8.01},
                {"rr":1.99}, {"stop":None}, {"research_excluded":True}):
            self.assertEqual(entry_pool(candidate("1234",**overrides))[0],"excluded")
        for overrides in ({"rr":None}, {"group":"B","rr":None},
                          {"group":"C"}, {"entry_confirmed_at_close":False},
                          {"stop_source":"前 10 日區間低點（待確認）"}):
            self.assertEqual(entry_pool(candidate("1234",**overrides))[0],"observe")
        # No filler, even when all candidates have strong past returns.
        obs = []
        self.assertEqual(rank_candidates([candidate("2597",dist_ma20=11.53),
                         candidate("2504",rr=.09)], observations=obs),[])
        self.assertEqual(obs,[])
        self.assertEqual(len(rank_candidates([candidate(str(i)) for i in range(10)])),5)
        # Original strategy still returns its original independently ranked signal.
        self.assertEqual(len(rank_candidates([candidate("2597",quality_status="avoid")],mode="original")),1)
        sample = {"group":"A","quality_status":"watch","entry_type":"量縮回踩止跌",
                  "vol_ratio":1.4,"retest_state":"confirmed","retest_min_volume_ratio":.9}
        stronger = {**sample,"vol_ratio":.8,"retest_min_volume_ratio":.7}
        self.assertGreater(quality_score(stronger,.5,staged_a=True),
                           quality_score(sample,.5,staged_a=True))

if __name__ == "__main__":
    unittest.main()
