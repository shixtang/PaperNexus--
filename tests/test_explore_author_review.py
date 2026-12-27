"""End-to-end profile, identity feedback and version tests with no network."""
import json
from unittest.mock import patch

from core import author_evidence, author_profile, explore_ai
from integrations import openalex
from test_explore_scholars import ScholarTestBase, authorship, work
from test_explore_author_evidence import FakeOpenAlex


class ProfileApiTest(ScholarTestBase):
    def setUp(self):
        super().setUp()
        self.api = self.ctx.explorer
        self.primary = work(41, "Catalysis on solid surfaces", [
            authorship("A101", "Xin Wang", affil="College of Chemistry, Sichuan University"),
            authorship("A110", "Alex Carter"),
        ])
        self.other = work(42, "Control of autonomous vehicles", [
            authorship("A101", "Xin Wang", affil="School of Cyber Science, Sichuan University"),
            authorship("A110", "Alex Carter", affil="College of Chemistry, Sichuan University"),
        ])
        stub = FakeOpenAlex(
            main_pages={"*": {"results": [self.primary, self.other], "meta": {"count": 2}}},
            doi_results={"10.5555/s41": [self.primary]},
        )
        for obj, method, side in ((openalex, "_get", stub),
                                  (explore_ai, "_complete", AssertionError("unexpected model"))):
            p = patch.object(obj, method, side_effect=side)
            p.start()
            self.addCleanup(p.stop)
        self.body = dict(action="create", query="Xin Wang", mode="sentence",
                         author_name="Xin Wang", author_id="A101", sources=["openalex"],
                         author_evidence=True, agent=False, use_ai=False)

    def parse(self):
        return self.api.post(dict(action="author_profile", query="王欣",
            institution="四川大学", department="化学学院",
            profile_text="opaque private biography", doi="10.5555/s41"))

    def test_discover_prefers_verified_doi_with_linked_author(self):
        parsed = self.parse()
        profile = parsed["profile"]
        profile["references"].insert(0, dict(profile["references"][0], doi="10.5555/no-id", author_ids=[]))
        with patch.object(self.api, "_resolve_profile_token", return_value=profile), \
                patch("core.author_discovery.discover", return_value={"authors": []}) as discover:
            body = dict(action="author_discover", query="王欣", profile_token=parsed["profile_token"])
            self.api.post(body)
            self.assertEqual(discover.call_args.args[0]["doi"], "10.5555/s41")
            self.api.post(dict(body, doi="10.5555/manual"))
            self.assertEqual(discover.call_args.args[0]["doi"], "10.5555/manual")

    def test_parse_discover_save_reuse_and_correct_across_versions(self):
        parsed = self.parse()
        token = parsed["profile_token"]
        self.assertEqual(parsed["profile"]["references"][0]["status"], "verified")
        with patch("core.author_discovery.discover", return_value={
                "authors": [{"id": "A102", "name": "Xin Wang", "author_ids": ["A102"]}],
                "warnings": []}):
            candidates = self.api.post(dict(action="author_discover", query="王欣", profile_token=token))
        first = candidates["authors"][0]
        self.assertEqual(first["id"], "A101")
        saved = self.api.post(dict(action="scholar_save", author=first, profile_token=token))
        self.assertTrue(saved["scholars"][0]["author_profile"]["references"])
        eid = self.api.post(dict(self.body, profile_token=token))["id"]
        result = self.wait_ready(eid)
        self.assertEqual(result["author_filters"]["identity"]["reference_matched"], 1)
        self.assertNotIn("opaque private biography", json.dumps(result))
        self.assertNotIn(token, json.dumps(result))
        self.assertEqual([p["author_identity"]["status"] for p in result["papers"]], ["confirmed", "excluded"])
        key = result["papers"][0]["key"]
        mark = dict(action="author_decision", id=eid, version=1, key=key, decision="excluded")
        with self.assertRaises(ValueError):
            self.api.post(dict(mark, key="not-in-the-exploration"))
        self.api.post(dict(mark, decision="confirmed"))
        self.api.post(mark)
        modified = self.api.read(eid)
        corrected = next(p for p in modified["papers"] if p["key"] == key)
        self.assertNotIn("用户手动确认作者身份", corrected["author_identity"]["reasons"])
        self.assertEqual(corrected["agent_checks"][0]["status"], "unmet")
        self.assertEqual(modified["author_filters"]["identity"]["reference_matched"], 0)
        self.assertEqual(modified["author_filters"]["identity"]["counts"]["excluded"], 2)
        self.api.post(dict(action="update", id=eid))
        current = self.wait_ready(eid)
        by_key = {p["key"]: p for p in current["papers"]}
        self.assertTrue(by_key[key]["author_identity"]["manual"])
        with self.assertRaises(ValueError):
            self.api.post(mark)
        self.api.post(dict(mark, version=2, decision="reset"))
        current = self.api.read(eid)
        self.assertEqual(current["author_filters"]["identity"]["counts"]["confirmed"], 1)
        self.assertEqual(self.api.read(eid, 1)["author_filters"]["identity"]["counts"]["confirmed"], 0)
        fresh = self.api.post(dict(self.body, profile_scholar_id="A101"))["id"]
        self.assertEqual(self.wait_ready(fresh)["author_filters"]["identity"]["reference_matched"], 1)
        with patch.object(explore_ai, "_complete", return_value="请检查异名") as completion:
            response = self.api.post(dict(action="author_review", id=fresh, version=1, key=key))
            self.assertIn("异名", response["advice"])
            completion.assert_called_once()
        self.assertFalse(self.api.read(fresh)["papers"][0]["author_identity"]["manual"])

    def test_correct_only_unresolved_and_keep_original_profile(self):
        parsed = self.parse()
        body = dict(action="author_profile", query="王欣",
                    previous_profile_token=parsed["profile_token"],
                    profile_text="1. 10.5555/s41\n2. 10.5555/unmatched")
        response = self.api.post(body)
        self.assertNotEqual(response["profile_token"], parsed["profile_token"])
        revised = response["profile"]
        self.assertEqual(revised["institution"], "四川大学")
        self.assertEqual(revised["references"][0], parsed["profile"]["references"][0])
        self.assertEqual(len(revised["references"]), 2)
        self.assertEqual(revised["references"][1]["status"], "unresolved")
        only_new = self.api.post(dict(body, profile_text="10.5555/other"))["profile"]
        self.assertEqual([r["doi"] for r in only_new["references"]], ["10.5555/s41", "10.5555/other"])
        for change in (dict(query="Alice Brown"), dict(previous_profile_token="wrong"),
                       dict(profile_text=" "), dict(fetch_homepage=True)):
            with self.assertRaises(ValueError):
                self.api.post(dict(body, **change))

    def test_blocked_homepage_without_paste_does_not_count_as_parsed(self):
        with patch("core.author_homepage._lookup_public_a", return_value=[]), \
             patch("core.author_homepage.socket.getaddrinfo",
                   return_value=[(2, 1, 6, "", ("198.18.6.197", 443))]):
            with self.assertRaisesRegex(ValueError, "解析粘贴内容"):
                self.api.post(dict(action="author_profile", query="王欣",
                                   homepage="https://example.edu/x", fetch_homepage=True))

    def test_shared_name_requires_consistent_identifiers_and_signature(self):
        profile = dict(name="王欣", aliases=["Xin Wang"], institution="四川大学", department="化学学院")
        target = author_profile._identity_context(profile, profile["aliases"], {})
        for place in ("School of Cyber Science, Sichuan University",
                      "Department of Chemistry, Sichuan University of Science and Engineering"):
            signature = authorship("A101", "Xin Wang", affil=place)
            result = author_profile._evaluate_authorship({"authorships": [signature]}, target)
            self.assertNotEqual(result["status"], "verified", place)
        self.assertFalse(author_profile._name_matches("王欣然", ["王欣", "Xin Wang"]))
        ctx = author_evidence.build_context(dict(profile, orcids=["0000-0003-2968-2634"],
            references=[dict(title="催化体系的热力学性质", year=2024, status="verified")]),
            dict(author_id="A101"))
        self.assertIsNone(author_evidence.find_reference(dict(title="催化体系的热力学性质", year=2015), ctx))
        self.assertIsNotNone(author_evidence.find_reference(dict(title="催化体系的热力学性质", year=2024), ctx))
        mismatch = authorship("A101", "Xin Wang", affil="College of Chemistry, Sichuan University")
        mismatch["author"]["orcid"] = "0000-0002-1825-0097"
        identity = author_evidence.evaluate_work({"year": "online"}, {"authorships": [mismatch]}, ctx)["identity"]
        self.assertEqual(identity["status"], "review")
        self.assertIn("ORCID", str(identity["conflicts"]))

    def test_split_ids_school_history_and_similar_names_do_not_prove_identity(self):
        ctx = author_evidence.build_context(dict(name="Xin Wang", institution="四川大学",
            department="化学学院", history=["2004年至今 四川大学化学学院工作"],
            coauthors=["Jane Doe"], references=[
                dict(title="One", author_ids=["A101"], status="verified"),
                dict(title="Two", author_ids=["A102"], status="verified")]))
        for name in ("Zi-Xin Wang", "Xin Long Wang", "Xing Wang", "Xinqin Wang"):
            self.assertFalse(author_evidence._names_match(name, ctx["names"]), name)
        for author in (authorship("A101", "Xin Wang", affil="Sichuan University"),
                       authorship("A303", "Xin Wang", affil="")):
            raw = {"authorships": [author]}
            if not author["raw_affiliation_strings"]:
                raw["authorships"].append(authorship("A202", "Jane Doe"))
            identity = author_evidence.evaluate_work({"year": 2024}, raw, ctx)["identity"]
            self.assertEqual(identity["status"], "review")

    def test_token_scope_expiry_untrusted_payload_readonly(self):
        token = self.parse()["profile_token"]
        for changed in [dict(profile_token="bogus"), dict(profile_token=token, author_id="A999"),
                        dict(profile_token=token, author_name="Alice Brown")]:
            with self.assertRaises(ValueError):
                self.api.post(dict(self.body, **changed))
        self.api._profile_tokens[token]["expires"] = 0
        with self.assertRaises(ValueError):
            self.api.post(dict(self.body, profile_token=token))
        self.assertEqual(self.count_explorations(), 0)
        eid = self.api.post(dict(self.body, author_profile={"name": "forged",
            "references": [{"doi": "10.5555/s42", "status": "verified"}]}))["id"]
        self.assertFalse(self.wait_ready(eid)["item"]["author_profile"]["references"])
        with patch.object(self.api, "readonly", True):
            for action in ["author_decision", "author_review", "author_profile"]:
                with self.assertRaisesRegex(ValueError, "只读"):
                    self.api.post(dict(action=action, id=eid, version=1, query="王欣", profile_ai=True))

    def test_same_title_different_doi_and_cross_domain_holdouts(self):
        for name, department, institution in [
            ("Emily Chen", "Computer Science", "University of Toronto"),
            ("Michael Lee", "Pathology", "Stanford University"),
            ("Sofia Rossi", "Physics", "University of Milan"),
            ("Xin Wang", "Chemistry", "Sichuan University"),
        ]:
            with self.subTest(department=department):
                context = author_evidence.build_context(dict(
                    name=name, institution=institution, department="Department of " + department,
                    coauthors=["Ellen Ivanova"], references=[dict(
                        doi="10.5555/ref", title="Common article title", status="verified")]))
                paper = dict(doi="10.5555/held", title="Common article title")
                self.assertIsNone(author_evidence.find_reference(paper, context))
                right = authorship("A401", name, affil=f"Department of {department}, {institution}")
                wrong = authorship("A402", name, affil="Department of Geography, " + institution)
                co = authorship("A403", "Ellen Ivanova", affil=right["raw_affiliation_strings"][0])
                for author, expected in [(right, "confirmed"), (wrong, "excluded")]:
                    verdict = author_evidence.evaluate_work(paper, {"authorships": [author, co]}, context)
                    self.assertEqual(verdict["identity"]["status"], expected)
        for different in ["Xing Wang", "Xinqin Wang"]:
            self.assertFalse(author_profile._name_matches(different, ["Xin Wang", "王欣"]))
