"""Membership and migration regressions using an isolated SQLite library."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.db import Database
from core.explorer import Explorer
from core.library_membership import promote


class MembershipTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "library.db"
        self.db = Database(str(self.path))
        self.addCleanup(self.db.close)
        self.conn = self.db.get_connection()

    def test_migration_preserves_user_records_and_is_one_shot(self):
        c = self.conn
        with c:
            c.execute("ALTER TABLE articles DROP COLUMN in_library")
            c.executemany("INSERT INTO articles(id,discovered_via) VALUES(?,?)",
                          enumerate(["rss", "openalex_query", "manual", "explore", None, "unknown"] + ["rss"] * 13, 1))
            for i, field in enumerate(["starred", "note", "tags", "read_status", "relevance_feedback",
                                       "zotero_key", "library_removed_at"], 7):
                c.execute(f"UPDATE articles SET {field}=1 WHERE id=?", (i,))
            c.execute("INSERT INTO topics(id,name) VALUES(1,'demo')")
            c.execute("INSERT INTO topic_papers(topic_id,article_id) VALUES(1,14)")
            c.execute("INSERT INTO chat_messages(article_id,role,content) VALUES(15,'user','x')")
            c.execute("INSERT INTO highlights(article_id,text) VALUES(16,'x')")
            c.execute("INSERT INTO watched_seeds(article_id) VALUES(17)")
            c.execute("UPDATE articles SET score_model='manual' WHERE id=18")
            c.execute("INSERT INTO compare_results(article_ids,content) VALUES('[19]', 'test')")
        self.db.close()
        db = Database(str(self.path))
        conn = db.get_connection()
        self.assertEqual(conn.execute("SELECT id FROM articles WHERE in_library=0 ORDER BY id").fetchall(),
                         [(1,), (2,)])
        with conn:
            self.assertEqual(promote(conn, [1, 1, 13]), 2)
            self.assertEqual(promote(conn, [1, 13]), 0)
        db.close()
        db = Database(str(self.path))
        self.addCleanup(db.close)
        self.assertEqual(db.get_connection().execute("SELECT id FROM articles WHERE in_library=0").fetchall(), [(2,)])
        self.assertTrue(list(self.path.parent.glob("library.backup-*.db")))

    def test_unknown_legacy_origin_is_not_assumed_automatic(self):
        with self.conn:
            self.conn.execute("ALTER TABLE articles DROP COLUMN in_library")
            self.conn.execute("ALTER TABLE articles DROP COLUMN discovered_via")
            self.conn.execute("INSERT INTO articles(title) VALUES ('unknown')")
        self.db.close()
        with Database(str(self.path)) as db:
            self.assertEqual(db.get_connection().execute("SELECT in_library FROM articles").fetchone()[0], 1)

    def test_queue_and_low_score_cleanup(self):
        ids = self.db.save_articles_batch([dict(title=f"Candidate {i}", processing_status="eligible", relevance=1)
                                          for i in range(4)])
        with self.conn:
            self.conn.executemany("INSERT INTO candidate_decisions VALUES(?,?,?)",
                                  [(0, ids[0], "ignored"), (0, ids[1], "archived"), (2, ids[2], "ignored")])
        self.assertEqual(self.db.get_processing_queue()["score_queue_total"], 2)
        with self.conn:
            self.conn.execute("UPDATE articles SET score_status='ok',score_basis='abstract'")
        self.assertEqual(self.db.get_analysis_queue()["analysis_queue_total"], 2)
        self.assertEqual(self.db.count_low_relevance(5), 0)
        with self.conn:
            self.assertEqual(promote(self.conn, [ids[2]]), 1)
        self.assertEqual(self.db.count_low_relevance(5), 1)

    def test_exploration_promotes_and_restores_without_duplicate(self):
        paper = dict(title="Candidate", doi="10.1234/mock", score=8, key="10.1234/mock", year=2025)
        aid, = self.db.save_articles_batch([paper])
        ctx = SimpleNamespace(db_path=self.path, db=self.db, config={})
        explorer = Explorer(ctx)
        with self.conn:
            self.conn.execute("INSERT INTO explorations(id, name, params, version) VALUES(1,'test',?,1)",
                              (json.dumps(dict(query="study", mode="keyword", focus="")),))
            self.conn.execute("INSERT INTO explore_versions VALUES(1,1,'2025-01-01',1,1,'{}')")
            self.conn.execute("INSERT INTO explore_hits(eid,version,key,rank,paper) VALUES(1,1,?,1,?)",
                              (paper["key"], json.dumps(paper)))
        selected = dict(id=1, version=1, keys=[paper["key"]])
        self.assertFalse(explorer.read(1)["papers"][0]["saved"])
        self.assertIsNone(explorer.read(1)["papers"][0]["article_id"])
        self.assertEqual(explorer.read()["items"][0]["saved_count"], 0)
        self.assertIn("新增入库 1", explorer.post(dict(action="save", **selected))["message"])
        self.assertIn("已有 1", explorer.post(dict(action="save", **selected))["message"])
        self.assertEqual(explorer.read(1)["papers"][0]["article_id"], aid)
        with self.conn:
            self.conn.execute("UPDATE articles SET library_removed_at='2025-01-02'")
        self.assertFalse(explorer.read(1)["papers"][0]["saved"])
        with patch("integrations.explore_zotero.push_detailed",
                   return_value=dict(report="mock", sync={}, target={})) as push:
            explorer.post(dict(action="zotero", **selected))
            self.assertEqual(push.call_args.args[2][0]["article_id"], aid)
        self.assertEqual(self.conn.execute("SELECT id,in_library,library_removed_at FROM articles").fetchall(),
                         [(aid, 1, None)])
