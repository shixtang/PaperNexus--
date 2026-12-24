"""Offline regressions for paper identity, component DOIs and history warnings."""

import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import explore_agent, explore_identity, explore_search
from core.db import Database
from core.explorer import Explorer


def openalex_work(i, title, doi=None, year=2023, **extra):
    item = dict(
        id=f"https://openalex.org/W{i}",
        doi=f"https://doi.org/{doi or f'10.5555/w{i}'}",
        title=title,
        publication_year=year,
        primary_location={"source": {"display_name": "Journal A", "issn": []}},
        referenced_works=[],
        related_works=[],
        type="article",
    )
    item.update(extra)
    return item


def crossref_item(doi, title, **extra):
    item = dict(
        DOI=doi,
        title=[title],
        type="journal-article",
        **{"container-title": ["Macromolecules"]},
        issued={"date-parts": [[2026, 1, 1]]},
        author=[],
    )
    item.update(extra)
    return item


class ComponentIdentityTests(unittest.TestCase):
    def test_component_reuses_parent_already_in_pool(self):
        parent = crossref_item(
            "10.1021/acs.macromol.6c00072",
            "Main polymer article",
            abstract="<p>Main abstract</p>",
        )
        component = crossref_item(
            "10.1021/acs.macromol.6c00072.s001",
            "Supporting Information for Main polymer article",
            abstract="<p>SI abstract</p>",
            relation={
                "is-component-of": [
                    {
                        "id": "10.1021/acs.macromol.6c00072",
                        "id-type": "doi",
                        "asserted-by": "publisher",
                    }
                ]
            },
        )
        with patch(
            "core.explore_search._get",
            return_value={"message": {"items": [parent, component]}},
        ) as get:
            result = explore_search.search(
                dict(query="polymer", sources=["crossref"])
            )
        self.assertEqual(get.call_count, 1)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["papers"][0]["doi"], "10.1021/acs.macromol.6c00072")
        self.assertEqual(result["papers"][0]["title"], "Main polymer article")
        self.assertEqual(result["papers"][0]["abstract"], "Main abstract")
        self.assertNotIn(".s001", str(result))
        self.assertNotIn("_is_component", result["papers"][0])
        self.assertNotIn("_parent_doi", result["papers"][0])

    def test_component_missing_parent_is_fetched_by_explicit_relation_doi(self):
        parent = crossref_item(
            "10.1021/acs.macromol.6c00072",
            "Main polymer article",
            abstract="<p>Main abstract</p>",
        )
        component = crossref_item(
            "10.1021/acs.macromol.6c00072.s001",
            "Supporting Information",
            relation={
                "is-component-of": {
                    "id": "https://doi.org/10.1021/acs.macromol.6c00072",
                    "id-type": "doi",
                }
            },
        )
        with patch(
            "core.explore_search._get",
            side_effect=[
                {"message": {"items": [component]}},
                {"message": parent},
            ],
        ) as get:
            result = explore_search.search(
                dict(query="polymer", sources=["crossref"])
            )
        self.assertEqual(get.call_count, 2)
        self.assertEqual(
            get.call_args_list[1].args[1], "/10.1021/acs.macromol.6c00072"
        )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["papers"][0]["doi"], "10.1021/acs.macromol.6c00072")

    def test_component_parent_fetch_failure_skips_without_guessing(self):
        component = crossref_item(
            "10.1021/acs.macromol.6c00072.s001",
            "Supporting Information",
            relation={
                "is-component-of": [
                    {"id": "10.1021/acs.macromol.6c00072", "id-type": "doi"}
                ]
            },
        )
        with patch(
            "core.explore_search._get",
            side_effect=[
                {"message": {"items": [component]}},
                ValueError("HTTP 404"),
            ],
        ) as get:
            result = explore_search.search(
                dict(query="polymer", sources=["crossref"])
            )
        self.assertEqual(get.call_count, 2)
        self.assertEqual(
            get.call_args_list[1].args[1], "/10.1021/acs.macromol.6c00072"
        )
        self.assertEqual(result["papers"], [])
        self.assertEqual(result["total"], 0)

    def test_component_without_relation_never_guesses_parent(self):
        component = crossref_item(
            "10.1021/acs.macromol.6c00072.s001", "Supporting Information"
        )
        with patch(
            "core.explore_search._get",
            return_value={"message": {"items": [component]}},
        ) as get:
            result = explore_search.search(
                dict(query="polymer", sources=["crossref"])
            )
        self.assertEqual(get.call_count, 1)
        self.assertEqual(result["papers"], [])

    def test_component_parent_lookup_is_bounded(self):
        items = [
            crossref_item(
                f"10.5555/comp{i}.s001",
                f"Supporting Information {i}",
                relation={
                    "is-component-of": [
                        {"id": f"10.5555/parent{i}", "id-type": "doi"}
                    ]
                },
            )
            for i in range(explore_search._MAX_COMPONENT_LOOKUPS + 2)
        ]
        with patch(
            "core.explore_search._get",
            side_effect=[{"message": {"items": items}}]
            + [ValueError("HTTP 404")] * explore_search._MAX_COMPONENT_LOOKUPS,
        ) as get:
            result = explore_search.search(
                dict(query="polymer", sources=["crossref"])
            )
        self.assertEqual(
            get.call_count, 1 + explore_search._MAX_COMPONENT_LOOKUPS
        )
        self.assertEqual(result["papers"], [])
        self.assertIn("回查达到上限", " ".join(result["warnings"]))

    def test_component_parent_ambiguity_does_not_guess(self):
        item = {
            "relation": {
                "is-component-of": [
                    {"id": "10.5555/parent1", "id-type": "doi"},
                    {"id": "10.5555/parent2", "id-type": "doi"},
                ]
            }
        }
        self.assertTrue(explore_identity.is_component_item(item))
        self.assertEqual(explore_identity.component_parent(item), "")

    def test_same_title_different_doi_not_merged(self):
        works = [
            openalex_work(1, "Polymer diffusion in networks", doi="10.5555/a"),
            openalex_work(2, "Polymer diffusion in networks", doi="10.5555/b"),
        ]
        with patch(
            "core.explore_search._get", return_value={"results": works}
        ):
            result = explore_search.search(
                dict(query="polymer", sources=["openalex"])
            )
        self.assertEqual(result["total"], 2)
        self.assertEqual(
            {p["doi"] for p in result["papers"]},
            {"10.5555/a", "10.5555/b"},
        )

    def test_excludes_attachments_and_conservative_notices_only(self):
        titles = [
            "Supporting Information for Polymer A",
            "Figure S1. Additional spectra",
            "Retraction: Polymer paper",
            "Erratum to: Polymer paper",
            "Editorial: Polymer research",
            "Abstracts from the 2026 Polymer Meeting",
            "Correction mechanisms in polymer networks",
            "Editorial policies and peer review",
            "Normal polymer paper",
        ]
        works = [openalex_work(i, title) for i, title in enumerate(titles)]
        works.append(openalex_work(99, "Component record", type="component"))
        with patch(
            "core.explore_search._get", return_value={"results": works}
        ):
            result = explore_search.search(
                dict(query="polymer", sources=["openalex"])
            )
        kept = {p["title"] for p in result["papers"]}
        self.assertEqual(
            kept,
            {
                "Correction mechanisms in polymer networks",
                "Editorial policies and peer review",
                "Normal polymer paper",
            },
        )
        self.assertEqual(
            explore_identity.identity_warning(
                dict(doi="10.1021/acs.macromol.6c00072.s001", title="Extra")
            ),
            explore_identity.identity_warning(dict(title="Supporting Information")),
        )
        self.assertTrue(
            explore_identity.identity_warning(dict(title="Supporting Information"))
        )
        self.assertEqual(
            explore_identity.identity_warning(dict(title="Normal polymer paper")), ""
        )


