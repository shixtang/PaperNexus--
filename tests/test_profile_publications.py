"""Publication-window behavior for tracking profiles with disposable DB and fake model."""
import sqlite3
import unittest
from datetime import date
from unittest.mock import patch

from core import track_profiles as tp
from core.db import Database


class ProfilePublications(unittest.TestCase):
    def setUp(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        self.conn = db._memory_conn
        self.conn.row_factory = sqlite3.Row
        tp.init_schema(self.conn)
        tp.init_schema(self.conn)
        self.run_date = date(2026, 6, 20)
        self.config = {"_run_date": self.run_date,
                       "processing": {"max_score_articles_per_run": 2}}
        self.pid = tp.save_profile(self.conn, dict(name="吸附", topics=["adsorption"]))["id"]

    def paper(self, pub_date, state="eligible", abstract=None, title="title"):
        with self.conn:
            return self.conn.execute("""INSERT INTO articles
                  (title, abstract, journal, discovered_via, processing_status,
                   pub_date, created_at, relevance, in_library)
                  VALUES(?, ?, 'Science', 'rss', ?, ?, '2026-06-20 08:00:00', 7, 0)""",
                  (title, abstract, state, pub_date)).lastrowid

    def score_row(self, article_id, score=None, basis="title"):
        with self.conn:
            self.conn.execute("""INSERT INTO track_profile_scores
                (profile_id, revision, article_id, score, reason, basis, model, prompt_version)
                VALUES(?, 1, ?, ?, '示例', ?, 'test', 'v2')""",
                (self.pid, article_id, score, basis))

    def test_default_validation_update_and_schema(self):
        self.assertEqual(tp.get_profile(self.conn, self.pid)["publication_days"], 0)
        p = tp.save_profile(self.conn, dict(id=self.pid, publication_days=7))
        self.assertEqual(p["publication_days"], 7)
        self.assertEqual(tp.get_profile(self.conn, self.pid)["publication_days"], 7)
        self.assertEqual(tp.list_profiles(self.conn)[0]["publication_days"], 7)
        p = tp.save_profile(self.conn, dict(id=self.pid, name="新名称"))
        self.assertEqual(p["publication_days"], 7)
        p = tp.save_profile(self.conn, dict(id=self.pid, publication_days=30))
        self.assertEqual(p["publication_days"], 30)
        for bad in (1, -1, True, "7", 5, 3.0):
            with self.assertRaises(ValueError):
                tp.save_profile(self.conn, dict(id=self.pid, publication_days=bad))
        self.assertEqual(tp.get_profile(self.conn, self.pid)["publication_days"], 30)
        with self.conn:
            old_id = self.conn.execute("""INSERT INTO track_profiles
                (name,topics,threshold,sources,journals,enabled,revision)
                VALUES('旧','["x"]',5,'[]','[]',0,0)""").lastrowid
        self.assertEqual(tp.get_profile(self.conn, old_id)["publication_days"], 0)
        cols = [r[1] for r in self.conn.execute("PRAGMA table_info(track_profiles)")]
        self.assertNotIn("publication_days", cols)
        rows = self.conn.execute("SELECT profile_id, days FROM track_profile_windows").fetchall()
        self.assertEqual({r["profile_id"]: r["days"] for r in rows}, {self.pid: 30})
        tp.init_schema(self.conn)
        self.assertEqual(tp.get_profile(self.conn, self.pid)["publication_days"], 30)

    def test_pending_and_abstract_counts_respect_window(self):
        tp.save_profile(self.conn, dict(id=self.pid, publication_days=3))
        inside = [self.paper("2026-06-18"), self.paper("2026-06-19"),
                  self.paper("2026-06-20")]
        self.paper("2026-06-17")
        self.paper("2026-06-21")
        self.paper(None)
        self.paper("2026-06")
        self.paper("not-a-date")
        self.paper("2026-06-18", state="outside_window")
        scored = self.paper("2026-06-19", abstract="摘要")
        self.score_row(scored, 9)
        old_scored = self.paper("2026-06-10", abstract="摘要")
        self.score_row(old_scored, 8)
        p = tp.get_profile(self.conn, self.pid, self.config)
        self.assertEqual(p["pending"], 3)
        self.assertEqual(p["has_new_abstract"], 1)
        self.assertEqual((p["total"], p["scored"], p["relevant"]), (11, 2, 2))
        # Candidate list and reports are not narrowed by publication_days.
        sql, params = tp.candidate_filter(self.conn, self.pid)
        total = self.conn.execute(f"SELECT count(*) FROM articles a WHERE {sql}", params).fetchone()[0]
        self.assertEqual(total, 11)
        daily = tp.make_report(self.conn, self.pid, "daily", day=self.run_date.isoformat())
        self.assertEqual([x["id"] for x in daily["items"]], [scored, old_scored])

    def test_queue_scoring_uses_window_and_keeps_budget_and_states(self):
        tp.save_profile(self.conn, dict(id=self.pid, publication_days=3))
        recent = [self.paper("2026-06-18"), self.paper("2026-06-19"), self.paper("2026-06-20")]
        old = self.paper("2026-06-17")
        future = self.paper("2026-06-21")
        missing = self.paper(None)
        with patch.object(tp, "LLMAnalyzer") as mock:
            mock.return_value.filter_relevance.return_value = dict(
                score=9, model="test", reason="示例", basis="title", prompt_version="v2")
            stats = tp.score_profile(self.conn, self.config, self.pid, limit=2)
            self.assertEqual((stats["attempted"], stats["scored"], stats["pending"]), (2, 2, 1))
            self.assertEqual(mock.return_value.filter_relevance.call_count, 2)
            stats = tp.score_profile(self.conn, self.config, self.pid)
            self.assertEqual((stats["attempted"], stats["scored"], stats["pending"]), (1, 1, 0))
            self.assertEqual(mock.return_value.filter_relevance.call_count, 3)
        scored = [r[0] for r in self.conn.execute(
            "SELECT article_id FROM track_profile_scores WHERE profile_id=?", (self.pid,))]
        self.assertEqual(sorted(scored), sorted(recent))
        for aid in [old, future, missing]:
            row = self.conn.execute("SELECT processing_status FROM articles WHERE id=?", (aid,)).fetchone()
            self.assertEqual(row[0], "eligible")
        p = tp.get_profile(self.conn, self.pid, self.config)
        self.assertEqual((p["total"], p["pending"], p["scored"]), (6, 0, 3))


if __name__ == "__main__":
    unittest.main()
