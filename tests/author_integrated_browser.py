"""Integrated browser test for main-input author search through real /api/explore.

A temporary HTTP server runs the real Explorer backend and Handler.  Only the
low-level OpenAlex metadata endpoint (``integrations.openalex._get``) is mocked
with offline author/work fixtures.  No model, external network, real database or
port 8080 is used.
"""
from __future__ import annotations

import json
import os
import time
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
import requests

from core.db import Database
from core.explorer import Explorer
from core import explore_ai, explore_agent, explore_intent
from integrations import openalex
from web_server import Handler


def _inst(iid, name, alts=()):
    return {
        "id": f"https://openalex.org/{iid}",
        "display_name": name,
        "display_name_alternatives": list(alts),
        "ror": "",
        "country_code": "CN",
        "type": "education",
    }


def _profile(aid, name, *, orcid="", alts=(), insts=(("I123", "Sichuan University"),), works=25):
    entries = [
        {"id": f"https://openalex.org/{iid}", "display_name": iname}
        for iid, iname in insts
    ]
    return {
        "id": f"https://openalex.org/{aid}",
        "display_name": name,
        "orcid": f"https://orcid.org/{orcid}" if orcid else None,
        "works_count": works,
        "cited_by_count": 120,
        "last_known_institutions": entries,
        "affiliations": [{"institution": entry} for entry in entries],
        "display_name_alternatives": list(alts),
        "topics": [{"display_name": "Catalysis"}, {"display_name": "Porous materials"}],
    }


def _authorship(
    aid,
    name,
    *,
    orcid="",
    insts=(("I123", "Sichuan University"),),
    raw=("College of Chemistry, Sichuan University",),
    pos="first",
    corresponding=True,
):
    return {
        "author": {
            "id": f"https://openalex.org/{aid}",
            "display_name": name,
            "orcid": f"https://orcid.org/{orcid}" if orcid else None,
        },
        "author_position": pos,
        "is_corresponding": corresponding,
        "institutions": [
            {"id": f"https://openalex.org/{iid}", "display_name": iname}
            for iid, iname in insts
        ],
        "raw_affiliation_strings": list(raw),
    }


def _abstract(text):
    return {word: [i] for i, word in enumerate(text.split())}


def _work(wid, doi, title, year, authorships, *, cited=10, abstract="Catalysis study."):
    return {
        "id": f"https://openalex.org/{wid}",
        "doi": f"https://doi.org/{doi}",
        "title": title,
        "publication_year": year,
        "publication_date": f"{year}-01-01",
        "abstract_inverted_index": _abstract(abstract),
        "authorships": authorships,
        "primary_location": {
            "source": {"display_name": "Journal of Integrated Tests", "issn": ["1234-5678"]}
        },
        "cited_by_count": cited,
        "open_access": {"is_oa": True},
        "type": "article",
        "referenced_works": [],
        "related_works": [],
    }


PROFILE_DINGGUO = _profile(
    "A1001",
    "Dingguo Xu",
    orcid="0000-0002-1234-5678",
    alts=["徐定国", "Xu Dingguo"],
)
PROFILE_XIN = _profile(
    "A2001",
    "Xin Wang",
    orcid="0000-0002-9876-5432",
    alts=["王欣", "Wang Xin"],
)

DISC_DINGGUO = _work(
    "W1101",
    "10.5555/disc-dingguo",
    "Dingguo Xu representative MOF paper",
    2024,
    [
        _authorship("A1001", "Dingguo Xu", orcid="0000-0002-1234-5678"),
        _authorship("A3001", "Co Author One", pos="last", corresponding=False),
    ],
    cited=30,
)
DISC_XIN = _work(
    "W1201",
    "10.5555/disc-xin",
    "Xin Wang representative porous paper",
    2023,
    [
        _authorship(
            "A2001",
            "Xin Wang",
            orcid="0000-0002-9876-5432",
            raw=("Department of Chemistry, Sichuan University",),
        ),
        _authorship("A3002", "Co Author Two", pos="last", corresponding=False),
    ],
    cited=20,
)

