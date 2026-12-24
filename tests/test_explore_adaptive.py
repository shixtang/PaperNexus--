"""Mocked regressions for adaptive planning, criteria checks and judge truncation."""

import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core import explore_agent, explore_ai, explore_intent


def paper(i, title, abstract, year=2024, score=5):
    return {
        "doi": f"10.5555/adaptive{i}",
        "title": title,
        "abstract": abstract,
        "year": year,
        "journal": "Journal A",
        "type": "article",
        "score": score,
        "sources": ["openalex"],
        "_agent_local_id": i,
    }


class AdaptivePlanTests(unittest.TestCase):
    def test_plan_adaptive_fields_and_pure_author(self):
        config = {"llm": {"provider": "mock", "mock": {"model": "mock-model"}}}
        payload = {
            "queries": [],
            "concepts": [],
            "criteria": [],
            "author_name": "Dingguo Xu",
            "institution": "Sichuan University",
            "role": "corresponding",
            "note": "",
        }
        with patch("core.explore_ai._complete", return_value=json.dumps(payload)) as complete:
            rule = explore_intent.plan(config, "四川大学 Dingguo Xu 通讯论文", guidance="skill")
        self.assertEqual(rule["queries"], [])
        self.assertEqual(rule["concepts"], [])
        self.assertEqual(rule["author_name"], "Dingguo Xu")
        self.assertEqual(rule["institution"], "Sichuan University")
        self.assertEqual(rule["role"], "corresponding")
        self.assertEqual(rule["criteria"], [])
        self.assertIn("criteria", complete.call_args[0][1])

    def test_plan_adaptive_criteria_and_old_plan_preserved(self):
        config = {"llm": {"provider": "mock", "mock": {"model": "mock-model"}}}
        raw = {
            "queries": ["epoxy diffusion"],
            "concepts": [{"label": "环氧树脂", "terms": ["epoxy"]}],
            "criteria": [
                {"label": "必须模拟", "kind": "must", "terms": ["molecular dynamics", "simulation"]},
                {"label": "排除宏观", "kind": "exclude", "terms": []},
            ],
            "author_name": "",
            "institution": "",
            "role": "any",
        }
        with patch("core.explore_ai._complete", return_value=json.dumps(raw)):
            rule = explore_intent.plan(config, "q", adaptive=True)
        self.assertEqual(len(rule["criteria"]), 2)
        self.assertEqual(rule["criteria"][1]["terms"], [])
        self.assertEqual(rule["criteria"][1]["kind"], "exclude")
        old = {
            "queries": ["epoxy diffusion"],
            "concepts": [{"label": "环氧树脂", "terms": ["epoxy"]}],
        }
        with patch("core.explore_ai._complete", return_value=json.dumps(old)):
            legacy = explore_intent.plan(config, "q")
        self.assertNotIn("criteria", legacy)
        self.assertNotIn("author_name", legacy)

    def test_validate_adaptive_caps_and_empty_terms(self):
        raw = {
            "queries": ["q" + str(i) for i in range(10)],
            "concepts": [{"label": "x", "terms": []}],
            "criteria": [
                {"label": "空条件", "kind": "must", "terms": []},
                {"label": "无效", "kind": "other", "terms": ["x"]},
                *[
                    {"label": f"c{i}", "kind": "prefer", "terms": [f"t{j}" for j in range(30)]}
                    for i in range(20)
                ],
            ],
            "exclude": ["e" + str(i) for i in range(20)],
            "author_name": "A" * 300,
            "role": "corresponding",
            "year_from": "2020",
            "limit": 999999,
        }
        rule = explore_intent.validate_adaptive(raw)
        self.assertEqual(len(rule["queries"]), 3)
        self.assertEqual(len(rule["concepts"][0]["terms"]), 0)
        self.assertEqual(len(rule["criteria"]), 12)
        self.assertEqual(rule["criteria"][0]["terms"], [])
        self.assertEqual(len(rule["criteria"][1]["terms"]), 12)
        self.assertEqual(len(rule["exclude"]), 12)
        self.assertEqual(len(rule["author_name"]), 120)
        self.assertEqual(rule["year_from"], 2020)
        self.assertEqual(rule["limit"], 0)
        self.assertEqual(rule["role"], "corresponding")


