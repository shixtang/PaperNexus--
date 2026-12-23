import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from core.db import Database
from core.tracking_dashboard import DashboardQueryError, tracking_dashboard


class TrackingDashboardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db_path = Path(tmp.name) / "articles.db"
        self.db = Database(str(db_path))
        self.addCleanup(self.db.close)
        db_path.with_name("cas2025.csv").write_text(
            "name,issn,if,quartile,cas,top\nExample,2345-6789,8.0,Q1,2,1\n", encoding="utf8")
        db_path.with_name("scu-ranks.json").write_text(json.dumps({
            "version": "v1", "records": [{"name": "Example", "abbrs": [], "issns": [],
                                          "scu": {"grade": "A-", "field": "材料", "page": 1}}]
        }), encoding="utf8")

        def connect():
            c = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
            c.row_factory = sqlite3.Row
            return c

        self.ctx = SimpleNamespace(connect_db=connect, db_path=db_path,
                                   config={"relevance_threshold": 6})

    def add(self, name, day, *, via="rss", score=7, status="ok", topic="材料",
            journal="Example", starred=0, basis="abstract", model="test"):
        with self.db.get_connection() as conn:
            # The real database timestamps are UTC. Use a local wall-clock date here.
            conn.execute("""INSERT INTO articles
                (title, created_at, discovered_via, relevance, score_status, topic, journal,
                 starred, score_basis, score_model, note, fulltext_text, url)
                VALUES (?, datetime(?, 'utc'), ?, ?, ?, ?, ?, ?, ?, ?, 'private', 'large', ?)""",
                (name, day + " 00:05", via, score, status, topic, journal, starred, basis, model,
                 "file:///test/" + name))

    def get(self, **kwargs):
        return tracking_dashboard(self.ctx, {k: [str(v)] for k, v in kwargs.items()},
                                  today=date(2026, 12, 23))

    def test_empty_and_manual_library(self):
        self.add("Exploration save", "2026-12-23", via="manual", score=9)
        self.add("Manual basis", "2026-12-23", basis="manual")
        self.add("Manual model", "2026-12-23", model="manual")
        result = self.get(period="all")
        self.assertEqual(result["available_total"], 0)
        self.assertIsNone(result["latest_date"])
        self.assertEqual(result["items"], [])
        self.assertEqual(len(result["trend"]), 30)
        self.assertEqual(result["trend"][-1], {"date": "2026-12-23", "count": 0})

    def test_week_boundaries_and_status(self):
        self.add("Sunday", "2026-12-20", score=9)
        self.add("Monday", "2026-12-21", score=8, starred=1)
        self.add("At threshold", "2026-12-22", score=6)
        self.add("Failed", "2026-12-23", score=10, status="failed")
        self.add("Queued", "2026-12-23", score=None, status="")
        result = self.get()
        self.assertEqual(result["counts"], dict(total=4, relevant=2, high=1, starred=1, pending=2, saved=4, ignored=0))
        self.assertEqual(result["available_total"], 5)
        self.assertEqual(self.get(period="today")["total"], 2)
        self.assertEqual(self.get(period="week", scope="high")["items"][0]["title"], "Monday")
        self.assertEqual(self.get(scope="starred")["total"], 1)
        self.assertEqual(self.get(scope="relevant")["total"], 2)
        self.assertTrue(all(p["relevance"] is None for p in self.get(scope="pending")["items"]))

    def test_facets_are_not_page_counts(self):
        self.add("Other", "2026-12-23", topic="", journal="Unknown")
        for i in range(12):
            self.add(str(i), "2026-12-23", score=8)
        page = self.get(limit=2, offset=1, rank="川大 A-", topic="材料", scope="high")
        self.assertEqual(page["counts"]["total"], 13)
        self.assertEqual(page["total"], 12)
        self.assertEqual([r["title"] for r in page["items"]], ["10", "9"])
        self.assertEqual(page["topics"][0], {"name": "材料", "count": 12})
        self.assertIn({"name": "中科院 2区", "count": 12}, page["ranks"])
        self.assertEqual(self.get(rank="TOP")["total"], 12)
        self.assertEqual(self.get(rank="JCR Q1")["total"], 12)
        self.assertEqual(self.get(rank="分区未匹配", topic="未分类")["total"], 1)
        self.assertEqual(self.get(offset=20)["items"], [])
        item = page["items"][0]
        self.assertEqual((item["cas_zone"], item["scu_grade"], item["url"]), (2, "A-", ""))
        self.assertNotIn("note", item)
        self.assertNotIn("fulltext_text", item)

    def test_historical_range_and_local_day(self):
        self.add("Earlier", "2026-08-18")
        self.add("First day", "2026-08-19")
        self.add("Last day", "2026-09-17")
        self.add("Manual", "2026-12-21", via="manual")
        self.assertEqual(self.get(period="today")["total"], 0)
        self.assertEqual(self.get(period="month")["total"], 0)
        recent = self.get(period="recent")
        self.assertEqual(recent["total"], 2)
        self.assertEqual(recent["trend"][0], {"date": "2026-08-19", "count": 1})
        self.assertEqual(recent["trend"][-1], {"date": "2026-09-17", "count": 1})
        self.assertEqual(self.get(period="all")["total"], 3)
        self.assertEqual(self.get(period="all")["trend"], recent["trend"])
        day = self.get(period="day", date="2026-09-17")
        self.assertEqual(day["total"], 1)
        self.assertEqual(day["trend"][-1], {"date": "2026-09-17", "count": 1})

    def test_bad_parameters(self):
        for args in [dict(period="wrong"), dict(scope="missing"), dict(period="day"),
                     dict(period="day", date="2026-02-30"), dict(limit="bad")]:
            with self.subTest(args=args), self.assertRaises(DashboardQueryError):
                self.get(**args)
        self.assertEqual(self.get(limit=1000)["limit"], 100)
        self.assertEqual(self.get(offset=-1)["offset"], 0)

    def test_http_handles_protected_dashboard_and_watched_seeds(self):
        from contextlib import closing
        from http.client import HTTPConnection
        from threading import Thread
        from web_server import Handler, ThreadingHTTPServer

        self.add("Seed", "2026-12-22")
        self.assertTrue(self.db.set_watch_seed(1, True))
        self.ctx.db = self.db
        self.ctx.config["web"] = {"protect_read": True, "readonly": True}
        self.ctx.api_token = "local-test"
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.context = self.ctx
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)

        def request(url, auth=True):
            with closing(HTTPConnection(*server.server_address, timeout=3)) as client:
                headers = {"X-API-Token": self.ctx.api_token} if auth else {}
                client.request("GET", url, headers=headers)
                response = client.getresponse()
                return response.status, json.loads(response.read())

        for path in ["/api/tracking-dashboard?period=all", "/api/watch/seeds"]:
            self.assertEqual(request(path, auth=False)[0], 401)
            status, result = request(path)
            self.assertEqual(status, 200)
            self.assertEqual(result["items"][0]["title"], "Seed")
        self.assertEqual(request("/api/tracking-dashboard?period=invalid")[0], 400)
