import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from selection_archive import capture, read


class TestArchive(unittest.TestCase):
    def test_capture(self):
        dates = [(date(2026,1,1)+timedelta(days=i)).isoformat() for i in range(131)]
        bars = [[d,10,11,9,10,100] for d in dates]
        x = dict(code="0001",close=10,name="測試",market="上市",score=82,reason="原始")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def save(i,partial=False):
                day = dates[i]
                report=dict(market_date=day, market_scope_complete=not partial,
                            market_dates={"上市":day,"上櫃":day},updated_at=day,status="ready",
                            daily_watch=dict(sessions=[dict(day=day,pool=1)],candidates=[x],
                                             signals=[x],nearby=[],tracking=[]),
                            swing_benchmark=dict(candidates=[],status="ready"),
                            opportunity_lab=dict(candidates=[],status="ready"))
                capture(root,report,dates[:i+1],{"0001":bars[:i+1]},"test")
            save(69)
            month = dates[69][:7]
            start = root/(month+".json")
            before = start.read_bytes()
            x["reason"]="改版"
            save(69)
            self.assertEqual(before,start.read_bytes())
            original = read(start)[dates[69]]
            self.assertEqual(original["rows"]["0001"]["metrics"]["ma20"],10)
            self.assertEqual(original["rows"]["0001"]["metrics"]["macd_hist"],0)
            self.assertIsNone(original["rows"]["0001"]["metrics"]["rsi"])
            self.assertEqual(len(original["rows"]),1)
            save(70,True)
            self.assertNotIn(dates[70],read(root/"index.json"))
            bars[71][4]=None
            save(91)
            result = read(root/(month+"-returns.json"))[dates[69]]
            self.assertEqual(result["dates"],dates[70:92])
            self.assertEqual(result["bars"]["0001"][0],[10,11,9,10])
            self.assertIsNone(result["bars"]["0001"][1])
            bars[70][4] = 11
            for n in (29,30,59,60,61):
                save(69+n)
                path = read(root/(month+"-returns.json"))[dates[69]]
                self.assertEqual(path["dates"], dates[70:70+min(n,60)])
                self.assertEqual(path["bars"]["0001"][:22], result["bars"]["0001"])
                self.assertEqual(len(path["bars"]["0001"]), min(n,60))
            self.assertEqual(read(start)[dates[69]],original)
            from selection_archive import enrich
            row = dict(original["rows"]["0001"])
            del row["metrics"]
            enrich({"0001":row}, dates, {"0001":bars}, dates[69], True)
            self.assertTrue(row["supplement"])
            self.assertEqual(row["reason"],"原始")
            self.assertEqual(row["metrics"]["ma20"],10)

