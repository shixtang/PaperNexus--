"""Offline tests for smart chemistry preview and chunked batch subscription."""
from __future__ import annotations

import gzip
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core import journal_catalog
from core.db import Database


def _build_rows() -> list[list[object]]:
    rows: list[list[object]] = [
        ["Journal of Strong Chemistry", ["1000-0001", "1000-0099"], "TestPub",
         "Science: Chemistry: Organic chemistry", "catalysis, synthesis"],
        ["Chem Catalysis Today", ["1000-0002"], "TestPub",
         "Science: Chemistry: Physical chemistry", "catalysis, electrochemistry"],
        ["Electrochemistry Reviews", ["1000-0003"], "TestPub",
         "Science: Chemistry", "electrochemistry"],
        ["Chemical Science Advances", ["1000-0004"], "TestPub",
         "Science: General", "chemical science"],
        ["Angewandte Chemie", ["1000-0005"], "TestPub", "", ""],
        ["ACS Catalysis", ["1000-0006"], "TestPub", "Science: Chemistry", "catalysis"],
        # Ambiguous broad "molecular" / bare "chemical" must not qualify alone.
        ["Journal of Molecular Biology", ["2000-0001"], "BioPub",
         "Science: Biology: Molecular biology", "molecular, molecular biology"],
        ["Molecular Medicine Reports", ["2000-0002"], "MedPub",
         "Medicine: Medicine (General)", "molecular, clinical"],
        ["Chemical Engineering Journal", ["2000-0003"], "EngPub",
         "Engineering: Chemical engineering", "chemical engineering, process engineering"],
        ["Journal of Molecular Materials", ["2000-0004"], "MatPub",
         "Materials Science", "molecular, materials"],
        ["Physics Letters", ["2000-0005"], "PhysPub",
         "Science: Physics", "quantum, optics"],
    ]
    for i in range(120):
        rows.append([
            f"Bulk Chemistry Journal {i:03d}", [f"3000-{i:04d}"], "BulkPub",
            "Science: Chemistry: Analytical chemistry", "analytical chemistry, catalysis",
        ])
    return rows


