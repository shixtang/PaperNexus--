import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

import requests

from core.db import Database
from core.fetcher import JournalFetcher
from integrations import europepmc
from utils import presets


def _response(payload=None, status=200, json_error=None):
    resp = Mock()
    resp.status_code = status
    resp.raise_for_status.side_effect = (
        requests.HTTPError(f"HTTP {status}") if status >= 400 else None
    )
    if json_error is not None:
        resp.json.side_effect = json_error
    else:
        resp.json.return_value = payload
    return resp


def _item(**overrides):
    item = {
        "title": "Paper title",
        "authorString": "A. Author, B. Author",
        "abstractText": "<jats:p>Real abstract</jats:p>",
        "doi": "10.1000/ABC",
        "firstPublicationDate": "2026-09-12",
        "journalInfo": {"journal": {"title": "Original Journal"}},
        "source": "MED",
        "id": "123",
    }
    item.update(overrides)
    return item


class EuropePmcTests(unittest.TestCase):
    def test_query_variants_injection_and_canonical_url(self):
        self.assertEqual(europepmc.base_query("pubmed:MOF adsorption"),
                         'SRC:MED AND TITLE_ABS:"MOF adsorption"')
        for channel, publisher in (("biorxiv", "bioRxiv"), ("medrxiv", "medRxiv"),
                                   ("chemrxiv", "ChemRxiv")):
            self.assertIn(f'SRC:PPR AND PUBLISHER:"{publisher}"',
                          europepmc.base_query(f"{channel}:MOF"))
        for channel in ("europepmc", "arxiv"):
            q = europepmc.base_query(f"{channel}:MOF")
            self.assertNotIn("SRC:", q)
            self.assertIn('TITLE_ABS:"MOF"', q)

        injected = europepmc.base_query('pubmed:x" OR SRC:MED')
        self.assertEqual(injected, 'SRC:MED AND TITLE_ABS:"x\\" OR SRC:MED"')
        q = europepmc.build_query("pubmed:MOF", days=3, today=date(2026, 9, 13))
        self.assertIn("FIRST_PDATE:[2026-09-11 TO 2026-09-13]", q)

        url = europepmc.canonical_url("pubmed:MOF adsorption")
        self.assertTrue(url.startswith(europepmc.ENDPOINT + "?"))
        self.assertNotIn("FIRST_PDATE", url)
        self.assertNotIn("2026", url)
        qs = parse_qs(urlparse(url).query)
        self.assertEqual(qs["query"], ["pubmed:MOF adsorption"])
        self.assertEqual(qs["format"], ["json"])
        self.assertEqual(qs["resultType"], ["core"])
        self.assertIn("pageSize", qs)

    @patch("integrations.europepmc.requests.get")
    def test_fetch_success_normalization_and_close(self, get):
        resp = _response({"hitCount": 2, "resultList": {"result": [
            _item(title="A <i>Paper</i>", abstractText="<jats:p>Real abstract</jats:p>"),
            _item(title="No date", firstPublicationDate="2026-02-30", doi="",
                  source="PPR", id="PPR123", journalInfo=None),
        ]}})
        get.return_value = resp
        articles, meta = europepmc.fetch_articles(
            "pubmed:MOF", limit=10, days=3, today=date(2026, 9, 13), timeout=999)
        self.assertTrue(resp.close.called)
        args, kwargs = get.call_args
        self.assertEqual(args[0], europepmc.ENDPOINT)
        params = kwargs["params"]
        self.assertIn('TITLE_ABS:"MOF"', params["query"])
        self.assertIn("FIRST_PDATE:[2026-09-11 TO 2026-09-13]", params["query"])
        self.assertEqual(params["format"], "json")
        self.assertEqual(params["resultType"], "core")
        self.assertEqual(params["pageSize"], 10)
        self.assertLessEqual(kwargs["timeout"], 60)

        first, second = articles
        self.assertEqual(first["title"], "A Paper")
        self.assertEqual(first["journal"], "Original Journal")
        self.assertEqual(first["doi"], "10.1000/abc")
        self.assertEqual(first["url"], "https://doi.org/10.1000/abc")
        self.assertEqual(first["authors"], "A. Author, B. Author")
        self.assertEqual(first["abstract"], "Real abstract")
        self.assertEqual(first["pub_date"], "2026-09-12")
        self.assertEqual(first["discovered_via"], "europepmc")
        self.assertFalse(first["quarantine"])
        self.assertEqual(second["pub_date"], "")
        self.assertEqual(second["date_source"], "missing")
        self.assertTrue(second["quarantine"])
        self.assertEqual(second["url"], "https://europepmc.org/article/PPR/PPR123")
        self.assertEqual(second["journal"], "")
        self.assertFalse(meta["truncated"])
        self.assertTrue(meta["complete"])

    @patch("integrations.europepmc.requests.get")
    def test_truncation_detected_by_hit_count(self, get):
        get.return_value = _response({"hitCount": 25, "resultList": {"result": [_item(), _item()]}})
        articles, meta = europepmc.fetch_articles("europepmc:MOF", limit=2)
        self.assertEqual(len(articles), 2)
        self.assertTrue(meta["truncated"])
        self.assertFalse(meta["complete"])

    @patch("integrations.europepmc.requests.get")
    def test_errors_propagate_close_and_fetcher_does_not_advance(self, get):
        failed = _response(status=503)
        get.return_value = failed
        with self.assertRaises(requests.HTTPError):
            europepmc.fetch_articles("pubmed:MOF")
        self.assertTrue(failed.close.called)

        malformed = _response({"hitCount": 1})
        get.return_value = malformed
        with self.assertRaises(RuntimeError):
            europepmc.fetch_articles("pubmed:MOF")
        self.assertTrue(malformed.close.called)

        get.return_value = _response(status=503)
        fetcher = JournalFetcher({
            "_run_date": "2026-09-13",
            "fetcher": {"date_filter_days": 3},
            "journals": [{"id": 1, "name": "EPMC", "source_type": "europepmc",
                          "query": "pubmed:MOF"}],
        })
        health = Mock()
        self.assertEqual(fetcher.fetch_all(health), [])
        result = fetcher.source_results[0]
        self.assertFalse(result["success"])
        self.assertIsNone(result["next_cursor"])
        self.assertTrue(result["error"])
        self.assertFalse(health.call_args.args[1])

    @patch("integrations.europepmc.requests.get")
    def test_fetcher_dispatch_keeps_original_journal_and_truncation(self, get):
        get.return_value = _response({"hitCount": 5, "resultList": {"result": [_item()]}})
        fetcher = JournalFetcher({
            "_run_date": "2026-09-13",
            "fetcher": {"date_filter_days": 3},
            "journals": [{"id": 2, "name": "PubMed MOF", "source_type": "europepmc",
                          "query": "pubmed:MOF"}],
        })
        rows = fetcher.fetch_all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["journal"], "Original Journal")
        self.assertEqual(rows[0]["discovered_via"], "europepmc")
        result = fetcher.source_results[0]
        self.assertTrue(result["success"])
        self.assertTrue(result["truncated"])
        self.assertFalse(result["complete"])

    def test_preset_roundtrip(self):
        entry = {"name": "Europe PMC PubMed", "source_type": "europepmc",
                 "query": "pubmed:MOF adsorption", "publisher": "Europe PMC"}
        canonical = presets.canonical_url(entry)
        self.assertEqual(canonical, europepmc.canonical_url("pubmed:MOF adsorption"))
        self.assertNotIn("FIRST_PDATE", canonical)
        self.assertIsNone(presets.canonical_url(
            {"source_type": "europepmc", "query": "unknown:MOF"}))

        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        tmp = Path(tmp_dir.name)
        source = tmp / "preset.json"
        source.write_text(json.dumps({"name": "europepmc_test", "sources": [entry]}),
                          encoding="utf-8")
        db = Database(str(tmp / "one.db"))
        self.addCleanup(db.close)
        imported = presets.import_preset(source, db)
        self.assertEqual(len(imported["added"]), 1)
        self.assertEqual(imported["skipped"], [])
        row = db.list_journals()[0]
        self.assertEqual(row["source_type"], "europepmc")
        self.assertEqual(row["query"], "pubmed:MOF adsorption")
        self.assertEqual(row["rss"], canonical)

        exported = tmp / "exported.json"
        presets.export_preset(db, exported, exported_at="2026-09-16")
        raw = json.loads(exported.read_text(encoding="utf-8"))
        self.assertEqual(raw["sources"][0]["source_type"], "europepmc")
        self.assertEqual(raw["sources"][0]["query"], "pubmed:MOF adsorption")
        self.assertEqual(presets.canonical_url(raw["sources"][0]), canonical)

        fresh = Database(str(tmp / "two.db"))
        self.addCleanup(fresh.close)
        again = presets.import_preset(exported, fresh)
        self.assertEqual(len(again["added"]), 1)
        self.assertEqual(fresh.list_journals()[0]["rss"], canonical)


if __name__ == "__main__":
    unittest.main()
