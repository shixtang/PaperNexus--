"""Run with Playwright + chromium. No live database, research API or model."""
import copy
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
from core import explore_agent, explore_search
from test_explore_prescreen import plan, work, fake_judge
from web_server import Handler


def mock_source(source, path, args, key):
    assert source == "openalex"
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
        stack.enter_context(patch("core.explorer._adaptive_plan", return_value=rule))
        stack.enter_context(patch.object(explore_search, "_get", side_effect=mock_source))
        stack.enter_context(patch.object(explore_agent, "_judge_round", side_effect=fake_judge))
        stack.enter_context(patch.object(explore_agent, "MAX_ROUNDS", 1))
        stack.enter_context(patch("core.explore_embeddings._paths", return_value=(folder/"none", folder/"v.db")))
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
        browser = stack.enter_context(sync_playwright()).chromium.launch(headless=True)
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
            page.wait_for_function("document.querySelector('#xp-embeddingPanel').dataset.hasContract === 'true'")
            page.locator("#xp-embeddingInstallBox").wait_for(state="visible")
            assert page.locator("#xp-embeddingInstallBox").is_visible()
            assert "pip install" in page.locator("#xp-embeddingInstall").inner_text()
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
            assert page.locator("#xp-embeddingDownload").inner_text() == "重试下载"
            assert page.locator("#xp-embeddingCancel").is_hidden()
            page.click("#xp-embeddingDownload")
            page.wait_for_function("document.querySelector('#xp-embeddingProgressText').textContent.includes('MB')")
            page.wait_for_function("document.querySelector('#xp-embeddingPanel').dataset.status === 'completed'")
            assert "已校验就绪" in page.locator("#xp-embeddingFilesState").inner_text()
            assert not page.is_checked("#xp-localEmbedding")
            assert "未安装" in page.locator("#xp-embeddingDepsState").inner_text()
            assert page.locator("#xp-embeddingInstallBox").is_visible()
            assert page.locator("#xp-embeddingDownload").is_disabled()
            assert "基础排序" in page.locator("#xp-embeddingStatus").inner_text()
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
            assert page.locator("#xp-embeddingDownload").inner_text() == "重新下载"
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
            llm.assert_not_called()
            assert not errors, errors
            print("PASS: token, read-only, legacy, 4 switch combinations, mocked download/fail/retry/cancel, submit, fallback, pages, filters, XSS, desktop and mobile layout, console")
        except Exception:
            print("Browser errors", errors, "actions", [p["action"] for p in posts])
            print(page.locator("#view-explorer").inner_text()[:800])
            raise


if __name__ == "__main__":
    main()
