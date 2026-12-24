"""Offline journal catalog API tests: temporary catalog/DB, mocked URLs."""
from __future__ import annotations

import gzip
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote

from core import journal_catalog
from core.db import Database


def _write_catalog(path: Path) -> None:
    rows = [
        ["Journal of Porous Adsorption", ["1234-5678", "8765-4321"], "TestPub",
         "Science: Chemistry: Physical and theoretical chemistry",
         "metal-organic framework, adsorption, separation, porous materials"],
        ["Computer Science Review", ["1111-2222"], "ACM",
         "Science: Mathematics: Instruments and computers: Electronic computers. Computer science",
         "machine learning, artificial intelligence, software"],
        ["Journal of Agriculture", ["2222-3333"], "Agri",
         "Agriculture: Agronomy", "crops, soil, irrigation"],
        ["Social Studies", ["3333-4444"], "Soc",
         "Social Sciences: Sociology", "sociology, politics"],
        ["Medical Journal", ["4444-5555"], "Med",
         "Medicine: Public health", "clinical, public health"],
        ["Physics Letters", ["5555-6666"], "Phys",
         "Science: Physics", "quantum, optics"],
        ["Chemistry Letters", ["6666-7777"], "Chem",
         "Science: Chemistry: Organic chemistry", "catalysis, synthesis"],
    ]
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(rows, handle, ensure_ascii=False)


class JournalCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.catalog_path = root / "doaj_catalog.json.gz"
        _write_catalog(self.catalog_path)
        self.db_path = root / "test.db"
        (root / "cas2025.csv").write_text(
            "name,issn,if,quartile,cas,top\n"
            "Journal of Porous Adsorption,8765-4321,12.5,Q1,1,1\n"
            "CAS Only Materials,9999-8888,5.0,Q2,2,\n",
            encoding="utf-8",
        )
        (root / "scu-ranks.json").write_text(json.dumps({
            "version": "test",
            "records": [dict(
                name="Journal of Porous Adsorption", abbrs=[], issns=["1234-5678"],
                scu=dict(grade="A-", field="化学", page=1),
            )],
        }, ensure_ascii=False), encoding="utf-8")
        self._old_catalog = journal_catalog.CATALOG_PATH
        journal_catalog.CATALOG_PATH = self.catalog_path
        journal_catalog.clear_cache()
        self.addCleanup(self._restore_catalog)
        self.db = Database(str(self.db_path))
        self.addCleanup(self.db.close)
        self.ctx = SimpleNamespace(
            db=self.db, db_path=self.db_path,
            config={"research_topics": ["MOF吸附分离"]},
        )

    def _restore_catalog(self):
        journal_catalog.CATALOG_PATH = self._old_catalog
        journal_catalog.clear_cache()

    def test_catalog_enrichment_search_filter_and_pagination(self):
        page = journal_catalog.query_catalog(self.ctx, {"q": "吸附", "size": "2"})
        self.assertEqual(page["catalog_count"], 8)
        self.assertEqual(page["page"], 1)
        self.assertEqual(page["size"], 2)
        self.assertGreaterEqual(len(page["fields"]), 15)
        for required in ("材料", "化学", "计算机", "物理", "医学", "农学", "社科"):
            self.assertIn(required, page["fields"])

        item = next(i for i in page["items"] if i["id"] == "1234-5678")
        self.assertEqual(item["issns"], ["1234-5678", "8765-4321"])
        self.assertEqual(item["cas_zone"], 1)
        self.assertEqual(item["jcr"], "Q1")
        self.assertEqual(item["scu_grade"], "A-")
        self.assertEqual(item["impact_factor"], 12.5)
        self.assertEqual(item["origin"], "doaj")
        self.assertIn(item["field"], ("材料", "化学"))
        self.assertIn("MOF吸附分离", item["reason"])

        cas_only = journal_catalog.query_catalog(self.ctx, {"q": "9999-8888"})
        self.assertEqual(cas_only["total"], 1)
        self.assertEqual(cas_only["items"][0]["origin"], "cas2025")
        self.assertEqual(cas_only["items"][0]["cas_zone"], 2)

        self.assertEqual(journal_catalog.query_catalog(self.ctx, {"cas": "2"})["total"], 1)
        self.assertEqual(journal_catalog.query_catalog(self.ctx, {"jcr": "q1"})["total"], 1)
        self.assertEqual(journal_catalog.query_catalog(self.ctx, {"scu": "a-"})["total"], 1)
        self.assertEqual(journal_catalog.query_catalog(self.ctx, {"min_if": "10"})["total"], 1)
        self.assertEqual(
            journal_catalog.query_catalog(self.ctx, {"publisher": "testpub"})["total"], 1
        )
        materials = journal_catalog.query_catalog(self.ctx, {"field": "材料"})
        self.assertIn("1234-5678", {i["id"] for i in materials["items"]})
        computer = journal_catalog.query_catalog(self.ctx, {"q": "计算机"})
        self.assertIn("1111-2222", {i["id"] for i in computer["items"]})

        page2 = journal_catalog.query_catalog(self.ctx, {"page": "2", "size": "3"})
        self.assertEqual(page2["total"], 8)
        self.assertEqual(len(page2["items"]), 3)
        with self.assertRaises(journal_catalog.CatalogError):
            journal_catalog.query_catalog(self.ctx, {"page": "0"})
        with self.assertRaises(journal_catalog.CatalogError):
            journal_catalog.query_catalog(self.ctx, {"min_if": "abc"})

    def test_recommended_matches_research_topics_with_reason(self):
        result = journal_catalog.query_catalog(self.ctx, {"recommended": "1"})
        self.assertGreaterEqual(result["total"], 1)
        item = next(i for i in result["items"] if i["id"] == "1234-5678")
        self.assertIn("MOF吸附分离", item["reason"])
        self.assertIn("adsorption", item["reason"].lower())
        self.assertTrue(all(i["reason"] for i in result["items"]))

    def test_subscription_dedup_and_batch_validation(self):
        self.db.add_journal(name="Journal of Porous Adsorption", rss="https://old/disabled",
                            enabled=False)
        self.db.add_journal(name="Alias Name", rss="https://api.crossref.org/journals/1111-2222/works",
                            source_type="crossref", query="1111-2222")
        self.db.add_journal(name="OA Alias", rss="https://api.openalex.org/works?filter=x",
                            source_type="openalex", query="filter:locations.source.issn:2222-3333")
        before = len(self.db.list_journals())

        item = next(i for i in journal_catalog.query_catalog(
            self.ctx, {"q": "1234-5678"})["items"] if i["id"] == "1234-5678")
        self.assertTrue(item["subscribed"])
        self.assertFalse(item["enabled"])
        unsub = journal_catalog.query_catalog(self.ctx, {"unsubscribed": "1"})
        self.assertNotIn("1234-5678", {i["id"] for i in unsub["items"]})

        payload, code = journal_catalog.subscribe(
            self.ctx, {"channel": "crossref", "ids": ["1234-5678", "1111-2222", "2222-3333"]})
        self.assertEqual(code, 200)
        self.assertEqual(payload, {"ok": True, "added": 0, "skipped": 3})
        self.assertEqual(len(self.db.list_journals()), before)

        # Validation is all-or-nothing: the valid first id is not written.
        with self.assertRaises(journal_catalog.CatalogError):
            journal_catalog.subscribe(
                self.ctx, {"channel": "crossref", "ids": ["4444-5555", "0000-0000"]})
        self.assertEqual(len(self.db.list_journals()), before)

        payload, code = journal_catalog.subscribe(
            self.ctx, {"channel": "crossref", "ids": ["4444-5555"]})
        self.assertEqual((payload["added"], payload["skipped"]), (1, 0))
        payload, code = journal_catalog.subscribe(
            self.ctx, {"channel": "openalex", "ids": ["5555-6666"]})
        self.assertEqual((payload["added"], payload["skipped"]), (1, 0))
        rows = {j["name"]: j for j in self.db.list_journals()}
        self.assertEqual(rows["Medical Journal"]["source_type"], "crossref")
        self.assertEqual(rows["Medical Journal"]["query"], "4444-5555")
        self.assertEqual(
            rows["Physics Letters"]["query"], "filter:locations.source.issn:5555-6666"
        )
        self.assertIn("api.openalex.org", rows["Physics Letters"]["rss"])
        payload, code = journal_catalog.subscribe(
            self.ctx, {"channel": "openalex", "ids": ["5555-6666"]})
        self.assertEqual((payload["added"], payload["skipped"]), (0, 1))

        for bad in (
            {"channel": "crossref", "ids": []},
            {"channel": "crossref", "ids": ["bad"]},
            {"channel": "crossref", "ids": [str(i) for i in range(51)]},
            {"channel": "unknown", "ids": ["4444-5555"]},
        ):
            with self.assertRaises(journal_catalog.CatalogError):
                journal_catalog.subscribe(self.ctx, bad)

    def test_keyword_channels_use_canonical_url_and_europepmc_storage(self):
        original_canonical = journal_catalog.presets.canonical_url

        def fake_url(item):
            if item["source_type"] == "europepmc":
                return "https://europepmc.example/search?query=" + quote(item["query"])
            return original_canonical(item)

        with mock.patch.object(journal_catalog.presets, "canonical_url", side_effect=fake_url):
            for channel in ("europepmc", "pubmed", "biorxiv", "medrxiv"):
                payload, code = journal_catalog.subscribe(
                    self.ctx, {"channel": channel, "keyword": "MOF Adsorption"})
                self.assertEqual(code, 200)
                self.assertEqual(payload, {"ok": True, "added": 1, "skipped": 0})
                row = next(j for j in self.db.list_journals()
                           if j["query"] == f"{channel}:MOF Adsorption")
                self.assertEqual(row["source_type"], "europepmc")
                self.assertTrue(row["rss"].startswith("https://europepmc.example/search?query="))
            payload, _ = journal_catalog.subscribe(
                self.ctx, {"channel": "pubmed", "keyword": "MOF Adsorption"})
            self.assertEqual(payload, {"ok": True, "added": 0, "skipped": 1})

            payload, code = journal_catalog.subscribe(
                self.ctx, {"channel": "arxiv", "keyword": "MOF Adsorption"})
            self.assertEqual((payload["added"], payload["skipped"]), (1, 0))
            arxiv = next(j for j in self.db.list_journals() if j["source_type"] == "arxiv")
            self.assertEqual(arxiv["query"], 'all:"MOF Adsorption"')
            self.assertIn("export.arxiv.org/api/query", arxiv["rss"])
            journal_catalog.subscribe(self.ctx, {"channel": "chemrxiv", "keyword": "catalysis"})
            chem = next(j for j in self.db.list_journals() if j["publisher"] == "ChemRxiv")
            self.assertEqual(chem["source_type"], "openalex")
            self.assertEqual(chem["query"], "filter:locations.source.id:S4393918830,title_and_abstract.search:catalysis")

        for bad in (
            {"channel": "chemrxiv", "keyword": "abc,year:2020"},
            {"channel": "pubmed", "keyword": ""},
            {"channel": "arxiv", "keyword": "   "},
            {"channel": "arxiv", "keyword": 123},
            {"channel": "pubmed", "ids": ["4444-5555"]},
        ):
            with self.assertRaises(journal_catalog.CatalogError):
                journal_catalog.subscribe(self.ctx, bad)


if __name__ == "__main__":
    unittest.main()
