"""Profile lookup is read-only until an explicit create with a bound identity."""
import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from core import author_homepage, author_metadata, author_profile, author_resolution, explore_ai, explore_scholars
from integrations import openalex
from test_explore_scholars import ScholarTestBase, authorship, work


class AuthorWorkflowTest(ScholarTestBase):
    def setUp(self):
        super().setUp()
        self.api = self.ctx.explorer
        self.url = "https://faculty.example.edu/profile"
        self.start = dict(action="author_resolve_start", homepage=self.url, fetch_homepage=True)
        self.html = ("<title>Wei Wang | Sichuan University</title><h1>Wei Wang</h1>"
                     "<p>Research interests: Renewable energy</p><p>Publications:</p>" +
                     "".join(f"<p>{i}. 10.5555/s{i}</p>" for i in range(1, 5)))
        self.works = [work(i, f"Materials for sustainable energy part {i}",
                           [authorship("A100", "Wei Wang")]) for i in range(1, 5)]
        def metadata(path, params, **kwargs):
            self.assertEqual(path, "/works")
            return {"results": self.works}

        def stub(obj, method, **kwargs):
            p = patch.object(obj, method, **kwargs)
            self.addCleanup(p.stop)
            return p.start()

        self.fetch = stub(author_homepage, "fetch_homepage",
                          side_effect=lambda url: {"url": url, "text": self.html})
        self.meta = stub(openalex, "_get", side_effect=metadata)
        self.page = stub(openalex, "get_author_works_page", return_value=(self.works, {"complete": True}))
        self.ai = stub(explore_ai, "_complete", side_effect=AssertionError("unexpected AI"))

    def resolve(self, **kwargs):
        started = self.api.post(dict(self.start, **kwargs))
        for _ in range(300):
            result = self.api.post(dict(action="author_resolve_poll", **started))
            if result["status"] != "running":
                return result
            time.sleep(0.01)
        self.fail("lookup did not complete")

    def test_url_only_automatic_reuse_and_refresh(self):
        first = self.resolve()
        self.assertEqual(first["status"], "ready", first)
        self.assertEqual(first["profile"]["name"], "Wei Wang")
        self.assertTrue(first["resolution"]["automatic"], first)
        self.assertEqual(first["resolution"]["candidate"]["author_ids"], ["A100"])
        second = self.resolve()
        self.assertNotEqual(first["profile_token"], second["profile_token"])
        self.assertEqual(second["metrics"]["homepage_hits"], 1)
        self.assertEqual((self.fetch.call_count, self.meta.call_count, self.page.call_count), (1, 1, 1))
        self.ai.assert_not_called()
        self.resolve(refresh=True)
        self.assertEqual((self.fetch.call_count, self.meta.call_count), (2, 2))
        self.assertEqual(self.count_explorations(), 0)
        with self.assertRaises(ValueError):
            self.api._resolve_profile_token(first["profile_token"], author_id="A999")
        with patch.object(openalex, "search_works_raw", return_value=([], {})) as search:
            eid = self.api.post(dict(action="create", query="Wei Wang", mode="sentence",
                sources=["openalex"], author_name="Wei Wang", author_id="A100",
                profile_token=first["profile_token"], agent=False, use_ai=False))["id"]
            detail = self.wait_ready(eid)
            self.assertEqual(detail["author_filters"]["identity"]["reference_matched"], 4)
            self.assertFalse(any(c.args and str(c.args[0]).startswith("doi:") for c in search.call_args_list))
            self.assertEqual(self.page.call_count, 2)

    def test_manual_selection_scopes_recall_save_and_reuse(self):
        self.works[2]["authorships"] = [authorship("A200", "Wei Wang")]
        self.works[3]["authorships"] = [authorship("A300", "Wei Wang")]
        resolved = self.resolve()
        token = resolved["profile_token"]
        ids = ["A100", "A200"]
        request = dict(action="scholar_save", merge_records=True, profile_token=token,
                       author=dict(id=ids[0], name="Wei Wang", author_ids=ids))
        saved, = self.api.post(request)["scholars"]
        self.assertEqual(saved["author_ids"], ids)
        self.assertTrue(saved["author_profile"]["selected_ids_only"])
        self.assertEqual(len(saved["author_profile"]["references"]), 3)
        self.assertEqual(len(self.api._resolve_profile_token(token)["references"]), 4)
        self.page.return_value = (self.works[:3] + self.works[:1], {"complete": True})
        with patch.object(openalex, "search_works_raw", return_value=([], {})) as extra:
            for reuse in (dict(profile_token=token, author_selection_only=True),
                          dict(profile_scholar_id="A100")):
                eid = self.api.post(dict(action="create", query="Wei Wang", mode="sentence",
                    sources=["openalex"], author_name="Wei Wang", author_id=ids[0],
                    author_ids=ids, author_evidence=True, use_ai=False, **reuse))["id"]
                detail = self.wait_ready(eid)
                self.assertEqual(detail["item"]["author_ids"], ids)
                self.assertEqual({p["doi"] for p in detail["papers"]},
                                 {f"10.5555/s{i}" for i in (1, 2, 3)})
                self.assertEqual(len(detail["papers"]), 3)
            self.assertEqual(self.page.call_args.kwargs["author_ids"], ids)
            self.assertFalse(any(not c.args[0].startswith("doi:") for c in extra.call_args_list))
        self.ai.assert_not_called()

    def test_group_bookmarks_preserve_existing_watches_and_are_idempotent(self):
        for aid in ("A1", "A2", "A9"):
            self.api.post(dict(action="scholar_save", author=dict(
                id=aid, name="Wei Wang", papers=[dict(title=aid, doi="10.5000/"+aid)])))
        self.api.post(dict(action="scholar_watch", author_id="A2", enabled=True))
        def save(ids):
            return self.api.post(dict(action="scholar_save", merge_records=True,
                author=dict(id=ids[0], author_ids=ids, name="Wei Wang",
                            papers=[dict(title="repeat", doi="10.5000/a1")])))["scholars"]
        for ids in (["A1", "A2", "A3"], ["A3", "A2", "A1"]):
            entries = save(ids)
            self.assertEqual(set(s["id"] for s in entries), {"A1", "A9"})
            saved = next(s for s in entries if s["id"] == "A1")
            self.assertEqual(set(saved["author_ids"]), set(ids))
            self.assertEqual(len(saved["papers"]), 2)
            self.assertTrue(saved["watching"])
        with self.api.connection() as db:
            self.assertEqual(explore_scholars.get_scholar(db, "A2")["id"], "A1")
        discovered = explore_scholars.merge_discovered(
            {"authors": [{"name": "Wei Wang", "id": "A2", "author_ids": ["A2"]}]},
            entries, query="Wei Wang")
        separate = next(a for a in discovered["authors"] if a["id"] == "A2")
        self.assertEqual(separate["author_ids"], ["A2"])
        self.assertTrue(separate["saved"])
        with self.assertRaisesRegex(ValueError, "未选"):
            save(["A1", "A2"])
        with self.assertRaisesRegex(ValueError, "覆盖"):
            self.api.post(dict(action="scholar_save", author=dict(id="A1", name="Wei Wang")))
        with self.assertRaisesRegex(ValueError, "20"):
            save([f"A{i}" for i in range(21)])
        self.api.post(dict(action="scholar_watch", author_id="A1", enabled=False))
        with self.api.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM watch_authors WHERE enabled=1").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM watch_authors").fetchone()[0], 1)

    def test_conflicting_and_weak_evidence_stops(self):
        self.works[-1]["authorships"][0]["author"]["id"] = "https://openalex.org/A200"
        self.assertFalse(self.resolve()["resolution"]["automatic"])
        self.works = self.works[:1]
        self.assertFalse(self.resolve(refresh=True)["resolution"]["automatic"])
        mismatch = self.resolve(query="Alice Brown")
        self.assertEqual(mismatch["status"], "error")
        self.assertIn("姓名", mismatch["error"])
        self.assertEqual(self.count_explorations(), 0)

    def test_batch_resolves_matching_titles_and_only_retries_unmatched(self):
        self.html = ("<title>Wei Wang | Sichuan University</title><h1>Wei Wang</h1>"
                     "<h2>Publications</h2>" + "".join(
                         f'<p>{i}. {w["title"]}. J. Test. 2024, 10, {3500+i}.</p>'
                         for i, w in enumerate(self.works)))
        for i, w in enumerate(self.works):
            w["biblio"] = dict(volume="10", first_page=str(3500+i))
        def query(path, params, **kwargs):
            if params["filter"].startswith("title.search:"):
                return {"results": self.works[:3]}
            return {"results": [self.works[-1]]}
        self.meta.side_effect = query
        last = author_profile._normalize_work(self.works[-1])
        with patch.object(author_profile, "_crossref_query", return_value=[last]) as fallback:
            result = self.resolve()
        self.assertEqual(result["status"], "ready", result)
        self.assertEqual(result["metrics"]["verified_in_batch"], 3)
        self.assertEqual(result["verified"], 4)
        self.assertEqual(fallback.call_count, 1)
        self.assertEqual([r["title"] for r in result["profile"]["references"]],
                         [w["title"] for w in self.works])

    def test_ai_can_highlight_conflicts_but_cannot_select(self):
        self.works[-1]["authorships"][0]["author"]["id"] = "https://openalex.org/A200"
        self.ai.side_effect = [json.dumps({"topics": ["Renewable energy"]}), "请检查合作团队。"]
        result = self.resolve(profile_ai=True)
        self.assertEqual(self.ai.call_count, 2)
        self.assertFalse(result["resolution"]["automatic"])
        self.assertIn("合作团队", result["resolution"]["advice"])
        self.assertNotIn("candidate", result["resolution"])
        self.assertEqual(self.count_explorations(), 0)

    def test_alternate_phrase_requires_bibliographic_evidence(self):
        titles = [
            "Computing a population estimate from survey data in large cities",
            "A theoretical exploration of unexpected amine interactions",
            "Transport barriers in battery electrodes containing lithium",
        ]
        self.html = ("<title>Wei Wang | Sichuan University</title><p>Publications:</p>" +
                     "".join(f"<p>{i+1}. {title}. J. Test. 2024, 10, {7000+i}.</p>"
                             for i, title in enumerate(titles)))
        for i, title in enumerate(titles):
            self.works[i].update(title=title, biblio={"volume": "10", "first_page": str(7000+i)})
        def lookup(path, params, **kwargs):
            if "publication_year:" in params["filter"]:
                return {"results": self.works[1:3]}
            return {"results": self.works[:1]}
        self.meta.side_effect = lookup
        with patch.object(author_profile, "_crossref_query", return_value=[]) as fallback:
            result = self.resolve()
        self.assertEqual(result["verified"], 3, result)
        self.assertEqual(result["metrics"]["title_batch_loads"], 2)
        fallback.assert_not_called()
        self.works[1]["biblio"]["volume"] = "20"
        with patch.object(author_profile, "_crossref_query", return_value=[]), \
                patch.object(author_profile, "_openalex_title_search", return_value=[]):
            result = self.resolve(refresh=True)
        self.assertEqual(result["verified"], 2)
        self.assertFalse(result["resolution"]["automatic"])

    def test_duplicate_signatures_do_not_force_merge_and_orcid_disagreement_stops(self):
        for i, w in enumerate(self.works):
            w["authorships"][0]["author"]["orcid"] = (
                "0000-0003-2968-2634" if i < 3 else "0000-0002-1825-0097")
        result = self.resolve()
        self.assertFalse(result["resolution"]["automatic"])
        self.assertIn("ORCID", result["resolution"]["reason"])

    def test_ai_only_when_requested_quoted_and_never_controls_author_id(self):
        self.ai.side_effect = None
        self.ai.return_value = json.dumps({"owner": "Invented Author", "evidence": "invented",
                                            "institution": "Fake University", "author_ids": ["A999"]})
        result = self.resolve(profile_ai=True)
        self.assertEqual(result["profile"]["name"], "Wei Wang")
        self.assertEqual(result["resolution"]["candidate"]["id"], "A100")
        self.assertNotIn("project-key", str(self.ai.call_args.args[2]))
        self.resolve(profile_ai=True)
        self.ai.assert_called_once()
        self.ai.side_effect = TimeoutError()
        result = self.resolve(profile_ai=True, refresh=True)
        self.assertIn("AI 辅助", str(result["profile"]["warnings"]))
        self.assertEqual(result["verified"], 4)

    def test_cancel_is_terminal_and_readonly_blocks_new_jobs(self):
        hold, started = threading.Event(), threading.Event()
        def delayed(url):
            started.set()
            hold.wait(timeout=2)
            return dict(url=url, text=self.html)
        self.fetch.side_effect = delayed
        key = self.api.post(self.start)
        self.assertTrue(started.wait(1))
        result = self.api.post(dict(action="author_resolve_cancel", **key))
        hold.set()
        self.assertEqual(result["status"], "cancelled")
        self.assertNotIn("profile_token", result)
        self.assertEqual(self.count_explorations(), 0)
        self.meta.assert_not_called()
        with self.assertRaises(ValueError):
            self.api.post(dict(action="author_resolve_poll", job_id="bad"))
        self.api.readonly = True
        with self.assertRaisesRegex(ValueError, "只读"):
            self.api.post(self.start)

    def test_homepage_ownership_in_multiple_fields(self):
        for label, name, org in [
            ("张 静-中山大学医学院", "张静", "中山大学"),
            ("Dr. Alice Taylor | Stanford University", "Alice Taylor", "Stanford University"),
            ("王睿涵-研究生部", "王睿涵", "河北科技师范学院"),
        ]:
            with self.subTest(label=label):
                html = f"<title>{label}</title><h1>{name}</h1>"
                self.assertEqual(author_resolution.page_owner(html, name + "\n" + org + "研究生部")[:2], (name, org))

    def test_icon_titles_and_contact_numbers_are_not_author_evidence(self):
        self.html = ("<title>Arvind Narayanan</title>" + "<svg><title>Chevron Up</title></svg>" * 16 +
                     "<h1>Arvind Narayanan (on leave)</h1><p>(123) 456-7890</p>"
                     "<p>Ph.D., University of Texas, Austin, 2009</p>"
                     "<footer>© 2026 The Trustees of Princeton University |</footer>")
        result = self.resolve()
        self.assertEqual((result["name"], result["institution"]), ("Arvind Narayanan", "Princeton University"))
        self.assertEqual(result["total"], 0)
        self.assertFalse(result["resolution"]["automatic"])
        self.meta.assert_not_called()

    def test_orcid_without_publications_needs_matching_owner_and_affiliation(self):
        orcid = "0000-0002-1825-0097"
        self.html = f"<title>Wei Wang | Sichuan University</title><h1>Wei Wang</h1><p>ORCID: {orcid}</p>"
        author = {"openalex_id": "A170", "name": "Wei Wang", "orcid": orcid,
                  "affiliations": ["College of Chemistry, Sichuan University"]}
        with patch.object(openalex, "get_authors_by_orcid", return_value=[author]):
            self.assertEqual(self.resolve()["resolution"]["candidate"]["id"], "A170")
            author["affiliations"] = ["Stanford University"]
            self.assertFalse(self.resolve(refresh=True)["resolution"]["automatic"])


