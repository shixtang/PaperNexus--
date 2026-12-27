"""Offline tests for profile-evidence author search (multi-route recall)."""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from core import author_evidence, author_recall, author_search, explore_authors, explore_search
from core.author_evidence import build_context, normalize_profile


def load_references():
    candidates = []
    env = os.environ.get("PN_AUDIT_FIXTURE")
    if env:
        candidates.append(Path(env))
    candidates.append(Path(__file__).resolve().parent / "fixtures" / "author_references.json")
    for path in candidates:
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(data, list):
                return data
    return []


def authorship(aid, name, pos="first", corresponding=True, affil="Sichuan University", orcid=""):
    author = {"id": f"https://openalex.org/{aid}" if aid else "", "display_name": name}
    if orcid:
        author["orcid"] = orcid
    return {
        "author": author,
        "author_position": pos,
        "is_corresponding": corresponding,
        "institutions": [{"display_name": affil}] if affil else [],
        "raw_affiliation_strings": [affil] if affil else [],
    }


def work(i, title, authorships, *, doi=None, year=2024, journal="Journal of Tests", kind="article"):
    return {
        "id": f"https://openalex.org/W{i}",
        "doi": f"https://doi.org/{doi}" if doi else "",
        "title": title,
        "publication_year": year,
        "abstract_inverted_index": {},
        "authorships": authorships,
        "primary_location": {"source": {"display_name": journal}},
        "cited_by_count": 2,
        "open_access": {"is_oa": True},
        "type": kind,
    }


def make_profile(**overrides):
    base = {
        "name": "Dingguo Xu",
        "institution": "Sichuan University",
        "department": "College of Chemistry",
        "homepage": "https://example.edu/xu",
        "emails": ["dingguo.xu@example.edu"],
        "orcids": ["0000-0003-2968-2634"],
        "aliases": ["Xu Dingguo"],
        "coauthors": ["Wei Zhang"],
        "topics": ["molecular dynamics", "crystal structure"],
        "history": ["Old University"],
        "grants": [],
        "references": [],
        "warnings": [],
        "checked_at": "2026-01-01T00:00:00Z",
    }
    base.update(overrides)
    return base


def references_from_fixture(items):
    refs = []
    for item in items:
        refs.append({
            "title": item.get("title") or "",
            "doi": item.get("doi") or "",
            "year": int(item.get("year") or 0),
            "journal": "Journal of Tests",
            "author_ids": [item["author_id"]] if item.get("author_id") else [],
            "status": "verified",
            "reason": "homepage verified",
            "source": "homepage",
            "authors": ["Dingguo Xu", "Wei Zhang"],
        })
    return refs


class FakeOpenAlex:
    def __init__(self, *, main_pages=None, doi_results=None, works_results=None):
        self.main_pages = main_pages or {}
        self.doi_results = doi_results or {}
        self.works_results = works_results or {}
        self.calls = []

    def __call__(self, path, params, **kwargs):
        self.calls.append((path, dict(params)))
        if path != "/works":
            return {"results": [], "meta": {"count": 0}}
        filt = str(params.get("filter") or "")
        if filt.startswith("author.id:"):
            author_ids = filt.split(":", 1)[1].split(",")[0]
            if author_ids in self.works_results:
                return self.works_results[author_ids]
            key = params.get("cursor") or params.get("page") or "*"
            if key in self.main_pages:
                return self.main_pages[key]
            return {"results": [], "meta": {"count": 0, "next_cursor": None}}
        if filt.startswith("doi:"):
            dois = filt[4:].split("|")
            rows = []
            for doi in dois:
                rows.extend(self.doi_results.get(doi, []))
            return {"results": rows, "meta": {"count": len(rows)}}
        for prefix, payload in self.works_results.items():
            if prefix in filt or (params.get("search") and prefix in str(params.get("search"))):
                return payload
        return {"results": [], "meta": {"count": 0}}


class AuthorEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.config = {"openalex": {"api_key": "test-key"}, "elsevier": {}}

    def run_search(self, params, fake, *, resume_state=None):
        with patch("integrations.openalex._get", side_effect=fake):
            return author_search.search_author(
                {"sources": ["openalex"], **params},
                self.config,
                resume_state=resume_state,
            )

    def test_fixture_references_cover_all_18_verified_including_missing_ids(self):
        items = load_references()
        if not items:
            self.skipTest("author reference fixture not available")
        self.assertEqual(len(items), 18)
        profile = make_profile(references=references_from_fixture(items))
        first = items[0]
        fake = FakeOpenAlex(
            main_pages={"*": {"results": [
                work(1, first["title"], [authorship("A5022462290", "Dingguo Xu")],
                     doi=first["doi"], year=first["year"])
            ], "meta": {"count": 1, "next_cursor": None}}},
            doi_results={},
        )
        result = self.run_search({
            "author_id": "A5022462290", "author_name": "Dingguo Xu",
            "author_profile": profile, "limit": 0,
        }, fake)
        self.assertEqual(len(result["papers"]), 18)
        by_doi = {p["doi"]: p for p in result["papers"]}
        for item in items:
            paper = by_doi[item["doi"].lower()]
            self.assertEqual(paper["author_identity"]["status"], "confirmed")
            self.assertEqual(paper["author_status"], "confirmed")
        missing_id = by_doi["10.1039/c6ra08222j"]
        self.assertEqual(missing_id["author_identity"]["status"], "confirmed")
        self.assertIn("profile_reference", missing_id["sources"])
        overview = result["author_filters"]["identity"]
        self.assertEqual(overview["reference_total"], 18)
        self.assertEqual(overview["reference_matched"], 18)
        self.assertEqual(overview["counts"]["confirmed"], 18)
        self.assertTrue(any(r["name"] == "reference-structured" for r in overview["routes"]))

    def test_doi_batch_and_structured_fallback_and_same_name_exclusion(self):
        items = load_references()
        if not items:
            self.skipTest("author reference fixture not available")
        profile = make_profile(references=references_from_fixture(items[:3]))
        first = items[0]
        fetched = work(
            50, first["title"],
            [authorship("A5022462290", "Dingguo Xu")],
            doi=first["doi"], year=first["year"],
        )
        same_name = work(
            51, "Paper by another Dingguo Xu",
            [authorship("A999", "Dingguo Xu", affil="Other University")],
            doi="10.5555/other", year=2020,
        )
        different = work(
            52, "Paper by a different person",
            [authorship("A998", "Jane Doe")],
            doi="10.5555/different", year=2020,
        )
        fake = FakeOpenAlex(
            main_pages={"*": {"results": [same_name, different], "meta": {"count": 2, "next_cursor": None}}},
            doi_results={first["doi"].lower(): [fetched]},
        )
        result = self.run_search({
            "author_id": "A5022462290", "author_profile": profile, "limit": 0,
        }, fake)
        by_doi = {p["doi"]: p for p in result["papers"]}
        self.assertEqual(by_doi[first["doi"].lower()]["author_identity"]["status"], "confirmed")
        # Second/third references had no OpenAlex record -> structured verified fallback.
        for item in items[1:3]:
            paper = by_doi[item["doi"].lower()]
            self.assertEqual(paper["author_identity"]["status"], "confirmed")
            self.assertIn("profile_reference", paper["sources"])
        self.assertEqual(by_doi["10.5555/other"]["author_identity"]["status"], "excluded")
        self.assertEqual(by_doi["10.5555/other"]["author_status"], "unknown")
        self.assertEqual(by_doi["10.5555/different"]["author_identity"]["status"], "excluded")
        self.assertTrue(by_doi["10.5555/other"]["author_identity"]["conflicts"])
        # DOI batch used a batched filter, never per-paper requests.
        doi_calls = [c for c in fake.calls if str(c[1].get("filter", "")).startswith("doi:")]
        self.assertEqual(len(doi_calls), 1)
        self.assertIn("|", doi_calls[0][1]["filter"])

    def test_limit_not_exhausted_by_same_name_noise_and_routes_merge(self):
        refs = [
            {"title": "Verified Ref A", "doi": "10.5555/refa", "year": 2024, "journal": "J",
             "author_ids": ["A100"], "status": "verified", "reason": "", "source": "homepage",
             "authors": ["Dingguo Xu"]},
            {"title": "Verified Ref B", "doi": "10.5555/refb", "year": 2023, "journal": "J",
             "author_ids": ["A200"], "status": "verified", "reason": "", "source": "homepage",
             "authors": ["Dingguo Xu"]},
        ]
        profile = make_profile(references=refs)
        noise = [
            work(100 + i, f"Noise {i}",
                 [authorship("A999", "Dingguo Xu", affil="Other University")],
                 doi=f"10.5555/noise{i}", year=2024)
            for i in range(6)
        ]
        main = work(200, "Verified Ref A", [authorship("A100", "Dingguo Xu")], doi="10.5555/refa", year=2024)
        fake = FakeOpenAlex(
            main_pages={"*": {"results": noise, "meta": {"count": len(noise), "next_cursor": None}}},
            doi_results={"10.5555/refa": [main]},
            works_results={"author.id:A200": {"results": [
                work(201, "Verified Ref B", [authorship("A200", "Dingguo Xu")], doi="10.5555/refb", year=2023)
            ], "meta": {"count": 1, "has_more": False}}},
        )
        result = self.run_search({
            "author_id": "A100", "author_profile": profile, "limit": 2,
        }, fake)
        self.assertEqual(len(result["papers"]), 2)
        self.assertEqual({p["doi"] for p in result["papers"]}, {"10.5555/refa", "10.5555/refb"})
        self.assertTrue(all(p["author_identity"]["status"] == "confirmed" for p in result["papers"]))
        # Reference-linked id A200 was expanded in a bounded batch route.
        self.assertTrue(any("author.id:A200" in str(c[1].get("filter")) for c in fake.calls))

    def test_role_filter_unknown_flag_and_manual_decision(self):
        profile = make_profile()
        good = work(1, "Corresponding paper", [authorship("A1", "Dingguo Xu", "first", True,
                    affil="College of Chemistry, Sichuan University")])
        wrong_role = work(2, "Not corresponding", [authorship("A1", "Dingguo Xu", "last", False)])
        missing_flag = authorship("A1", "Dingguo Xu", "first", True)
        missing_flag.pop("is_corresponding")
        unknown = work(3, "Missing role flag", [missing_flag])
        fake = FakeOpenAlex(main_pages={"*": {"results": [good, wrong_role, unknown],
                                              "meta": {"count": 3, "next_cursor": None}}})
        result = self.run_search({
            "author_id": "A1", "author_profile": profile, "author_role": "corresponding",
            "limit": 0,
        }, fake)
        by_title = {p["title"]: p for p in result["papers"]}
        self.assertEqual(by_title["Corresponding paper"]["author_identity"]["status"], "confirmed")
        self.assertNotIn("Not corresponding", by_title)
        self.assertEqual(by_title["Missing role flag"]["author_identity"]["status"], "review")
        self.assertEqual(by_title["Missing role flag"]["author_status"], "unknown")
        # Manual override preserves automatic status and survives reset.
        profile2 = make_profile()
        target = work(7, "Manual target", [authorship("A1", "Dingguo Xu",
                      affil="College of Chemistry, Sichuan University")], doi="10.5555/manual", year=2024)
        fake2 = FakeOpenAlex(main_pages={"*": {"results": [target], "meta": {"count": 1, "next_cursor": None}}})
        confirmed = self.run_search({
            "author_id": "A1", "author_profile": profile2,
            "_author_decisions": {"10.5555/manual": "excluded"},
        }, fake2)
        identity = confirmed["papers"][0]["author_identity"]
        self.assertEqual(identity["status"], "excluded")
        self.assertTrue(identity["manual"])
        self.assertEqual(identity["automatic_status"], "confirmed")
        reset = self.run_search({
            "author_id": "A1", "author_profile": profile2,
            "_author_decisions": {"10.5555/manual": "reset"},
        }, fake2)
        self.assertEqual(reset["papers"][0]["author_identity"]["status"], "confirmed")
        self.assertFalse(reset["papers"][0]["author_identity"]["manual"])

    def test_department_conflict_same_orcid_and_history_not_excluded(self):
        profile = make_profile(orcids=["0000-0002-0000-0001"])
        conflict = work(
            1, "Same ORCID but physics department",
            [authorship("A1", "Dingguo Xu", affil="Department of Physics, Sichuan University",
                        orcid="0000-0002-0000-0001")],
        )
        history = work(
            2, "Old institution paper",
            [authorship("A2", "Dingguo Xu", affil="Old University")],
        )
        cross = work(
            3, "Cross disciplinary organic synthesis",
            [authorship("A1", "Dingguo Xu", affil="Sichuan University")],
        )
        fake = FakeOpenAlex(main_pages={"*": {"results": [conflict, history, cross],
                                              "meta": {"count": 3, "next_cursor": None}}})
        result = self.run_search({"author_id": "A1", "author_profile": profile}, fake)
        by_title = {p["title"]: p for p in result["papers"]}
        self.assertEqual(by_title["Same ORCID but physics department"]["author_identity"]["status"], "excluded")
        self.assertTrue(by_title["Same ORCID but physics department"]["author_identity"]["conflicts"])
        self.assertIn(by_title["Old institution paper"]["author_identity"]["status"], ("likely", "review"))
        # A university match with no department is suggestive, not proof.
        self.assertEqual(by_title["Cross disciplinary organic synthesis"]["author_identity"]["status"], "likely")

    def test_weak_profile_without_enhancement_returns_review_not_empty(self):
        profile = {"name": "Dingguo Xu"}
        raw = work(1, "Name only paper", [authorship("A1", "Dingguo Xu")], doi="10.5555/weak")
        fake = FakeOpenAlex(main_pages={"*": {"results": [raw], "meta": {"count": 1, "next_cursor": None}}})
        result = self.run_search({"author_id": "A1", "author_profile": profile}, fake)
        self.assertEqual(len(result["papers"]), 1)
        identity = result["papers"][0]["author_identity"]
        self.assertEqual(identity["status"], "review")
        self.assertTrue(identity["reasons"])
        self.assertTrue(result["author_filters"]["identity"]["warnings"])
        self.assertEqual(result["author_filters"]["identity"]["counts"]["review"], 1)

    def test_offline_falls_back_to_structured_verified_references(self):
        profile = make_profile(references=[{
            "title": "Verified offline reference", "doi": "10.5555/offline", "year": 2020,
            "journal": "J", "author_ids": [], "status": "verified", "reason": "",
            "source": "homepage", "authors": ["Dingguo Xu"],
        }])

        def failing(path, params, **kwargs):
            raise RuntimeError("network down")

        with patch("integrations.openalex._get", side_effect=failing):
            result = author_search.search_author(
                {"sources": ["openalex"], "author_id": "A1", "author_profile": profile},
                self.config,
            )
        self.assertEqual(len(result["papers"]), 1)
        paper = result["papers"][0]
        self.assertEqual(paper["author_identity"]["status"], "confirmed")
        self.assertIn("profile_reference", paper["sources"])
        self.assertTrue(any("失败" in w for w in result["warnings"]))

    def test_pagination_pause_resume_and_cancel(self):
        profile = {"name": "Dingguo Xu", "institution": "Sichuan University"}
        raw1 = work(1, "First page", [authorship("A1", "Dingguo Xu")], doi="10.5555/p1")
        raw2 = work(2, "Second page", [authorship("A1", "Dingguo Xu")], doi="10.5555/p2")
        pages = {
            "*": {"results": [raw1], "meta": {"count": 2, "next_cursor": "c2"}},
            "c2": {"results": [raw2], "meta": {"count": 2, "next_cursor": None}},
        }

        def fake(path, params, **kwargs):
            filt = str(params.get("filter") or "")
            if filt.startswith("author.id:A1"):
                return pages[params.get("cursor", "*")]
            return {"results": [], "meta": {"count": 0}}

        with patch("integrations.openalex._get", side_effect=fake):
            one = author_search.search_author(
                {"sources": ["openalex"], "author_id": "A1", "author_profile": profile,
                 "pause_every": 1},
                self.config,
            )
            self.assertTrue(one["has_more"])
            self.assertEqual(one["paused_reason"], "checkpoint_count")
            self.assertEqual(one["pagination"]["openalex-author"]["cursor"], "c2")
            two = author_search.search_author(
                {"sources": ["openalex"], "author_id": "A1", "author_profile": profile,
                 "pause_every": 1},
                self.config,
                resume_state={
                    "cursors": one["pagination"],
                    "existing_keys": {"10.5555/p1"},
                },
            )
        self.assertEqual([p["doi"] for p in two["papers"]], ["10.5555/p2"])
        self.assertFalse(two["has_more"])
        cancel = threading.Event()
        cancel.set()
        with patch("integrations.openalex._get") as get:
            stopped = author_search.search_author(
                {"sources": ["openalex"], "author_id": "A1", "author_profile": profile},
                self.config, cancel=cancel,
            )
        get.assert_not_called()
        self.assertEqual(stopped["paused_reason"], "stopped")
        self.assertEqual(stopped["papers"], [])

    def test_scopus_only_explicit_and_falls_back_without_credentials(self):
        profile = make_profile()
        raw = work(1, "OpenAlex only", [authorship("A1", "Dingguo Xu")], doi="10.5555/oa")
        fake = FakeOpenAlex(main_pages={"*": {"results": [raw], "meta": {"count": 1, "next_cursor": None}}})
        with patch("integrations.elsevier.search_scopus") as scopus:
            result = self.run_search({"author_id": "A1", "author_profile": profile}, fake)
            scopus.assert_not_called()
        self.assertEqual(len(result["papers"]), 1)
        # Explicit use_scopus without key -> warning and no call.
        with patch("integrations.elsevier.search_scopus") as scopus:
            result = self.run_search({"author_id": "A1", "author_profile": profile, "use_scopus": True}, fake)
            scopus.assert_not_called()
        self.assertTrue(any("Scopus" in w for w in result["warnings"]))
        # Explicit use_scopus with mock credentials -> result merged.
        scopus_item = {
            "doi": "10.5555/scopus", "title": "Scopus supplement paper",
            "authors": "Dingguo Xu, Wei Zhang", "journal": "Scopus Journal",
            "year": 2022, "citations": 1, "oa": False, "type": "article",
            "url": "https://doi.org/10.5555/scopus", "sources": ["scopus"],
            "author_items": explore_authors.from_names(["Dingguo Xu", "Wei Zhang"]),
        }
        with_affiliation = dict(scopus_item, title="Scopus paper with signature evidence",
                                doi="10.5555/affiliated", url="https://doi.org/10.5555/affiliated",
                                author_items=[dict(a) for a in scopus_item["author_items"]])
        with_affiliation["author_items"][0]["affil"] = "Sichuan University"
        with patch("integrations.elsevier.api_key", return_value="scopus-key"), \
                patch("integrations.elsevier.inst_token", return_value=""), \
                patch("integrations.elsevier.search_scopus", return_value=([scopus_item, with_affiliation], False)) as scopus:
            result = self.run_search({"author_id": "A1", "author_profile": profile, "use_scopus": True}, fake)
            scopus.assert_called_once()
        by_doi = {p["doi"]: p for p in result["papers"]}
        self.assertIn("10.5555/scopus", by_doi)
        # A shared coauthor name alone is insufficient for promotion.
        self.assertEqual(by_doi["10.5555/scopus"]["author_identity"]["status"], "review")
        self.assertEqual(by_doi["10.5555/affiliated"]["author_identity"]["status"], "likely")
        self.assertTrue(any(r["name"] == "scopus" for r in result["author_filters"]["identity"]["routes"]))

    def test_profile_normalization_strips_raw_fields_and_unknown_status(self):
        raw = {
            "name": " Dingguo   Xu ", "institution": "Sichuan University",
            "raw_page": "secret raw page", "api_key": "sk-secret",
            "references": [{
                "title": "T", "doi": "https://doi.org/10.5555/X", "year": "2020",
                "author_ids": ["a123", "BAD", "A123"], "status": "made-up",
                "authors": ["Dingguo Xu"], "raw_response": {"secret": True},
            }],
        }
        clean = normalize_profile(raw)
        self.assertEqual(clean["name"], "Dingguo Xu")
        self.assertNotIn("raw_page", clean)
        self.assertNotIn("api_key", clean)
        ref = clean["references"][0]
        self.assertEqual(ref["doi"], "10.5555/x")
        self.assertEqual(ref["author_ids"], ["A123"])
        self.assertEqual(ref["status"], "unresolved")
        self.assertNotIn("raw_response", ref)


if __name__ == "__main__":
    unittest.main()
