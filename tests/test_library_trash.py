import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.db import Database
from web_server import _library_move, _list_articles, _batch_delete_articles, _cleanup_low_relevance


class LibraryTrashTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "library.db"
        db = Database(str(path))
        self.addCleanup(db.close)

        def connect():
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
            return conn

        self.ctx = SimpleNamespace(db=db, db_path=path, connect_db=connect)
        conn = connect()
        with conn:
            conn.executemany("INSERT INTO articles (title, relevance, note, starred) VALUES (?,?,?,?)",
                             [("a", 1, "keep", 1), ("b", 2, "", 0), ("c", None, "", 0)])
        conn.close()

    def test_move_and_restore(self):
        ctx = self.ctx
        for ids in ([], [True], ["3"], [1] * 501):
            self.assertEqual(_library_move(ctx, dict(ids=ids, action="trash"))[1], 400)
        _library_move(ctx, dict(ids=[1, 2], action="trash"))
        self.assertEqual(_list_articles(ctx, {})["total"], 1)
        self.assertEqual(_list_articles(ctx, {"starred": ["true"]})["total"], 0)
        self.assertEqual(_list_articles(ctx, {"trash": ["true"]})["total"], 2)
        _library_move(ctx, dict(ids=[1], action="restore"))
        self.assertEqual(_batch_delete_articles(ctx, dict(ids=[1, 2], confirm=True))[1], 409)
        self.assertEqual(_list_articles(ctx, {})["trash_count"], 1)
        self.assertEqual(_batch_delete_articles(ctx, dict(ids=[2], confirm=True))[0]["deleted"], 1)
        conn = ctx.connect_db()
        self.assertEqual(tuple(conn.execute("SELECT note, starred FROM articles WHERE id=1").fetchone()), ("keep", 1))
        conn.close()

    def test_low_scores(self):
        ctx = self.ctx
        data = dict(min_score=5, preview=False, trash=True)
        self.assertEqual(_cleanup_low_relevance(ctx, data)[0]["deleted"], 1)
        self.assertEqual(_cleanup_low_relevance(ctx, data)[0]["deleted"], 0)
        self.assertEqual(_list_articles(ctx, {"trash": ["true"]})["items"][0]["title"], "b")
