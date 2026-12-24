"""Offline guards for adaptive plan schema, criteria requirements and literal exclusions."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import explore_intent


CONFIG = {"llm": {"provider": "mock", "mock": {"model": "mock-model"}}}


def adaptive_payload(**overrides):
    payload = {
        "queries": ["epoxy water diffusion"],
        "concepts": [{"label": "环氧树脂", "terms": ["epoxy"]}],
        "criteria": [
            {
                "label": "主要贡献为分子模拟",
                "kind": "must",
                "terms": ["molecular dynamics", "simulation"],
            }
        ],
        "exclude": [],
        "hard_exclude": [],
        "author_name": "",
        "institution": "",
        "role": "any",
        "year_from": 0,
        "year_to": 0,
        "type": "",
        "cas": [],
        "jcr": [],
        "scu": [],
        "top": False,
        "limit": 0,
        "note": "",
    }
    payload.update(overrides)
    return payload


class AdaptivePlanGuardTests(unittest.TestCase):
    def plan(self, payload, query="环氧树脂中水分子扩散的分子模拟研究"):
        with patch(
            "core.explore_ai._complete", return_value=json.dumps(payload, ensure_ascii=False)
        ) as complete:
            rule = explore_intent.plan(CONFIG, query, adaptive=True)
        return rule, complete

    def test_prompt_requires_single_json_and_explicit_positive_criteria(self):
        rule, complete = self.plan(adaptive_payload())
        prompt = complete.call_args[0][1]
        for phrase in (
            "criteria",
            "研究设计",
            "关键研究结果",
            "主要贡献",
            "附带提及",
            "正向",
            "双重否定",
            "只有",
            "单个",
            "完整 JSON",
            "空数组",
        ):
            self.assertIn(phrase, prompt)
        self.assertEqual(complete.call_count, 1)
        self.assertEqual(rule["criteria"][0]["kind"], "must")

    def test_generated_plan_ignores_model_exclude_and_hard_exclude(self):
        payload = adaptive_payload(
            exclude=["review", "experimental"],
            hard_exclude=["review", "中文词", "https://example.test"],
        )
        rule, _ = self.plan(payload)
        self.assertEqual(rule["exclude"], [])
        self.assertEqual(rule["hard_exclude"], [])
        self.assertEqual(rule["criteria"][0]["terms"], ["molecular dynamics", "simulation"])

    def test_thematic_plan_requires_nonempty_meaningful_criteria(self):
        for criteria in (
            None,
            [],
            [{}],
            [{"label": "   ", "kind": "must", "terms": []}],
            [{"label": "", "kind": "prefer", "terms": []}],
        ):
            payload = adaptive_payload()
            if criteria is None:
                payload.pop("criteria")
            else:
                payload["criteria"] = criteria
            with self.subTest(criteria=criteria):
                with patch(
                    "core.explore_ai._complete",
                    return_value=json.dumps(payload, ensure_ascii=False),
                ) as complete:
                    with self.assertRaises(ValueError) as ctx:
                        explore_intent.plan(CONFIG, "环氧树脂水分子扩散模拟", adaptive=True)
                message = str(ctx.exception)
                self.assertIn("criteria", message)
                self.assertIn("重新生成计划", message)
                self.assertEqual(complete.call_count, 1)

    def test_author_plan_with_topic_still_requires_criteria(self):
        payload = adaptive_payload(author_name="Dingguo Xu", criteria=[])
        with self.assertRaises(ValueError):
            self.plan(payload)

    def test_pure_author_plan_is_exempt_from_criteria(self):
        payload = adaptive_payload(
            queries=[],
            concepts=[],
            criteria=[],
            author_name="Dingguo Xu",
            institution="Sichuan University",
            role="corresponding",
        )
        rule, _ = self.plan(payload, query="四川大学 Dingguo Xu 通讯作者")
        self.assertEqual(rule["queries"], [])
        self.assertEqual(rule["concepts"], [])
        self.assertEqual(rule["criteria"], [])
        self.assertEqual(rule["author_name"], "Dingguo Xu")
        self.assertEqual(rule["role"], "corresponding")

    def test_label_only_or_terms_only_criterion_is_accepted(self):
        label_only = adaptive_payload(
            criteria=[{"label": "主要贡献是实验表征", "kind": "must", "terms": []}]
        )
        rule, _ = self.plan(label_only)
        self.assertEqual(rule["criteria"][0]["label"], "主要贡献是实验表征")
        terms_only = adaptive_payload(
            criteria=[{"label": "", "kind": "prefer", "terms": ["perovskite"]}]
        )
        rule, _ = self.plan(terms_only)
        self.assertEqual(rule["criteria"][0]["label"], "perovskite")

    def test_guidance_only_keeps_legacy_plan_but_parses_new_schema(self):
        legacy = {
            "queries": ["epoxy water diffusion"],
            "concepts": [{"label": "环氧树脂", "terms": ["epoxy"]}],
        }
        with patch(
            "core.explore_ai._complete", return_value=json.dumps(legacy, ensure_ascii=False)
        ):
            rule = explore_intent.plan(CONFIG, "环氧树脂水分子扩散", guidance="领域规划")
        self.assertNotIn("criteria", rule)
        self.assertEqual(rule["queries"], ["epoxy water diffusion"])
        author = adaptive_payload(
            queries=[], concepts=[], criteria=[], author_name="Dingguo Xu", role="corresponding"
        )
        with patch(
            "core.explore_ai._complete", return_value=json.dumps(author, ensure_ascii=False)
        ) as complete:
            rule = explore_intent.plan(CONFIG, "Dingguo Xu", guidance="skill")
        self.assertIn("criteria", complete.call_args[0][1])
        self.assertEqual(rule["author_name"], "Dingguo Xu")
        self.assertEqual(rule["criteria"], [])

    def test_explicit_agent_requires_strict_criteria_and_clean_prompt(self):
        legacy = {
            "queries": ["epoxy water diffusion"],
            "concepts": [{"label": "环氧树脂", "terms": ["epoxy"]}],
        }
        with patch(
            "core.explore_ai._complete", return_value=json.dumps(legacy, ensure_ascii=False)
        ):
            with self.assertRaises(ValueError):
                explore_intent.plan(CONFIG, "环氧树脂水分子扩散", agent=True)
        with patch(
            "core.explore_ai._complete",
            return_value=json.dumps(adaptive_payload(), ensure_ascii=False),
        ) as complete:
            explore_intent.plan(CONFIG, "环氧树脂水分子扩散", adaptive=True)
        prompt = complete.call_args[0][1]
        self.assertNotIn("exclude 仅放明确排除的英文术语", prompt)
        self.assertNotIn("将 review 放入 exclude", prompt)
        self.assertIn("exclude 与 hard_exclude 必须是空数组", prompt)

    def test_new_agent_plan_without_valid_criteria_rejected_before_launch(self):
        from core.explorer import params_for

        for criteria in ([], [{}], [{"label": "  ", "kind": "must", "terms": []}]):
            with self.subTest(criteria=criteria):
                with self.assertRaisesRegex(ValueError, "判据"):
                    params_for(
                        {
                            "mode": "sentence",
                            "agent": True,
                            "query": "环氧树脂水分子扩散",
                            "adaptive_plan": adaptive_payload(criteria=criteria),
                        }
                    )
        with self.assertRaisesRegex(ValueError, "确认作者"):
            params_for(
                {
                    "mode": "sentence",
                    "agent": True,
                    "query": "四川大学 Dingguo Xu 通讯论文",
                    "adaptive_plan": adaptive_payload(
                        criteria=[], author_name="Dingguo Xu", role="corresponding"
                    ),
                }
            )
        saved = params_for(
            {
                "mode": "sentence",
                "agent": True,
                "query": "q",
                "adaptive_plan": adaptive_payload(criteria=[]),
            },
            validate_adaptive=False,
        )
        self.assertIs(saved["agent"], True)

    def test_legacy_plan_is_unaffected(self):
        legacy = {
            "queries": ["epoxy water diffusion"],
            "concepts": [{"label": "环氧树脂", "terms": ["epoxy"]}],
            "exclude": ["review"],
            "year_from": 0,
            "year_to": 0,
            "type": "",
            "cas": [],
            "jcr": [],
            "scu": [],
            "top": False,
            "limit": 0,
            "note": "",
        }
        with patch(
            "core.explore_ai._complete", return_value=json.dumps(legacy, ensure_ascii=False)
        ):
            rule = explore_intent.plan(CONFIG, "环氧树脂水分子扩散")
        self.assertNotIn("criteria", rule)
        self.assertNotIn("hard_exclude", rule)
        self.assertEqual(rule["exclude"], ["review"])

    def test_user_edited_hard_exclude_is_validated_and_preserved_on_reload(self):
        raw = adaptive_payload(
            hard_exclude=[
                "review",
                "中文词",
                "https://example.test",
                "",
                "review",
                "editorial",
                "comment",
                "erratum",
                "retraction",
                "letter",
                "news",
                "corrigendum",
                "book",
                "chapter",
                "thesis",
                "preprint",
            ],
            criteria=[
                {"label": "研究设计", "kind": "must", "terms": ["simulation"]},
                {"label": "附带提及", "kind": "exclude", "terms": ["review"]},
            ],
        )
        first = explore_intent.validate_adaptive(raw)
        self.assertEqual(len(first["hard_exclude"]), 12)
        self.assertEqual(first["hard_exclude"][:2], ["review", "editorial"])
        self.assertNotIn("中文词", first["hard_exclude"])
        self.assertEqual(first["criteria"][0]["terms"], ["simulation"])
        reloaded = explore_intent.validate_adaptive(json.loads(json.dumps(first)))
        self.assertEqual(reloaded["hard_exclude"], first["hard_exclude"])
        self.assertEqual(reloaded["criteria"], first["criteria"])
        self.assertEqual(reloaded["exclude"], [])

    def test_literal_filter_uses_hard_exclude_only_for_adaptive_plans(self):
        papers = [
            {"title": "Molecular simulation of epoxy water diffusion", "abstract": "Perovskite catalysis comparison."},
            {"title": "Review of epoxy water diffusion", "abstract": "A review article."},
        ]
        adaptive = {
            "queries": ["epoxy diffusion"],
            "concepts": [],
            "criteria": [{"label": "模拟", "kind": "must", "terms": ["simulation"]}],
            "exclude": ["review"],
            "hard_exclude": [],
        }
        ordinary = {
            "queries": ["epoxy diffusion"],
            "concepts": [],
            "exclude": ["review"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            kept = explore_intent.metadata_filter(papers, adaptive, tmp)
            self.assertEqual([p["title"] for p in kept], [
                "Molecular simulation of epoxy water diffusion",
                "Review of epoxy water diffusion",
            ])
            adaptive["hard_exclude"] = ["review"]
            kept = explore_intent.metadata_filter(papers, adaptive, tmp)
            self.assertEqual([p["title"] for p in kept], [
                "Molecular simulation of epoxy water diffusion",
            ])
            kept = explore_intent.metadata_filter(papers, ordinary, tmp)
            self.assertEqual([p["title"] for p in kept], [
                "Molecular simulation of epoxy water diffusion",
            ])

    def test_screen_ignores_model_exclude_and_honors_user_hard_exclude(self):
        papers = [
            {"title": "Epoxy diffusion simulation", "abstract": "A simulation study."},
            {"title": "Epoxy diffusion review", "abstract": "A review study."},
        ]
        rule = {
            "queries": ["epoxy diffusion"],
            "concepts": [],
            "criteria": [{"label": "模拟", "kind": "must", "terms": ["simulation"]}],
            "exclude": ["review"],
            "hard_exclude": [],
            "cas": [],
            "jcr": [],
            "scu": [],
            "top": False,
            "limit": 0,
            "note": "",
        }
        with tempfile.TemporaryDirectory() as tmp:
            result = {"papers": [dict(p) for p in papers], "warnings": []}
            explore_intent.screen(result, rule, tmp)
            self.assertEqual(len(result["papers"]), 2)
            rule["hard_exclude"] = ["review"]
            result = {"papers": [dict(p) for p in papers], "warnings": []}
            explore_intent.screen(result, rule, tmp)
            self.assertEqual([p["title"] for p in result["papers"]], ["Epoxy diffusion simulation"])


if __name__ == "__main__":
    unittest.main()
