"""Cross-module regressions for the Windows desktop and read-only web service."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml
import main
import web_server
from core.db import Database
from core.explorer import article_row


DAY = "2026-12-25"


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "library.db"
        self.config = dict(database={"path": str(self.path)},
                           output={"output_dir": str(self.root / "output")},
                           fetcher={"preview_cache_dir": str(self.root / "preview")},
                           web={"enable_scheduler": True, "enable_weekly_scheduler": True},
                           llm={"provider": "fake", "fake": {"api_key": ""}})
        self.yaml = self.root / "config.yaml"
        self.yaml.write_text(yaml.safe_dump(self.config), encoding="utf-8")

    def test_readonly_neither_initializes_nor_recovers_or_schedules(self):
        ro = dict(self.config, web=dict(self.config["web"], readonly=True))
        with self.assertRaisesRegex(ValueError, "已有数据库"):
            web_server.WebContext(self.yaml, config=ro)
        self.assertFalse(self.path.exists())
        writer = web_server.WebContext(self.yaml)
        self.addCleanup(writer.db.close)
        writer.db.task_start("live", trigger="manual", mode="default")
        with writer.explorer.connection() as db:
            db.execute("INSERT INTO explorations(name,params,status) VALUES('live','{}','running')")
        reader = web_server.WebContext(self.yaml, config=ro, recover=True)
        self.addCleanup(reader.db.close)
        with closing(reader.connect_db()) as db:
            self.assertEqual(db.execute("SELECT status FROM task_runs").fetchone()[0], "running")
            self.assertEqual(db.execute("SELECT status FROM explorations").fetchone()[0], "running")
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("DELETE FROM task_runs")
        with reader.explorer.connection() as db:
            self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
        self.assertEqual(reader.db.get_connection().execute("PRAGMA query_only").fetchone()[0], 1)
        with patch.object(reader.runner, "start_run") as start:
            reader.runner.start_scheduler()
            reader.runner._scheduler_tick(datetime(2026, 12, 27, 8), "08:00")
            start.assert_not_called()
            self.assertIsNone(reader.runner._scheduler_thread)
        self.assertFalse(reader.runner.start_run("manual")[0])

    def test_exclusive_writer_and_separate_cli_recovery(self):
        first = main.RunLock(self.config, web=True)
        first.acquire()
        try:
            with patch.object(web_server, "setup_logging"), patch.object(web_server, "WebContext") as ctx:
                with self.assertRaises(main.RunBusyError):
                    web_server.run_web_server(self.yaml)
                ctx.assert_not_called()
        finally:
            first.release()
        with patch.object(web_server, "setup_logging"), patch.object(web_server, "_serve",
                                                                    side_effect=OSError("port")):
            with self.assertRaisesRegex(OSError, "port"):
                web_server.run_web_server(self.yaml)
        first.acquire()
        first.release()
        db = Database(str(self.path))
        self.addCleanup(db.close)
        for trigger in ("cli", "batch", "manual"):
            db.task_start(trigger, trigger, "default")
        self.assertEqual(db.mark_interrupted_tasks(cli_only=True), 1)
        self.assertEqual(db.mark_interrupted_tasks(cli_only=False), 2)

    def test_weekly_modes_fail_before_start_and_preview_has_no_task_writes(self):
        runner = web_server.TaskRunner(self.config)
        runner.attach_db(Mock(list_task_runs=Mock(return_value=[])))
        with patch("web_server.threading.Thread") as thread:
            for mode in ("trial", "preview"):
                self.assertFalse(runner.start_run("manual", "weekly", run_mode=mode)[0])
            ok, message = runner.start_run("manual", "light", run_mode="trial")
            self.assertFalse(ok)
            self.assertIn("密钥", message)
            thread.assert_not_called()
        self.assertFalse(runner.state["running"])
        with patch("main.run_weekly") as weekly:
            for mode in ("preview", "trial"):
                runner._run_task("invalid", "manual", "weekly", DAY, run_mode=mode)
                self.assertEqual(runner.state["last_status"], "failed")
            weekly.assert_not_called()
        with patch("web_server.run_once", return_value={"preview": True}):
            runner._run_task("preview", "manual", "default", DAY, run_mode="preview")
        runner._db.task_start.assert_not_called()
        runner._db.task_finish.assert_not_called()

    def test_weak_url_and_ambiguous_title(self):
        first = dict(title="Article", url="https://example.invalid/same")
        second = dict(first, title="Article (early online)")
        self.assertEqual(len(main.dedupe_batch([first, second])), 1)
        a, b = [dict(title="Article", doi="10.1234/" + key) for key in ("a", "b")]
        for rows in ([a, first, b], [b, a, first]):
            self.assertEqual(len(main.dedupe_batch(rows)), 3)
        for rows in ([a, first], [first, a]):
            # A matching title without corroboration must not transfer a DOI.
            self.assertEqual(len(main.dedupe_batch(rows)), 2)
            enriched = [dict(p, journal="J", year=2024) for p in rows]
            self.assertEqual(len(main.dedupe_batch(enriched)), 1)
            self.assertEqual(main.dedupe_batch(enriched)[0]["doi"], a["doi"])

    def test_homonyms_keep_identifiers_and_sources_separate(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        a, b = [dict(doi="10.1234/" + name, title="Introduction", url="https://publisher/issue",
                     _sources=[name]) for name in ("a", "b")]
        self.assertEqual(len(main.dedupe_batch([a, b])), 2)
        db.save_articles_batch([a])
        self.assertFalse(db.check_duplicate(b)[0])
        self.assertFalse(db.is_processed(b["doi"], b["url"], b["title"]))
        self.assertIsNone(db.record_article_sources(b))
        self.assertIsNone(article_row(db.get_connection(), b))
        self.assertTrue(db.save_articles_batch([b])[0])
        for p in (a,b):
            self.assertIsNotNone(db.record_article_sources(p))
        pairs = db.get_connection().execute(
            "SELECT doi,source_key FROM articles JOIN article_sources ON articles.id=article_id ORDER BY doi")
        self.assertEqual(pairs.fetchall(), [("10.1234/a", "a"), ("10.1234/b", "b")])
        self.assertIsNone(db.record_article_sources(dict(title="Introduction")))
        self.assertTrue(db.check_duplicate({"doi": "https://doi.org/10.1234/A"})[0])

    def test_score_sources_stay_out_of_daily_and_manual_averages(self):
        ctx = web_server.WebContext(self.yaml)
        self.addCleanup(ctx.db.close)
        for basis, value in [("manual", 7), ("explore_search", 5), ("explore_ai", 9)]:
            ctx.db.save_manual_article(dict(title=basis, relevance=value), score_origin=basis)
        stats = web_server._db_summary(ctx)
        self.assertEqual((stats["manual_scored"], stats["model_scored"],
                          stats["explore_search_scored"], stats["explore_ai_scored"]), (1, 0, 1, 1))
        self.assertEqual(stats["avg_manual_relevance"], 7)

    def test_preview_invalidation_and_active_queue(self):
        db = Database(str(self.path))
        self.addCleanup(db.close)
        ids = db.save_articles_batch([dict(doi=f"10.1234/{n}", title=f"Paper {n}", pub_date=DAY,
                                           processing_status="eligible") for n in range(5)])
        conn = db.get_connection()
        with conn:
            conn.executemany("INSERT INTO candidate_decisions(profile_id,article_id,state) VALUES(0,?,?)",
                             [(ids[0], "ignored"), (ids[1], "archived")])
            conn.execute("UPDATE articles SET library_removed_at=? WHERE id=?", (DAY, ids[2]))
        fetch = Mock(source_results=[])
        fetch.fetch_all.return_value = []
        self.config["processing"] = {"max_score_articles_per_run": 1}
        with patch("main.JournalFetcher", return_value=fetch), patch("processing.semantic_matches") as model:
            self.assertEqual(main.preview_collection(self.config, DAY)["score_queue_total"], 2)
            self.assertTrue(main.preview_collection(self.config, DAY)["cached"])
            self.config["processing"]["max_score_articles_per_run"] = 3
            self.assertEqual(main.preview_collection(self.config, DAY)["score_planned"], 2)
            with conn:
                conn.execute("UPDATE articles SET library_removed_at=? WHERE id=?", (DAY, ids[3]))
            self.assertEqual(main.preview_collection(self.config, DAY)["score_queue_total"], 1)
            other = str(self.root / "other.db")
            Database(other).close()
            self.config["database"]["path"] = other
            self.assertEqual(main.preview_collection(self.config, DAY)["score_queue_total"], 0)
            model.assert_not_called()

    def test_legacy_template_key_is_not_a_credential(self):
        self.config["llm"]["fake"]["api_key"] = "填入你的_QWEN_API_KEY"
        config = main.load_config_from_obj(self.config)
        self.assertEqual(config["llm"]["fake"]["api_key"], "")
        main.validate_config(config, require_llm=False)
        with self.assertRaisesRegex(ValueError, "api_key"):
            main.validate_config(config)
