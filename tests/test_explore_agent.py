"""Mocked regressions for the opt-in sentence-mode research agent."""

import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import explore_agent, explore_intent, explore_search
from core.db import Database
from core.explorer import Explorer, params_for


def make_rule(**overrides):
    rule = dict(
        queries=["epoxy diffusion", "epoxy water diffusion"],
        concepts=[dict(label="环氧树脂", terms=["epoxy"])],
        exclude=[],
        year_from=0,
        year_to=0,
        type="",
        cas=[],
        jcr=[],
        scu=[],
        top=False,
        limit=50,
        note="",
    )
    rule.update(overrides)
    return rule


def make_paper(doi, title, abstract="", year=2023, score=5, **extra):
    paper = dict(
        doi=doi,
        title=title,
        abstract=abstract,
        year=year,
        journal="Journal A",
        type="article",
        score=score,
        sources=["openalex"],
    )
    paper.update(extra)
    return paper


def work(i, title, year=2023, doi=None, refs=()):
    return dict(
        id=f"https://openalex.org/W{i}",
        doi=f"https://doi.org/{doi or f'10.5555/w{i}'}",
        title=title,
        publication_year=year,
        primary_location={"source": {"display_name": "Journal A", "issn": []}},
        referenced_works=list(refs),
        related_works=[],
    )


