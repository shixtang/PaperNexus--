"""End-to-end HTTP tests against a temporary library. No external requests."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import requests
from web_server import Handler
from core.db import Database
from core.explorer import Explorer


class ExplorerTest(unittest.TestCase):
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
                "llm": {"provider": "my", "my": {"model": "chosen"}},
            },
        )
        self.addCleanup(self.ctx.db.close)
        self.ctx.explorer = Explorer(self.ctx)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.context = self.ctx
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.url = "http://127.0.0.1:%d/api/explore" % server.server_port
        self.headers = {"X-API-Token": "test"}
        self.paper = dict(doi="10.1234/test", title="Test", abstract="Test abstract", score=8, year=2020)
        self.mock = patch(
            "core.explore_search.search", return_value={"papers": [self.paper]}
        )
        self.search = self.mock.start()
        self.addCleanup(self.mock.stop)

    def post(self, action, status=200, **data):
        res = requests.post(
            self.url, headers=self.headers, json=dict(action=action, **data), timeout=5
        )
        self.assertEqual(res.status_code, status, res.text)
        return res.json()

    def get(self, **params):
        for _ in range(100):
            res = requests.get(self.url, params=params, headers=self.headers, timeout=5)
            res.raise_for_status()
            data = res.json()
            if data.get("item", {}).get("status") != "running":
                return data
            time.sleep(0.02)
        self.fail("search stalled")

    def test_detail_lookup_batches_preserve_rank_titles_and_links(self):
        from contextlib import contextmanager
        self.search.return_value = {"papers": [dict(self.paper, doi=f"10.1234/{i}", title=f"Test paper {i}")
                                               for i in range(510)]}
        eid = self.post("create", mode="keyword", query="test")["id"]
        self.get(id=eid)
        ex = self.ctx.explorer
        real = ex.connection
        statements = []

        @contextmanager
        def counted():
            with real() as db:
                db.set_trace_callback(lambda sql: statements.append(sql.split()[0].upper()))
                yield db

        with patch.object(ex, "connection", counted):
            rows = ex.read(eid)["papers"]
        self.assertEqual([(p["rank"], p["key"]) for p in rows], [(i+1, f"10.1234/{i}") for i in range(510)])
        self.assertLess(statements.count("SELECT"), 40)

    def test_rejected_post_with_delayed_body_returns_status_without_dispatch(self):
        from http.client import HTTPConnection
        from urllib.parse import urlsplit

        endpoint = urlsplit(self.url)
        with patch.object(self.ctx.explorer, "post") as dispatch:
            for readonly, expected in [(False, 401), (True, 403)]:
                self.ctx.config["web"]["readonly"] = readonly
                conn = HTTPConnection(endpoint.hostname, endpoint.port, timeout=3)
                try:
                    conn.putrequest("POST", endpoint.path)
                    conn.putheader("Content-Type", "application/json")
                    conn.putheader("Content-Length", "2")
                    conn.endheaders()
                    with conn.sock.dup() as writer:
                        response = conn.getresponse()
                        self.assertEqual(response.status, expected)
                        writer.sendall(b"{}")
                        self.assertIn("error", json.loads(response.read()))
                finally:
                    conn.close()
            dispatch.assert_not_called()

    def test_internal_typeerror_does_not_repeat_a_search(self):
        eid = self.post("create", mode="keyword", query="test")["id"]
        self.get(id=eid)
        self.search.reset_mock()
        self.search.side_effect = TypeError("inside search")
        self.post("update", id=eid)
        result = self.get(id=eid)
        self.search.assert_called_once()
        self.assertEqual(result["item"]["status"], "error")
        self.assertEqual(result["version"], 1)
        self.assertEqual(result["papers"][0]["title"], "Test")

    def test_scores_follow_the_evidence_and_preserve_provenance(self):
        eid = self.post("create", mode="keyword", query="test")["id"]
        self.get(id=eid)
        selection = dict(id=eid, version=1, keys=[self.paper["doi"]])
        with patch("core.explore_ai.score", return_value=[dict(ai_score=9, model="fake", title_zh="旧译名",
                                                              ai_reason="previous")]):
            self.post("score", **selection)
        self.post("save", **selection)
        db = self.ctx.db.get_connection()
        self.assertEqual(db.execute("SELECT score_model,score_basis,relevance FROM articles").fetchone(),
                         ("fake", "explore_ai", 9))
        self.post("update", id=eid)
        self.assertEqual(self.get(id=eid)["papers"][0]["ai_score"], 9)
        self.paper["abstract"] = "New evidence"
        self.post("update", id=eid)
        changed = self.get(id=eid)["papers"][0]
        self.assertNotIn("ai_score", changed)
        self.assertNotIn("ai_reason", changed)
        self.assertEqual(changed["title_zh"], "旧译名")
        self.paper["title"] = "New title"
        db.execute("UPDATE articles SET title_zh='旧译名'")
        db.commit()
        self.post("update", id=eid)
        self.assertFalse(self.get(id=eid)["papers"][0].get("title_zh"))
        self.assertEqual(self.get(id=eid, version=1)["papers"][0]["ai_score"], 9)

    def test_versions_and_library(self):
        eid = self.post("create", mode="keyword", query="test")["id"]
        one = self.get(id=eid)
        self.assertEqual(one["model"], "chosen")
        self.assertFalse(one["papers"][0]["saved"])
        self.post("edit", id=eid, interval=7, starred=True, name="主题")
        self.post("update", id=eid)
        self.assertFalse(self.get(id=eid)["papers"][0]["new"])
        self.assertTrue(self.get(id=eid, version=1)["papers"][0]["new"])
        selection = dict(id=eid, version=2, keys=["10.1234/test"])
        self.post("save", **selection)
        self.post("save", **selection)
        self.assertEqual(self.get()["items"][0]["saved_count"], 1)
        self.search.side_effect = ValueError("服务不可用")
        self.post("update", id=eid)
        failed = self.get(id=eid)
        self.assertEqual(failed["item"]["status"], "error")
        self.assertEqual(failed["version"], 2)
        self.post("delete", id=eid)
        self.assertEqual(self.get()["items"], [])
        with self.ctx.explorer.connection() as db:
            self.assertEqual(
                db.execute("select count(*) from articles").fetchone()[0], 1
            )
            self.assertEqual(
                db.execute("select count(*) from explore_hits").fetchone()[0], 0
            )

    def test_highlights_only_new_and_opted_in(self):
        eid = self.post("create", mode="keyword", query="topic")["id"]
        self.get(id=eid)
        self.post("edit", id=eid, interval=1, highlight=8)
        self.search.return_value = {"papers": [
            self.paper, dict(self.paper, doi="10.1234/new", title="New"),
            dict(self.paper, doi="10.1234/low", title="Low", score=4)]}
        self.post("update", id=eid)
        day = self.get(id=eid)["item"]["updated"][:10]
        self.assertEqual([p["title"] for p in self.get(highlights=day)["items"]], ["New"])
        self.post("edit", id=eid, archived=True)
        self.assertFalse(self.get(highlights=day)["items"])

    def test_translation_survives_score_and_reuse(self):
        eid = self.post("create", mode="keyword", query="test")["id"]
        self.get(id=eid)
        choice = dict(id=eid, version=1, keys=["10.1234/test"])
        with patch("core.explore_ai.translate_titles", return_value={1: "测试标题"}) as api:
            for _ in range(2):
                self.assertEqual(self.post("translate", **choice)["titles"][0]["title_zh"], "测试标题")
            api.assert_called_once()
        with patch("core.explore_ai.score", return_value=[dict(ai_score=9, title_zh="其他")]):
            self.post("score", **choice)
        p = self.get(id=eid)["papers"][0]
        self.assertEqual((p["title_zh"], p["ai_score"]), ("测试标题", 9))
        other = self.post("create", mode="keyword", query="other")["id"]
        reused = self.get(id=other)["papers"][0]
        self.assertEqual(reused["title_zh"], "测试标题")
        self.assertNotIn("ai_score", reused)

    def test_ai_actions(self):
        with patch("core.explore_ai.keywords", return_value="test") as kw:
            eid = self.post("create", mode="research", query="主题", use_ai=True)["id"]
            self.get(id=eid)
            self.post("update", id=eid)
            self.get(id=eid)
            kw.assert_called_once()
        selection = dict(id=eid, version=2, keys=["10.1234/test"])
        with patch("core.explore_ai.score", return_value=[dict(ai_score=9)]):
            self.post("score", **selection)
        with patch("core.explore_ai.ask", return_value="[1]"):
            self.post("ask", question="结论", **selection)
        new = self.get(id=eid)
        self.assertEqual(new["answers"][0]["model"], "chosen")
        self.assertEqual(new["papers"][0]["ai_score"], 9)
        self.assertFalse(self.get(id=eid, version=1)["answers"])
        self.post("save", id=eid, version=1, keys=["unknown"], status=400)

    @patch("core.explore_ai._complete", return_value="中文摘要")
    @patch("core.abstract_web.lookup")
    @patch("core.explore_abstracts.openaire", return_value={})
    @patch("core.explore_abstracts.europe_pmc", return_value={})
    @patch("core.abstract_sources.lookup")
    def test_abstract_recovery_and_translation(
        self, lookup, europe_pmc, openaire, web_lookup, complete
    ):
        self.paper["abstract"] = ""
        doi = self.paper["doi"]
        lookup.return_value = {doi: dict(abstract="Recovered", abstract_source="Crossref")}
        eid = self.post("create", mode="keyword", query="test")["id"]
        for _ in range(100):
            detail = self.get(id=eid)
            if detail["abstract_job"] and not detail["abstract_job"]["running"]:
                break
            time.sleep(0.02)
        self.assertEqual(detail["abstract_job"]["found"], 1)
        self.assertEqual(detail["papers"][0]["abstract_source"], "Crossref")
        complete.assert_not_called()
        selection = dict(id=eid, version=1, keys=[doi])
        self.post("abstracts", **selection)
        lookup.assert_called_once()
        europe_pmc.assert_not_called()
        openaire.assert_not_called()
        web_lookup.assert_not_called()
        for _ in range(2):
            self.assertEqual(self.post("translateAbstract", **selection)["translations"][0]["abstract_zh"], "中文摘要")
        complete.assert_called_once()
        self.paper["abstract"] = "New text"
        self.post("update", id=eid)
        self.assertNotIn("abstract_zh", self.get(id=eid)["papers"][0])

    @patch("core.explore_ai._complete")
    def test_sentence_plan_reuse(self, complete):
        complete.return_value = json.dumps(dict(
            queries=["MOF ethane", "metal organic framework ethane"],
            concepts=[dict(label="金属有机框架",terms=["MOF","metal organic framework"]),
                      dict(label="乙烷",terms=["ethane","C2H6"])],
            exclude=["review"], year_from=2020, limit=3))
        self.search.return_value = {"papers":[
            dict(self.paper,title="Metal-organic frameworks",abstract="C₂H₆ uptake"),
            dict(self.paper,title="MOF ethane review",doi="10.1234/b"),
            dict(self.paper,title="MOF methane",doi="10.1234/c")], "total":3}
        eid = self.post("create",mode="sentence",query="寻找乙烷吸附的金属有机框架论文",year_from=2022)["id"]
        result = self.get(id=eid)
        self.assertEqual(result["matched"],1)
        self.assertIn("乙烷（摘要",result["papers"][0]["reason"])
        self.assertEqual(result["intent"]["year_from"],2022)
        self.assertEqual(self.search.call_args.args[0]["keywords"],"MOF ethane")
        self.assertEqual(self.search.call_args.args[0]["extra_queries"],["metal organic framework ethane"])
        self.post("update",id=eid)
        self.assertEqual(self.get(id=eid)["version"],2)
        complete.assert_called_once()

    @patch("core.explore_ai._complete", return_value='{"queries":["仅中文"],"concepts":[]}')
    def test_invalid_sentence(self, complete):
        eid = self.post("create",mode="sentence",query="中文描述")["id"]
        self.assertEqual(self.get(id=eid)["item"]["status"],"error")
        self.search.assert_not_called()

    def test_zotero_import_and_sync_status_endpoint(self):
        eid = self.post("create", mode="keyword", query="test")["id"]
        self.get(id=eid)
        fake_result = dict(
            report="Zotero 新增 1 篇，已存在 0 篇",
            cloud_saved=True,
            new=1,
            existing=0,
            target=dict(
                collection_key="NEWC0001",
                collection_name="子分类",
                collection_parent="COLL0001",
                collection_created=True,
                item_keys=["ITEM0001"],
                filed_item_keys=["ITEM0001"],
            ),
            sync=dict(
                status="pending",
                cloud_saved=True,
                desktop_reachable=True,
                reason="waiting",
                can_trigger_sync=False,
                collection_synced=False,
                items_synced=0,
                items_total=1,
                missing_items=["ITEM0001"],
                message="云端已保存，桌面端尚未看到目标分类，正在等待同步…",
                hint="请手动同步",
            ),
        )
        with patch("integrations.explore_zotero.push_detailed", return_value=fake_result):
            imported = self.post(
                "zotero",
                id=eid,
                version=1,
                keys=["10.1234/test"],
                collection_key="COLL0001",
                new_collection="子分类",
            )
        self.assertTrue(imported["ok"])
        self.assertTrue(imported["cloud_saved"])
        self.assertEqual(imported["zotero_sync"]["status"], "pending")
        self.assertEqual(imported["zotero_target"]["collection_key"], "NEWC0001")

        synced_payload = dict(fake_result["sync"], status="synced", collection_synced=True, items_synced=1, missing_items=[])
        with patch("integrations.explore_zotero.check_desktop_sync", return_value=synced_payload) as check:
            polled = self.post("zoteroSyncStatus", target=imported["zotero_target"])
            self.assertEqual(polled["status"], "synced")
            check.assert_called_once()

        self.post("zoteroSyncStatus", target={"collection_key": "../bad"}, status=400)
        self.assertEqual(
            requests.post(
                self.url,
                json={"action": "zoteroSyncStatus", "target": imported["zotero_target"]},
                timeout=4,
            ).status_code,
            401,
        )

    @patch("core.read_ai.overview")
    @patch("core.read_ai.card")
    def test_read_cache_and_retry(self, card, overview):
        from openpyxl import load_workbook
        import io, base64
        self.ctx.config["llm"]["my"].update(base_url="http://localhost",api_key="fake")
        self.search.return_value={"papers":[self.paper, dict(self.paper, doi="10.1234/other",
            abstract_source="OpenAIRE · 文献描述")]}
        eid = self.post("create", mode="keyword", query="test")["id"]
        self.get(id=eid)
        opt=dict(id=eid,version=1,keys=["10.1234/test","10.1234/other"],focus="重点关注实验")
        def run():
            self.post("readBatch",**opt)
            for _ in range(100):
                j=self.get(id=eid)["reading"]
                if not j["running"]:
                    return j
                time.sleep(.02)
            self.fail("read job stalled")
        card.return_value={k:"实验结果" for k in ("title_zh","topic","summary","problem",
            "method","findings","insight","limits","focus_answer")}
        overview.side_effect=[ValueError("secret"),[dict(section="关键进展",text="结论",ranks=[1])]]
        first=run()
        self.assertEqual(list(first["cards"]),["10.1234/test"])
        self.assertNotIn("secret",first["error"])
        self.assertTrue(first["error"])
        self.assertEqual(run()["reused"],1)
        self.assertEqual(run()["overview"][0]["ranks"],[1])
        card.assert_called_once()
        self.assertEqual(overview.call_count,2)
        data=self.post("readExcel",id=eid,version=1)["file"]
        book=load_workbook(io.BytesIO(base64.b64decode(data)))
        self.assertEqual(book.active["I2"].value,"实验结果")
        self.assertEqual(book.active.max_row,2)
        opt["focus"]="新角度"
        overview.side_effect=None
        overview.return_value=[]
        self.assertEqual(run()["reused"],0)
        self.post("readBatch",400,id=eid,version=1,keys=["10.1234/other"])

    def test_delete_archived_batch_validation_and_cascade(self):
        def insert(name, archived=1, status="ready"):
            with self.ctx.explorer.connection() as db:
                cur = db.execute(
                    """INSERT INTO explorations(name,params,created,updated,version,status,starred,archived,keywords)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (name, json.dumps({"mode": "keyword", "query": name}, ensure_ascii=False),
                     "2026-01-01T00:00:00", "2026-01-01T00:00:00", 0, status, 0, archived, ""),
                )
                return cur.lastrowid

        archived = insert("归档有效")
        with self.ctx.explorer.connection() as db:
            db.execute("INSERT INTO explore_versions VALUES(?,?,?,?,?,?)",
                       (archived, 1, "2026-01-01T00:00:00", 1, 1, "{}"))
            db.execute("INSERT INTO explore_hits VALUES(?,?,?,?,?,?)",
                       (archived, 1, "10.1234/test", 1, json.dumps(self.paper), "{}"))
            db.execute("INSERT INTO explore_answers VALUES(?,?,?,?,?,?,?)",
                       (archived, 1, "2026-01-01T00:00:00", "问题", "回答", "fake", "[]"))

        def counts(eid):
            with self.ctx.explorer.connection() as db:
                return (
                    db.execute("SELECT count(*) FROM explorations WHERE id=?", (eid,)).fetchone()[0],
                    db.execute("SELECT count(*) FROM explore_versions WHERE eid=?", (eid,)).fetchone()[0],
                    db.execute("SELECT count(*) FROM explore_hits WHERE eid=?", (eid,)).fetchone()[0],
                    db.execute("SELECT count(*) FROM explore_answers WHERE eid=?", (eid,)).fetchone()[0],
                )

        invalid = [
            {"ids": [], "confirm": True},
            {"confirm": True},
            {"ids": [archived]},
            {"ids": [archived], "confirm": False},
            {"ids": [archived], "confirm": 1},
            {"ids": [archived], "confirm": "true"},
            {"ids": str(archived), "confirm": True},
            {"ids": [True], "confirm": True},
            {"ids": [str(archived)], "confirm": True},
            {"ids": [float(archived)], "confirm": True},
            {"ids": [0], "confirm": True},
            {"ids": [-1], "confirm": True},
            {"ids": [9007199254740992], "confirm": True},
            {"ids": [archived, archived], "confirm": True},
        ]
        for payload in invalid:
            result = self.post("deleteArchived", 400, **payload)
            self.assertIn("error", result)
            self.assertEqual(counts(archived), (1, 1, 1, 1))

        active = insert("活动探索", 0)
        restored = insert("已恢复探索", 0)
        running = insert("运行中归档", 1, status="running")
        for bad in (active, restored, running, 999999):
            result = self.post("deleteArchived", 400, ids=[archived, bad], confirm=True)
            self.assertIn("error", result)
            self.assertEqual(counts(archived), (1, 1, 1, 1))
            if bad != 999999:
                self.assertEqual(counts(bad)[0], 1)

        keep = insert("保留归档")
        created = self.post("create", mode="keyword", query="keep article")["id"]
        self.get(id=created)
        self.post("save", id=created, version=1, keys=["10.1234/test"])
        self.post("edit", id=created, archived=True)
        result = self.post("deleteArchived", ids=[archived, created], confirm=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(counts(archived), (0, 0, 0, 0))
        self.assertEqual(counts(created), (0, 0, 0, 0))
        for eid in (active, restored, running, keep):
            self.assertEqual(counts(eid)[0], 1)
        with self.ctx.explorer.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM articles").fetchone()[0], 1)

        self.assertEqual(
            requests.post(
                self.url,
                json={"action": "deleteArchived", "ids": [keep], "confirm": True},
                timeout=5,
            ).status_code,
            401,
        )
        self.ctx.config["web"]["readonly"] = True
        try:
            self.post("deleteArchived", 403, ids=[keep], confirm=True)
        finally:
            self.ctx.config["web"]["readonly"] = False
        self.assertEqual(counts(keep)[0], 1)

    def test_delete_archived_batch_null_status_and_rowcount_guard(self):
        def insert(name, archived=1, status="ready"):
            with self.ctx.explorer.connection() as db:
                cur = db.execute(
                    """INSERT INTO explorations(name,params,created,updated,version,status,starred,archived,keywords)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (name, json.dumps({"mode": "keyword", "query": name}, ensure_ascii=False),
                     "2026-01-01T00:00:00", "2026-01-01T00:00:00", 0, status, 0, archived, ""),
                )
                return cur.lastrowid

        def exists(eid):
            with self.ctx.explorer.connection() as db:
                return db.execute(
                    "SELECT count(*) FROM explorations WHERE id=?", (eid,)
                ).fetchone()[0]

        # 历史 archived=1、status=NULL 记录与普通已归档记录混合时都应准确删除
        null_status = insert("历史空状态", archived=1, status=None)
        ready = insert("普通已归档", archived=1, status="ready")
        result = self.post("deleteArchived", ids=[null_status, ready], confirm=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(exists(null_status), 0)
        self.assertEqual(exists(ready), 0)

        # 非法归档位 2 / NULL 均阻止整批删除
        valid = insert("合法归档", archived=1)
        bad_archived = insert("归档位为2", archived=2)
        bad_null_archived = insert("归档位为空", archived=None)
        for bad in (bad_archived, bad_null_archived):
            result = self.post("deleteArchived", 400, ids=[valid, bad], confirm=True)
            self.assertIn("error", result)
            self.assertEqual(exists(valid), 1)
            self.assertEqual(exists(bad), 1)

        # 用触发器模拟单条未删除：rowcount 不符必须报错并整批回滚
        skipped = insert("触发器忽略", archived=1)
        with self.ctx.explorer.connection() as db:
            db.execute(
                """CREATE TRIGGER skip_archived_delete BEFORE DELETE ON explorations
                   WHEN OLD.id=%d BEGIN SELECT RAISE(IGNORE); END""" % int(skipped)
            )
        try:
            result = self.post("deleteArchived", 400, ids=[valid, skipped], confirm=True)
            self.assertIn("error", result)
            self.assertEqual(exists(valid), 1)
            self.assertEqual(exists(skipped), 1)
        finally:
            with self.ctx.explorer.connection() as db:
                db.execute("DROP TRIGGER skip_archived_delete")

        result = self.post("deleteArchived", ids=[valid, skipped], confirm=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["deleted"], 2)
        self.assertEqual(exists(valid), 0)
        self.assertEqual(exists(skipped), 0)

    def test_guards(self):
        self.assertEqual(requests.get(self.url, timeout=4).status_code, 401)
        self.assertEqual(requests.post(self.url, json={}, timeout=4).status_code, 401)
        self.post("create", mode="keyword", query="test", limit=-1, status=400)
        self.ctx.config["web"]["readonly"] = True
        self.post("create", mode="keyword", query="test", status=403)
        self.search.assert_not_called()
