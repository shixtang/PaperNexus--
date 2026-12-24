"""Offline regressions for the shared multi-source abstract pipeline."""

import copy
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import explore_abstracts, explore_agent
from core.db import Database


def make_rule(**overrides):
    rule = dict(
        queries=["epoxy diffusion"],
        concepts=[dict(label="环氧树脂", terms=["epoxy"])],
        exclude=[],
        year_from=0,
        year_to=0,
        type="",
        cas=[],
        jcr=[],
        scu=[],
        top=False,
        limit=10,
        note="",
    )
    rule.update(overrides)
    return rule


def make_paper(doi, title, abstract="", score=5, **extra):
    paper = dict(
        doi=doi,
        title=title,
        abstract=abstract,
        year=2023,
        journal="Journal A",
        type="article",
        score=score,
        sources=["openalex"],
    )
    paper.update(extra)
    return paper


class FakeOwner:
    def __init__(self, path):
        self.path = path
        self.stopped = threading.Event()
        self.ctx = SimpleNamespace(config={"web": {"readonly": False}})
        with self.connection() as db:
            db.executescript(
                """
                CREATE TABLE explore_versions(
                    eid INTEGER, version INTEGER, PRIMARY KEY(eid,version));
                INSERT INTO explore_versions VALUES(1,1);
                """
                + explore_abstracts.SCHEMA
            )

    @contextmanager
    def connection(self):
        db = sqlite3.connect(str(self.path), timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def wait_job(self, jobs, eid=1, version=1):
        for _ in range(500):
            status = jobs.status(eid, version)
            if not status.get("running"):
                return status
            time.sleep(0.01)
        raise AssertionError("abstract job stalled")


class SharedPipelineTests(unittest.TestCase):
    def test_history_requires_same_doi_and_skips_components(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute(explore_abstracts.ABSTRACT_TABLE)
            db.execute("CREATE TABLE explore_hits (eid,version,key,paper)")
            for n, kind, doi in [(1, "article", "10.1234/x"), (2, "component", "10.1234/x"),
                                 (3, "article", "10.1234/y")]:
                paper = dict(doi=doi, type=kind, abstract=f"Text {n}", abstract_source="OpenAlex")
                db.execute("INSERT INTO explore_hits VALUES (?,1,?,?)", (n, "10.1234/x", json.dumps(paper)))
            self.assertEqual(explore_abstracts.read_cached(db, ["10.1234/x"])["10.1234/x"]["abstract"], "Text 1")

    def test_long_abstract_does_not_penalize_same_title(self):
        from core.explore_search import _rank
        rows = [dict(title="Epoxy water diffusion", abstract=t) for t in
                ("", " ".join("measurement" + str(i) for i in range(100)))]
        _rank(rows, {}, "epoxy water diffusion", title_floor=True)
        self.assertEqual(rows[0]["score"], rows[1]["score"])

    def test_order_cache_sources_description_retraction_and_attachments(self):
        cache = {
            "10.1234/cache": dict(
                abstract="Cached abstract",
                abstract_source="Europe PMC",
                abstract_url="https://example.test/cache",
                abstract_date="2026-01-01",
                errors=[],
            )
        }
        papers = [
            make_paper("10.1234/existing", "Existing", "Existing abstract"),
            make_paper(
                "10.1234/att.s001",
                "Supporting Information for Existing",
                "",
            ),
            make_paper("10.1234/cache", "Cached", ""),
            make_paper("10.1234/meta", "Metadata", ""),
            make_paper("10.1234/epmc", "Europe PMC", ""),
            make_paper("10.1234/oa", "OpenAIRE", ""),
            make_paper("10.1234/web", "Web", ""),
            make_paper("10.1234/retracted", "Epoxy retracted paper", ""),
        ]
        metadata_calls = []
        epmc_calls = []
        openaire_calls = []
        web_calls = []
        results = []

        def fake_lookup(batch, config):
            metadata_calls.append([p["doi"] for p in batch])
            return {
                "10.1234/meta": dict(
                    abstract="Metadata abstract",
                    abstract_source="Crossref",
                    abstract_url="https://example.test/meta",
                ),
                "10.1234/epmc": dict(
                    abstract="",
                    errors=["Crossref 查询失败"],
                ),
                "10.1234/oa": dict(abstract="", errors=[]),
                "10.1234/web": dict(
                    abstract="",
                    oa_pdf="https://example.test/open.pdf",
                    errors=["Crossref 无摘要"],
                ),
                "10.1234/retracted": dict(
                    abstract="",
                    errors=["OpenAlex 已撤稿"],
                ),
            }

        def fake_epmc(dois):
            epmc_calls.append(list(dois))
            out = {}
            if "10.1234/epmc" in dois:
                out["10.1234/epmc"] = dict(
                    abstract="Europe PMC abstract",
                    abstract_source="Europe PMC",
                    abstract_url="https://europepmc.org/article/MED/1",
                )
            return out

        def fake_openaire(dois):
            openaire_calls.append(list(dois))
            if "10.1234/oa" in dois:
                return {
                    "10.1234/oa": dict(
                        abstract="OpenAIRE description of the work.",
                        abstract_source="OpenAIRE",
                        abstract_url="https://api.openaire.eu/1",
                    )
                }
            return {}

        def fake_web(paper, oa_pdf):
            web_calls.append((paper["doi"], oa_pdf))
            return dict(
                abstract="Web abstract",
                abstract_source="开放 PDF",
                abstract_url=oa_pdf,
                errors=[],
            )

        with patch(
            "core.abstract_sources.lookup", side_effect=fake_lookup
        ), patch(
            "core.explore_abstracts.europe_pmc", side_effect=fake_epmc
        ), patch(
            "core.explore_abstracts.openaire", side_effect=fake_openaire
        ), patch("core.abstract_web.lookup", side_effect=fake_web):
            outcome = explore_abstracts.resolve_abstracts(
                papers,
                {},
                cache=cache,
                on_result=lambda paper, entry: results.append(
                    (paper["doi"], copy.deepcopy(entry))
                ),
            )

        self.assertFalse(outcome["stopped"])
        metadata_calls_flat = [doi for call in metadata_calls for doi in call]
        self.assertNotIn("10.1234/existing", metadata_calls_flat)
        self.assertNotIn("10.1234/att.s001", metadata_calls_flat)
        self.assertNotIn("10.1234/cache", metadata_calls_flat)
        self.assertEqual(
            set(metadata_calls_flat),
            {
                "10.1234/meta",
                "10.1234/epmc",
                "10.1234/oa",
                "10.1234/web",
                "10.1234/retracted",
            },
        )
        # Resolved metadata/cache/retraction entries never reach later sources.
        epmc_flat = [doi for call in epmc_calls for doi in call]
        openaire_flat = [doi for call in openaire_calls for doi in call]
        self.assertEqual(set(epmc_flat), {"10.1234/epmc", "10.1234/oa", "10.1234/web"})
        self.assertEqual(set(openaire_flat), {"10.1234/oa", "10.1234/web"})
        self.assertEqual(web_calls, [("10.1234/web", "https://example.test/open.pdf")])
        by_doi = dict(results)
        self.assertNotIn("10.1234/existing", by_doi)
        self.assertNotIn("10.1234/att.s001", by_doi)
        self.assertEqual(by_doi["10.1234/cache"]["abstract"], "Cached abstract")
        self.assertEqual(by_doi["10.1234/meta"]["abstract_source"], "Crossref")
        self.assertEqual(by_doi["10.1234/epmc"]["abstract"], "Europe PMC abstract")
        self.assertIn("Crossref 查询失败", by_doi["10.1234/epmc"]["errors"])
        self.assertEqual(by_doi["10.1234/oa"]["abstract_source"], "OpenAIRE · 文献描述")
        self.assertIn("文献描述", by_doi["10.1234/oa"]["abstract_source"])
        self.assertEqual(by_doi["10.1234/web"]["abstract"], "Web abstract")
        self.assertEqual(by_doi["10.1234/web"]["abstract_source"], "开放 PDF")
        self.assertIn("Crossref 无摘要", by_doi["10.1234/web"]["errors"])
        self.assertIn("OpenAlex 已撤稿", by_doi["10.1234/retracted"]["errors"])
        # Existing abstracts are never overwritten.
        self.assertEqual(papers[0]["abstract"], "Existing abstract")
        self.assertEqual(papers[1]["abstract"], "")


class AbstractJobsPipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.owner = FakeOwner(Path(temp.name) / "lib.db")
        self.jobs = explore_abstracts.AbstractJobs(self.owner)
        self.config = {}

    def test_jobs_use_cache_sources_description_web_and_persist_per_paper(self):
        with self.owner.connection() as db:
            db.execute(
                """INSERT INTO explore_abstracts VALUES(?,?,?,?,?,?)""",
                (
                    "10.1234/cache",
                    "Cached abstract",
                    "Europe PMC",
                    "https://example.test/cache",
                    "2026-01-01",
                    "[]",
                ),
            )
        papers = [
            make_paper("10.1234/cache", "Cached", ""),
            make_paper("10.1234/oa", "OpenAIRE", ""),
            make_paper("10.1234/web", "Web", ""),
            make_paper("10.1234/retracted", "Epoxy retracted paper", ""),
            make_paper("10.1234/att.s001", "Supporting Information for Web", ""),
        ]
        for p in papers:
            p["key"] = p["doi"]
        metadata_calls = []
        epmc_calls = []
        openaire_calls = []
        web_calls = []

        def fake_lookup(batch, config):
            metadata_calls.append([p["doi"] for p in batch])
            return {
                "10.1234/oa": dict(abstract="", errors=[]),
                "10.1234/web": dict(
                    abstract="",
                    oa_pdf="https://example.test/open.pdf",
                    errors=["Crossref 查询失败"],
                ),
                "10.1234/retracted": dict(
                    abstract="", errors=["OpenAlex 已撤稿"]
                ),
            }

        def fake_epmc(dois):
            epmc_calls.append(list(dois))
            return {}

        def fake_openaire(dois):
            openaire_calls.append(list(dois))
            if "10.1234/oa" in dois:
                return {
                    "10.1234/oa": dict(
                        abstract="OpenAIRE description text.",
                        abstract_source="OpenAIRE · 文献描述",
                    )
                }
            return {}

        def fake_web(paper, oa_pdf):
            web_calls.append((paper["doi"], oa_pdf))
            return dict(
                abstract="Web abstract",
                abstract_source="开放 PDF",
                abstract_url=oa_pdf,
                errors=[],
            )

        with patch(
            "core.abstract_sources.lookup", side_effect=fake_lookup
        ), patch(
            "core.explore_abstracts.europe_pmc", side_effect=fake_epmc
        ), patch(
            "core.explore_abstracts.openaire", side_effect=fake_openaire
        ), patch("core.abstract_web.lookup", side_effect=fake_web):
            self.jobs.start(1, 1, papers, self.config)
            status = self.owner.wait_job(self.jobs)

        self.assertEqual(status["total"], 4)
        self.assertEqual(status["done"], 4)
        self.assertEqual(status["found"], 3)
        self.assertIn("补回 3 篇", status["message"])
        self.assertEqual(
            metadata_calls, [["10.1234/oa", "10.1234/web", "10.1234/retracted"]]
        )
        self.assertEqual(epmc_calls, [["10.1234/oa", "10.1234/web"]])
        self.assertEqual(openaire_calls, [["10.1234/oa", "10.1234/web"]])
        self.assertEqual(web_calls, [("10.1234/web", "https://example.test/open.pdf")])
        with self.owner.connection() as db:
            rows = {
                row["key"]: dict(row)
                for row in db.execute("SELECT * FROM explore_abstracts")
            }
        self.assertEqual(rows["10.1234/cache"]["original"], "Cached abstract")
        self.assertEqual(rows["10.1234/cache"]["source"], "Europe PMC")
        self.assertEqual(rows["10.1234/oa"]["original"], "OpenAIRE description text.")
        self.assertEqual(rows["10.1234/oa"]["source"], "OpenAIRE · 文献描述")
        self.assertEqual(rows["10.1234/web"]["original"], "Web abstract")
        self.assertEqual(rows["10.1234/web"]["source"], "开放 PDF")
        self.assertEqual(rows["10.1234/retracted"]["original"], "")
        self.assertIn("OpenAlex 已撤稿", rows["10.1234/retracted"]["errors"])
        self.assertNotIn("10.1234/att.s001", rows)

    def test_jobs_cancel_stops_further_sources_and_keeps_saved_progress(self):
        papers = [make_paper("10.1234/one", "One", "")]
        papers[0]["key"] = "10.1234/one"
        epmc = []
        openaire = []
        web = []

        def fake_lookup(batch, config):
            self.owner.stopped.set()
            return {
                "10.1234/one": dict(
                    abstract="Recovered before cancel",
                    abstract_source="Crossref",
                )
            }

        with patch(
            "core.abstract_sources.lookup", side_effect=fake_lookup
        ), patch(
            "core.explore_abstracts.europe_pmc",
            side_effect=lambda dois: epmc.append(list(dois)) or {},
        ), patch(
            "core.explore_abstracts.openaire",
            side_effect=lambda dois: openaire.append(list(dois)) or {},
        ), patch(
            "core.abstract_web.lookup",
            side_effect=lambda paper, oa: web.append(paper["doi"]) or {},
        ):
            self.jobs.start(1, 1, papers, self.config)
            status = self.owner.wait_job(self.jobs)

        self.assertFalse(status["running"])
        self.assertIn("中止", status["message"])
        self.assertEqual(status["done"], 1)
        self.assertEqual(status["found"], 1)
        self.assertEqual(epmc, [])
        self.assertEqual(openaire, [])
        self.assertEqual(web, [])
        with self.owner.connection() as db:
            row = db.execute(
                "SELECT original, source FROM explore_abstracts WHERE key=?",
                ("10.1234/one",),
            ).fetchone()
        self.assertEqual(row["original"], "Recovered before cancel")
        self.assertEqual(row["source"], "Crossref")


class AgentPipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "lib.db"
        self.db = Database(str(self.path))
        self.addCleanup(self.db.close)
        self.config = {
            "web": {"readonly": False},
            "llm": {
                "provider": "mock",
                "mock": {
                    "model": "mock-model",
                    "base_url": "http://localhost",
                    "api_key": "fake-key",
                },
            },
        }

    def test_agent_uses_shared_pipeline_description_basis_and_cache_reuse(self):
        rule = make_rule()
        pool = [
            make_paper(
                "10.5555/desc",
                "Epoxy description paper",
                "",
                score=8,
            ),
            make_paper("10.5555/web", "Epoxy web paper", "", score=7),
            make_paper(
                "10.5555/existing",
                "Epoxy existing paper",
                "Existing abstract evidence.",
                score=6,
            ),
            make_paper("10.5555/retracted", "Epoxy retracted paper", "", score=5),
            make_paper(
                "10.5555/att.s001",
                "Supporting Information for Epoxy",
                "",
                score=9,
            ),
        ]
        metadata_calls = []
        epmc_calls = []
        openaire_calls = []
        web_calls = []

        def fake_search(params):
            papers = copy.deepcopy(pool)
            return {
                "papers": papers,
                "pool": papers,
                "total": len(papers),
                "queries": [],
                "warnings": [],
            }

        def fake_lookup(batch, config):
            metadata_calls.append([p["doi"] for p in batch])
            return {
                "10.5555/desc": dict(abstract="", errors=[]),
                "10.5555/web": dict(
                    abstract="",
                    oa_pdf="https://example.test/paper.pdf",
                    errors=[],
                ),
                "10.5555/retracted": dict(
                    abstract="", errors=["OpenAlex 已撤稿"]
                ),
            }

        def fake_epmc(dois):
            epmc_calls.append(list(dois))
            return {}

        def fake_openaire(dois):
            openaire_calls.append(list(dois))
            if "10.5555/desc" in dois:
                return {
                    "10.5555/desc": dict(
                        abstract="Description evidence for epoxy diffusion.",
                        abstract_source="OpenAIRE · 文献描述",
                    )
                }
            return {}

        def fake_web(paper, oa_pdf):
            web_calls.append((paper["doi"], oa_pdf))
            return dict(
                abstract="Web evidence for epoxy diffusion.",
                abstract_source="开放 PDF",
                abstract_url=oa_pdf,
                errors=[],
            )

        def fake_complete(config, instruction, payload, limit=4096):
            if "candidates" in payload:
                items = []
                for candidate in payload["candidates"]:
                    title = candidate["title"]
                    if title == "Epoxy description paper":
                        items.append(
                            {
                                "id": candidate["id"],
                                "tier": "high",
                                "reason": "文献描述直接相关",
                                "evidence": "Description evidence",
                            }
                        )
                    elif title == "Epoxy web paper":
                        items.append(
                            {
                                "id": candidate["id"],
                                "tier": "high",
                                "reason": "开放 PDF 摘要相关",
                                "evidence": "Web evidence",
                            }
                        )
                    elif title == "Epoxy existing paper":
                        items.append(
                            {
                                "id": candidate["id"],
                                "tier": "high",
                                "reason": "原有摘要相关",
                                "evidence": "Existing abstract evidence",
                            }
                        )
                    else:
                        items.append(
                            {
                                "id": candidate["id"],
                                "tier": "uncertain",
                                "reason": "缺少摘要",
                                "evidence": "",
                            }
                        )
                return json.dumps(items, ensure_ascii=False)
            return json.dumps({"action": "finish", "reason": "完成"}, ensure_ascii=False)

        params = dict(
            mode="keyword",
            query="环氧树脂扩散",
            keywords="epoxy diffusion",
            extra_queries=[],
            sources=["openalex"],
            year_from=0,
            year_to=0,
            type="",
            limit=50,
            deep=False,
            journal_scope=None,
            agent=True,
            db_path=str(self.path),
        )
        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_ai._complete", side_effect=fake_complete), \
                patch("core.abstract_sources.lookup", side_effect=fake_lookup), \
                patch("core.explore_abstracts.europe_pmc", side_effect=fake_epmc), \
                patch("core.explore_abstracts.openaire", side_effect=fake_openaire), \
                patch("core.abstract_web.lookup", side_effect=fake_web):
            first = explore_agent.run(params, rule, self.config, str(self.path))
            self.assertEqual(
                metadata_calls, [["10.5555/desc", "10.5555/web", "10.5555/retracted"]]
            )
            self.assertEqual(epmc_calls, [["10.5555/desc", "10.5555/web"]])
            self.assertEqual(openaire_calls, [["10.5555/desc", "10.5555/web"]])
            self.assertEqual(
                web_calls, [("10.5555/web", "https://example.test/paper.pdf")]
            )
            papers = {p["doi"]: p for p in first["papers"]}
            self.assertNotIn("10.5555/att.s001", papers)
            self.assertEqual(
                papers["10.5555/desc"]["abstract_source"], "OpenAIRE · 文献描述"
            )
            self.assertEqual(papers["10.5555/desc"]["agent_basis"], "文献描述")
            self.assertEqual(papers["10.5555/web"]["abstract_source"], "开放 PDF")
            self.assertEqual(papers["10.5555/web"]["agent_basis"], "摘要")
            self.assertEqual(papers["10.5555/existing"]["agent_basis"], "摘要")
            self.assertEqual(papers["10.5555/retracted"]["agent_basis"], "仅标题")
            self.assertEqual(papers["10.5555/retracted"]["agent_tier"], "uncertain")
            self.assertEqual(first["agent"]["budget"]["abstract_lookups"], 1)
            self.assertNotIn("oa_pdf", papers["10.5555/web"])

            # Manual update reuses the local cache for every resolved/retracted
            # DOI; no metadata, public-source or web request is repeated.
            second = explore_agent.run(params, rule, self.config, str(self.path))
            self.assertEqual(
                metadata_calls, [["10.5555/desc", "10.5555/web", "10.5555/retracted"]]
            )
            self.assertEqual(epmc_calls, [["10.5555/desc", "10.5555/web"]])
            self.assertEqual(openaire_calls, [["10.5555/desc", "10.5555/web"]])
            self.assertEqual(
                web_calls, [("10.5555/web", "https://example.test/paper.pdf")]
            )
            again = {p["doi"]: p for p in second["papers"]}
            self.assertEqual(again["10.5555/desc"]["agent_basis"], "文献描述")
            self.assertEqual(again["10.5555/web"]["abstract_source"], "开放 PDF")
            self.assertEqual(again["10.5555/retracted"]["agent_basis"], "仅标题")

        with closing(sqlite3.connect(str(self.path))) as db:
            rows = {
                row[0]: row[1:]
                for row in db.execute(
                    "SELECT key, original, source, errors FROM explore_abstracts"
                )
            }
        self.assertEqual(rows["10.5555/desc"][0], "Description evidence for epoxy diffusion.")
        self.assertEqual(rows["10.5555/desc"][1], "OpenAIRE · 文献描述")
        self.assertEqual(rows["10.5555/web"][0], "Web evidence for epoxy diffusion.")
        self.assertEqual(rows["10.5555/web"][1], "开放 PDF")
        self.assertEqual(rows["10.5555/retracted"][0], "")
        self.assertIn("OpenAlex 已撤稿", rows["10.5555/retracted"][2])
        self.assertNotIn("10.5555/existing", rows)
        self.assertNotIn("10.5555/att.s001", rows)

    def test_agent_timeout_is_bounded_and_stops_queued_web_lookups(self):
        gate = threading.Event()
        started = []
        papers = [make_paper(f"10.5555/t{i}", f"Epoxy title {i}", "") for i in range(6)]

        def fake_lookup(batch, config):
            return {
                p["doi"]: dict(
                    abstract="",
                    oa_pdf=f"https://example.test/{p['doi'].split('/')[-1]}.pdf",
                    errors=[],
                )
                for p in batch
            }

        def fake_web(paper, oa_pdf):
            started.append(paper["doi"])
            gate.wait(1.0)
            return dict(
                abstract="Late abstract",
                abstract_source="开放 PDF",
                errors=[],
            )

        budget = explore_agent.Budget()
        warnings = []
        begin = time.monotonic()
        with patch("core.abstract_sources.lookup", side_effect=fake_lookup), \
                patch("core.explore_abstracts.europe_pmc", return_value={}), \
                patch("core.explore_abstracts.openaire", return_value={}), \
                patch("core.abstract_web.lookup", side_effect=fake_web), \
                patch("core.explore_agent.MAX_ABSTRACT_WORKERS", 1), \
                patch("core.explore_agent.MAX_ABSTRACT_WAIT", 0.15), \
                patch("core.explore_agent.MAX_ABSTRACT_WEB_WAIT", 0.15):
            explore_agent._enrich_abstracts(
                papers, self.config, budget, warnings, 1, db_path=str(self.path)
            )
        elapsed = time.monotonic() - begin
        self.assertLess(elapsed, 0.6)
        self.assertEqual(budget.abstract_lookups, 1)
        self.assertLessEqual(len(started), 1)
        self.assertTrue(all(p["abstract"] == "" for p in papers))
        self.assertTrue(any("超时" in w for w in warnings))
        gate.set()
        time.sleep(0.1)
        self.assertLessEqual(len(started), 1)


if __name__ == "__main__":
    unittest.main()