class AdaptiveJudgeTests(unittest.TestCase):
    criteria = [
        {"label": "计算主导", "kind": "must", "terms": ["density functional theory", "DFT"]},
        {"label": "排除纯实验", "kind": "exclude", "terms": ["experimental synthesis"]},
        {"label": "优先吸附", "kind": "prefer", "terms": ["adsorption"]},
    ]

    def judge(self, p, item, criteria=None):
        return explore_agent._judge_one(p, item, self.criteria if criteria is None else criteria)

    def test_exact_evidence_and_must_prefer_exclude_gates(self):
        p = paper(
            1,
            "DFT screening of MOF",
            "Density functional theory screens MOF for ethane adsorption.",
        )
        result = self.judge(p, {
            "tier": "high",
            "reason": "计算主导",
            "evidence": "Density functional theory screens MOF",
            "checks": [
                {"label": "计算主导", "kind": "must", "status": "met", "evidence": "Density functional theory"},
                {"label": "排除纯实验", "kind": "exclude", "status": "unmet", "evidence": ""},
                {"label": "优先吸附", "kind": "prefer", "status": "met", "evidence": "adsorption"},
            ],
        })
        self.assertEqual(result["tier"], "high")
        self.assertEqual([c["status"] for c in result["checks"]], ["met", "unmet", "met"])
        self.assertEqual(result["checks"][0]["evidence"], "Density functional theory")

        fabricated = self.judge(p, {
            "tier": "high",
            "reason": "计算主导",
            "evidence": "Density functional theory",
            "checks": [
                {"label": "计算主导", "kind": "must", "status": "met", "evidence": "quantum calculation"},
            ],
        })
        self.assertEqual(fabricated["tier"], "uncertain")
        self.assertEqual(fabricated["checks"][0]["status"], "unknown")

        partial = self.judge(p, {
            "tier": "high",
            "reason": "仅附带提及",
            "evidence": "Density functional theory",
            "checks": [
                {"label": "计算主导", "kind": "must", "status": "partial", "evidence": "Density functional theory"},
            ],
        })
        self.assertEqual(partial["tier"], "uncertain")
        self.assertFalse(partial["verified"])

        excluded = self.judge(
            paper(2, "MOF study", "Experimental synthesis of MOF followed by DFT explanation."),
            {
                "tier": "high",
                "reason": "合成后附带解释",
                "evidence": "Experimental synthesis of MOF",
                "checks": [{"label": "排除纯实验", "status": "met",
                            "evidence": "Experimental synthesis of MOF followed by DFT explanation"}],
            },
        )
        self.assertEqual(excluded["tier"], "irrelevant")
        self.assertEqual(excluded["checks"][1]["status"], "met")

        validated = self.judge(
            paper(3, "Screening", "DFT screening guided experimental synthesis for validation."),
            {"tier": "high", "reason": "计算筛选后实验验证",
             "evidence": "DFT screening guided experimental synthesis",
             "checks": [{"label": "计算主导", "status": "met", "evidence": "DFT screening guided experimental synthesis"},
                        {"label": "排除纯实验", "status": "unmet", "evidence": "for validation"}]},
        )
        self.assertEqual(validated["tier"], "high")

    def test_title_only_met_is_unknown(self):
        p = paper(3, "Density functional theory study", "")
        result = self.judge(p, {
            "tier": "high",
            "reason": "x",
            "evidence": "Density functional theory",
            "checks": [
                {"label": "计算主导", "kind": "must", "status": "met", "evidence": "Density functional theory"},
            ],
        })
        self.assertEqual(result["tier"], "uncertain")
        self.assertEqual(result["checks"][0]["status"], "unknown")

    def test_mof_main_simulation_vs_incidental_dft(self):
        criteria = [
            {"label": "计算主导", "kind": "must", "terms": ["computational screening", "DFT"]},
            {"label": "乙烷乙烯分离", "kind": "prefer", "terms": ["ethane", "ethylene"]},
        ]
        main = self.judge(
            paper(
                10,
                "Computational screening of MOF for ethane ethylene separation",
                "High-throughput computational screening of metal organic frameworks identifies "
                "candidates for ethane ethylene separation, followed by experimental validation.",
            ),
            {
                "tier": "high",
                "reason": "计算筛选主导并有实验验证",
                "evidence": "High-throughput computational screening of metal organic frameworks",
                "checks": [
                    {
                        "label": "计算主导",
                        "kind": "must",
                        "status": "met",
                        "evidence": "High-throughput computational screening of metal organic frameworks",
                    },
                    {
                        "label": "乙烷乙烯分离",
                        "kind": "prefer",
                        "status": "met",
                        "evidence": "ethane ethylene separation",
                    },
                ],
            },
            criteria,
        )
        self.assertEqual(main["tier"], "high")
        self.assertEqual([c["status"] for c in main["checks"]], ["met", "met"])

        incidental = self.judge(
            paper(
                11,
                "Synthesis of a MOF for ethane ethylene separation",
                "We synthesize a new MOF for ethane ethylene separation; density functional "
                "theory calculations explain the binding mechanism.",
            ),
            {
                "tier": "high",
                "reason": "合成后附带 DFT 解释",
                "evidence": "We synthesize a new MOF for ethane ethylene separation",
                "checks": [
                    {
                        "label": "计算主导",
                        "kind": "must",
                        "status": "unmet",
                        "evidence": "We synthesize a new MOF for ethane ethylene separation",
                    },
                    {
                        "label": "乙烷乙烯分离",
                        "kind": "prefer",
                        "status": "met",
                        "evidence": "ethane ethylene separation",
                    },
                ],
            },
            criteria,
        )
        self.assertEqual(incidental["tier"], "irrelevant")
        self.assertEqual(incidental["checks"][0]["status"], "unmet")
        self.assertFalse(incidental["verified"])

        method_only = self.judge(
            paper(
                12,
                "DFT study of a MOF",
                "Density functional theory is mentioned as a method in this study.",
            ),
            {
                "tier": "high",
                "reason": "只有方法名",
                "evidence": "Density functional theory is mentioned as a method",
                "checks": [
                    {
                        "label": "计算主导",
                        "kind": "must",
                        "status": "partial",
                        "evidence": "Density functional theory is mentioned as a method",
                    },
                ],
            },
            criteria,
        )
        self.assertEqual(method_only["tier"], "uncertain")
        self.assertEqual(method_only["checks"][0]["status"], "partial")

    def test_epoxy_micro_evidence_without_method_requirement(self):
        criteria = [
            {"label": "环氧树脂", "kind": "must", "terms": ["epoxy"]},
            {"label": "微观扩散证据", "kind": "prefer", "terms": ["microscopic", "free volume"]},
        ]
        micro = self.judge(
            paper(
                13,
                "Microscopic mechanism of water diffusion in epoxy resin",
                "Positron annihilation and dielectric spectroscopy reveal free volume and "
                "microscopic water diffusion in epoxy networks.",
            ),
            {
                "tier": "high",
                "reason": "微观实验证据直接支持扩散机理",
                "evidence": "free volume and microscopic water diffusion in epoxy networks",
                "checks": [
                    {
                        "label": "环氧树脂",
                        "kind": "must",
                        "status": "met",
                        "evidence": "epoxy networks",
                    },
                    {
                        "label": "微观扩散证据",
                        "kind": "prefer",
                        "status": "met",
                        "evidence": "free volume and microscopic water diffusion",
                    },
                ],
            },
            criteria,
        )
        self.assertEqual(micro["tier"], "high")
        self.assertEqual([c["status"] for c in micro["checks"]], ["met", "met"])
        instruction = explore_agent._judge_instruction("skill", criteria)
        self.assertIn("terms 只是检索提示词", instruction)
        self.assertIn("逐字核验", instruction)

    def test_unmet_requires_abstract_evidence_and_excludes_results(self):
        criteria = [{"label": "计算主导", "kind": "must", "terms": ["DFT"]}]
        no_evidence = self.judge(
            paper(14, "Synthesis of MOF", "We synthesize a MOF."),
            {
                "tier": "high",
                "reason": "合成",
                "evidence": "We synthesize a MOF",
                "checks": [{"label": "计算主导", "kind": "must", "status": "unmet", "evidence": ""}],
            },
            criteria,
        )
        self.assertEqual(no_evidence["tier"], "uncertain")
        self.assertEqual(no_evidence["checks"][0]["status"], "unknown")

        title_only = self.judge(
            paper(15, "Synthesis of MOF", ""),
            {
                "tier": "high",
                "reason": "合成",
                "evidence": "Synthesis of MOF",
                "checks": [
                    {"label": "计算主导", "kind": "must", "status": "unmet", "evidence": "Synthesis of MOF"}
                ],
            },
            criteria,
        )
        self.assertEqual(title_only["tier"], "uncertain")
        self.assertEqual(title_only["checks"][0]["status"], "unknown")

        fabricated = self.judge(
            paper(16, "Synthesis of MOF", "We synthesize a MOF."),
            {
                "tier": "high",
                "reason": "合成",
                "evidence": "We synthesize a MOF",
                "checks": [
                    {"label": "计算主导", "kind": "must", "status": "unmet", "evidence": "purely experimental"}
                ],
            },
            criteria,
        )
        self.assertEqual(fabricated["tier"], "uncertain")
        self.assertEqual(fabricated["checks"][0]["status"], "unknown")

        params = dict(
            mode="keyword",
            query="q",
            keywords="mof",
            extra_queries=[],
            sources=["openalex"],
            year_from=0,
            year_to=0,
            type="",
            limit=50,
            deep=False,
            journal_scope=None,
            agent=True,
            db_path="",
        )
        rule = {
            "queries": ["mof"],
            "concepts": [],
            "exclude": [],
            "year_from": 0,
            "year_to": 0,
            "type": "",
            "cas": [],
            "jcr": [],
            "scu": [],
            "top": False,
            "limit": 50,
            "note": "",
            "criteria": criteria,
        }
        candidate = paper(
            1,
            "Synthesis of MOF",
            "We synthesize a new MOF without any computational study.",
        )
        candidate.pop("_agent_local_id", None)

        def fake_search(_params):
            return {"papers": [copy.deepcopy(candidate)], "pool": [copy.deepcopy(candidate)], "total": 1, "queries": [], "warnings": []}

        def fake_complete(config, instruction, payload, limit=4096):
            return json.dumps([
                {
                    "id": c["id"],
                    "tier": "high",
                    "reason": "合成工作",
                    "evidence": "We synthesize a new MOF",
                    "checks": [
                        {
                            "label": "计算主导",
                            "kind": "must",
                            "status": "unmet",
                            "evidence": "We synthesize a new MOF",
                        }
                    ],
                }
                for c in payload["candidates"]
            ])

        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_intent.metadata_filter", side_effect=lambda papers, rule, path: papers), \
                patch("core.explore_ai._complete", side_effect=fake_complete), \
                patch("core.explore_agent.MAX_ROUNDS", 1):
            result = explore_agent.run(params, rule, {}, planned=True)
        self.assertEqual(result["papers"], [])
        self.assertEqual(result["matched"], 0)
        self.assertEqual(result["agent"]["irrelevant"], 1)

    def test_deepseek_thinking_disabled_for_judge_array_only(self):
        config = {
            "llm": {
                "provider": "deepseek",
                "deepseek": {
                    "model": "deepseek-flash",
                    "base_url": "https://api.deepseek.com",
                    "api_key": "fake",
                },
            }
        }
        with patch("core.explore_ai.openai.OpenAI") as client:
            create = client.return_value.__enter__.return_value.chat.completions.create
            create.return_value.choices = [
                SimpleNamespace(message=SimpleNamespace(content="[]"), finish_reason="stop")
            ]
            self.assertEqual(
                explore_ai._complete(config, "instr", {"request": "q", "candidates": []}),
                "[]",
            )
            kwargs = create.call_args.kwargs
            self.assertEqual(kwargs["extra_body"]["thinking"]["type"], "disabled")
            self.assertNotIn("response_format", kwargs)
        custom = {
            "llm": {
                "provider": "deepseek",
                "deepseek": {
                    "model": "deepseek-flash",
                    "base_url": "https://example.test",
                    "api_key": "fake",
                },
            }
        }
        with patch("core.explore_ai.openai.OpenAI") as client:
            create = client.return_value.__enter__.return_value.chat.completions.create
            create.return_value.choices = [
                SimpleNamespace(message=SimpleNamespace(content="[]"), finish_reason="stop")
            ]
            explore_ai._complete(custom, "instr", {"request": "q", "candidates": []})
            self.assertNotIn("extra_body", create.call_args.kwargs)

    def test_pre_rank_by_dynamic_signals(self):
        entries = [
            paper(1, "Experimental synthesis only", "Experimental synthesis of MOF."),
            paper(2, "DFT adsorption study", "Density functional theory study of adsorption."),
            paper(3, "DFT method", "Density functional theory applied to MOF."),
        ]
        ranked = explore_agent._pre_rank(entries, self.criteria)
        self.assertEqual([p["_agent_local_id"] for p in ranked], [2, 3, 1])

    def test_comparison_method_cannot_displace_requested_evidence(self):
        mixed = paper(1, "Outdoor measurements", "Indoor and outdoor tests.", score=9)
        unrelated = paper(2, "Simulation", "Numerical methods.", score=6)
        criteria = [
            {"label": "现场验证", "kind": "must", "terms": ["outdoor"]},
            {"label": "仅室内", "kind": "exclude", "terms": ["indoor"]},
        ]
        self.assertIs(explore_agent._pre_rank([unrelated, mixed], criteria)[0], mixed)

    def test_truncation_bisection_within_budget(self):
        entries = [
            paper(i, f"DFT adsorption study {i}", "Density functional theory study of adsorption.")
            for i in range(1, 13)
        ]
        calls = []

        def fake_complete(config, instruction, payload, limit=4096):
            calls.append(len(payload["candidates"]))
            if len(payload["candidates"]) > 1:
                raise RuntimeError("模型输出被截断，请增加模型输出上限。")
            return json.dumps([
                {"id": c["id"], "tier": "high", "reason": "ok", "evidence": "Density functional theory"}
                for c in payload["candidates"]
            ])

        budget = explore_agent.Budget()
        warnings = []
        with patch("core.explore_ai._complete", side_effect=fake_complete):
            counts = explore_agent._judge_round(
                entries, "q", {}, budget, warnings, 1, "skill", criteria=self.criteria,
            )
        self.assertEqual(counts["judged"], 12)
        self.assertEqual(counts["unjudged"], 0)
        self.assertEqual(counts["failed"], 0)
        self.assertTrue(all(c["agent_checks"] for c in entries))
        self.assertLessEqual(len(calls), explore_agent.MAX_MODEL_CALLS)
        self.assertIn(3, calls)
        self.assertIn(2, calls)
        self.assertIn(1, calls)
        self.assertNotIn(6, calls)

    def test_budget_exhaustion_reports_unjudged(self):
        entries = [
            paper(i, f"DFT study {i}", "Density functional theory study.")
            for i in range(1, 13)
        ]

        def fake_complete(config, instruction, payload, limit=4096):
            return json.dumps([
                {"id": c["id"], "tier": "high", "reason": "ok", "evidence": "Density functional theory"}
                for c in payload["candidates"]
            ])

        budget = explore_agent.Budget()
        warnings = []
        with patch("core.explore_ai._complete", side_effect=fake_complete), \
                patch("core.explore_agent.MAX_MODEL_CALLS", 1):
            counts = explore_agent._judge_round(
                entries, "q", {}, budget, warnings, 1, "skill", criteria=self.criteria,
            )
        self.assertEqual(counts["judged"], 3)
        self.assertEqual(counts["unjudged"], 9)
        self.assertEqual(counts["failed"], 0)
        self.assertTrue(any("模型调用达到上限" in w for w in warnings))
        unjudged = [p for p in entries if p.get("agent_unjudged")]
        self.assertEqual(len(unjudged), 9)
        self.assertTrue(all(not p.get("agent_error") for p in unjudged))


