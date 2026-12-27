"""Offline browser regression for the settings -> article badge flow on an empty installation."""
import json
import os
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit
from unittest.mock import patch

from playwright.sync_api import sync_playwright

from test_manual_add_doi import _make_config
from web_server import Handler, WebContext


def main():
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        ctx = WebContext(_make_config(tmp))
        stack.callback(ctx.db.close)
        aid = ctx.db.save_manual_article(dict(title="Offline metric regression",
            journal="The Journal of Physical Chemistry B", journal_issns=["1520-5207"]))
        assert aid
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.context = ctx
        stack.callback(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        base = "http://127.0.0.1:" + str(server.server_port)
        pw = stack.enter_context(sync_playwright())
        browser = pw.chromium.launch(executable_path=os.getenv("PAPERNEXUS_TEST_CHROMIUM"), headless=True)
        stack.callback(browser.close)
        page = browser.new_page(viewport=dict(width=1280, height=840))
        errors, traffic = [], []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.on("dialog", lambda d: d.accept())
        page.on("request", lambda r: traffic.append((r.method, urlsplit(r.url).path)))
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/")
                   else route.abort())
        page.goto(base + "/#settings")
        status = page.locator("#journalDataStatus")
        status.get_by_text("21772", exact=False).wait_for(timeout=15000)
        assert "随包内置" in status.inner_text() and "未安装" in status.inner_text()
        data = dict(version="fixture-7", records=[dict(
            name="Journal of Physical Chemistry B", issns=["1520-6106"], abbrs=[],
            scu=dict(grade="B", page=1, field="Fixture"))])
        with page.expect_file_chooser() as file:
            page.locator('[data-journal-operation="import"]').click()
        file.value.set_files({"name": "grades.json", "mimeType": "application/json",
                              "buffer": json.dumps(data).encode()})
        status.get_by_text("fixture-7", exact=False).wait_for(timeout=10000)
        assert traffic.count(("POST", "/api/journal-metrics/data")) == 1
        page.goto(base + "/article/" + str(aid))
        panel = page.locator("#journalInfo")
        panel.locator(".xp-z2").wait_for(timeout=10000)
        text = panel.inner_text()
        for label in ("川大 B", "中科院 2区", "JCR Q2", "IF 3.2"):
            assert label in text, text
        assert "ISSN" in panel.locator(".xp-badges").get_attribute("title")
        assert ("GET", "/api/journal-metrics") not in traffic[traffic.index(("GET", "/article/"+str(aid))):]
        for width in (1280, 390):
            page.set_viewport_size(dict(width=width, height=840))
            assert panel.evaluate("""node => node.scrollWidth <= node.clientWidth+1 &&
                [...node.querySelectorAll('.xp-badge')].every(b =>
                    b.offsetHeight > 0 && b.getBoundingClientRect().right <= innerWidth &&
                    getComputedStyle(b).backgroundColor !== 'rgba(0, 0, 0, 0)')"""), width
        page.set_viewport_size(dict(width=1280, height=840))
        sample = dict(title="Missing journal", doi="10.1234/supplement", year=2023,
                      abstract="Abstract available", score=8)
        exact = dict(title=sample["title"], doi=sample["doi"], primary_location=dict(
            source=dict(display_name="The Journal of Physical Chemistry C", issn=["1932-7455"])))
        with patch("core.explore_search.search", return_value={"papers": [sample]}), patch(
                "integrations.openalex.search_works_raw", return_value=([exact], {"complete": True})) as metadata:
            eid = ctx.explorer.post(dict(action="create", mode="keyword", query="journal"))["id"]
            page.goto(base + f"/#explorer/{eid}/v1/papers")
            supplement = page.locator('[data-action="journalSupplement"]')
            supplement.wait_for(timeout=15000)
            metadata.assert_not_called()
            supplement.click()
            page.locator(".xp-rowJournal .xp-z3").first.wait_for(timeout=10000)
            metadata.assert_called_once()
            page.reload()
            page.locator(".xp-rowJournal .xp-z3").first.wait_for(timeout=10000)
            assert not supplement.count()
            assert metadata.call_count == 1
            with ctx.explorer.connection() as db:
                raw, = db.execute("SELECT paper FROM explore_hits WHERE eid=?", (eid,)).fetchone()
                assert not json.loads(raw).get("journal")
                assert db.execute("SELECT count(*) FROM articles").fetchone()[0] == 1
        assert not errors, errors
        print("Journal settings, import, article, explicit DOI recovery, 1280/390px, console OK")


if __name__ == "__main__":
    main()
