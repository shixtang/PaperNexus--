"""Offline regressions for the shared journal identity and editions."""
import json
import sqlite3
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import author_filters, explore_intent, explore_search, paper_identity
from utils import explore_ranks as ranks


class JournalServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "custom.db"

    def test_clean_checkout_and_filters(self):
        index = ranks.ranks(self.path)
        for suffix, zone, serial in (("B", 2, "1520-5207"), ("C", 3, "19327455")):
            for item in (dict(journal="The Journal of Physical Chemistry " + suffix),
                         dict(journal="", journal_issns=[serial]),
                         dict(journal="J. Phys. Chem. " + suffix)):
                original = dict(item)
                ranks.annotate(item, index, {})
                self.assertEqual((item["cas_zone"], item["jcr"]), (zone, "Q"+str(zone)))
                filters = author_filters.prepare_metadata_filters(dict(
                    db_path=str(self.path), author_cas=[zone], author_jcr=["Q"+str(zone)]))
                self.assertFalse(author_filters.metadata_rejection(original, filters))
                self.assertEqual(len(explore_intent.metadata_filter(
                    [original], {"cas":[str(zone)], "jcr":["Q"+str(zone)]}, self.path)), 1)
        self.assertFalse(self.path.exists())

    def test_serial_conflict_and_alias_ambiguity(self):
        for row in (dict(journal="The Journal of Physical Chemistry B", journal_issns=["1932-7447"]),
                    dict(journal="", journal_issns=["1932-7447", "1520-6106"])):
            ranks.annotate(row, ranks.ranks(self.path), {})
            self.assertEqual(row["journal_match"], "conflict")
            self.assertNotIn("cas_zone", row)
        row = {"journal": "arXiv", "type":"preprint"}
        ranks.annotate(row, ranks.ranks(self.path), {})
        self.assertEqual(row["journal_match"], "not_applicable")

    def test_merge_serials_and_linking_issn(self):
        raw = {"title": "Example", "primary_location": {"source": {
            "display_name":"The Journal of Physical Chemistry B", "issn_l":"1520-6106",
            "issn":["1520-5207"], "id":"https://openalex.org/S12345"}}}
        p = explore_search._paper("openalex", raw)
        self.assertEqual(set(p["journal_issns"]), {"1520-5207", "1520-6106"})
        self.assertEqual(p["journal_source_id"], "S12345")
        p["doi"] = "10.1111/test"
        head = dict(title="Example", doi=p["doi"], journal_issns=["1520-6106"])
        merged, = paper_identity.combine([head, p])
        self.assertEqual(set(merged["journal_issns"]), set(p["journal_issns"]))

    def test_import_validation_and_cache_change(self):
        from utils import journal_data
        original = "name,issn,if,quartile,cas,top\nExample,1234-5678,1.3,Q4,4,\n"
        journal_data.install(self.path, "cas", original.encode())
        self.assertEqual(ranks.ranks(self.path)["1234-5678"]["cas_zone"], 4)
        for content in (b"", b"<html>failure</html>", original.replace("Q4","Q8").encode()):
            with self.assertRaises(ValueError):
                journal_data.install(self.path, "cas", content)
        self.assertEqual(self.path.with_name("cas2025.csv").read_text(), original)
        journal_data.install(self.path, "cas", original.replace(",4,",",2,").encode())
        self.assertEqual(ranks.ranks(self.path)["1234-5678"]["cas_zone"], 2)
        with self.assertRaises(ValueError):
            journal_data.install(self.path, "scu", b'{"records":[]}')
        self.assertFalse(self.path.with_name("scu-ranks.json").exists())

    def test_failed_download_does_not_replace_data(self):
        from utils import journal_data
        dest = self.path.with_name("scu-ranks.json")
        data = dict(version="test", records=[dict(name="Example", abbrs=[], issns=["1234-5678"],
                     scu=dict(grade="A", page=1, field="example"))])
        dest.write_text(json.dumps(data))
        with patch.object(journal_data, "download", side_effect=TimeoutError):
            manager = journal_data.Manager(self.path)
            manager.start("scu")
            manager.worker.join(timeout=3)
            self.assertFalse(manager.status()["running"])
            self.assertTrue(manager.status()["error"])
        self.assertEqual(json.loads(dest.read_text()), data)

    def test_persisted_issn_and_local_overrides(self):
        from core.db import Database
        from core import journal_links

        store = Database(str(self.path))
        self.addCleanup(store.close)
        aid = store.save_manual_article(dict(title="Example", doi="10.1234/paper",
                                             journal_issns=["1520-5207"], journal=""))
        self.assertTrue(aid)
        self.assertTrue(store.upsert_journal_metric("My Journal", issn="1520-6106", if_value=9.4))
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        row = dict(id=aid, journal="", doi="10.1234/paper")
        ranks.annotate_articles([row], self.path, db)
        self.assertEqual((row["journal"], row["cas_zone"], row["impact_factor"]), ("", 2, 9.4))
        self.assertEqual(row["metric_override"], ["if_value"])
        self.assertEqual(ranks.resolver(self.path).resolve(dict(
            journal="The Journal of Physical Chemistry B"))["impact_factor"], 9.4)
        missing = dict(id=aid, doi="10.1234/other")
        journal_links.enrich(db, [missing], library=True)
        self.assertNotIn("journal_issns", missing)

    def test_explicit_supplement_checks_version_and_exact_doi(self):
        from core import journal_links
        from core.db import Database
        store = Database(str(self.path))
        self.addCleanup(store.close)
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        row = dict(key="original", journal_match="incomplete", doi="10.1234/example")
        app = SimpleNamespace(readonly=False, connection=lambda: db,
                              read=lambda eid, v: dict(papers=[row]))
        work = dict(doi="https://doi.org/10.1234/example", title="Title",
                    primary_location=dict(source=dict(display_name="The Journal of Physical Chemistry B",
                                                      issn=["1520-6106"])))
        with patch("integrations.openalex.search_works_raw",
                   return_value=([work, dict(work, doi="10.1234/wrong")], {})) as fetch:
            with self.assertRaises(ValueError):
                journal_links.supplement(app, 2, 1, ["other-version"])
            fetch.assert_not_called()
            result = journal_links.supplement(app, 2, 1, ["original", "original"])
            self.assertEqual((result["checked"], result["filled"]), (1, 1))
            fetch.assert_called_once()
            self.assertEqual(fetch.call_args.args[0], "doi:10.1234/example")
        self.assertNotIn("journal", row)
        papers = [row.copy(), dict(doi="10.1234/wrong")]
        journal_links.enrich(db, papers)
        self.assertEqual(ranks.resolver(self.path).resolve(papers[0])["cas_zone"], 2)
        self.assertNotIn("journal", papers[1])
        app.readonly = True
        with self.assertRaises(ValueError):
            journal_links.supplement(app, 2, 1, ["original"])

    def test_source_id_resolution_is_independent_of_order(self):
        missing = dict(journal_source_id="S123")
        known = dict(missing, journal_issns=["1520-5207"])
        other = dict(missing, journal_issns=["1932-7455"])
        for batch in ([missing, known], [known, missing]):
            self.assertEqual(ranks.resolver(self.path).prime(batch).resolve(missing)["cas_zone"], 2)
        self.assertNotIn("cas_zone", ranks.resolver(self.path).prime(
            [known, missing, other]).resolve(missing))

    def test_verified_reference_retains_print_and_online_serials(self):
        from core import author_evidence, author_profile
        work = dict(title="Title", doi="10.1234/work", primary_location=dict(
            source=dict(display_name="Variant name", issn=["1520-5207", "bad"], issn_l="1520-6106")))
        ref = author_profile._final_reference({}, "verified", "DOI", work)
        safe = author_profile.sanitize_profile({"references": [ref]})
        normalized = author_evidence.normalize_profile(safe)["references"][0]
        self.assertEqual(normalized["journal_issns"], ["1520-5207", "1520-6106"])
        self.assertEqual(ranks.resolver(self.path).resolve(normalized)["cas_zone"], 2)
