"""Candidate reading uses a temporary in-memory database and mocked models only."""
import json
import sqlite3
import unittest
from unittest.mock import patch

from core import candidate_read as cr, read_ai, track_profiles as profiles
from core.db import Database


class CandidateReadTests(unittest.TestCase):
    def setUp(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        self.conn = db._memory_conn
        self.conn.row_factory = sqlite3.Row
        profiles.init_schema(self.conn)
        cr.init_schema(self.conn)
        cr.init_schema(self.conn)
        self.pid = profiles.save_profile(self.conn, dict(
            name="吸附", topics=["gas adsorption"], sources=["rss"]))["id"]
        self.config = {"llm": {"provider": "custom", "custom": {"model": "my-model"}},
                       "research_topics": ["global topic"]}
        with self.conn:
            self.conn.execute("""INSERT INTO articles
                (id,title,abstract,discovered_via,note,in_library) VALUES
                (1,'Overview','Evidence','rss','private',0),
                (2,'No data',NULL,'rss','private',0),
                (3,'Outside','Other paper','openalex_query','private',0),
                (4,'Manual','Other paper','manual','private',1)""")
        mock = patch("core.explore_ai._complete")
        self.complete = mock.start()
        self.addCleanup(mock.stop)
        self.complete.return_value = json.dumps(dict.fromkeys(read_ai._FIELDS, "研究内容"))

    def read(self, aid=1, pid=None):
        return cr.read_card(self.conn, self.config, self.pid if pid is None else pid, aid)

    def test_isolated_and_cached(self):
        card = self.read()
        self.assertEqual(card["model"], "my-model")
        self.assertEqual(self.complete.call_args.args[2], {
            "title": "Overview", "abstract": "Evidence", "topic_request": "gas adsorption", "focus": ""})
        self.assertEqual(self.read(), card)
        self.complete.assert_called_once()
        page = [dict(id=1, title="Overview", abstract="Evidence"), dict(id=2)]
        cr.attach_cards(self.conn, self.pid, page)
        self.assertEqual(page[0]["reading"], card)
        self.assertNotIn("reading", page[1])
        cr.attach_cards(self.conn, 0, page, self.config)
        self.assertNotIn("reading", page[0])
        self.read(pid=0)
        self.assertEqual(self.complete.call_args.args[2]["topic_request"], "global topic")
        self.config["research_topics"] = ["changed"]
        self.read(pid=0)
        self.assertEqual(self.complete.call_count, 3)
        self.assertEqual(self.conn.execute("SELECT in_library FROM articles WHERE id=1").fetchone()[0], 0)

    def test_invalidate(self):
        self.read()
        profiles.save_profile(self.conn, dict(id=self.pid, topics=["changed topic"]))
        self.read()
        with self.conn:
            self.conn.execute("UPDATE articles SET abstract='Updated' WHERE id=1")
        self.read()
        self.assertEqual(self.complete.call_count, 3)
        self.assertEqual(self.complete.call_args.args[2]["abstract"], "Updated")

    def test_reject_invalid_or_out_of_scope(self):
        for aid in [True, "1", -1, 2, 3, 4, 9]:
            with self.assertRaises(ValueError):
                self.read(aid)
        self.complete.assert_not_called()

    def test_error_and_mid_request_edit_do_not_cache(self):
        self.complete.side_effect = RuntimeError("model error")
        with self.assertRaises(RuntimeError):
            self.read()

        def edit(*args, **kwargs):
            profiles.save_profile(self.conn, dict(id=self.pid, topics=["changed"]))
            return self.complete.return_value

        self.complete.side_effect = edit
        with self.assertRaisesRegex(ValueError, "更新"):
            self.read()
        self.assertEqual(self.conn.execute("SELECT count(*) FROM candidate_read_cards").fetchone()[0], 0)
