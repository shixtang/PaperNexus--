"""Offline tests for author homepage evidence, profile parsing and verification."""

import gzip
import json
import socket
import ssl
import unittest
from pathlib import Path
from unittest.mock import patch

from core import author_discovery, author_homepage, author_intent, author_profile

FIXTURE = Path(__file__).parent / "fixtures" / "author_references.json"


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def openalex_work(row, name="Wei Wang", extra_authors=True):
    authorships = [{
        "author": {
            "id": f"https://openalex.org/{row['author_id']}" if row.get("author_id") else None,
            "display_name": name,
            "orcid": f"https://orcid.org/{row['orcid']}" if row.get("orcid") else None,
        },
        "institutions": [{"display_name": "Sichuan University"}],
        "raw_affiliation_strings": ["Sichuan University"],
    }]
    if extra_authors:
        authorships.append({
            "author": {
                "id": "https://openalex.org/A9999999999",
                "display_name": "Other Coauthor",
                "orcid": "https://orcid.org/0000-0000-0000-0001",
            },
            "institutions": [{"display_name": "Other University"}],
            "raw_affiliation_strings": ["Other University"],
        })
    return {
        "id": f"https://openalex.org/W{row['doi'].replace('/', '_')}",
        "doi": f"https://doi.org/{row['doi']}",
        "title": row["title"],
        "publication_year": row["year"],
        "primary_location": {"source": {"display_name": "Journal of Tests"}},
        "authorships": authorships,
    }


def crossref_item(row, name="Wei Wang"):
    author = {"given": "Wei", "family": "Wang"}
    if row.get("orcid"):
        author["ORCID"] = f"https://orcid.org/{row['orcid']}"
    return {
        "DOI": row["doi"],
        "title": [row["title"]],
        "issued": {"date-parts": [[row["year"]]]},
        "container-title": ["Journal of Tests"],
        "author": [author, {"given": "Other", "family": "Coauthor"}],
    }


class FakeResponse:
    def __init__(self, status=200, headers=None, chunks=None, payload=None):
        self.status = status
        self._headers = headers or {}
        self._chunks = list(chunks or [])
        self._payload = payload

    def getheaders(self):
        return list(self._headers.items())

    def read(self, n=-1):
        if self._chunks:
            return self._chunks.pop(0)
        return b""

    def json(self):
        return self._payload


class FakeJsonResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class FakePinnedConnection:
    def __init__(self, specs, calls):
        self._specs = specs
        self._calls = calls
        self._current = None

    def request(self, method, path, headers=None):
        self._calls.append((method, path, dict(headers or {})))

    def getresponse(self):
        self._current = self._specs.pop(0)
        return self._current

    def close(self):
        pass


def make_conn_factory(specs, calls, captured=None):
    def factory(host, ip, port=443, timeout=5.0, context=None):
        if captured is not None:
            captured.append({"host": host, "ip": ip, "port": port})
        return FakePinnedConnection(specs, calls)
    return factory


