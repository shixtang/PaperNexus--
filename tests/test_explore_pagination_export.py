"""Regression tests for Stage 2 (unlimited cursor pagination, checkpoints, stop/continue)
and Stage 3 (DOI & Zotero-friendly RIS/BibTeX/CSL-JSON/CSV export)."""

import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from core import explore_intent, explore_search
from core.db import Database
from core.explorer import Explorer
from utils.citation import export_papers, normalize_doi


def _oa_work(i):
    return {
        "id": f"https://openalex.org/W{i}",
        "doi": f"https://doi.org/10.1234/oa.{i}",
        "title": f"Metal-Organic Framework Adsorption Study {i}",
        "publication_year": 2025,
        "abstract_inverted_index": {"mof": [0], "ethane": [1], "adsorption.": [2]},
        "referenced_works": [],
        "authorships": [{"author": {"display_name": "Alice Smith"}}],
        "primary_location": {"source": {"display_name": "Journal of Chemistry"}},
        "cited_by_count": i,
        "open_access": {"is_oa": True},
        "type": "article",
    }


def _cr_work(i):
    return {
        "DOI": f"10.5678/cr.{i}",
        "title": [f"Crossref Porous Polymer Study {i}"],
        "author": [{"given": "Bob", "family": "Lee"}],
        "container-title": ["Chem Eng J"],
        "issued": {"date-parts": [[2026]]},
        "type": "journal-article",
    }


class PaginationAndCheckpointTests(unittest.TestCase):
    def test_openalex_cursor_pagination_when_api_key_set(self):
        page1 = {"results": [_oa_work(i) for i in range(1, 101)], "meta": {"next_cursor": "CUR_2"}}
        page2 = {"results": [_oa_work(i) for i in range(101, 161)], "meta": {"next_cursor": None}}
        with patch("core.explore_search._get", side_effect=[page1, page2]) as get:
            res = explore_search.search(
                dict(
                    query="mof",
                    sources=["openalex"],
                    limit=0,
                    pause_every=500,
                    pause_seconds=0,
                    openalex_api_key="oa-key",
                )
            )
        self.assertEqual(len(res["papers"]), 160)
        self.assertFalse(res["has_more"])
        self.assertEqual([c.args[2].get("cursor") for c in get.call_args_list], ["*", "CUR_2"])

    def test_crossref_cursor_and_offset_fallback(self):
        cr1 = {"message": {"items": [_cr_work(i) for i in range(1, 101)], "next-cursor": "CR_CUR_2"}}
        cr2 = {"message": {"items": [_cr_work(i) for i in range(101, 141)], "next-cursor": "CR_CUR_3"}}
        with patch("core.explore_search._get", side_effect=[cr1, cr2]) as get:
            res = explore_search.search(
                dict(query="polymer", sources=["crossref"], limit=0, pause_every=500, pause_seconds=0)
            )
        self.assertEqual(len(res["papers"]), 140)
        self.assertFalse(res["has_more"])
        self.assertEqual([c.args[2].get("cursor") for c in get.call_args_list], ["*", "CR_CUR_2"])

    def test_checkpoint_pause_and_resume_continuation(self):
        pages = [
            {"results": [_oa_work(i) for i in range(1, 101)], "meta": {"next_cursor": "C2"}},
            {"results": [_oa_work(i) for i in range(101, 201)], "meta": {"next_cursor": "C3"}},
            {"results": [_oa_work(i) for i in range(201, 261)], "meta": {"next_cursor": None}},
        ]
        with patch("core.explore_search._get", side_effect=pages):
            batch1 = explore_search.search(
                dict(
                    query="mof",
                    sources=["openalex"],
                    limit=0,
                    pause_every=150,
                    pause_seconds=0,
                    openalex_api_key="oa-key",
                )
            )
            self.assertEqual(len(batch1["papers"]), 200)
            self.assertTrue(batch1["has_more"])
            self.assertEqual(batch1["paused_reason"], "checkpoint_count")

            existing = {p["doi"] for p in batch1["papers"]}
            batch2 = explore_search.search(
                dict(
                    query="mof",
                    sources=["openalex"],
                    limit=0,
                    pause_every=150,
                    pause_seconds=0,
                    openalex_api_key="oa-key",
                ),
                resume_state=dict(
                    cursors=batch1["pagination"],
                    existing_keys=existing,
                    existing_count=len(existing),
                ),
            )
        self.assertEqual(len(batch2["papers"]), 60)
        self.assertFalse(batch2["has_more"])
        self.assertEqual(batch2["paused_reason"], "")

    def test_cancel_preserves_fetched_results(self):
        cancel = threading.Event()
        calls = 0

        def fake_get(src, path, args, key):
            nonlocal calls
            calls += 1
            if calls == 1:
                cancel.set()
                return {"results": [_oa_work(i) for i in range(1, 101)], "meta": {"next_cursor": "C2"}}
            return {"results": [_oa_work(i) for i in range(101, 201)], "meta": {"next_cursor": "C3"}}

        with patch("core.explore_search._get", side_effect=fake_get):
            res = explore_search.search(
                dict(query="mof", sources=["openalex"], limit=0, pause_every=500, pause_seconds=0, openalex_api_key="k"),
                cancel=cancel,
            )
        self.assertEqual(calls, 1)
        self.assertEqual(len(res["papers"]), 100)
        self.assertTrue(res["has_more"])
        self.assertEqual(res["paused_reason"], "stopped")

    def test_intent_unlimited_does_not_truncate(self):
        rule = dict(
            queries=["mof"],
            concepts=[{"label": "MOF", "terms": ["mof"]}],
            exclude=[],
            year_from=0,
            year_to=0,
            type="",
            cas=[],
            jcr=[],
            scu=[],
            top=False,
            limit=0,
            note="",
        )
        params = dict(mode="sentence", query="找 MOF 论文", year_from=0, year_to=0, type="", limit=0, deep=True)
        explore_intent.prepare(params, rule)
        self.assertEqual(params["limit"], 0)
        self.assertEqual(rule["limit"], 0)
        result = {
            "papers": [{"title": f"MOF paper {i}", "abstract": "mof", "journal": "J"} for i in range(260)],
            "warnings": [],
        }
        explore_intent.screen(result, rule, "x.db")
        self.assertEqual(len(result["papers"]), 260)