AUTHOR_WORKS = {
    "A1001": [
        _work(
            "W2101",
            "10.5555/author-dingguo-1",
            "Dingguo Xu MOF adsorption study",
            2024,
            [
                _authorship("A1001", "Dingguo Xu", orcid="0000-0002-1234-5678"),
                _authorship("A3001", "Co Author One", pos="last", corresponding=False),
            ],
            cited=15,
        ),
        _work(
            "W2102",
            "10.5555/author-dingguo-2",
            "Dingguo Xu catalysis follow-up",
            2023,
            [
                _authorship("A1001", "Dingguo Xu", orcid="0000-0002-1234-5678"),
                _authorship("A3001", "Co Author One", pos="last", corresponding=False),
            ],
            cited=9,
        ),
    ],
    "A2001": [
        _work(
            "W2201",
            "10.5555/author-xin-1",
            "Xin Wang porous materials study",
            2024,
            [
                _authorship(
                    "A2001",
                    "Xin Wang",
                    orcid="0000-0002-9876-5432",
                    raw=("Department of Chemistry, Sichuan University",),
                ),
                _authorship("A3002", "Co Author Two", pos="last", corresponding=False),
            ],
            cited=12,
        ),
        _work(
            "W2202",
            "10.5555/author-xin-2",
            "Xin Wang catalysis follow-up",
            2023,
            [
                _authorship(
                    "A2001",
                    "Xin Wang",
                    orcid="0000-0002-9876-5432",
                    raw=("Department of Chemistry, Sichuan University",),
                ),
                _authorship("A3002", "Co Author Two", pos="last", corresponding=False),
            ],
            cited=7,
        ),
    ],
}


class OpenAlexMetadataStub:
    def __init__(self):
        self.calls = []

    def __call__(self, path, params=None, **kwargs):
        params = dict(params or {})
        self.calls.append((path, params))
        if path == "/institutions":
            search = str(params.get("search") or "")
            if any(term in search for term in ("Sichuan", "四川", "SCU")):
                return {
                    "results": [_inst("I123", "Sichuan University", ["四川大学", "SCU"])],
                    "meta": {"count": 1},
                }
            return {"results": [], "meta": {"count": 0}}
        if path.startswith("/authors/"):
            aid = path.rsplit("/", 1)[-1].upper()
            if aid == "A1001":
                return PROFILE_DINGGUO
            if aid == "A2001":
                return PROFILE_XIN
            return None
        if path == "/authors":
            search = str(params.get("search") or "")
            filt = str(params.get("filter") or "")
            if filt == "affiliations.institution.id:I123":
                if "Dingguo" in search or "徐定国" in search or "Xu Dingguo" in search:
                    return {"results": [PROFILE_DINGGUO], "meta": {"count": 1}}
                if "Xin Wang" in search or "Wang Xin" in search or "Wang, Xin" in search:
                    return {"results": [PROFILE_XIN], "meta": {"count": 1}}
            return {"results": [], "meta": {"count": 0}}
        if path == "/works":
            filt = str(params.get("filter") or "")
            if filt == "doi:10.5555/disc-xin":
                return {"results": [DISC_XIN], "meta": {"count": 1}}
            if "raw_author_name.search:" in filt:
                if "Dingguo" in filt or "Xu" in filt:
                    return {"results": [DISC_DINGGUO], "meta": {"count": 1}}
                if "Xin" in filt or "Wang" in filt:
                    return {"results": [DISC_XIN], "meta": {"count": 1}}
                return {"results": [], "meta": {"count": 0}}
            if filt.startswith("author.id:"):
                if "A1001" in filt:
                    rows = AUTHOR_WORKS["A1001"]
                    return {"results": rows, "meta": {"count": len(rows)}}
                if "A2001" in filt:
                    rows = AUTHOR_WORKS["A2001"]
                    return {"results": rows, "meta": {"count": len(rows)}}
                return {"results": [], "meta": {"count": 0}}
            return {"results": [], "meta": {"count": 0}}
        return None


