"""Browser checks for author-search frontend with mocked /api/explore protocol.

Run with Playwright + chromium. No live database, research API, model or network.
"""
import copy
import json
import os
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

from core.db import Database
from core.explorer import Explorer
from web_server import Handler


def make_detail(eid, item):
    item = copy.deepcopy(item)
    item.update({
        "id": eid,
        "name": item.get("name") or item.get("query") or f"探索 {eid}",
        "query": item.get("query") or item.get("name") or f"query {eid}",
        "mode": item.get("mode") or "sentence",
        "status": "ready",
        "version": 1,
        "interval": 0,
        "agent": False,
    })
    paper = {
        "key": f"p{eid}", "rank": 1, "title": "Author Test Paper",
        "score": 8.0, "year": 2024, "journal": "Journal of Tests",
        "authors": item.get("author_name") or "Test Author",
        "doi": "10.1000/author-test", "abstract": "A complete abstract.",
        "abstract_zh": "", "citations": 3, "oa": False, "saved": False,
        "zotero": False, "new": False, "type": item.get("type") or "article",
        "author_status": "confirmed" if item.get("author_id") else None,
        "prescreen_score": 8.0, "basic_rank": 1,
    }
    return {
        "item": item,
        "version": 1,
        "versions": [{"version": 1, "created": "2026-01-01T00:00:00", "count": 1}],
        "papers": [paper],
        "total": 1,
        "model": "mock-model",
        "prescreen_available": True,
        "scu_available": False,
        "scopus_available": False,
        "warnings": [],
        "intent": None,
        "agent": None,
        "prescreen": None,
        "ordinary_ranking": {
            "mode": "basic", "requested_local": False, "fallback_reason": "",
            "eligible": 1, "selected": 1, "limit": 0, "locked": False,
            "rank_locked": False, "rank_mode": "ranked",
        },
        "has_more": False,
        "reading": None,
        "abstract_job": None,
        "translation_jobs": [],
    }