class AgentIdentityTests(unittest.TestCase):
    def test_agent_keeps_same_title_different_doi_and_filters_attachments(self):
        rule = dict(
            queries=["polymer diffusion"],
            concepts=[dict(label="聚合物", terms=["polymer"])],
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
        papers = [
            dict(
                doi="10.5555/a",
                title="Polymer diffusion in networks",
                abstract="Polymer diffusion evidence.",
                year=2023,
                journal="Journal A",
                type="article",
                score=8,
                sources=["openalex"],
            ),
            dict(
                doi="10.5555/b",
                title="Polymer diffusion in networks",
                abstract="Polymer diffusion evidence.",
                year=2023,
                journal="Journal A",
                type="article",
                score=7,
                sources=["openalex"],
            ),
            dict(
                doi="10.5555/a.s001",
                title="Supporting Information for Polymer diffusion in networks",
                abstract="Polymer diffusion evidence.",
                year=2023,
                journal="Journal A",
                type="article",
                score=9,
                sources=["openalex"],
            ),
        ]
        fake_result = dict(
            papers=copy.deepcopy(papers),
            pool=copy.deepcopy(papers),
            total=len(papers),
            queries=[],
            warnings=[],
        )
        config = {
            "llm": {
                "provider": "mock",
                "mock": {"model": "mock-model", "base_url": "http://localhost", "api_key": "fake"},
            }
        }

        def fake_complete(config, instruction, payload, limit=4096):
            if "candidates" in payload:
                return json.dumps(
                    [
                        {
                            "id": candidate["id"],
                            "tier": "high",
                            "reason": "直接相关",
                            "evidence": "Polymer diffusion evidence.",
                        }
                        for candidate in payload["candidates"]
                    ],
                    ensure_ascii=False,
                )
            return json.dumps({"action": "finish", "reason": "完成"}, ensure_ascii=False)

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "lib.db"
            params = dict(
                mode="keyword",
                query="polymer diffusion",
                keywords="polymer diffusion",
                extra_queries=[],
                limit=10,
                sources=["openalex"],
                year_from=0,
                year_to=0,
                type="",
                agent=True,
            )
            with patch("core.explore_search.search", return_value=fake_result), patch(
                "core.explore_ai._complete", side_effect=fake_complete
            ), patch("core.abstract_sources.lookup") as lookup, patch(
                "core.explore_abstracts.europe_pmc", return_value={}
            ) as epmc, patch(
                "core.explore_abstracts.openaire", return_value={}
            ) as openaire, patch("core.abstract_web.lookup") as web_lookup:
                result = explore_agent.run(params, rule, config, str(path))
            lookup.assert_not_called()
            epmc.assert_not_called()
            openaire.assert_not_called()
            web_lookup.assert_not_called()
        self.assertEqual(
            {p["doi"] for p in result["papers"]},
            {"10.5555/a", "10.5555/b"},
        )
        self.assertNotIn(".s001", str(result["papers"]))


class HistoricalIdentityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "lib.db"
        self.ctx = SimpleNamespace(
            db_path=self.path,
            db=Database(str(self.path)),
            api_token="test",
            config={
                "web": {"readonly": False},
                "llm": {
                    "provider": "mock",
                    "mock": {"model": "mock-model", "base_url": "http://localhost", "api_key": "fake"},
                },
            },
        )
        self.addCleanup(self.ctx.db.close)
        self.explorer = Explorer(self.ctx)

    def wait(self, eid, version=None):
        for _ in range(500):
            detail = self.explorer.read(eid)
            if detail["item"]["status"] != "running" and (
                version is None or detail["version"] >= version
            ):
                return detail
            time.sleep(0.01)
        self.fail("exploration stalled")

    def test_old_attachment_has_warning_blocks_save_and_update_revalidates(self):
        paper = dict(
            doi="10.1234/test",
            title="Normal paper",
            abstract="Abstract",
            score=8,
            year=2020,
        )
        with patch(
            "core.explore_search.search",
            return_value={"papers": [paper], "total": 1, "queries": [], "warnings": []},
        ):
            eid = self.explorer.launch(dict(mode="keyword", query="polymer"))["id"]
            self.wait(eid, 1)
        with self.explorer.connection() as db:
            row = db.execute(
                "SELECT key,paper FROM explore_hits WHERE eid=? AND version=1",
                (eid,),
            ).fetchone()
            old_key = row["key"]
            stored = json.loads(row["paper"])
            stored.update(
                doi="10.1021/acs.macromol.6c00072.s001",
                title="Supporting Information for Normal paper",
                type="component",
            )
            db.execute(
                "UPDATE explore_hits SET paper=? WHERE eid=? AND version=1 AND key=?",
                (json.dumps(stored, ensure_ascii=False), eid, old_key),
            )
        old = self.explorer.read(eid, 1)["papers"][0]
        self.assertIn("identity_warning", old)
        self.assertIn("附件", old["identity_warning"])
        for action in ("save", "zotero"):
            with self.assertRaisesRegex(ValueError, "附件|非研究性"):
                self.explorer.post(
                    dict(action=action, id=eid, version=1, keys=[old_key])
                )
        with self.explorer.connection() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM articles").fetchone()[0], 0
            )
        parent = dict(
            doi="10.1021/acs.macromol.6c00072",
            title="Main polymer article",
            abstract="Main abstract",
            score=8,
            year=2026,
        )
        with patch(
            "core.explore_search.search",
            return_value={"papers": [parent], "total": 1, "queries": [], "warnings": []},
        ):
            self.explorer.launch({}, eid)
            updated = self.wait(eid, 2)
        self.assertEqual(updated["version"], 2)
        self.assertEqual(updated["papers"][0]["doi"], parent["doi"])
        self.assertNotIn("identity_warning", updated["papers"][0])
        old_again = self.explorer.read(eid, 1)["papers"][0]
        self.assertEqual(old_again["doi"], "10.1021/acs.macromol.6c00072.s001")
        self.assertIn("identity_warning", old_again)


if __name__ == "__main__":
    unittest.main()
