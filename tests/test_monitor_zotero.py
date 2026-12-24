"""Focused mocked tests for 新刊速览 Zotero target selection and batch results."""
import copy
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.batch_tasks import BatchTaskError, BatchTaskRunner, task_view
from core.db import Database
from integrations import explore_zotero
from integrations.explore_zotero import (
    CollectionError,
    list_collections,
    resolve_target_info,
)
from integrations.zotero_client import ZoteroClient
import web_server


class MonitorZoteroTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "test.sqlite"
        self.db = Database(str(self.db_path))
        self.addCleanup(self.db.close)
        self.ids = self.db.save_articles_batch([
            {"title": "Paper 1", "doi": "10.1234/one", "abstract": "a"},
            {"title": "Paper 2", "doi": "10.1234/two", "abstract": "b"},
        ])
        self.runner = BatchTaskRunner(self.db)
        self.config = {
            "zotero": {"api_key": "test-secret", "user_id": "42", "collection": "COLL0001"},
            "web": {"protect_read": True},
        }

    def wait(self, runner=None):
        (runner or self.runner)._thread.join(timeout=5)
        self.assertFalse((runner or self.runner)._thread.is_alive())

    def fake_client(self):
        client = Mock()
        client.user_id = "42"
        client.zot = Mock()
        client.zot.everything.side_effect = lambda items: items
        client.zot.collections.return_value = [
            {"data": {"key": "PARENT01", "name": "父分类", "parentCollection": ""}},
        ]
        client.zot.create_collections.return_value = {"success": {"0": "NEWC0001"}}
        client.sync_article.side_effect = lambda article, **kwargs: {
            "ok": True,
            "key": "ITEM0001",
            "already": bool(article.get("zotero_key")),
            "note": "created",
            "pdf": "unavailable",
            "warnings": [],
            "saved": bool(kwargs.get("save_key", lambda key: True)("ITEM0001")),
        }
        return client

    # ── option validation ─────────────────────────────────────────
    def test_batch_options_accept_zotero_target_and_legacy_empty(self):
        opts = web_server._batch_options({
            "options": {
                "collection_key": " COLL0001 ",
                "new_collection": " 新分类 ",
                "user_id": 42,
            },
        }, "zotero")
        self.assertEqual(opts, {
            "collection_key": "COLL0001",
            "new_collection": "新分类",
            "user_id": "42",
        })
        self.assertEqual(web_server._batch_options({}, "zotero"), {})
        self.assertEqual(web_server._batch_options({"options": {}}, "zotero"), {})
        self.assertEqual(web_server._batch_options({
            "target": {"collection_key": "", "new_collection": ""},
        }, "zotero"), {"collection_key": "", "new_collection": ""})
        self.assertEqual(web_server._batch_options({
            "options": {"provider": "mymemory"},
        }, "translate"), {})

    def test_batch_options_reject_invalid_target_fields(self):
        bad = [
            {"options": {"collection_key": "bad"}},
            {"options": {"collection_key": 123}},
            {"options": {"new_collection": "x" * 181}},
            {"options": {"new_collection": "bad\nname"}},
            {"options": {"user_id": "abc"}},
            {"options": {"user_id": True}},
            {"options": {"collection": "COLL0001"}},
            {"target": {"collection_key": "COLL0001", "extra": "x"}},
            {"target": "not-object"},
            {"options": {"collection_key": "COLL0001"}, "target": {"collection_key": "OTHER001"}},
        ]
        for payload in bad:
            with self.subTest(payload=payload):
                with self.assertRaises(BatchTaskError):
                    web_server._batch_options(payload, "zotero")

    def test_translate_rejects_zotero_target_fields(self):
        for payload in (
            {"options": {"collection_key": "COLL0001"}},
            {"target": {"new_collection": "子分类"}},
            {"user_id": "42"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(BatchTaskError):
                    web_server._batch_options(payload, "translate")

    # ── target resolution and preview safety ──────────────────────
    def test_default_target_resolution_is_read_only(self):
        client = Mock()
        client.user_id = "42"
        client.zot = Mock()
        client.zot.everything.side_effect = lambda items: items
        client.zot.collections.return_value = [
            {"data": {"key": "ROOT0001", "name": "研究", "parentCollection": ""}},
            {"data": {"key": "CHIL0001", "name": "子方向", "parentCollection": "ROOT0001"}},
        ]
        client.zot.create_collections.return_value = {"success": {"0": "SHOULD01"}}
        cases = [
            ({}, "library", "ok", "", ""),
            ({"collection": "CHIL0001"}, "configured", "ok", "CHIL0001", "研究 / 子方向"),
            ({"collection": "研究"}, "configured", "ok", "ROOT0001", "研究"),
            ({"collection": "MISSING1"}, "configured", "missing", "MISSING1", ""),
        ]
        with patch.object(explore_zotero, "_client", return_value=client), patch.object(
                explore_zotero, "desktop_status", return_value={"message": "desktop"}):
            for zotero_cfg, kind, status, key, path in cases:
                with self.subTest(zotero_cfg=zotero_cfg):
                    result = list_collections({"zotero": zotero_cfg})
                    default = result["default_target"]
                    self.assertEqual(result["user_id"], "42")
                    self.assertEqual(default["kind"], kind)
                    self.assertEqual(default["status"], status)
                    self.assertEqual(default["collection_key"], key)
                    self.assertEqual(default["path"], path)
        client.zot.create_collections.assert_not_called()

    def test_default_target_name_ambiguity_never_creates(self):
        client = Mock()
        client.user_id = "42"
        client.zot = Mock()
        client.zot.everything.side_effect = lambda items: items
        client.zot.collections.return_value = [
            {"data": {"key": "ROOT0001", "name": "研究", "parentCollection": ""}},
            {"data": {"key": "ROOT0002", "name": "研究", "parentCollection": ""}},
        ]
        with patch.object(explore_zotero, "_client", return_value=client), patch.object(
                explore_zotero, "desktop_status", return_value={}):
            default = list_collections({"zotero": {"collection": "研究"}})["default_target"]
        self.assertEqual(default["status"], "ambiguous")
        self.assertEqual(default["collection_key"], "")
        client.zot.create_collections.assert_not_called()

    def test_target_resolution_reuses_same_parent_and_name_without_creating(self):
        zot = Mock()
        zot.everything.side_effect = lambda items: items
        zot.collections.return_value = [
            {"data": {"key": "ROOT0001", "name": "研究", "parentCollection": ""}},
            {"data": {"key": "CHIL0001", "name": "子方向", "parentCollection": "ROOT0001"}},
        ]
        zot.create_collections.return_value = {"success": {"0": "NEWC0001"}}
        existing = resolve_target_info(
            zot, {"collection_key": "CHIL0001", "new_collection": "", "user_id": "42"},
            expected_user="42", create=True)
        self.assertEqual((existing["key"], existing["path"], existing["created"]),
                         ("CHIL0001", "研究 / 子方向", False))
        same = resolve_target_info(
            zot, {"collection_key": "ROOT0001", "new_collection": "子方向"},
            expected_user="42", create=True)
        self.assertEqual((same["key"], same["created"]), ("CHIL0001", False))
        zot.create_collections.assert_not_called()
        new = resolve_target_info(
            zot, {"collection_key": "ROOT0001", "new_collection": "新分类"},
            expected_user="42", create=True)
        self.assertEqual((new["key"], new["path"], new["created"]),
                         ("NEWC0001", "研究 / 新分类", True))
        zot.create_collections.assert_called_once_with([
            {"name": "新分类", "parentCollection": "ROOT0001"},
        ])

    def test_target_resolution_preview_and_stale_selection_fail_safely(self):
        zot = Mock()
        zot.everything.side_effect = lambda items: items
        zot.collections.return_value = [
            {"data": {"key": "ROOT0001", "name": "研究", "parentCollection": ""}},
        ]
        zot.create_collections.return_value = {"success": {"0": "NEWC0001"}}
        with self.assertRaises(CollectionError):
            resolve_target_info(
                zot, {"collection_key": "ROOT0001", "new_collection": "新分类"},
                create=False)
        zot.create_collections.assert_not_called()
        with self.assertRaisesRegex(CollectionError, "已不存在"):
            resolve_target_info(zot, {"collection_key": "GONE0001"})
        with self.assertRaisesRegex(CollectionError, "用户库已变更"):
            resolve_target_info(
                zot, {"collection_key": "ROOT0001", "user_id": "99"},
                expected_user="42")
        empty = resolve_target_info(zot, {"collection_key": "", "new_collection": ""})
        self.assertEqual((empty["key"], empty["path"], empty["explicit"]), ("", "", True))

    # ── batch execution / results ─────────────────────────────────
    def context(self):
        def connect():
            import sqlite3
            c = sqlite3.connect(self.db_path)
            c.row_factory = sqlite3.Row
            return c
        return SimpleNamespace(
            db=self.db, config=self.config,
            runner=SimpleNamespace(batch=self.runner),
            connect_db=connect, api_token="test-token",
        )

    def test_batch_resolves_target_once_and_reports_path_and_file_existing(self):
        client = self.fake_client()
        ctx = self.context()
        options = {
            "collection_key": "PARENT01",
            "new_collection": "新分类",
            "user_id": "42",
        }
        resources = {}
        with patch("integrations.zotero_client.ZoteroClient", return_value=client) as factory, patch.object(
                web_server, "_get_article_detail", side_effect=lambda c, aid: {
                    "id": aid, "title": f"Paper {aid}", "doi": f"10.1234/{aid}",
                }):
            first = web_server._process_background_batch(
                ctx, "zotero", [self.ids[0]], options, self.config, resources)
            second = web_server._process_background_batch(
                ctx, "zotero", [self.ids[1]], options, self.config, resources)
        factory.assert_called_once()
        client.zot.create_collections.assert_called_once()
        self.assertEqual(client.sync_article.call_count, 2)
        for call in client.sync_article.call_args_list:
            self.assertEqual(call.kwargs["collection"], "NEWC0001")
            self.assertTrue(call.kwargs["file_existing"])
        for result in first + second:
            self.assertTrue(result["ok"])
            self.assertEqual(result["collection_key"], "NEWC0001")
            self.assertEqual(result["collection_path"], "父分类 / 新分类")
            self.assertTrue(result["collection_created"])
        self.assertEqual(self.db.get_articles_by_ids([self.ids[0]])[0]["zotero_key"], "ITEM0001")

    def test_batch_legacy_and_empty_library_target_preserve_expected_behavior(self):
        client = self.fake_client()
        ctx = self.context()
        resources = {}
        with patch("integrations.zotero_client.ZoteroClient", return_value=client) as factory, patch.object(
                web_server, "_get_article_detail", side_effect=lambda c, aid: {
                    "id": aid, "title": f"Paper {aid}", "doi": f"10.1234/{aid}",
                }):
            legacy = web_server._process_background_batch(
                ctx, "zotero", [self.ids[0]], {}, self.config, resources)
        self.assertEqual(factory.call_args.args[0]["zotero"]["collection"], "COLL0001")
        self.assertNotIn("collection", client.sync_article.call_args.kwargs)
        self.assertNotIn("file_existing", client.sync_article.call_args.kwargs)
        self.assertNotIn("collection_path", legacy[0])

        client2 = self.fake_client()
        resources = {}
        with patch("integrations.zotero_client.ZoteroClient", return_value=client2) as factory, patch.object(
                web_server, "_get_article_detail", side_effect=lambda c, aid: {
                    "id": aid, "title": f"Paper {aid}", "doi": f"10.1234/{aid}",
                }):
            result = web_server._process_background_batch(
                ctx, "zotero", [self.ids[0]],
                {"collection_key": "", "new_collection": "", "user_id": "42"},
                self.config, resources)
        self.assertEqual(factory.call_args.args[0]["zotero"]["collection"], "")
        self.assertEqual(client2.sync_article.call_args.kwargs["collection"], "")
        self.assertTrue(client2.sync_article.call_args.kwargs["file_existing"])
        self.assertEqual(result[0]["collection_key"], "")
        self.assertEqual(result[0]["collection_path"], "我的文库 / 未分类条目")

    def test_batch_stale_or_wrong_user_target_fails_with_unknown_path(self):
        for options in (
            {"collection_key": "GONE0001", "user_id": "42"},
            {"collection_key": "PARENT01", "user_id": "99"},
        ):
            with self.subTest(options=options):
                client = self.fake_client()
                ctx = self.context()
                with patch("integrations.zotero_client.ZoteroClient", return_value=client), patch.object(
                        web_server, "_get_article_detail") as detail:
                    results = web_server._process_background_batch(
                        ctx, "zotero", [self.ids[0]], options, self.config, {})
                self.assertFalse(results[0]["ok"])
                self.assertTrue(results[0]["collection_unknown"])
                self.assertNotIn("collection_path", results[0])
                client.sync_article.assert_not_called()
                detail.assert_not_called()

    def test_batch_exception_still_reports_resolved_target_path(self):
        client = self.fake_client()
        client.sync_article.side_effect = RuntimeError("offline")
        ctx = self.context()
        with patch("integrations.zotero_client.ZoteroClient", return_value=client), patch.object(
                web_server, "_get_article_detail", return_value={
                    "id": self.ids[0], "title": "Paper", "doi": "10.1234/one",
                }):
            results = web_server._process_background_batch(
                ctx, "zotero", [self.ids[0]],
                {"collection_key": "PARENT01", "user_id": "42"}, self.config, {})
        self.assertFalse(results[0]["ok"])
        self.assertEqual(results[0]["collection_path"], "父分类")

    def test_retry_preserves_explicit_target_options(self):
        seen = []

        def process(kind, ids, options, config):
            seen.append(copy.deepcopy(options))
            return [{"id": i, "ok": False, "error": "offline"} for i in ids]

        options = {"collection_key": "PARENT01", "new_collection": "新分类", "user_id": "42"}
        task = self.runner.submit("zotero", [self.ids[0]], options, self.config, process)
        self.wait()
        parent = task_view(self.db.get_batch_task(task["task_id"]))
        self.assertNotIn("stats", parent)
        retry_seen = []

        def retry_process(kind, ids, opts, config):
            retry_seen.append(copy.deepcopy(opts))
            return [{"id": i, "ok": True} for i in ids]

        child = self.runner.retry(task["task_id"], self.config, retry_process)
        self.wait()
        self.assertEqual(seen, [options])
        self.assertEqual(retry_seen, [options])
        self.assertNotEqual(child["task_id"], task["task_id"])

    def test_legacy_task_view_is_safe_without_new_fields(self):
        row = {
            "task_id": "old", "mode": "batch_zotero", "status": "success",
            "stats": {"ids": [1, 2], "results": [{"id": 1, "ok": True}]},
        }
        view = task_view(row)
        self.assertEqual(view["kind"], "zotero")
        self.assertEqual(view["total"], 2)
        self.assertEqual(view["completed"], 1)
        self.assertEqual(view["pending_ids"], [2])
        self.assertNotIn("stats", view)
        old_results = {
            "task_id": "old2", "mode": "batch_zotero", "status": "success",
            "stats": {"ids": [3], "results": [{"id": 3, "ok": True, "key": "OLDKEY01"}]},
        }
        self.assertEqual(task_view(old_results)["results"][0]["key"], "OLDKEY01")

    def test_start_background_batch_rejects_target_for_translate_and_user_mismatch(self):
        ctx = self.context()
        payload, status = web_server._start_background_batch(ctx, {
            "kind": "translate", "ids": [self.ids[0]],
            "options": {"collection_key": "COLL0001"},
        })
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])
        with patch.dict(os.environ, {"ZOTERO_USER_ID": ""}, clear=False):
            payload, status = web_server._start_background_batch(ctx, {
                "kind": "zotero", "ids": [self.ids[0]],
                "options": {"collection_key": "COLL0001", "user_id": "99"},
            })
        self.assertEqual(status, 400)
        self.assertIn("用户库已变更", payload["error"])
        self.assertFalse(self.db.list_batch_tasks())

    # ── ZoteroClient filing existing items ────────────────────────
    def make_zotero_client(self, data):
        client = ZoteroClient.__new__(ZoteroClient)
        client.zot = Mock()
        client.zot.everything.side_effect = lambda items: items
        client.zot.items.return_value = []
        client.zot.item.return_value = {"data": data}
        client.zot.children.return_value = [
            {"data": {"itemType": "note", "tags": [{"tag": "daily-paper-digest-note"}]}},
            {"data": {"itemType": "attachment", "contentType": "application/pdf",
                      "linkMode": "imported_file", "md5": "hash"}},
        ]
        client.zot.item_template.side_effect = lambda kind, **kwargs: {"itemType": kind}
        client.zot.create_items.return_value = {"success": {"0": "PARENT01"}}
        client.zot.update_item.return_value = True
        client.include_note = True
        client.attach_oa_pdf = True
        client._collection_key = ""
        client._resolve_pdf_url = Mock(return_value=None)
        client._attach_pdf = Mock()
        return client

    def test_reused_item_without_target_reports_original_collection(self):
        client = self.fake_client()
        client.sync_article.side_effect = None
        client.sync_article.return_value = dict(ok=True, already=True, key="ITEM0001",
                                                preserved_collections=["PARENT01"])
        with patch("integrations.zotero_client.ZoteroClient", return_value=client), patch.object(
                web_server, "_get_article_detail", return_value={"title": "Test", "id": self.ids[0]}):
            row, = web_server._process_background_batch(
                self.context(), "zotero", [self.ids[0]], {"collection_key": "", "user_id": "42"},
                self.config, {})
        self.assertEqual(row["existing_paths"], ["父分类"])
        self.assertEqual(row["collection_path"], "")
        self.assertTrue(row["kept_original"])

    def test_sync_article_files_existing_item_preserving_memberships_and_children(self):
        data = {
            "key": "EXIST01", "DOI": "10.1234/demo",
            "collections": ["OLD00001"], "tags": [{"tag": "old"}],
        }
        client = self.make_zotero_client(data)
        save = Mock(return_value=True)
        result = client.sync_article(
            {"zotero_key": "EXIST01", "doi": "10.1234/demo", "title": "Paper"},
            collection="NEWC0001", file_existing=True, save_key=save)
        self.assertTrue(result["already"])
        self.assertTrue(result["filed"])
        self.assertEqual(result["note"], "present")
        self.assertEqual(result["pdf"], "present")
        self.assertEqual(result["warnings"], [])
        self.assertEqual(data["collections"], ["OLD00001", "NEWC0001"])
        self.assertEqual(data["tags"], [{"tag": "old"}])
        client.zot.update_item.assert_called_once_with(data)
        client.zot.create_items.assert_not_called()
        save.assert_called_once_with("EXIST01")

        # Repeating the same target is idempotent and keeps existing memberships.
        again = client.sync_article(
            {"zotero_key": "EXIST01", "doi": "10.1234/demo"},
            collection="NEWC0001", file_existing=True)
        self.assertTrue(again["filed"])
        client.zot.update_item.assert_called_once()

    def test_sync_article_legacy_does_not_refile_existing_item(self):
        data = {"key": "EXIST01", "DOI": "10.1234/demo", "collections": ["OLD00001"], "tags": []}
        client = self.make_zotero_client(data)
        result = client.sync_article({"zotero_key": "EXIST01", "doi": "10.1234/demo"})
        self.assertTrue(result["already"])
        self.assertNotIn("filed", result)
        client.zot.update_item.assert_not_called()
        client.zot.create_items.assert_not_called()

    def test_sync_article_file_failure_is_warning_and_retryable(self):
        data = {"key": "EXIST01", "DOI": "10.1234/demo", "collections": ["OLD00001"], "tags": []}
        client = self.make_zotero_client(data)
        client.zot.update_item.return_value = False
        result = client.sync_article(
            {"zotero_key": "EXIST01", "doi": "10.1234/demo"},
            collection="NEWC0001", file_existing=True)
        self.assertTrue(result["ok"])
        self.assertFalse(result["filed"])
        self.assertIn("已有条目归入目标分类失败", result["warnings"][0])
        self.assertEqual(data["collections"], ["OLD00001", "NEWC0001"])

    def test_sync_article_new_item_uses_explicit_collection(self):
        client = self.make_zotero_client({"key": "UNUSED01"})
        client.include_note = False
        client.attach_oa_pdf = False
        result = client.sync_article({"title": "New paper"}, collection="NEWC0001")
        self.assertFalse(result["already"])
        self.assertTrue(result["filed"])
        template = client.zot.create_items.call_args.args[0][0]
        self.assertEqual(template["collections"], ["NEWC0001"])


if __name__ == "__main__":
    unittest.main()
