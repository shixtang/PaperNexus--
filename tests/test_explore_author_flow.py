"""Author-direct and adaptive-plan exploration flows with mocked sources."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import author_search, explore_intent
from core.db import Database
from core.explorer import Explorer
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


def work(i, title, authorships, year=2024):
    return {
        "id": f"https://openalex.org/W{i}",
        "doi": f"https://doi.org/10.5555/a{i}",
        "title": title,
        "publication_year": year,
        "abstract_inverted_index": abstract_index(
            "This study reports catalysis and separation evidence for the target author."
        ),
        "authorships": authorships,
        "primary_location": {"source": {"display_name": "Journal of Tests"}},
        "cited_by_count": 3,
        "open_access": {"is_oa": True},
        "type": "article",
    }


class AuthorFlowTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "lib.db"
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

    def test_adaptive_plan_and_author_lookup(self):
        topic_plan = json.dumps(
            {
                "queries": ["MOF ethane ethylene separation"],
                "concepts": [
                    {"label": "MOF", "terms": ["metal organic framework", "MOF"]}
                ],
                "exclude": ["review"],
                "criteria": [
                    {
                        "label": "计算主导",
                        "kind": "must",
                        "terms": ["computational", "DFT"],
                    },
                    {"label": "排除综述", "kind": "exclude", "terms": ["review"]},
                ],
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
            },
            ensure_ascii=False,
        )
        author_only_plan = json.dumps(
            {
                "queries": [],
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
                "author_name": "Dingguo Xu",
                "institution": "Sichuan University",
                "role": "corresponding",
            },
            ensure_ascii=False,
        )
        with patch(
            "core.explore_ai._complete", side_effect=[topic_plan, author_only_plan]
        ) as complete:
            result = self.ctx.explorer.post(
                {"action": "adaptive_plan", "query": "计算主导的 MOF 乙烷乙烯分离"}
            )
            author_result = self.ctx.explorer.post(
                {"action": "adaptive_plan", "query": "四川大学 Dingguo Xu 通讯论文"}
            )
        self.assertEqual(complete.call_count, 2)
        self.assertEqual(complete.call_args_list[0].args[2]["request"], "计算主导的 MOF 乙烷乙烯分离")
        self.assertIn("自适应探索计划", complete.call_args_list[0].args[1])
        plan_out = result["plan"]
        self.assertEqual(plan_out["queries"], ["MOF ethane ethylene separation"])
        self.assertEqual(
            [c["kind"] for c in plan_out["criteria"]], ["must", "exclude"]
        )
        self.assertEqual(plan_out["author_name"], "")
        self.assertEqual(plan_out["institution"], "")
        self.assertEqual(plan_out["role"], "any")
        author_out = author_result["plan"]
        self.assertEqual(author_out["queries"], [])
        self.assertEqual(author_out["concepts"], [])
        self.assertEqual(author_out["author_name"], "Dingguo Xu")
        self.assertEqual(author_out["institution"], "Sichuan University")
        self.assertEqual(author_out["role"], "corresponding")

        author_payload = {
            "results": [
                {
                    "id": "https://openalex.org/A123",
                    "display_name": "Dingguo Xu",
                    "orcid": "https://orcid.org/0000-0002-1234-5678",
                    "works_count": 120,
                    "last_known_institutions": [
                        {"display_name": "Sichuan University"}
                    ],
                    "affiliations": [
                        {"institution": {"display_name": "Sichuan University"}}
                    ],
                }
            ]
        }
        with patch("integrations.openalex._get", return_value=author_payload) as get:
            result = self.ctx.explorer.post(
                {"action": "author_lookup", "query": "Dingguo Xu"}
            )
        self.assertEqual(get.call_args.args[0], "/authors")
        self.assertEqual(
            result["authors"],
            [
                {
                    "id": "A123",
                    "name": "Dingguo Xu",
                    "orcid": "0000-0002-1234-5678",
                    "affiliation": "Sichuan University",
                    "works_count": 120,
                }
            ],
        )

    def test_unconfirmed_author_plan_does_not_fall_into_keyword_search(self):
        plan = {
            "queries": ["Dingguo Xu corresponding"],
            "concepts": [],
            "exclude": [],
            "criteria": [],
            "author_name": "Dingguo Xu",
            "institution": "Sichuan University",
            "role": "corresponding",
            "year_from": 0,
            "year_to": 0,
            "type": "",
            "cas": [],
            "jcr": [],
            "scu": [],
            "top": False,
            "limit": 0,
            "note": "",
            "model": "mock",
        }
        with patch("core.explore_search.search") as search:
            with self.assertRaisesRegex(ValueError, "确认作者"):
                self.ctx.explorer.post(
                    {
                        "action": "create",
                        "mode": "sentence",
                        "agent": True,
                        "query": "四川大学 Dingguo Xu 通讯论文",
                        "adaptive_plan": plan,
                    }
                )
        search.assert_not_called()
        with self.ctx.explorer.connection() as db:
            self.assertEqual(
                db.execute("select count(*) from explorations").fetchone()[0], 0
            )

    def test_author_direct_flow_evidence_pagination_reload_and_update(self):
        missing_role_flag = authorship("A123", "Dingguo Xu", "first", False)
        missing_role_flag.pop("is_corresponding")
        old_work = work(
            7,
            "Old work outside requested year range",
            [authorship("A123", "Dingguo Xu", "first", True)],
            2019,
        )
        review_work = work(
            6,
            "Review article excluded by type filter",
            [authorship("A123", "Dingguo Xu", "first", True)],
            2024,
        )
        review_work["type"] = "review"
        pages = {
            "*": {
                "results": [
                    work(
                        1,
                        "Unrelated title about porous crystals",
                        [authorship("A123", "Dingguo Xu", "first", True)],
                        2024,
                    ),
                    old_work,
                    review_work,
                ],
                "meta": {"count": 3, "next_cursor": "cursor-2"},
            },
            "cursor-2": {
                "results": [
                    work(
                        2,
                        "Second paper where another author is corresponding",
                        [
                            authorship("A999", "Other Author", "first", True),
                            authorship("A123", "Dingguo Xu", "last", False),
                        ],
                        2023,
                    ),
                    work(
                        3,
                        "Third paper without author identifiers",
                        [
                            {
                                "author": {"display_name": "Dingguo Xu"},
                                "author_position": "middle",
                                "institutions": [],
                            }
                        ],
                        2022,
                    ),
                    work(
                        4,
                        "Fourth paper with known ID but missing corresponding flag",
                        [missing_role_flag],
                        2022,
                    ),
                ],
                "meta": {"count": 3, "next_cursor": None},
            },
        }

        def fake_get(path, params, **kwargs):
            self.assertEqual(path, "/works")
            self.assertIn("author.id:A123", params["filter"])
            self.assertIn("from_publication_date:2020-01-01", params["filter"])
            self.assertIn("to_publication_date:2025-12-31", params["filter"])
            self.assertIn("cursor", params)
            return pages[params["cursor"]]

        with patch("integrations.openalex._get", side_effect=fake_get) as get, \
                patch("core.explore_intent.plan") as plan, \
                patch("core.explore_search.search") as search:
            created = self.ctx.explorer.post(
                {
                    "action": "create",
                    "mode": "sentence",
                    "agent": False,
                    "query": "四川大学 Dingguo Xu 通讯论文",
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_role": "corresponding",
                    "author_institution": "Sichuan University",
                    "sources": ["openalex"],
                    "year_from": 2020,
                    "year_to": 2025,
                    "type": "article",
                }
            )
            data = self.wait_ready(created["id"])
        plan.assert_not_called()
        search.assert_not_called()
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args_list[0].args[1]["cursor"], "*")
        self.assertEqual(get.call_args_list[1].args[1]["cursor"], "cursor-2")
        stored_plan = json.loads(data["item"]["keywords"])
        self.assertEqual(stored_plan["author_id"], "A123")
        self.assertEqual(stored_plan["author_name"], "Dingguo Xu")
        self.assertEqual(stored_plan["role"], "corresponding")
        self.assertEqual(
            {p["doi"] for p in data["papers"]},
            {"10.5555/a1", "10.5555/a3", "10.5555/a4"},
        )
        by_doi = {p["doi"]: p for p in data["papers"]}
        self.assertNotIn("10.5555/a2", by_doi)
        self.assertNotIn("10.5555/a6", by_doi)
        self.assertNotIn("10.5555/a7", by_doi)
        first = by_doi["10.5555/a1"]
        self.assertEqual(first["author_status"], "confirmed")
        self.assertEqual(first["author_items"][0]["id"], "A123")
        checks = {c["label"]: c for c in first["agent_checks"]}
        self.assertEqual(checks["通讯作者"]["status"], "met")
        self.assertEqual(checks["署名机构：Sichuan University"]["status"], "met")
        self.assertTrue(checks["通讯作者"]["evidence"])
        third = by_doi["10.5555/a3"]
        self.assertEqual(third["author_status"], "unknown")
        third_checks = {c["label"]: c for c in third["agent_checks"]}
        self.assertEqual(third_checks["通讯作者"]["status"], "unknown")
        self.assertIn("无法确认", third_checks["作者身份：Dingguo Xu"]["evidence"])
        fourth = by_doi["10.5555/a4"]
        self.assertEqual(fourth["author_status"], "unknown")
        fourth_checks = {c["label"]: c for c in fourth["agent_checks"]}
        self.assertEqual(fourth_checks["作者身份：Dingguo Xu"]["status"], "met")
        self.assertEqual(fourth_checks["通讯作者"]["status"], "unknown")
        # No title keyword screening: unrelated title remains in results.
        self.assertIn("Unrelated title about porous crystals", [p["title"] for p in data["papers"]])

        # Reload a fresh Explorer from the same database: plan and checks persist.
        self.ctx.explorer = Explorer(self.ctx)
        reloaded = self.ctx.explorer.read(created["id"])
        self.assertEqual(json.loads(reloaded["item"]["keywords"])["author_id"], "A123")
        self.assertEqual(
            {p["doi"]: p["author_status"] for p in reloaded["papers"]},
            {"10.5555/a1": "confirmed", "10.5555/a3": "unknown", "10.5555/a4": "unknown"},
        )
        self.assertTrue(all(p.get("agent_checks") for p in reloaded["papers"]))

        # Update replays the stored author plan without model or keyword fallback.
        pages["*"]["meta"]["next_cursor"] = None
        pages["*"]["results"].append(
            work(
                5,
                "New work from author",
                [authorship("A123", "Dingguo Xu", "first", True)],
                2025,
            )
        )
        with patch("integrations.openalex._get", side_effect=fake_get), \
                patch("core.explore_intent.plan", side_effect=AssertionError("no AI")), \
                patch("core.explore_search.search", side_effect=AssertionError("no keyword")):
            self.ctx.explorer.post({"action": "update", "id": created["id"]})
            updated = self.wait_ready(created["id"])
        self.assertEqual(updated["version"], 2)
        self.assertEqual(
            {p["doi"] for p in updated["papers"]}, {"10.5555/a1", "10.5555/a5"}
        )
        self.assertTrue(
            next(p for p in updated["papers"] if p["doi"] == "10.5555/a5")["new"]
        )
        self.assertEqual(json.loads(updated["item"]["keywords"])["author_id"], "A123")

    def test_adaptive_agent_first_run_counts_preview_model_call(self):
        plan = {
            "queries": ["MOF ethane ethylene separation"],
            "concepts": [
                {"label": "MOF", "terms": ["metal organic framework", "MOF"]}
            ],
            "exclude": [],
            "criteria": [
                {"label": "计算主导", "kind": "must", "terms": ["computational"]}
            ],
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
        seen_planned = []

        def fake_agent(params, rule, config, db_path=None, planned=False, **kwargs):
            seen_planned.append(planned)
            return {
                "papers": [],
                "total": 0,
                "matched": 0,
                "intent": rule,
                "warnings": [],
                "queries": [],
                "agent": {"budget": {"model_calls": 1 if planned else 0}},
            }

        with patch("core.explore_agent.run", side_effect=fake_agent), \
                patch("core.explore_intent.plan", side_effect=AssertionError("no planner")), \
                patch("core.explore_search.search", side_effect=AssertionError("no keyword")):
            created = self.ctx.explorer.post(
                {
                    "action": "create",
                    "mode": "sentence",
                    "agent": True,
                    "query": "计算主导的 MOF 乙烷乙烯分离",
                    "adaptive_plan": plan,
                }
            )
            self.wait_ready(created["id"])
            self.ctx.explorer.post({"action": "update", "id": created["id"]})
            self.wait_ready(created["id"])
        self.assertEqual(seen_planned, [True, False])

    def test_unjudged_papers_get_no_keyword_checks(self):
        plan = {
            "queries": ["MOF separation"],
            "concepts": [{"label": "MOF", "terms": ["MOF"]}],
            "exclude": [],
            "criteria": [
                {"label": "计算主导", "kind": "must", "terms": ["computational"]}
            ],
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
        paper = {
            "doi": "10.5555/k1",
            "title": "MOF separation",
            "abstract": "This study reports catalysis and separation evidence.",
            "year": 2024,
            "sources": ["openalex"],
        }
        with patch("core.explore_search.search", return_value={
            "papers": [dict(paper)], "total": 1, "queries": [], "warnings": [],
        }):
            created = self.ctx.explorer.post(
                {
                    "action": "create",
                    "mode": "sentence",
                    "agent": False,
                    "query": "MOF separation",
                    "adaptive_plan": plan,
                }
            )
            data = self.wait_ready(created["id"])
        self.assertEqual(len(data["papers"]), 1)
        self.assertFalse(data["papers"][0].get("agent_checks"))

    def test_author_pagination_pause_continue_and_failure_warning(self):
        raw = [
            work(1, "First", [authorship("A123", "Dingguo Xu", "first", True)]),
            work(2, "Second", [authorship("A123", "Dingguo Xu", "first", False)]),
        ]
        first = {"results": [raw[0]], "meta": {"count": 2, "next_cursor": "c2"}}
        second = {"results": [raw[1]], "meta": {"count": 2, "next_cursor": None}}
        with patch("integrations.openalex._get", side_effect=[first, second]):
            one = author_search.search_author(
                {
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_role": "any",
                    "pause_every": 1,
                    "sources": ["openalex"],
                },
                {"openalex": {"api_key": "project-key"}},
            )
        self.assertEqual(len(one["papers"]), 1)
        self.assertTrue(one["has_more"])
        self.assertEqual(one["paused_reason"], "checkpoint_count")
        self.assertEqual(one["pagination"]["openalex-author"]["cursor"], "c2")
        with patch("integrations.openalex._get", return_value=second):
            two = author_search.search_author(
                {
                    "author_id": "A123",
                    "author_name": "Dingguo Xu",
                    "author_role": "any",
                    "pause_every": 1,
                    "sources": ["openalex"],
                },
                {"openalex": {"api_key": "project-key"}},
                resume_state={
                    "cursors": one["pagination"],
                    "existing_keys": {"10.5555/a1"},
                    "existing_count": 1,
                },
            )
        self.assertEqual([p["doi"] for p in two["papers"]], ["10.5555/a2"])
        self.assertFalse(two["has_more"])

        page1 = {"results": [raw[0]], "meta": {"count": 2, "next_cursor": "c2"}}
        with patch(
            "integrations.openalex._get",
            side_effect=[page1, RuntimeError("HTTP 503")],
        ):
            partial = author_search.search_author(
                {"author_id": "A123", "author_name": "Dingguo Xu", "sources": ["openalex"]},
                {"openalex": {"api_key": "project-key"}},
            )
        self.assertEqual(len(partial["papers"]), 1)
        self.assertTrue(partial["warnings"])
        self.assertIn("覆盖", partial["warnings"][0])
        self.assertFalse(partial["has_more"])

    def test_author_lookup_groups_same_orcid_history_and_keeps_others_distinct(self):
        long_history = [
            {"institution": {"display_name": f"Lab {i}"}} for i in range(6)
        ] + [
            {"institution": {"display_name": "Historical Institute"}}
        ]
        payload = {
            "results": [
                {
                    "id": "https://openalex.org/A10",
                    "display_name": "Dingguo Xu",
                    "orcid": "https://orcid.org/0000-0002-1234-5678",
                    "works_count": 50,
                    "last_known_institutions": [
                        {"display_name": "Sichuan University"}
                    ],
                    "affiliations": long_history,
                },
                {
                    "id": "https://openalex.org/A20",
                    "display_name": "Dingguo Xu",
                    "orcid": "0000-0002-1234-5678",
                    "works_count": 90,
                    "last_known_institutions": [
                        {"display_name": "Old University"}
                    ],
                    "affiliations": [
                        {"institution": {"display_name": "Old University"}},
                        {"institution": {"display_name": "Sichuan University"}},
                    ],
                },
                {
                    "id": "https://openalex.org/A30",
                    "display_name": "Dingguo Xu",
                    "orcid": "0000-0002-9999-8888",
                    "works_count": 30,
                    "last_known_institutions": [
                        {"display_name": "Sichuan University"}
                    ],
                    "affiliations": [],
                },
                {
                    "id": "https://openalex.org/A40",
                    "display_name": "Dingguo Xu",
                    "orcid": None,
                    "works_count": 10,
                    "last_known_institutions": [
                        {"display_name": "Sichuan University"}
                    ],
                    "affiliations": [],
                },
            ]
        }
        with patch("integrations.openalex._get", return_value=payload):
            result = self.ctx.explorer.post(
                {
                    "action": "author_lookup",
                    "query": "Dingguo Xu",
                    "institution": "Historical Institute",
                }
            )
        authors = result["authors"]
        self.assertEqual(len(authors), 3)
        primary = authors[0]
        self.assertEqual(primary["id"], "A20")
        self.assertEqual(primary["works_count"], 90)
        self.assertEqual(primary["author_ids"], ["A20", "A10"])
        self.assertIn("Historical Institute", primary["affiliations"])
        self.assertIn("Old University", primary["affiliations"])
        self.assertEqual(
            {a["id"] for a in authors}, {"A20", "A30", "A40"}
        )
        self.assertNotIn("author_ids", next(a for a in authors if a["id"] == "A30"))

    def test_multi_author_ids_combined_filter_same_record_evidence_and_dedupe(self):
        missing_flag = authorship("A123", "Dingguo Xu", "first", False)
        missing_flag.pop("is_corresponding")
        first = work(
            1,
            "Confirmed via first profile",
            [
                authorship("A123", "Dingguo Xu", "first", True, "Sichuan University"),
                authorship("A456", "Dingguo Xu", "last", False, "Other University"),
            ],
        )
        mixed = work(
            2,
            "Role and institution belong to different authors",
            [
                authorship("A123", "Dingguo Xu", "first", True, "Other University"),
                authorship("A456", "Dingguo Xu", "last", False, "Sichuan University"),
            ],
        )
        unknown = work(
            3,
            "Missing role flag remains unknown",
            [
                authorship("A123", "Dingguo Xu", "first", True, "Other University"),
                {
                    **authorship("A456", "Dingguo Xu", "last", False, "Sichuan University"),
                    "is_corresponding": None,
                },
            ],
        )
        unknown["authorships"][1].pop("is_corresponding")
        missing = work(
            4,
            "Missing corresponding field in normalized items",
            [missing_flag],
        )
        duplicate_doi = work(
            99,
            "Duplicate DOI should be removed",
            [
                authorship("A456", "Dingguo Xu", "first", True, "Sichuan University"),
            ],
        )
        duplicate_doi["doi"] = first["doi"]
        pages = {
            "*": {
                "results": [first, mixed, unknown, missing, duplicate_doi],
                "meta": {"count": 5, "next_cursor": None},
            }
        }

        def fake_get(path, params, **kwargs):
            self.assertEqual(path, "/works")
            self.assertIn("author.id:A123|A456", params["filter"])
            self.assertEqual(params["cursor"], "*")
            return pages[params["cursor"]]

        with patch("integrations.openalex._get", side_effect=fake_get):
            created = self.ctx.explorer.post(
                {
                    "action": "create",
                    "mode": "sentence",
                    "agent": False,
                    "query": "Dingguo Xu corresponding Sichuan University",
                    "author_id": "A123",
                    "author_ids": ["A123", "A456"],
                    "author_name": "Dingguo Xu",
                    "author_role": "corresponding",
                    "author_institution": "Sichuan University",
                    "sources": ["openalex"],
                }
            )
            data = self.wait_ready(created["id"])
        stored = json.loads(data["item"]["keywords"])
        self.assertEqual(stored["author_id"], "A123")
        self.assertEqual(stored["author_ids"], ["A123", "A456"])
        self.assertEqual(
            {p["doi"] for p in data["papers"]},
            {"10.5555/a1", "10.5555/a3", "10.5555/a4"},
        )
        by_doi = {p["doi"]: p for p in data["papers"]}
        self.assertEqual(by_doi["10.5555/a1"]["author_status"], "confirmed")
        self.assertNotIn("10.5555/a2", by_doi)
        self.assertEqual(by_doi["10.5555/a3"]["author_status"], "unknown")
        self.assertEqual(by_doi["10.5555/a4"]["author_status"], "unknown")
        self.assertIsNone(by_doi["10.5555/a4"]["author_items"][0]["corresponding"])

        # Reload from the same database preserves author_ids and combined plan.
        self.ctx.explorer = Explorer(self.ctx)
        reloaded = self.ctx.explorer.read(created["id"])
        self.assertEqual(
            json.loads(reloaded["item"]["keywords"])["author_ids"], ["A123", "A456"]
        )

    def test_multi_author_ids_persist_through_update_pause_continue_and_reject_injection(self):
        raw1 = work(
            1,
            "First multi profile work",
            [authorship("A123", "Dingguo Xu", "first", True)],
        )
        raw2 = work(
            2,
            "Second multi profile work",
            [authorship("A456", "Dingguo Xu", "first", True)],
        )
        page1 = {"results": [raw1], "meta": {"count": 2, "next_cursor": "c2"}}
        page2 = {"results": [raw2], "meta": {"count": 2, "next_cursor": None}}
        seen_filters = []

        def fake_get(path, params, **kwargs):
            self.assertEqual(path, "/works")
            seen_filters.append(params["filter"])
            return page1 if params["cursor"] == "*" else page2

        with patch("integrations.openalex._get", side_effect=fake_get):
            created = self.ctx.explorer.post(
                {
                    "action": "create",
                    "mode": "sentence",
                    "agent": False,
                    "query": "Dingguo Xu",
                    "author_id": "A123",
                    "author_ids": ["A123", "A456"],
                    "author_name": "Dingguo Xu",
                    "author_role": "any",
                    "pause_every": 1,
                    "sources": ["openalex"],
                }
            )
            paused = self.wait_ready(created["id"])
            self.assertTrue(paused["has_more"])
            self.assertEqual(
                json.loads(paused["item"]["keywords"])["author_ids"],
                ["A123", "A456"],
            )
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
                {"10.5555/a1", "10.5555/a2"},
            )
            self.assertEqual(
                json.loads(continued["item"]["keywords"])["author_ids"],
                ["A123", "A456"],
            )
            self.ctx.explorer.post({"action": "update", "id": created["id"]})
            updated = self.wait_ready(created["id"])
            self.assertEqual(updated["version"], 2)
            self.assertEqual(
                json.loads(updated["item"]["keywords"])["author_ids"],
                ["A123", "A456"],
            )
        self.assertTrue(seen_filters)
        self.assertTrue(
            all("author.id:A123|A456" in value for value in seen_filters)
        )

        with patch("integrations.openalex._get") as get:
            for bad in (
                "A123",
                ["A123", "A123"],
                ["A456", "A789"],
                ["A123", "A456,from_publication_date:2020"],
                ["A123", "A456|A789"],
                [f"A{i}" for i in range(1, 30)],
            ):
                with self.assertRaises(ValueError):
                    self.ctx.explorer.post(
                        {
                            "action": "create",
                            "mode": "sentence",
                            "agent": False,
                            "query": "Dingguo Xu",
                            "author_id": "A123",
                            "author_ids": bad,
                            "author_name": "Dingguo Xu",
                            "sources": ["openalex"],
                        }
                    )
            with self.assertRaises(ValueError):
                openalex.get_author_works_page("A1|A2")
            with self.assertRaises(ValueError):
                author_search.search_author(
                    {"author_id": "A123", "author_ids": ["A456"]},
                    {"openalex": {"api_key": "k"}},
                )
        get.assert_not_called()

    def test_cancel_author_search(self):
        import threading

        cancel = threading.Event()
        cancel.set()
        with patch("integrations.openalex._get") as get:
            result = author_search.search_author(
                {"author_id": "A123", "author_name": "Dingguo Xu"},
                {"openalex": {"api_key": "k"}},
                cancel=cancel,
            )
        get.assert_not_called()
        self.assertEqual(result["paused_reason"], "stopped")
        self.assertTrue(result["has_more"])
        self.assertEqual(result["papers"], [])


if __name__ == "__main__":
    unittest.main()
