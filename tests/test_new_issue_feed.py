import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from core.db import Database
from core.tracking_dashboard import DashboardQueryError, tracking_dashboard


class NewIssueFeedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db_path = Path(tmp.name) / "articles.db"
        self.db = Database(str(db_path))
        self.addCleanup(self.db.close)
        db_path.with_name("cas2025.csv").write_text(
            "name,issn,if,quartile,cas,top\nExample,2345-6789,8.0,Q1,2,1\n"
            "Zone3Q2,3456-7890,4.0,Q2,3,0\n", encoding="utf8")
        db_path.with_name("scu-ranks.json").write_text(json.dumps({
            "version": "v1", "records": [
                {"name": "Example", "abbrs": [], "issns": [],
                 "scu": {"grade": "A-", "field": "材料", "page": 1}},
                {"name": "Zone3Q2", "abbrs": [], "issns": [],
                 "scu": {"grade": "C", "field": "化学", "page": 2}},
            ]
        }), encoding="utf8")

        def connect():
            c = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
            c.row_factory = sqlite3.Row
            return c

        self.ctx = SimpleNamespace(connect_db=connect, db_path=db_path,
                                   config={"relevance_threshold": 6, "journals": []})

    def add(self, title, created, *, pub_date="", journal="Example", doi="", url="",
            score=7, status="ok", via="rss", basis="abstract", model="test",
            authors="", abstract="", title_zh="", in_library=1, zotero_key=""):
        with self.db.get_connection() as conn:
            cur = conn.execute(
                """INSERT INTO articles
                (title, title_zh, created_at, discovered_via, relevance, score_status, topic, journal,
                 starred, score_basis, score_model, note, fulltext_text, url, doi, pub_date,
                 authors, abstract, in_library, zotero_key)
                VALUES (?, ?, datetime(?, 'utc'), ?, ?, ?, '材料', ?, 0, ?, ?, 'private', 'large',
                        ?, ?, ?, ?, ?, ?, ?)""",
                (title, title_zh, created + " 00:05", via, score, status, journal, basis, model,
                 url, doi or None, pub_date, authors, abstract, in_library, zotero_key or None))
            return cur.lastrowid

    def ignore(self, article_id):
        with self.db.get_connection() as conn:
            conn.execute(
                "INSERT INTO candidate_decisions (profile_id, article_id, state) VALUES (0, ?, 'ignored')",
                (article_id,))

    def get(self, **kwargs):
        return tracking_dashboard(self.ctx, {k: [str(v)] for k, v in kwargs.items()},
                                  today=date(2026, 12, 23))

    def test_published_basis_filters_trend_and_all_management(self):
        self.add("Collected today only", "2026-12-23", pub_date="2026-11-01")
        self.add("Today published", "2026-12-21", pub_date="2026-12-23")
        self.add("Seven day edge", "2026-12-23", pub_date="2026-12-17")
        self.add("Outside last7", "2026-12-23", pub_date="2026-12-16")
        self.add("Missing", "2026-12-22", pub_date="")
        self.add("Invalid", "2026-12-22", pub_date="2026-02-30")
        self.add("Future", "2026-12-22", pub_date="2027-01-01")

        default = self.get(period="last7")
        self.assertEqual(default["total"], 7)
        published = self.get(period="last7", basis="published")
        self.assertEqual(published["total"], 2)
        self.assertEqual({r["title"] for r in published["items"]},
                         {"Today published", "Seven day edge"})
        self.assertEqual(published["counts"]["total"], 2)
        self.assertEqual(published["latest_date"], "2026-12-23")
        self.assertEqual(published["trend"][-1], {"date": "2026-12-23", "count": 1})
        self.assertEqual(published["trend"][-7], {"date": "2026-12-17", "count": 1})
        self.assertEqual(self.get(period="month", basis="published")["total"], 3)
        self.assertEqual(self.get(period="all", basis="published")["total"], 7)
        self.assertEqual(self.get(period="all", basis="published")["available_total"], 7)
        with self.assertRaises(DashboardQueryError):
            self.get(basis="wrong")

    def test_publishers_filter_counts_pagination_and_items(self):
        with self.db.get_connection() as conn:
            conn.execute("INSERT INTO journals (name, rss, publisher, source_type) VALUES (?, ?, ?, ?)",
                         ("SubOnly", "https://sub.test/rss", "Wiley", "rss"))
            conn.execute("INSERT INTO journals (name, rss, publisher, source_type) VALUES (?, ?, ?, ?)",
                         ("OpenSub", "https://open.test/rss", "OpenAlex", "openalex"))
            conn.execute("INSERT INTO journals (name, rss, publisher, source_type) VALUES (?, ?, ?, ?)",
                         ("DefSub", "https://def.test/rss", "DEFAULT", "rss"))
        self.add("ACS", "2026-12-21", pub_date="2026-12-20", doi="10.1021/acs",
                 url="https://example.test/a")
        self.add("RSC", "2026-12-22", pub_date="2026-12-22", doi="",
                 url="https://pubs.rsc.org/x")
        self.add("Sub", "2026-12-23", pub_date="2026-12-18", journal="SubOnly", url="file:///x")
        self.add("Preprint", "2026-12-23", pub_date="2026-12-19", doi="10.48550/arXiv.1")
        self.add("Index", "2026-12-23", pub_date="2026-12-17", journal="OpenSub")
        self.add("Default", "2026-12-23", pub_date="2026-12-17", journal="DefSub")
        ignored_id = self.add("Ignored", "2026-12-23", pub_date="2026-12-23",
                              doi="10.1021/ignored")
        self.ignore(ignored_id)

        result = self.get(period="last7", basis="published")
        self.assertEqual(result["total"], 6)
        publishers = {p["name"]: p["count"] for p in result["publishers"]}
        self.assertEqual(publishers, {"ACS": 1, "RSC": 1, "Wiley": 1, "预印本": 1, "未识别": 2})
        filtered = self.get(period="last7", basis="published", publisher="ACS")
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["counts"]["total"], 1)
        self.assertEqual([i["title"] for i in filtered["items"]], ["ACS"])
        self.assertEqual({p["name"] for p in filtered["publishers"]}, set(publishers))
        self.assertEqual(filtered["items"][0]["publisher"], "ACS")
        self.assertEqual(filtered["items"][0]["collected_date"], "2026-12-21")
        self.assertNotIn("note", filtered["items"][0])
        self.assertNotIn("fulltext_text", filtered["items"][0])

        paged = self.get(period="last7", basis="published", limit=1, offset=1)
        self.assertEqual(len(paged["items"]), 1)
        self.assertEqual(paged["total"], 6)

        ignored = self.get(period="last7", basis="published", scope="ignored")
        self.assertEqual(ignored["total"], 1)
        self.assertEqual({p["name"]: p["count"] for p in ignored["publishers"]}, {"ACS": 1})

    def test_sort_newest_uses_publication_date_then_score(self):
        self.add("Old high", "2026-12-23", pub_date="2026-12-18", score=9)
        self.add("New low", "2026-12-20", pub_date="2026-12-22", score=7)
        self.add("New high", "2026-12-21", pub_date="2026-12-22", score=8)
        self.add("Undated", "2026-12-23", pub_date="", score=10)
        result = self.get(period="all", basis="published", sort="newest")
        self.assertEqual([i["title"] for i in result["items"]],
                         ["New high", "New low", "Old high", "Undated"])
        default = self.get(period="all", basis="published")
        self.assertEqual(default["items"][0]["title"], "Undated")

    def test_combined_filters_search_full_count_and_pagination(self):
        self.add("Alpha One", "2026-12-23", doi="10.1000/alpha", authors="Zhang Wei",
                 title_zh="阿尔法一", abstract="Catalyst alpha", score=9)
        self.add("Beta Two", "2026-12-23", doi="10.1000/beta", authors="Li",
                 abstract="Beta abstract", score=7)
        self.add("Gamma", "2026-12-23", doi="10.1000/gamma", authors="Alpha Author",
                 abstract="Gamma abstract alpha", journal="Zone3Q2", score=8)
        for i in range(1, 4):
            self.add(f"Combo {i}", "2026-12-23", doi=f"10.1000/combo{i}",
                     abstract="combo abstract", score=6 + i)
        self.assertEqual({r["title"] for r in self.get(period="all", q="alpha")["items"]},
                         {"Alpha One", "Gamma"})
        self.assertEqual(self.get(period="all", q="阿尔法")["total"], 1)
        self.assertEqual(self.get(period="all", q="10.1000/alpha")["total"], 1)
        self.assertEqual(self.get(period="all", q="CATALYST")["total"], 1)
        self.assertEqual(self.get(period="all", q="alpha author")["total"], 1)
        self.assertEqual(self.get(period="all", q="alpha", journal="Example")["total"], 1)
        self.assertEqual(self.get(period="all", q="combo")["total"], 3)
        first = self.get(period="all", q="combo", limit=2, offset=0)
        second = self.get(period="all", q="combo", limit=2, offset=2)
        self.assertEqual((first["total"], len(first["items"])), (3, 2))
        self.assertEqual((second["total"], len(second["items"])), (3, 1))
        self.assertEqual({r["title"] for r in first["items"] + second["items"]},
                         {"Combo 1", "Combo 2", "Combo 3"})
        journals = {j["name"]: j["count"] for j in self.get(period="all")["journals"]}
        self.assertEqual(journals, {"Example": 5, "Zone3Q2": 1})

    def test_abstract_filter_matches_candidate_read_cache(self):
        from core import explore_abstracts
        with self.db.get_connection() as conn:
            conn.execute(
                """INSERT INTO explore_abstracts(key,original,source,url,fetched,errors)
                   VALUES(?,?,?,?,?,?)""",
                ("10.1000/cached", "Cached abstract text", "crossref", "", "", "[]"))
            conn.execute(
                """INSERT INTO explore_abstract_translations
                   (key,digest,translated,model,created) VALUES(?,?,?,?,?)""",
                ("10.1000/trans", explore_abstracts.digest("Original text"), "中文译文", "m", ""))
            conn.execute(
                """INSERT INTO explore_abstract_translations
                   (key,digest,translated,model,created) VALUES(?,?,?,?,?)""",
                ("10.1000/cached", "stale-digest", "过期译文", "m", ""))
        self.add("Translated", "2026-12-23", doi="10.1000/trans", abstract="Original text")
        self.add("Cached", "2026-12-23", doi="10.1000/cached", abstract="")
        self.add("Missing", "2026-12-23", doi="10.1000/missing", abstract="")
        self.add("Plain", "2026-12-23", doi="10.1000/plain", abstract="Plain abstract")
        self.assertEqual({r["title"] for r in self.get(period="all", abstract="available")["items"]},
                         {"Translated", "Cached", "Plain"})
        self.assertEqual([r["title"] for r in self.get(period="all", abstract="missing")["items"]],
                         ["Missing"])
        self.assertEqual([r["title"] for r in self.get(period="all", abstract="translated")["items"]],
                         ["Translated"])
        self.assertEqual({r["title"] for r in self.get(period="all", abstract="pending")["items"]},
                         {"Cached", "Plain"})
        self.assertEqual([r["title"] for r in self.get(period="all", q="cached abstract")["items"]],
                         ["Cached"])

    def test_rank_scu_score_library_and_impact_sort(self):
        self.add("Example High", "2026-12-23", doi="10.1000/e1", score=9,
                 in_library=1, zotero_key="Z1")
        self.add("Example Low", "2026-12-23", doi="10.1000/e2", score=5, in_library=0)
        self.add("Zone Paper", "2026-12-23", journal="Zone3Q2", doi="10.1000/z1",
                 score=8, in_library=0)
        self.add("No Rank", "2026-12-23", journal="NoRank", doi="10.1000/n1",
                 score=9, in_library=1)
        self.add("Unscored", "2026-12-23", doi="10.1000/u1", score=None, status="",
                 in_library=0)
        self.assertEqual(self.get(period="all", rank="top")["total"], 3)
        self.assertEqual(self.get(period="all", rank="2")["total"], 3)
        self.assertEqual(self.get(period="all", rank="3")["total"], 1)
        self.assertEqual(self.get(period="all", rank="Q1")["total"], 3)
        self.assertEqual(self.get(period="all", rank="Q2")["total"], 1)
        self.assertEqual(self.get(period="all", rank="none")["total"], 1)
        self.assertEqual(self.get(period="all", rank="4")["total"], 0)
        self.assertEqual(self.get(period="all", scu="A-")["total"], 3)
        self.assertEqual(self.get(period="all", scu="C")["total"], 1)
        self.assertEqual(self.get(period="all", scu="none")["total"], 1)
        self.assertEqual(self.get(period="all", rank="2", scu="A-")["total"], 3)
        self.assertEqual(self.get(period="all", rank="3", scu="C")["total"], 1)
        self.assertEqual(self.get(period="all", rank="2", scu="none")["total"], 0)
        self.assertEqual(self.get(period="all", min_score=8)["total"], 3)
        self.assertEqual(self.get(period="all", min_score=9)["total"], 2)
        self.assertEqual(self.get(period="all", min_score=7)["total"], 3)
        self.assertEqual(self.get(period="all", min_score=5)["total"], 4)
        self.assertEqual({r["title"] for r in self.get(period="all", library="in")["items"]},
                         {"Example High", "No Rank"})
        self.assertEqual({r["title"] for r in self.get(period="all", library="out")["items"]},
                         {"Example Low", "Zone Paper", "Unscored"})
        self.assertEqual([r["title"] for r in self.get(period="all", library="zotero")["items"]],
                         ["Example High"])
        self.assertEqual([r["title"] for r in self.get(period="all", sort="impact")["items"]],
                         ["Example High", "Example Low", "Unscored", "Zone Paper", "No Rank"])
        for args in [dict(rank="bad"), dict(scu="X"), dict(abstract="bad"),
                     dict(library="bad"), dict(min_score=6), dict(sort="bad")]:
            with self.subTest(args=args), self.assertRaises(DashboardQueryError):
                self.get(period="all", **args)
