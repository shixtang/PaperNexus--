"""Focused regression tests for durable background translation jobs."""

import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

from core.db import Database
from core.explorer import Explorer
from web_server import Handler


class TranslationJobsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / "lib.db"
        self.ctx = SimpleNamespace(
            db_path=path,
            db=Database(str(path)),
            api_token="test",
            config={
                "web": {"protect_read": True},
                "llm": {
                    "provider": "my",
                    "my": {
                        "model": "chosen",
                        "base_url": "http://localhost",
                        "api_key": "fake-secret",
                    },
                },
            },
        )
        self.addCleanup(self.ctx.db.close)
        self.ctx.explorer = Explorer(self.ctx)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.context = self.ctx
        self.addCleanup(self.server.server_close)
        threading.Thread(
            target=self.server.serve_forever, daemon=True
        ).start()
        self.addCleanup(self.server.shutdown)
        self.url = "http://127.0.0.1:%d/api/explore" % self.server.server_port
        self.headers = {"X-API-Token": "test"}
        self.search = patch(
            "core.explore_search.search", return_value={"papers": []}
        ).start()
        self.addCleanup(patch.stopall)

    def paper(self, n=0, **extra):
        return dict(
            doi=f"10.1234/p{n}",
            title=f"Paper {n}",
            abstract=f"Abstract {n}",
            score=8,
            year=2020,
            **extra,
        )

    def post(self, action, status=200, **data):
        res = requests.post(
            self.url, headers=self.headers, json=dict(action=action, **data), timeout=10
        )
        self.assertEqual(res.status_code, status, res.text)
        return res.json()

    def get(self, **params):
        for _ in range(200):
            res = requests.get(self.url, params=params, headers=self.headers, timeout=10)
            res.raise_for_status()
            data = res.json()
            if data.get("item", {}).get("status") != "running":
                return data
            time.sleep(0.01)
        self.fail("search stalled")

    def create(self, papers, query="test"):
        self.search.return_value = {"papers": papers}
        eid = self.post("create", mode="keyword", query=query)["id"]
        self.get(id=eid)
        return eid

    def job(self, eid, version, job_id):
        data = self.get(id=eid, version=version)
        return next(j for j in data["translation_jobs"] if j["job_id"] == job_id)

    def wait_job(self, eid, version, job_id, timeout=8):
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = self.job(eid, version, job_id)
            if job["status"] != "running":
                return job
            time.sleep(0.01)
        self.fail("translation job stalled")

    def wait_completed(self, eid, version, job_id, completed, timeout=8):
        deadline = time.time() + timeout
        while time.time() < deadline:
            job = self.job(eid, version, job_id)
            if job["completed"] >= completed or job["status"] != "running":
                return job
            time.sleep(0.01)
        self.fail("translation progress stalled")

    def test_title_job_contract_and_no_secrets_persisted(self):
        eid = self.create([self.paper(0)])
        keys = ["10.1234/p0"]
        with patch(
            "core.explore_ai.translate_titles", return_value={1: "测试标题"}
        ) as translate:
            started = self.post(
                "startTranslation", id=eid, version=1, kind="title", keys=keys
            )
            self.assertTrue(started["ok"])
            job = started["job"]
            self.assertEqual(
                set(job),
                {
                    "job_id",
                    "id",
                    "version",
                    "kind",
                    "status",
                    "total",
                    "completed",
                    "failed",
                    "skipped",
                    "error",
                },
            )
            self.assertEqual(
                (job["id"], job["version"], job["kind"], job["total"]),
                (eid, 1, "title", 1),
            )
            job = self.wait_job(eid, 1, job["job_id"])
            self.assertEqual(job["status"], "done")
            self.assertEqual((job["completed"], job["failed"], job["skipped"]), (1, 0, 0))
            self.assertEqual(job["error"], "")
            status = self.get(translation_jobs=1)
            self.assertEqual(status, {"translation_jobs": [job]})
            self.assertNotIn("keys", status["translation_jobs"][0])
            translate.assert_called_once()
            self.assertEqual(translate.call_args.args[1][0]["rank"], 1)
        detail = self.get(id=eid, version=1)
        self.assertEqual(detail["papers"][0]["title_zh"], "测试标题")
        self.assertEqual(detail["translation_jobs"][0]["job_id"], job["job_id"])
        listing = self.get()
        self.assertEqual(listing["translation_jobs"][0]["job_id"], job["job_id"])
        with self.ctx.explorer.connection() as db:
            row = db.execute("SELECT * FROM explore_translations").fetchone()
            self.assertNotIn("fake-secret", json.dumps(dict(row), ensure_ascii=False))
            self.assertNotIn("api_key", json.dumps(dict(row), ensure_ascii=False))

    def test_abstract_skips_cached_and_missing(self):
        papers = [
            self.paper(0),
            dict(self.paper(1), doi="", abstract=""),
            self.paper(2),
        ]
        eid = self.create(papers)
        detail = self.get(id=eid, version=1)
        missing_key = next(
            p["key"] for p in detail["papers"] if p["title"] == "Paper 1"
        )
        with patch(
            "core.explore_ai.translate_abstract", return_value="已有译文"
        ):
            self.post(
                "translateAbstract",
                id=eid,
                version=1,
                keys=["10.1234/p2"],
            )
        with patch(
            "core.explore_ai.translate_abstract", return_value="中文摘要"
        ) as translate:
            started = self.post(
                "startTranslation",
                id=eid,
                version=1,
                kind="abstract",
                keys=["10.1234/p0", missing_key, "10.1234/p2"],
            )
            job = self.wait_job(eid, 1, started["job"]["job_id"])
            self.assertEqual(
                (job["status"], job["total"], job["completed"], job["skipped"]),
                ("done", 3, 1, 2),
            )
            translate.assert_called_once()
        detail = self.get(id=eid, version=1)
        by_key = {p["key"]: p for p in detail["papers"]}
        self.assertEqual(by_key["10.1234/p0"]["abstract_zh"], "中文摘要")
        self.assertEqual(by_key["10.1234/p2"]["abstract_zh"], "已有译文")
        self.assertNotIn("abstract_zh", by_key[missing_key])

    def test_validation_readonly_and_cross_version_isolation(self):
        eid = self.create([self.paper(0)])
        choice = dict(id=eid, version=1, kind="title", keys=["10.1234/p0"])
        self.post("startTranslation", 400, **dict(choice, keys=["missing"]))
        self.post("startTranslation", 400, **dict(choice, version=99))
        self.post("startTranslation", 400, **dict(choice, kind="bad"))
        self.post("startTranslation", 400, **dict(choice, keys=[]))
        self.post("startTranslation", 400, **dict(choice, keys=["x"] * 1001))
        self.search.return_value = {"papers": [self.paper(1)]}
        self.post("update", id=eid)
        self.get(id=eid)
        self.assertEqual(self.get(id=eid, version=2)["translation_jobs"], [])
        self.post("startTranslation", 400, **dict(choice, version=2))
        with patch(
            "core.explore_ai.translate_titles", return_value={1: "标题"}
        ):
            started = self.post("startTranslation", **choice)["job"]
            self.wait_job(eid, 1, started["job_id"])
        self.post(
            "cancelTranslation", 400, id=eid, version=2, job_id=started["job_id"]
        )
        self.post(
            "retryTranslation", 400, id=eid, version=2, job_id=started["job_id"]
        )
        self.ctx.config["web"]["readonly"] = True
        self.post("startTranslation", 403, **choice)
        with self.assertRaises(ValueError):
            self.ctx.explorer.translations.start(
                choice, self.ctx.config
            )
        with self.assertRaises(ValueError):
            self.ctx.explorer.translations.cancel(
                dict(id=eid, version=1, job_id=started["job_id"])
            )
        self.ctx.config["web"]["readonly"] = False
        with self.assertRaises(ValueError):
            self.ctx.explorer.translations.retry(
                dict(id=eid, version=1, job_id=started["job_id"]),
                self.ctx.config,
            )

    def test_cancel_stops_remaining_chunks_and_retry_only_unfinished(self):
        papers = [self.paper(i) for i in range(25)]
        eid = self.create(papers)
        keys = [p["doi"] for p in papers]
        calls = []
        second_started = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def fake(config, chunk):
            calls.append([p["key"] for p in chunk])
            if len(calls) == 1:
                return {p["rank"]: f"标题{p['rank']}" for p in chunk}
            if len(calls) == 2:
                second_started.set()
                release.wait(5)
            return {p["rank"]: f"标题{p['rank']}" for p in chunk}

        with patch("core.explore_ai.translate_titles", side_effect=fake):
            started = self.post(
                "startTranslation", id=eid, version=1, kind="title", keys=keys
            )["job"]
            job_id = started["job_id"]
            self.assertTrue(second_started.wait(5))
            progress = self.wait_completed(eid, 1, job_id, 10)
            self.assertEqual(progress["completed"], 10)
            self.assertEqual([len(c) for c in calls[:1]], [10])
            cancelled = self.post(
                "cancelTranslation", id=eid, version=1, job_id=job_id
            )["job"]
            self.assertEqual(cancelled["status"], "cancelled")
            release.set()
            time.sleep(0.1)
            final = self.job(eid, 1, job_id)
            self.assertEqual(final["status"], "cancelled")
            self.assertEqual(final["completed"], 10)
            self.assertEqual(len(calls), 2)
            retried = self.post(
                "retryTranslation", id=eid, version=1, job_id=job_id
            )["job"]
            self.assertNotEqual(retried["job_id"], job_id)
            retried = self.wait_job(eid, 1, retried["job_id"])
            self.assertEqual(retried["status"], "done")
            self.assertEqual(retried["total"], 15)
            self.assertEqual(retried["completed"], 15)
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[2], keys[10:20])
            self.assertEqual(calls[3], keys[20:25])
            detail = self.get(id=eid, version=1)
            self.assertTrue(all(p.get("title_zh") for p in detail["papers"]))

    def test_partial_failure_and_retry_failed_only(self):
        papers = [self.paper(i) for i in range(12)]
        eid = self.create(papers)
        keys = [p["doi"] for p in papers]
        calls = []

        def flaky(config, chunk):
            calls.append([p["key"] for p in chunk])
            if len(calls) == 2:
                raise RuntimeError("模型服务暂不可用")
            return {p["rank"]: f"标题{p['rank']}" for p in chunk}

        with patch("core.explore_ai.translate_titles", side_effect=flaky):
            started = self.post(
                "startTranslation", id=eid, version=1, kind="title", keys=keys
            )["job"]
            failed = self.wait_job(eid, 1, started["job_id"])
            self.assertEqual(
                (failed["status"], failed["completed"], failed["failed"]),
                ("partial", 10, 2),
            )
            self.assertIn("模型服务暂不可用", failed["error"])
            retried = self.post(
                "retryTranslation", id=eid, version=1, job_id=started["job_id"]
            )["job"]
            retried = self.wait_job(eid, 1, retried["job_id"])
            self.assertEqual(
                (retried["status"], retried["total"], retried["completed"]),
                ("done", 2, 2),
            )
            self.assertEqual(calls[2], keys[10:12])
            self.assertEqual(len(calls), 3)

    def test_concurrent_navigation_and_new_exploration_while_active(self):
        eid = self.create([self.paper(0)], query="first")
        started_event = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocking(config, chunk):
            started_event.set()
            release.wait(5)
            return {p["rank"]: "标题" for p in chunk}

        with patch("core.explore_ai.translate_titles", side_effect=blocking):
            job = self.post(
                "startTranslation",
                id=eid,
                version=1,
                kind="title",
                keys=["10.1234/p0"],
            )["job"]
            self.assertTrue(started_event.wait(5))
            other = self.create([self.paper(1)], query="second")
            self.search.return_value = {"papers": [self.paper(2)]}
            self.post("update", id=eid)
            self.get(id=eid)
            listing = self.get()
            self.assertEqual(
                {item["id"] for item in listing["items"]}, {eid, other}
            )
            self.assertEqual(listing["translation_jobs"][0]["job_id"], job["job_id"])
            self.assertEqual(self.get(id=other)["translation_jobs"], [])
            self.assertEqual(self.get(id=eid, version=2)["translation_jobs"], [])
            release.set()
            done = self.wait_job(eid, 1, job["job_id"])
            self.assertEqual(done["status"], "done")
        self.assertEqual(self.get(id=eid, version=1)["papers"][0]["title_zh"], "标题")
        self.assertNotIn("title_zh", self.get(id=eid, version=2)["papers"][0])

    def test_restart_marks_interrupted_without_auto_replay(self):
        eid = self.create([self.paper(0)])
        started_event = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        calls = []

        def blocking(config, chunk):
            calls.append([p["key"] for p in chunk])
            started_event.set()
            release.wait(5)
            return {p["rank"]: "标题" for p in chunk}

        with patch("core.explore_ai.translate_titles", side_effect=blocking):
            job = self.post(
                "startTranslation",
                id=eid,
                version=1,
                kind="title",
                keys=["10.1234/p0"],
            )["job"]
            self.assertTrue(started_event.wait(5))
            restarted = Explorer(self.ctx)
            self.assertIsNotNone(restarted.translations)
            interrupted = self.job(eid, 1, job["job_id"])
            self.assertEqual(interrupted["status"], "interrupted")
            self.assertTrue(interrupted["error"])
            release.set()
            time.sleep(0.1)
            self.assertEqual(len(calls), 1)
            self.assertEqual(self.job(eid, 1, job["job_id"])["status"], "interrupted")
            retried = self.post(
                "retryTranslation", id=eid, version=1, job_id=job["job_id"]
            )["job"]
            done = self.wait_job(eid, 1, retried["job_id"])
            self.assertEqual(done["status"], "done")
            self.assertEqual(done["completed"], 1)

    def test_delete_exploration_while_translation_active(self):
        eid = self.create([self.paper(0)])
        started_event = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)

        def blocking(config, chunk):
            started_event.set()
            release.wait(5)
            return {p["rank"]: "标题" for p in chunk}

        with patch("core.explore_ai.translate_titles", side_effect=blocking):
            job = self.post(
                "startTranslation",
                id=eid,
                version=1,
                kind="title",
                keys=["10.1234/p0"],
            )["job"]
            self.assertTrue(started_event.wait(5))
            self.post("delete", id=eid)
            release.set()
            time.sleep(0.1)
            listing = self.get()
            self.assertEqual(listing["items"], [])
            self.assertEqual(listing["translation_jobs"], [])
            with self.ctx.explorer.connection() as db:
                self.assertEqual(
                    db.execute("select count(*) from explore_translations").fetchone()[0],
                    0,
                )
                self.assertEqual(
                    db.execute("select count(*) from explore_hits").fetchone()[0], 0
                )

    def test_abstract_bounded_workers_and_chunking(self):
        papers = [self.paper(i) for i in range(7)]
        eid = self.create(papers)
        lock = threading.Lock()
        active = 0
        peak = 0

        def fake(config, paper):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.02)
            with lock:
                active -= 1
            return "中文摘要"

        with patch("core.explore_ai.translate_abstract", side_effect=fake) as translate:
            started = self.post(
                "startTranslation",
                id=eid,
                version=1,
                kind="abstract",
                keys=[p["doi"] for p in papers],
            )["job"]
            done = self.wait_job(eid, 1, started["job_id"])
            self.assertEqual(
                (done["status"], done["total"], done["completed"]), ("done", 7, 7)
            )
            self.assertLessEqual(peak, 2)
            self.assertEqual(translate.call_count, 7)
        detail = self.get(id=eid, version=1)
        self.assertTrue(all(p.get("abstract_zh") == "中文摘要" for p in detail["papers"]))


if __name__ == "__main__":
    unittest.main()
