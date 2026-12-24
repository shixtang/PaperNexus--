"""Offline incremental collection checks using the pipeline's disposable fixtures."""
import json
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

import main
import test_p0_pipeline_budget as pipeline
import test_tracking_dashboard as dashboard
from core import track_profiles as tp
from core.analyzer import LLMAnalyzer, LLMResponseParseError
from core.db import Database
from core.fetcher import JournalFetcher
from core.workbench import open_profiles
from processing import build_queue


class IncrementalMonitor(unittest.TestCase):
    def test_shared_request_cached_and_revised(self):
        fixture = pipeline.P0PipelineTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        cfg = fixture.config
        cfg["output"]["email"]["enabled"] = False
        cfg["research_topics"] = ["default interest"]
        Database(cfg["database"]["path"]).close()
        with closing(open_profiles(cfg)) as conn:
            p = tp.save_profile(conn, dict(name="test", topics=["adsorption"], enabled=True))
        fixture.articles = [fixture.article(1)]
        analyzer = object.__new__(LLMAnalyzer)
        analyzer.model = "offline"
        key = f"profile:{p['id']}"
        scores = {"default": {"score": 1, "reason": "low"}, key: {"score": 9, "reason": "high"}}
        analyzer._call_llm = Mock(return_value=json.dumps({"scores": scores}))
        with patch.object(main.LLMAnalyzer, "score_directions", analyzer.score_directions, create=True):
            first = main.run_once(cfg, pipeline.DAY)
            self.assertEqual((first["merge_savings"], first["new_article_scored"], first["profile_scored"]), (1, 1, 1))
            second = main.run_once(cfg, pipeline.DAY)
            self.assertEqual(second["score_attempted"], 0)
            analyzer._call_llm.assert_called_once()
            with closing(open_profiles(cfg)) as conn:
                self.assertEqual(conn.execute("SELECT relevance FROM articles").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT score FROM track_profile_scores").fetchone()[0], 9)
                tp.save_profile(conn, dict(id=p["id"], topics=["new interest"]))
            analyzer._call_llm.return_value = json.dumps({"scores": {key: scores[key]}})
            third = main.run_once(cfg, pipeline.DAY)
            self.assertEqual((third["profile_scored"], third["backlog_scored"], third["scored_ok"]), (1, 1, 0))
            self.assertNotIn("default interest", analyzer._call_llm.call_args.args[0])
            self.assertEqual(analyzer._call_llm.call_count, 2)

    def test_missing_direction_never_copies_default(self):
        analyzer = object.__new__(LLMAnalyzer)
        analyzer.model = "offline"
        analyzer._call_llm = Mock(return_value='{"scores":{"default":{"score":8}}}')
        result = analyzer.score_directions({"title":"a"}, [{"key":"default"}, {"key":"profile:1"}])
        self.assertEqual(set(result), {"default"})
        self.assertEqual(result["default"]["score"], 8.0)
        analyzer._call_llm.return_value = json.dumps({
            "default": {"score": 8, "reason": "ok"},
            "profile:1": {"score": "bad"},
        })
        result = analyzer.score_directions({"title":"a"}, [{"key":"default"}, {"key":"profile:1"}])
        self.assertEqual(set(result), {"default"})
        analyzer._call_llm.return_value = '{"scores":{"profile:1":{"score":"bad"}}}'
        with self.assertRaises(LLMResponseParseError):
            analyzer.score_directions({"title":"a"}, [{"key":"default"}, {"key":"profile:1"}])

    def test_partial_direction_retries_next_round_without_extra_call(self):
        fixture = pipeline.P0PipelineTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        cfg = fixture.config
        cfg["output"]["email"]["enabled"] = False
        cfg["research_topics"] = ["default interest"]
        Database(cfg["database"]["path"]).close()
        with closing(open_profiles(cfg)) as conn:
            p = tp.save_profile(conn, dict(name="test", topics=["adsorption"], enabled=True))
        fixture.articles = [fixture.article(1)]
        analyzer = object.__new__(LLMAnalyzer)
        analyzer.model = "offline"
        key = f"profile:{p['id']}"
        analyzer._call_llm = Mock(side_effect=[
            json.dumps({"scores": {"default": {"score": 1, "reason": "low"}}}),
            json.dumps({"scores": {key: {"score": 9, "reason": "high"}}}),
        ])
        with patch.object(main.LLMAnalyzer, "score_directions", analyzer.score_directions, create=True):
            first = main.run_once(cfg, pipeline.DAY)
            self.assertEqual(
                (first["score_attempted"], first["merge_savings"],
                 first["partial_score_failures"], first["profile_scored"], first["profile_failed"]),
                (1, 0, 1, 0, 1))
            self.assertEqual(analyzer._call_llm.call_count, 1)
            with closing(open_profiles(cfg)) as conn:
                self.assertEqual(conn.execute("SELECT relevance FROM articles").fetchone()[0], 1)
                row = conn.execute("SELECT score, error FROM track_profile_scores").fetchone()
                self.assertIsNone(row[0])
                self.assertTrue(row[1])
            second = main.run_once(cfg, pipeline.DAY)
            self.assertEqual(
                (second["profile_scored"], second["profile_failed"],
                 second["merge_savings"], second["score_attempted"]),
                (1, 0, 0, 1))
            self.assertEqual(analyzer._call_llm.call_count, 2)
            self.assertIn(key, analyzer._call_llm.call_args.args[0])
            with closing(open_profiles(cfg)) as conn:
                self.assertEqual(conn.execute("SELECT score FROM track_profile_scores").fetchone()[0], 9)
                self.assertEqual(conn.execute("SELECT relevance FROM articles").fetchone()[0], 1)

    @patch("integrations.openalex.search_works_page")
    def test_second_page_error_keeps_first_page_without_advancing(self, get):
        f = JournalFetcher({"_run_date": "2026-12-24"})
        self.addCleanup(f.close)
        work = dict(title="one", doi="10.1/test", abstract="", authors="", url="https://example.org")
        get.side_effect = [([work], {"next_cursor": "page:2", "truncated": True}), RuntimeError("HTTP 401")]
        rows = f._fetch_openalex_source({"query": "MOF"})
        self.assertEqual([r["title"] for r in rows], ["one"])
        self.assertFalse(f._source_status()["complete"])
        self.assertTrue(f._source_status()["truncated"])
        get.side_effect = RuntimeError("HTTP 401")
        with self.assertRaises(RuntimeError):
            f._fetch_openalex_source({"query": "MOF"})

    def test_partial_missing_default_keeps_profile(self):
        analyzer = object.__new__(LLMAnalyzer)
        analyzer.model = "offline"
        analyzer._call_llm = Mock(return_value='{"scores":{"profile:1":{"score":9,"reason":"match"}}}')
        result = analyzer.score_directions({"title":"a"}, [{"key":"default"}, {"key":"profile:1"}])
        self.assertEqual(set(result), {"profile:1"})
        self.assertEqual(result["profile:1"]["score"], 9)
        self.assertIn('"default":', analyzer._call_llm.call_args.args[0])

    def test_new_first(self):
        rows = [dict(id=i, journal=str(i), processing_status="eligible") for i in (1, 2, 3)]
        self.assertEqual([r["id"] for r in build_queue(rows, budget=2, new_ids={3})], [3, 1])

    def test_today_excludes_read_and_older_records(self):
        fixture = dashboard.TrackingDashboardTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        for title in ("read", "queued", "new"):
            fixture.add(title, "2026-12-23")
        fixture.add("old", "2026-12-22")
        with fixture.db.get_connection() as conn:
            conn.execute("UPDATE articles SET read_status=title WHERE title IN ('read','queued')")
        for scope in ("unread", "relevant"):
            self.assertEqual(fixture.get(period="today", scope=scope)["total"], 2)
        self.assertEqual(fixture.get(period="today", scope="relevant", show_read=1)["total"], 3)

    @patch("integrations.openalex.search_works_page")
    def test_overlap_and_cursor(self, get):
        f = JournalFetcher({"_run_date": "2026-12-23"})
        self.addCleanup(f.close)
        get.side_effect = [([], {"next_cursor":"page2","truncated":True}), ([], {"complete":True})]
        f._fetch_openalex_source({"last_run":"2026-12-21","query":"example"})
        self.assertEqual(get.call_args_list[0].kwargs["from_date"], "2026-12-20")
        self.assertEqual(get.call_args.kwargs["cursor"], "page2")
        self.assertTrue(f._source_status()["complete"])
        get.side_effect = [([], {"next_cursor": "repeated", "truncated": True})] * 2
        f._fetch_openalex_source({"query": "example"})
        self.assertTrue(f._source_status()["truncated"])
        self.assertFalse(f._source_status()["complete"])