def _wait_ready(ctx, eid, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = ctx.explorer.read(eid)
        status = data["item"]["status"]
        if status != "running":
            assert status == "ready", data["item"].get("error")
            return data
        time.sleep(0.05)
    raise AssertionError("exploration stalled")


def main():
    with ExitStack() as stack:
        folder = Path(stack.enter_context(TemporaryDirectory()))
        path = folder / "sandbox.db"
        ctx = SimpleNamespace(
            db_path=path,
            db=Database(str(path)),
            api_token="",
            config={
                "web": {},
                "openalex": {},
                "llm": {"provider": "mock", "mock": {"model": "fixture"}},
            },
        )
        stack.callback(ctx.db.close)
        ctx.explorer = Explorer(ctx)

        class QuietHandler(Handler):
            def log_message(self, fmt, *args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        server.context = ctx
        stack.callback(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        root = f"http://127.0.0.1:{server.server_port}"

        stub = OpenAlexMetadataStub()
        stack.enter_context(patch.object(openalex, "_get", side_effect=stub))
        stack.enter_context(
            patch.object(
                openalex._session,
                "get",
                side_effect=AssertionError("unexpected OpenAlex direct HTTP request"),
            )
        )
        stack.enter_context(
            patch.object(
                requests.sessions.Session,
                "request",
                side_effect=AssertionError("unexpected external HTTP request"),
            )
        )
        llm = stack.enter_context(
            patch.object(explore_ai, "_complete", side_effect=AssertionError("unexpected model"))
        )
        stack.enter_context(
            patch.object(explore_intent, "plan", side_effect=AssertionError("unexpected planner"))
        )
        stack.enter_context(
            patch("core.explorer._adaptive_plan", side_effect=AssertionError("unexpected adaptive plan"))
        )
        stack.enter_context(
            patch.object(explore_agent, "run", side_effect=AssertionError("unexpected agent"))
        )

        browser = stack.enter_context(sync_playwright()).chromium.launch(
            headless=True,
            executable_path=os.environ.get("PAPERNEXUS_TEST_CHROMIUM") or None,
        )
        stack.callback(browser.close)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(20000)
        errors = []
        posts = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)

        def record_request(request):
            if request.method != "POST" or urlsplit(request.url).path != "/api/explore":
                return
            try:
                body = json.loads(request.post_data or "{}")
            except ValueError:
                return
            posts.append(body)

        page.on("request", record_request)

        def route(rt):
            url = rt.request.url
            parsed = urlsplit(url)
            if url.startswith(root + "/") or url == root:
                if parsed.path.startswith("/api/") and parsed.path != "/api/explore":
                    return rt.fulfill(json={"topics": [], "items": [], "task": {}, "db": {}})
                return rt.continue_()
            return rt.abort()

        page.route("**/*", route)

        def wait_home():
            page.wait_for_selector("#xp-query")
            page.wait_for_selector('#xp-modes [data-value="sentence"][aria-pressed="true"]')
            assert not page.is_checked("#xp-agent")

        def run_example(query, expected_name, expected_id, candidate_title, expected_title):
            before_posts = len(posts)
            page.fill("#xp-query", query)
            page.click("#xp-submit")
            page.wait_for_selector("#xp-authorFlow .xp-author-candidate")
            new_posts = posts[before_posts:]
            actions = [p.get("action") for p in new_posts]
            assert "author_intent" in actions, actions
            assert "author_discover" in actions, actions
            assert "create" not in actions, actions
            intent_post = next(p for p in new_posts if p.get("action") == "author_intent")
            assert intent_post["query"] == query
            discover_post = next(p for p in new_posts if p.get("action") == "author_discover")
            assert discover_post["query"] in (expected_name, "徐定国" if expected_id == "A1001" else expected_name)
            assert discover_post.get("institution")
            assert not page.is_checked("#xp-agent")
            assert page.locator("#xp-agentWrap").is_hidden()
            assert page.locator("#xp-sentence").is_hidden()
            assert page.locator("#xp-screenOptions").is_hidden()
            card_text = page.locator("#xp-authorFlow .xp-author-candidate").first.inner_text()
            assert expected_name in card_text
            assert candidate_title in card_text
            page.click('#xp-authorFlow [data-action="authorCandidateSelect"][data-value="primary:0"]')
            page.wait_for_selector('#xp-authorFlow [data-author-slot="primary"] .xp-author-selected')
            selected_text = page.locator(
                '#xp-authorFlow [data-author-slot="primary"] .xp-author-selected'
            ).inner_text()
            assert expected_name in selected_text and "已确认" in selected_text
            create_before = len([p for p in posts if p.get("action") == "create"])
            page.click("#xp-submit")
            page.wait_for_selector(".xp-item")
            create_posts = [p for p in posts if p.get("action") == "create"]
            assert len(create_posts) == create_before + 1
            create = create_posts[-1]
            assert create["author_id"] == expected_id
            assert create["author_name"] == expected_name
            assert create["query"] == expected_name
            assert create["agent"] is False
            assert create.get("use_ai") is False
            with ctx.explorer.connection() as db:
                row = db.execute(
                    "SELECT id, params, status, keywords FROM explorations ORDER BY id DESC LIMIT 1"
                ).fetchone()
            eid = row["id"]
            saved_params = json.loads(row["params"])
            assert saved_params["author_id"] == expected_id
            assert saved_params["author_name"] == expected_name
            assert saved_params["query"] == expected_name
            assert saved_params["agent"] is False
            data = _wait_ready(ctx, eid)
            titles = [p.get("title") for p in data.get("papers", [])]
            assert expected_title in titles, titles
            assert len(titles) == 3 and candidate_title in titles, titles
            assert len(set(titles)) == 3
            assert all(p["author_identity"]["status"] in ("confirmed", "likely") for p in data["papers"])
            assert all(p.get("abstract") for p in data.get("papers", []))
            page.wait_for_function(
                "title => [...document.querySelectorAll('.xp-item')].some(x => x.innerText.includes(title))",
                arg=expected_title,
            )
            assert page.locator("#xp-criteria").inner_text().strip()
            assert page.locator(".xp-item").count() == 3
            # Return to a fresh home for the next independent scenario.
            page.click("#xp-new")
            wait_home()
            assert page.locator("#xp-query").input_value() == ""

        try:
            page.goto(root + "/#explorer")
            wait_home()
            assert page.locator("#xp-authorEntry").is_visible()
            assert page.locator("#xp-manualAuthor").count() == 1
            assert not page.locator("#xp-manualAuthor").evaluate("el => el.open")
            assert "作者检索" in page.locator('[data-action="authorMode"]').inner_text()

            # Example 1: Chinese natural-language author query with department.
            run_example(
                "找四川大学化学学院徐定国教授的论文",
                "Dingguo Xu",
                "A1001",
                "Dingguo Xu representative MOF paper",
                "Dingguo Xu MOF adsorption study",
            )

            # Example 2: English author query through the same main input.
            run_example(
                "Find papers by Xin Wang at Sichuan University",
                "Xin Wang",
                "A2001",
                "Xin Wang representative porous paper",
                "Xin Wang porous materials study",
            )

            # Public profile -> verified reference -> real candidate and create APIs.
            page.fill("#xp-query", "找四川大学化学学院王欣教授发表的论文")
            page.click("#xp-submit")
            page.wait_for_selector("#xp-authorFlow .xp-author-candidate")
            if not page.locator("#xp-authorSite").evaluate("el => el.open"):
                page.click("#xp-authorSite > summary")
            page.fill('[data-author-site="doi"]', "10.5555/disc-xin")
            page.click('[data-action="authorProfilePaste"]')
            page.wait_for_selector('[data-profile-verified="1"]')
            page.click('[data-action="authorCandidateSelect"][data-value="primary:0"]')
            page.click("#xp-submit")
            page.wait_for_selector("#xp-identityPanel")
            page.wait_for_selector(".xp-item")
            created = [p for p in posts if p.get("action") == "create"][-1]
            assert created.get("profile_token") and created["author_id"] == "A2001"
            assert not created["agent"] and "profile_text" not in created
            assert page.locator("#xp-identityPanel").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            llm.assert_not_called()
            assert not errors, errors
            paths = [call[0] for call in stub.calls]
            assert "/institutions" in paths
            assert "/authors" in paths
            assert "/works" in paths
            with ctx.explorer.connection() as db:
                count = db.execute("SELECT count(*) FROM explorations").fetchone()[0]
            assert count == 3, count
            print("author_integrated_browser: PASS")
        except Exception:
            print("Browser errors", errors)
            print("POST actions", [p.get("action") for p in posts])
            print(page.locator("#view-explorer").inner_text()[:1200])
            raise
        finally:
            page.close()


if __name__ == "__main__":
    main()