def _write_cas(path: Path) -> None:
    lines = ["name,issn,if,quartile,cas,top"]
    strong = [
        ("Journal of Strong Chemistry", "1000-0099", 15.0, "Q1", 1),
        ("Chem Catalysis Today", "1000-0002", 8.0, "Q2", 2),
        ("Electrochemistry Reviews", "1000-0003", 3.0, "Q3", 3),
        ("Chemical Science Advances", "1000-0004", 10.0, "Q1", 1),
        ("Angewandte Chemie", "1000-0005", 12.0, "Q1", 1),
        ("ACS Catalysis", "1000-0006", 9.0, "Q2", 2),
    ]
    for name, issn, ifv, jcr, zone in strong:
        lines.append(f"{name},{issn},{ifv},{jcr},{zone},")
    for i in range(120):
        zone = 1 if i % 3 == 0 else (2 if i % 3 == 1 else 3)
        ifv = 2.0 + (i % 12)
        lines.append(f"Bulk Chemistry Journal {i:03d},3000-{i:04d},{ifv},Q2,{zone},")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class JournalSmartSubscribeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.catalog_path = root / "doaj_catalog.json.gz"
        with gzip.open(self.catalog_path, "wt", encoding="utf-8") as handle:
            json.dump(_build_rows(), handle, ensure_ascii=False)
        self.db_path = root / "test.db"
        _write_cas(root / "cas2025.csv")
        self._old_catalog = journal_catalog.CATALOG_PATH
        journal_catalog.CATALOG_PATH = self.catalog_path
        journal_catalog.clear_cache()
        self.addCleanup(self._restore_catalog)
        self.db = Database(str(self.db_path))
        self.addCleanup(self.db.close)
        self.ctx = SimpleNamespace(
            db=self.db,
            db_path=self.db_path,
            config={"research_topics": ["MOF吸附分离"]},
        )

    def _restore_catalog(self):
        journal_catalog.CATALOG_PATH = self._old_catalog
        journal_catalog.clear_cache()

    def test_smart_chemistry_match_is_explicit_and_transparent(self):
        result = journal_catalog.query_catalog(
            self.ctx, {"smart": "chemistry", "preview": "1"}
        )
        by_name = {item["name"]: item for item in result["items"]}
        for name in (
            "Journal of Strong Chemistry", "Chem Catalysis Today",
            "Electrochemistry Reviews", "Chemical Science Advances",
            "Angewandte Chemie", "ACS Catalysis",
        ):
            self.assertIn(name, by_name)
            self.assertIn("化学高匹配", by_name[name]["match_reason"])
            self.assertTrue(by_name[name]["match_reason"])
        for name in (
            "Journal of Molecular Biology", "Molecular Medicine Reports",
            "Chemical Engineering Journal", "Journal of Molecular Materials",
            "Physics Letters",
        ):
            self.assertNotIn(name, by_name)
        self.assertEqual(result["total"], 126)
        self.assertEqual(len(result["items"]), 126)

        # Saved interests are neither required nor allowed to alter the match set.
        self.ctx.config["research_topics"] = []
        empty_topics = journal_catalog.query_catalog(
            self.ctx, {"smart": "chemistry", "preview": "1"}
        )
        self.assertEqual(
            {item["id"] for item in empty_topics["items"]},
            {item["id"] for item in result["items"]},
        )
        self.ctx.config["research_topics"] = ["catalysis"]
        with_interest = journal_catalog.query_catalog(
            self.ctx, {"smart": "chemistry", "preview": "1"}
        )
        self.assertEqual(
            {item["id"] for item in with_interest["items"]},
            {item["id"] for item in result["items"]},
        )
        self.assertTrue(any(item["reason"] for item in with_interest["items"]))

        with self.assertRaises(journal_catalog.CatalogError):
            journal_catalog.query_catalog(self.ctx, {"smart": "biology"})

    def test_preview_skips_subscribed_disabled_and_never_writes(self):
        disabled_id = self.db.add_journal(
            name="Disabled Alias",
            rss="https://api.crossref.org/journals/1000-0099/works",
            source_type="crossref", query="1000-0099", enabled=False,
        )
        self.db.add_journal(
            name="Enabled Alias",
            rss="https://api.openalex.org/works?filter=locations.source.issn:1000-0002",
            source_type="openalex",
            query="filter:locations.source.issn:1000-0002", enabled=True,
        )
        before = len(self.db.list_journals())
        with mock.patch.object(
            self.db, "add_journal", side_effect=AssertionError("preview must not write")
        ):
            result = journal_catalog.query_catalog(
                self.ctx, {"smart": "chemistry", "preview": "1"}
            )
        self.assertEqual(len(self.db.list_journals()), before)
        self.assertTrue(result["preview"])
        self.assertEqual(result["total"], 126)
        self.assertEqual(len(result["items"]), 126)
        self.assertEqual(result["skipped"], 2)
        self.assertEqual(result["skipped_disabled"], 1)
        self.assertEqual(result["eligible"], 124)
        strong = next(item for item in result["items"] if item["id"] == "1000-0001")
        self.assertTrue(strong["subscribed"])
        self.assertFalse(strong["enabled"])
        catalysis = next(item for item in result["items"] if item["id"] == "1000-0002")
        self.assertTrue(catalysis["subscribed"])
        self.assertTrue(catalysis["enabled"])
        disabled_row = next(j for j in self.db.list_journals() if j["id"] == disabled_id)
        self.assertFalse(disabled_row["enabled"])

        self.ctx.config["web"] = {"readonly": True}
        readonly = journal_catalog.query_catalog(
            self.ctx, {"smart": "chemistry", "preview": "1"}
        )
        self.assertTrue(readonly["readonly"])
        self.assertEqual(len(self.db.list_journals()), before)

    def test_smart_preview_cas_and_min_if_filters(self):
        all_result = journal_catalog.query_catalog(
            self.ctx, {"smart": "chemistry", "preview": "1"}
        )
        cas1 = journal_catalog.query_catalog(
            self.ctx, {"smart": "chemistry", "preview": "1", "cas": "1"}
        )
        self.assertEqual(cas1["total"], 43)
        self.assertTrue(all(item["cas_zone"] == 1 for item in cas1["items"]))
        cas12 = journal_catalog.query_catalog(
            self.ctx, {"smart": "chemistry", "preview": "1", "cas": "1,2"}
        )
        self.assertEqual(cas12["total"], 85)
        self.assertTrue(all(item["cas_zone"] in (1, 2) for item in cas12["items"]))
        min_if = journal_catalog.query_catalog(
            self.ctx, {"smart": "chemistry", "preview": "1", "min_if": "10"}
        )
        self.assertEqual(min_if["total"], 43)
        self.assertTrue(all(
            item["impact_factor"] is not None and item["impact_factor"] >= 10
            for item in min_if["items"]
        ))
        combined = journal_catalog.query_catalog(
            self.ctx,
            {"smart": "chemistry", "preview": "1", "cas": "1,2", "min_if": "10"},
        )
        self.assertEqual(combined["total"], 23)
        self.assertTrue(all(
            item["cas_zone"] in (1, 2) and item["impact_factor"] >= 10
            for item in combined["items"]
        ))
        self.assertLess(combined["total"], cas12["total"])
        self.assertLess(combined["total"], min_if["total"])
        self.assertLess(combined["total"], all_result["total"])

    def test_filtered_preview_returns_all_pages_without_cutoff(self):
        result = journal_catalog.query_catalog(
            self.ctx, {"field": "化学", "preview": "1", "page": "2", "size": "20"}
        )
        self.assertTrue(result["preview"])
        self.assertEqual(result["page"], 1)
        self.assertGreater(result["total"], 100)
        self.assertEqual(len(result["items"]), result["total"])
        self.assertTrue(all("化学" in item["field"] or item["field"] for item in result["items"]))

    def test_chunked_subscribe_over_50_skips_disabled_across_issns(self):
        disabled_id = self.db.add_journal(
            name="Disabled Alias",
            rss="https://api.crossref.org/journals/1000-0099/works",
            source_type="crossref", query="1000-0099", enabled=False,
        )
        preview = journal_catalog.query_catalog(
            self.ctx, {"smart": "chemistry", "preview": "1"}
        )
        eligible_ids = [
            item["id"] for item in preview["items"] if not item["subscribed"]
        ]
        self.assertGreater(len(eligible_ids), 50)
        added_total = 0
        skipped_total = 0
        calls = 0
        for start in range(0, len(eligible_ids), 50):
            chunk = eligible_ids[start:start + 50]
            self.assertLessEqual(len(chunk), 50)
            payload, code = journal_catalog.subscribe(
                self.ctx, {"channel": "crossref", "ids": chunk}
            )
            calls += 1
            self.assertEqual(code, 200)
            added_total += payload["added"]
            skipped_total += payload["skipped"]
        self.assertGreater(calls, 1)
        self.assertEqual(added_total, len(eligible_ids))
        self.assertEqual(skipped_total, 0)

        disabled_row = next(j for j in self.db.list_journals() if j["id"] == disabled_id)
        self.assertFalse(disabled_row["enabled"])
        payload, code = journal_catalog.subscribe(
            self.ctx, {"channel": "crossref", "ids": ["1000-0001"]}
        )
        self.assertEqual(code, 200)
        self.assertEqual((payload["added"], payload["skipped"]), (0, 1))
        disabled_row = next(j for j in self.db.list_journals() if j["id"] == disabled_id)
        self.assertFalse(disabled_row["enabled"])

        after = journal_catalog.query_catalog(
            self.ctx, {"smart": "chemistry", "preview": "1"}
        )
        self.assertEqual(after["eligible"], 0)
        self.assertEqual(after["skipped"], after["total"])
        self.assertEqual(after["skipped_disabled"], 1)

        with self.assertRaises(journal_catalog.CatalogError):
            journal_catalog.subscribe(self.ctx, {
                "channel": "crossref",
                "ids": [f"3000-{i:04d}" for i in range(51)],
            })

    def test_partial_failure_retry_is_idempotent(self):
        ids = ["1000-0002", "1000-0003", "1000-0004"]
        original = self.db.add_journal
        state = {"calls": 0}

        def flaky(*args, **kwargs):
            state["calls"] += 1
            if state["calls"] == 2:
                raise RuntimeError("simulated write failure")
            return original(*args, **kwargs)

        with mock.patch.object(self.db, "add_journal", side_effect=flaky):
            with self.assertRaises(RuntimeError):
                journal_catalog.subscribe(
                    self.ctx, {"channel": "crossref", "ids": ids}
                )
        payload, code = journal_catalog.subscribe(
            self.ctx, {"channel": "crossref", "ids": ids}
        )
        self.assertEqual(code, 200)
        self.assertEqual(payload["added"], 2)
        self.assertEqual(payload["skipped"], 1)
        names = {j["name"] for j in self.db.list_journals()}
        self.assertEqual(names, {
            "Chem Catalysis Today", "Electrochemistry Reviews",
            "Chemical Science Advances",
        })


if __name__ == "__main__":
    unittest.main()
