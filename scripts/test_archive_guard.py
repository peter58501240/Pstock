import os
import unittest
from unittest.mock import patch
from datetime import datetime,timedelta
from tempfile import TemporaryDirectory
from pathlib import Path

import archive_guard as guard
from archive_retry import begin,end,due,TZ,target


class RetryTests(unittest.TestCase):
    def test_attempts(self):
        day="2026-12-24"
        now=datetime.fromisoformat(day).replace(hour=16,tzinfo=TZ)
        state={}
        for i in range(1,5):
            self.assertTrue(due(state,day,now))
            state=end(begin(day,state,now),False,now)
            self.assertEqual(state["attempt"],i)
            self.assertEqual(state["status"],"failed" if i==4 else "waiting")
            self.assertFalse(due(state,day,now+timedelta(minutes=59)))
            now+=timedelta(hours=1)
        self.assertFalse(due(state,day,now))
        self.assertTrue(due(state,"2026-12-28",now))
        self.assertFalse(due(end(state,True,now),day,now))

    @patch("archive_retry.planned_sessions",return_value=["2026-12-28"])
    def test_holiday(self,_):
        self.assertIsNone(target(datetime(2026,12,25,16,tzinfo=TZ)))

    @patch.dict(os.environ,GITHUB_SHA="abc")
    @patch("archive_guard.fetch",side_effect=OSError)
    def test_recovery(self,remote):
        day="2026-12-24"
        watch=dict(candidates=[dict(code="1234",close=15,reason="original")],
                   signals=[],nearby=[],tracking=[],
                   sessions=[dict(day=day,pool=1,confirmed=0,near=0)])
        p=dict(market_date=day,market_scope_complete=True,status="ready",updated_at=day,
               market_dates={"上市":day,"上櫃":day},daily_watch=watch,
               opportunity_lab=dict(status="ready",candidates=[]),
               swing_benchmark=dict(status="ready",candidates=[]))
        with TemporaryDirectory() as folder:
            root=Path(folder)
            guard.protect(root,p,[day],{})
            info=guard.audit(root,day)
            self.assertTrue(info["ok"])
            guard.write(root/"2026-12.json",{})
            self.assertFalse(guard.audit(root,day)["ok"])
            guard.repair(root,[day])
            self.assertTrue(guard.audit(root,day)["ok"])
            self.assertEqual(guard.read(root/"2026-12.json")[day]["rows"]["1234"]["reason"],"original")
            remote.side_effect=lambda name:guard.read(root/name.split("/")[-1])
            manifest=dict(market_date=day,archive=info)
            self.assertTrue(guard.published_ok(manifest,root))
            remote.side_effect=lambda name:{}
            self.assertFalse(guard.published_ok(manifest,root))