class AuthorProfileFixtureTest(unittest.TestCase):
    def setUp(self):
        self.fx = load_fixture()
        self.assertEqual(len(self.fx), 18)

    def test_same_title_preprint_needs_unique_volume_and_article_number(self):
        title = "Molecular transport in porous solids"
        raw = {"title": title, "year": 2023, "raw": title + ". J. Test. 2023, 304, 122332."}
        data = {"title": [title], "issued": {"date-parts": [[2023]]},
                "author": [{"given": "Wei", "family": "Wang"}]}
        preprint = author_profile._normalize_crossref_item(dict(data, DOI="10.5555/draft"))
        journal = author_profile._normalize_crossref_item(dict(data, DOI="10.5555/paper", volume="304", page="122332"))
        target = author_profile._identity_context({"name": "Wei Wang"}, ["Wei Wang"], {})
        verify = author_profile._verify_title_ref
        result = verify(raw, [preprint, journal], target)
        self.assertEqual((result["status"], result["doi"]), ("verified", "10.5555/paper"))
        self.assertEqual(verify(dict(raw, raw=title), [preprint, journal], target)["status"], "ambiguous")
        self.assertEqual(verify(raw, [preprint, dict(journal, volume="305")], target)["status"], "ambiguous")
        self.assertEqual(verify(raw, [dict(preprint, volume="304", first_page="122332"), journal],
                                target)["status"], "ambiguous")

    def test_real_fixture_only_matching_orcid_verified_and_coauthor_ids_excluded(self):
        works = {row["doi"]: openalex_work(row) for row in self.fx}
        target_orcid = "0000-0003-2968-2634"

        def fake_get(path, params, **kwargs):
            self.assertEqual(path, "/works")
            if "filter" in params and params["filter"].startswith("doi:"):
                dois = params["filter"][4:].split("|")
                return {"results": [works[d] for d in dois if d in works]}
            return {"results": []}

        text = (
            "Wei Wang\nProfessor, Sichuan University\n"
            f"ORCID: {target_orcid}\nEmail: wei.wang@example.edu\n"
        )
        data = {
            "query": "Wei Wang",
            "institution": "Sichuan University",
            "doi": "\n".join(row["doi"] for row in self.fx),
            "profile_text": text,
        }
        with patch("integrations.openalex._get", side_effect=fake_get), \
                patch("core.author_profile.requests.get", side_effect=AssertionError("no crossref")):
            profile = author_profile.build_profile(data, {"openalex": {"api_key": "k"}})

        self.assertEqual(set(profile), {
            "name", "institution", "department", "homepage", "emails", "orcids",
            "aliases", "coauthors", "topics", "history", "grants", "references",
            "warnings", "checked_at",
        })
        self.assertEqual(profile["orcids"], [target_orcid])
        self.assertEqual(profile["emails"], ["wei.wang@example.edu"])
        self.assertEqual(len(profile["references"]), 18)
        self.assertEqual(
            [r["doi"] for r in profile["references"]],
            [row["doi"] for row in self.fx],
        )
        verified = [r for r in profile["references"] if r["status"] == "verified"]
        conflicts = [r for r in profile["references"] if r["status"] == "conflict"]
        ambiguous = [r for r in profile["references"] if r["status"] == "ambiguous"]
        self.assertEqual(len(verified), 9)
        self.assertEqual(len(conflicts), 8)
        self.assertEqual(len(ambiguous), 1)
        expected_verified = {
            row["doi"] for row in self.fx if row["orcid"] == target_orcid
        }
        self.assertEqual({r["doi"] for r in verified}, expected_verified)
        for ref in verified:
            row = next(r for r in self.fx if r["doi"] == ref["doi"])
            self.assertEqual(ref["author_ids"], [row["author_id"]])
            self.assertNotIn("A9999999999", ref["author_ids"])
            self.assertEqual(ref["source"], "openalex")
            self.assertIn("Wei Wang", ref["authors"])
            self.assertNotIn("Other Coauthor", ref["author_ids"])
        # Every non-verified reference is still retained with a reason.
        for ref in conflicts + ambiguous:
            self.assertTrue(ref["reason"])
            self.assertEqual(ref["author_ids"], [])
        self.assertIsInstance(profile["checked_at"], str)
        serialized = json.dumps(profile, ensure_ascii=False)
        self.assertNotIn("api_key", serialized)
        self.assertNotIn("abstract_inverted_index", serialized)

    def test_18_no_doi_texts_parse_wrap_and_match_metadata_not_only_first_four(self):
        # Build 18 locally constructed numbered references (no DOI), with
        # line-wrapped titles, and mock Crossref/OpenAlex metadata lookups.
        lines = []
        for idx, row in enumerate(self.fx):
            title = row["title"]
            mid = len(title) // 2
            cut = title.find(" ", mid)
            if cut < 0:
                cut = mid
            lines.append(
                f"{idx + 1}. {title[:cut]}\n"
                f"{title[cut:]}. Journal of Tests, {row['year']}, 12(3): 100-110."
            )
        text = "Wei Wang\nORCID: 0000-0003-2968-2634\n\n代表性论文\n" + "\n".join(lines)

        def find_row(query):
            best = None
            best_score = 0.0
            for idx, row in enumerate(self.fx):
                score = author_profile._title_similarity(query, row["title"])
                if score > best_score:
                    best, best_score = idx, score
            return best if best_score >= 0.8 else None

        def fake_requests_get(url, params=None, **kwargs):
            self.assertIn("crossref", url)
            self.assertFalse(kwargs.get("allow_redirects", True))
            idx = find_row((params or {}).get("query.bibliographic", ""))
            # Crossref missing for rows 5, 10 and 18 -> OpenAlex fallback.
            if idx is None or idx in (4, 9, 17):
                return FakeJsonResponse({"message": {"items": []}})
            return FakeJsonResponse({"message": {"items": [crossref_item(self.fx[idx])]}})

        def fake_openalex_get(path, params, **kwargs):
            self.assertEqual(path, "/works")
            if "search" in params:
                idx = find_row(params["search"])
                if idx in (4, 9):
                    return {"results": [openalex_work(self.fx[idx])]}
                return {"results": []}
            return {"results": []}

        with patch("core.author_profile.requests.get", side_effect=fake_requests_get) as get, \
                patch("integrations.openalex._get", side_effect=fake_openalex_get):
            profile = author_profile.build_profile(
                {"query": "Wei Wang", "institution": "Sichuan University", "profile_text": text},
                {"openalex": {"api_key": "k"}},
            )
        self.assertGreaterEqual(get.call_count, 15)
        refs = profile["references"]
        self.assertEqual(len(refs), 18)
        verified = [r for r in refs if r["status"] == "verified"]
        ambiguous = [r for r in refs if r["status"] == "ambiguous"]
        unresolved = [r for r in refs if r["status"] == "unresolved"]
        conflicts = [r for r in refs if r["status"] == "conflict"]
        self.assertEqual(len(verified), 9)
        self.assertEqual(len(ambiguous), 1)
        self.assertEqual(len(unresolved), 1)
        self.assertEqual(len(conflicts), 7)
        # Papers after the first four are verified too.
        self.assertTrue(any(r["doi"] == self.fx[10]["doi"] for r in verified))
        self.assertTrue(any(r["doi"] == self.fx[13]["doi"] for r in verified))
        # Crossref verified references carry no OpenAlex author id (allowed).
        crossref_verified = [r for r in verified if r["source"] == "crossref"]
        self.assertTrue(crossref_verified)
        self.assertTrue(all(r["author_ids"] == [] for r in crossref_verified))
        # OpenAlex fallback row 5 verifies with its author id.
        fallback = next(r for r in verified if r["doi"] == self.fx[4]["doi"])
        self.assertEqual(fallback["source"], "openalex")
        self.assertEqual(fallback["author_ids"], [self.fx[4]["author_id"]])
        # Row 10 lacks ORCID and becomes ambiguous; row 18 stays unresolved.
        self.assertEqual(ambiguous[0]["doi"], self.fx[9]["doi"])
        self.assertEqual(unresolved[0]["status"], "unresolved")

    def test_html_table_plain_text_facts_and_bio_not_reference(self):
        html = """
        <html><body>
        <p>Dr. Wei Wang is a professor at Sichuan University.
        邮箱：wei.wang@example.edu ORCID: 0000-0003-2968-2634</p>
        <p>别名：W. Wang</p>
        <p>研究方向：催化, 计算化学</p>
        <p>合作者：Li Hua, Zhang San; ORCID: 0000-0009-9999-9999</p>
        <h2>教育经历</h2><ul><li>2015-2020 四川大学 博士</li></ul>
        <h2>科研项目</h2><p>国家自然科学基金面上项目 22000000</p>
        <h2>代表性论文</h2>
        <table>
          <tr><td>1</td><td><a href="https://doi.org/10.1000/abc1">Highly selective catalysis of organic molecules</a></td><td>J. Catal.</td><td>2021</td></tr>
          <tr><td>2</td><td>Catalytic synthesis without DOI in text</td><td>Chem. Sci.</td><td>2022</td><td>12(3): 45-67</td></tr>
        </table>
        <p>1. 2019年获得四川大学优秀教师奖</p>
        </body></html>
        """
        work_doi = {
            "doi": "https://doi.org/10.1000/abc1",
            "title": "Highly selective catalysis of organic molecules",
            "publication_year": 2021,
            "primary_location": {"source": {"display_name": "J. Catal."}},
            "authorships": [{
                "author": {"display_name": "Wei Wang", "orcid": "0000-0003-2968-2634",
                           "id": "https://openalex.org/A123"},
                "institutions": [{"display_name": "Sichuan University"}],
            }],
        }
        crossref_payload = {"message": {"items": [crossref_item({
            "doi": "10.1000/no-doi-2",
            "title": "Catalytic synthesis without DOI in text",
            "year": 2022,
            "orcid": "0000-0003-2968-2634",
        })]}}

        def fake_get(path, params, **kwargs):
            if "filter" in params:
                return {"results": [work_doi]}
            return {"results": []}

        with patch("integrations.openalex._get", side_effect=fake_get), \
                patch("core.author_profile.requests.get",
                      return_value=FakeJsonResponse(crossref_payload)):
            profile = author_profile.build_profile(
                {"query": "Wei Wang", "institution": "Sichuan University", "profile_text": html},
                {"openalex": {"api_key": "k"}},
            )
        self.assertEqual(profile["emails"], ["wei.wang@example.edu"])
        self.assertEqual(profile["orcids"], ["0000-0003-2968-2634"])
        self.assertIn("W. Wang", profile["aliases"])
        self.assertIn("催化", profile["topics"])
        self.assertIn("计算化学", profile["topics"])
        self.assertIn("Li Hua", profile["coauthors"])
        self.assertTrue(any("四川大学" in h for h in profile["history"]))
        self.assertTrue(any("国家自然科学基金" in g for g in profile["grants"]))
        self.assertEqual(len(profile["references"]), 2)
        self.assertEqual([r["status"] for r in profile["references"]], ["verified", "verified"])
        self.assertEqual(profile["references"][0]["doi"], "10.1000/abc1")
        self.assertEqual(profile["references"][0]["author_ids"], ["A123"])
        self.assertEqual(profile["references"][1]["doi"], "10.1000/no-doi-2")
        # Bio line with a year was not misidentified as a publication.
        self.assertFalse(any("优秀教师" in r["title"] for r in profile["references"]))

    def test_minimal_input_missing_id_chinese_name_conflicts_ambiguity_and_failures(self):
        def work(doi, title, authorships, year=2020):
            return {
                "doi": f"https://doi.org/{doi}",
                "title": title,
                "publication_year": year,
                "primary_location": {"source": {"display_name": "Journal"}},
                "authorships": authorships,
            }

        no_id_work = work("10.1000/ok", "A verifiable paper title", [{
            "author": {"display_name": "Dingguo Xu", "id": None, "orcid": None},
            "institutions": [],
        }])
        conflict_work = work("10.1000/bad", "Actual chemistry paper title", [{
            "author": {"display_name": "Wei Wang", "orcid": "0000-0003-2968-2634"},
            "institutions": [],
        }])
        not_author_work = work("10.1000/other", "Another paper title here", [{
            "author": {"display_name": "Somebody Else", "orcid": None},
            "institutions": [],
        }])
        ambiguous_work = work("10.1000/amb", "Ambiguous same name paper", [
            {"author": {"display_name": "Wei Wang", "id": "https://openalex.org/A1", "orcid": None},
             "institutions": []},
            {"author": {"display_name": "Wei Wang", "id": "https://openalex.org/A2", "orcid": None},
             "institutions": []},
        ])
        works = {
            "10.1000/ok": no_id_work,
            "10.1000/bad": conflict_work,
            "10.1000/other": not_author_work,
            "10.1000/amb": ambiguous_work,
        }

        def fake_get(path, params, **kwargs):
            if params.get("filter", "").startswith("doi:"):
                dois = params["filter"][4:].split("|")
                return {"results": [works[d] for d in dois if d in works]}
            return {"results": []}

        text = (
            "1. Completely unrelated title words here. Journal, 2020. https://doi.org/10.1000/bad\n"
            "2. Another paper title here. Journal, 2020. https://doi.org/10.1000/other\n"
            "3. Ambiguous same name paper. Journal, 2020. https://doi.org/10.1000/amb\n"
            "4. Missing metadata paper. Journal, 2020. https://doi.org/10.1000/missing\n"
        )
        with patch("integrations.openalex._get", side_effect=fake_get):
            chinese = author_profile.build_profile(
                {"query": "徐定国", "institution": "Sichuan University", "doi": "10.1000/ok"},
                {},
            )
        self.assertEqual(chinese["references"][0]["status"], "verified")
        self.assertEqual(chinese["references"][0]["author_ids"], [])
        self.assertTrue(any("Dingguo Xu" in a for a in chinese["references"][0]["authors"]))

        with patch("integrations.openalex._get", side_effect=fake_get):
            profile = author_profile.build_profile(
                {"query": "Wei Wang", "profile_text": text}, {}
            )
        statuses = {r["doi"]: r["status"] for r in profile["references"]}
        self.assertEqual(statuses["10.1000/bad"], "conflict")
        self.assertEqual(statuses["10.1000/other"], "conflict")
        self.assertEqual(statuses["10.1000/amb"], "ambiguous")
        self.assertEqual(statuses["10.1000/missing"], "unresolved")
        self.assertEqual(len(profile["references"]), 4)

        # Lookup failure must not leak raw exception text or secrets.
        def failing_get(path, params, **kwargs):
            raise RuntimeError("api_key=super-secret http://10.0.0.1/internal")

        with patch("integrations.openalex._get", side_effect=failing_get):
            failed = author_profile.build_profile(
                {"query": "Wei Wang", "doi": "10.1000/ok"}, {"openalex": {"api_key": "super-secret"}}
            )
        self.assertEqual(failed["references"][0]["status"], "unresolved")
        self.assertTrue(failed["warnings"])
        dumped = json.dumps(failed, ensure_ascii=False)
        self.assertNotIn("super-secret", dumped)
        self.assertNotIn("10.0.0.1", dumped)

    def test_homepage_fetch_only_explicit_and_fallback_warning(self):
        work = {
            "doi": "https://doi.org/10.1000/home",
            "title": "Homepage listed paper",
            "publication_year": 2021,
            "primary_location": {"source": {"display_name": "Journal"}},
            "authorships": [{"author": {"display_name": "Wei Wang", "orcid": "0000-0003-2968-2634"},
                             "institutions": []}],
        }

        def fake_get(path, params, **kwargs):
            return {"results": [work]}

        with patch("core.author_profile.author_homepage.fetch_homepage") as fetch, \
                patch("integrations.openalex._get", side_effect=fake_get):
            author_profile.build_profile(
                {"query": "Wei Wang", "homepage": "https://example.edu/wang",
                 "profile_text": "1. Homepage listed paper. Journal, 2021. 10.1000/home"},
                {},
            )
        fetch.assert_not_called()

        html = (
            "<html><body><p>Wei Wang ORCID: 0000-0003-2968-2634</p>"
            "<p>研究方向：材料化学</p>"
            "<p>1. Homepage listed paper. Journal, 2021. https://doi.org/10.1000/home</p>"
            "</body></html>"
        )
        with patch("core.author_profile.author_homepage.fetch_homepage",
                   return_value={"text": html, "url": "https://example.edu/wang", "warnings": []}), \
                patch("integrations.openalex._get", side_effect=fake_get):
            fetched = author_profile.build_profile(
                {"query": "Wei Wang", "homepage": "https://example.edu/wang",
                 "fetch_homepage": True},
                {},
            )
        self.assertEqual(fetched["homepage"], "https://example.edu/wang")
        self.assertEqual(fetched["references"][0]["status"], "verified")
        self.assertIn("材料化学", fetched["topics"])

        with patch("core.author_profile.author_homepage.fetch_homepage",
                   side_effect=author_homepage.HomepageError("主页连接失败或超时")), \
                patch("integrations.openalex._get", side_effect=fake_get):
            fallback = author_profile.build_profile(
                {"query": "Wei Wang", "homepage": "https://example.edu/wang",
                 "fetch_homepage": True,
                 "profile_text": "1. Homepage listed paper. Journal, 2021. 10.1000/home"},
                {},
            )
        self.assertEqual(fallback["references"][0]["status"], "verified")
        self.assertTrue(any("回退" in w for w in fallback["warnings"]))

    def test_ai_opt_in_never_verifies_or_overrides_identity(self):
        base = {"query": "Wei Wang", "institution": "Sichuan University",
                "profile_text": "Wei Wang ORCID: 0000-0003-2968-2634"}
        with patch("core.explore_ai._complete", side_effect=AssertionError("AI must be opt-in")) as complete:
            plain = author_profile.build_profile(base, {"llm": {"api_key": "k"}})
        complete.assert_not_called()
        self.assertEqual(plain["orcids"], ["0000-0003-2968-2634"])

        ai_output = json.dumps({
            "topics": ["Catalysis", "ORCID: 0000-0000-0000-0000"],
            "history": ["2010-2014 PhD at Example University"],
            "grants": ["Grant 12345"],
            "aliases": ["Alias Name", "evil@example.com"],
            "coauthors": ["Co Author"],
            "reference_nominations": [{
                "title": "AI nominated paper", "doi": "10.1000/nominated",
                "year": 2023, "status": "verified", "author_ids": ["A999"],
            }],
            "name": "Hacked Name",
            "orcids": ["0000-0000-0000-0000"],
        })
        with patch("core.explore_ai._complete", return_value=ai_output) as complete:
            profile = author_profile.build_profile(
                dict(base, profile_ai=True), {"llm": {"api_key": "secret-key"}}
            )
        complete.assert_called_once()
        payload = complete.call_args.args[2]
        self.assertNotIn("secret-key", json.dumps(payload))
        self.assertEqual(profile["name"], "Wei Wang")
        self.assertEqual(profile["orcids"], ["0000-0003-2968-2634"])
        self.assertIn("Catalysis", profile["topics"])
        self.assertIn("2010-2014 PhD at Example University", profile["history"])
        self.assertIn("Grant 12345", profile["grants"])
        self.assertNotIn("evil@example.com", profile["aliases"])
        self.assertNotIn("ORCID: 0000-0000-0000-0000", profile["topics"])
        nominated = [r for r in profile["references"] if r["source"] == "ai"]
        self.assertEqual(len(nominated), 1)
        self.assertEqual(nominated[0]["status"], "unresolved")
        self.assertEqual(nominated[0]["author_ids"], [])
        self.assertNotIn("verified", [r["status"] for r in profile["references"]])

        with patch("core.explore_ai._complete", side_effect=RuntimeError("key=secret-key")):
            failed = author_profile.build_profile(dict(base, profile_ai=True), {})
        self.assertEqual(failed["orcids"], ["0000-0003-2968-2634"])
        self.assertTrue(any("AI" in w for w in failed["warnings"]))
        self.assertNotIn("secret-key", json.dumps(failed, ensure_ascii=False))

    def test_sanitize_profile_strict_whitelist_and_limits(self):
        raw = {
            "name": "A" * 500,
            "institution": "Inst",
            "unknown": "drop me",
            "homepage": "http://example.com/unsafe",
            "emails": ["ok@example.com", "not-an-email", "x" * 300],
            "orcids": ["0000-0003-2968-2634", "bad"],
            "references": [{
                "title": "T" * 900,
                "doi": "https://doi.org/10.1000/X",
                "year": "2020",
                "author_ids": ["A123", "not-id", "A9999999999"],
                "status": "made-up",
                "reason": "R" * 900,
                "source": "openalex",
                "authors": ["A", 5, None],
                "raw_response": {"secret": "leak"},
            }, "bad-ref"],
            "warnings": [f"w{i}" for i in range(100)],
            "checked_at": "2026-01-01T00:00:00+00:00",
        }
        cleaned = author_profile.sanitize_profile(raw)
        self.assertEqual(len(cleaned["name"]), 200)
        self.assertNotIn("unknown", cleaned)
        self.assertEqual(cleaned["homepage"], "")
        self.assertEqual(cleaned["emails"], ["ok@example.com"])
        self.assertEqual(cleaned["orcids"], ["0000-0003-2968-2634"])
        self.assertEqual(len(cleaned["warnings"]), 40)
        ref = cleaned["references"][0]
        self.assertEqual(set(ref), {
            "title", "doi", "year", "journal", "author_ids", "status",
            "reason", "source", "authors",
        })
        self.assertEqual(len(ref["title"]), 500)
        self.assertEqual(ref["doi"], "10.1000/x")
        self.assertEqual(ref["year"], 2020)
        self.assertEqual(ref["author_ids"], ["A123", "A9999999999"])
        self.assertEqual(ref["status"], "unresolved")
        self.assertNotIn("raw_response", ref)
        self.assertEqual(cleaned["references"][1]["status"], "unresolved")
        self.assertEqual(author_profile.sanitize_profile("not a dict")["references"], [])