class AdaptiveReliabilityTests(unittest.TestCase):
    criteria = [
        {"label": "室内研究", "kind": "must", "terms": ["indoor"]},
        {"label": "排除仅室外", "kind": "exclude", "terms": ["outdoor"]},
    ]

    def run_judge(self, entries, fake_complete, criteria=None, **kwargs):
        budget = kwargs.pop("budget", None) or explore_agent.Budget()
        warnings = []
        with patch("core.explore_ai._complete", side_effect=fake_complete):
            counts = explore_agent._judge_round(
                entries, "q", {}, budget, warnings, kwargs.pop("round_no", 1),
                "skill", criteria=self.criteria if criteria is None else criteria,
                **kwargs,
            )
        return counts, budget, warnings

    def test_instruction_requires_short_quotes_and_proven_exclusion(self):
        instruction = explore_agent._judge_instruction("skill", self.criteria)
        self.assertIn("4–16", instruction)
        self.assertIn("逐字摘录", instruction)
        self.assertIn("逐字核验", instruction)
        self.assertIn("驱动", instruction)
        self.assertIn("只有 X", instruction)
        self.assertIn("同时包含 X 和 Y", instruction)
        self.assertIn("exclude 的 status=met 仅表示原文明确证明", instruction)
        self.assertIn("绝不能仅因出现或缺少某个关键词就标 exclude=met", instruction)
        self.assertIn("terms 只是检索提示词", instruction)
        verify = explore_agent._verify_instruction("skill", self.criteria)
        self.assertIn("复核", verify)
        self.assertIn("逐字", verify)

    def test_cross_domain_same_study_indoor_and_outdoor_not_false_excluded(self):
        entries = [
            paper(
                1,
                "Indoor and outdoor thermal comfort in classrooms",
                "This study evaluates indoor and outdoor thermal comfort in schools.",
            )
        ]
        calls = []

        def fake_complete(config, instruction, payload, limit=4096):
            calls.append((instruction, payload))
            if "conflict" not in payload:
                return json.dumps([
                    {
                        "id": 1,
                        "tier": "high",
                        "reason": "同时研究室内和室外",
                        "evidence": "indoor and outdoor thermal comfort",
                        "checks": [
                            {
                                "label": "室内研究",
                                "kind": "must",
                                "status": "met",
                                "evidence": "indoor and outdoor thermal comfort",
                            },
                            {
                                "label": "排除仅室外",
                                "kind": "exclude",
                                "status": "met",
                                "evidence": "indoor and outdoor thermal comfort",
                            },
                        ],
                    }
                ], ensure_ascii=False)
            self.assertIn("criteria", payload)
            self.assertIn("conflict", payload)
            self.assertTrue(payload["conflict"]["checks"])
            return json.dumps([
                {
                    "id": 1,
                    "tier": "high",
                    "reason": "研究同时包含室内与室外，并非仅室外",
                    "evidence": "indoor and outdoor thermal comfort",
                    "checks": [
                        {
                            "label": "室内研究",
                            "kind": "must",
                            "status": "met",
                            "evidence": "indoor and outdoor thermal comfort",
                        },
                        {
                            "label": "排除仅室外",
                            "kind": "exclude",
                            "status": "unmet",
                            "evidence": "indoor and outdoor thermal comfort",
                        },
                    ],
                }
            ], ensure_ascii=False)

        direct = explore_agent._judge_one(
            entries[0],
            {
                "tier": "high",
                "reason": "同时研究室内和室外",
                "evidence": "indoor and outdoor thermal comfort",
                "checks": [
                    {"label": "室内研究", "status": "met",
                     "evidence": "indoor and outdoor thermal comfort"},
                    {"label": "排除仅室外", "status": "met",
                     "evidence": "indoor and outdoor thermal comfort"},
                ],
            },
            self.criteria,
        )
        self.assertEqual(direct["tier"], "uncertain")
        self.assertTrue(direct.get("conflict"))
        self.assertFalse(direct["verified"])

        counts, _, _ = self.run_judge(entries, fake_complete)
        self.assertEqual(len(calls), 2)
        self.assertIn("复核", calls[1][0])
        self.assertEqual(counts["high"], 1)
        self.assertEqual(counts["uncertain"], 0)
        self.assertEqual(counts["irrelevant"], 0)
        self.assertEqual(counts["failed"], 0)
        self.assertEqual(entries[0]["agent_tier"], "high")
        self.assertTrue(entries[0]["agent_verified"])
        self.assertNotIn("agent_conflict", entries[0])

    def test_conflict_unresolved_stays_uncertain_with_conflict(self):
        entries = [
            paper(
                1,
                "Computational screening with experimental validation",
                "We perform computational screening and experimental validation of candidates.",
            )
        ]
        criteria = [
            {"label": "计算主导", "kind": "must", "terms": ["computational screening"]},
            {"label": "排除纯实验", "kind": "exclude", "terms": ["experimental validation"]},
        ]
        calls = []

        def fake_complete(config, instruction, payload, limit=4096):
            calls.append(payload)
            return json.dumps([
                {
                    "id": 1,
                    "tier": "high",
                    "reason": "计算筛选并实验验证",
                    "evidence": "computational screening and experimental validation",
                    "checks": [
                        {"label": "计算主导", "status": "met",
                         "evidence": "computational screening"},
                        {"label": "排除纯实验", "status": "met",
                         "evidence": "experimental validation"},
                    ],
                }
            ], ensure_ascii=False)

        counts, _, warnings = self.run_judge(entries, fake_complete, criteria=criteria)
        self.assertEqual(len(calls), 2)
        self.assertEqual(counts["high"], 0)
        self.assertEqual(counts["irrelevant"], 0)
        self.assertEqual(counts["uncertain"], 1)
        self.assertEqual(counts["failed"], 0)
        self.assertEqual(entries[0]["agent_tier"], "uncertain")
        self.assertFalse(entries[0]["agent_verified"])
        self.assertTrue(entries[0].get("agent_conflict"))
        self.assertNotIn("agent_error", entries[0])
        self.assertTrue(any("冲突" in w for w in warnings))

    def test_conflict_unavailable_budget_and_cancelled(self):
        def conflicting(config, instruction, payload, limit=4096):
            return json.dumps([
                {
                    "id": 1,
                    "tier": "high",
                    "reason": "冲突",
                    "evidence": "indoor and outdoor thermal comfort",
                    "checks": [
                        {"label": "室内研究", "status": "met",
                         "evidence": "indoor and outdoor thermal comfort"},
                        {"label": "排除仅室外", "status": "met",
                         "evidence": "indoor and outdoor thermal comfort"},
                    ],
                }
            ], ensure_ascii=False)

        entries = [
            paper(1, "Indoor and outdoor comfort", "indoor and outdoor thermal comfort")
        ]
        with patch("core.explore_agent.MAX_MODEL_CALLS", 1):
            counts, budget, warnings = self.run_judge(entries, conflicting)
        self.assertEqual(budget.model_calls, 1)
        self.assertEqual(counts["uncertain"], 1)
        self.assertEqual(counts["irrelevant"], 0)
        self.assertEqual(counts["unjudged"], 0)
        self.assertEqual(entries[0]["agent_tier"], "uncertain")
        self.assertFalse(entries[0]["agent_verified"])
        self.assertTrue(entries[0].get("agent_conflict"))
        self.assertNotIn("agent_error", entries[0])
        self.assertTrue(any("模型调用达到上限" in w for w in warnings))

        import threading

        cancel = threading.Event()
        calls = []

        def cancelling(config, instruction, payload, limit=4096):
            calls.append(payload)
            cancel.set()
            return conflicting(config, instruction, payload, limit)

        entries2 = [
            paper(1, "Indoor and outdoor comfort", "indoor and outdoor thermal comfort")
        ]
        counts2, _, _ = self.run_judge(entries2, cancelling, cancel=cancel)
        self.assertEqual(len(calls), 1)
        self.assertEqual(counts2["uncertain"], 1)
        self.assertEqual(entries2[0]["agent_tier"], "uncertain")
        self.assertTrue(entries2[0].get("agent_conflict"))
        self.assertFalse(entries2[0]["agent_verified"])

    def test_adaptive_batch_size_and_malformed_split_without_replay(self):
        entries = [
            paper(i, f"Indoor thermal comfort {i}", "indoor thermal comfort study.")
            for i in range(1, 5)
        ]
        calls = []

        def valid(config, instruction, payload, limit=4096):
            calls.append([c["id"] for c in payload["candidates"]])
            return json.dumps([
                {
                    "id": c["id"],
                    "tier": "high",
                    "reason": "ok",
                    "evidence": "indoor thermal comfort",
                    "checks": [
                        {"label": "室内研究", "status": "met",
                         "evidence": "indoor thermal comfort"},
                        {"label": "排除仅室外", "status": "unmet", "evidence": ""},
                    ],
                }
                for c in payload["candidates"]
            ], ensure_ascii=False)

        counts, _, _ = self.run_judge(entries, valid)
        self.assertEqual(sorted(len(ids) for ids in calls), [1, 3])
        self.assertEqual(counts["judged"], 4)
        self.assertEqual(counts["high"], 4)

        legacy_entries = [
            paper(i, f"Legacy paper {i}", "legacy abstract")
            for i in range(1, 9)
        ]
        legacy_calls = []

        def legacy(config, instruction, payload, limit=4096):
            legacy_calls.append(len(payload["candidates"]))
            return json.dumps([
                {"id": c["id"], "tier": "high", "reason": "ok", "evidence": "legacy abstract"}
                for c in payload["candidates"]
            ])

        with patch("core.explore_ai._complete", side_effect=legacy), \
                patch("core.explore_agent.JUDGE_BATCH_SIZE", 6):
            legacy_counts = explore_agent._judge_round(
                legacy_entries, "q", {}, explore_agent.Budget(), [], 1, "skill",
            )
        self.assertEqual(sorted(legacy_calls), [2, 6])
        self.assertEqual(legacy_counts["judged"], 8)
        self.assertEqual(legacy_counts["high"], 8)

        malformed_entries = [
            paper(i, f"Indoor malformed {i}", "indoor thermal comfort study.")
            for i in range(1, 4)
        ]
        malformed_calls = []

        def malformed(config, instruction, payload, limit=4096):
            ids = [c["id"] for c in payload["candidates"]]
            malformed_calls.append(ids)
            if len(ids) > 1:
                return "{not valid json"
            return json.dumps([
                {
                    "id": ids[0],
                    "tier": "high",
                    "reason": "ok",
                    "evidence": "indoor thermal comfort",
                    "checks": [
                        {"label": "室内研究", "status": "met",
                         "evidence": "indoor thermal comfort"},
                        {"label": "排除仅室外", "status": "unmet", "evidence": ""},
                    ],
                }
            ], ensure_ascii=False)

        counts2, _, _ = self.run_judge(malformed_entries, malformed)
        self.assertEqual(counts2["judged"], 3)
        self.assertEqual(counts2["high"], 3)
        self.assertEqual(counts2["failed"], 0)
        self.assertEqual(counts2["unjudged"], 0)
        self.assertTrue(any(len(ids) > 1 for ids in malformed_calls))
        self.assertTrue(all(p["agent_tier"] == "high" for p in malformed_entries))

        partial_entries = [
            paper(i, f"Indoor partial {i}", "indoor thermal comfort study.")
            for i in range(1, 4)
        ]
        partial_calls = []

        def partial(config, instruction, payload, limit=4096):
            ids = [c["id"] for c in payload["candidates"]]
            partial_calls.append(ids)
            if len(ids) == 3:
                first = ids[0]
                return json.dumps([
                    {
                        "id": first,
                        "tier": "high",
                        "reason": "ok",
                        "evidence": "indoor thermal comfort",
                        "checks": [
                            {"label": "室内研究", "status": "met",
                             "evidence": "indoor thermal comfort"},
                            {"label": "排除仅室外", "status": "unmet", "evidence": ""},
                        ],
                    }
                ], ensure_ascii=False)
            return json.dumps([
                {
                    "id": c["id"],
                    "tier": "high",
                    "reason": "ok",
                    "evidence": "indoor thermal comfort",
                    "checks": [
                        {"label": "室内研究", "status": "met",
                         "evidence": "indoor thermal comfort"},
                        {"label": "排除仅室外", "status": "unmet", "evidence": ""},
                    ],
                }
                for c in payload["candidates"]
            ], ensure_ascii=False)

        counts3, _, _ = self.run_judge(partial_entries, partial)
        self.assertEqual(counts3["judged"], 3)
        self.assertEqual(counts3["failed"], 0)
        first_id = partial_calls[0][0]
        self.assertIn(first_id, partial_calls[0])
        for ids in partial_calls[1:]:
            self.assertNotIn(first_id, ids)

    def test_planning_budget_reserved_and_cancel_marks_unjudged(self):
        entries = [
            paper(i, f"Indoor budget {i}", "indoor thermal comfort study.")
            for i in range(1, 13)
        ]

        def fake_complete(config, instruction, payload, limit=4096):
            return json.dumps([
                {
                    "id": c["id"],
                    "tier": "high",
                    "reason": "ok",
                    "evidence": "indoor thermal comfort",
                    "checks": [
                        {"label": "室内研究", "status": "met",
                         "evidence": "indoor thermal comfort"},
                        {"label": "排除仅室外", "status": "unmet", "evidence": ""},
                    ],
                }
                for c in payload["candidates"]
            ], ensure_ascii=False)

        with patch("core.explore_agent.MAX_MODEL_CALLS", 3):
            counts, budget, warnings = self.run_judge(entries, fake_complete)
            self.assertEqual(budget.model_calls, 2)
            self.assertTrue(budget.can_model())
            self.assertEqual(counts["judged"], 6)
            self.assertEqual(counts["unjudged"], 6)
            self.assertEqual(counts["failed"], 0)
            unjudged = [p for p in entries if p.get("agent_unjudged")]
            self.assertEqual(len(unjudged), 6)
            self.assertTrue(all(not p.get("agent_error") for p in unjudged))
            unknown_paper = paper(99, "Indoor unknown", "indoor thermal comfort study.")
            unknown_paper["agent_checks"] = [
                {"label": "室内研究", "kind": "must", "status": "unknown", "evidence": ""}
            ]
            self.assertEqual(explore_agent._coverage_gaps([unknown_paper], self.criteria), ["室内研究"])

            decision_payloads = []

            def decision(config, instruction, payload, limit=4096):
                decision_payloads.append((instruction, payload))
                return json.dumps({"action": "finish", "reason": "完成"})

            with patch("core.explore_ai._complete", side_effect=decision):
                result = explore_agent._decide(
                    "q", 1, ["indoor"], {}, 1, 0, [], {}, budget, "skill", False, set(),
                    criteria=self.criteria, coverage_gaps=["室内研究"],
                )
            self.assertEqual(result["action"], "finish")
            self.assertEqual(budget.model_calls, 3)
            self.assertIn("criteria", decision_payloads[0][1])
            self.assertEqual(decision_payloads[0][1]["coverage_gaps"], ["室内研究"])
            self.assertIn("coverage_gaps", decision_payloads[0][0])

        import threading

        cancel = threading.Event()
        cancel.set()
        cancelled_entries = [
            paper(i, f"Indoor cancelled {i}", "indoor thermal comfort study.")
            for i in range(1, 4)
        ]
        counts_c, budget_c, _ = self.run_judge(
            cancelled_entries, fake_complete, cancel=cancel,
        )
        self.assertEqual(budget_c.model_calls, 0)
        self.assertEqual(counts_c["unjudged"], 3)
        self.assertEqual(counts_c["failed"], 0)
        self.assertTrue(all(p.get("agent_unjudged") for p in cancelled_entries))
        self.assertTrue(all(not p.get("agent_error") for p in cancelled_entries))

    def test_adaptive_cap_stops_at_model_limit(self):
        entries = [
            paper(i, f"Indoor cap {i}", "indoor thermal comfort study.")
            for i in range(1, 31)
        ]

        def fake_complete(config, instruction, payload, limit=4096):
            return json.dumps([
                {
                    "id": c["id"],
                    "tier": "high",
                    "reason": "ok",
                    "evidence": "indoor thermal comfort",
                    "checks": [
                        {"label": "室内研究", "status": "met",
                         "evidence": "indoor thermal comfort"},
                        {"label": "排除仅室外", "status": "unmet", "evidence": ""},
                    ],
                }
                for c in payload["candidates"]
            ], ensure_ascii=False)

        self.assertEqual(explore_agent.MAX_MODEL_CALLS, 24)
        with patch("core.explore_agent.MAX_MODEL_CALLS", 5):
            counts, budget, warnings = self.run_judge(
                entries, fake_complete, round_no=explore_agent.MAX_ROUNDS,
            )
        self.assertEqual(budget.model_calls, 5)
        self.assertEqual(counts["judged"], 15)
        self.assertEqual(counts["unjudged"], 15)
        self.assertEqual(counts["failed"], 0)
        self.assertEqual(
            sum(1 for p in entries if p.get("agent_unjudged")), 15
        )
        self.assertTrue(any("模型调用达到上限" in w for w in warnings))

    def test_hard_exclude_only_for_adaptive_and_followup_coverage_gaps(self):
        rule = {
            "queries": ["indoor thermal comfort"],
            "concepts": [],
            "exclude": ["review"],
            "hard_exclude": ["banned-term"],
            "criteria": [
                {"label": "室内研究", "kind": "must", "terms": ["indoor"]},
            ],
            "year_from": 0,
            "year_to": 0,
            "type": "",
            "cas": [],
            "jcr": [],
            "scu": [],
            "top": False,
            "limit": 50,
            "note": "",
            "author_name": "",
            "institution": "",
            "role": "any",
        }
        params = dict(
            mode="keyword",
            query="q",
            keywords="indoor thermal comfort",
            extra_queries=[],
            sources=["openalex"],
            year_from=0,
            year_to=0,
            type="",
            limit=50,
            deep=False,
            journal_scope=None,
            agent=True,
            db_path="",
        )
        base_paper = paper(
            1,
            "Indoor thermal comfort study",
            "indoor thermal comfort evidence.",
        )
        review_paper = paper(
            2,
            "Review of thermal comfort",
            "indoor thermal comfort review.",
        )
        banned_paper = paper(
            3,
            "banned-term indoor study",
            "indoor thermal comfort banned-term.",
        )
        targeted_paper = paper(
            4,
            "Targeted indoor field study",
            "indoor thermal comfort field evidence.",
        )
        search_calls = []
        judge_calls = []
        decision_calls = []

        def fake_search(call_params):
            search_calls.append(copy.deepcopy(call_params))
            if len(search_calls) == 1:
                pool = [base_paper, review_paper, banned_paper]
            else:
                pool = [targeted_paper]
            return {
                "papers": [copy.deepcopy(p) for p in pool],
                "pool": [copy.deepcopy(p) for p in pool],
                "total": len(pool),
                "queries": [],
                "warnings": [],
            }

        def fake_complete(config, instruction, payload, limit=4096):
            if "candidates" in payload:
                judge_calls.append(payload)
                items = []
                for c in payload["candidates"]:
                    status = {1: "unmet", 2: "partial"}.get(c["id"], "met")
                    items.append({
                        "id": c["id"],
                        "tier": "high",
                        "reason": "ok",
                        "evidence": "indoor thermal comfort",
                        "checks": [
                            {"label": "室内研究", "status": status,
                             "evidence": "indoor thermal comfort"},
                        ],
                    })
                return json.dumps(items, ensure_ascii=False)
            decision_calls.append((instruction, payload))
            return json.dumps({
                "action": "search",
                "queries": ["indoor thermal comfort targeted"],
                "reason": "补足必选条件",
            }, ensure_ascii=False)

        seen_rules = []

        def capture_filter(papers, r, path):
            seen_rules.append(dict(r))
            excludes = [str(x).casefold() for x in (r.get("exclude") or [])]
            kept = []
            for p in papers:
                text = f"{p.get('title') or ''} {p.get('abstract') or ''}".casefold()
                if any(term and term in text for term in excludes):
                    continue
                kept.append(p)
            return kept

        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_intent.metadata_filter", side_effect=capture_filter), \
                patch("core.explore_ai._complete", side_effect=fake_complete), \
                patch("core.explore_agent.MAX_ROUNDS", 2):
            result = explore_agent.run(params, rule, {}, planned=True)
        judged_titles = {
            c["title"] for payload in judge_calls for c in payload["candidates"]
        }
        self.assertIn("Indoor thermal comfort study", judged_titles)
        self.assertIn("Review of thermal comfort", judged_titles)
        self.assertEqual(len(search_calls), 2)
        self.assertEqual(search_calls[1]["keywords"], "indoor thermal comfort targeted")
        self.assertEqual(result["agent"]["rounds"][0]["coverage_gaps"], ["室内研究"])
        self.assertEqual(decision_calls[0][1]["coverage_gaps"], ["室内研究"])
        self.assertEqual(decision_calls[0][1]["criteria"][0]["label"], "室内研究")
        self.assertIn("coverage_gaps", decision_calls[0][0])
        self.assertTrue(all("banned-term" not in t for t in judged_titles))
        self.assertEqual(seen_rules[0]["exclude"], ["banned-term"])

        old_adaptive = dict(rule)
        old_adaptive.pop("hard_exclude")
        seen_rules.clear()
        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_intent.metadata_filter", side_effect=capture_filter), \
                patch("core.explore_ai._complete", side_effect=fake_complete), \
                patch("core.explore_agent.MAX_ROUNDS", 1):
            explore_agent.run(params, old_adaptive, {}, planned=True)
        self.assertEqual(seen_rules[0]["exclude"], [])

        # Legacy agent rule keeps ordinary exclude behavior.
        legacy = {
            "queries": ["indoor thermal comfort"],
            "concepts": [],
            "exclude": ["review"],
            "year_from": 0,
            "year_to": 0,
            "type": "",
            "cas": [],
            "jcr": [],
            "scu": [],
            "top": False,
            "limit": 50,
            "note": "",
        }
        seen_rules.clear()
        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_intent.metadata_filter", side_effect=capture_filter), \
                patch("core.explore_ai._complete", side_effect=fake_complete), \
                patch("core.explore_agent.MAX_ROUNDS", 1):
            explore_agent.run(params, legacy, {}, planned=True)
        self.assertEqual(seen_rules[0]["exclude"], ["review"])


    def test_shared_quote_conflict_detected_even_when_initially_irrelevant(self):
        criteria = [
            {"label": "计算主导", "kind": "must", "terms": ["DFT"]},
            {"label": "排除纯实验", "kind": "exclude", "terms": ["experimental synthesis"]},
        ]
        p = paper(
            1,
            "DFT screening with experimental validation",
            "DFT screening guided experimental synthesis for validation.",
        )
        result = explore_agent._judge_one(
            p,
            {
                "tier": "irrelevant",
                "reason": "模型初判不相关",
                "evidence": "DFT screening guided experimental synthesis",
                "checks": [
                    {
                        "label": "计算主导",
                        "kind": "must",
                        "status": "met",
                        "evidence": "DFT screening guided experimental synthesis",
                    },
                    {
                        "label": "排除纯实验",
                        "kind": "exclude",
                        "status": "met",
                        "evidence": "DFT screening guided experimental synthesis",
                    },
                ],
            },
            criteria,
        )
        self.assertEqual(result["tier"], "uncertain")
        self.assertTrue(result.get("conflict"))
        self.assertEqual([c["status"] for c in result["checks"]], ["met", "met"])

        legitimate = explore_agent._judge_one(
            paper(2, "Experimental synthesis only", "Experimental synthesis only."),
            {
                "tier": "irrelevant",
                "reason": "明确只做实验合成",
                "evidence": "Experimental synthesis only",
                "checks": [
                    {
                        "label": "计算主导",
                        "kind": "must",
                        "status": "unknown",
                        "evidence": "",
                    },
                    {
                        "label": "排除纯实验",
                        "kind": "exclude",
                        "status": "met",
                        "evidence": "Experimental synthesis only",
                    },
                ],
            },
            criteria,
        )
        self.assertEqual(legitimate["tier"], "irrelevant")
        self.assertNotIn("conflict", legitimate)
        self.assertEqual(legitimate["checks"][1]["status"], "met")

    def test_coverage_gaps_need_verified_met_across_judged_papers(self):
        criteria = [
            {"label": "条件甲", "kind": "must", "terms": []},
            {"label": "条件乙", "kind": "must", "terms": []},
            {"label": "排除丙", "kind": "exclude", "terms": []},
        ]
        p1 = paper(1, "A", "abstract")
        p1["agent_tier"] = "high"
        p1["agent_checks"] = [
            {"label": "条件甲", "kind": "must", "status": "met", "evidence": "a"},
            {"label": "条件乙", "kind": "must", "status": "partial", "evidence": "b"},
        ]
        p2 = paper(2, "B", "abstract")
        p2["agent_tier"] = "uncertain"
        p2["agent_checks"] = [
            {"label": "条件甲", "kind": "must", "status": "unmet", "evidence": "x"},
            {"label": "条件乙", "kind": "must", "status": "unknown", "evidence": ""},
        ]
        self.assertEqual(
            explore_agent._coverage_gaps([p1, p2], criteria), ["条件乙"]
        )

        partial_only = paper(3, "C", "abstract")
        partial_only["agent_tier"] = "uncertain"
        partial_only["agent_checks"] = [
            {"label": "条件甲", "kind": "must", "status": "partial", "evidence": "a"},
            {"label": "条件乙", "kind": "must", "status": "met", "evidence": "b"},
        ]
        self.assertEqual(
            explore_agent._coverage_gaps([partial_only], criteria), ["条件甲"]
        )

        failed = paper(4, "D", "abstract")
        failed["agent_tier"] = "uncertain"
        failed["agent_error"] = "模型超时"
        failed["agent_checks"] = [
            {"label": "条件甲", "kind": "must", "status": "unknown", "evidence": ""},
            {"label": "条件乙", "kind": "must", "status": "unknown", "evidence": ""},
        ]
        unjudged = paper(5, "E", "abstract")
        unjudged["agent_tier"] = "uncertain"
        unjudged["agent_unjudged"] = True
        self.assertEqual(explore_agent._coverage_gaps([failed, unjudged], criteria), [])

    def test_method_leadership_instruction_is_generic_causal(self):
        instruction = explore_agent._judge_instruction("skill", self.criteria)
        self.assertIn("因果链", instruction)
        self.assertIn("候选选择", instruction)
        self.assertIn("核心发现", instruction)
        self.assertIn("事后验证", instruction)
        self.assertIn("任何学科", instruction)

    def test_large_pool_adaptive_budget_caps_rounds_and_keeps_pool_total(self):
        criteria = [{"label": "室内研究", "kind": "must", "terms": ["indoor"]}]
        rule = {
            "queries": ["indoor thermal comfort"],
            "concepts": [],
            "exclude": ["model-only-exclude"],
            "hard_exclude": [],
            "criteria": criteria,
            "year_from": 0,
            "year_to": 0,
            "type": "",
            "cas": [],
            "jcr": [],
            "scu": [],
            "top": False,
            "limit": 200,
            "note": "",
        }
        params = dict(
            mode="keyword",
            query="q",
            keywords="indoor thermal comfort",
            extra_queries=[],
            sources=["openalex"],
            year_from=0,
            year_to=0,
            type="",
            limit=200,
            deep=False,
            journal_scope=None,
            agent=True,
            db_path="",
        )
        pool = [
            paper(i, f"Indoor study {i}", "indoor thermal comfort evidence.")
            for i in range(1, 71)
        ]
        search_calls = []
        decision_calls = []
        judge_calls = []

        def fake_search(call_params):
            search_calls.append(copy.deepcopy(call_params))
            return {
                "papers": [copy.deepcopy(p) for p in pool],
                "pool": [copy.deepcopy(p) for p in pool],
                "total": len(pool),
                "queries": [],
                "warnings": [],
            }

        def fake_complete(config, instruction, payload, limit=4096):
            if "candidates" in payload:
                judge_calls.append(payload)
                return json.dumps([
                    {
                        "id": c["id"],
                        "tier": "high",
                        "reason": "ok",
                        "evidence": "indoor thermal comfort",
                        "checks": [
                            {
                                "label": "室内研究",
                                "kind": "must",
                                "status": "met",
                                "evidence": "indoor thermal comfort",
                            }
                        ],
                    }
                    for c in payload["candidates"]
                ], ensure_ascii=False)
            decision_calls.append(payload)
            return json.dumps({
                "action": "search",
                "queries": [f"indoor thermal comfort followup {len(decision_calls)}"],
                "reason": "继续补充",
            }, ensure_ascii=False)

        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_intent.metadata_filter", side_effect=lambda ps, r, path: ps), \
                patch("core.explore_ai._complete", side_effect=fake_complete), \
                patch("core.explore_agent.MAX_ROUNDS", 3):
            result = explore_agent.run(params, rule, {}, planned=True)
        rounds = result["agent"]["rounds"]
        self.assertEqual(len(search_calls), 3)
        self.assertEqual(len(decision_calls), 2)
        self.assertEqual([r["candidates"] for r in rounds], [42, 18, 3])
        self.assertEqual([r["deferred"] for r in rounds], [28, 10, 7])
        self.assertEqual([r["judged"] for r in rounds], [42, 18, 3])
        self.assertEqual(result["agent"]["pool_total"], 70)
        self.assertEqual(result["agent"]["judged"], 63)
        self.assertEqual(result["agent"]["unjudged"], 0)
        self.assertEqual(result["agent"]["budget"]["model_calls"], 24)
        self.assertEqual(len(result["papers"]), 63)
        self.assertTrue(any("28 篇未进入本轮判读" in w for w in result["warnings"]))
        self.assertEqual(len(judge_calls), 14 + 6 + 1)

    def test_no_network_followup_without_budget_to_judge_results(self):
        criteria = [{"label": "室内研究", "kind": "must", "terms": ["indoor"]}]
        rule = {
            "queries": ["indoor thermal comfort"],
            "concepts": [],
            "exclude": [],
            "hard_exclude": [],
            "criteria": criteria,
            "year_from": 0,
            "year_to": 0,
            "type": "",
            "cas": [],
            "jcr": [],
            "scu": [],
            "top": False,
            "limit": 50,
            "note": "",
        }
        params = dict(
            mode="keyword",
            query="q",
            keywords="indoor thermal comfort",
            extra_queries=[],
            sources=["openalex"],
            year_from=0,
            year_to=0,
            type="",
            limit=50,
            deep=False,
            journal_scope=None,
            agent=True,
            db_path="",
        )
        pool = [
            paper(i, f"Indoor study {i}", "indoor thermal comfort evidence.")
            for i in range(1, 21)
        ]
        search_calls = []
        decision_calls = []

        def fake_search(call_params):
            search_calls.append(copy.deepcopy(call_params))
            return {
                "papers": [copy.deepcopy(p) for p in pool],
                "pool": [copy.deepcopy(p) for p in pool],
                "total": len(pool),
                "queries": [],
                "warnings": [],
            }

        def fake_complete(config, instruction, payload, limit=4096):
            if "candidates" in payload:
                return json.dumps([
                    {
                        "id": c["id"],
                        "tier": "high",
                        "reason": "ok",
                        "evidence": "indoor thermal comfort",
                        "checks": [
                            {
                                "label": "室内研究",
                                "kind": "must",
                                "status": "met",
                                "evidence": "indoor thermal comfort",
                            }
                        ],
                    }
                    for c in payload["candidates"]
                ], ensure_ascii=False)
            decision_calls.append(payload)
            return json.dumps({
                "action": "search",
                "queries": [f"indoor thermal comfort another {len(decision_calls)}"],
                "reason": "继续补充",
            }, ensure_ascii=False)

        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_intent.metadata_filter", side_effect=lambda ps, r, path: ps), \
                patch("core.explore_ai._complete", side_effect=fake_complete), \
                patch("core.explore_agent.MAX_ROUNDS", 3), \
                patch("core.explore_agent.MAX_MODEL_CALLS", 5):
            result = explore_agent.run(params, rule, {}, planned=True)
        self.assertEqual(len(search_calls), 2)
        self.assertEqual(result["agent"]["stop"], "budget")
        self.assertEqual(result["agent"]["budget"]["model_calls"], 5)
        self.assertTrue(
            any("不足以判断后续检索结果" in w for w in result["warnings"])
        )


if __name__ == "__main__":
    unittest.main()
