"""Run with Playwright + chromium. No live database, research API or model."""
import copy
import json
import os
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright
import requests

from core.db import Database
from core.explorer import Explorer
from core import explore_agent, explore_embeddings, explore_intent, explore_search
from test_explore_prescreen import plan, work, fake_judge
from web_server import Handler


def mock_source(source, path, args, key):
    assert source == "openalex"
    if "cites:" in args.get("filter", ""):
        return {"results": [work(765)]}
    if "search.semantic" in args:
        return {"results": [work(45)]}
    if args.get("page", 1) == 1:
        start = 100 if args.get("filter") else 0
        papers = [work(i + start) for i in range(100)]
        papers[0]["title"] = "Epoxy diffusion <img src=x onerror=alert(1)>"
        return {"results": papers}
    return {"results": [work(200), work(201)]}


def main():
    with ExitStack() as stack:
        folder = Path(stack.enter_context(TemporaryDirectory()))
        path = folder / "sandbox.db"
        ctx = SimpleNamespace(db_path=path, db=Database(str(path)), api_token="",
                              config={"web": {}, "llm": {"provider": "mock", "mock": {"model": "fixture"}}})
        stack.callback(ctx.db.close)
        ctx.explorer = Explorer(ctx)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.context = ctx
        stack.callback(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        root = f"http://127.0.0.1:{server.server_port}"
        rule = plan()
        rule["queries"] = ["epoxy diffusion"]
        ordinary_rule = dict(
            queries=["epoxy diffusion"],
            concepts=copy.deepcopy(rule["concepts"]),
            exclude=[], year_from=0, year_to=0, type="", cas=[], jcr=[], scu=[],
            top=False, limit=0, note="", model="fixture",
        )
        stack.enter_context(patch("core.explorer._adaptive_plan",
                                  side_effect=lambda *a, **k: copy.deepcopy(rule)))
        stack.enter_context(patch("core.explore_intent.plan",
                                  side_effect=lambda *a, **k: copy.deepcopy(ordinary_rule)))
        stack.enter_context(patch.object(explore_search, "_get", side_effect=mock_source))
        stack.enter_context(patch.object(explore_agent, "_judge_round", side_effect=fake_judge))
        stack.enter_context(patch.object(explore_agent, "MAX_ROUNDS", 1))
        stack.enter_context(patch("core.explore_embeddings._paths", return_value=(folder/"none", folder/"v.db")))
        encode = {"success": False}

        def fake_similarities(query, papers, cancel=None, *, model=explore_embeddings.MODEL):
            if not encode["success"]:
                raise FileNotFoundError("未找到本地模型权重")
            total = max(len(papers), 1)
            return [1.0 - i / total for i in range(len(papers))], dict(
                model=model, device="cuda", cache_hits=3)
        stack.enter_context(patch.object(explore_embeddings, "similarities",
                                         side_effect=fake_similarities))
        llm = stack.enter_context(patch("core.explore_ai._complete", side_effect=AssertionError("unexpected model")))
        ctx.api_token = "fixture"
        ctx.config["web"].update(protect_read=True, readonly=True)
        assert requests.get(root+"/api/explore?candidates=1", timeout=5).status_code == 401
        assert requests.post(root+"/api/explore", json={"action": "clearEmbeddingCache"},
                             headers={"X-API-Token": "fixture"}, timeout=5).status_code == 403
        ctx.api_token = ""
        ctx.config["web"].clear()
        with ctx.explorer.connection() as db:
            db.execute("""INSERT INTO explorations(id,name,params,version,status,keywords)
                VALUES(1,'历史测试','{"mode":"sentence","query":"旧记录","agent":true}',1,'ready','')""")
            db.execute("""INSERT INTO explore_versions VALUES(1,1,'2025-01-01',0,0,
                '{"agent":{"pool_total":978,"judged":57,"rounds":[],"budget":{},"limits":{}}}')""")
        browser = stack.enter_context(sync_playwright()).chromium.launch(
            headless=True, executable_path=os.environ.get("PAPERNEXUS_TEST_CHROMIUM") or None)
        stack.callback(browser.close)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(9000)
        errors, posts = [], []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        embedding_mock = {
            "enabled": False, "status": {}, "phase": "", "poll": 0,
            "downloads": {}, "status_gets": 0, "all_status_gets": 0, "posts": [],
        }

        def embedding_state(model="all-MiniLM-L6-v2", **overrides):
            if model == "Qwen3-Embedding-0.6B":
                state = {
                    "available": False, "reason": "未找到本地模型权重",
                    "model": model, "device": "运行时检测",
                    "files_ready": False, "dependencies_ready": False,
                    "install_command": "python -m pip install torch sentence-transformers transformers",
                    "directory": "data/models/Qwen3-Embedding-0.6B",
                    "source_url": "https://huggingface.co/Qwen/Qwen3-Embedding-0.6B",
                    "total_bytes": 1207470234,
                    "download": {"status": "idle", "downloaded_bytes": 0, "error": "", "file": ""},
                }
            else:
                state = {
                    "available": False, "reason": "未找到本地 MiniLM 模型",
                    "model": model, "device": "CPU",
                    "files_ready": False, "dependencies_ready": False,
                    "install_command": "python -m pip install numpy onnxruntime tokenizers",
                    "directory": "data/models/all-MiniLM-L6-v2",
                    "source_url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2",
                    "total_bytes": 90871461,
                    "download": {"status": "idle", "downloaded_bytes": 0, "error": "", "file": ""},
                }
            state.update(runtime_verified=False, gpu_name="NVIDIA Test GPU", preference="auto")
            state.update(overrides)
            return state

        def embedding_get(model):
            embedding_mock["status_gets"] += 1
            phase = embedding_mock.get("phase")
            if phase == "legacy":
                return {"available": False, "reason": "未找到本地模型权重",
                        "model": model, "device": "运行时检测"}
            state = embedding_mock["status"]
            if phase == "fail_progress":
                embedding_mock["poll"] = embedding_mock.get("poll", 0) + 1
                if embedding_mock["poll"] == 1:
                    state["download"] = {"status": "running", "downloaded_bytes": 45000000,
                                         "error": "", "file": "model.onnx"}
                else:
                    state["download"] = {"status": "failed", "downloaded_bytes": 0,
                                         "error": "模型文件 SHA256 校验失败", "file": ""}
                    embedding_mock["phase"] = "failed"
            elif phase == "retry_progress":
                embedding_mock["poll"] = embedding_mock.get("poll", 0) + 1
                if embedding_mock["poll"] <= 2:
                    state["download"] = {"status": "running", "downloaded_bytes": 70000000,
                                         "error": "", "file": "model.onnx"}
                else:
                    state.update(available=False, reason="未安装可选 priority 依赖",
                                 files_ready=True, dependencies_ready=False)
                    state["download"] = {"status": "completed", "downloaded_bytes": 90871461,
                                         "error": "", "file": ""}
                    embedding_mock["phase"] = "completed"
            elif phase == "install_progress":
                state.update(available=True, reason="", dependencies_ready=True, runtime_verified=True,
                             preference="cuda", device="cuda")
                state["download"] = {"status":"completed", "downloaded_bytes":90871461}
                embedding_mock["phase"] = "verified"
            elif phase == "cancel_progress":
                state["download"] = {"status": "running", "downloaded_bytes": 20000000,
                                     "error": "", "file": "model.onnx"}
            elif phase == "cancelling":
                state["download"] = {"status": "cancelled", "downloaded_bytes": 0,
                                     "error": "", "file": ""}
                embedding_mock["phase"] = "cancelled"
            return copy.deepcopy(state)

        def embedding_post(body):
            action = body.get("action")
            model = body.get("model", "all-MiniLM-L6-v2")
            embedding_mock["posts"].append((action, model))
            if action == "downloadEmbedding":
                count = embedding_mock["downloads"].get(model, 0) + 1
                embedding_mock["downloads"][model] = count
                embedding_mock["poll"] = 0
                if model == "Qwen3-Embedding-0.6B":
                    embedding_mock["phase"] = "cancel_progress"
                    state = embedding_state(model, download={
                        "status": "running", "downloaded_bytes": 10000000,
                        "error": "", "file": "model.safetensors"})
                elif count == 3:
                    assert body["device"] == "cuda"
                    embedding_mock["phase"] = "install_progress"
                    state = embedding_state(model, files_ready=True, download={
                        "status":"running", "stage":"正在验证 GPU 实际推理", "device":"cuda"})
                elif count == 1:
                    embedding_mock["phase"] = "fail_progress"
                    state = embedding_state(model, download={
                        "status": "running", "downloaded_bytes": 10000000,
                        "error": "", "file": "model.onnx"})
                else:
                    embedding_mock["phase"] = "retry_progress"
                    state = embedding_state(model, download={
                        "status": "running", "downloaded_bytes": 5000000,
                        "error": "", "file": "model.onnx"})
                embedding_mock["status"] = state
                return copy.deepcopy(state)
            if action == "cancelEmbedding":
                embedding_mock["phase"] = "cancelling"
                state = embedding_mock["status"]
                state["download"] = {"status": "cancelling", "downloaded_bytes": 20000000,
                                     "error": "", "file": "model.safetensors"}
                return copy.deepcopy(state)
            return copy.deepcopy(embedding_mock["status"])

        def route(rt):
            url = rt.request.url
            parsed = urlsplit(url)
            if not url.startswith(root + "/"):
                return rt.fulfill(status=200, body="")
            if parsed.path.startswith("/api/") and parsed.path not in ("/api/explore", "/api/auth/token"):
                return rt.fulfill(json={"topics": [], "items": [], "task": {}, "db": {}})
            if parsed.path == "/api/explore" and rt.request.method == "GET" and "embedding_status=1" in parsed.query:
                embedding_mock["all_status_gets"] += 1
                if embedding_mock["enabled"]:
                    model = parse_qs(parsed.query).get("model", [""])[0]
                    return rt.fulfill(json=embedding_get(model))
            if parsed.path == "/api/explore" and rt.request.method == "POST":
                body = rt.request.post_data_json
                posts.append(body)
                if body.get("action") == "author_intent":
                    return rt.fulfill(json={"intent": {
                        "is_author": False, "authors": [], "role": "any",
                        "year_from": 0, "year_to": 0, "topic": "",
                        "cas": [], "jcr": [], "type": "",
                    }})
                if body.get("action") == "scholar_list":
                    return rt.fulfill(json={"scholars": []})
                if (embedding_mock["enabled"]
                        and body.get("action") in ("downloadEmbedding", "cancelEmbedding")):
                    return rt.fulfill(json=embedding_post(body))
            rt.continue_()

        page.route("**/*", route)
        try:
            page.goto(root + "/#explorer/1/papers")
            page.get_by_text("历史初筛", exact=True).wait_for()
            assert "921" in page.locator(".xp-screen").inner_text()
            page.click("#xp-new")
            page.click('#xp-modes [data-value="sentence"]')
            page.check("#xp-agent")
            assert page.is_hidden("#xp-screenUpgrade") and page.is_visible("#xp-screenOptions")
            page.fill("#xp-query", "环氧微观扩散")
            page.locator("summary").filter(has_text="数据来源与命名").first.click()
            page.uncheck('input[name="source"][value="crossref"]')
            page.uncheck('input[name="source"][value="openalex"]')
            assert page.is_disabled("#xp-semantic")
            page.check('input[name="source"][value="openalex"]')
            for local in (False, True):
                for semantic in (False, True):
                    page.locator("#xp-localEmbedding").set_checked(local)
                    page.locator("#xp-semantic").set_checked(semantic)
                    assert page.is_checked("#xp-localEmbedding") == local
                    assert page.is_checked("#xp-semantic") == semantic
            page.select_option("#xp-embeddingModel", "all-MiniLM-L6-v2")
            before_check = embedding_mock["all_status_gets"]
            page.click("#xp-embeddingCheck")
            page.wait_for_function("document.querySelector('#xp-embeddingStatus').textContent.includes('未找到')")
            # Explicit local-model panel: sizes/source are immediate, nothing is checked or downloaded automatically.
            meta_text = page.locator("#xp-embeddingMeta").inner_text()
            assert "MB" in meta_text and "Hugging Face" in meta_text
            assert "data/models/all-MiniLM-L6-v2" in meta_text
            assert embedding_mock["all_status_gets"] >= before_check + 1
            checked_gets = embedding_mock["all_status_gets"]
            assert not any(p.get("action") in ("downloadEmbedding", "cancelEmbedding") for p in posts)
            page.locator("#xp-localEmbedding").uncheck()
            assert embedding_mock["all_status_gets"] == checked_gets
            embedding_mock["enabled"] = True
            embedding_mock["status"] = embedding_state()
            embedding_mock["phase"] = ""
            page.click("#xp-embeddingCheck")
            page.wait_for_function("document.querySelector('#xp-embeddingHardware').textContent.includes('NVIDIA Test GPU')")
            assert page.locator("#xp-embeddingInstallBox").is_hidden()
            assert "NVIDIA Test GPU" in page.locator("#xp-embeddingHardware").inner_text()
            assert page.locator("#xp-embeddingDevice").input_value() == "auto"
            assert "未找到" in page.locator("#xp-embeddingStatus").inner_text()
            assert not page.locator("#xp-localEmbedding").is_checked()
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 850})
                assert page.locator("#xp-embeddingPanel").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            page.set_viewport_size({"width": 1280, "height": 900})
            assert page.locator("#xp-embeddingProgress").is_hidden()
            page.click("#xp-embeddingDownload")
            page.wait_for_function("document.querySelector('#xp-embeddingProgressText').textContent.includes('%')")
            assert page.locator("#xp-embeddingProgress").is_visible()
            assert not page.is_checked("#xp-localEmbedding")
            assert page.locator("#xp-embeddingCancel").is_visible()
            page.wait_for_function("document.querySelector('#xp-embeddingPanel').dataset.status === 'failed'")
            assert "SHA256" in page.locator("#xp-embeddingDownloadError").inner_text()
            assert page.locator("#xp-embeddingDownload").inner_text() == "重试安装"
            assert page.locator("#xp-embeddingCancel").is_hidden()
            page.click("#xp-embeddingDownload")
            page.wait_for_function("document.querySelector('#xp-embeddingProgressText').textContent.includes('MB')")
            page.wait_for_function("document.querySelector('#xp-embeddingPanel').dataset.status === 'completed'")
            assert "已校验就绪" in page.locator("#xp-embeddingFilesState").inner_text()
            assert not page.is_checked("#xp-localEmbedding")
            assert "未安装" in page.locator("#xp-embeddingDepsState").inner_text()
            assert page.locator("#xp-embeddingDownload").is_enabled()
            assert "安装运行环境" in page.locator("#xp-embeddingDownload").inner_text()
            page.select_option("#xp-embeddingDevice", "cuda")
            page.click("#xp-embeddingDownload")
            page.wait_for_function("document.querySelector('#xp-embeddingProgressText').textContent.includes('正在验证')")
            assert page.locator("#xp-embeddingDevice").is_disabled()
            page.wait_for_function("document.querySelector('#xp-embeddingVerification').dataset.ready === 'true'")
            assert "GPU / CUDA" in page.locator("#xp-embeddingVerification").inner_text()
            page.select_option("#xp-embeddingDevice", "cpu")
            assert "切换设备" in page.locator("#xp-embeddingDownload").inner_text()
            assert not page.locator("#xp-localEmbedding").is_checked()
            # Switching models clears stale status and never auto-checks; cancel is live on the mocked worker.
            page.select_option("#xp-embeddingModel", "Qwen3-Embedding-0.6B")
            assert "data/models/Qwen3-Embedding-0.6B" in page.locator("#xp-embeddingMeta").inner_text()
            assert "GB" in page.locator("#xp-embeddingMeta").inner_text()
            assert page.locator("#xp-embeddingPanel").get_attribute("data-status") == "idle"
            embedding_mock["status"] = embedding_state("Qwen3-Embedding-0.6B")
            embedding_mock["phase"] = ""
            page.click("#xp-embeddingCheck")
            page.wait_for_function("document.querySelector('#xp-embeddingPanel').dataset.hasContract === 'true'")
            page.click("#xp-embeddingDownload")
            page.wait_for_function("document.querySelector('#xp-embeddingPanel').dataset.status === 'running'")
            assert page.locator("#xp-embeddingCancel").is_visible()
            page.click("#xp-embeddingCancel")
            page.wait_for_function("document.querySelector('#xp-embeddingPanel').dataset.status === 'cancelled'")
            assert page.locator("#xp-embeddingDownload").inner_text() == "重试安装"
            assert "已取消" in page.locator("#xp-embeddingStatus").inner_text()
            assert page.locator("#xp-embeddingCancel").is_hidden()
            # A legacy backend response disables download controls safely.
            embedding_mock["phase"] = "legacy"
            page.click("#xp-embeddingCheck")
            page.wait_for_function("document.querySelector('#xp-embeddingPanel').dataset.hasContract === 'false'")
            assert page.locator("#xp-embeddingDownload").is_disabled()
            assert "不支持模型下载" in page.locator("#xp-embeddingDownload").inner_text()
            embedding_mock["enabled"] = False
            page.select_option("#xp-embeddingModel", "all-MiniLM-L6-v2")
            page.locator("#xp-localEmbedding").check()
            page.wait_for_function("document.querySelector('#xp-embeddingStatus').textContent.includes('未找到')")
            page.select_option("#xp-preferRecent", "recent")
            page.select_option("#xp-pauseEvery", "200")
            page.click("#xp-submit")
            page.wait_for_function("document.querySelector('#xp-submit').textContent.includes('确认')")
            page.click("#xp-submit")
            page.locator("#xp-candidateBox").wait_for()
            created = next(p for p in posts if p["action"] == "create")
            assert created["sort_preference"] == "recent"
            assert "同分时近年优先" in page.locator(".xp-screen").inner_text()
            assert "临界摘要补查未启用" in page.locator(".xp-screen").inner_text()
            assert page.locator(".xp-year-summary").count() == 1
            page.click(".xp-year-summary summary")
            assert "近期专用路径" in page.locator(".xp-year-summary").inner_text()
            assert created["local_embedding"] and created["openalex_semantic"]
            assert created["embedding_model"] == "all-MiniLM-L6-v2"
            assert "基础排序" in page.locator(".xp-screen").inner_text()
            page.click("#xp-candidateBox > summary")
            page.wait_for_selector(".xp-screen-row")
            assert page.locator(".xp-screen-row").count() == 25
            page.click('#xp-candidatePage [data-action="candidatePage"]')
            page.wait_for_function("document.querySelector('#xp-candidatePage').innerText.includes('第 2 /')")
            page.select_option("#xp-candidateSelection", "outside")
            page.wait_for_function("document.querySelector('.xp-screen-row summary')?.innerText.includes('未进入判读')")
            page.select_option("#xp-candidateSelection", "")
            page.fill("#xp-candidateText", "10.1234/test0")
            page.click('[data-action="filterCandidates"]')
            page.wait_for_function("document.querySelector('#xp-candidatePage').innerText.includes('共 1 篇')")
            assert page.locator("#xp-candidatePage img").count() == 0
            page.click(".xp-screen-row > summary")
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 850})
                assert page.locator(".xp-screen").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            page.set_viewport_size({"width": 1280, "height": 850})
            page.click('[data-action="continueScreen"]')
            page.wait_for_function("document.querySelector('.xp-screen')?.innerText.includes('续查新增 2 篇')")
            assert page.locator("#xp-version").input_value() == "2"
            # Simulate a pre-fix version that stopped before creating its citation stream.
            with ctx.explorer.connection() as db:
                eid = db.execute("SELECT max(id) FROM explorations").fetchone()[0]
                def existing(v):
                    return list(db.execute("SELECT key,rank FROM explore_hits WHERE eid=? AND version=? ORDER BY rank",
                                           (eid, v)))
                original = [tuple(row) for row in existing(2)]
                seed = json.loads(db.execute("SELECT paper FROM explore_hits WHERE eid=? AND version=2 ORDER BY rank LIMIT 1",
                                             (eid,)).fetchone()[0])
                info = json.loads(db.execute("SELECT info FROM explore_versions WHERE eid=? AND version=2",
                                             (eid,)).fetchone()[0])
                info["agent"]["stop"] = "search_failed"
                info["agent"]["rounds"][-1]["next"] = dict(action="cites", direction="cites",
                                                            seed_title=seed["title"])
                info["agent"]["rounds"].append(dict(round=2, action="引用扩展", error="无效的种子参数"))
                db.execute("UPDATE explore_versions SET info=? WHERE eid=? AND version=2",
                           (json.dumps(info), eid))
            page.reload()
            page.wait_for_selector('[data-action="retryCitation"]')
            before = explore_search._get.call_count
            judged = explore_agent._judge_round.call_count
            page.click('[data-action="retryCitation"]')
            page.wait_for_function("document.querySelector('#xp-version')?.value === '3'", timeout=10000)
            assert page.locator('[data-action="retryCitation"]').count() == 0
            assert explore_search._get.call_count - before == 1
            assert explore_agent._judge_round.call_count == judged
            assert "cites:" in explore_search._get.call_args.args[2].get("filter", "")
            with ctx.explorer.connection() as db:
                assert original == [tuple(row) for row in existing(3)] == [tuple(row) for row in existing(2)]
            assert requests.post(root+"/api/explore", json={"action":"retryCitation","id":eid,"version":2},
                                 timeout=5).status_code >= 400

            # Ordinary sentence-topic flow: local vector controls stay usable,
            # online semantic search stays hidden/disabled, and results explain
            # basic vs vector ranking without agent/queue semantics.
            page.click("#xp-new")
            gets_before_mode = embedding_mock["all_status_gets"]
            page.click('#xp-modes [data-value="sentence"]')
            assert not page.is_checked("#xp-agent")
            assert page.is_hidden("#xp-screenUpgrade") and page.is_visible("#xp-screenOptions")
            assert page.is_hidden("#xp-semanticWrap")
            assert page.is_disabled("#xp-semantic") and not page.is_checked("#xp-semantic")
            assert embedding_mock["all_status_gets"] == gets_before_mode
            page.fill("#xp-query", "环氧微观扩散")
            page.locator("summary").filter(has_text="数据来源与命名").first.click()
            page.uncheck('input[name="source"][value="crossref"]')
            page.uncheck('input[name="source"][value="openalex"]')
            page.check('input[name="source"][value="openalex"]')
            page.select_option("#xp-embeddingModel", "all-MiniLM-L6-v2")
            assert page.locator("#xp-submit").inner_text().strip() == "生成英文检索式并筛选 →"
            posts_before = len(posts)
            gets_before_submit = embedding_mock["all_status_gets"]
            downloads_before = len([p for p in posts if p.get("action") in ("downloadEmbedding", "cancelEmbedding")])
            calls_before = explore_search._get.call_count
            page.click("#xp-submit")
            page.wait_for_selector(".xp-ordinary-screen", timeout=10000)
            page.wait_for_function("document.querySelector('#xp-version')?.value === '1'")
            created_ordinary = [p for p in posts[posts_before:] if p.get("action") == "create"][-1]
            assert created_ordinary["agent"] is False
            assert created_ordinary["local_embedding"] is False
            assert created_ordinary["embedding_model"] == "all-MiniLM-L6-v2"
            assert "openalex_semantic" not in created_ordinary
            assert embedding_mock["all_status_gets"] == gets_before_submit
            ordinary_calls = explore_search._get.call_args_list[calls_before:]
            assert ordinary_calls
            assert all("search.semantic" not in c.args[2] for c in ordinary_calls)
            assert all("cites:" not in str(c.args[2].get("filter", "")) for c in ordinary_calls)
            summary_text = page.locator(".xp-ordinary-screen").inner_text()
            assert "基础排序" in summary_text and "未启用本地向量" in summary_text
            assert "智能体" not in summary_text and "队列" not in summary_text
            assert page.locator('#xp-sort option[value="original"]').inner_text() == "融合排名"
            assert page.locator('#xp-sort option[value="score"]').inner_text() == "原检索分"
            assert "基础排序" in page.locator("#xp-criteria").text_content()
            first_row_text = page.locator(".xp-item").first.inner_text()
            assert "融合 #1" in first_row_text and "原检索分" in first_row_text
            assert "基础名次 #" in first_row_text and "融合分" in first_row_text
            page.locator(".xp-item").first.click()
            page.wait_for_selector("#xp-panelSummary")
            panel_text = page.locator("#xp-panelSummary").inner_text()
            assert "排序依据" in panel_text and "融合分" in panel_text
            assert "基础名次" in panel_text and "原检索分" in panel_text
            assert "RRF" in panel_text and "BM25" in panel_text and "概念" in panel_text
            assert "向量 未使用" in panel_text and "检索来源与名次" in panel_text
            assert "智能体判断" not in panel_text and "队列" not in panel_text

            # Ordinary topic with local vectors enabled: real parameters and
            # model/device/cache explanation, still no agent/semantic request.
            page.click("#xp-new")
            page.click('#xp-modes [data-value="sentence"]')
            page.fill("#xp-query", "环氧微观扩散")
            page.locator("summary").filter(has_text="数据来源与命名").first.click()
            page.uncheck('input[name="source"][value="crossref"]')
            page.uncheck('input[name="source"][value="openalex"]')
            page.check('input[name="source"][value="openalex"]')
            page.select_option("#xp-embeddingModel", "all-MiniLM-L6-v2")
            encode["success"] = True
            page.locator("#xp-localEmbedding").check()
            page.wait_for_function("document.querySelector('#xp-embeddingStatus').textContent.includes('未找到')")
            posts_before = len(posts)
            calls_before = explore_search._get.call_count
            page.click("#xp-submit")
            page.wait_for_function(
                "document.querySelector('.xp-ordinary-screen')?.innerText.includes('本地向量增强')",
                timeout=10000)
            page.wait_for_function("document.querySelector('#xp-version')?.value === '1'")
            created_local = [p for p in posts[posts_before:] if p.get("action") == "create"][-1]
            assert created_local["agent"] is False
            assert created_local["local_embedding"] is True
            assert created_local["embedding_model"] == "all-MiniLM-L6-v2"
            assert "openalex_semantic" not in created_local
            local_summary = page.locator(".xp-ordinary-screen").inner_text()
            assert "本地向量增强" in local_summary
            assert "模型 all-MiniLM-L6-v2" in local_summary
            assert "设备 GPU / CUDA" in local_summary
            assert "缓存命中 3 篇" in local_summary
            assert "智能体" not in local_summary and "队列" not in local_summary
            assert "本地向量 · all-MiniLM-L6-v2" in page.locator("#xp-criteria").text_content()
            assert "融合 #1" in page.locator(".xp-item").first.inner_text()
            page.locator(".xp-item").first.click()
            page.wait_for_selector("#xp-panelSummary")
            local_panel = page.locator("#xp-panelSummary").inner_text()
            assert "排序依据" in local_panel and "向量 未使用" not in local_panel
            assert "检索来源与名次" in local_panel
            assert "智能体判断" not in local_panel and "队列" not in local_panel
            local_calls = explore_search._get.call_args_list[calls_before:]
            assert local_calls and all("search.semantic" not in c.args[2] for c in local_calls)
            assert len([p for p in posts if p.get("action") in ("downloadEmbedding", "cancelEmbedding")]) == downloads_before

            # Archived history cards: restore / permanent delete; active cards keep pin / archive.
            with ctx.explorer.connection() as db:
                def insert_history(name, archived):
                    cur = db.execute(
                        """INSERT INTO explorations(name,params,created,updated,version,status,starred,archived,keywords)
                           VALUES(?,?,?,?,?,?,?,?,?)""",
                        (name, json.dumps({"mode": "keyword", "query": name}, ensure_ascii=False),
                         "2026-02-01T00:00:00", "2026-02-01T00:00:00", 0, "ready", 0, archived, ""))
                    return cur.lastrowid
                detail_id = insert_history("当前详情保留测试", 0)
                archived_del_id = insert_history("归档删除对象", 1)
                restore_id = insert_history("归档恢复对象", 1)
                current_archived_id = insert_history("归档当前删除对象", 1)

            def history_card(eid):
                return page.locator(f'.xp-history-item:has([data-action="open"][data-value="{eid}"])')

            page.goto(root + f"/#explorer/{detail_id}/papers")
            page.reload()
            page.locator("#xp-content h2", has_text="当前详情保留测试").wait_for()
            assert page.locator("#xp-archivedTools").is_hidden()
            active_card = history_card(detail_id)
            active_card.wait_for()
            assert active_card.locator('[data-action="star"]').count() == 1
            assert active_card.locator('[data-action="archive"]').inner_text().strip() == "归档"
            assert active_card.locator('[data-action="deleteArchived"]').count() == 0
            assert active_card.locator("[data-archive-check]").count() == 0
            page.select_option("#xp-filter", "archived")
            assert page.locator("#xp-archivedTools").is_visible()
            for eid in (archived_del_id, restore_id, current_archived_id):
                card = history_card(eid)
                card.wait_for()
                assert card.locator('[data-action="star"]').count() == 0
                assert card.locator('[data-action="archive"]').inner_text().strip() == "恢复"
                danger = card.locator('[data-action="deleteArchived"]')
                assert danger.inner_text().strip() == "永久删除"
                assert "xp-rail-danger" in (danger.get_attribute("class") or "")
                assert card.locator("[data-archive-check]").count() == 1
            # Cancel keeps the record and sends no request.
            page.fill("#xp-find", "归档")
            delete_before = len(posts)
            messages = []
            page.once("dialog", lambda d: (messages.append(d.message), d.dismiss()))
            history_card(archived_del_id).locator('[data-action="deleteArchived"]').click()
            page.wait_for_timeout(200)
            assert len(posts) == delete_before
            assert history_card(archived_del_id).count() == 1
            assert messages and "归档删除对象" in messages[0]
            assert "永久不可恢复" in messages[0] and "版本" in messages[0]
            assert "统读" in messages[0] and "AI 问答" in messages[0]
            assert "文献库" in messages[0] and "Zotero" in messages[0]
            # Restore still works and moves the card back to active history.
            history_card(restore_id).locator('[data-action="archive"]').click()
            history_card(restore_id).wait_for(state="detached")
            page.select_option("#xp-filter", "")
            page.fill("#xp-find", "")
            restored_card = history_card(restore_id)
            restored_card.wait_for()
            assert restored_card.locator('[data-action="archive"]').inner_text().strip() == "归档"
            assert restored_card.locator('[data-action="deleteArchived"]').count() == 0
            with ctx.explorer.connection() as db:
                assert db.execute("SELECT archived FROM explorations WHERE id=?", (restore_id,)).fetchone()[0] == 0
            # Confirming a non-current delete removes only that record and preserves detail, filter and search.
            page.select_option("#xp-filter", "archived")
            page.fill("#xp-find", "归档")
            assert page.locator("#xp-content h2").inner_text().strip() == "当前详情保留测试"
            page.once("dialog", lambda d: d.accept())
            history_card(archived_del_id).locator('[data-action="deleteArchived"]').click()
            history_card(archived_del_id).wait_for(state="detached")
            assert page.locator("#xp-filter").input_value() == "archived"
            assert page.locator("#xp-find").input_value() == "归档"
            assert page.locator("#xp-content h2").inner_text().strip() == "当前详情保留测试"
            with ctx.explorer.connection() as db:
                remaining = {row[0] for row in db.execute("SELECT id FROM explorations")}
            assert archived_del_id not in remaining
            assert {detail_id, restore_id, current_archived_id} <= remaining
            # Deleting the currently open archived record returns home and clears shortcuts.
            history_card(current_archived_id).locator('[data-action="open"]').click()
            page.locator("#xp-content h2", has_text="归档当前删除对象").wait_for()
            page.once("dialog", lambda d: d.accept())
            history_card(current_archived_id).locator('[data-action="deleteArchived"]').click()
            page.locator("#xp-search").wait_for()
            history_card(current_archived_id).wait_for(state="detached")
            assert page.locator("#xp-filter").input_value() == "archived"
            assert page.locator("#xp-find").input_value() == "归档"
            assert page.locator("#xp-back").is_hidden()
            assert page.locator("#xp-crumb").is_hidden()
            with ctx.explorer.connection() as db:
                remaining = {row[0] for row in db.execute("SELECT id FROM explorations")}
            assert current_archived_id not in remaining
            assert {detail_id, restore_id} <= remaining
            deleted_posts = [p for p in posts if p.get("action") == "deleteArchived"]
            assert [p.get("ids") for p in deleted_posts] == [[archived_del_id], [current_archived_id]]
            assert all(p.get("confirm") is True for p in deleted_posts)
            assert not [p for p in posts if p.get("action") == "delete"]

            # Archived batch selection / delete tools.
            with ctx.explorer.connection() as db:
                batch_a = insert_history("批量归档甲", 1)
                batch_b = insert_history("批量归档乙", 1)
                batch_c = insert_history("批量归档丙", 1)
                batch_other = insert_history("隐藏归档丁", 1)
                batch_extra = insert_history("全部归档戊", 1)
                current_batch_a = insert_history("批量当前甲", 1)
                current_batch_b = insert_history("批量当前乙", 1)
            page.goto(root + f"/#explorer/{detail_id}/papers")
            page.reload()
            page.locator("#xp-content h2", has_text="当前详情保留测试").wait_for()
            assert page.locator("#xp-archivedTools").is_hidden()
            page.select_option("#xp-filter", "archived")
            history_card(batch_a).wait_for()
            assert page.locator("#xp-archivedTools").is_visible()
            for eid, name in ((batch_a, "批量归档甲"), (batch_other, "隐藏归档丁")):
                box = history_card(eid).locator("[data-archive-check]")
                assert box.count() == 1
                assert name in (box.get_attribute("aria-label") or "")
            # Keyboard toggle selects without opening the card or losing current detail.
            box = history_card(batch_a).locator("[data-archive-check]")
            box.focus()
            page.keyboard.press("Space")
            assert history_card(batch_a).locator("[data-archive-check]").is_checked()
            assert "已选 1 条" in page.locator("#xp-archivedTools").inner_text()
            assert page.locator("#xp-content h2").inner_text().strip() == "当前详情保留测试"
            page.click('#xp-archivedTools [data-action="clearArchivedSelection"]')
            assert "已选 0 条" in page.locator("#xp-archivedTools").inner_text()
            assert not history_card(batch_a).locator("[data-archive-check]").is_checked()
            # Search and filter changes clear selection.
            history_card(batch_a).locator("[data-archive-check]").check()
            assert history_card(batch_a).locator("[data-archive-check]").is_checked()
            page.fill("#xp-find", "批量归档甲")
            history_card(batch_a).wait_for()
            assert not history_card(batch_a).locator("[data-archive-check]").is_checked()
            assert "已选 0 条" in page.locator("#xp-archivedTools").inner_text()
            page.fill("#xp-find", "")
            history_card(batch_b).wait_for()
            history_card(batch_b).locator("[data-archive-check]").check()
            page.select_option("#xp-filter", "")
            assert page.locator("#xp-archivedTools").is_hidden()
            assert page.locator("[data-archive-check]").count() == 0
            page.select_option("#xp-filter", "archived")
            history_card(batch_b).wait_for()
            assert not history_card(batch_b).locator("[data-archive-check]").is_checked()
            assert "已选 0 条" in page.locator("#xp-archivedTools").inner_text()
            # Select all / cancel all and filtered scope count.
            page.click('#xp-archivedTools [data-action="toggleAllArchived"]')
            assert "已选 7 条" in page.locator("#xp-archivedTools").inner_text()
            assert "取消全选" in page.locator('#xp-archivedTools [data-action="toggleAllArchived"]').inner_text()
            page.click('#xp-archivedTools [data-action="toggleAllArchived"]')
            assert "已选 0 条" in page.locator("#xp-archivedTools").inner_text()
            assert "全选当前匹配" in page.locator('#xp-archivedTools [data-action="toggleAllArchived"]').inner_text()
            page.fill("#xp-find", "批量归档")
            assert "已选 0 条" in page.locator("#xp-archivedTools").inner_text()
            assert "删除筛选结果（3）" in page.locator('#xp-archivedTools [data-action="deleteFilteredArchived"]').inner_text()
            page.click('#xp-archivedTools [data-action="toggleAllArchived"]')
            assert "已选 3 条" in page.locator("#xp-archivedTools").inner_text()
            assert history_card(batch_a).locator("[data-archive-check]").is_checked()
            assert history_card(batch_other).count() == 0
            page.fill("#xp-find", "")
            history_card(batch_other).wait_for()
            # Manual selection, cancel keeps selection and sends no request.
            history_card(batch_a).locator("[data-archive-check]").check()
            history_card(batch_b).locator("[data-archive-check]").check()
            assert "已选 2 条" in page.locator("#xp-archivedTools").inner_text()
            posts_before = len(posts)
            selected_messages = []
            page.once("dialog", lambda d: (selected_messages.append(d.message), d.dismiss()))
            page.click('#xp-archivedTools [data-action="deleteSelectedArchived"]')
            page.wait_for_timeout(200)
            assert len(posts) == posts_before
            assert history_card(batch_a).locator("[data-archive-check]").is_checked()
            assert history_card(batch_b).locator("[data-archive-check]").is_checked()
            assert "已选 2 条" in page.locator("#xp-archivedTools").inner_text()
            assert selected_messages
            confirm_text = selected_messages[0]
            for text in ("已归档", "所选", "2 条", "批量归档甲", "批量归档乙",
                         "永久不可恢复", "版本", "统读", "AI 问答", "文献库", "Zotero"):
                assert text in confirm_text, (text, confirm_text)
            # Confirm selected delete: only selected archived records removed; detail preserved.
            page.once("dialog", lambda d: d.accept())
            page.click('#xp-archivedTools [data-action="deleteSelectedArchived"]')
            history_card(batch_a).wait_for(state="detached")
            history_card(batch_b).wait_for(state="detached")
            assert page.locator("#xp-filter").input_value() == "archived"
            assert page.locator("#xp-content h2").inner_text().strip() == "当前详情保留测试"
            with ctx.explorer.connection() as db:
                remaining = {row[0] for row in db.execute("SELECT id FROM explorations")}
            assert batch_a not in remaining and batch_b not in remaining
            assert {detail_id, batch_c, batch_other, batch_extra, current_batch_a, current_batch_b} <= remaining
            selected_post = [p for p in posts if p.get("action") == "deleteArchived"][-1]
            assert selected_post.get("confirm") is True
            assert sorted(selected_post.get("ids", [])) == sorted([batch_a, batch_b])
            # Filtered delete uses only visible matches; hidden archived and active remain.
            page.fill("#xp-find", "批量归档丙")
            history_card(batch_c).wait_for()
            filtered_button = page.locator('#xp-archivedTools [data-action="deleteFilteredArchived"]')
            assert "删除筛选结果（1）" in filtered_button.inner_text()
            assert filtered_button.get_attribute("aria-label")
            filtered_messages = []
            page.once("dialog", lambda d: (filtered_messages.append(d.message), d.accept()))
            filtered_button.click()
            history_card(batch_c).wait_for(state="detached")
            assert filtered_messages and "当前筛选结果" in filtered_messages[0]
            assert "批量归档丙" in filtered_messages[0] and "1 条" in filtered_messages[0]
            assert page.locator("#xp-filter").input_value() == "archived"
            assert page.locator("#xp-find").input_value() == "批量归档丙"
            assert page.locator("#xp-content h2").inner_text().strip() == "当前详情保留测试"
            with ctx.explorer.connection() as db:
                remaining = {row[0] for row in db.execute("SELECT id FROM explorations")}
            assert batch_c not in remaining
            assert {detail_id, batch_other, batch_extra, current_batch_a, current_batch_b} <= remaining
            filtered_post = [p for p in posts if p.get("action") == "deleteArchived"][-1]
            assert filtered_post.get("ids") == [batch_c] and filtered_post.get("confirm") is True
            # Batch delete including the currently open archived record returns home and clears shortcuts.
            page.fill("#xp-find", "")
            history_card(current_batch_a).wait_for()
            history_card(current_batch_a).locator('[data-action="open"]').click()
            page.locator("#xp-content h2", has_text="批量当前甲").wait_for()
            history_card(current_batch_a).locator("[data-archive-check]").check()
            history_card(current_batch_b).locator("[data-archive-check]").check()
            page.once("dialog", lambda d: d.accept())
            page.click('#xp-archivedTools [data-action="deleteSelectedArchived"]')
            page.locator("#xp-search").wait_for()
            history_card(current_batch_a).wait_for(state="detached")
            history_card(current_batch_b).wait_for(state="detached")
            assert page.locator("#xp-filter").input_value() == "archived"
            assert page.locator("#xp-find").input_value() == ""
            assert page.locator("#xp-back").is_hidden()
            assert page.locator("#xp-crumb").is_hidden()
            with ctx.explorer.connection() as db:
                remaining = {row[0] for row in db.execute("SELECT id FROM explorations")}
            assert current_batch_a not in remaining and current_batch_b not in remaining
            assert {detail_id, batch_other, batch_extra} <= remaining
            current_post = [p for p in posts if p.get("action") == "deleteArchived"][-1]
            assert sorted(current_post.get("ids", [])) == sorted([current_batch_a, current_batch_b])
            # No search: full delete targets all archived records, with count; home/new draft stays.
            history_card(batch_other).wait_for()
            history_card(batch_extra).wait_for()
            all_button = page.locator('#xp-archivedTools [data-action="deleteFilteredArchived"]')
            assert "全部删除（2）" in all_button.inner_text()
            assert "全部已归档" in (all_button.get_attribute("aria-label") or "")
            all_messages = []
            page.once("dialog", lambda d: (all_messages.append(d.message), d.accept()))
            all_button.click()
            history_card(batch_other).wait_for(state="detached")
            history_card(batch_extra).wait_for(state="detached")
            assert all_messages and "全部已归档" in all_messages[0] and "2 条" in all_messages[0]
            for text in ("隐藏归档丁", "全部归档戊", "永久不可恢复", "统读", "AI 问答", "文献库", "Zotero"):
                assert text in all_messages[0]
            assert page.locator("#xp-filter").input_value() == "archived"
            assert page.locator("#xp-find").input_value() == ""
            assert page.locator("#xp-search").is_visible()
            with ctx.explorer.connection() as db:
                remaining = {row[0] for row in db.execute("SELECT id FROM explorations")}
            assert batch_other not in remaining and batch_extra not in remaining
            assert {detail_id} <= remaining
            all_post = [p for p in posts if p.get("action") == "deleteArchived"][-1]
            assert sorted(all_post.get("ids", [])) == sorted([batch_other, batch_extra])
            # Empty archived set disables dangerous actions.
            assert page.locator('#xp-archivedTools [data-action="deleteFilteredArchived"]').is_disabled()
            assert page.locator('#xp-archivedTools [data-action="deleteSelectedArchived"]').is_disabled()
            assert page.locator('#xp-archivedTools [data-action="toggleAllArchived"]').is_disabled()
            # Small-screen compact toolbar does not overflow.
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 850})
                if page.locator("#xp-rail").is_hidden():
                    page.click("#xp-toggle")
                assert page.locator("#xp-archivedTools").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            page.set_viewport_size({"width": 1280, "height": 900})

            llm.assert_not_called()
            assert not errors, errors
            print("PASS: token, read-only, legacy, 4 switch combinations, mocked download/fail/retry/cancel, submit, fallback, pages, filters, legacy citation retry, ordinary topic basic/vector UI, XSS, desktop and mobile layout, console")
        except Exception:
            print("Browser errors", errors, "actions", [p["action"] for p in posts])
            print(page.locator("#view-explorer").inner_text()[:800])
            raise


if __name__ == "__main__":
    main()
