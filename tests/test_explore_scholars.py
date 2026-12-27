"""Backend tests for scholar profiles, author intent/discovery and author filters."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import author_filters, author_search, explore_embeddings, explore_prescreen
from core.db import Database
from core.explorer import Explorer, params_for, stamp
from integrations import openalex


def abstract_index(text):
    return {word: [i] for i, word in enumerate(text.split())}


def authorship(aid, name, pos="first", corresponding=False, affil="Sichuan University"):
    return {
        "author": {
            "id": f"https://openalex.org/{aid}",
            "display_name": name,
        },
        "author_position": pos,
        "is_corresponding": corresponding,
        "institutions": [{"display_name": affil}] if affil else [],
        "raw_affiliation_strings": [affil] if affil else [],
    }


def work(
    i,
    title,
    authorships,
    *,
    year=2024,
    journal="Journal of Tests",
    issns=None,
    abstract="This study reports catalysis and separation evidence.",
    kind="article",
):
    source = {"display_name": journal}
    if issns:
        source["issn"] = list(issns)
    return {
        "id": f"https://openalex.org/W{i}",
        "doi": f"https://doi.org/10.5555/s{i}",
        "title": title,
        "publication_year": year,
        "abstract_inverted_index": abstract_index(abstract),
        "authorships": authorships,
        "primary_location": {"source": source},
        "cited_by_count": 3,
        "open_access": {"is_oa": True},
        "type": kind,
    }


def minimal_plan(query="MOF"):
    return {
        "queries": [query],
        "concepts": [],
        "exclude": [],
        "criteria": [],
        "year_from": 0,
        "year_to": 0,
        "type": "",
        "cas": [],
        "jcr": [],
        "scu": [],
        "top": False,
        "limit": 0,
        "note": "",
        "author_name": "",
        "institution": "",
        "role": "any",
    }


class ScholarTestBase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tempdir = Path(temp.name)
        self.path = self.tempdir / "lib.db"
        self.ctx = SimpleNamespace(
            db_path=self.path,
            db=Database(str(self.path)),
            api_token="",
            config={"web": {}, "openalex": {"api_key": "project-key"}},
        )
        self.addCleanup(self.ctx.db.close)
        self.ctx.explorer = Explorer(self.ctx)
        self.addCleanup(lambda: openalex.configure({}))

    def wait_ready(self, eid, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            data = self.ctx.explorer.read(eid)
            status = data["item"]["status"]
            if status != "running":
                self.assertEqual(status, "ready", data["item"].get("error"))
                return data
            time.sleep(0.02)
        self.fail("exploration stalled")

    def count_explorations(self):
        with self.ctx.explorer.connection() as db:
            return db.execute("SELECT count(*) FROM explorations").fetchone()[0]


class AuthorIntentDiscoverTest(ScholarTestBase):
    def test_author_intent_is_local_and_returns_full_contract(self):
        with patch("integrations.openalex._get", side_effect=AssertionError("network")), \
                patch("core.explore_ai._complete", side_effect=AssertionError("model")), \
                patch("core.explore_intent.plan", side_effect=AssertionError("planner")):
            result = self.ctx.explorer.post(
                {"action": "author_intent", "query": "四川大学 Dingguo Xu 通讯论文"}
            )
            two = self.ctx.explorer.post(
                {"action": "author_intent", "query": "四川大学王欣和清华大学李明"}
            )
            topic = self.ctx.explorer.post(
                {"action": "author_intent", "query": "金属有机框架"}
            )
        self.assertEqual(
            set(result["intent"]),
            {
                "is_author", "authors", "role", "year_from", "year_to",
                "topic", "cas", "jcr", "type",
            },
        )
        intent = result["intent"]
        self.assertTrue(intent["is_author"])
        self.assertEqual(intent["authors"][0]["name"], "Dingguo Xu")
        self.assertEqual(intent["authors"][0]["institution"], "四川大学")
        self.assertEqual(intent["role"], "corresponding")
        self.assertEqual(intent["year_from"], 0)
        self.assertEqual(intent["year_to"], 0)
        self.assertEqual(intent["topic"], "")
        self.assertEqual(intent["cas"], [])
        self.assertEqual(intent["jcr"], [])
        self.assertEqual(intent["type"], "")
        self.assertEqual(
            [a["name"] for a in two["intent"]["authors"]], ["王欣", "李明"]
        )
        self.assertEqual(
            [a["institution"] for a in two["intent"]["authors"]],
            ["四川大学", "清华大学"],
        )
        self.assertFalse(topic["intent"]["is_author"])
        self.assertEqual(topic["intent"]["authors"], [])
        self.assertEqual(topic["intent"]["role"], "any")
        self.assertEqual(topic["intent"]["cas"], [])
        self.assertEqual(topic["intent"]["jcr"], [])
        for bad in ("", "   ", None, 123, "x" * 3001):
            with self.assertRaises(ValueError):
                self.ctx.explorer.post({"action": "author_intent", "query": bad})
        with patch("core.explorer._author_discovery_module", return_value=None):
            with self.assertRaisesRegex(ValueError, "作者检索模块暂不可用"):
                self.ctx.explorer.post({"action": "author_intent", "query": "Dingguo Xu"})

    def test_author_discover_forwards_fields_and_merges_saved_profiles(self):
        base = {
            "id": "A100",
            "author_ids": ["A100", "A101"],
            "name": "Dingguo Xu",
            "alias": "徐定国",
            "orcid": "0000-0002-1234-5678",
            "affiliation": "Sichuan University",
            "affiliations": ["Sichuan University", "Peking University"],
            "institution": "Sichuan University",
            "department": "Chemistry",
            "works_count": 120,
            "confidence": "high",
            "evidence": ["ORCID 匹配"],
            "conflicts": [],
            "papers": [{"title": "Representative Paper", "doi": "10.1000/rep", "year": 2023}],
            "coauthors": ["Co Author"],
            "homepage": "https://example.test/dingguo",
            "topics": ["should not persist"],
            "raw_affiliations": ["raw drop"],
            "watching": True,
            "saved": False,
        }
        other = {
            "id": "A200",
            "name": "Dingguo Xu",
            "affiliation": "Other University",
            "affiliations": ["Other University"],
            "institution": "Other University",
            "works_count": 4,
        }
        saved = self.ctx.explorer.post({"action": "scholar_save", "author": base})
        self.assertTrue(saved["ok"])
        candidate = saved["scholars"][0]
        self.assertEqual(candidate["id"], "A100")
        self.assertEqual(candidate["author_ids"], ["A100", "A101"])
        self.assertEqual(candidate["orcid"], "0000-0002-1234-5678")
        self.assertEqual(candidate["affiliation"], "Sichuan University")
        self.assertEqual(candidate["affiliations"], ["Sichuan University", "Peking University"])
        self.assertEqual(candidate["works_count"], 120)
        self.assertFalse(candidate["watching"])
        self.assertNotIn("topics", candidate)
        self.assertNotIn("raw_affiliations", candidate)
        self.assertNotIn("saved", candidate)
        self.assertEqual(self.ctx.db.list_watch_authors(enabled_only=False), [])
        self.ctx.explorer.post({"action": "scholar_save", "author": other})

        remote = {
            "authors": [
                {
                    "id": "A100",
                    "name": "Dingguo Xu",
                    "affiliation": "Sichuan University",
                    "works_count": 120,
                    "evidence": ["ORCID 匹配"],
                    "homepage": "javascript:bad",
                    "saved": False,
                },
                {
                    "id": "A150",
                    "name": "Dingguo Xu (other)",
                    "affiliation": "Another University",
                    "works_count": 5,
                    "saved": False,
                },
            ],
            "warnings": ["已找到同名候选"],
        }
        with patch("core.author_discovery.discover", return_value=remote) as discover:
            result = self.ctx.explorer.post(
                {
                    "action": "author_discover",
                    "query": "Dingguo Xu",
                    "institution": "Sichuan University",
                    "department": "Chemistry",
                    "doi": "10.1021/test",
                    "coauthor": "Co Author",
                    "profile_text": "bio <script>",
                    "homepage": "not-a-url",
                }
            )
        discover.assert_called_once()
        payload, config = discover.call_args.args
        self.assertEqual(
            payload,
            {
                "query": "Dingguo Xu",
                "institution": "Sichuan University",
                "department": "Chemistry",
                "doi": "10.1021/test",
                "coauthor": "Co Author",
                "profile_text": "bio <script>",
                "homepage": "not-a-url",
            },
        )
        self.assertEqual(config["openalex"]["api_key"], "project-key")
        authors = result["authors"]
        self.assertEqual([a["id"] for a in authors], ["A100", "A200", "A150"])
        merged = authors[0]
        self.assertTrue(merged["saved"])
        self.assertIn("来自保存", " ".join(merged["evidence"]))
        self.assertEqual(merged["author_ids"], ["A100", "A101"])
        self.assertEqual(merged["homepage"], "https://example.test/dingguo")
        self.assertTrue(authors[1]["saved"])
        self.assertIn("来自保存", " ".join(authors[1]["evidence"]))
        self.assertFalse(authors[2]["saved"])
        self.assertIn("已找到同名候选", result["warnings"])
        self.assertIn("已结合我的学者档案", " ".join(result["warnings"]))

        # Local-only match via saved alias still returns a marked saved card.
        with patch(
            "core.author_discovery.discover",
            return_value={"authors": [], "warnings": []},
        ):
            local_only = self.ctx.explorer.post(
                {"action": "author_discover", "query": "徐定国"}
            )
        self.assertEqual([a["id"] for a in local_only["authors"]], ["A100"])
        self.assertTrue(local_only["authors"][0]["saved"])
        self.assertNotIn("watching", local_only["authors"][0])
        self.assertIn("已结合我的学者档案", " ".join(local_only["warnings"]))
        for bad in ("", None, "x" * 301):
            with self.assertRaises(ValueError):
                self.ctx.explorer.post({"action": "author_discover", "query": bad})
        with patch("core.explorer._author_discovery_module", return_value=None):
            with self.assertRaisesRegex(ValueError, "作者检索模块暂不可用"):
                self.ctx.explorer.post({"action": "author_discover", "query": "Dingguo Xu"})

    def test_author_discover_saved_institution_priority(self):
        self.ctx.explorer.post(
            {
                "action": "scholar_save",
                "author": {
                    "id": "A10",
                    "name": "Same Name",
                    "affiliation": "Other University",
                    "affiliations": ["Other University"],
                    "works_count": 1,
                },
            }
        )
        self.ctx.explorer.post(
            {
                "action": "scholar_save",
                "author": {
                    "id": "A11",
                    "name": "Same Name",
                    "affiliation": "Sichuan University",
                    "affiliations": ["Sichuan University"],
                    "works_count": 2,
                },
            }
        )
        with patch(
            "core.author_discovery.discover",
            return_value={"authors": [], "warnings": []},
        ):
            result = self.ctx.explorer.post(
                {
                    "action": "author_discover",
                    "query": "Same Name",
                    "institution": "Sichuan University",
                }
            )
        self.assertEqual([a["id"] for a in result["authors"]], ["A11", "A10"])
        self.assertTrue(all(a["saved"] for a in result["authors"]))


class ScholarWatchTest(ScholarTestBase):
    def test_scholar_save_watch_remove_and_validation(self):
        with self.assertRaises(ValueError):
            self.ctx.explorer.post({"action": "scholar_watch", "author_id": "A300", "enabled": True})
        result = self.ctx.explorer.post(
            {
                "action": "scholar_save",
                "author": {
                    "id": "A300",
                    "author_ids": ["A300", "A301"],
                    "name": "Alice",
                    "orcid": "0000-0001-2345-6789",
                    "affiliation": "Test University",
                    "affiliations": ["Test University"],
                    "institution": "Test University",
                    "department": "Chemistry",
                    "works_count": 42,
                    "confidence": "high",
                    "evidence": ["官网匹配"],
                    "conflicts": [],
                    "papers": [{"title": "Paper", "doi": "10.1/p", "year": 2024}],
                    "coauthors": ["Bob"],
                    "homepage": "https://example.test/alice",
                },
            }
        )
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["scholars"]), 1)
        scholar = result["scholars"][0]
        self.assertFalse(scholar["watching"])
        self.assertEqual(scholar["author_ids"], ["A300", "A301"])
        self.assertEqual(scholar["homepage"], "https://example.test/alice")
        self.assertEqual(self.ctx.db.list_watch_authors(enabled_only=False), [])
        listed = self.ctx.explorer.post({"action": "scholar_list"})
        self.assertEqual([s["id"] for s in listed["scholars"]], ["A300"])

        watched = self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A300", "enabled": True}
        )
        self.assertTrue(watched["ok"])
        self.assertTrue(watched["scholars"][0]["watching"])
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        self.assertEqual(
            {(r["openalex_id"], r["enabled"]) for r in rows},
            {("A300", 1), ("A301", 1)},
        )
        self.assertEqual(len(rows), 2)
        row_ids = {r["openalex_id"]: r["id"] for r in rows}
        for row_id in row_ids.values():
            self.ctx.db.mark_author_run(row_id)
        before = {
            r["openalex_id"]: r["last_run"]
            for r in self.ctx.db.list_watch_authors(enabled_only=False)
        }
        self.assertTrue(all(before.values()))

        # Repeated enable is idempotent and keeps the same rows and last_run.
        again = self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A300", "enabled": True}
        )
        self.assertTrue(again["scholars"][0]["watching"])
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            {r["openalex_id"]: r["id"] for r in rows}, row_ids
        )
        self.assertEqual(
            {r["openalex_id"]: r["last_run"] for r in rows}, before
        )

        off = self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A300", "enabled": False}
        )
        self.assertFalse(off["scholars"][0]["watching"])
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        self.assertEqual({r["enabled"] for r in rows}, {0})
        self.assertEqual({r["openalex_id"]: r["last_run"] for r in rows}, before)
        on = self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A300", "enabled": True}
        )
        self.assertTrue(on["scholars"][0]["watching"])
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["enabled"] for r in rows}, {1})

        # Removing a scholar leaves the external watch rows untouched.
        removed = self.ctx.explorer.post(
            {"action": "scholar_remove", "author_id": "A300"}
        )
        self.assertTrue(removed["ok"])
        self.assertEqual(removed["scholars"], [])
        self.assertEqual(len(self.ctx.db.list_watch_authors(enabled_only=False)), 2)
        self.assertEqual(self.ctx.explorer.post({"action": "scholar_list"})["scholars"], [])
        self.assertTrue(
            self.ctx.explorer.post({"action": "scholar_remove", "author_id": "A999"})["ok"]
        )

        for bad in (
            {"id": "A1", "name": "Bad", "homepage": "javascript:alert(1)"},
            {"id": "A1", "name": "Bad", "homepage": "https://user:pass@example.test"},
            {"id": "not-an-id", "name": "Bad"},
            {"id": "A1", "name": ""},
            {"id": "A1", "name": "Bad", "works_count": True},
            {"id": "A1", "name": "Bad", "orcid": "bad-orcid"},
            {"id": "A1", "name": "Bad", "author_ids": ["A1", "A1", "bad"]},
        ):
            with self.assertRaises(ValueError):
                self.ctx.explorer.post({"action": "scholar_save", "author": bad})
        with self.assertRaises(ValueError):
            self.ctx.explorer.post(
                {"action": "scholar_watch", "author_id": "A300", "enabled": "yes"}
            )

    def test_watch_reuses_independent_subscriptions_without_duplicates(self):
        # Independent enabled subscription keeps its row, last_run and enabled state.
        enabled_id = self.ctx.db.add_watch_author("Independent On", "A400")
        # Independent disabled subscription is only temporarily enabled by explicit watch.
        disabled_id = self.ctx.db.add_watch_author("Independent Off", "A500")
        with self.ctx.explorer.connection() as db:
            db.execute(
                "UPDATE watch_authors SET last_run=? WHERE id=?",
                ("2024-01-02T03:04:05", enabled_id),
            )
            db.execute(
                "UPDATE watch_authors SET enabled=0,last_run=? WHERE id=?",
                ("2024-02-03T04:05:06", disabled_id),
            )
        self.ctx.explorer.post(
            {
                "action": "scholar_save",
                "author": {
                    "id": "A400",
                    "author_ids": ["A400", "A401"],
                    "name": "Alice",
                    "affiliation": "Test University",
                },
            }
        )
        self.ctx.explorer.post(
            {
                "action": "scholar_save",
                "author": {
                    "id": "A500",
                    "name": "Bob",
                    "affiliation": "Test University",
                },
            }
        )
        on = self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A400", "enabled": True}
        )
        self.assertTrue(on["scholars"][0]["watching"])
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        by_id = {r["id"]: r for r in rows}
        self.assertEqual(len(rows), 3)
        self.assertEqual(by_id[enabled_id]["enabled"], 1)
        self.assertEqual(by_id[enabled_id]["last_run"], "2024-01-02T03:04:05")
        self.assertIn("A401", {r["openalex_id"] for r in rows})
        # Repeat enable does not add duplicate rows or reset last_run.
        self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A400", "enabled": True}
        )
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        self.assertEqual(len(rows), 3)
        self.assertEqual(
            next(r for r in rows if r["id"] == enabled_id)["last_run"],
            "2024-01-02T03:04:05",
        )
        # Off restores independent row's original enabled state.
        self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A400", "enabled": False}
        )
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        by_id = {r["id"]: r for r in rows}
        self.assertEqual(by_id[enabled_id]["enabled"], 1)
        self.assertEqual(by_id[enabled_id]["last_run"], "2024-01-02T03:04:05")

        # Initially disabled independent subscription: temporarily enabled, then restored off.
        on_b = self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A500", "enabled": True}
        )
        self.assertTrue(
            next(s for s in on_b["scholars"] if s["id"] == "A500")["watching"]
        )
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        self.assertEqual(len(rows), 3)
        by_id = {r["id"]: r for r in rows}
        self.assertEqual(by_id[disabled_id]["enabled"], 1)
        self.assertEqual(by_id[disabled_id]["last_run"], "2024-02-03T04:05:06")
        off_b = self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A500", "enabled": False}
        )
        self.assertFalse(
            next(s for s in off_b["scholars"] if s["id"] == "A500")["watching"]
        )
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        by_id = {r["id"]: r for r in rows}
        self.assertEqual(by_id[disabled_id]["enabled"], 0)
        self.assertEqual(by_id[disabled_id]["last_run"], "2024-02-03T04:05:06")

        # Manually disabling an independent row while scholar watch is active is preserved.
        self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A400", "enabled": True}
        )
        with self.ctx.explorer.connection() as db:
            db.execute("UPDATE watch_authors SET enabled=0 WHERE id=?", (enabled_id,))
        self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A400", "enabled": True}
        )
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        self.assertEqual(
            next(r for r in rows if r["id"] == enabled_id)["enabled"], 0
        )

    def test_scholar_actions_blocked_in_readonly_mode(self):
        self.ctx.explorer.post(
            {
                "action": "scholar_save",
                "author": {"id": "A600", "name": "Read Only", "works_count": 1},
            }
        )
        readonly_ctx = SimpleNamespace(
            db_path=self.path,
            db=self.ctx.db,
            api_token="",
            config={"web": {"readonly": True}, "openalex": {"api_key": "project-key"}},
        )
        readonly = Explorer(readonly_ctx)
        self.assertEqual(
            [s["id"] for s in readonly.post({"action": "scholar_list"})["scholars"]],
            ["A600"],
        )
        for payload in (
            {"action": "scholar_save", "author": {"id": "A601", "name": "New"}},
            {"action": "scholar_remove", "author_id": "A600"},
            {"action": "scholar_watch", "author_id": "A600", "enabled": True},
        ):
            with self.assertRaisesRegex(ValueError, "只读模式"):
                readonly.post(payload)
        self.assertEqual(
            [s["id"] for s in self.ctx.explorer.post({"action": "scholar_list"})["scholars"]],
            ["A600"],
        )
        self.assertEqual(self.ctx.db.list_watch_authors(enabled_only=False), [])


class AuthorGuardTest(ScholarTestBase):
    def test_pure_author_guard_force_topic_and_saved_or_tracking_paths(self):
        with patch("core.explore_intent.plan", side_effect=AssertionError("model")), \
                patch("core.explore_search.search", side_effect=AssertionError("search")):
            for query in ("四川大学 Dingguo Xu 通讯论文", "Dingguo Xu"):
                with self.assertRaisesRegex(ValueError, "具体作者"):
                    self.ctx.explorer.post(
                        {"action": "create", "mode": "sentence", "query": query}
                    )
                with self.assertRaisesRegex(ValueError, "具体作者"):
                    self.ctx.explorer.post(
                        {
                            "action": "create",
                            "mode": "sentence",
                            "query": query,
                            "force_topic": False,
                        }
                    )
            self.assertEqual(self.count_explorations(), 0)
        for bad in ("true", 1, None, [], {}):
            with self.assertRaisesRegex(ValueError, "force_topic"):
                self.ctx.explorer.post(
                    {
                        "action": "create",
                        "mode": "sentence",
                        "query": "Dingguo Xu",
                        "force_topic": bad,
                    }
                )
        self.assertEqual(self.count_explorations(), 0)

        plan = minimal_plan("Dingguo Xu")
        empty_result = {
            "papers": [], "total": 0, "matched": 0, "queries": [], "warnings": [],
        }
        with patch("core.explore_intent.plan", return_value=plan) as planner, \
                patch("core.explore_search.search", return_value=empty_result) as search:
            created = self.ctx.explorer.post(
                {
                    "action": "create",
                    "mode": "sentence",
                    "query": "Dingguo Xu",
                    "force_topic": True,
                }
            )
            data = self.wait_ready(created["id"])
        planner.assert_called_once()
        search.assert_called()
        self.assertEqual(data["item"]["query"], "Dingguo Xu")

        # Saved sentence exploration updates without re-running the new-create guard.
        with patch("core.explore_search.search", return_value=empty_result):
            self.ctx.explorer.post({"action": "update", "id": created["id"]})
            updated = self.wait_ready(created["id"])
        self.assertEqual(updated["version"], 2)

        # Ordinary topic sentence is not blocked and works even if discovery module is absent.
        with patch("core.explorer._author_discovery_module", return_value=None), \
                patch("core.explore_intent.plan", return_value=minimal_plan("epoxy diffusion")), \
                patch("core.explore_search.search", return_value=empty_result):
            topic = self.ctx.explorer.post(
                {"action": "create", "mode": "sentence", "query": "环氧微观扩散"}
            )
            self.wait_ready(topic["id"])

        # Keyword exploration and automatic tracking are not affected by the author guard.
        with patch("core.explore_search.search", return_value=empty_result):
            keyword = self.ctx.explorer.post(
                {"action": "create", "mode": "keyword", "query": "Dingguo Xu"}
            )
            self.wait_ready(keyword["id"])
            with self.ctx.explorer.connection() as db:
                db.execute(
                    "UPDATE explorations SET interval=1,due=?,archived=0 WHERE id=?",
                    ("2000-01-01T00:00:00", keyword["id"]),
                )
            self.ctx.explorer.launch({}, keyword["id"], automatic=True)
            tracked = self.wait_ready(keyword["id"])
        self.assertEqual(tracked["version"], 2)


class AuthorSearchFilterTest(ScholarTestBase):
    def test_author_direct_fields_persist_and_no_model_or_institution_restriction(self):
        raw = work(
            1,
            "General study",
            [authorship("A123", "Dingguo Xu", "first", True, "Other University")],
            year=2024,
        )
        page = {"results": [raw], "meta": {"count": 1, "next_cursor": None}}
        with patch("integrations.openalex._get", return_value=page), \
                patch("core.explore_intent.plan", side_effect=AssertionError("model")), \
                patch("core.explore_ai._complete", side_effect=AssertionError("model")), \
                patch("core.explore_search.search", side_effect=AssertionError("search")):
            created = self.ctx.explorer.post(
                {
                    "action": "create",
                    "mode": "sentence",
                    "agent": False,
                    "sources": ["openalex"],
                    "query": "Dingguo Xu",
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_role": "any",
                    "institution": "Sichuan University",
                    "year_from": 2020,
                    "year_to": 2025,
                    "type": "article",
                }
            )
            data = self.wait_ready(created["id"])
        item = data["item"]
        self.assertEqual(item["mode"], "sentence")
        self.assertIs(item["agent"], False)
        self.assertEqual(item["sources"], ["openalex"])
        self.assertEqual(item["author_id"], "A123")
        self.assertEqual(item["author_topic"], "")
        self.assertEqual(item["coauthor_ids"], [])
        self.assertEqual(item["coauthor_name"], "")
        self.assertEqual(item["author_cas"], [])
        self.assertEqual(item["author_jcr"], [])
        self.assertIs(item["local_embedding"], False)
        self.assertIs(item["openalex_semantic"], False)
        self.assertEqual(item["author_institution"], "")
        self.assertEqual([p["doi"] for p in data["papers"]], ["10.5555/s1"])
        paper = data["papers"][0]
        self.assertEqual(paper["author_status"], "confirmed")
        self.assertNotIn(
            "署名机构：Sichuan University",
            [c["label"] for c in paper["agent_checks"]],
        )
        plan = json.loads(item["keywords"])
        self.assertEqual(plan["author_id"], "A123")
        self.assertEqual(plan["author_topic"], "")
        self.assertEqual(plan["coauthor_ids"], [])
        self.assertEqual(plan["author_cas"], [])
        self.assertEqual(plan["author_jcr"], [])

        # Reload persists the independent condition fields.
        self.ctx.explorer = Explorer(self.ctx)
        reloaded = self.ctx.explorer.read(created["id"])["item"]
        self.assertEqual(reloaded["author_topic"], "")
        self.assertEqual(reloaded["coauthor_ids"], [])
        self.assertEqual(reloaded["author_cas"], [])
        self.assertEqual(reloaded["author_jcr"], [])

        # Author lookup without topic rejects local embedding; topic enables it.
        with self.assertRaises(ValueError):
            params_for(
                {
                    "mode": "sentence",
                    "query": "Dingguo Xu",
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "local_embedding": True,
                }
            )
        with self.assertRaisesRegex(ValueError, "支持的本地模型"):
            params_for(
                {
                    "mode": "sentence",
                    "query": "Dingguo Xu",
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_topic": "MOF",
                    "local_embedding": True,
                    "embedding_model": "not-a-model",
                }
            )
        params = params_for(
            {
                "mode": "sentence",
                "query": "Dingguo Xu",
                "author_id": "A123",
                "author_name": "Dingguo Xu",
                "author_topic": "MOF",
                "local_embedding": True,
                "embedding_model": explore_embeddings.MINI,
            }
        )
        self.assertIs(params["local_embedding"], True)
        self.assertEqual(params["embedding_model"], explore_embeddings.MINI)
        self.assertIs(params["openalex_semantic"], False)

    def test_coauthor_requires_distinct_verified_authorship(self):
        good = work(
            1,
            "Coauthored paper",
            [
                authorship("A123", "Dingguo Xu", "first", True, "Sichuan University"),
                authorship("A999", "Bob", "middle", False, "Other University"),
            ],
        )
        missing = work(
            2,
            "Missing coauthor paper",
            [authorship("A123", "Dingguo Xu", "first", True)],
        )
        only_coauthor = work(
            3,
            "Only coauthor paper",
            [
                authorship("A999", "Bob", "first", True, "Other University"),
                authorship("A888", "Carol", "last", False, "Other University"),
            ],
        )
        page = {
            "results": [good, missing, only_coauthor],
            "meta": {"count": 3, "next_cursor": None},
        }
        with patch("integrations.openalex._get", return_value=page):
            created = self.ctx.explorer.post(
                {
                    "action": "create",
                    "mode": "sentence",
                    "agent": False,
                    "sources": ["openalex"],
                    "query": "Dingguo Xu",
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "coauthor_ids": ["A999"],
                    "coauthor_name": "Bob",
                }
            )
            data = self.wait_ready(created["id"])
        self.assertEqual([p["doi"] for p in data["papers"]], ["10.5555/s1"])
        checks = {c["label"]: c for c in data["papers"][0]["agent_checks"]}
        self.assertEqual(checks["共同作者：Bob"]["status"], "met")
        self.assertIn("A999", checks["共同作者：Bob"]["evidence"])
        filters = data["author_filters"]
        self.assertEqual(filters["excluded"]["coauthor"], 1)
        self.assertIn("coauthor", filters["applied"])

        with patch("integrations.openalex._get") as get:
            for payload in (
                {"author_id": "A123", "coauthor_ids": ["A123"]},
                {"author_id": "A123", "author_ids": ["A123", "A456"], "coauthor_ids": ["A456"]},
                {"author_id": "A123", "coauthor_name": "Bob"},
                {"author_id": "A123", "coauthor_ids": ["bad-id"]},
                {"author_id": "A123", "coauthor_ids": ["A999", "A999"]},
            ):
                with self.assertRaises(ValueError):
                    self.ctx.explorer.post(
                        {
                            "action": "create",
                            "mode": "sentence",
                            "agent": False,
                            "sources": ["openalex"],
                            "query": "Dingguo Xu",
                            "author_name": "Dingguo Xu",
                            **payload,
                        }
                    )
        get.assert_not_called()

    def test_topic_translation_aliases_unknown_terms_and_embedding_fallback(self):
        chinese = author_filters.translate_topic("金属有机框架乙烷乙烯分离")
        self.assertTrue(chinese["translated"])
        self.assertIn("metal organic framework", chinese["query"])
        self.assertIn("ethane", chinese["query"])
        self.assertIn("ethylene", chinese["query"])
        self.assertIn("separation", chinese["query"])
        labels = {c["label"] for c in chinese["concepts"]}
        self.assertTrue(
            {"metal organic framework", "ethane", "ethylene", "separation"} <= labels
        )
        self.assertTrue(any("本地转换" in w for w in chinese["warnings"]))

        mixed = author_filters.translate_topic("MOF 乙烷/乙烯 分离")
        self.assertTrue(mixed["translated"])
        self.assertIn("MOF", mixed["query"])
        mof_terms = next(
            c["terms"] for c in mixed["concepts"] if c["label"] == "metal organic framework"
        )
        self.assertIn("MOF", mof_terms)
        self.assertIn("metal-organic frameworks", mof_terms)

        with self.assertRaisesRegex(ValueError, "无法本地转换") as ctx:
            author_filters.translate_topic("量子纠缠")
        self.assertIn("英文", str(ctx.exception))
        with self.assertRaises(ValueError):
            author_filters.parse_topic(123)
        with self.assertRaises(ValueError):
            author_filters.parse_topic("x" * 501)

        matched_1 = work(
            1,
            "Metal-organic frameworks for ethane/ethylene separation",
            [authorship("A123", "Dingguo Xu", "first", True)],
            abstract="Generic abstract.",
        )
        matched_2 = work(
            2,
            "Ethane and ethylene separation in MOF membranes",
            [authorship("A123", "Dingguo Xu", "first", True)],
            abstract="Generic abstract.",
        )
        nonmatch = work(
            3,
            "Porous crystals for gas storage",
            [authorship("A123", "Dingguo Xu", "first", True)],
            abstract="This study reports catalysis.",
        )
        abstract_only = work(
            4,
            "Gas storage in porous crystals",
            [authorship("A123", "Dingguo Xu", "first", True)],
            abstract="We study metal-organic frameworks for ethane ethylene separation.",
        )
        page = {
            "results": [matched_1, matched_2, nonmatch, abstract_only],
            "meta": {"count": 4, "next_cursor": None},
        }
        with patch("integrations.openalex._get", return_value=page), \
                patch("core.explore_ai._complete", side_effect=AssertionError("model")), \
                patch(
                    "core.explore_prescreen.rank_candidates",
                    wraps=explore_prescreen.rank_candidates,
                ) as rank:
            result = author_search.search_author(
                {
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_topic": "金属有机框架乙烷乙烯分离",
                    "sources": ["openalex"],
                },
                {"openalex": {"api_key": "k"}},
            )
        rank.assert_called_once()
        self.assertIs(rank.call_args.args[2]["local_embedding"], False)
        self.assertEqual(
            {p["doi"] for p in result["papers"]},
            {"10.5555/s1", "10.5555/s2", "10.5555/s4"},
        )
        filters = result["author_filters"]
        self.assertEqual(filters["excluded"]["topic"], 1)
        self.assertEqual(filters["returned"], 3)
        self.assertEqual(filters["matched"], 3)
        self.assertIn("author_topic", filters["applied"])
        self.assertNotIn("local_embedding", filters["applied"])
        self.assertEqual(filters["author_topic"], "金属有机框架乙烷乙烯分离")
        self.assertEqual(filters["topic_query"], chinese["query"])
        self.assertTrue(filters["topic_ranking"]["translated"])
        self.assertEqual(filters["topic_ranking"]["matched"], 3)
        self.assertTrue(any("本地转换" in w for w in result["warnings"]))
        for paper in result["papers"]:
            self.assertTrue(paper["author_topic_match"]["terms"])

        # No explicit topic => no rank/vector path at all.
        with patch("integrations.openalex._get", return_value={
            "results": [matched_1],
            "meta": {"count": 1, "next_cursor": None},
        }), patch(
            "core.explore_prescreen.rank_candidates",
            side_effect=AssertionError("rank"),
        ):
            plain = author_search.search_author(
                {"author_id": "A123", "author_name": "Dingguo Xu"},
                {"openalex": {"api_key": "k"}},
            )
        self.assertEqual(len(plain["papers"]), 1)
        self.assertNotIn("author_topic", plain["author_filters"]["applied"])
        self.assertNotIn("author_topic_match", plain["papers"][0])

        # Unknown Chinese fails before any network/model call.
        with patch("integrations.openalex._get") as get, patch(
            "core.explore_ai._complete", side_effect=AssertionError("model")
        ):
            with self.assertRaisesRegex(ValueError, "无法本地转换"):
                author_search.search_author(
                    {
                        "author_id": "A123",
                        "author_name": "Dingguo Xu",
                        "author_topic": "量子纠缠",
                    },
                    {"openalex": {"api_key": "k"}},
                )
        get.assert_not_called()

        # Explicit local embedding is forwarded only with topic; failure falls back locally.
        with patch("integrations.openalex._get", return_value=page), \
                patch(
                    "core.explore_prescreen.rank_candidates",
                    wraps=explore_prescreen.rank_candidates,
                ) as rank, \
                patch(
                    "core.explore_embeddings.similarities",
                    side_effect=RuntimeError("missing model"),
                ):
            embedded = author_search.search_author(
                {
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_topic": "MOF ethane ethylene separation",
                    "local_embedding": True,
                    "embedding_model": explore_embeddings.MINI,
                    "sources": ["openalex"],
                },
                {"openalex": {"api_key": "k"}},
            )
        self.assertIs(rank.call_args.args[2]["local_embedding"], True)
        self.assertEqual(
            rank.call_args.args[2]["embedding_model"], explore_embeddings.MINI
        )
        self.assertIn("local_embedding", embedded["author_filters"]["applied"])
        self.assertTrue(embedded["author_filters"]["topic_ranking"]["requested_local"])
        self.assertTrue(embedded["author_filters"]["topic_ranking"]["fallback_reason"])
        self.assertTrue(
            any("本地向量排序不可用" in w for w in embedded["warnings"])
        )
        self.assertEqual(len(embedded["papers"]), 3)
        with patch("integrations.openalex._get") as get:
            with self.assertRaisesRegex(ValueError, "本地向量排序仅支持"):
                author_search.search_author(
                    {
                        "author_id": "A123",
                        "author_name": "Dingguo Xu",
                        "local_embedding": True,
                        "embedding_model": explore_embeddings.MINI,
                    },
                    {"openalex": {"api_key": "k"}},
                )
        get.assert_not_called()

    def test_year_type_journal_scope_cas_jcr_filters(self):
        raw = [
            work(
                1,
                "MOF ethane separation",
                [authorship("A123", "Dingguo Xu", "first", True)],
                year=2024,
                journal="Journal of Tests",
                issns=["1234-5678"],
            ),
            work(
                2,
                "MOF ethane separation",
                [authorship("A123", "Dingguo Xu", "first", True)],
                year=2024,
                journal="Other Journal",
                issns=["9999-8888"],
            ),
            work(
                3,
                "MOF ethane separation",
                [authorship("A123", "Dingguo Xu", "first", True)],
                year=2020,
                journal="Journal of Tests",
                issns=["1234-5678"],
            ),
            work(
                4,
                "MOF ethane separation",
                [authorship("A123", "Dingguo Xu", "first", True)],
                year=2024,
                journal="Journal of Tests",
                issns=["1234-5678"],
                kind="review",
            ),
            work(
                5,
                "MOF ethane separation",
                [authorship("A456", "Other Person", "first", True)],
                year=2024,
                journal="Journal of Tests",
                issns=["1234-5678"],
            ),
            work(
                6,
                "Gas storage",
                [authorship("A123", "Dingguo Xu", "first", True)],
                year=2024,
                journal="Journal of Tests",
                issns=["1234-5678"],
            ),
        ]
        page = {"results": raw, "meta": {"count": 6, "next_cursor": None}}
        with patch("integrations.openalex._get", return_value=page), \
                patch("utils.journal_data.BUNDLE", self.path.with_name("missing.csv.gz")):
            with self.assertRaisesRegex(ValueError, "期刊分级目录未加载"):
                author_search.search_author(
                    {
                        "author_id": "A123",
                        "author_name": "Dingguo Xu",
                        "author_cas": [1],
                        "db_path": str(self.path),
                    },
                    {"openalex": {"api_key": "k"}},
                )
        csv_path = self.path.with_name("cas2025.csv")
        csv_path.write_text(
            "name,cas,quartile,if,top,issn\n"
            "Journal of Tests,1,Q1,10.5,1,1234-5678\n"
            "Other Journal,3,Q3,1.2,0,9999-8888\n",
            encoding="utf-8",
        )
        resolved_scope = {
            "issns": ["1234-5678"],
            "issn_set": {"1234-5678"},
            "names": set(),
            "warnings": [],
            "count": 1,
            "ids": {"1234-5678"},
        }
        with patch("integrations.openalex._get", return_value=page), \
                patch(
                    "core.author_filters.explore_scope.resolve_scope",
                    return_value=resolved_scope,
                ):
            result = author_search.search_author(
                {
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_role": "any",
                    "year_from": 2022,
                    "year_to": 2025,
                    "type": "article",
                    "author_topic": "MOF ethane separation",
                    "author_cas": [1],
                    "author_jcr": ["Q1"],
                    "journal_scope": {"ids": ["1234-5678"]},
                    "db_path": str(self.path),
                },
                {"openalex": {"api_key": "k"}},
            )
        self.assertEqual([p["doi"] for p in result["papers"]], ["10.5555/s1"])
        filters = result["author_filters"]
        for key in (
            "year", "type", "author_topic", "journal_scope", "author_cas", "author_jcr",
        ):
            self.assertIn(key, filters["applied"])
        self.assertEqual(filters["excluded"]["year"], 1)
        self.assertEqual(filters["excluded"]["type"], 1)
        self.assertEqual(filters["excluded"]["author_checks"], 1)
        self.assertEqual(filters["excluded"]["journal_scope"], 1)
        self.assertEqual(filters["excluded"]["topic"], 1)
        metrics = result["papers"][0]["screen_metrics"]
        self.assertEqual(metrics["cas_zone"], 1)
        self.assertEqual(metrics["jcr"], "Q1")
        self.assertEqual(metrics["metric_source"], "cas2025")

        # CAS and JCR filters work independently.
        with patch("integrations.openalex._get", return_value=page):
            cas_only = author_search.search_author(
                {
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_cas": [1],
                    "db_path": str(self.path),
                },
                {"openalex": {"api_key": "k"}},
            )
        self.assertEqual(
            {p["doi"] for p in cas_only["papers"]},
            {"10.5555/s1", "10.5555/s3", "10.5555/s4", "10.5555/s6"},
        )
        self.assertEqual(cas_only["author_filters"]["excluded"]["author_cas"], 1)
        with patch("integrations.openalex._get", return_value=page):
            jcr_only = author_search.search_author(
                {
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_jcr": ["Q3"],
                    "db_path": str(self.path),
                },
                {"openalex": {"api_key": "k"}},
            )
        self.assertEqual([p["doi"] for p in jcr_only["papers"]], ["10.5555/s2"])
        self.assertEqual(jcr_only["author_filters"]["excluded"]["author_jcr"], 4)

    def test_filter_before_limit_cross_page_and_continue_accumulation(self):
        nonmatch = work(
            1,
            "Gas storage in porous crystals",
            [authorship("A123", "Dingguo Xu", "first", True)],
            abstract="This study reports catalysis.",
        )
        match = work(
            2,
            "Metal-organic frameworks for ethane ethylene separation",
            [authorship("A123", "Dingguo Xu", "first", True)],
            abstract="Generic abstract.",
        )
        match2 = work(
            3,
            "Ethane ethylene separation using MOF",
            [authorship("A123", "Dingguo Xu", "first", True)],
            abstract="Generic abstract.",
        )
        pages = {
            "*": {
                "results": [nonmatch, match],
                "meta": {"count": 3, "next_cursor": "c2"},
            },
            "c2": {
                "results": [match2],
                "meta": {"count": 3, "next_cursor": None},
            },
        }
        with patch(
            "integrations.openalex._get",
            side_effect=lambda path, params, **kw: pages[params["cursor"]],
        ):
            limited = author_search.search_author(
                {
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_topic": "MOF 乙烷乙烯分离",
                    "limit": 1,
                    "sources": ["openalex"],
                },
                {"openalex": {"api_key": "k"}},
            )
        # First matching item on the page wins even though a non-match appears before it.
        self.assertEqual([p["doi"] for p in limited["papers"]], ["10.5555/s2"])
        self.assertEqual(limited["author_filters"]["scanned"], 2)
        self.assertEqual(limited["author_filters"]["excluded"]["topic"], 1)
        self.assertEqual(limited["author_filters"]["returned"], 1)
        self.assertEqual(limited["author_filters"]["matched"], 1)

        # Cross-page: first page has no match, second page match is returned under limit=1.
        cross_pages = {
            "*": {
                "results": [nonmatch],
                "meta": {"count": 2, "next_cursor": "c2"},
            },
            "c2": {
                "results": [match],
                "meta": {"count": 2, "next_cursor": None},
            },
        }
        cursors = []
        with patch(
            "integrations.openalex._get",
            side_effect=lambda path, params, **kw: (
                cursors.append(params["cursor"]) or cross_pages[params["cursor"]]
            ),
        ):
            cross = author_search.search_author(
                {
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_topic": "MOF 乙烷乙烯分离",
                    "limit": 1,
                    "sources": ["openalex"],
                },
                {"openalex": {"api_key": "k"}},
            )
        self.assertEqual(cursors, ["*", "c2"])
        self.assertEqual([p["doi"] for p in cross["papers"]], ["10.5555/s2"])
        self.assertEqual(cross["author_filters"]["scanned"], 2)
        self.assertEqual(cross["author_filters"]["excluded"]["topic"], 1)

        # Pause/continue through Explorer preserves filters and accumulates status.
        with patch(
            "integrations.openalex._get",
            side_effect=lambda path, params, **kw: pages[params["cursor"]],
        ):
            created = self.ctx.explorer.post(
                {
                    "action": "create",
                    "mode": "sentence",
                    "agent": False,
                    "sources": ["openalex"],
                    "query": "Dingguo Xu",
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_topic": "MOF 乙烷乙烯分离",
                    "pause_every": 1,
                }
            )
            paused = self.wait_ready(created["id"])
            self.assertTrue(paused["has_more"])
            self.assertEqual(paused["paused_reason"], "checkpoint_count")
            first_filters = paused["author_filters"]
            self.assertEqual(first_filters["scanned"], 2)
            self.assertEqual(first_filters["returned"], 1)
            self.assertEqual(first_filters["excluded"]["topic"], 1)
            self.ctx.explorer.post(
                {
                    "action": "continue",
                    "id": created["id"],
                    "version": 1,
                    "pause_every": 0,
                }
            )
            continued = self.wait_ready(created["id"])
        self.assertEqual(
            {p["doi"] for p in continued["papers"]},
            {"10.5555/s2", "10.5555/s3"},
        )
        merged = continued["author_filters"]
        self.assertEqual(merged["scanned"], 3)
        self.assertEqual(merged["returned"], 2)
        self.assertEqual(merged["matched"], 2)
        self.assertEqual(merged["excluded"]["topic"], 1)
        stored = json.loads(continued["item"]["keywords"])
        self.assertEqual(stored["author_topic"], "MOF 乙烷乙烯分离")

    def test_author_direct_full_filter_integration_persists_and_falls_back(self):
        csv_path = self.path.with_name("cas2025.csv")
        csv_path.write_text(
            "name,cas,quartile,if,top,issn\n"
            "Journal of Tests,1,Q1,10.5,1,1234-5678\n",
            encoding="utf-8",
        )
        resolved_scope = {
            "issns": ["1234-5678"],
            "issn_set": {"1234-5678"},
            "names": set(),
            "warnings": [],
            "count": 1,
            "ids": {"1234-5678"},
        }
        raw = work(
            1,
            "Metal-organic frameworks for ethane/ethylene separation",
            [
                authorship("A123", "Dingguo Xu", "first", True, "Sichuan University"),
                authorship("A999", "Bob", "middle", False, "Other University"),
            ],
            journal="Journal of Tests",
            issns=["1234-5678"],
            abstract="Generic abstract.",
        )
        page = {"results": [raw], "meta": {"count": 1, "next_cursor": None}}
        with patch("integrations.openalex._get", return_value=page), \
                patch(
                    "core.author_filters.explore_scope.resolve_scope",
                    return_value=resolved_scope,
                ), \
                patch(
                    "core.explore_embeddings.similarities",
                    side_effect=RuntimeError("missing model"),
                ), \
                patch("core.explore_intent.plan", side_effect=AssertionError("model")), \
                patch("core.explore_ai._complete", side_effect=AssertionError("model")), \
                patch("core.explore_search.search", side_effect=AssertionError("search")):
            created = self.ctx.explorer.post(
                {
                    "action": "create",
                    "mode": "sentence",
                    "agent": False,
                    "sources": ["openalex"],
                    "query": "Dingguo Xu",
                    "author_id": "A123",
                    "author_ids": ["A123", "A456"],
                    "author_name": "Dingguo Xu",
                    "author_role": "corresponding",
                    "author_institution": "Sichuan University",
                    "author_topic": "MOF 乙烷乙烯分离",
                    "local_embedding": True,
                    "embedding_model": explore_embeddings.MINI,
                    "coauthor_ids": ["A999"],
                    "coauthor_name": "Bob",
                    "author_cas": [1],
                    "author_jcr": ["Q1"],
                    "journal_scope": {"ids": ["1234-5678"]},
                }
            )
            data = self.wait_ready(created["id"])
        item = data["item"]
        self.assertEqual(item["mode"], "sentence")
        self.assertIs(item["agent"], False)
        self.assertEqual(item["sources"], ["openalex"])
        self.assertEqual(item["author_ids"], ["A123", "A456"])
        self.assertEqual(item["author_topic"], "MOF 乙烷乙烯分离")
        self.assertEqual(item["coauthor_ids"], ["A999"])
        self.assertEqual(item["coauthor_name"], "Bob")
        self.assertEqual(item["author_cas"], [1])
        self.assertEqual(item["author_jcr"], ["Q1"])
        self.assertIs(item["local_embedding"], True)
        self.assertEqual(item["embedding_model"], explore_embeddings.MINI)
        self.assertIs(item["openalex_semantic"], False)
        self.assertEqual(len(data["papers"]), 1)
        paper = data["papers"][0]
        self.assertEqual(paper["author_status"], "confirmed")
        self.assertTrue(paper["author_topic_match"]["terms"])
        checks = {c["label"]: c for c in paper["agent_checks"]}
        self.assertEqual(checks["共同作者：Bob"]["status"], "met")
        self.assertEqual(paper["screen_metrics"]["cas_zone"], 1)
        filters = data["author_filters"]
        for key in (
            "role", "author_institution", "coauthor", "author_topic",
            "journal_scope", "author_cas", "author_jcr", "local_embedding",
        ):
            self.assertIn(key, filters["applied"])
        self.assertTrue(filters["topic_ranking"]["requested_local"])
        self.assertTrue(filters["topic_ranking"]["fallback_reason"])
        self.assertTrue(any("本地向量排序不可用" in w for w in data["warnings"]))
        stored = json.loads(item["keywords"])
        self.assertEqual(stored["author_topic"], "MOF 乙烷乙烯分离")
        self.assertEqual(stored["coauthor_ids"], ["A999"])
        self.assertEqual(stored["coauthor_name"], "Bob")
        self.assertEqual(stored["author_cas"], [1])
        self.assertEqual(stored["author_jcr"], ["Q1"])

        self.ctx.explorer = Explorer(self.ctx)
        reloaded = self.ctx.explorer.read(created["id"])
        self.assertEqual(reloaded["item"]["author_topic"], "MOF 乙烷乙烯分离")
        self.assertEqual(reloaded["item"]["coauthor_ids"], ["A999"])
        self.assertEqual(reloaded["item"]["author_cas"], [1])
        self.assertEqual(reloaded["item"]["author_jcr"], ["Q1"])
        self.assertEqual(reloaded["author_filters"]["returned"], 1)


class AuthorRegressionTest(ScholarTestBase):
    def test_conflict_orcid_not_merged_and_non_conflicting_same_orcid_marked_saved(self):
        saved = self.ctx.explorer.post(
            {
                "action": "scholar_save",
                "author": {
                    "id": "A700",
                    "author_ids": ["A700", "A701"],
                    "name": "Same Name",
                    "orcid": "0000-0002-1111-2222",
                    "affiliation": "Test University",
                },
            }
        )
        self.assertTrue(saved["ok"])
        remote = {
            "authors": [
                {
                    "id": "A720",
                    "name": "Same Name",
                    "orcid": "0000-0002-1111-2222",
                    "affiliation": "Other University",
                    "author_ids": ["A720"],
                    "confidence": "conflict",
                    "conflicts": ["同一 ORCID 指向不同作者"],
                },
                {
                    "id": "A730",
                    "name": "Same Name",
                    "orcid": "0000-0002-1111-2222",
                    "affiliation": "Test University",
                    "author_ids": ["A730", "A731"],
                    "confidence": "high",
                    "conflicts": [],
                },
            ],
            "warnings": [],
        }
        with patch("core.author_discovery.discover", return_value=remote):
            result = self.ctx.explorer.post(
                {"action": "author_discover", "query": "Same Name"}
            )
        by_id = {a["id"]: a for a in result["authors"]}
        conflict = by_id["A720"]
        self.assertFalse(conflict.get("saved"))
        self.assertNotIn("A700", conflict.get("author_ids") or [])
        self.assertNotIn("A701", conflict.get("author_ids") or [])
        non_conflict = by_id["A730"]
        self.assertTrue(non_conflict.get("saved"))
        self.assertIn("A700", non_conflict.get("author_ids") or [])
        self.assertIn("A701", non_conflict.get("author_ids") or [])

    def test_real_discover_affiliations_save_and_multi_id_orcid_scholars_trackable(self):
        long_affiliations = [
            f"School of Chemistry, Example University Campus {i} " + ("x" * 400)
            for i in range(100)
        ]
        candidate = {
            "id": "A750",
            "author_ids": ["A750", "A751"],
            "name": "Real Scholar",
            "orcid": "0000-0002-3333-4444",
            "affiliation": long_affiliations[0],
            "affiliations": long_affiliations,
            "confidence": "high",
            "evidence": ["官网匹配"],
            "conflicts": [],
            "papers": [{"title": "Paper " + ("t" * 600), "doi": "10.1/p", "year": 2024}],
            "coauthors": ["Co Author " + ("c" * 300)],
            "topics": ["ignored"],
            "raw_affiliations": ["ignored"],
        }
        saved = self.ctx.explorer.post(
            {"action": "scholar_save", "author": candidate}
        )
        self.assertTrue(saved["ok"])
        profile = saved["scholars"][0]
        self.assertEqual(profile["author_ids"], ["A750", "A751"])
        self.assertEqual(len(profile["affiliations"]), 100)
        self.assertEqual(len(set(profile["affiliations"])), 100)

        watched = self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A750", "enabled": True}
        )
        self.assertTrue(watched["scholars"][0]["watching"])
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        self.assertEqual(
            {(r["openalex_id"], r["enabled"]) for r in rows},
            {("A750", 1), ("A751", 1)},
        )

        # A different OpenAlex profile sharing the same ORCID without conflicts
        # remains saveable and independently trackable.
        same_orcid = self.ctx.explorer.post(
            {
                "action": "scholar_save",
                "author": {
                    "id": "A760",
                    "author_ids": ["A760", "A761"],
                    "name": "Real Scholar Alias",
                    "orcid": "0000-0002-3333-4444",
                    "affiliation": "Test University",
                },
            }
        )
        self.assertTrue(same_orcid["ok"])
        watched_two = self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A760", "enabled": True}
        )
        self.assertTrue(
            next(s for s in watched_two["scholars"] if s["id"] == "A760")["watching"]
        )
        rows = self.ctx.db.list_watch_authors(enabled_only=False)
        self.assertEqual(
            {r["openalex_id"] for r in rows},
            {"A750", "A751", "A760", "A761"},
        )

    def test_remove_scholar_keeps_mapping_and_preserves_independent_subscription(self):
        independent_id = self.ctx.db.add_watch_author("Independent", "A800")
        unrelated_id = self.ctx.db.add_watch_author("Unrelated", "A899")
        self.ctx.explorer.post(
            {
                "action": "scholar_save",
                "author": {
                    "id": "A800",
                    "author_ids": ["A800", "A801"],
                    "name": "Alice",
                    "affiliation": "Test University",
                },
            }
        )
        self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A800", "enabled": True}
        )
        rows = {
            r["openalex_id"]: r
            for r in self.ctx.db.list_watch_authors(enabled_only=False)
        }
        self.assertEqual(rows["A800"]["id"], independent_id)
        owned_row_id = rows["A801"]["id"]
        self.assertEqual(rows["A800"]["enabled"], 1)
        self.assertEqual(rows["A801"]["enabled"], 1)

        self.ctx.explorer.post(
            {"action": "scholar_remove", "author_id": "A800"}
        )
        rows = {
            r["openalex_id"]: r
            for r in self.ctx.db.list_watch_authors(enabled_only=False)
        }
        # Removing the bookmark must leave both subscriptions unchanged.
        self.assertEqual(rows["A800"]["id"], independent_id)
        self.assertEqual(rows["A800"]["enabled"], 1)
        self.assertEqual(rows["A801"]["id"], owned_row_id)
        self.assertEqual(rows["A801"]["enabled"], 1)
        self.assertEqual(rows["A899"]["id"], unrelated_id)
        self.assertEqual(rows["A899"]["enabled"], 1)
        with self.ctx.explorer.connection() as db:
            mappings = db.execute(
                """SELECT openalex_id,watch_id,owned,active
                   FROM explore_scholar_watches WHERE scholar_id='A800'
                   ORDER BY openalex_id"""
            ).fetchall()
        self.assertEqual(len(mappings), 2)
        by_openalex = {r["openalex_id"]: r for r in mappings}
        self.assertEqual(by_openalex["A800"]["owned"], 0)
        self.assertEqual(by_openalex["A801"]["owned"], 1)
        self.assertEqual(by_openalex["A800"]["active"], 1)
        self.assertEqual(by_openalex["A801"]["active"], 1)

        # Re-saving and toggling watch reuses the owned row and can still
        # disable it without touching the independent subscription.
        self.ctx.explorer.post(
            {
                "action": "scholar_save",
                "author": {
                    "id": "A800",
                    "author_ids": ["A800", "A801"],
                    "name": "Alice",
                    "affiliation": "Test University",
                },
            }
        )
        on = self.ctx.explorer.post({"action": "scholar_list"})
        self.assertTrue(on["scholars"][0]["watching"])
        rows = {
            r["openalex_id"]: r
            for r in self.ctx.db.list_watch_authors(enabled_only=False)
        }
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows["A800"]["id"], independent_id)
        self.assertEqual(rows["A800"]["enabled"], 1)
        self.assertEqual(rows["A801"]["id"], owned_row_id)
        self.assertEqual(rows["A801"]["enabled"], 1)
        off = self.ctx.explorer.post(
            {"action": "scholar_watch", "author_id": "A800", "enabled": False}
        )
        self.assertFalse(off["scholars"][0]["watching"])
        rows = {
            r["openalex_id"]: r
            for r in self.ctx.db.list_watch_authors(enabled_only=False)
        }
        self.assertEqual(rows["A800"]["enabled"], 1)
        self.assertEqual(rows["A801"]["enabled"], 0)
        self.assertEqual(rows["A899"]["enabled"], 1)

    def test_topic_domain_aliases_concept_grouping_and_early_unknown_chinese(self):
        md = author_filters.translate_topic("分子动力学模拟")
        self.assertEqual(md["query"], "molecular dynamics simulation")
        self.assertEqual(
            [c["label"] for c in md["concepts"]], ["molecular dynamics simulation"]
        )
        md_papers = [
            {"title": "Molecular Dynamics of Epoxy", "abstract": ""},
            {"title": "MD simulations of epoxy", "abstract": ""},
            {"title": "Molecular only study", "abstract": ""},
        ]
        kept, meta = author_filters.apply_topic_filter(md_papers, md, {})
        self.assertEqual(
            {p["title"] for p in kept},
            {"Molecular Dynamics of Epoxy", "MD simulations of epoxy"},
        )
        self.assertEqual(meta["matched"], 2)

        gas = author_filters.translate_topic("MOF 气体吸附与分离")
        self.assertEqual(
            {c["label"] for c in gas["concepts"]},
            {"metal organic framework", "gas adsorption separation"},
        )
        gas_terms = next(
            c["terms"]
            for c in gas["concepts"]
            if c["label"] == "gas adsorption separation"
        )
        for alias in ("gas separation", "adsorption separation", "CO2 capture"):
            self.assertIn(alias, gas_terms)
        gas_papers = [
            {"title": "Metal-organic frameworks for gas separation", "abstract": ""},
            {"title": "MOF membranes for CO2 capture", "abstract": ""},
            {"title": "MOF-based adsorbents for adsorption separation", "abstract": ""},
            {"title": "MOFs for catalysis", "abstract": ""},
        ]
        kept, meta = author_filters.apply_topic_filter(gas_papers, gas, {})
        self.assertEqual(
            {p["title"] for p in kept},
            {
                "Metal-organic frameworks for gas separation",
                "MOF membranes for CO2 capture",
                "MOF-based adsorbents for adsorption separation",
            },
        )
        self.assertEqual(meta["matched"], 3)

        protein = author_filters.translate_topic("蛋白质结构预测")
        self.assertEqual(protein["query"], "protein structure prediction")
        self.assertEqual(
            [c["label"] for c in protein["concepts"]],
            ["protein structure prediction"],
        )
        structure = author_filters.translate_topic("结构预测")
        self.assertEqual(structure["query"], "structure prediction")
        self.assertEqual(
            [c["label"] for c in structure["concepts"]],
            ["structure prediction"],
        )
        kept, _meta = author_filters.apply_topic_filter(
            [
                {
                    "title": "Deep learning for protein structure prediction",
                    "abstract": "",
                },
                {
                    "title": "Protein structure determination by cryo-EM",
                    "abstract": "",
                },
            ],
            protein,
            {},
        )
        self.assertEqual(
            [p["title"] for p in kept],
            ["Deep learning for protein structure prediction"],
        )
        plural = author_filters.translate_topic("metal-organic frameworks")
        self.assertEqual(
            [c["label"] for c in plural["concepts"]],
            ["metal organic framework"],
        )

        with self.assertRaisesRegex(ValueError, "无法本地转换") as ctx:
            params_for(
                {
                    "mode": "sentence",
                    "query": "Dingguo Xu",
                    "author_id": "A123",
                    "author_topic": "量子纠缠",
                }
            )
        self.assertIn("英文", str(ctx.exception))
        with patch("integrations.openalex._get", side_effect=AssertionError("network")), \
                patch("core.explore_ai._complete", side_effect=AssertionError("model")):
            with self.assertRaisesRegex(ValueError, "无法本地转换") as create_ctx:
                self.ctx.explorer.post(
                    {
                        "action": "create",
                        "mode": "sentence",
                        "agent": False,
                        "sources": ["openalex"],
                        "query": "四川大学 徐定国 量子纠缠",
                        "author_id": "A123",
                        "author_topic": "量子纠缠",
                    }
                )
        self.assertIn("英文", str(create_ctx.exception))
        self.assertEqual(self.count_explorations(), 0)

    def test_frontend_author_payload_create_update_continue_effects(self):
        def paper_work(
            i,
            title,
            *,
            journal="Journal of Tests",
            issns=("1234-5678",),
        ):
            return work(
                i,
                title,
                [
                    authorship("A123", "Dingguo Xu", "first", True, "Other University"),
                    authorship("A999", "Bob", "middle", False, "Other University"),
                ],
                year=2024,
                journal=journal,
                issns=list(issns),
                abstract="Generic abstract.",
                kind="article",
            )

        raw1 = paper_work(1, "Molecular Dynamics of Epoxy")
        raw2 = paper_work(2, "MD simulations of epoxy")
        raw_bad = paper_work(3, "Molecular only study")
        raw_wrong_journal = paper_work(
            4,
            "Molecular Dynamics in other venue",
            journal="Outside Journal",
            issns=("7777-6666",),
        )
        raw_low_rank = paper_work(
            5,
            "Molecular Dynamics in low rank",
            journal="Other Journal",
            issns=("9999-8888",),
        )
        pages = {
            "*": {
                "results": [raw1, raw_bad, raw_wrong_journal, raw_low_rank],
                "meta": {"count": 5, "next_cursor": "c2"},
            },
            "c2": {
                "results": [raw2],
                "meta": {"count": 5, "next_cursor": None},
            },
        }
        csv_path = self.path.with_name("cas2025.csv")
        csv_path.write_text(
            "name,cas,quartile,if,top,issn\n"
            "Journal of Tests,1,Q1,10.5,1,1234-5678\n"
            "Other Journal,3,Q3,1.2,0,9999-8888\n",
            encoding="utf-8",
        )
        resolved_scope = {
            "issns": ["1234-5678", "9999-8888"],
            "issn_set": {"1234-5678", "9999-8888"},
            "names": set(),
            "warnings": [],
            "count": 2,
            "ids": {"1234-5678", "9999-8888"},
        }
        payload = {
            "action": "create",
            "mode": "sentence",
            "agent": False,
            "query": "四川大学 徐定国 分子动力学模拟",
            "sources": ["openalex"],
            "author_id": "A123",
            "author_ids": ["A123", "A456"],
            "author_name": "Dingguo Xu",
            "author_role": "any",
            "author_cas": [1],
            "author_jcr": ["Q1"],
            "author_topic": "分子动力学模拟",
            "coauthor_ids": ["A999"],
            "coauthor_name": "Bob",
            "year_from": 2020,
            "year_to": 2025,
            "type": "article",
            "journal_scope": {"ids": ["1234-5678", "9999-8888"]},
            "limit": 50,
            "pause_every": 1,
            "pause_seconds": 0,
            "deep": True,
            "prefer_recent": True,
            "sort_preference": "recent",
            "local_embedding": True,
            "embedding_model": explore_embeddings.MINI,
        }
        similarity_calls = []

        def fake_similarities(query, papers, cancel=None, *, model=None):
            similarity_calls.append((query, [p["title"] for p in papers], model))
            return (
                [0.9 for _ in papers],
                {"model": "fake-encoder", "device": "cpu", "cache_hits": 0},
            )

        rank_params_seen = []
        original_rank = explore_prescreen.rank_candidates

        def wrapped_rank(papers, rule, params, **kwargs):
            rank_params_seen.append(dict(params))
            return original_rank(papers, rule, params, **kwargs)

        expected_fields = {
            "mode": "sentence",
            "agent": False,
            "query": "四川大学 徐定国 分子动力学模拟",
            "sources": ["openalex"],
            "author_id": "A123",
            "author_ids": ["A123", "A456"],
            "author_role": "any",
            "author_cas": [1],
            "author_jcr": ["Q1"],
            "author_topic": "分子动力学模拟",
            "coauthor_ids": ["A999"],
            "coauthor_name": "Bob",
            "year_from": 2020,
            "year_to": 2025,
            "type": "article",
            "journal_scope": {"ids": ["1234-5678", "9999-8888"]},
            "limit": 50,
            "deep": True,
            "prefer_recent": True,
            "sort_preference": "recent",
            "local_embedding": True,
            "embedding_model": explore_embeddings.MINI,
            "author_institution": "",
        }
        plan_fields = (
            "author_id",
            "author_ids",
            "author_role",
            "author_cas",
            "author_jcr",
            "author_topic",
            "coauthor_ids",
            "coauthor_name",
            "year_from",
            "year_to",
            "type",
            "journal_scope",
            "local_embedding",
            "embedding_model",
            "sort_preference",
            "prefer_recent",
            "deep",
            "limit",
        )

        def check_state(data, *, papers):
            item = data["item"]
            for key, value in expected_fields.items():
                self.assertEqual(item[key], value, key)
            stored = json.loads(item["keywords"])
            for key in plan_fields:
                expected = item[key]
                if key == "author_role":
                    self.assertEqual(stored["role"], expected)
                else:
                    self.assertEqual(stored[key], expected, key)
            self.assertEqual({p["title"] for p in data["papers"]}, set(papers))
            for paper in data["papers"]:
                self.assertEqual(paper["author_status"], "confirmed")
                self.assertTrue(paper["author_topic_match"]["terms"])
                self.assertIsNotNone(
                    paper["author_topic_match"].get("embedding")
                )
                self.assertNotIn(
                    "署名机构：Sichuan University",
                    [c["label"] for c in paper["agent_checks"]],
                )
            filters = data["author_filters"]
            for key in (
                "author_id",
                "coauthor",
                "author_topic",
                "year",
                "type",
                "journal_scope",
                "author_cas",
                "author_jcr",
                "local_embedding",
            ):
                self.assertIn(key, filters["applied"])
            self.assertEqual(filters["topic_ranking"]["mode"], "local")
            self.assertIs(filters["topic_ranking"]["requested_local"], True)
            self.assertFalse(filters["topic_ranking"]["fallback_reason"])
            self.assertEqual(filters["excluded"]["journal_scope"], 1)
            self.assertEqual(filters["excluded"]["author_cas"], 1)
            self.assertEqual(filters["excluded"]["topic"], 1)

        with patch(
            "integrations.openalex._get",
            side_effect=lambda path, params, **kw: pages[params["cursor"]],
        ), patch(
            "core.author_filters.explore_scope.resolve_scope",
            return_value=resolved_scope,
        ), patch(
            "core.explore_embeddings.similarities",
            side_effect=fake_similarities,
        ), patch(
            "core.explore_prescreen.rank_candidates",
            side_effect=wrapped_rank,
        ), patch(
            "core.explore_intent.plan", side_effect=AssertionError("model")
        ), patch(
            "core.explore_ai._complete", side_effect=AssertionError("model")
        ), patch(
            "core.explore_search.search", side_effect=AssertionError("search")
        ):
            created = self.ctx.explorer.post(payload)
            created_data = self.wait_ready(created["id"])
            self.assertTrue(created_data["has_more"])
            self.assertEqual(created_data["paused_reason"], "checkpoint_count")
            check_state(created_data, papers=["Molecular Dynamics of Epoxy"])

            self.ctx.explorer.post(
                {"action": "update", "id": created["id"]}
            )
            updated = self.wait_ready(created["id"])
            self.assertEqual(updated["version"], 2)
            check_state(updated, papers=["Molecular Dynamics of Epoxy"])

            self.ctx.explorer.post(
                {
                    "action": "continue",
                    "id": created["id"],
                    "version": updated["version"],
                    "pause_every": 0,
                }
            )
            continued = self.wait_ready(created["id"])
            self.assertEqual(continued["version"], 2)
            check_state(
                continued,
                papers=["Molecular Dynamics of Epoxy", "MD simulations of epoxy"],
            )
            self.assertEqual(continued["author_filters"]["scanned"], 5)

        self.assertGreaterEqual(len(similarity_calls), 3)
        for query, _titles, model in similarity_calls:
            self.assertEqual(query, "molecular dynamics simulation")
            self.assertEqual(model, explore_embeddings.MINI)
        self.assertTrue(rank_params_seen)
        for params in rank_params_seen:
            self.assertIs(params["local_embedding"], True)
            self.assertEqual(params["embedding_model"], explore_embeddings.MINI)
            self.assertEqual(params["sort_preference"], "recent")
            self.assertIs(params["prefer_recent"], True)


if __name__ == "__main__":
    unittest.main()