class AuthorHomepageSecurityTest(unittest.TestCase):
    def test_failed_ipv6_and_first_public_ipv4_try_another_pinned_address(self):
        ipv6 = "2606:4700:4700::1111"
        answers = [(socket.AF_INET6, 1, 6, "", (ipv6, 443, 0, 0)),
                   (socket.AF_INET, 1, 6, "", ("198.18.7.12", 443))]
        public = ["93.184.216.34", "93.184.216.35"]
        with patch.object(socket, "getaddrinfo", return_value=answers), \
                patch.object(author_homepage, "_lookup_public_a", return_value=public) as lookup, \
                patch.object(author_homepage, "_PinnedHTTPSConnection") as conn:
            conn.return_value.getresponse.side_effect = [
                TimeoutError(), ssl.SSLEOFError(), FakeResponse(200, {"content-type": "text/html"}, [b"ok"])]
            result = author_homepage.fetch_homepage("https://faculty.example.edu/staff/123")
            self.assertEqual(result["text"], "ok")
            self.assertEqual(lookup.call_args.args[0], "faculty.example.edu")
            self.assertEqual([call.args[:2] for call in conn.call_args_list],
                             [("faculty.example.edu", ip) for ip in [ipv6, *public]])
            self.assertEqual(conn.return_value.close.call_count, 3)

    def test_certificate_rejection_or_http_response_stops_address_retries(self):
        answers = [(socket.AF_INET, 1, 6, "", (ip, 443)) for ip in ("93.184.216.34", "93.184.216.35")]
        for response, message in [(ssl.SSLCertVerificationError(), "证书"), (FakeResponse(403), "403")]:
            with self.subTest(message=message), patch.object(socket, "getaddrinfo", return_value=answers), \
                    patch.object(author_homepage, "_PinnedHTTPSConnection") as conn:
                conn.return_value.getresponse.side_effect = [response]
                with self.assertRaisesRegex(author_homepage.HomepageError, message):
                    author_homepage.fetch_homepage("https://faculty.example.edu/staff")
                conn.assert_called_once()

    def test_faculty_profile_separates_long_byline_and_following_grant_dates(self):
        html = ("<p>王睿涵，博士毕业于四川大学化学学院。</p>"
                "<p>研究方向：1、人工智能和高通量技术；2、分子模拟与设计</p>"
                "<p>代表性成果：</p>"
                "<p>1. Ruihan Wang, Ming Yang, Feng Zhou, Xiaoyu Zhang, Wei Li. "
                "Molecular transport in porous solids. Materials Letters, 2019, 12, 300.</p>"
                "<p>在研项目：</p><p>1. 国家自然科学基金，分子设计，2025-2027。</p>")
        text, rows = author_profile._prepare_text(html)
        refs = author_profile._extract_from_text(text, "homepage", rows)
        self.assertEqual([(r["title"], r["year"]) for r in refs],
                         [("Molecular transport in porous solids", 2019)])
        facts = author_profile._parse_facts(text, "王睿涵", ["Ruihan Wang"])
        self.assertIn("四川大学", facts["history"])
        self.assertEqual(facts["topics"], ["人工智能和高通量技术", "分子模拟与设计"])
        self.assertEqual(len(facts["grants"]), 1)
        author = author_intent.parse_intent("找河北科技师范学院化学工程学院王睿涵的论文")["authors"][0]
        self.assertEqual((author["institution"], author["department"]), ("河北科技师范学院", "化学工程学院"))
        official = "Hebei Normal University of Science and Technology"
        self.assertIn(official, author_intent.institution_aliases(author["institution"]))
        self.assertTrue(author_discovery._alias_matches_text(official, official.replace(" and ", " & ")))

    def test_fake_ip_resolves_only_hostname_then_pins_public_cname(self):
        fake = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.6.197", 443))]
        answer = {"Status": 0, "Question": {"name": "chem.example.edu.cn.", "type": 1},
                  "Answer": [{"type": 5, "name": "chem.example.edu.cn.", "data": "edge.example.cn."},
                             {"type": 1, "name": "edge.example.cn.", "data": "93.184.216.34"}]}
        url = "https://chem.example.edu.cn/staff/123?lang=zh"
        with patch.object(socket, "getaddrinfo", return_value=fake), \
                patch("core.author_homepage.http.client.HTTPSConnection") as dns, \
                patch.object(author_homepage, "_request_once", return_value={"text": "ok"}) as request:
            dns.return_value.getresponse.return_value = FakeResponse(chunks=[json.dumps(answer).encode()])
            self.assertEqual(author_homepage.fetch_homepage(url)["text"], "ok")
            self.assertEqual(dns.call_args.args[0], "dns.alidns.com")
            self.assertEqual(dns.return_value.request.call_args.args[1],
                             "/resolve?name=chem.example.edu.cn&type=A")
            dns.return_value.close.assert_called_once()
            self.assertEqual(request.call_args.args[:2], (url, "93.184.216.34"))

    def test_fake_ip_cannot_bypass_private_address_or_redirect_checks(self):
        def ips(*values):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (v, 443)) for v in values]
        fake = "198.18.6.197"
        public = "93.184.216.34"
        url = "https://faculty.example.edu/staff"
        with patch.object(author_homepage, "_lookup_public_a") as lookup, \
                patch.object(author_homepage, "_request_once") as request, \
                patch.object(socket, "getaddrinfo") as resolve:
            with self.assertRaises(author_homepage.HomepageError):
                author_homepage.fetch_homepage("https://198.18.6.197/")
            resolve.return_value = ips(fake, "127.0.0.1")
            with self.assertRaises(author_homepage.HomepageError):
                author_homepage.fetch_homepage(url)
            resolve.return_value = ips(fake, "2606:4700:4700::1111")
            self.assertEqual(author_homepage.resolve_public_ip("faculty.example.edu"), "2606:4700:4700::1111")
            lookup.assert_not_called()
            resolve.return_value = ips(fake)
            for answers in ([], [fake], ["10.0.0.2"], [public, "169.254.169.254"]):
                lookup.return_value = answers
                with self.assertRaises(author_homepage.HomepageError):
                    author_homepage.fetch_homepage(url)
            request.assert_not_called()
            lookup.side_effect = [[public], ["192.168.0.1"]]
            request.return_value = {"redirect": "https://other.example.edu/profile"}
            with self.assertRaises(author_homepage.HomepageError):
                author_homepage.fetch_homepage(url)
            request.assert_called_once()

    def test_formatting_heavy_faculty_table_preserves_late_publications(self):
        html = ("<html><style>" + "x" * 110000 + "</style>"
                "<table><tr><td>简历</td><td><p>2008-2015年某大学任教</p></td></tr>"
                "<tr><td>代表性成果</td><td><p>曾获2016年教学奖，参编教材多部，2015。</p>"
                "<p>近期部分代表性论文：</p>"
                "<p>1. Diffusion of molecules in porous materials. J. Test. 2020, 12, 300–306.</p>"
                "<p>2. Optical spectroscopy in porous frameworks. J. Test. 2021, 12, 33–39.</p>"
                "</td></tr></table><p>【关闭】</p><p>Copyright©2013</p></html>")
        response = FakeResponse(200, {"content-type": "text/html"}, [html.encode()])
        with patch.object(author_homepage, "_public_endpoints", return_value=[("93.184.216.34", 5)]), \
                patch.object(author_homepage, "_PinnedHTTPSConnection",
                             side_effect=make_conn_factory([response], [], [])):
            fetched = author_homepage.fetch_homepage("https://faculty.example.edu/")
        text, rows = author_profile._prepare_text(fetched["text"])
        refs = author_profile._extract_from_text(text, "homepage", rows)
        self.assertEqual([r["year"] for r in refs], [2020, 2021])
        self.assertTrue(author_profile._parse_facts(text, "Jane Doe", ["Jane Doe"])["history"])

    def test_url_validation_blocks_ssrf_and_credentials(self):
        bad_urls = [
            "http://example.com/",
            "https://user:pass@example.com/",
            "https://example.com:8443/",
            "https://example.com/#fragment",
            "https://example.com/?token=abc",
            "https://example.com/?api_key=abc",
            "https://localhost/",
            "https://127.0.0.1/",
            "https://[::1]/",
            "https://169.254.169.254/latest/meta-data",
            "https://[::ffff:127.0.0.1]/",
            "https://[64:ff9b::7f00:1]/",
            "https://2130706433/",
            "https://0x7f.0.0.1/",
            "https://metadata.google.internal/",
            "https://printer.local/",
            "ftp://example.com/",
            "https:///missing-host",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(author_homepage.HomepageError):
                    author_homepage.validate_url(url)
        self.assertEqual(
            author_homepage.validate_url("https://example.edu/faculty?id=3"),
            "https://example.edu/faculty?id=3",
        )
        for ip in ("10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254",
                   "100.64.0.1", "0.0.0.0", "224.0.0.1", "::1", "fc00::1",
                   "fe80::1", "::ffff:10.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::1"):
            with self.subTest(ip=ip):
                with self.assertRaises(author_homepage.HomepageError):
                    author_homepage._validate_public_ip(ip)
        self.assertEqual(author_homepage._validate_public_ip("93.184.216.34"), "93.184.216.34")

    def test_dns_mixed_resolution_and_pinning(self):
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))]
        mixed = private + [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with patch("core.author_homepage.socket.getaddrinfo", return_value=private), \
                patch("core.author_homepage._PinnedHTTPSConnection",
                      side_effect=AssertionError("must not connect")) as conn:
            with self.assertRaises(author_homepage.HomepageError):
                author_homepage.fetch_homepage("https://example.edu/")
        conn.assert_not_called()
        with patch("core.author_homepage.socket.getaddrinfo", return_value=mixed), \
                patch("core.author_homepage._PinnedHTTPSConnection",
                      side_effect=AssertionError("must not connect")):
            with self.assertRaises(author_homepage.HomepageError):
                author_homepage.fetch_homepage("https://example.edu/")

        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        calls, captured = [], []
        specs = [FakeResponse(200, {"content-type": "text/html; charset=utf-8"},
                              [b"<html><body>hello</body></html>"])]
        with patch("core.author_homepage.socket.getaddrinfo", return_value=public), \
                patch("core.author_homepage._PinnedHTTPSConnection",
                      side_effect=make_conn_factory(specs, calls, captured)):
            result = author_homepage.fetch_homepage("https://example.edu/faculty")
        self.assertIn("hello", result["text"])
        self.assertEqual(result["url"], "https://example.edu/faculty")
        self.assertEqual(captured[0], {"host": "example.edu", "ip": "93.184.216.34", "port": 443})
        self.assertEqual(calls[0][0], "GET")

    def test_redirects_revalidated_and_limited(self):
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        calls, captured = [], []
        specs = [FakeResponse(302, {"location": "https://127.0.0.1/secret"})]
        with patch("core.author_homepage.socket.getaddrinfo", return_value=public), \
                patch("core.author_homepage._PinnedHTTPSConnection",
                      side_effect=make_conn_factory(specs, calls, captured)):
            with self.assertRaises(author_homepage.HomepageError):
                author_homepage.fetch_homepage("https://example.edu/start")
        self.assertEqual(len(captured), 1)

        calls, captured = [], []
        specs = [FakeResponse(302, {"location": f"https://example.edu/{i}"}) for i in range(5)]
        with patch("core.author_homepage.socket.getaddrinfo", return_value=public), \
                patch("core.author_homepage._PinnedHTTPSConnection",
                      side_effect=make_conn_factory(specs, calls, captured)):
            with self.assertRaises(author_homepage.HomepageError):
                author_homepage.fetch_homepage("https://example.edu/start")
        self.assertEqual(len(captured), 4)

        # Redirect to a sensitive/query/credential URL is rejected.
        calls, captured = [], []
        specs = [FakeResponse(301, {"location": "https://user:pass@example.edu/x"})]
        with patch("core.author_homepage.socket.getaddrinfo", return_value=public), \
                patch("core.author_homepage._PinnedHTTPSConnection",
                      side_effect=make_conn_factory(specs, calls, captured)):
            with self.assertRaises(author_homepage.HomepageError):
                author_homepage.fetch_homepage("https://example.edu/start")
        self.assertEqual(len(captured), 1)

    def test_size_content_type_and_compression_bomb_limits(self):
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

        def fetch_with(response):
            calls, captured = [], []
            with patch("core.author_homepage.socket.getaddrinfo", return_value=public), \
                    patch("core.author_homepage._PinnedHTTPSConnection",
                          side_effect=make_conn_factory([response], calls, captured)):
                return author_homepage.fetch_homepage("https://example.edu/")

        with self.assertRaises(author_homepage.HomepageError):
            fetch_with(FakeResponse(200, {"content-type": "application/octet-stream"}, [b"x"]))
        with self.assertRaises(author_homepage.HomepageError):
            fetch_with(FakeResponse(200, {"content-type": "text/html",
                                          "content-length": str(5 * 1024 * 1024)}, []))
        with self.assertRaises(author_homepage.HomepageError):
            fetch_with(FakeResponse(200, {"content-type": "text/html"},
                                    [b"x" * 65536] * 20))
        bomb = gzip.compress(b"\0" * (1024 * 1024))
        with self.assertRaises(author_homepage.HomepageError):
            fetch_with(FakeResponse(200, {"content-type": "text/html",
                                          "content-encoding": "gzip"}, [bomb]))
        huge = gzip.compress(b"\0" * (3 * 1024 * 1024))
        with self.assertRaises(author_homepage.HomepageError):
            fetch_with(FakeResponse(200, {"content-type": "text/html",
                                          "content-encoding": "gzip"}, [huge]))
        with self.assertRaises(author_homepage.HomepageError):
            fetch_with(FakeResponse(200, {"content-type": "text/html",
                                          "content-encoding": "br"}, [b"data"]))
        ok = fetch_with(FakeResponse(200, {"content-type": "text/html; charset=utf-8",
                                           "content-encoding": "gzip"},
                                     [gzip.compress(b"<html>ok</html>")]))
        self.assertIn("ok", ok["text"])


if __name__ == "__main__":
    unittest.main()