class CitationExportTests(unittest.TestCase):
    def setUp(self):
        self.papers = [
            dict(
                rank=1,
                key="10.1016/j.cej.2026.1",
                doi="https://doi.org/10.1016/j.cej.2026.1",
                title="Ethane & Ethylene Separation in MOF_1 (100% Yield)",
                title_zh="MOF_1 中的乙烷/乙烯分离",
                authors="Alice Smith, Bob Lee",
                journal="Chemical Engineering Journal",
                year=2026,
                cas_zone=1,
                cas_top=True,
                jcr="Q1",
                scu_grade="B",
                impact_factor=13.4,
                citations=12,
                score=9.2,
                ai_score=8.5,
                oa=True,
                abstract="We report selective C2H6/C2H4 separation with 99% purity.",
                abstract_zh="本文报道了高选择性乙烷/乙烯分离。",
                reason="命中全部概念",
            ),
            dict(
                rank=2,
                key="10.1016/j.cej.2026.2",
                doi="10.1016/j.cej.2026.2",
                title="Ethane Separation Follow-up",
                authors=["Alice Smith"],
                journal="Journal of Membrane Science",
                year=2026,
                abstract="Second study abstract.",
            ),
            dict(
                rank=3,
                key="title:nodoi",
                doi="",
                title="Paper Without DOI",
                authors="Charlie Wu",
                journal="Preprint",
                year=2025,
                abstract="No DOI here.",
            ),
        ]

    def test_normalize_doi(self):
        self.assertEqual(normalize_doi("https://doi.org/10.1016/j.cej.2026.1."), "10.1016/j.cej.2026.1")
        self.assertEqual(normalize_doi("DOI: 10.1021/acs.jacs.1"), "10.1021/acs.jacs.1")
        self.assertEqual(normalize_doi("not-a-doi"), "")

    def test_export_doi_styles_and_dedup(self):
        dup = list(self.papers) + [dict(self.papers[0])]
        plain = export_papers(dup, "doi", doi_style="plain", doi_sep="newline")
        self.assertEqual(plain["exported"], 2)
        self.assertEqual(plain["skipped_no_doi"], 1)
        self.assertEqual(plain["content"], "10.1016/j.cej.2026.1\n10.1016/j.cej.2026.2")

        urls = export_papers(self.papers, "doi", doi_style="url", doi_sep="comma")
        self.assertEqual(
            urls["content"],
            "https://doi.org/10.1016/j.cej.2026.1, https://doi.org/10.1016/j.cej.2026.2",
        )

        md = export_papers(self.papers, "doi", doi_style="markdown")
        self.assertEqual(md["ext"], "md")
        self.assertIn("](https://doi.org/10.1016/j.cej.2026.1)", md["content"])

    def test_export_ris_with_abstract_tags_notes(self):
        out = export_papers(
            self.papers, "ris", include_abstract=True, include_tags=True, include_notes=True, topic_tag="MOF分离"
        )
        self.assertEqual(out["exported"], 3)
        self.assertEqual(out["ext"], "ris")
        text = out["content"]
        self.assertIn("TY  - JOUR", text)
        self.assertIn("DO  - 10.1016/j.cej.2026.1", text)
        self.assertIn("AB  - We report selective C2H6/C2H4 separation with 99% purity.", text)
        self.assertIn("KW  - MOF分离", text)
        self.assertIn("KW  - 中科院 1区", text)
        self.assertIn("N1  - 中文标题：MOF_1 中的乙烷/乙烯分离", text)

        only_doi = export_papers(self.papers, "ris", only_with_doi=True, include_abstract=False, include_notes=False)
        self.assertEqual(only_doi["exported"], 2)
        self.assertEqual(only_doi["skipped_no_doi"], 1)
        self.assertNotIn("AB  - ", only_doi["content"])
        self.assertNotIn("N1  - ", only_doi["content"])

    def test_export_bibtex_unique_keys_and_escaping(self):
        p2 = dict(self.papers[0], doi="10.1016/j.cej.2026.9", key="k2")
        out = export_papers([self.papers[0], p2], "bibtex", include_abstract=True, include_tags=True)
        self.assertIn("@article{smith2026ethaneethylene,", out["content"])
        self.assertIn("@article{smith2026ethaneethylene_2,", out["content"])
        self.assertIn(r"Ethane \& Ethylene Separation in MOF\_1 (100\% Yield)", out["content"])
        self.assertIn("doi = {10.1016/j.cej.2026.1},", out["content"])

    def test_export_csljson_and_csv(self):
        csl = export_papers(self.papers, "csljson")
        parsed = json.loads(csl["content"])
        self.assertEqual(len(parsed), 3)
        self.assertEqual(parsed[0]["DOI"], "10.1016/j.cej.2026.1")
        self.assertEqual(parsed[0]["author"][0], {"family": "Smith", "given": "Alice"})
        self.assertEqual(parsed[0]["issued"], {"date-parts": [[2026]]})

        csv_out = export_papers(self.papers, "csv")
        self.assertTrue(csv_out["content"].startswith("\ufeffrank,doi,doi_url,"))
        self.assertIn("10.1016/j.cej.2026.1", csv_out["content"])

    def test_csv_neutralizes_formula_injection_and_export_articles_validates_ids(self):
        import csv
        import io
        import web_server

        out = export_papers(
            [
                dict(
                    rank=1,
                    doi="10.1016/j.test.1",
                    title='=HYPERLINK("http://evil.invalid","Click")',
                    authors="+Author, @Bot",
                    journal="-NonNumericJournal",
                    year=2026,
                    abstract="Normal abstract",
                )
            ],
            fmt="csv",
        )
        rows = list(csv.reader(io.StringIO(out["content"].lstrip("\ufeff"))))
        by_col = dict(zip(rows[0], rows[1]))
        self.assertTrue(by_col["title"].startswith("'="))
        self.assertTrue(by_col["authors"].startswith("'+"))
        self.assertTrue(by_col["journal"].startswith("'-"))

        payload, code = web_server._export_articles(None, {"ids": "123"})
        self.assertEqual(code, 400)
        self.assertFalse(payload["ok"])


class ExplorerContinueAndExportIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        db_path = os.path.join(self.tmp, "exp.db")
        self.db = Database(db_path)
        self.addCleanup(self.db.close)

        class _Ctx:
            pass

        self.ctx = _Ctx()
        self.ctx.db_path = db_path
        self.ctx.db = self.db
        self.ctx.config = {"llm": {}, "openalex": {}, "web": {}}
        self.explorer = Explorer(self.ctx)

    def _wait_ready(self, eid):
        for _ in range(200):
            info = self.explorer.read(eid)
            if info["item"]["status"] != "running":
                return info
            time.sleep(0.02)
        self.fail("exploration did not finish in time")

    def test_continue_finish_and_export_over_200_papers(self):
        batch1 = {
            "papers": [
                dict(
                    doi=f"10.1016/j.test.{i}",
                    title=f"Paper {i}",
                    authors="A. Author",
                    journal="J Chem",
                    year=2026,
                    abstract="Complete abstract sentence.",
                    score=8.0,
                    sources=["openalex"],
                    type="article",
                )
                for i in range(1, 211)
            ],
            "total": 210,
            "queries": ["q1"],
            "warnings": [],
            "pagination": {"openalex:0": {"page": 3, "cursor": "C3", "use_cursor": True, "done": False}},
            "has_more": True,
            "paused_reason": "checkpoint_count",
        }
        batch2 = {
            "papers": [
                dict(
                    doi=f"10.1016/j.test.{i}",
                    title=f"Paper {i}",
                    authors="A. Author",
                    journal="J Chem",
                    year=2026,
                    abstract="Complete abstract sentence.",
                    score=7.5,
                    sources=["openalex"],
                    type="article",
                )
                for i in range(205, 231)  # overlaps 205..210 to test dedup
            ],
            "total": 26,
            "queries": ["q2"],
            "warnings": [],
            "pagination": {"openalex:0": {"page": 4, "cursor": "", "use_cursor": True, "done": True}},
            "has_more": False,
            "paused_reason": "",
        }
        with patch("core.explore_search.search", side_effect=[batch1, batch2]):
            created = self.explorer.post({"action": "create", "mode": "keyword", "query": "mof", "limit": 0})
            eid = created["id"]
            st1 = self._wait_ready(eid)
            self.assertEqual(len(st1["papers"]), 210)
            self.assertTrue(st1["has_more"])
            self.assertEqual(st1["paused_reason"], "checkpoint_count")

            # Export >200 papers in custom order
            keys = [p["key"] for p in reversed(st1["papers"])]
            exp = self.explorer.post({"action": "export", "id": eid, "version": 1, "format": "doi", "keys": keys})
            self.assertTrue(exp["ok"])
            self.assertEqual(exp["exported"], 210)
            self.assertTrue(exp["content"].startswith("10.1016/j.test.210\n"))

            # Continue loading into the same version
            self.explorer.post({"action": "continue", "id": eid, "version": 1})
            st2 = self._wait_ready(eid)
            self.assertEqual(st2["version"], 1)
            self.assertEqual(len(st2["papers"]), 230)
            self.assertFalse(st2["has_more"])

    def test_continue_reranks_higher_scoring_batch2_paper_to_top(self):
        batch1 = {
            "papers": [
                dict(
                    doi="10.1016/j.low.1",
                    title="Batch 1 lower score paper",
                    authors="A. Author",
                    journal="J Chem",
                    year=2025,
                    abstract="Complete abstract.",
                    score=7.5,
                    sources=["openalex"],
                )
            ],
            "total": 1,
            "queries": ["openalex · page=1"],
            "warnings": [],
            "pagination": {"openalex:0": {"page": 2, "offset": 0, "cursor": "", "use_cursor": False, "cursor_state": {}, "done": False}},
            "has_more": True,
            "paused_reason": "checkpoint_count",
        }
        batch2 = {
            "papers": [
                dict(
                    doi="10.1016/j.high.2",
                    title="Batch 2 higher score paper",
                    authors="B. Author",
                    journal="Macromolecules",
                    year=2026,
                    abstract="Complete abstract.",
                    score=9.1,
                    sources=["scopus"],
                )
            ],
            "total": 1,
            "queries": ["scopus · offset=0"],
            "warnings": [],
            "pagination": {"openalex:0": {"page": 2, "offset": 0, "cursor": "", "use_cursor": False, "cursor_state": {}, "done": True}},
            "has_more": False,
            "paused_reason": "",
        }
        with patch("core.explore_search.search", side_effect=[batch1, batch2]):
            created = self.explorer.post({"action": "create", "mode": "keyword", "query": "epoxy diffusion", "limit": 0})
            eid = created["id"]
            st1 = self._wait_ready(eid)
            self.assertEqual(st1["papers"][0]["doi"], "10.1016/j.low.1")
            self.explorer.post({"action": "continue", "id": eid, "version": 1})
            st2 = self._wait_ready(eid)
            self.assertEqual([p["doi"] for p in st2["papers"]], ["10.1016/j.high.2", "10.1016/j.low.1"])
            self.assertEqual([p["rank"] for p in st2["papers"]], [1, 2])

    def test_finish_more_clears_checkpoint_banner(self):
        batch = {
            "papers": [
                dict(
                    doi="10.1016/j.test.1",
                    title="Paper 1",
                    authors="A. Author",
                    journal="J Chem",
                    year=2026,
                    abstract="Complete abstract.",
                    score=8.0,
                    sources=["openalex"],
                    type="article",
                )
            ],
            "total": 1,
            "queries": ["q1"],
            "warnings": [],
            "pagination": {"openalex:0": {"page": 2, "done": False}},
            "has_more": True,
            "paused_reason": "checkpoint_count",
        }
        with patch("core.explore_search.search", return_value=batch):
            eid = self.explorer.post({"action": "create", "mode": "keyword", "query": "mof", "limit": 0})["id"]
            st1 = self._wait_ready(eid)
            self.assertTrue(st1["has_more"])
        res = self.explorer.post({"action": "finishMore", "id": eid, "version": 1})
        self.assertTrue(res["ok"])
        st2 = self.explorer.read(eid, 1)
        self.assertFalse(st2["has_more"])
        self.assertEqual(st2["paused_reason"], "")

    def test_web_server_export_articles(self):
        import web_server

        aid1 = self.db.save_manual_article(
            dict(
                doi="10.1016/j.memsci.2026.1",
                title="Membrane One",
                authors="Alice Smith",
                journal="J Membr Sci",
                pub_date="2026-05-01",
                abstract="Abstract one.",
            )
        )
        aid2 = self.db.save_manual_article(
            dict(
                doi="10.1016/j.memsci.2026.2",
                title="Membrane Two",
                authors="Bob Lee",
                journal="J Membr Sci",
                pub_date="2026-05-02",
                abstract="Abstract two.",
            )
        )
        payload, code = web_server._export_articles(
            self.ctx, {"ids": [aid2, aid1], "format": "doi", "doi_style": "plain"}
        )
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["content"], "10.1016/j.memsci.2026.2\n10.1016/j.memsci.2026.1")
        bad, bad_code = web_server._export_articles(self.ctx, {"ids": [], "format": "ris"})
        self.assertEqual(bad_code, 400)
        self.assertFalse(bad["ok"])


if __name__ == "__main__":
    unittest.main()