class AgentGuardTests(unittest.TestCase):
    def test_params_agent_validation_and_skill(self):
        self.assertIs(params_for(dict(mode="keyword", query="mof"))["agent"], False)
        p = params_for(dict(mode="sentence", query="环氧树脂微观扩散机理", agent=True))
        self.assertIs(p["agent"], True)
        self.assertIs(p["deep"], False)
        self.assertIs(
            params_for(dict(mode="sentence", query="q", agent=True, deep=True))["deep"],
            True,
        )
        for data in (
            dict(mode="sentence", query="q", agent="yes"),
            dict(mode="sentence", query="q", agent=1),
            dict(mode="keyword", query="q", agent=True),
            dict(mode="research", query="q", agent=True),
        ):
            with self.assertRaises(ValueError):
                params_for(data)
        p = params_for(
            dict(mode="keyword", query="q", internal_seed={"doi": "10.1/x"})
        )
        self.assertNotIn("internal_seed", p)
        skill = explore_agent.load_skill()
        self.assertIn("环氧树脂", skill)
        self.assertIn("water", skill)
        self.assertIn("uncertain", skill)
        self.assertTrue((Path(explore_agent.__file__).parent / "research" / "SKILL.md").is_file())

    def test_separate_instructions_and_missing_abstract(self):
        skill = explore_agent.load_skill()
        self.assertNotIn("seed_id", explore_agent._judge_instruction(skill))
        self.assertNotIn("seed_id", explore_agent.planning_guidance())
        result = explore_agent._judge_one(
            {"title": "Epoxy diffusion"}, {"tier": "irrelevant", "reason": "无摘要"}
        )
        self.assertEqual(result["tier"], "uncertain")

    def test_tracking_disabled_for_agent(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "lib.db"
        ctx = SimpleNamespace(
            db_path=path,
            db=Database(str(path)),
            api_token="t",
            config={
                "web": {"readonly": False},
                "llm": {
                    "provider": "mock",
                    "mock": {
                        "model": "mock-model",
                        "base_url": "http://localhost",
                        "api_key": "fake-key",
                    },
                },
            },
        )
        self.addCleanup(ctx.db.close)
        explorer = Explorer(ctx)
        ctx.explorer = explorer
        paper = make_paper("10.5555/one", "Water diffusion in epoxy", "Water diffusion evidence.")
        rule = make_rule(queries=["epoxy diffusion"], limit=5)

        def fake_search(params):
            return {
                "papers": [copy.deepcopy(paper)],
                "pool": [copy.deepcopy(paper)],
                "total": 1,
                "queries": [],
                "warnings": [],
            }

        def fake_complete(config, instruction, payload, limit=4096):
            if "candidates" in payload:
                return json.dumps(
                    [
                        {
                            "id": c["id"],
                            "tier": "high",
                            "reason": "直接相关",
                            "evidence": "Water diffusion evidence",
                        }
                        for c in payload["candidates"]
                    ],
                    ensure_ascii=False,
                )
            return json.dumps({"action": "finish", "reason": "完成"}, ensure_ascii=False)

        with patch("core.explore_intent.plan", return_value=rule) as plan, \
                patch("core.explore_search.search", side_effect=fake_search) as search, \
                patch("core.explore_ai._complete", side_effect=fake_complete):
            eid = explorer.launch(dict(mode="sentence", query="环氧树脂微观扩散机理", agent=True))["id"]
            for _ in range(500):
                detail = explorer.read(eid)
                if detail["item"]["status"] != "running":
                    break
                time.sleep(0.01)
            self.assertEqual(detail["item"]["status"], "ready")
            self.assertIs(detail["item"]["agent"], True)
            with self.assertRaisesRegex(ValueError, "自动追踪"):
                explorer.post(dict(action="edit", id=eid, interval=7))
            with self.assertRaisesRegex(ValueError, "自动追踪"):
                explorer.launch({}, eid, automatic=True)
            search.assert_called_once()
            plan.assert_called_once()
            with explorer.connection() as db:
                self.assertEqual(db.execute("select count(*) from articles").fetchone()[0], 0)


class AgentFlowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "lib.db"
        self.ctx = SimpleNamespace(
            db_path=self.path,
            db=Database(str(self.path)),
            api_token="t",
            config={
                "web": {"readonly": False},
                "llm": {
                    "provider": "mock",
                    "mock": {
                        "model": "mock-model",
                        "base_url": "http://localhost",
                        "api_key": "fake-key",
                    },
                },
            },
        )
        self.addCleanup(self.ctx.db.close)
        self.explorer = Explorer(self.ctx)
        self.ctx.explorer = self.explorer

    def wait(self, eid):
        for _ in range(500):
            detail = self.explorer.read(eid)
            if detail["item"]["status"] != "running":
                return detail
            time.sleep(0.01)
        self.fail("agent run stalled")

    def test_agent_flow_pool_evidence_uncertain_and_plan_reuse(self):
        rule = make_rule(year_from=2020, exclude=["review"], limit=10)
        pool = [
            make_paper(
                "10.5555/a1",
                "Water diffusion in epoxy resin",
                "Free volume controls water diffusion in epoxy networks.",
                year=2023,
                score=8,
            ),
            make_paper(
                "10.5555/a2",
                "Gas transport in epoxy",
                "Oxygen and moisture permeation mechanisms in epoxy coatings.",
                year=2022,
                score=7,
            ),
            make_paper("10.5555/a3", "Epoxy review", "review", year=2023, score=6),
            make_paper(
                "10.5555/a4",
                "Old water diffusion",
                "Old abstract.",
                year=2010,
                score=6,
            ),
            make_paper(
                "10.5555/a5",
                "No DOI title only epoxy diffusion",
                "",
                year=2023,
                score=5,
            ),
            make_paper(
                "10.5555/a6",
                "Moisture transport in polymer networks",
                "Segmental mobility governs moisture diffusion.",
                year=2024,
                score=6,
            ),
            make_paper(
                "10.5555/a7",
                "Epoxy moisture diffusion",
                "",
                year=2023,
                score=4,
            ),
            make_paper(
                "10.5555/a8",
                "Unrelated epoxy paper",
                "No relevant transport data.",
                year=2023,
                score=3,
            ),
        ]
        # a5 has a DOI in this helper; make it truly title-only.
        pool[4]["doi"] = ""
        search_calls = []
        complete_calls = []
        lookup_calls = []

        def fake_search(params):
            search_calls.append(copy.deepcopy(params))
            papers = copy.deepcopy(pool)
            return {
                "papers": papers,
                "pool": papers,
                "total": len(papers),
                "queries": ["openalex · 主题检索 · search=epoxy diffusion"],
                "warnings": ["Crossref 主题检索：HTTP 503"],
            }

        def fake_lookup(papers, config):
            lookup_calls.append([copy.deepcopy(p) for p in papers])
            return {
                "10.5555/a7": dict(
                    abstract="Recovered abstract about moisture and free volume.",
                    abstract_source="Crossref",
                    abstract_url="https://api.crossref.org/works/10.5555/a7",
                    oa_pdf="https://example.test/paper.pdf",
                    errors=[],
                )
            }

        def fake_complete(config, instruction, payload, limit=4096):
            complete_calls.append((instruction, payload))
            if "candidates" in payload:
                items = []
                for c in payload["candidates"]:
                    title = c["title"]
                    if title == "Water diffusion in epoxy resin":
                        items.append(
                            {
                                "id": c["id"],
                                "tier": "high",
                                "reason": "直接研究水在环氧树脂中的扩散",
                                "evidence": "Free volume controls water diffusion",
                            }
                        )
                    elif title == "Gas transport in epoxy":
                        items.append(
                            {
                                "id": c["id"],
                                "tier": "medium",
                                "reason": "涉及气体与水分渗透机理",
                                "evidence": "Oxygen and moisture permeation mechanisms",
                            }
                        )
                    elif title == "No DOI title only epoxy diffusion":
                        items.append(
                            {
                                "id": c["id"],
                                "tier": "high",
                                "reason": "标题相关",
                                "evidence": "No DOI title only epoxy diffusion",
                            }
                        )
                    elif title == "Moisture transport in polymer networks":
                        items.append(
                            {
                                "id": c["id"],
                                "tier": "medium",
                                "reason": "聚合物水分扩散机理",
                                "evidence": "Segmental mobility governs moisture diffusion",
                            }
                        )
                    elif title == "Epoxy moisture diffusion":
                        items.append(
                            {
                                "id": c["id"],
                                "tier": "high",
                                "reason": "摘要补查后证据明确",
                                "evidence": "moisture and free volume",
                            }
                        )
                    else:
                        items.append(
                            {
                                "id": c["id"],
                                "tier": "high",
                                "reason": "看似相关",
                                "evidence": "invented evidence not in source",
                            }
                        )
                return json.dumps(items, ensure_ascii=False)
            return json.dumps({"action": "finish", "reason": "证据已足够"}, ensure_ascii=False)

        with patch("core.explore_intent.plan", return_value=rule) as plan, \
                patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.abstract_sources.lookup", side_effect=fake_lookup) as lookup, \
                patch("core.explore_abstracts.europe_pmc", return_value={}) as epmc, \
                patch("core.explore_abstracts.openaire", return_value={}) as openaire, \
                patch("core.abstract_web.lookup") as web_lookup, \
                patch("core.explore_ai._complete", side_effect=fake_complete):
            eid = self.explorer.launch(
                dict(
                    mode="sentence",
                    query="环氧树脂微观扩散机理",
                    agent=True,
                    sources=["openalex", "crossref"],
                    journal_scope={"ids": ["1234-5678"]},
                )
            )["id"]
            detail = self.wait(eid)
            self.assertEqual(detail["item"]["status"], "ready")
            self.assertIs(detail["item"]["agent"], True)
            self.assertEqual(detail["agent"]["stop"], "finished")
            self.assertEqual(len(detail["agent"]["rounds"]), 1)
            self.assertEqual(detail["agent"]["rounds"][0]["candidates"], 6)
            self.assertEqual(detail["agent"]["rounds"][0]["high"], 2)
            self.assertEqual(detail["agent"]["rounds"][0]["medium"], 2)
            self.assertEqual(detail["agent"]["rounds"][0]["uncertain"], 2)
            self.assertEqual(detail["agent"]["failed"], 1)
            self.assertIn("Crossref 主题检索：HTTP 503", detail["warnings"])
            js = (Path(explore_agent.__file__).parents[1] / "static" / "js" / "explorer.js").read_text(encoding="utf-8")
            self.assertIn("智能体检索记录", js)
            # Explicit constraints reach the search; candidate pool is not concept-filtered or truncated.
            params = search_calls[0]
            self.assertIs(params["agent"], True)
            self.assertEqual(params["sources"], ["openalex", "crossref"])
            self.assertEqual(params["year_from"], 2020)
            self.assertEqual(params["journal_scope"], {"ids": ["1234-5678"]})
            self.assertEqual(params["keywords"], "epoxy diffusion")
            self.assertEqual(params["extra_queries"], ["epoxy water diffusion"])
            judged_titles = {
                c["title"]
                for c in complete_calls[0][1]["candidates"]
            }
            self.assertIn("Moisture transport in polymer networks", judged_titles)
            self.assertNotIn("Old water diffusion", judged_titles)
            self.assertNotIn("Epoxy review", judged_titles)
            # Abstract lookup is bounded to missing DOI abstracts and ignores PDF URLs.
            self.assertEqual(len(lookup_calls), 1)
            self.assertEqual([p["doi"] for p in lookup_calls[0]], ["10.5555/a7"])
            self.assertTrue(all("abstract" not in p or not p["abstract"] for p in lookup_calls[0]))
            # Judgment payload only carries local IDs and no DOI/URL.
            self.assertEqual(
                sorted(c["id"] for c in complete_calls[0][1]["candidates"]),
                [1, 2, 3, 4, 5, 6],
            )
            self.assertNotIn("doi", json.dumps(complete_calls[0][1]))
            # Recommended first (high then medium), uncertain distinct at the end.
            papers = detail["papers"]
            self.assertEqual(len(papers), 6)
            tiers = [p["agent_tier"] for p in papers]
            self.assertEqual(tiers, ["high", "high", "medium", "medium", "uncertain", "uncertain"])
            self.assertTrue(all(p["agent_verified"] for p in papers[:4]))
            self.assertTrue(all(not p["agent_verified"] for p in papers[4:]))
            self.assertNotIn("agent_error", papers[0])
            title_only = next(p for p in papers if p["title"].startswith("No DOI"))
            self.assertEqual(title_only["agent_tier"], "uncertain")
            self.assertIn("仅有标题", title_only["agent_reason"])
            fabricated = next(p for p in papers if p["title"] == "Unrelated epoxy paper")
            self.assertEqual(fabricated["agent_tier"], "uncertain")
            self.assertIn("核验", fabricated["agent_error"])
            recovered = next(p for p in papers if p["doi"] == "10.5555/a7")
            self.assertEqual(recovered["abstract_source"], "Crossref")
            self.assertNotIn("oa_pdf", recovered)
            # No raw prompt or credential is persisted.
            serialized = json.dumps(detail, ensure_ascii=False)
            self.assertNotIn("你是科研文献检索智能体", serialized)
            self.assertNotIn("fake-key", serialized)
            self.assertNotIn("instruction", serialized)
            with self.explorer.connection() as db:
                self.assertEqual(db.execute("select count(*) from articles").fetchone()[0], 0)
            # Manual update reuses the stored plan (no second plan call).
            self.explorer.launch({}, eid)
            updated = self.wait(eid)
            self.assertEqual(updated["item"]["status"], "ready")
            self.assertEqual(updated["version"], 2)
            plan.assert_called_once()
            self.assertIn("环氧树脂", plan.call_args.kwargs["guidance"])
            self.assertGreaterEqual(len(search_calls), 2)
            # The abstract persisted by the first agent round is reused from the
            # local cache on update; no second metadata/web lookup is needed.
            self.assertEqual(len(lookup_calls), 1)
            epmc.assert_not_called()
            openaire.assert_not_called()
            web_lookup.assert_not_called()
            with self.explorer.connection() as db:
                row = db.execute(
                    "SELECT original, source FROM explore_abstracts WHERE key=?",
                    ("10.5555/a7",),
                ).fetchone()
            self.assertEqual(row["original"], "Recovered abstract about moisture and free volume.")
            self.assertEqual(row["source"], "Crossref")

    def test_followup_search_dedup_and_max_rounds(self):
        rule = make_rule(queries=["epoxy diffusion"], limit=10)
        p1 = make_paper("10.5555/f1", "Water diffusion in epoxy", "Water diffusion evidence.", score=8)
        p2 = make_paper("10.5555/f2", "Moisture diffusion in epoxy", "Moisture diffusion evidence.", score=7)
        search_calls = []

        def fake_search(params):
            search_calls.append(copy.deepcopy(params))
            if len(search_calls) == 1:
                papers = [copy.deepcopy(p1)]
            else:
                papers = [copy.deepcopy(p1), copy.deepcopy(p2)]
            return {
                "papers": papers,
                "pool": papers,
                "total": len(papers),
                "queries": [],
                "warnings": [],
            }

        decision_calls = []

        def fake_complete(config, instruction, payload, limit=4096):
            if "candidates" in payload:
                items = []
                for c in payload["candidates"]:
                    items.append(
                        {
                            "id": c["id"],
                            "tier": "high",
                            "reason": "直接相关",
                            "evidence": "diffusion evidence",
                        }
                    )
                return json.dumps(items, ensure_ascii=False)
            decision_calls.append(payload)
            return json.dumps(
                {
                    "action": "search",
                    "queries": [
                        "epoxy moisture diffusion",
                        "epoxy diffusion",
                        "https://evil.example/x",
                    ],
                    "reason": "补充水分扩散检索",
                },
                ensure_ascii=False,
            )

        params = dict(
            mode="keyword",
            query="环氧树脂微观扩散机理",
            keywords="epoxy diffusion",
            extra_queries=[],
            sources=["openalex"],
            year_from=2021,
            year_to=0,
            type="article",
            limit=50,
            deep=False,
            journal_scope=None,
            agent=True,
            db_path=self.path,
        )
        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_ai._complete", side_effect=fake_complete), \
                patch("core.explore_agent.MAX_ROUNDS", 2):
            result = explore_agent.run(params, rule, self.ctx.config, self.path, planned=True)
        self.assertEqual(len(search_calls), 2)
        self.assertEqual(search_calls[0]["keywords"], "epoxy diffusion")
        self.assertEqual(search_calls[1]["keywords"], "epoxy moisture diffusion")
        self.assertEqual(search_calls[1]["extra_queries"], [])
        self.assertEqual(search_calls[1]["sources"], ["openalex"])
        self.assertEqual(search_calls[1]["year_from"], 2021)
        self.assertEqual(search_calls[1]["type"], "article")
        self.assertNotIn("https://evil", json.dumps(search_calls[1], default=str))
        self.assertEqual(result["agent"]["stop"], "max_rounds")
        self.assertEqual(len(result["agent"]["rounds"]), 2)
        self.assertEqual(result["agent"]["rounds"][1]["candidates"], 1)
        self.assertTrue(any("已忽略无效、重复或超限" in w for w in result["warnings"]))
        self.assertEqual(len(decision_calls), 1)
        self.assertEqual(result["agent"]["budget"]["model_calls"], 4)
        self.assertLessEqual(result["agent"]["budget"]["model_calls"], explore_agent.MAX_MODEL_CALLS)
        self.assertEqual([p["doi"] for p in result["papers"]], ["10.5555/f1", "10.5555/f2"])
        self.assertEqual([p["agent_tier"] for p in result["papers"]], ["high", "high"])

    def test_citation_action_uses_controlled_internal_seed(self):
        rule = make_rule(queries=["epoxy diffusion"], limit=10)
        p1 = make_paper("10.5555/c1", "Water diffusion in epoxy", "Water diffusion evidence.", score=8)
        p2 = make_paper("10.5555/c2", "Citing epoxy diffusion", "Citing evidence.", score=7)
        search_calls = []

        def fake_search(params):
            search_calls.append(copy.deepcopy(params))
            if len(search_calls) == 1:
                papers = [copy.deepcopy(p1)]
            else:
                papers = [copy.deepcopy(p2)]
            return {
                "papers": papers,
                "pool": papers,
                "total": len(papers),
                "queries": [],
                "warnings": [],
            }

        def fake_complete(config, instruction, payload, limit=4096):
            if "candidates" in payload:
                return json.dumps(
                    [
                        {
                            "id": c["id"],
                            "tier": "high",
                            "reason": "直接相关",
                            "evidence": "evidence",
                        }
                        for c in payload["candidates"]
                    ],
                    ensure_ascii=False,
                )
            return json.dumps(
                {
                    "action": "cites",
                    "seed_id": 1,
                    "queries": [],
                    "reason": "扩展引用",
                    "url": "https://evil.example/",
                    "filter": "bad",
                    "params": {"api_key": "fake-key"},
                },
                ensure_ascii=False,
            )

        params = dict(
            mode="keyword",
            query="环氧树脂微观扩散机理",
            keywords="epoxy diffusion",
            extra_queries=[],
            sources=["openalex", "crossref"],
            year_from=0,
            year_to=0,
            type="",
            limit=50,
            deep=False,
            journal_scope=None,
            agent=True,
            db_path=self.path,
        )
        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_ai._complete", side_effect=fake_complete), \
                patch("core.explore_agent.MAX_ROUNDS", 2):
            result = explore_agent.run(params, rule, self.ctx.config, self.path, planned=True)
        self.assertEqual(len(search_calls), 2)
        second = search_calls[1]
        self.assertEqual(second["internal_seed"], {"doi": "10.5555/c1", "direction": "cites"})
        self.assertNotIn("url", second)
        self.assertNotIn("filter", second)
        self.assertNotIn("api_key", json.dumps(second, default=str))
        self.assertEqual(second["sources"], ["openalex", "crossref"])
        self.assertEqual(result["agent"]["stop"], "max_rounds")
        self.assertEqual(len(result["agent"]["rounds"]), 2)
        self.assertEqual(result["agent"]["rounds"][1]["action"], "引用扩展")
        self.assertEqual(result["agent"]["rounds"][1]["seed_title"], "Water diffusion in epoxy")
        self.assertEqual([p["doi"] for p in result["papers"]], ["10.5555/c1", "10.5555/c2"])

    def test_invalid_citation_seed_does_not_search_again(self):
        rule = make_rule(queries=["epoxy diffusion"], limit=10)
        p1 = make_paper("10.5555/i1", "Water diffusion in epoxy", "Water diffusion evidence.")
        calls = []

        def fake_search(params):
            calls.append(copy.deepcopy(params))
            return {
                "papers": [copy.deepcopy(p1)],
                "pool": [copy.deepcopy(p1)],
                "total": 1,
                "queries": [],
                "warnings": [],
            }

        def fake_complete(config, instruction, payload, limit=4096):
            if "candidates" in payload:
                return json.dumps(
                    [
                        {
                            "id": c["id"],
                            "tier": "high",
                            "reason": "直接相关",
                            "evidence": "evidence",
                        }
                        for c in payload["candidates"]
                    ],
                    ensure_ascii=False,
                )
            return json.dumps(
                {"action": "references", "seed_id": 999, "reason": "错误种子"},
                ensure_ascii=False,
            )

        params = dict(
            mode="keyword",
            query="q",
            keywords="epoxy diffusion",
            extra_queries=[],
            sources=["openalex"],
            year_from=0,
            year_to=0,
            type="",
            limit=50,
            deep=False,
            journal_scope=None,
            agent=True,
            db_path=self.path,
        )
        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_ai._complete", side_effect=fake_complete):
            result = explore_agent.run(params, rule, self.ctx.config, self.path, planned=True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["agent"]["stop"], "error")
        self.assertTrue(any("种子无效" in w for w in result["warnings"]))

    def test_judgment_errors_stay_uncertain_and_budget_stops(self):
        rule = make_rule(queries=["epoxy diffusion"], limit=10)
        paper = make_paper("10.5555/e1", "Water diffusion in epoxy", "Water diffusion evidence.")
        params = dict(
            mode="keyword",
            query="q",
            keywords="epoxy diffusion",
            extra_queries=[],
            sources=["openalex"],
            year_from=0,
            year_to=0,
            type="",
            limit=50,
            deep=False,
            journal_scope=None,
            agent=True,
            db_path=self.path,
        )

        def fake_search(p):
            return {
                "papers": [copy.deepcopy(paper)],
                "pool": [copy.deepcopy(paper)],
                "total": 1,
                "queries": [],
                "warnings": [],
            }

        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_ai._complete", side_effect=RuntimeError("模型超时")) as complete, \
                patch("core.explore_agent.MAX_MODEL_CALLS", 1):
            result = explore_agent.run(params, rule, self.ctx.config, self.path, planned=False)
        complete.assert_called_once()
        self.assertEqual(result["agent"]["stop"], "budget")
        self.assertEqual(result["agent"]["failed"], 1)
        self.assertEqual(result["papers"][0]["agent_tier"], "uncertain")
        self.assertIn("模型判断失败", result["papers"][0]["agent_error"])
        self.assertTrue(any("候选判断失败" in w for w in result["warnings"]))
        self.assertTrue(any("模型调用达到上限" in w for w in result["warnings"]))
        self.assertEqual(result["matched"], 0)

    def test_metadata_filter_enforces_explicit_journal_and_exclude(self):
        index = {"journal a": dict(cas_zone=1, jcr="Q1", cas_top=True)}
        rule = make_rule(
            exclude=["review"],
            cas=[1],
            jcr=["Q1"],
            top=True,
        )
        papers = [
            make_paper("10.1/a", "Epoxy study", "abstract", journal="Journal A"),
            make_paper("10.1/b", "Epoxy study", "abstract", journal="Journal B"),
            make_paper("10.1/c", "Epoxy review", "abstract", journal="Journal A"),
        ]
        with patch("core.explore_intent.ranks", return_value=index), \
                patch("core.explore_intent.scu_ranks", return_value={}):
            kept = explore_intent.metadata_filter(papers, rule, self.path)
        self.assertEqual([p["doi"] for p in kept], ["10.1/a"])


class InternalSeedSearchTests(unittest.TestCase):
    def test_internal_seed_citations_and_references_are_controlled(self):
        calls = []

        def fake_get(source, path, params, key):
            calls.append((source, path, dict(params)))
            if path.startswith("/doi:"):
                return work(1, "Seed Paper", doi="10.5555/seed", refs=["https://openalex.org/W9"])
            if params.get("filter", "").startswith("cites:"):
                return {"results": [work(2, "Citing Paper")]}
            if params.get("filter", "").startswith("openalex:"):
                return {"results": [work(3, "Referenced Paper")]}
            return {"results": []}

        base = dict(
            mode="keyword",
            query="epoxy",
            keywords="epoxy diffusion",
            extra_queries=[],
            sources=["openalex"],
            agent=True,
        )
        with patch("core.explore_search._get", side_effect=fake_get):
            cites = explore_search.search(
                dict(base, internal_seed={"doi": "10.5555/seed", "direction": "cites"})
            )
            refs = explore_search.search(
                dict(base, internal_seed={"doi": "10.5555/seed", "direction": "references"})
            )
        self.assertEqual([p["title"] for p in cites["papers"]], ["Citing Paper"])
        self.assertEqual([p["title"] for p in refs["papers"]], ["Referenced Paper"])
        filters = [c[2].get("filter", "") for c in calls]
        self.assertTrue(any(f == "cites:W1" for f in filters))
        self.assertTrue(any(f == "openalex:W9" for f in filters))
        self.assertTrue(all(c[1].startswith("/doi:10.5555/seed") or c[1] == "" for c in calls))
        with self.assertRaisesRegex(ValueError, "种子"):
            explore_search.search(dict(base, internal_seed={"doi": "https://evil/x", "direction": "cites"}))
        with self.assertRaisesRegex(ValueError, "种子"):
            explore_search.search(dict(base, internal_seed={"doi": "10.5555/seed", "direction": "cites", "url": "x"}))
        with self.assertRaisesRegex(ValueError, "OpenAlex"):
            explore_search.search(
                dict(base, sources=["crossref"], internal_seed={"doi": "10.5555/seed", "direction": "cites"})
            )


if __name__ == "__main__":
    unittest.main()
