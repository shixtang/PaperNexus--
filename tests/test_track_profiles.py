"""Profile behavior with a disposable discovery pool and fake scoring only."""
import sqlite3
import unittest
from datetime import date, timedelta
from unittest.mock import patch

from core import track_profiles as tp
from core.analyzer import LLMError
from core.db import Database


class TrackProfiles(unittest.TestCase):
    def setUp(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        self.conn = db._memory_conn
        self.conn.row_factory = sqlite3.Row
        tp.init_schema(self.conn)
        tp.init_schema(self.conn)
        self.day = date.today()
        self.config = {"research_topics": ["global"], "processing": {"max_score_articles_per_run": 2}}
        self.p = tp.save_profile(self.conn, dict(name="吸附", topics=["adsorption"]))
        self.pid = self.p["id"]
        self.analyzer = self.enter_mock()
        self.analyzer.return_value.filter_relevance.return_value = self.result(9)

    def enter_mock(self):
        mock = patch.object(tp, "LLMAnalyzer")
        self.addCleanup(mock.stop)
        return mock.start()

    def result(self, score, basis="title"):
        return dict(score=score, model="test", reason="示例", basis=basis, prompt_version="v2")

    def paper(self, via="rss", journal="Science", state="eligible", days=0):
        with self.conn:
            return self.conn.execute("""INSERT INTO articles
                  (title, journal, discovered_via, processing_status, pub_date, created_at, relevance, in_library)
                  VALUES('title', ?, ?, ?, ?, datetime('now', ?), 7, 0)""",
                  (journal, via, state, (self.day - timedelta(days=days)).isoformat(),
                   f"-{days} days")).lastrowid

    def score(self, pid=None, limit=None):
        return tp.score_profile(self.conn, self.config, pid or self.pid, limit)

    def test_isolated_scores_and_revision(self):
        aid = self.paper()
        p2 = tp.save_profile(self.conn, dict(name="催化", topics=["catalysis"], enabled=True))
        self.assertEqual(self.score()["scored"], 1)
        self.assertEqual(self.score()["attempted"], 0)
        self.analyzer.return_value.filter_relevance.return_value = self.result(2)
        self.score(p2["id"])
        self.assertEqual(self.analyzer.call_args.args[0]["research_topics"], ["catalysis"])
        self.assertEqual(self.config["research_topics"], ["global"])
        self.assertEqual([p["relevant"] for p in tp.list_profiles(self.conn)], [1, 0])
        for pid, score in [(self.pid, 9), (p2["id"], 2)]:
            condition, args = tp.candidate_filter(self.conn, pid)
            row = self.conn.execute(f"""SELECT a.id, ps.score, a.relevance, a.in_library
                  FROM articles a {tp.score_join(pid)} WHERE {condition}""", args).fetchone()
            self.assertEqual(tuple(row), (aid, score, 7, 0))
        self.assertEqual(tp.save_profile(self.conn, dict(id=self.pid, threshold=10))["scored"], 1)
        revised = tp.save_profile(self.conn, dict(id=self.pid, topics=["new"]))
        self.assertEqual((revised["scored"], revised["pending"], revised["revision"]), (0, 1, 2))
        self.assertEqual(tp.get_profile(self.conn, p2["id"])["scored"], 1)

    def test_filters_and_budget(self):
        self.paper("manual")
        self.paper("explore")
        self.paper(state="outside_window")
        self.paper(state="needs_date")
        self.paper(journal="Nature")
        self.paper("author_watch")
        linked = self.paper("openalex_query")
        with self.conn:
            self.conn.execute("INSERT INTO article_sources(article_id,source_key) VALUES(?,?)",
                              (linked, "citation_watch"))
        p = tp.save_profile(self.conn, dict(id=self.pid, sources=["citation_watch"], journals=["science"]))
        self.assertEqual(p["total"], 1)
        self.assertEqual(self.score(limit=0)["attempted"], 0)
        self.analyzer.assert_not_called()
        self.assertEqual(self.score()["scored"], 1)
        self.paper()
        self.paper()
        tp.save_profile(self.conn, dict(id=self.pid, sources=[], journals=[]))
        self.assertEqual(self.score(limit=100)["attempted"], 2)
        self.assertEqual(self.score(limit=1)["attempted"], 1)
        self.assertEqual(self.score()["attempted"], 1)
        self.assertEqual(self.score()["attempted"], 0)

    def test_journal_source_overrides_rss_fallback(self):
        aid = self.paper()
        with self.conn:
            self.conn.execute("INSERT INTO journals (id,name,rss,source_type) VALUES (500,'Test','test:demo','arxiv')")
            self.conn.execute("INSERT INTO article_sources(article_id,source_key) VALUES(?,?)",
                              (aid, "journal:500"))
        for kind, expected in [("rss", 0), ("arxiv", 1)]:
            p = tp.save_profile(self.conn, dict(id=self.pid, sources=[kind]))
            self.assertEqual(p["total"], expected)

    def test_reports_and_decisions(self):
        recent, older = self.paper(), self.paper(days=3)
        self.score()
        self.paper(days=8)
        self.score()
        daily = tp.make_report(self.conn, self.pid, "daily")
        self.assertEqual([a["id"] for a in daily["items"]], [recent])
        self.assertEqual(tp.make_report(self.conn, self.pid)["id"], daily["id"])
        self.assertEqual(len(tp.make_report(self.conn, self.pid, "weekly")["items"]), 2)
        with self.conn:
            self.conn.execute("INSERT INTO candidate_decisions VALUES(?,?,?)", (self.pid, older, "ignored"))
            self.conn.execute("INSERT INTO candidate_decisions VALUES(?,?,?)", (self.pid, self.paper(), "archived"))
        self.assertEqual(self.score()["scored"], 0)
        self.assertEqual(len(tp.make_report(self.conn, self.pid, "weekly")["items"]), 1)
        tp.save_profile(self.conn, dict(id=self.pid, topics=["new"]))
        self.assertEqual(tp.make_report(self.conn, self.pid)["items"], [])
        self.assertEqual(len(tp.reports(self.conn, self.pid)), 3)
        self.assertEqual(tp.reports(self.conn, self.pid)[-1], daily)

    def test_error_not_a_score_and_rescore_retains_success(self):
        aid = self.paper()
        fn = self.analyzer.return_value.filter_relevance
        fn.side_effect = LLMError("fake-private")
        stats = self.score()
        self.assertNotIn("fake-private", str(stats))
        self.assertEqual((stats["failed"], stats["pending"]), (1, 1))
        fn.side_effect = None
        self.assertEqual(self.score()["scored"], 1)
        with self.conn:
            self.conn.execute("UPDATE articles SET abstract='full' WHERE id=?", (aid,))
        fn.side_effect = LLMError("private")
        self.assertEqual(self.score()["failed"], 1)
        self.assertEqual(tp.get_profile(self.conn, self.pid)["relevant"], 1)
        fn.side_effect = None
        fn.return_value = self.result(8, basis="abstract")
        self.assertEqual(self.score()["scored"], 1)
        self.assertEqual(self.score()["attempted"], 0)

    def test_invalid_input(self):
        for change in [dict(sources=["unknown"]), dict(topics=[]), dict(threshold=11),
                       dict(name=" "), dict(enabled="false"), dict(journals="text")]:
            with self.assertRaises(ValueError):
                tp.save_profile(self.conn, dict(id=self.pid, **change))
        with self.assertRaises(ValueError):
            tp.score_join("1 OR 1")
        self.assertFalse(self.p["enabled"])
