from datetime import date
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from core import workbench as wb, track_profiles as tp
from core.db import Database
from core.tracking_dashboard import tracking_dashboard
from web_server import _list_articles, _manual_add_article


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "test.db"
        self.config = {"database": {"path": str(path)}, "processing": {"max_score_articles_per_run": 4}}
        db = Database(str(path))
        self.addCleanup(db.close)
        self.ctx = SimpleNamespace(db=db, db_path=path, config=self.config,
                                   connect_db=lambda: wb.open_profiles(self.config))
        self.c = self.ctx.connect_db()
        self.addCleanup(self.c.close)
        self.ids = db.save_articles_batch([dict(title="Test " + str(i), doi="10.1234/p" + str(i),
            journal="J", processing_status="eligible", abstract="Evidence", discovered_via="rss")
            for i in range(6)])
        self.p = tp.save_profile(self.c, dict(name="A", topics=["A"], enabled=True))["id"]

    def test_shared_selection(self):
        self.assertEqual(_list_articles(self.ctx, {})["total"], 0)
        ids = self.ids[:2]
        self.assertEqual(wb.decide(self.c, dict(ids=ids, action="ignore", profile_id=self.p)), 2)
        self.assertEqual(tracking_dashboard(self.ctx, {"profile_id":[str(self.p)]})["total"], 4)
        self.assertEqual(tracking_dashboard(self.ctx, {})["total"], 6)
        self.assertEqual(wb.decide(self.c, dict(ids=ids, action="save", profile_id=self.p)), 2)
        self.assertEqual(wb.decide(self.c, dict(ids=ids, action="save")), 0)
        self.assertEqual(_list_articles(self.ctx, {})["total"], 2)
        self.assertEqual(self.c.execute("SELECT count(*) FROM articles").fetchone()[0], 6)
        with self.assertRaises(ValueError):
            wb.decide(self.c, dict(ids=[self.ids[-1], 9999999], action="save"))
        self.assertEqual(_list_articles(self.ctx, {})["total"], 2)
        body, code = _manual_add_article(self.ctx, dict(doi="10.1234/p3", title="Test 3",
                                                        journal="J", abstract="Evidence"))
        self.assertEqual((code, body["duplicate"]), (200, False))
        self.assertEqual(_list_articles(self.ctx, {})["total"], 3)

    def test_scheduled_profiles(self):
        tp.save_profile(self.c, dict(name="B", topics=["B"], enabled=True))
        day = date.today().isoformat()
        with patch.object(tp, "LLMAnalyzer") as mock:
            mock.return_value.filter_relevance.return_value = dict(score=8, reason="相关", basis="abstract",
                                                                   model="local", prompt_version="1")
            profiles = wb.scheduled_profiles(self.config)
            results = wb.run_profiles(self.config, profiles, day, "daily", 3)
            self.assertEqual([r["attempted"] for r in results], [2, 1])
            self.assertEqual([r["selected"] for r in results], [2, 1])
            wb.run_profiles(self.config, profiles, day, "weekly")
            self.assertEqual(mock.return_value.filter_relevance.call_count, 3)
        self.assertEqual(len(tp.reports(self.c, self.p)), 2)
        self.assertEqual(_list_articles(self.ctx, {})["total"], 0)

    def test_opt_in_archive(self):
        with self.c:
            self.c.execute("UPDATE articles SET created_at=datetime('now','-91 days')")
            self.c.execute("INSERT INTO candidate_archive_rules(profile_id) VALUES (0)")
        wb.decide(self.c, dict(ids=self.ids[:1], action="save"))
        wb.archive_due(self.config, "2026-11-10")
        self.assertEqual(tracking_dashboard(self.ctx, {"period":["all"],"scope":["ignored"]})["total"], 5)
        wb.decide(self.c, dict(ids=self.ids[1:2], action="restore"))
        wb.archive_due(self.config, "2026-11-11")
        self.assertEqual(tracking_dashboard(self.ctx, {"period":["all"]})["total"], 2)
        self.assertEqual(_list_articles(self.ctx, {})["total"], 1)
