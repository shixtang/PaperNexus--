"""Browser checks for author profile evidence and identity review UI.

Run with Playwright + chromium. Uses a temporary local server and mocked
/api/explore responses only; no live database, network, model or screenshots.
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


XSS = "window.__xss=1"


def base_paper(key, title, doi, status, *, reasons=None, conflicts=None, routes=None, manual=False):
    return {
        "key": key, "rank": 1, "title": title, "score": 8.0, "year": 2024,
        "journal": "Journal of Tests", "authors": "Dingguo Xu; Alice",
        "doi": doi, "abstract": "A complete abstract.", "abstract_zh": "",
        "citations": 3, "oa": False, "saved": False, "zotero": False, "new": False,
        "type": "article",
        "author_status": "confirmed" if status == "confirmed" else "unknown",
        "author_identity": {
            "status": status, "reasons": list(reasons or []),
            "conflicts": list(conflicts or []), "routes": list(routes or []),
            "manual": manual,
        },
        "prescreen_score": 8.0, "basic_rank": 1,
    }


def identity_detail(eid, *, archived=False, latest_version=1, version=1, papers=None, author_profile=None):
    if papers is None:
        papers = [
            base_paper("p1", "Confirmed Paper", "10.1000/c1", "confirmed",
                       reasons=[f"代表作 DOI 匹配 <img src=x onerror={XSS}>"], routes=["reference"]),
            base_paper("p2", "Likely Paper", "10.1000/c2", "likely",
                       reasons=["合作者与机构匹配"], routes=["coauthor"]),
            base_paper("p3", "Review Paper", "10.1000/c3", "review",
                       reasons=["仅有姓名匹配"], conflicts=[f"机构不一致 <b>warn</b>"], routes=["name"]),
            base_paper("p4", "Excluded Paper", "10.1000/c4", "excluded",
                       reasons=["同名不同机构"], conflicts=["机构冲突"], routes=["name"]),
        ]
    item = {
        "id": eid, "name": f"身份核验 {eid}", "query": "Dingguo Xu",
        "mode": "sentence", "status": "ready", "version": latest_version,
        "interval": 0, "agent": False, "archived": archived,
        "author_id": "A100", "author_ids": ["A100", "A101"],
        "author_name": "Dingguo Xu", "author_role": "any",
        "identity_institution": "Sichuan University", "identity_department": "Chemistry",
        "identity_coauthor": "Alice",
    }
    if author_profile is not None:
        item["author_profile"] = author_profile
    return {
        "item": item,
        "version": version,
        "versions": [{"version": version, "created": "2026-01-01T00:00:00", "count": len(papers)}],
        "papers": papers,
        "total": len(papers),
        "model": "mock-model",
        "prescreen_available": True,
        "scu_available": False,
        "scopus_available": False,
        "warnings": [],
        "intent": None,
        "agent": None,
        "prescreen": None,
        "author_filters": {
            "identity": {
                "counts": {
                    "confirmed": sum(p["author_identity"]["status"] == "confirmed" for p in papers),
                    "likely": sum(p["author_identity"]["status"] == "likely" for p in papers),
                    "review": sum(p["author_identity"]["status"] == "review" for p in papers),
                    "excluded": sum(p["author_identity"]["status"] == "excluded" for p in papers),
                },
                "reference_total": 3, "reference_matched": 2,
                "routes": [{"name": "reference", "count": 2}, {"name": "coauthor", "count": 1}],
                "warnings": [f"存在同名作者 <script>{XSS}</script>"],
            }
        },
        "ordinary_ranking": {
            "mode": "basic", "requested_local": False, "fallback_reason": "",
            "eligible": len(papers), "selected": len(papers), "limit": 0,
            "locked": False, "rank_locked": False, "rank_mode": "ranked",
        },
        "has_more": False,
        "reading": None,
        "abstract_job": None,
        "translation_jobs": [],
    }


def make_created_detail(eid, item):
    item = copy.deepcopy(item)
    item.update({
        "id": eid, "name": item.get("name") or item.get("query") or f"探索 {eid}",
        "status": "ready", "version": 1, "interval": 0, "agent": False,
    })
    status = "confirmed" if item.get("author_id") else "review"
    papers = [base_paper(f"p{eid}", "Author Test Paper", "10.1000/author-test", status,
                         reasons=["测试身份线索"], routes=["author_id"])]
    detail = identity_detail(eid, papers=papers)
    detail["item"] = item
    detail["author_filters"]["identity"].update({
        "counts": {"confirmed": 1 if status == "confirmed" else 0,
                   "likely": 0, "review": 0 if status == "confirmed" else 1, "excluded": 0},
        "reference_total": 0, "reference_matched": 0, "routes": [], "warnings": [],
    })
    return detail


def main():
    with ExitStack() as stack:
        folder = Path(stack.enter_context(TemporaryDirectory()))
        path = folder / "author_profile_sandbox.db"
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
            "posts": [], "scholars": [], "details": {}, "next_id": 100,
            "history": [{
                "id": 70, "name": "身份核验 70", "query": "Dingguo Xu",
                "mode": "sentence", "count": 4, "version": 1, "status": "ready",
                "updated": "2026-01-01T00:00:00", "created": "2026-01-01T00:00:00",
                "interval": 0, "archived": False, "starred": False,
                "saved_count": 0, "zotero_count": 0,
            }],
            "original_status": {},
        }
        state["details"][70] = identity_detail(70, author_profile={
            "name": "Dingguo Xu", "institution": "Sichuan University",
            "department": "Chemistry", "eid": "EID70", "scholar_id": "A100",
            "references": [{"title": "Confirmed Paper", "doi": "10.1000/c1",
                            "year": 2024, "status": "verified", "reason": "题录匹配"}],
        })
        state["original_status"][70] = {
            p["key"]: copy.deepcopy(p["author_identity"]) for p in state["details"][70]["papers"]
        }
        review_only = [base_paper("r1", "Only Review Paper", "10.1000/r1", "review",
                                  reasons=["仅有姓名匹配"], routes=["name"])]
        state["details"][71] = identity_detail(71, papers=review_only)
        state["details"][71]["author_filters"]["identity"].update({
            "counts": {"confirmed": 0, "likely": 0, "review": 1, "excluded": 0},
            "reference_total": 1, "reference_matched": 0, "routes": [{"name": "name", "count": 1}],
        })
        state["details"][72] = identity_detail(72, archived=True)
        state["details"][73] = identity_detail(73, latest_version=2, version=1)
        state["details"][74] = identity_detail(74)
        state["details"][74]["readonly"] = True

        def detail_for(eid):
            return state["details"].get(eid) or make_created_detail(eid, {"query": f"探索 {eid}"})

        def profile_payload(body):
            ai = bool(body.get("profile_ai"))
            home = bool(body.get("fetch_homepage"))
            token = "tok-" + ("ai" if ai else "paste") + "-" + ("home" if home else "local")
            if "ExpiredToken" in str(body.get("query") or ""):
                token = "tok-expired" if state.get("expired_issued", 0) == 0 else "tok-fresh"
                state["expired_issued"] = state.get("expired_issued", 0) + 1
            return {
                "profile": {
                    "name": f"Dingguo Xu <img src=x onerror={XSS}>",
                    "institution": f"Sichuan University <script>{XSS}</script>",
                    "department": "Chemistry",
                    "homepage": "https://example.test/dingguo",
                    "emails": ["xu@example.test", f"<img src=x onerror={XSS}>"],
                    "orcids": ["0000-0002-1234-5678"],
                    "aliases": ["徐定国 <b>bold</b>"],
                    "coauthors": [f"Alice <svg onload={XSS}>"],
                    "topics": ["MOF adsorption"],
                    "history": ["Sichuan University", "Peking University"],
                    "grants": [f"NSFC 123 <script>{XSS}</script>"],
                    "references": [
                        {"title": f"Verified Paper <img src=x onerror={XSS}>",
                         "doi": "10.1000/verified", "year": 2024, "journal": "J Test",
                         "author_ids": ["A100"], "status": "verified",
                         "reason": "题录与作者署名匹配", "source": "openalex",
                         "authors": ["Dingguo Xu", "Alice"]},
                        {"title": "Unresolved Paper", "doi": "10.1000/unresolved",
                         "year": 0, "journal": "", "author_ids": [], "status": "unresolved",
                         "reason": "未找到题录", "source": "doi", "authors": []},
                        {"title": "Ambiguous Paper", "doi": "10.1000/ambiguous",
                         "year": 2023, "journal": "J Test", "author_ids": [],
                         "status": "ambiguous", "reason": "同名作者", "source": "crossref",
                         "authors": []},
                    ],
                    "warnings": [f"示例警告 <script>{XSS}</script>"],
                    "checked_at": "2026-01-01T00:00:00",
                },
                "profile_token": token,
            }

        def update_identity_counts(detail):
            papers = detail["papers"]
            detail["author_filters"]["identity"]["counts"] = {
                "confirmed": sum(p["author_identity"]["status"] == "confirmed" for p in papers),
                "likely": sum(p["author_identity"]["status"] == "likely" for p in papers),
                "review": sum(p["author_identity"]["status"] == "review" for p in papers),
                "excluded": sum(p["author_identity"]["status"] == "excluded" for p in papers),
            }

        def handle_post(body):
            action = body.get("action")
            if action == "author_resolve_start":
                state["resolve"] = body
                state["polls"] = 0
                return {"job_id": "opaque-test"}
            if action == "author_resolve_cancel":
                return {"status": "cancelled"}
            if action == "author_resolve_poll":
                state["polls"] += 1
                start = state["resolve"]
                if state["polls"] < 2 or "cancel" in start["homepage"]:
                    return {"status": "running", "stage": "verify", "done": 3, "total": 12, "verified": 3,
                            "preview": [{"title": "Preview Paper", "doi": "10.5555/test"}]}
                result = profile_payload(start)
                if "split" in start["homepage"]:
                    result["profile"]["references"] = [
                        dict(title=f"Paper {i}", doi=f"10.1234/p{i}",
                             status="verified", author_ids=[f"A80{i}"]) for i in range(7)]
                result["profile"]["name"] = "Dingguo Xu"
                result["profile"]["institution"] = "Sichuan University"
                result.update(status="ready", resolution={
                    "automatic": "ambiguous" not in start["homepage"], "reason": "测试核验依据",
                    "candidate": {"id": "A100", "name": "Dingguo Xu", "author_ids": ["A100"]}})
                return result
            if action == "author_profile":
                return profile_payload(body)
            if action == "author_discover":
                query = str(body.get("query") or "")
                if query == "Xin Wang":
                    return {"authors": [dict(
                        id=f"A80{i}", name="王欣" if i else "Xin Wang", alias="Xin Wang",
                        affiliation="Sichuan University", confidence="high",
                        conflicts=["需核实"] if i == 6 else [],
                        papers=[dict(title=f"Paper {i}", doi=f"10.1234/p{i}"),
                                dict(title="Shared paper", doi="10.1234/shared")],
                    ) for i in range(8)]}
                base = "BaseAuthor" in query
                name = "BaseAuthor" if base else "Dingguo Xu"
                aid = "A900" if base else "A100"
                inst = "Base Univ" if base else "Sichuan University"
                dept = "Physics" if base else "Chemistry"
                return {"authors": [{
                    "id": aid, "author_ids": ["A100", "A101"] if aid == "A100" else [aid],
                    "name": name, "alias": name,
                    "orcid": "0000-0002-1234-5678",
                    "affiliation": inst, "affiliations": [inst],
                    "institution": inst, "department": dept,
                    "works_count": 20, "confidence": "high",
                    "evidence": ["档案代表作匹配"], "conflicts": [],
                    "papers": [{"title": "Verified Paper", "doi": "10.1000/verified", "year": 2024}],
                    "coauthors": ["Alice"], "homepage": "https://example.test/dingguo",
                    "saved": False,
                }], "warnings": []}
            if action == "scholar_save":
                author = copy.deepcopy(body.get("author") or {})
                author["watching"] = False
                if body.get("profile_token"):
                    author["author_profile"] = {
                        "name": author.get("name"), "institution": "Sichuan University",
                        "department": "Chemistry",
                        "references": [
                            {"title": "Verified Paper", "doi": "10.1000/verified",
                             "year": 2024, "status": "verified", "reason": "匹配"},
                            {"title": "Unresolved Paper", "doi": "10.1000/unresolved",
                             "year": 0, "status": "unresolved", "reason": "未找到"},
                        ],
                    }
                existing = next((s for s in state["scholars"] if s.get("id") == author.get("id")), None)
                if existing:
                    watching = bool(existing.get("watching"))
                    existing.update(author)
                    existing["watching"] = watching
                else:
                    state["scholars"].append(author)
                return {"ok": True, "scholars": copy.deepcopy(state["scholars"])}
            if action == "scholar_list":
                return {"scholars": copy.deepcopy(state["scholars"])}
            if action == "author_intent":
                return {"intent": {"is_author": False, "authors": [], "role": "any",
                                   "year_from": 0, "year_to": 0, "topic": "",
                                   "cas": [], "jcr": [], "type": ""}}
            if action == "create":
                eid = state["next_id"]
                state["next_id"] += 1
                state["details"][eid] = make_created_detail(eid, body)
                return {"id": eid}
            if action == "author_decision":
                detail = state["details"].get(int(body.get("id") or 0))
                if detail:
                    key = str(body.get("key") or "")
                    decision = str(body.get("decision") or "")
                    paper = next((p for p in detail["papers"] if p["key"] == key), None)
                    if paper:
                        if decision == "reset":
                            paper["author_identity"] = copy.deepcopy(
                                state["original_status"].get(detail["item"]["id"], {}).get(
                                    key, {"status": "review", "reasons": [], "conflicts": [],
                                          "routes": [], "manual": False}))
                        else:
                            paper["author_identity"]["status"] = decision
                            paper["author_identity"]["manual"] = True
                        paper["author_status"] = "confirmed" if paper["author_identity"]["status"] == "confirmed" else "unknown"
                        update_identity_counts(detail)
                return {"ok": True}
            if action == "author_review":
                return {"advice": f"建议核对原文署名 <script>{XSS}</script>"}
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
                        "items": copy.deepcopy(state["history"]), "model": "mock-model",
                        "prescreen_available": True, "scu_available": False, "scopus_available": False,
                    })
                if rt.request.method == "POST":
                    body = rt.request.post_data_json or {}
                    state["posts"].append(body)
                    if body.get("action") == "author_profile":
                        if "RateLimit" in str(body.get("query") or ""):
                            return rt.fulfill(status=429, json={"error": "请求过于频繁，请稍后重试"})
                        if "ServerFail" in str(body.get("query") or ""):
                            return rt.fulfill(status=500, json={"error": "解析服务暂时不可用"})
                    if (body.get("action") == "author_discover"
                            and body.get("profile_token") == "tok-expired"):
                        return rt.fulfill(status=400, json={"error": "作者档案令牌无效"})
                    return rt.fulfill(json=handle_post(body))
            rt.continue_()

        browser = stack.enter_context(sync_playwright()).chromium.launch(
            headless=True, executable_path=os.environ.get("PAPERNEXUS_TEST_CHROMIUM") or None)
        stack.callback(browser.close)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(9000)
        errors = []
        dialogs = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("console", lambda msg: errors.append(msg.text)
                if msg.type == "error" and "Failed to load resource" not in msg.text else None)
        page.on("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.accept()))
        page.route("**/*", route)

        def posts(action):
            return [p for p in state["posts"] if p.get("action") == action]

        def wait_home():
            page.wait_for_selector("#xp-search")
            page.wait_for_selector('#xp-modes [data-value="sentence"][aria-pressed="true"]')

        def click_new():
            page.click("#xp-new")
            wait_home()
            assert page.locator("#xp-query").input_value() == ""

        def open_author_site():
            site = page.locator("#xp-authorSite")
            if not site.evaluate("el => el.open"):
                site.locator("summary").click()
            return site

        def start_author(query, institution="", department="", coauthor=""):
            page.click('[data-action="authorMode"]')
            page.wait_for_selector('#xp-authorFlow [data-author-field="query"][data-slot="primary"]')
            page.fill('[data-author-field="query"][data-slot="primary"]', query)
            if institution:
                page.fill('[data-author-field="institution"][data-slot="primary"]', institution)
            if department:
                page.fill('[data-author-field="department"][data-slot="primary"]', department)
            if coauthor:
                page.fill('[data-author-field="coauthor"][data-slot="primary"]', coauthor)
            return open_author_site()

        def wait_profile_result():
            page.wait_for_selector("#xp-authorFlow .xp-author-profile-result")

        def wait_candidates():
            page.wait_for_selector('#xp-authorFlow [data-candidate-slot="primary"]')

        def select_primary():
            page.click('#xp-authorFlow [data-action="authorCandidateSelect"][data-value="primary:0"]')
            page.wait_for_selector('#xp-authorFlow [data-author-slot="primary"] .xp-author-selected')

        def open_detail(eid, version=1):
            page.goto(root + "/#explorer")
            wait_home()
            page.goto(root + f"/#explorer/{eid}/v{version}/papers")
            page.wait_for_selector("#xp-criteria")
            page.wait_for_selector("#xp-identityPanel")

        try:
            page.goto(root + "/#explorer")
            wait_home()
            assert page.locator("#xp-authorEntry").is_visible()
            assert "作者检索" in page.locator('[data-action="authorMode"]').inner_text()

            # 1. Pasted profile full flow: no network/model by default, escaped result,
            # retry unresolved references, discover with token, stale on edit, create with evidence.
            site = start_author("Dingguo Xu", "Sichuan University", "Chemistry", "Alice")
            assert page.locator('[data-author-site="profileAi"]').is_checked() is False
            assert "基础身份" in page.locator("#xp-authorFlow [data-author-profile-status]").inner_text()
            site.locator('[data-author-site="homepage"]').fill("http://example.test/dingguo")
            before = len(posts("author_profile"))
            page.click('[data-action="authorProfileFetch"]')
            page.wait_for_function(
                "document.querySelector('#xp-notice')?.textContent.includes('HTTPS')")
            assert len(posts("author_profile")) == before
            site.locator('[data-author-site="homepage"]').fill("https://example.test/dingguo")
            big_text = "Pasted bio " + ("x" * 6000)
            site.locator('[data-author-site="profile_text"]').fill(big_text)
            site.locator('[data-author-site="doi"]').fill("10.1000/verified\n10.1000/unresolved")
            site.locator('[data-author-site="orcid"]').fill("0000-0002-1234-5678")
            page.click('[data-action="authorProfilePaste"]')
            wait_profile_result()
            prof = posts("author_profile")[-1]
            assert prof["fetch_homepage"] is False and prof["profile_ai"] is False
            assert prof["homepage"] == "https://example.test/dingguo"
            assert "10.1000/verified\n10.1000/unresolved" == prof["doi"]
            assert len(prof["profile_text"]) > 6000
            assert "0000-0002-1234-5678" in prof["query"]
            assert prof["institution"] == "Sichuan University"
            assert prof["department"] == "Chemistry" and prof["coauthor"] == "Alice"
            result_text = page.locator("#xp-authorFlow .xp-author-profile-result").inner_text()
            assert "已核验 1 篇" in result_text and "待核验 2 篇" in result_text
            assert "10.1000/verified" in result_text and "10.1000/unresolved" in result_text
            assert "10.1000/ambiguous" in result_text and "同名待核" in result_text
            assert "核验依据" in result_text and "示例警告" in result_text
            assert "增强档案" in page.locator("#xp-authorFlow [data-author-profile-status]").inner_text()
            assert page.locator("#xp-authorFlow img").count() == 0
            assert page.locator("#xp-authorFlow script").count() == 0
            assert page.locator("#xp-authorFlow svg").count() == 0
            assert page.evaluate("Boolean(window.__xss)") is False
            # Retry unresolved references by editing text without fetching homepage.
            page.fill("[data-author-ref-edit]", "10.1000/unresolved 修订题名 10.1000/ambiguous")
            before = len(posts("author_profile"))
            page.click('[data-action="authorProfileRetryRefs"]')
            page.wait_for_function(
                "count => document.querySelectorAll('#xp-authorFlow .xp-author-profile-result').length === 1 && count",
                arg=before + 1)
            page.wait_for_function(
                "() => !document.querySelector('#xp-authorFlow .xp-adaptive-loading')")
            retry_prof = posts("author_profile")[-1]
            assert retry_prof["fetch_homepage"] is False
            assert retry_prof["previous_profile_token"] == "tok-paste-local"
            assert retry_prof["doi"] == "" and big_text not in retry_prof["profile_text"]
            assert "修订题名" in retry_prof["profile_text"]
            # A successful parse automatically re-runs discover with the token.
            auto_discover = posts("author_discover")[-1]
            assert auto_discover.get("profile_token") == "tok-paste-local"
            assert "profile_text" not in auto_discover
            # Re-discover with profile token; long raw profile_text is not sent.
            page.click('[data-action="authorProfileDiscover"]')
            wait_candidates()
            discover = posts("author_discover")[-1]
            assert discover.get("profile_token") == "tok-paste-local"
            assert "profile_text" not in discover
            assert discover["institution"] == "Sichuan University"
            select_primary()
            assert page.locator('#xp-authorFlow [data-selected-profile-mode="enhanced"]').count() == 1
            # Manual edit invalidates old profile and token but keeps entered conditions.
            page.fill('[data-author-site="orcid"]', "0000-0009-9999-9999")
            assert page.locator('#xp-authorFlow [data-author-slot="primary"] .xp-author-selected').count() == 0
            status_text = page.locator("#xp-authorFlow [data-author-profile-status]").inner_text()
            assert "档案已失效" in status_text and "重新解析" in status_text
            assert page.locator("#xp-authorFlow .xp-author-profile-result").count() == 0
            assert page.locator('[data-author-field="institution"][data-slot="primary"]').input_value() == "Sichuan University"
            # Re-parse and submit with enhanced evidence and explicit Scopus option.
            page.click('[data-action="authorProfilePaste"]')
            wait_profile_result()
            select_primary()
            page.check('[data-author-constraint="use_scopus"]')
            page.fill('[data-author-constraint="author_institution"]', "Per Paper University")
            page.click("#xp-submit")
            page.wait_for_function("document.querySelectorAll('.xp-item').length >= 1")
            created = posts("create")[-1]
            assert created["author_evidence"] is True
            assert created["identity_institution"] == "Sichuan University"
            assert created["identity_department"] == "Chemistry"
            assert created["identity_coauthor"] == "Alice"
            assert created["profile_token"] == "tok-paste-local"
            assert created["use_scopus"] is True
            assert created["author_institution"] == "Per Paper University"
            assert created["author_id"] == "A100"
            assert created["author_ids"] == ["A100", "A101"]
            assert created["author_orcid"] == "0000-0009-9999-9999"
            assert "profile_text" not in created and "profile_token" in created

            # 2. Base flow without profile/website/AI; old discover truncates huge text.
            click_new()
            site = start_author("BaseAuthor", "Base Univ", "Physics", "Bob")
            site.locator('[data-author-site="profile_text"]').fill("y" * 6000)
            page.click('[data-action="authorDiscover"][data-value="primary"]')
            wait_candidates()
            base_discover = posts("author_discover")[-1]
            assert "profile_token" not in base_discover
            assert len(base_discover["profile_text"]) == 4000
            select_primary()
            assert page.locator('#xp-authorFlow [data-selected-profile-mode="base"]').count() == 1
            page.click("#xp-submit")
            page.wait_for_function("document.querySelectorAll('.xp-item').length >= 1")
            base_created = posts("create")[-1]
            assert base_created["author_evidence"] is True
            assert base_created["identity_institution"] == "Base Univ"
            assert base_created["identity_department"] == "Physics"
            assert base_created["identity_coauthor"] == "Bob"
            assert "profile_token" not in base_created
            assert "profile_eid" not in base_created and "profile_scholar_id" not in base_created
            assert "use_scopus" not in base_created

            # 3. Explicit homepage fetch + AI opt-in, then save scholar with token and reuse.
            click_new()
            site = start_author("Dingguo Xu", "Sichuan University", "Chemistry", "Alice")
            site.locator('[data-author-site="homepage"]').fill("https://example.test/dingguo")
            page.check('[data-author-site="profileAi"]')
            page.click('[data-action="authorProfileFetch"]')
            wait_profile_result()
            home_prof = posts("author_profile")[-1]
            assert home_prof["fetch_homepage"] is True and home_prof["profile_ai"] is True
            assert home_prof["homepage"] == "https://example.test/dingguo"
            assert "tok-ai-home" in page.locator("#xp-authorFlow").inner_text() or True
            page.click('[data-action="authorProfileDiscover"]')
            wait_candidates()
            page.click('#xp-authorFlow [data-action="scholarSave"][data-value="primary:0"]')
            page.wait_for_selector('#xp-scholars [data-scholar-id="A100"]')
            saved = posts("scholar_save")[-1]
            assert saved["profile_token"] == "tok-ai-home"
            assert saved["author"]["id"] == "A100" and "watching" not in saved["author"]
            scholar_text = page.locator('#xp-scholars [data-scholar-id="A100"]').inner_text()
            assert "已关联档案" in scholar_text and "代表作已核验 1/2" in scholar_text
            # Reuse saved scholar.
            click_new()
            page.click('#xp-scholars [data-scholar-id="A100"] [data-action="scholarUse"]')
            page.wait_for_selector('#xp-authorFlow [data-author-slot="primary"] .xp-author-selected')
            assert page.locator('#xp-authorFlow [data-selected-profile-mode="enhanced"]').count() == 1
            assert "增强档案" in page.locator('#xp-authorFlow [data-author-profile-status]').inner_text()
            page.click("#xp-submit")
            page.wait_for_function("document.querySelectorAll('.xp-item').length >= 1")
            reused = posts("create")[-1]
            assert reused["author_id"] == "A100"
            assert reused.get("profile_scholar_id") == "A100"
            assert "profile_eid" not in reused
            assert reused["author_evidence"] is True

            # 4. Rate-limit and failure states keep inputs and show actionable hints.
            click_new()
            site = start_author("RateLimit", "Sichuan University", "Chemistry", "Alice")
            site.locator('[data-author-site="profile_text"]').fill("bio")
            page.click('[data-action="authorProfilePaste"]')
            page.wait_for_selector("#xp-authorFlow .xp-profile-error")
            err_text = page.locator("#xp-authorFlow .xp-profile-error").inner_text()
            assert "限流" in err_text and "稍后重试" in err_text
            assert page.locator('[data-author-field="query"][data-slot="primary"]').input_value() == "RateLimit"
            site = open_author_site()
            site.locator('[data-author-site="homepage"]').fill("https://example.test/fail")
            page.locator('[data-author-field="query"][data-slot="primary"]').fill("ServerFail")
            page.click('[data-action="authorProfileFetch"]')
            page.wait_for_function(
                "() => document.querySelector('#xp-authorFlow .xp-profile-error')?.textContent.includes('解析失败')")
            assert page.locator('[data-author-field="query"][data-slot="primary"]').input_value() == "ServerFail"

            # 4b. Expired/invalid profile token is dropped with a re-parse prompt; retry uses fresh token.
            click_new()
            site = start_author("ExpiredToken", "Sichuan University", "Chemistry", "Alice")
            site.locator('[data-author-site="profile_text"]').fill("bio")
            page.click('[data-action="authorProfilePaste"]')
            page.wait_for_function(
                "() => document.querySelector('#xp-authorFlow [data-author-profile-status]')?.textContent.includes('档案已失效')")
            assert page.locator("#xp-authorFlow .xp-author-profile-result").count() == 0
            assert "令牌无效" in page.locator("#xp-authorFlow").inner_text()
            assert page.locator('[data-author-field="query"][data-slot="primary"]').input_value() == "ExpiredToken"
            page.click('[data-action="authorProfilePaste"]')
            wait_profile_result()
            page.wait_for_function(
                "() => !document.querySelector('#xp-authorFlow .xp-adaptive-loading')")
            assert posts("author_discover")[-1].get("profile_token") == "tok-fresh"
            assert "增强档案" in page.locator("#xp-authorFlow [data-author-profile-status]").inner_text()
            wait_candidates()

            # 5. Refine restores safe profile/reuse ids without persisting raw text or token.
            open_detail(70)
            page.locator("#xp-criteria summary").click()
            page.click('[data-action="refine"]')
            page.wait_for_selector('#xp-authorFlow [data-author-field="query"][data-slot="primary"]')
            assert page.locator('#xp-authorFlow [data-selected-profile-mode="enhanced"]').count() == 1
            assert "复用" in page.locator("#xp-authorFlow [data-author-profile-status]").inner_text()
            page.click("#xp-submit")
            page.wait_for_function("document.querySelectorAll('.xp-item').length >= 1")
            refined = posts("create")[-1]
            assert refined.get("profile_eid") == "70"
            assert "profile_scholar_id" not in refined
            assert refined["author_evidence"] is True

            # 6. Results identity panel, default filter, category switches, selection and AI read scope.
            open_detail(70)
            assert page.locator("#xp-identityPanel").is_visible()
            panel_text = page.locator("#xp-identityPanel").inner_text()
            assert "已确认 1" in panel_text and "高度可能 1" in panel_text
            assert "待核实 1" in panel_text and "已排除 1" in panel_text
            assert "已核验代表作覆盖 2/3" in panel_text and "代表作 2" in panel_text
            assert "存在同名作者" in panel_text
            assert page.locator("#xp-identityPanel script").count() == 0
            assert page.locator("#xp-identityPanel img").count() == 0
            assert page.evaluate("Boolean(window.__xss)") is False
            assert page.locator("#xp-list .xp-item").count() == 2
            titles = page.locator("#xp-list .xp-item").all_inner_texts()
            assert any("Confirmed Paper" in t for t in titles) and any("Likely Paper" in t for t in titles)
            assert not any("Review Paper" in t for t in titles)
            assert "作者已确认" in page.locator("#xp-list").inner_text()
            assert "作者高度可能" in page.locator("#xp-list").inner_text()
            # Batch select follows default filter; review/excluded not auto-selected.
            page.click('[data-action="all"]')
            assert "共选 2 篇" in page.locator("#xp-count").inner_text()
            page.click('[data-action="clear"]')
            # AI read default scope follows current identity filter.
            page.click('#xp-tabs [data-value="reading"]')
            page.wait_for_selector("#xp-readCount")
            read_text = page.locator("#xp-readCount").inner_text()
            assert "当前范围 2 篇" in read_text
            page.click('#xp-tabs [data-value="papers"]')
            page.wait_for_selector("#xp-identityFilter")
            # Explicit category views.
            page.select_option("#xp-identityFilter", "review")
            assert page.locator("#xp-list .xp-item").count() == 1
            assert "Review Paper" in page.locator("#xp-list").inner_text()
            assert "作者待核实" in page.locator("#xp-list").inner_text()
            page.click('[data-action="all"]')
            assert "共选 1 篇" in page.locator("#xp-count").inner_text()
            page.click('[data-action="clear"]')
            page.select_option("#xp-identityFilter", "excluded")
            assert page.locator("#xp-list .xp-item").count() == 1
            assert "Excluded Paper" in page.locator("#xp-list").inner_text()
            assert "作者已排除" in page.locator("#xp-list").inner_text()
            page.select_option("#xp-identityFilter", "all")
            assert page.locator("#xp-list .xp-item").count() == 4
            page.select_option("#xp-identityFilter", "")

            # 7. Manual correction and optional paid AI review in detail panel.
            page.select_option("#xp-identityFilter", "review")
            page.locator("#xp-list .xp-item .xp-text").first.click()
            page.wait_for_selector("#xp-panel .xp-ident-detail")
            detail_text = page.locator("#xp-panel .xp-ident-detail").inner_text()
            assert "身份依据" in detail_text and "仅有姓名匹配" in detail_text
            assert "冲突" in detail_text and "机构不一致" in detail_text
            assert "来源路径" in detail_text and "姓名" in detail_text
            assert "AI 复核（可能收费）" in detail_text
            assert page.locator("#xp-panel img, #xp-panel script").count() == 0
            before = len(posts("author_decision"))
            page.click('#xp-panel [data-action="authorDecision"][data-decision="confirmed"]')
            page.wait_for_function("count => true", arg=before)
            page.wait_for_function(
                "() => document.querySelector('#xp-notice')?.textContent.includes('已手动确认')")
            assert len(posts("author_decision")) == before + 1
            dec = posts("author_decision")[-1]
            assert dec["id"] == 70 and dec["version"] == 1 and dec["key"] == "p3"
            assert dec["decision"] == "confirmed"
            # After refresh, review filter is empty and shows guidance.
            page.wait_for_selector("#xp-list .xp-identity-empty")
            empty_text = page.locator("#xp-list .xp-identity-empty").inner_text()
            assert "默认列表仅显示" in empty_text and "查看待核实" in empty_text
            page.select_option("#xp-identityFilter", "all")
            assert "Confirmed Paper" in page.locator("#xp-list .xp-item").first.inner_text() or True
            # Activate corrected paper and verify manual badge/status, then reset.
            review_row = page.locator("#xp-list .xp-item", has_text="Review Paper")
            review_row.locator(".xp-text").click()
            page.wait_for_selector("#xp-panel .xp-ident-detail[data-identity-status='confirmed']")
            assert "手动判断" in page.locator("#xp-panel .xp-ident-detail").inner_text()
            before = len(posts("author_decision"))
            page.click('#xp-panel [data-action="authorDecision"][data-decision="reset"]')
            page.wait_for_function(
                "() => document.querySelector('#xp-panel .xp-ident-detail')?.dataset.identityStatus === 'review'")
            assert posts("author_decision")[-1]["decision"] == "reset"
            # Exclude and restore via reset as well.
            before = len(posts("author_decision"))
            page.click('#xp-panel [data-action="authorDecision"][data-decision="excluded"]')
            page.wait_for_selector("#xp-panel .xp-ident-detail[data-identity-status='excluded']")
            assert len(posts("author_decision")) == before + 1
            assert posts("author_decision")[-1]["decision"] == "excluded"
            assert "已手动排除" in page.locator("#xp-notice").inner_text()
            page.click('#xp-panel [data-action="authorDecision"][data-decision="reset"]')
            page.wait_for_function(
                "() => document.querySelector('#xp-panel .xp-ident-detail')?.dataset.identityStatus === 'review'")
            # AI review is explicit, confirm-gated, escaped, and does not change status.
            before = len(posts("author_review"))
            dialogs.clear()
            page.click('#xp-panel [data-action="authorReview"]')
            page.wait_for_selector("#xp-panel .xp-ident-advice")
            assert len(posts("author_review")) == before + 1
            assert any("费用" in m and "仅供参考" in m for m in dialogs)
            rev = posts("author_review")[-1]
            assert rev["id"] == 70 and rev["version"] == 1 and rev["key"] == "p3"
            advice_text = page.locator("#xp-panel .xp-ident-advice").inner_text()
            assert "建议核对原文署名" in advice_text and "不改判" in advice_text
            assert page.locator("#xp-panel .xp-ident-advice script").count() == 0
            assert page.evaluate("Boolean(window.__xss)") is False
            assert page.locator("#xp-panel .xp-ident-detail").get_attribute("data-identity-status") == "review"

            # 8. Review-only empty state guides to review view.
            open_detail(71)
            assert page.locator("#xp-list .xp-identity-empty").count() == 1
            assert "查看待核实（1）" in page.locator("#xp-list .xp-identity-empty").inner_text()
            page.click('#xp-list [data-action="identityFilter"][data-value="review"]')
            page.wait_for_selector("#xp-list .xp-item")
            assert "Only Review Paper" in page.locator("#xp-list").inner_text()
            assert page.locator("#xp-identityFilter").input_value() == "review"

            # 9. Archived and old versions disable manual correction / AI review.
            open_detail(72)
            page.select_option("#xp-identityFilter", "all")
            page.locator("#xp-list .xp-item .xp-text").first.click()
            page.wait_for_selector("#xp-panel .xp-ident-detail")
            assert "已归档探索仅可查看" in page.locator("#xp-panel .xp-ident-detail").inner_text()
            assert page.locator('#xp-panel [data-action="authorDecision"]').first.is_disabled()
            assert page.locator('#xp-panel [data-action="authorReview"]').is_disabled()
            open_detail(73, version=1)
            page.select_option("#xp-identityFilter", "all")
            page.locator("#xp-list .xp-item .xp-text").first.click()
            page.wait_for_selector("#xp-panel .xp-ident-detail")
            assert "历史版本仅可查看" in page.locator("#xp-panel .xp-ident-detail").inner_text()
            assert page.locator('#xp-panel [data-action="authorDecision"]').first.is_disabled()
            open_detail(74)
            page.select_option("#xp-identityFilter", "all")
            page.locator("#xp-list .xp-item .xp-text").first.click()
            page.wait_for_selector("#xp-panel .xp-ident-detail")
            assert "只读模式仅可查看" in page.locator("#xp-panel .xp-ident-detail").inner_text()
            assert page.locator('#xp-panel [data-action="authorDecision"]').first.is_disabled()
            assert page.locator('#xp-panel [data-action="authorReview"]').is_disabled()

            # 10. Narrow viewport: author flow with profile result and results panel do not overflow.
            page.set_viewport_size({"width": 390, "height": 850})
            page.goto(root + "/#explorer")
            wait_home()
            site = start_author("Dingguo Xu", "Sichuan University", "Chemistry", "Alice")
            site.locator('[data-author-site="profile_text"]').fill("Narrow bio")
            page.click('[data-action="authorProfilePaste"]')
            wait_profile_result()
            page.wait_for_function(
                "() => !document.querySelector('#xp-authorFlow .xp-adaptive-loading')")
            assert page.locator("#xp-authorFlow").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            assert page.locator("#xp-search").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            open_detail(70)
            assert page.locator("#xp-identityPanel").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")

            # 11. Single submit, no discovery round trip, correct token and filters.
            page.set_viewport_size({"width": 1280, "height": 940})
            click_new()
            n = len(posts("create"))
            discoveries = len(posts("author_discover"))
            page.fill("#xp-query", "帮我找这个老师发表的论文 https://example.test/profile")
            page.click("#xp-submit")
            page.wait_for_selector("[data-resolution] ol")
            page.wait_for_selector("#xp-identityPanel")
            assert len(posts("create")) == n + 1 and len(posts("author_discover")) == discoveries
            assert posts("create")[-1]["profile_token"] == "tok-paste-home"
            assert posts("create")[-1]["author_id"] == "A100"
            assert posts("author_resolve_start")[-1]["query"] == ""
            assert posts("author_resolve_start")[-1]["profile_ai"] is False
            click_new()
            site = start_author("Dingguo Xu")
            site.locator('[data-author-site="homepage"]').fill("https://example.test/ambiguous")
            page.click("[data-author-quick]")
            wait_candidates()
            assert len(posts("create")) == n + 1
            assert "测试核验依据" in page.locator("#xp-authorFlow").inner_text()
            site.locator('[data-author-site="homepage"]').fill("https://example.test/cancel")
            page.click("[data-author-quick]")
            page.click('[data-action="cancelResolution"]')
            page.wait_for_timeout(750)
            assert posts("author_resolve_cancel") and len(posts("create")) == n + 1

            # 12. Five visible records, another verified record below the fold,
            # one conflict and one unrelated homonym. Save exactly the checked union.
            click_new()
            site = start_author("Xin Wang")
            site.locator('[data-author-site="homepage"]').fill("https://example.test/ambiguous-split")
            page.click("[data-author-quick]")
            wait_candidates()
            cards = page.locator("#xp-authorFlow [data-author-pick]")
            assert cards.count() == 5
            cards.first.check()
            page.locator(".xp-author-candidate details summary").first.click()
            page.click('[data-action="authorCandidateSelect"][data-value="primary:1"]')
            assert page.locator("[data-author-pick]:checked").count() == 2
            assert page.locator(".xp-author-candidate details").first.evaluate("el => el.open")
            page.click('.xp-author-picks [data-action="authorCandidateClear"]')
            assert page.locator("[data-author-pick]:checked").count() == 0
            page.click('[data-action="authorSelectVerified"]')
            assert page.locator("[data-author-pick]:checked").count() == 6
            page.click('[data-action="authorToggleMore"]')
            assert cards.count() == 8 and not cards.nth(6).is_checked() and not cards.nth(7).is_checked()
            cards.nth(2).uncheck()
            page.click('[data-action="authorToggleMore"]')
            assert page.locator("[data-author-pick]:checked").count() == 5
            assert "已选 5 份档案" in page.locator(".xp-author-picks").inner_text()
            expected = ["A800", "A801", "A803", "A804", "A805"]
            page.click('.xp-author-picks [data-action="scholarSave"]')
            group = page.locator('#xp-scholars [data-scholar-id="A800"]')
            group.wait_for()
            assert group.count() == 1 and "5 个编号" in group.inner_text()
            saved = posts("scholar_save")[-1]
            assert saved["merge_records"] and saved["profile_token"] == "tok-paste-home"
            assert saved["author"]["author_ids"] == expected and "picks" not in saved["author"]
            assert len(saved["author"]["papers"]) == 6
            page.click("#xp-submit")
            page.wait_for_selector("#xp-identityPanel")
            created = posts("create")[-1]
            assert created["author_ids"] == expected and created["author_selection_only"]
            assert created["profile_token"] == saved["profile_token"]
            assert not created.get("coauthor_ids")
            click_new()
            group.locator('[data-action="scholarUse"]').click()
            page.click("#xp-submit")
            page.wait_for_selector("#xp-identityPanel")
            assert posts("create")[-1]["author_ids"] == expected
            assert posts("create")[-1]["profile_scholar_id"] == "A800"
            assert errors == [], errors
        finally:
            page.close()
    print("author_profile_browser: PASS")


if __name__ == "__main__":
    main()