class MetadataTest(unittest.TestCase):
    def test_bounded_queries_and_no_syntax_from_page(self):
        items = [{"title": 'Evidence " OR " for new materials: field study and mechanism ' + str(i)}
                 for i in range(100)]
        batches = list(author_metadata.title_phrases(items))
        self.assertTrue(batches)
        for batch in batches:
            self.assertLessEqual(len(batch), 18)
            self.assertLessEqual(len(" OR ".join(batch).encode()), 1200)
            for term in batch:
                self.assertEqual(term.count('"'), 2)
                self.assertNotIn(":", term)

    def test_single_flight_copy_and_transient_failure(self):
        store = author_metadata.MetadataStore()
        requests = []
        def load():
            requests.append(1)
            time.sleep(.05)
            return {"authors": ["A1"]}
        with ThreadPoolExecutor(max_workers=4) as pool:
            values = list(pool.map(lambda _: store.session().request("doi", "one", load), range(4)))
        self.assertEqual(len(requests), 1)
        values[0]["authors"].append("A2")
        self.assertEqual(store.session().find("doi", "one"), {"authors": ["A1"]})
        self.assertEqual(store.session().request("title", "a", lambda: []), [])
        self.assertEqual(store.session().request("title", "a", lambda: ["retry"]), ["retry"])
