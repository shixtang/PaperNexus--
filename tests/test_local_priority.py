"""Targeted offline tests for local queue pre-selection."""
import unittest
from unittest.mock import patch

from core import track_profiles as tp
from local_priority import rank_candidates
from processing import build_queue, build_score_plan


def row(aid, title, *, abstract="", source="s", queued_at="2026-01-01", **extra):
    data = {
        "id": aid, "title": title, "abstract": abstract, "journal": source,
        "processing_status": "eligible", "queued_at": queued_at,
    }
    data.update(extra)
    return data


class LocalPriorityTests(unittest.TestCase):
    def test_rank_aliases_plurals_title_weight_and_chinese(self):
        topics = {
            1: ["MOFs"],
            2: ["large language models"],
            3: ["AI agent"],
            4: ["GCMC"],
            5: ["ethane", "ethylene"],
            6: ["metal-organic frameworks membrane"],
            7: ["乙烷乙烯分离"],
            8: ["unrelated catalysis"],
            10: ["metal-organic frameworks membrane"],
            11: ["metal-organic frameworks membrane"],
        }
        rows = [
            row(1, "Metal-organic frameworks for gas separation"),
            row(2, "LLMs in chemistry"),
            row(3, "Agentic AI for materials discovery"),
            row(4, "Grand canonical Monte Carlo simulation"),
            row(5, "C2H6/C2H4 separation"),
            row(6, "MOF membranes", abstract="MOF membranes"),
            row(7, "用于乙烷/乙烯分离的金属有机框架"),
            row(8, "MOF membranes"),
        ]
        rows[6]["title_zh"] = ""
        rows.append(row(9, "MOF membrane", abstract="MOF membrane"))
        rows.append(row(10, "MOF membrane", abstract="MOF membrane"))
        rows.append(row(11, "something", abstract="MOF membrane"))
        rows.append(row(12, "nothing relevant"))
        scores = rank_candidates(rows, topics)
        for aid in (1, 2, 3, 4, 5, 6, 7):
            self.assertGreater(scores[aid], 0.0, aid)
        self.assertEqual(scores[8], 0.0)
        self.assertGreater(scores[10], scores[11])
        self.assertEqual(scores[12], 0.0)
        self.assertTrue(all(0.0 <= value <= 1.0 for value in scores.values()))

    def test_high_relevance_old_row_wins_small_budget_across_sources(self):
        cfg = {"research_topics": ["MOF ethane ethylene separation"]}
        rows = [
            row(1, "ordinary paper", source="a", queued_at="2026-01-01"),
            row(2, "another ordinary paper", source="a", queued_at="2026-01-01"),
            row(3, "MOF adsorbs ethane and ethylene for separation", source="b",
                queued_at="2025-12-01"),
        ]
        selected = build_queue(rows, cfg, budget=2, run_date="2026-01-02")
        self.assertEqual([r["id"] for r in selected][0], 3)
        self.assertEqual(len({r["id"] for r in selected}), 2)
        self.assertGreater(selected[0]["_local_priority"], selected[1]["_local_priority"])

    @patch("processing.semantic_matches", return_value={})
    def test_topic_isolation_in_plan_and_manual_queue(self, vectors):
        cfg = {"research_topics": ["MOF"]}
        default_rows = [row(1, "ordinary", queued_at="2026-01-01")]
        profile = {"id": 7, "revision": 1, "name": "p", "topics": ["catalysis"], "threshold": 5}
        pending = [row(2, "MOF membranes", queued_at="2026-01-02")]
        entries, _ = build_score_plan(default_rows, [(profile, pending)], budget=1,
                                     config=cfg, run_date="2026-01-03", new_ids=None)
        self.assertEqual([e["article"]["id"] for e in entries], [1])
        self.assertEqual(entries[0]["article"]["_local_priority"], 0.0)

        rows = [
            row(1, "MOF membranes", source="a", queued_at="2026-01-01"),
            row(2, "catalysis paper", source="a", queued_at="2026-01-02"),
        ]
        selected = build_queue(rows, cfg, budget=1, run_date="2026-01-02",
                               research_topics=["catalysis"])
        self.assertEqual([r["id"] for r in selected], [2])
        with patch.object(tp, "_pending_rows", return_value=rows):
            manual = tp._queue(None, profile, cfg, 1)
        self.assertEqual([r["id"] for r in manual], [2])

    @patch("processing.semantic_matches", return_value={1: 0.0, 2: 0.85})
    def test_semantic_match_promotes_without_overwriting_ai_score(self, vectors):
        rows = [row(1, "ordinary", relevance=3), row(2, "related paraphrase", relevance=7)]
        selected = build_queue(rows, {"research_topics": ["gas adsorption"]}, budget=1,
                               use_vectors=True)
        self.assertEqual(selected[0]["id"], 2)
        self.assertTrue(selected[0]["_vector_match"])
        self.assertEqual(selected[0]["relevance"], 7)

    def test_no_match_preserves_old_new_then_source_rotation(self):
        cfg = {"research_topics": ["MOF"]}
        rows = [
            row(1, "ordinary", source="a", queued_at="2025-01-01"),
            row(2, "ordinary", source="b", queued_at="2025-01-01"),
            row(3, "ordinary new", source="a", queued_at="2026-01-02"),
        ]
        selected = build_queue(rows, cfg, budget=2, run_date="2026-01-02", new_ids={3})
        self.assertEqual([r["id"] for r in selected], [3, 1])
        self.assertTrue(all(r["_local_priority"] == 0.0 for r in selected))

    def test_retry_quota_is_shared_across_buckets(self):
        cfg = {"research_topics": ["MOF"]}
        rows = [
            row(1, "MOF membranes", source="a", queued_at="2026-01-01",
                score_status="failed"),
            row(2, "MOF membranes", source="a", queued_at="2026-01-01"),
            row(3, "ordinary retry", source="b", queued_at="2026-01-02",
                score_status="failed"),
            row(4, "ordinary ok", source="b", queued_at="2026-01-02"),
        ]
        selected = build_queue(rows, cfg, budget=4, run_date="2026-01-03")
        ids = [r["id"] for r in selected]
        self.assertIn(1, ids)
        self.assertNotIn(3, ids)
        self.assertEqual(len(ids), len(set(ids)))
        retries = [r for r in selected if r.get("score_status") == "failed"]
        self.assertLessEqual(len(retries), 1)

    def test_ordinary_candidates_retained_and_shortfall_complemented(self):
        cfg = {"research_topics": ["MOF"]}
        rows = [row(i, f"MOF membranes {i}", source="a", queued_at="2026-01-01")
                for i in range(1, 11)]
        rows.append(row(11, "ordinary paper", source="b", queued_at="2026-01-02"))
        selected = build_queue(rows, cfg, budget=5, run_date="2026-01-03")
        ids = [r["id"] for r in selected]
        self.assertEqual(len(ids), 5)
        self.assertIn(11, ids)
        self.assertEqual(len(ids), len(set(ids)))

        few = rows[:2] + [row(21, "ordinary", source="c", queued_at="2026-01-02")]
        selected = build_queue(few, cfg, budget=3, run_date="2026-01-03")
        self.assertEqual(len(selected), 3)
        self.assertEqual([r["id"] for r in selected][:2], [1, 2])


if __name__ == "__main__":
    unittest.main()