def main():
    with ExitStack() as stack:
        folder = Path(stack.enter_context(TemporaryDirectory()))
        path = folder / "author_sandbox.db"
        ctx = SimpleNamespace(
            db_path=path, db=Database(str(path)), api_token="",
            config={"web": {}, "llm": {"provider": "mock", "mock": {"model": "fixture"}}},
        )
        stack.callback(ctx.db.close)
        ctx.explorer = Explorer(ctx)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.context = ctx
        stack.callback(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        root = f"http://127.0.0.1:{server.server_port}"

        state = {
            "posts": [],
            "history": [{
                "id": 50, "name": "旧探索记录", "query": "旧探索查询",
                "mode": "sentence", "count": 1, "version": 1, "status": "ready",
                "updated": "2026-01-01T00:00:00", "created": "2026-01-01T00:00:00",
                "interval": 0, "archived": False, "starred": False,
                "saved_count": 0, "zotero_count": 0,
            }],
            "scholars": [{
                "id": "A700", "author_ids": ["A700", "A701"],
                "name": "Saved <b>Scholar</b>", "alias": "Saved Scholar",
                "orcid": "0000-0002-0000-0001",
                "affiliation": "<img src=x onerror=window.__savedXss=1>",
                "affiliations": ["Test University"],
                "institution": "Test University", "department": "Chemistry",
                "works_count": 42, "watching": False,
            }],
            "details": {},
            "next_id": 100,
        }
        state["details"][50] = make_detail(50, {
            "name": "旧探索记录", "query": "旧探索查询", "mode": "sentence",
        })

        def detail_for(eid):
            return state["details"].get(eid) or make_detail(eid, {"name": f"探索 {eid}"})

        def handle_post(body):
            action = body.get("action")
            if action == "scholar_list":
                return {"scholars": copy.deepcopy(state["scholars"])}
            if action == "scholar_save":
                author = copy.deepcopy(body.get("author") or {})
                author["watching"] = False
                existing = next((s for s in state["scholars"] if s.get("id") == author.get("id")), None)
                if existing:
                    watching = bool(existing.get("watching"))
                    existing.update(author)
                    existing["watching"] = watching
                else:
                    state["scholars"].append(author)
                return {"ok": True, "scholars": copy.deepcopy(state["scholars"])}
            if action == "scholar_remove":
                aid = str(body.get("author_id") or "")
                state["scholars"] = [s for s in state["scholars"] if str(s.get("id")) != aid]
                return {"ok": True, "scholars": copy.deepcopy(state["scholars"])}
            if action == "scholar_watch":
                aid = str(body.get("author_id") or "")
                enabled = bool(body.get("enabled"))
                for scholar in state["scholars"]:
                    if str(scholar.get("id")) == aid:
                        scholar["watching"] = enabled
                return {"ok": True, "scholars": copy.deepcopy(state["scholars"])}
            if action == "author_intent":
                query = str(body.get("query") or "")
                empty = {"is_author": False, "authors": [], "role": "any",
                         "year_from": 0, "year_to": 0, "topic": "",
                         "cas": [], "jcr": [], "type": ""}
                if "四川大学" in query or "徐定国" in query:
                    return {"intent": {
                        "is_author": True,
                        "authors": [{"name": "徐定国", "institution": "四川大学", "department": "化学学院"}],
                        "role": "corresponding", "year_from": 2020, "year_to": 2025,
                        "topic": "MOF 吸附", "cas": [1], "jcr": ["Q1"], "type": "article",
                    }}
                if "Dingguo Xu" in query or "0000-0002-1234-5678" in query:
                    return {"intent": {
                        "is_author": True,
                        "authors": [{"name": "Dingguo Xu", "institution": "Sichuan University", "department": "Chemistry"}],
                        "role": "first", "year_from": 0, "year_to": 0, "topic": "",
                        "cas": [], "jcr": [], "type": "",
                    }}
                if "Two Authors" in query:
                    return {"intent": {
                        "is_author": True,
                        "authors": [
                            {"name": "Dingguo Xu", "institution": "Sichuan University", "department": "Chemistry"},
                            {"name": "Second Author", "institution": "Other University", "department": "Physics"},
                        ],
                        "role": "any", "year_from": 0, "year_to": 0, "topic": "",
                        "cas": [], "jcr": [], "type": "",
                    }}
                return {"intent": empty}
            if action == "author_discover":
                query = str(body.get("query") or "")
                if "Many Authors" in query:
                    authors = []
                    for i in range(50):
                        candidate = {
                            "id": f"A{5000 + i}", "author_ids": [f"A{5000 + i}"],
                            "name": f"Same Name {i}",
                            "alias": f"Same Name {i}",
                            "orcid": f"0000-0001-0000-{i:04d}",
                            "affiliation": f"University {i}",
                            "affiliations": [f"University {i}", f"Former Institute {i}"],
                            "institution": f"University {i}", "department": f"Department {i}",
                            "works_count": 100 - i, "confidence": "high" if i == 0 else "medium",
                            "evidence": [f"身份线索 {i}"],
                            "conflicts": [],
                            "papers": [
                                {"title": f"Representative Paper {i}", "doi": f"10.1000/rep{i}", "year": 2024},
                                {"title": f"Other Paper {i}", "doi": f"10.1000/other{i}", "year": 2023},
                            ],
                            "coauthors": [f"Coauthor {i}"],
                            "homepage": f"https://example.test/{i}",
                            "saved": False,
                        }
                        if i == 0:
                            candidate["affiliations"] = [f"History University {j}" for j in range(100)]
                            candidate["affiliation"] = "History University 0"
                            candidate["institution"] = "History University 0"
                        authors.append(candidate)
                    authors.extend([copy.deepcopy(authors[0]), copy.deepcopy(authors[1])])
                    return {"authors": authors, "warnings": []}
                if "NoMatch" in query:
                    return {"authors": [], "warnings": ["未找到匹配作者"]}
                if "徐定国" in query:
                    return {"authors": [
                        {
                            "id": "A100", "author_ids": ["A100", "A101"],
                            "name": "徐定国", "alias": "Dingguo Xu",
                            "orcid": "0000-0002-1234-5678",
                            "affiliation": "四川大学 <img src=x onerror=window.__xss=1>",
                            "affiliations": ["四川大学", "Peking University"],
                            "institution": "四川大学", "department": "化学学院",
                            "works_count": 120, "confidence": "high",
                            "evidence": ["官网简介匹配 <img src=x onerror=window.__xss=1>"],
                            "conflicts": ["机构不一致 <b>提示</b>"],
                            "papers": [{"title": "Paper <img src=x onerror=window.__xss=1>", "doi": "10.1000/x", "year": 2024}],
                            "coauthors": ["Alice <svg onload=window.__xss=1>"],
                            "homepage": "javascript:window.__xss=1",
                            "saved": False,
                        },
                        {
                            "id": "A102", "author_ids": ["A102"],
                            "name": "徐定国（冲突候选）", "orcid": "",
                            "affiliation": "Other University", "affiliations": ["Other University"],
                            "works_count": 3, "confidence": "conflict",
                            "conflicts": ["同名不同机构"], "evidence": [], "papers": [],
                            "coauthors": [], "saved": False,
                        },
                    ], "warnings": ["存在同名作者 <script>window.__xss=1</script>"]}
                if "Second Author" in query:
                    return {"authors": [{
                        "id": "A200", "author_ids": ["A200", "A201"],
                        "name": "Second Author", "alias": "Second Author",
                        "orcid": "0000-0003-0000-0002",
                        "affiliation": "Other University", "affiliations": ["Other University"],
                        "institution": "Other University", "department": "Physics",
                        "works_count": 33, "confidence": "medium",
                        "evidence": ["合作者匹配"], "conflicts": [], "papers": [],
                        "coauthors": [], "homepage": "https://example.test/second",
                        "saved": False,
                    }], "warnings": []}
                if "Dingguo Xu" in query or "0000-0002-1234-5678" in query or "Saved" in query:
                    return {"authors": [{
                        "id": "A100", "author_ids": ["A100", "A101"],
                        "name": "Dingguo Xu", "alias": "Dingguo Xu",
                        "orcid": "0000-0002-1234-5678",
                        "affiliation": "Sichuan University",
                        "affiliations": ["Sichuan University", "Peking University"],
                        "institution": "Sichuan University", "department": "Chemistry",
                        "works_count": 120, "confidence": "high",
                        "evidence": ["ORCID 匹配"], "conflicts": [],
                        "papers": [{"title": "Representative Paper", "doi": "10.1000/rep", "year": 2023}],
                        "coauthors": ["Co Author"], "homepage": "https://example.test/dingguo",
                        "saved": False,
                    }, {
                        "id": "A150", "author_ids": ["A150"],
                        "name": "Dingguo Xu (other)", "orcid": "",
                        "affiliation": "Another University", "affiliations": ["Another University"],
                        "works_count": 5, "confidence": "low",
                        "conflicts": ["机构不同"], "evidence": [], "papers": [],
                        "coauthors": [], "saved": False,
                    }], "warnings": []}
                return {"authors": [{
                    "id": "A900", "author_ids": ["A900"], "name": query or "Unknown Author",
                    "orcid": "", "affiliation": "Test University", "affiliations": ["Test University"],
                    "works_count": 1, "confidence": "low", "evidence": [], "conflicts": [],
                    "papers": [], "coauthors": [], "saved": False,
                }], "warnings": []}
            if action == "author_lookup":
                return {"authors": [{
                    "id": "A990", "author_ids": ["A990"], "name": "Old Author",
                    "orcid": "0000-0009-0000-0001", "affiliation": "Old University",
                    "affiliations": ["Old University"], "works_count": 7,
                }]}
            if action == "create":
                eid = state["next_id"]
                state["next_id"] += 1
                state["details"][eid] = make_detail(eid, body)
                return {"id": eid}
            if action == "delete":
                return {"ok": True}
            return {"ok": True}

        def route(rt):
            url = rt.request.url
            parsed = urlsplit(url)
            if not url.startswith(root + "/"):
                return rt.fulfill(status=200, body="")
            if parsed.path.startswith("/api/") and parsed.path != "/api/explore":
                return rt.fulfill(json={"topics": [], "items": [], "task": {}, "db": {}})
            if parsed.path == "/api/explore":
                if rt.request.method == "GET":
                    qs = parse_qs(parsed.query)
                    if "id" in qs:
                        return rt.fulfill(json=detail_for(int(qs["id"][0])))
                    return rt.fulfill(json={
                        "items": copy.deepcopy(state["history"]),
                        "model": "mock-model",
                        "prescreen_available": True,
                        "scu_available": False,
                        "scopus_available": False,
                    })
                if rt.request.method == "POST":
                    body = rt.request.post_data_json or {}
                    state["posts"].append(body)
                    return rt.fulfill(json=handle_post(body))
            rt.continue_()

        browser = stack.enter_context(sync_playwright()).chromium.launch(
            headless=True, executable_path=os.environ.get("PAPERNEXUS_TEST_CHROMIUM") or None)
        stack.callback(browser.close)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(9000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.route("**/*", route)
        page.add_init_script("""(() => {
          const orig = window.fetch.bind(window);
          window.__fetchGates = {};
          window.__fetchHeld = {};
          window.__fetchReleasers = {};
          window.fetch = async (...args) => {
            const [url, opts] = args;
            let body = null;
            try { body = opts && opts.body ? JSON.parse(opts.body) : null; } catch {}
            const key = body && ["author_intent", "author_discover"].includes(body.action)
              ? body.action + "|" + String(body.query || "") : "";
            if (key && window.__fetchGates[key]) {
              const res = await orig(...args);
              const text = await res.text();
              window.__fetchHeld[key] = true;
              await window.__fetchGates[key];
              delete window.__fetchGates[key];
              return new Response(text, {
                status: res.status, statusText: res.statusText,
                headers: {"Content-Type": "application/json"},
              });
            }
            return orig(...args);
          };
          window.__armFetchGate = (key) => {
            let release;
            window.__fetchGates[key] = new Promise(r => { release = r; });
            window.__fetchReleasers[key] = release;
            delete window.__fetchHeld[key];
          };
          window.__releaseFetchGate = (key) => {
            const release = window.__fetchReleasers[key];
            if (release) release();
          };
        })();""")

        def posts(action):
            return [p for p in state["posts"] if p.get("action") == action]

        def arm_fetch(action, query):
            page.evaluate("key => window.__armFetchGate(key)", f"{action}|{query}")

        def wait_held(action, query):
            key = f"{action}|{query}"
            page.wait_for_function("key => Boolean(window.__fetchHeld[key])", arg=key)

        def release_fetch(action, query):
            page.evaluate("key => window.__releaseFetchGate(key)", f"{action}|{query}")

        def wait_home():
            page.wait_for_selector("#xp-search")
            page.wait_for_selector('#xp-modes [data-value="sentence"][aria-pressed="true"]')

        def click_new():
            had = page.evaluate("Boolean(document.querySelector('#xp-query'))")
            if had:
                page.evaluate("document.querySelector('#xp-query').setAttribute('data-old-form','1')")
            page.click("#xp-new")
            if had:
                page.wait_for_function(
                    "!document.querySelector('#xp-query') || !document.querySelector('#xp-query').hasAttribute('data-old-form')")
            wait_home()
            assert page.locator("#xp-query").input_value() == ""
            assert not page.is_checked("#xp-agent")

        def wait_selected(slot):
            page.wait_for_selector(f'#xp-authorFlow .xp-author-selected:has-text("已选作者")')
            assert page.locator(f'[data-author-slot="{slot}"] .xp-author-selected').count() == 1

        def fill_slot(slot, values):
            for key, value in values.items():
                if slot == "primary" and key in ("doi", "profile_text", "homepage"):
                    site = page.locator("#xp-authorSite")
                    if not site.evaluate("el => el.open"):
                        site.locator("summary").click()
                    site.locator(f'[data-author-site="{key}"]').fill(value)
                else:
                    page.locator(f'[data-author-field="{key}"][data-slot="{slot}"]').fill(value)

        try:
            # Default entry: sentence mode, agent off, prominent author entry,
            # old direct author entry, escaped saved scholars, history available.
            page.goto(root + "/#explorer")
            wait_home()
            assert page.locator("#xp-authorEntry").is_visible()
            assert "作者检索" in page.locator('[data-action="authorMode"]').inner_text()
            assert page.locator("#xp-adaptivePanels").is_visible()
            assert page.locator("#xp-manualAuthor").count() == 1
            assert not page.locator("#xp-manualAuthor").evaluate("el => el.open")
            assert "按姓名或编号快速查找" in page.locator("#xp-adaptivePanels").inner_text()
            assert "直接查作者 · 免模型" not in page.locator("#xp-adaptivePanels").inner_text()
            assert page.locator("#xp-adaptivePanels .xp-plan, #xp-adaptivePanels .xp-plan-empty").count() == 0
            assert not page.is_checked("#xp-agent")
            page.wait_for_selector('#xp-scholars [data-scholar-id="A700"]')
            assert page.locator("#xp-scholars img").count() == 0
            assert "Saved <b>Scholar</b>" in page.locator("#xp-scholars").inner_text()
            assert page.locator("#xp-history [data-action='open'][data-value='50']").count() == 1
            assert page.evaluate("Boolean(window.__savedXss)") is False

            # Typing and operating controls must not redraw the form.
            page.locator("#xp-query").evaluate("el => el.dataset.keep = 'same-node'")
            page.fill("#xp-query", "草稿内容")
            assert page.locator("#xp-query").get_attribute("data-keep") == "same-node"
            assert page.locator("#xp-query").input_value() == "草稿内容"
            page.check("#xp-agent")
            assert page.locator("#xp-query").get_attribute("data-keep") == "same-node"
            assert page.locator("#xp-query").input_value() == "草稿内容"
            page.uncheck("#xp-agent")

            # New/shortcut resets to default sentence and clears agent.
            page.check("#xp-agent")
            click_new()

            # Explicit history/share link opens results, not a new default form.
            page.goto(root + "/#explorer/50/v1/papers")
            page.wait_for_selector("#xp-criteria")
            assert "旧探索查询" in page.locator("#xp-criteria").text_content()
            assert page.locator(".xp-item").count() == 1
            # Sidebar re-entry defaults to sentence again even with history present.
            page.click("#nav-explorer")
            wait_home()
            assert not page.is_checked("#xp-agent")
            assert page.locator("#xp-history [data-action='open'][data-value='50']").count() == 1

            # Similar seed prefill is preserved, and Ctrl+Alt+N returns to fresh sentence.
            page.evaluate("Explorer.openSimilar('10.1234/seed')")
            page.wait_for_function(
                "document.querySelector('#xp-modes [data-value=\"similar\"]')?.getAttribute('aria-pressed') === 'true'")
            assert page.locator("#xp-query").input_value() == "10.1234/seed"
            page.locator("#xp-query").blur()
            page.keyboard.press("Control+Alt+n")
            page.wait_for_function(
                "document.querySelector('#xp-modes [data-value=\"sentence\"]')?.getAttribute('aria-pressed') === 'true'")
            assert page.locator("#xp-query").input_value() == ""

            # Main-box Chinese natural-language author query: detect, show verification,
            # discover candidates, never silently create a topic search.
            page.fill("#xp-query", "四川大学 徐定国 老师近五年的论文")
            page.click("#xp-submit")
            page.wait_for_selector('#xp-authorFlow .xp-author-candidate')
            intent_post = posts("author_intent")[-1]
            assert intent_post["query"] == "四川大学 徐定国 老师近五年的论文"
            discover_post = posts("author_discover")[-1]
            assert discover_post["query"] == "徐定国"
            assert discover_post["institution"] == "四川大学"
            assert discover_post["department"] == "化学学院"
            assert not posts("create")
            assert page.locator("#xp-start").input_value() == "2020"
            assert page.locator("#xp-end").input_value() == "2025"
            assert page.locator("#xp-type").input_value() == "article"
            assert page.locator('[data-author-constraint="role"]').input_value() == "corresponding"
            assert page.locator('[data-author-constraint="topic"]').input_value() == "MOF 吸附"
            assert page.locator('[data-author-cas][value="1"]').is_checked()
            assert page.locator('[data-author-jcr][value="Q1"]').is_checked()
            # Malicious public metadata is escaped and unsafe homepage URL is not linked.
            assert page.evaluate("Boolean(window.__xss)") is False
            assert page.locator("#xp-authorFlow img").count() == 0
            assert page.locator("#xp-authorFlow script").count() == 0
            assert page.locator("#xp-authorFlow svg").count() == 0
            card_text = page.locator("#xp-authorFlow").text_content()
            assert "高置信" in card_text and "身份冲突" in card_text
            assert "官网简介匹配" in card_text and "机构不一致" in card_text
            assert "10.1000/x" in card_text and "Alice" in card_text
            assert page.locator('#xp-authorFlow a[href^="javascript:"]').count() == 0
            assert page.locator("#xp-submit").inner_text().strip() == "查找候选作者"
            assert page.locator('#xp-authorFlow .xp-author-card.selected').count() == 0
            # Explicit force_topic creates an ordinary sentence exploration.
            page.click('[data-action="authorForceTopic"]')
            page.wait_for_function("document.querySelectorAll('.xp-item').length === 1")
            force_post = posts("create")[-1]
            assert force_post["force_topic"] is True
            assert force_post["agent"] is False
            assert "author_id" not in force_post and "author_topic" not in force_post
            assert force_post["query"] == "四川大学 徐定国 老师近五年的论文"
            click_new()

            # Pure English name and explicit ORCID from main box.
            page.fill("#xp-query", "Dingguo Xu")
            page.click("#xp-submit")
            page.wait_for_selector('#xp-authorFlow .xp-author-candidate')
            assert posts("author_discover")[-1]["query"] == "Dingguo Xu"
            assert len(posts("create")) == 1
            click_new()
            page.fill("#xp-query", "0000-0002-1234-5678")
            page.click("#xp-submit")
            page.wait_for_selector('#xp-authorFlow .xp-author-candidate')
            assert posts("author_discover")[-1]["query"] == "0000-0002-1234-5678"
            assert len(posts("create")) == 1
            click_new()

            # Ordinary topic still detects non-author and creates agent:false topic.
            page.fill("#xp-query", "环氧微观扩散")
            page.click("#xp-submit")
            page.wait_for_function("document.querySelectorAll('.xp-item').length === 1")
            ordinary = posts("create")[-1]
            assert ordinary["mode"] == "sentence" and ordinary["agent"] is False
            assert "author_id" not in ordinary and "author_topic" not in ordinary
            click_new()

            # Direct author entry needs no main text; candidates cannot be confirmed
            # before selection; two authors use separate ID groups; combined filters
            # are passed to create and restored by refine.
            page.click('[data-action="authorMode"]')
            page.wait_for_selector('#xp-authorFlow [data-author-field="query"][data-slot="primary"]')
            assert page.locator("#xp-query").input_value() == ""
            assert page.locator("#xp-adaptivePanels").is_hidden()
            fill_slot("primary", {
                "query": "Dingguo Xu", "institution": "Sichuan University",
                "department": "Chemistry", "doi": "10.1021/test",
                "coauthor": "Co Author", "homepage": "https://example.test/dingguo",
                "profile_text": "公开简介 <script>window.__xss2=1</script>",
            })
            page.click('[data-action="authorDiscover"][data-value="primary"]')
            page.wait_for_selector('#xp-authorFlow [data-candidate-slot="primary"]')
            discover_direct = posts("author_discover")[-1]
            assert discover_direct["query"] == "Dingguo Xu"
            assert discover_direct["institution"] == "Sichuan University"
            assert discover_direct["department"] == "Chemistry"
            assert discover_direct["doi"] == "10.1021/test"
            assert discover_direct["coauthor"] == "Co Author"
            assert discover_direct["homepage"] == "https://example.test/dingguo"
            assert "<script>window.__xss2=1</script>" in discover_direct["profile_text"]
            assert page.evaluate("Boolean(window.__xss2)") is False
            discover_count = len(posts("author_discover"))
            create_count = len(posts("create"))
            page.click("#xp-submit")
            page.wait_for_function(
                "document.querySelector('#xp-notice')?.textContent.includes('已查找候选作者')")
            assert page.locator("#xp-authorFlow .xp-author-candidate").count() > 0
            assert len(posts("author_discover")) == discover_count + 1
            assert len(posts("create")) == create_count
            assert page.locator("#xp-submit").inner_text().strip() == "查找候选作者"
            page.click('[data-action="authorCandidateSelect"][data-value="primary:0"]')
            wait_selected("primary")
            assert page.locator("#xp-submit").inner_text().strip() == "确认并开始作者检索 →"

            # Second author is discovered/selected independently.
            page.click('[data-action="authorAddSecond"]')
            fill_slot("secondary", {
                "query": "Second Author", "institution": "Other University",
                "department": "Physics",
            })
            page.click('[data-action="authorDiscover"][data-value="secondary"]')
            page.wait_for_selector('#xp-authorFlow [data-candidate-slot="secondary"]')
            page.click('[data-action="authorCandidateSelect"][data-value="secondary:0"]')
            wait_selected("secondary")
            assert page.locator('[data-author-slot="primary"] .xp-author-selected').count() == 1
            assert page.locator('[data-author-slot="secondary"] .xp-author-selected').count() == 1

            # Editable constraints: role, years, type, limit, per-paper institution,
            # topic-gated local embedding, CAS and JCR quartiles.
            page.select_option('[data-author-constraint="role"]', "corresponding")
            page.fill('[data-author-constraint="author_institution"]', "Per Paper University")
            assert page.locator('[data-author-constraint="local_embedding"]').is_disabled()
            page.fill('[data-author-constraint="topic"]', "MOF adsorption")
            assert page.locator('[data-author-constraint="local_embedding"]').is_enabled()
            page.check('[data-author-constraint="local_embedding"]')
            page.select_option('[data-author-constraint="embedding_model"]', "all-MiniLM-L6-v2")
            page.check('[data-author-cas][value="1"]')
            page.check('[data-author-cas][value="2"]')
            page.check('[data-author-jcr][value="Q1"]')
            page.check('[data-author-jcr][value="Q2"]')
            page.fill("#xp-start", "2021")
            page.fill("#xp-end", "2024")
            page.select_option("#xp-type", "review")
            page.select_option("#xp-limitMode", "200")
            page.click("#xp-submit")
            page.wait_for_function("document.querySelectorAll('.xp-item').length === 1")
            created = posts("create")[-1]
            assert created["mode"] == "sentence" and created["sources"] == ["openalex"]
            assert created["agent"] is False
            assert created["query"] == "Dingguo Xu"
            assert created["author_id"] == "A100"
            assert created["author_ids"] == ["A100", "A101"]
            assert created["author_name"] == "Dingguo Xu"
            assert created["author_role"] == "corresponding"
            assert created["author_institution"] == "Per Paper University"
            assert created["coauthor_ids"] == ["A200", "A201"]
            assert "A100" not in created["coauthor_ids"]
            assert "A200" not in created["author_ids"]
            assert created["coauthor_name"] == "Second Author"
            assert created["author_topic"] == "MOF adsorption"
            assert created["local_embedding"] is True
            assert created["embedding_model"] == "all-MiniLM-L6-v2"
            assert created["author_cas"] == [1, 2]
            assert created["author_jcr"] == ["Q1", "Q2"]
            assert created["year_from"] == 2021 and created["year_to"] == 2024
            assert created["type"] == "review" and created["limit"] == 200
            # Detail summary displays restored author conditions.
            criteria_text = page.locator("#xp-criteria").text_content()
            assert "逐篇署名机构 Per Paper University" in criteria_text
            assert "共同作者 Second Author" in criteria_text
            assert "组合主题 MOF adsorption" in criteria_text
            assert "本地向量" in criteria_text
            assert "中科院 1/2 区" in criteria_text
            assert "JCR Q1/Q2" in criteria_text
            # Refine restores author selection and all combined constraints.
            page.locator("#xp-criteria summary").click()
            page.click('[data-action="refine"]')
            page.wait_for_selector('#xp-authorFlow [data-author-field="query"][data-slot="primary"]')
            assert page.locator('[data-author-field="query"][data-slot="primary"]').input_value() == "Dingguo Xu"
            assert page.locator('[data-author-slot="primary"] .xp-author-selected').count() == 1
            assert page.locator('[data-author-slot="secondary"] .xp-author-selected').count() == 1
            assert page.locator('[data-author-constraint="role"]').input_value() == "corresponding"
            assert page.locator('[data-author-constraint="author_institution"]').input_value() == "Per Paper University"
            assert page.locator('[data-author-constraint="topic"]').input_value() == "MOF adsorption"
            assert page.locator('[data-author-constraint="local_embedding"]').is_checked()
            assert page.locator('[data-author-constraint="embedding_model"]').input_value() == "all-MiniLM-L6-v2"
            assert page.locator('[data-author-cas][value="1"]').is_checked()
            assert page.locator('[data-author-cas][value="2"]').is_checked()
            assert page.locator('[data-author-jcr][value="Q1"]').is_checked()
            assert page.locator('[data-author-jcr][value="Q2"]').is_checked()
            assert page.locator("#xp-start").input_value() == "2021"
            assert page.locator("#xp-end").input_value() == "2024"
            assert page.locator("#xp-type").input_value() == "review"
            assert page.locator("#xp-limitMode").input_value() == "200"
            click_new()

            # Pending main-input author_intent: after text change, mode switch or
            # new scenario it must never submit the old paid topic search or
            # overwrite the new query/state.
            create_before = len(posts("create"))
            arm_fetch("author_intent", "SlowStale topic")
            page.fill("#xp-query", "SlowStale topic")
            page.click("#xp-submit")
            wait_held("author_intent", "SlowStale topic")
            page.fill("#xp-query", "New query after stale")
            release_fetch("author_intent", "SlowStale topic")
            page.wait_for_timeout(250)
            assert len(posts("create")) == create_before
            assert page.locator("#xp-query").input_value() == "New query after stale"
            assert page.locator("#xp-authorFlow").inner_text().strip() == ""
            click_new()

            arm_fetch("author_intent", "SlowStale 徐定国")
            page.fill("#xp-query", "SlowStale 徐定国")
            page.click("#xp-submit")
            wait_held("author_intent", "SlowStale 徐定国")
            page.fill("#xp-query", "New topic remains")
            release_fetch("author_intent", "SlowStale 徐定国")
            page.wait_for_timeout(250)
            assert len(posts("create")) == create_before
            assert page.locator("#xp-query").input_value() == "New topic remains"
            assert page.locator("#xp-authorFlow").inner_text().strip() == ""
            click_new()

            arm_fetch("author_intent", "SlowStale mode")
            page.fill("#xp-query", "SlowStale mode")
            page.click("#xp-submit")
            wait_held("author_intent", "SlowStale mode")
            page.click('#xp-modes [data-value="keyword"]')
            page.wait_for_function(
                "document.querySelector('#xp-modes [data-value=\"keyword\"]')?.getAttribute('aria-pressed') === 'true'")
            release_fetch("author_intent", "SlowStale mode")
            page.wait_for_timeout(250)
            assert len(posts("create")) == create_before
            assert page.locator("#xp-authorFlow").inner_text().strip() == ""
            page.click('#xp-modes [data-value="sentence"]')
            wait_home()
            click_new()

            arm_fetch("author_intent", "SlowStale new")
            page.fill("#xp-query", "SlowStale new")
            page.click("#xp-submit")
            wait_held("author_intent", "SlowStale new")
            page.click("#xp-new")
            page.wait_for_function("document.querySelector('#xp-query')?.value === ''")
            release_fetch("author_intent", "SlowStale new")
            page.wait_for_timeout(250)
            assert len(posts("create")) == create_before
            assert page.locator("#xp-query").input_value() == ""
            assert page.locator("#xp-authorFlow").inner_text().strip() == ""
            click_new()

            # Author flow hides invalid agent/ordinary-topic controls and cost
            # hint, avoids internal protocol wording, and scrolls the identity /
            # loading area into view when a query starts.
            page.click('[data-action="authorMode"]')
            page.wait_for_selector("#xp-authorFlowPanel")
            assert page.locator("#xp-agentWrap").is_hidden()
            assert page.locator("#xp-sentence").is_hidden()
            assert page.locator("#xp-screenOptions").is_hidden()
            assert not page.is_checked("#xp-agent")
            author_text = page.locator("#xp-authorFlowPanel").inner_text()
            for term in ("local_embedding", "embedding_model", "force_topic", "独立 ID 组", "合并作者 ID"):
                assert term not in author_text
            assert "系统不会自动抓取主页内容" in author_text
            assert "代表性论文 DOI" in author_text
            arm_fetch("author_discover", "SlowDiscover Author")
            page.fill('[data-author-field="query"][data-slot="primary"]', "SlowDiscover Author")
            page.click('[data-action="authorDiscover"][data-value="primary"]')
            page.wait_for_function("document.querySelector('#xp-authorFlow .xp-adaptive-loading')")
            assert page.locator("#xp-authorFlowPanel").evaluate(
                "el => { const r = el.getBoundingClientRect(); return r.top >= -2 && r.top < window.innerHeight; }")
            release_fetch("author_discover", "SlowDiscover Author")
            page.wait_for_selector('#xp-authorFlow [data-candidate-slot="primary"]')
            click_new()

            # Same-name candidate cap/expand/collapse, compact summary,
            # collapsed details/history, selected summary and switching, and
            # create using the selected author name rather than stale main input.
            page.fill("#xp-query", "Old main query should not be used")
            page.click('[data-action="authorMode"]')
            page.wait_for_selector('#xp-authorFlow [data-author-field="query"][data-slot="primary"]')
            page.fill('[data-author-field="query"][data-slot="primary"]', "Many Authors")
            page.click('[data-action="authorDiscover"][data-value="primary"]')
            page.wait_for_selector('#xp-authorFlow [data-candidate-slot="primary"]')
            cards = page.locator('#xp-authorFlow .xp-author-candidate')
            assert cards.count() == 5
            first_text = cards.first.inner_text()
            assert "Same Name 0" in first_text
            assert "History University 0" in first_text
            assert "Department 0" in first_text
            assert "身份线索 0" in first_text
            assert "Representative Paper 0" in first_text
            assert "Other Paper 0" not in first_text
            assert "Coauthor 0" not in first_text
            assert "History University 99" not in first_text
            assert page.locator('#xp-authorFlow .xp-author-candidate details').first.evaluate("el => el.open") is False
            assert "找到 50 份候选档案" in page.locator('#xp-authorFlow').inner_text()
            more = page.locator('#xp-authorFlow [data-action="authorToggleMore"]')
            assert "展开更多候选（共 50 份）" in more.inner_text()
            more.click()
            assert page.locator('#xp-authorFlow .xp-author-candidate').count() == 50
            assert "收起候选" in page.locator('#xp-authorFlow [data-action="authorToggleMore"]').inner_text()
            first_details = page.locator('#xp-authorFlow .xp-author-candidate details').first
            first_details.locator("summary").click()
            assert first_details.evaluate("el => el.open")
            details_text = first_details.inner_text()
            assert "历史机构（共 100 条）" in details_text
            assert "Other Paper 0" in details_text
            assert "Coauthor 0" in details_text
            page.click('#xp-authorFlow [data-action="authorToggleMore"]')
            assert page.locator('#xp-authorFlow .xp-author-candidate').count() == 5
            page.click('#xp-authorFlow [data-action="authorCandidateSelect"][data-value="primary:0"]')
            page.wait_for_selector('#xp-authorFlow [data-author-slot="primary"] .xp-author-selected')
            selected_text = page.locator('#xp-authorFlow [data-author-slot="primary"] .xp-author-selected').inner_text()
            assert "已选作者：Same Name 0" in selected_text and "已确认" in selected_text
            page.click('#xp-authorFlow [data-action="authorCandidateSelect"][data-value="primary:1"]')
            page.wait_for_function(
                "document.querySelector('#xp-authorFlow [data-author-slot=\"primary\"] .xp-author-selected')?.innerText.includes('Same Name 1')")
            page.click('#xp-authorFlow [data-action="authorCandidateClear"][data-value="primary"]')
            assert page.locator('#xp-authorFlow [data-author-slot="primary"] .xp-author-selected').count() == 0
            page.click('#xp-authorFlow [data-action="authorCandidateSelect"][data-value="primary:1"]')
            page.wait_for_selector('#xp-authorFlow [data-author-slot="primary"] .xp-author-selected')
            assert page.locator("#xp-query").input_value() == "Old main query should not be used"
            create_before = len(posts("create"))
            page.click("#xp-submit")
            page.wait_for_function("document.querySelectorAll('.xp-item').length === 1")
            created_many = posts("create")[-1]
            assert len(posts("create")) == create_before + 1
            assert created_many["query"] == "Same Name 1"
            assert created_many["author_name"] == "Same Name 1"
            assert created_many["author_id"] == "A5001"
            click_new()

            # Adding a second coauthor without selecting a candidate must not
            # silently submit a single-person query.
            page.click('[data-action="authorMode"]')
            page.fill('[data-author-field="query"][data-slot="primary"]', "Dingguo Xu")
            page.click('[data-action="authorDiscover"][data-value="primary"]')
            page.wait_for_selector('#xp-authorFlow [data-candidate-slot="primary"]')
            page.click('#xp-authorFlow [data-action="authorCandidateSelect"][data-value="primary:0"]')
            page.wait_for_selector('#xp-authorFlow [data-author-slot="primary"] .xp-author-selected')
            page.click('[data-action="authorAddSecond"]')
            page.wait_for_selector('#xp-authorFlow [data-author-field="query"][data-slot="secondary"]')
            assert "未选择前不会按单作者提交" in page.locator('#xp-authorFlow').inner_text()
            create_before = len(posts("create"))
            page.click("#xp-submit")
            page.wait_for_function(
                "document.querySelector('#xp-notice')?.textContent.includes('请填写第二位作者')")
            assert len(posts("create")) == create_before
            page.fill('[data-author-field="query"][data-slot="secondary"]', "Second Author")
            assert page.locator("#xp-submit").inner_text().strip() == "查找第二位候选作者"
            discover_before = len(posts("author_discover"))
            page.click("#xp-submit")
            page.wait_for_function(
                "document.querySelector('#xp-notice')?.textContent.includes('已查找第二位作者候选')")
            assert len(posts("create")) == create_before
            assert len(posts("author_discover")) == discover_before + 1
            page.wait_for_selector('#xp-authorFlow [data-candidate-slot="secondary"]')
            assert "未选择前不会按单作者提交" in page.locator('#xp-authorFlow').inner_text()
            page.click('#xp-authorFlow [data-action="authorCandidateSelect"][data-value="secondary:0"]')
            page.wait_for_selector('#xp-authorFlow [data-author-slot="secondary"] .xp-author-selected')
            assert page.locator("#xp-submit").inner_text().strip() == "确认并开始作者检索 →"
            page.click("#xp-submit")
            page.wait_for_function("document.querySelectorAll('.xp-item').length === 1")
            paired = posts("create")[-1]
            assert paired["author_id"] == "A100"
            assert paired["coauthor_ids"] == ["A200", "A201"]
            click_new()

            # Mode switch clears author-flow state.
            page.click('[data-action="authorMode"]')
            page.wait_for_selector("#xp-authorFlow")
            page.click('#xp-modes [data-value="keyword"]')
            assert page.locator("#xp-authorFlow").inner_text().strip() == ""
            page.click('#xp-modes [data-value="sentence"]')
            wait_home()
            assert page.locator("#xp-authorFlow").inner_text().strip() == ""

            # My scholars: explicit save, independent watch toggle, quick reuse,
            # remove without automatic watch changes or library writes.
            page.click('[data-action="authorMode"]')
            page.fill('[data-author-field="query"][data-slot="primary"]', "Dingguo Xu")
            page.click('[data-action="authorDiscover"][data-value="primary"]')
            page.wait_for_selector('#xp-authorFlow [data-candidate-slot="primary"]')
            watch_before = len(posts("scholar_watch"))
            page.click('#xp-authorFlow [data-action="scholarSave"][data-value="primary:0"]')
            page.wait_for_function("document.querySelectorAll('#xp-scholars [data-scholar-id=\"A100\"]').length === 1")
            saved = posts("scholar_save")[-1]
            assert saved["author"]["id"] == "A100"
            assert "watching" not in saved["author"]
            assert len(posts("scholar_watch")) == watch_before
            assert "未开启追踪" in page.locator('#xp-scholars [data-scholar-id="A100"]').inner_text()
            # Toggle watch independently on and off.
            page.click('#xp-scholars [data-scholar-id="A100"] [data-action="scholarWatch"]')
            page.wait_for_function(
                "document.querySelector('#xp-scholars [data-scholar-id=\"A100\"]')?.innerText.includes('新刊追踪中')")
            assert posts("scholar_watch")[-1] == {"action": "scholar_watch", "author_id": "A100", "enabled": True}
            page.click('#xp-scholars [data-scholar-id="A100"] [data-action="scholarWatch"]')
            page.wait_for_function(
                "document.querySelector('#xp-scholars [data-scholar-id=\"A100\"]')?.innerText.includes('未开启追踪')")
            assert posts("scholar_watch")[-1]["enabled"] is False
            # Quick reuse loads saved profile into author flow without library write.
            page.click('#xp-scholars [data-scholar-id="A100"] [data-action="scholarUse"]')
            page.wait_for_selector('#xp-authorFlow [data-author-slot="primary"] .xp-author-selected')
            assert "已选作者：Dingguo Xu" in page.locator('[data-author-slot="primary"] .xp-author-selected').inner_text()
            create_count = len(posts("create"))
            page.click("#xp-submit")
            page.wait_for_function("document.querySelectorAll('.xp-item').length === 1")
            reused = posts("create")[-1]
            assert len(posts("create")) == create_count + 1
            assert reused["author_id"] == "A100"
            assert reused["author_ids"] == ["A100", "A101"]
            assert "author_topic" not in reused
            assert "local_embedding" not in reused and "embedding_model" not in reused
            click_new()
            # Remove saved scholar; watching count unchanged and UI updates.
            watch_before = len(posts("scholar_watch"))
            page.click('#xp-scholars [data-scholar-id="A100"] [data-action="scholarRemove"]')
            page.wait_for_function("document.querySelectorAll('#xp-scholars [data-scholar-id=\"A100\"]').length === 0")
            assert posts("scholar_remove")[-1] == {"action": "scholar_remove", "author_id": "A100"}
            assert len(posts("scholar_watch")) == watch_before
            assert page.locator('#xp-scholars [data-scholar-id="A700"]').count() == 1

            # Old direct-author entry remains available inside the collapsed
            # manual lookup section, and mobile layout has no overflow.
            page.locator("#xp-manualAuthor summary").click()
            assert page.locator("#xp-manualAuthor").evaluate("el => el.open")
            page.fill("#xp-authorSearch", "Old Author")
            page.click('[data-action="authorLookup"]')
            page.wait_for_selector('#xp-adaptivePanels .xp-author-card')
            assert "Old Author" in page.locator("#xp-adaptivePanels").inner_text()
            assert posts("author_lookup")[-1]["query"] == "Old Author"
            page.click('[data-action="authorMode"]')
            page.fill('[data-author-field="query"][data-slot="primary"]', "徐定国")
            page.click('[data-action="authorDiscover"][data-value="primary"]')
            page.wait_for_selector('#xp-authorFlow .xp-author-candidate')
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 850})
                assert page.locator("#xp-authorFlow").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
                assert page.locator("#xp-search").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            assert page.locator("#xp-authorFlow img").count() == 0
            assert page.evaluate("Boolean(window.__xss)") is False
            assert errors == [], errors
        finally:
            page.close()
    print("author_browser: PASS")


if __name__ == "__main__":
    main()
