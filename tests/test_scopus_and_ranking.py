"""Regression tests for Scopus Search source, stemming, branch anti-dilution,
quality-aware ranking, and 3-round agent upgrades (offline, all mocked)."""

import json
import unittest
from unittest.mock import MagicMock, patch

from core import explore_agent, explore_search
from integrations import elsevier


class _Resp:
    def __init__(self, status_code=200, json_data=None, headers=None):
        self.status_code = status_code
        self._json = json_data
        self.headers = headers or {}

    def json(self):
        return self._json

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ScopusSearchTests(unittest.TestCase):
    def setUp(self):
        elsevier._reset_state()
        limiter = MagicMock()
        limiter.acquire.return_value = True
        p = patch("integrations.elsevier.get_domain_limiter", return_value=limiter)
        p.start()
        self.addCleanup(p.stop)

    def test_build_scopus_query_handles_short_long_and_filters(self):
        q1 = elsevier.build_scopus_query(
            "epoxy water diffusion", start_year=2023, end_year=2026, kind="article", issns=["0927-0256"]
        )
        self.assertIn("TITLE-ABS-KEY(epoxy AND water AND diffusion)", q1)
        self.assertIn("PUBYEAR > 2022", q1)
        self.assertIn("PUBYEAR < 2027", q1)
        self.assertIn("DOCTYPE(ar)", q1)
        self.assertIn("ISSN(09270256)", q1)

        q2 = elsevier.build_scopus_query(
            "epoxy polymer microscopic diffusion chain mobility free volume hydrogen bonding"
        )
        self.assertNotIn("microscopic", q2.lower())
        self.assertIn(" OR ", q2)

        q3 = elsevier.build_scopus_query("epoxy resin micro diffusion mechanism")
        self.assertEqual(q3, "TITLE-ABS-KEY(epoxy AND resin AND diffusion)")

        q4 = elsevier.build_scopus_query("epoxy molecular diffusion free volume")
        self.assertEqual(q4, "TITLE-ABS-KEY(epoxy AND molecular AND diffusion AND (free OR volume))")

    def test_search_scopus_default_relevancy_uses_start_pagination(self):
        payload = {
            "search-results": {
                "opensearch:totalResults": "40",
                "entry": [
                    {
                        "prism:doi": "10.1016/j.commatsci.2024.112809",
                        "dc:title": "Water diffusion in amine-cured epoxy resins",
                        "author": [{"authname": "Afsharhashemkhani A."}, {"authname": "Jamal-Omidi M."}],
                        "prism:publicationName": "Computational Materials Science",
                        "prism:issn": "09270256",
                        "prism:coverDate": "2024-02-01",
                        "citedby-count": "30",
                        "openaccessFlag": False,
                        "subtype": "ar",
                        "dc:description": "We investigate water sorption and diffusion mechanisms in amine-cured epoxy resins using molecular dynamics simulations.",
                    }
                ]
                * 25,
            }
        }
        state = {}
        with patch("integrations.elsevier.requests.get", return_value=_Resp(200, payload)) as get:
            papers, has_more = elsevier.search_scopus("epoxy water diffusion", "SECRET_K", limit=25, cursor_state=state)
        self.assertEqual(len(papers), 25)
        self.assertTrue(has_more)
        self.assertEqual(papers[0]["abstract_source"], "Elsevier Scopus API")
        self.assertIn("Afsharhashemkhani A.", papers[0]["authors"])
        self.assertEqual(papers[0]["issns"], ["0927-0256"])
        sent_params = get.call_args.kwargs["params"]
        self.assertEqual(sent_params["view"], "COMPLETE")
        self.assertEqual(sent_params["sort"], "relevancy")
        self.assertEqual(sent_params["start"], 0)
        self.assertNotIn("cursor", sent_params)

        # Past the 5000 start cap, return empty without issuing a request
        with patch("integrations.elsevier.requests.get") as get_cap:
            cap_papers, cap_more = elsevier.search_scopus(
                "epoxy water diffusion", "SECRET_K", offset=5000, limit=25, cursor_state=state
            )
        self.assertEqual(cap_papers, [])
        self.assertFalse(cap_more)
        get_cap.assert_not_called()

    def test_search_scopus_non_relevancy_sort_uses_cursor(self):
        payload = {
            "search-results": {
                "opensearch:totalResults": "40",
                "cursor": {"@next": "NEXT_CUR"},
                "entry": [
                    {
                        "prism:doi": "10.1016/j.commatsci.2024.112809",
                        "dc:title": "Water diffusion in amine-cured epoxy resins",
                        "prism:publicationName": "Computational Materials Science",
                        "prism:coverDate": "2024-02-01",
                        "citedby-count": "30",
                        "subtype": "ar",
                    }
                ]
                * 25,
            }
        }
        state = {}
        with patch("integrations.elsevier.requests.get", return_value=_Resp(200, payload)) as get:
            papers, has_more = elsevier.search_scopus(
                "epoxy water diffusion", "SECRET_K", limit=25, cursor_state=state, sort="-citedby-count"
            )
        self.assertEqual(len(papers), 25)
        self.assertTrue(has_more)
        self.assertEqual(state["cursor"], "NEXT_CUR")
        sent_params = get.call_args.kwargs["params"]
        self.assertEqual(sent_params["sort"], "-citedby-count")
        self.assertEqual(sent_params["cursor"], "*")
        self.assertNotIn("start", sent_params)

    def test_search_scopus_falls_back_to_standard_on_403(self):
        std_payload = {
            "search-results": {
                "opensearch:totalResults": "1",
                "entry": [
                    {
                        "prism:doi": "10.1016/j.test.1",
                        "dc:title": "Epoxy resin diffusion study",
                        "dc:creator": "Smith A.",
                        "prism:publicationName": "Polymer",
                        "prism:coverDate": "2025-01-01",
                        "citedby-count": "5",
                        "subtype": "ar",
                    }
                ],
            }
        }
        state = {}
        with patch(
            "integrations.elsevier.requests.get",
            side_effect=[_Resp(403), _Resp(200, std_payload)],
        ) as get:
            papers, has_more = elsevier.search_scopus("epoxy diffusion", "KEY", cursor_state=state)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(state["view"], "STANDARD")
        self.assertEqual(len(papers), 1)
        self.assertFalse(has_more)

    def test_explore_search_skips_scopus_without_key_gracefully(self):
        oa_resp = {
            "results": [
                {
                    "id": "https://openalex.org/W1",
                    "doi": "https://doi.org/10.1/a",
                    "title": "Epoxy diffusion",
                    "publication_year": 2025,
                }
            ]
        }
        with patch("core.explore_search._get", return_value=oa_resp):
            res = explore_search.search(dict(query="epoxy diffusion", sources=["openalex", "scopus"], limit=10))
        self.assertEqual(len(res["papers"]), 1)
        self.assertTrue(any("Elsevier API Key" in w for w in res["warnings"]))

    def test_scopus_not_starved_by_checkpoint_count_in_multi_query(self):
        # Even with 3 queries and a tight pause_every=150, Scopus must run in batch 1.
        called_sources = []

        def fake_get(src, path, args, key):
            called_sources.append(src)
            if src == "openalex":
                return {
                    "results": [
                        {"id": f"https://openalex.org/W{len(called_sources)}_{i}",
                         "doi": f"https://doi.org/10.1/oa.{len(called_sources)}.{i}",
                         "title": f"OA Epoxy {len(called_sources)} {i}", "publication_year": 2025}
                        for i in range(100)
                    ]
                }
            return {
                "message": {
                    "items": [
                        {"DOI": f"10.2/cr.{len(called_sources)}.{i}",
                         "title": [f"CR Epoxy {len(called_sources)} {i}"],
                         "issued": {"date-parts": [[2025]]}}
                        for i in range(100)
                    ]
                }
            }

        class FakeExtra:
            @staticmethod
            def search_page(src, text, **kw):
                called_sources.append(src)
                return ([{
                    "doi": "10.1016/j.conbuildmat.2024.138645",
                    "title": "Fame Durability Epoxy MD",
                    "abstract": "Water diffusion mechanism in epoxy polymer networks studied by molecular dynamics.",
                    "year": 2024,
                    "sources": ["scopus"],
                }], False)

        with patch("core.explore_search._get", side_effect=fake_get), \
                patch("core.explore_search._extra_module", return_value=FakeExtra):
            res = explore_search.search(
                dict(
                    query="epoxy diffusion",
                    keywords="epoxy diffusion",
                    extra_queries=["epoxy free volume", "epoxy water"],
                    sources=["openalex", "crossref", "scopus"],
                    limit=0,
                    pause_every=150,
                    pause_seconds=0,
                    elsevier_api_key="els-k",
                )
            )
        self.assertIn("scopus", called_sources)
        self.assertEqual(called_sources[0], "scopus")
        self.assertTrue(any(p["doi"] == "10.1016/j.conbuildmat.2024.138645" for p in res["papers"]))

    def test_scopus_pulls_three_subpages_per_turn_in_paginated_mode(self):
        scopus_offsets = []

        def fake_get(src, path, args, key):
            return {
                "results": [
                    {"id": f"https://openalex.org/W{i}", "doi": f"https://doi.org/10.1/oa.{i}",
                     "title": f"OA Epoxy {i}", "publication_year": 2025}
                    for i in range(100)
                ]
            }

        class FakeExtra:
            @staticmethod
            def search_page(src, text, **kw):
                off = kw.get("offset", 0)
                scopus_offsets.append(off)
                items = [
                    {
                        "doi": f"10.1016/j.sc.{off + i}",
                        "title": f"Scopus Epoxy Diffusion {off + i}",
                        "abstract": "Epoxy resin water diffusion molecular dynamics.",
                        "year": 2025,
                        "sources": ["scopus"],
                    }
                    for i in range(25)
                ]
                return items, (off + 25 < 200)

        with patch("core.explore_search._get", side_effect=fake_get), \
                patch("core.explore_search._extra_module", return_value=FakeExtra):
            res = explore_search.search(
                dict(
                    query="epoxy diffusion",
                    sources=["openalex", "scopus"],
                    limit=0,
                    pause_every=150,
                    pause_seconds=0,
                    elsevier_api_key="els-k",
                )
            )
        # First turn pulls 3 consecutive Scopus pages (offsets 0, 25, 50 = 75 items) before OpenAlex's 100
        self.assertEqual(scopus_offsets[:3], [0, 25, 50])
        self.assertGreaterEqual(len(res["papers"]), 175)

    def test_intent_screening_handles_epoxies_and_phrase_proximity_safely(self):
        from core import explore_intent

        # -y/-ies pluralization works for base terms like epoxy -> epoxies
        self.assertTrue(explore_intent.match(explore_intent.norm("Water Diffusion Confined in Epoxies"), "epoxy"))

        # Even with phrase-heavy concepts (like EXP 15), Macromolecules 2026 & Fame 2024 survive via
        # close same-sentence proximity, while short-acronym disambiguation ('AI agent') stays strict.
        rule = {
            "queries": ["epoxy water diffusion molecular dynamics"],
            "concepts": [
                {"label": "环氧树脂", "terms": ["epoxy resin", "epoxy polymer", "epoxy network"]},
                {"label": "微观扩散", "terms": ["diffusion mechanism", "molecular diffusion"]},
            ],
            "exclude": ["review"],
            "cas": [],
            "jcr": [],
            "scu": [],
            "top": False,
            "limit": 0,
            "note": "",
        }
        res = {
            "papers": [
                {
                    "doi": "10.1021/acs.macromol.6c00072",
                    "title": "Mechanism Study of Water Diffusion in Cross-Linked Epoxy Networks via Molecular Dynamics",
                    "abstract": "Water diffusion in highly cross-linked epoxy networks was investigated.",
                    "journal": "Macromolecules",
                },
                {
                    "doi": "10.1016/j.conbuildmat.2024.138645",
                    "title": "Durability of epoxy and vinyl ester polymers in wet environments: Molecular dynamics simulations",
                    "abstract": "Diffusion mechanism and molecular diffusion of water molecules in polymer networks.",
                    "journal": "Construction and Building Materials",
                },
                {
                    "doi": "10.1/unrelated",
                    "title": "Thermal conductivity of copper alloys",
                    "abstract": "No polymer or transport.",
                    "journal": "Metals",
                },
            ],
            "warnings": [],
        }
        explore_intent.screen(res, rule, "fake.db")
        kept_dois = [p["doi"] for p in res["papers"]]
        self.assertIn("10.1021/acs.macromol.6c00072", kept_dois)
        self.assertIn("10.1016/j.conbuildmat.2024.138645", kept_dois)
        self.assertNotIn("10.1/unrelated", kept_dois)

        # Short-acronym disambiguation must NOT loosen 'AI agent' across unrelated words
        ai_rule = dict(
            rule,
            concepts=[{"label": "智能体", "terms": ["AI agent", "LLM agent"]}],
        )
        ai_res = {
            "papers": [
                {
                    "doi": "10.1/false-ai",
                    "title": "AI models predict curing agent effects in coatings",
                    "abstract": "Machine learning predicts curing agent dosage.",
                    "journal": "Coatings",
                },
                {
                    "doi": "10.1/true-ai",
                    "title": "Autonomous AI Agents for Materials Discovery",
                    "abstract": "We design an AI agent for MOF synthesis.",
                    "journal": "Nature",
                },
            ],
            "warnings": [],
        }
        explore_intent.screen(ai_res, ai_rule, "fake.db")
        self.assertEqual([p["doi"] for p in ai_res["papers"]], ["10.1/true-ai"])

    def test_cross_domain_generalization_batteries_perovskite_mof(self):
        from core import explore_intent

        # Scopus query builder preserves domain terms across batteries, MOFs, perovskites, catalysis
        self.assertEqual(
            elsevier.build_scopus_query("perovskite defect passivation"),
            "TITLE-ABS-KEY(perovskite AND defect AND passivation)",
        )
        self.assertEqual(
            elsevier.build_scopus_query("MOF CO2 adsorption separation mechanism"),
            "TITLE-ABS-KEY(MOF AND CO2 AND adsorption AND separation)",
        )
        self.assertEqual(
            elsevier.build_scopus_query("solid electrolyte lithium transport interface grain boundary"),
            "TITLE-ABS-KEY(solid AND electrolyte AND lithium AND (transport OR interface OR grain OR boundary))",
        )

        # Intent screening pluralization & proximity generalizes to non-epoxy domains
        rule = {
            "queries": ["perovskite defect passivation"],
            "concepts": [
                {"label": "电池/钙钛矿", "terms": ["battery", "perovskite"]},
                {"label": "缺陷钝化", "terms": ["defect passivation", "interfacial transport"]},
            ],
            "exclude": [],
            "cas": [],
            "jcr": [],
            "scu": [],
            "top": False,
            "limit": 0,
            "note": "",
        }
        res = {
            "papers": [
                {
                    "doi": "10.1/perov",
                    "title": "Passivation of Surface Defects in Perovskite Solar Cells",
                    "abstract": "Suppressing trap states improves stability.",
                    "journal": "Nature Energy",
                },
                {
                    "doi": "10.1/batt",
                    "title": "Interfacial Lithium Transport in Solid-State Batteries",
                    "abstract": "Interface kinetics govern high-rate performance.",
                    "journal": "Joule",
                },
            ],
            "warnings": [],
        }
        explore_intent.screen(res, rule, "fake.db")
        self.assertEqual([p["doi"] for p in res["papers"]], ["10.1/perov", "10.1/batt"])

    def test_prefer_recent_runs_recent_window_and_boosts_new_papers(self):
        import time
        from core.explorer import params_for

        p_default = params_for(dict(mode="keyword", query="epoxy diffusion"))
        self.assertFalse(p_default["prefer_recent"])
        p_rec = params_for(dict(mode="keyword", query="epoxy diffusion", prefer_recent=True))
        self.assertTrue(p_rec["prefer_recent"])
        with self.assertRaises(ValueError):
            params_for(dict(mode="keyword", query="epoxy diffusion", prefer_recent="yes"))

        current_year = time.gmtime().tm_year
        expected_recent = current_year - 4
        scopus_starts = []
        oa_filters_seen = []

        def fake_get(src, path, args, key):
            oa_filters_seen.append(args.get("filter", ""))
            yr = current_year if str(expected_recent) in args.get("filter", "") else 1984
            return {
                "results": [
                    {
                        "id": f"https://openalex.org/W_{yr}",
                        "doi": f"https://doi.org/10.1/oa.{yr}",
                        "title": "Water diffusion in epoxy networks",
                        "publication_year": yr,
                        "cited_by_count": 200 if yr == 1984 else 5,
                    }
                ]
            }

        class FakeExtra:
            @staticmethod
            def search_page(src, text, **kw):
                scopus_starts.append(kw.get("start", 0))
                yr = current_year - 1 if kw.get("start", 0) == expected_recent else 1988
                return (
                    [
                        {
                            "doi": f"10.1016/j.sc.{yr}",
                            "title": "Water diffusion in epoxy networks",
                            "abstract": "Water diffusion in epoxy networks studied by molecular dynamics.",
                            "year": yr,
                            "citations": 120 if yr == 1988 else 3,
                            "sources": ["scopus"],
                        }
                    ],
                    False,
                )

        with patch("core.explore_search._get", side_effect=fake_get), \
                patch("core.explore_search._extra_module", return_value=FakeExtra):
            res = explore_search.search(
                dict(
                    query="epoxy diffusion",
                    sources=["openalex", "scopus"],
                    limit=0,
                    pause_every=500,
                    pause_seconds=0,
                    prefer_recent=True,
                    elsevier_api_key="els-k",
                )
            )
        # Recent window pass runs FIRST for both Scopus and OpenAlex, followed by all-years pass
        self.assertIn(expected_recent, scopus_starts)
        self.assertEqual(scopus_starts[0], expected_recent)
        self.assertIn(0, scopus_starts)
        self.assertTrue(any(f"from_publication_date:{expected_recent}-01-01" in f for f in oa_filters_seen))
        # One-shot recent streams are marked done so Batch 2 never repeats them
        self.assertTrue(res["pagination"]["scopus:0:recent"]["done"])
        self.assertTrue(res["pagination"]["openalex:0:recent"]["done"])
        # Recent topical papers outrank equally topical 1980s classics
        self.assertGreaterEqual(res["papers"][0]["year"], expected_recent)
        self.assertGreater(res["papers"][0]["score"], res["papers"][-1]["score"])

        # Irrelevant brand-new paper must STILL rank below relevant old paper
        rows = [
            {"doi": "10.1/old-rel", "title": "Perovskite defect passivation kinetics", "abstract": "Defect passivation in perovskite.", "year": 2012, "citations": 10},
            {"doi": "10.1/new-irr", "title": "Quantum gravity in black holes", "abstract": "Astrophysics.", "year": current_year, "citations": 500},
        ]
        explore_search._rank(rows, {}, "perovskite defect passivation", prefer_recent=True)
        self.assertEqual(rows[0]["doi"], "10.1/old-rel")

        # Post-curve recency delta must cleanly lift a 2024/2026 top-relevant paper above a 1984 short-title classic
        rec_rows = [
            {"doi": "10.1/1984", "title": "Water diffusion in epoxy resins", "abstract": "Water diffusion in epoxy.", "year": 1984, "citations": 300},
            {"doi": "10.1/2026", "title": "Mechanism Study of Water Diffusion in Cross-Linked Epoxy Networks via Molecular Dynamics", "abstract": "Water diffusion in epoxy networks.", "year": current_year, "citations": 2},
        ]
        explore_search._rank(rec_rows, {}, "epoxy diffusion", title_floor=True, query_list=["epoxy diffusion", "epoxy network water diffusion"], prefer_recent=True, quality_boost=True)
        self.assertEqual(rec_rows[0]["doi"], "10.1/2026")
        self.assertGreater(rec_rows[0]["score"], rec_rows[1]["score"] + 0.5)

    def test_intent_prepare_adds_deterministic_concept_backbone_and_relaxes_phrases(self):
        from core import explore_intent

        # Cross-domain test 1: epoxy (LLM wrote 'epoxy resin' in all queries, but 'epoxy' is in concepts)
        rule_epoxy = dict(
            queries=[
                "epoxy resin diffusion",
                "epoxy resin molecular dynamics diffusion",
                "epoxy network water transport",
            ],
            concepts=[
                {"label": "环氧树脂", "terms": ["epoxy resin", "epoxy", "epoxy polymer", "epoxy network"]},
                {"label": "扩散", "terms": ["diffusion", "permeation", "transport"]},
            ],
            exclude=[],
            year_from=0,
            year_to=0,
            type="",
            cas=[],
            jcr=[],
            scu=[],
            top=False,
            limit=0,
            note="",
        )
        p1 = dict(mode="sentence", query="q", year_from=0, year_to=0, type="", limit=0)
        explore_intent.prepare(p1, rule_epoxy)
        all_q1 = [p1["keywords"], *p1["extra_queries"]]
        self.assertEqual(all_q1[0], "epoxy diffusion")
        self.assertIn("epoxy molecular dynamics diffusion", all_q1)
        self.assertLessEqual(len(all_q1), 4)

        # Cross-domain test 2: perovskite solar cell -> relaxes to perovskite when base word is in concepts
        rule_perov = dict(
            rule_epoxy,
            queries=["perovskite solar cell defect passivation"],
            concepts=[
                {"label": "钙钛矿", "terms": ["perovskite solar cell", "perovskite"]},
                {"label": "钝化", "terms": ["passivation", "defect passivation"]},
            ],
        )
        p2 = dict(mode="sentence", query="q", year_from=0, year_to=0, type="", limit=0)
        explore_intent.prepare(p2, rule_perov)
        all_q2 = [p2["keywords"], *p2["extra_queries"]]
        self.assertEqual(all_q2[0], "perovskite passivation")
        self.assertIn("perovskite defect passivation", all_q2)

        # Disambiguation safety: 'AI agent' has NO bare 'agent' in concepts, so 'AI agent' is NEVER stripped!
        rule_ai = dict(
            rule_epoxy,
            queries=["AI agent MOF synthesis"],
            concepts=[
                {"label": "智能体", "terms": ["AI agent", "LLM agent"]},
                {"label": "MOF", "terms": ["MOF", "metal organic framework"]},
            ],
        )
        p3 = dict(mode="sentence", query="q", year_from=0, year_to=0, type="", limit=0)
        explore_intent.prepare(p3, rule_ai)
        all_q3 = [p3["keywords"], *p3["extra_queries"]]
        self.assertTrue(all("ai agent" in q.lower() for q in all_q3))


class StemmingAndQualityRankingTests(unittest.TestCase):
    def test_stemming_matches_epoxies_and_preserves_dynamics(self):
        self.assertEqual(explore_search._tokens("Epoxies mechanisms properties dynamics"),
                         ["epoxy", "mechanism", "property", "dynamics"])

    def test_multi_branch_anti_dilution_preserves_focused_paper(self):
        nakamura = dict(
            doi="10.1021/acsapm.4c04089",
            title="Evaluation of Water Diffusion Confined in Epoxies: Role of Atomic Local Mobility of Polymer Chains",
            abstract="Water diffusion in crosslinked epoxy networks is governed by local polymer chain mobility.",
            year=2025,
            citations=4,
            journal="ACS Applied Polymer Materials",
        )
        noise = dict(
            doi="10.9999/noise",
            title="General Overview of Polymer Materials and Bonding",
            abstract="Brief note on bonding and volume.",
            year=2020,
            citations=1,
            journal="Unknown Journal",
        )
        rows = [noise, nakamura]
        queries = [
            "epoxy water diffusion chain mobility",
            "oxygen permeability epoxy positron annihilation",
            "organic solvent swelling tortuosity",
        ]
        explore_search._rank(rows, {}, " ".join(queries), title_floor=True, query_list=queries)
        self.assertEqual(rows[0]["doi"], "10.1021/acsapm.4c04089")
        self.assertGreater(rows[0]["score"], rows[1]["score"] + 1.5)

    def test_quality_boost_breaks_ties_without_promoting_irrelevant(self):
        top_paper = dict(
            doi="10.1/top",
            title="Water diffusion in epoxy resin networks",
            abstract="Water diffusion in epoxy resin.",
            year=2025,
            citations=40,
            journal="Top Journal",
        )
        low_paper = dict(
            doi="10.1/low",
            title="Water diffusion in epoxy resin networks",
            abstract="Water diffusion in epoxy resin.",
            year=2008,
            citations=0,
            journal="Low Journal",
        )
        irrelevant_top = dict(
            doi="10.1/irr",
            title="Quantum computing with trapped ions",
            abstract="Completely unrelated physics paper.",
            year=2026,
            citations=500,
            journal="Top Journal",
        )
        rows = [low_paper, irrelevant_top, top_paper]
        fake_index = {"top journal": {"cas_zone": 1, "cas_top": True, "jcr": "Q1"}}
        with patch("utils.explore_ranks.ranks", return_value=fake_index):
            explore_search._rank(
                rows, {}, "epoxy water diffusion", title_floor=True, db_path="fake.db", quality_boost=True
            )
        self.assertEqual([r["doi"] for r in rows], ["10.1/top", "10.1/low", "10.1/irr"])


class AgentUpgradeTests(unittest.TestCase):
    def test_upgraded_limits_and_citation_hint(self):
        self.assertEqual(explore_agent.MAX_ROUNDS, 3)
        self.assertEqual(explore_agent.MAX_CANDIDATES_PER_ROUND, 80)
        self.assertEqual(explore_agent.MAX_JUDGE_CANDIDATES, 180)
        self.assertEqual(explore_agent.MAX_ABSTRACT_WAIT, 45)
        self.assertEqual(explore_agent.MAX_MODEL_CALLS, 24)

        seen_payloads = []

        def fake_complete(config, instruction, payload, limit=4096):
            seen_payloads.append(payload)
            return json.dumps({"action": "finish", "queries": [], "seed_id": None, "reason": "done"})

        verified = {1: {"doi": "10.1016/j.commatsci.2024.112809", "title": "Epoxy diffusion", "year": 2024, "agent_tier": "high", "agent_reason": "r", "agent_evidence": "e"}}
        with patch("core.explore_ai._complete", side_effect=fake_complete):
            explore_agent._decide(
                "环氧树脂扩散", 1, ["epoxy diffusion"], verified, 0, 0, [],
                {}, explore_agent.Budget(), "skill", True, set()
            )
            explore_agent._decide(
                "环氧树脂扩散", 2, ["epoxy diffusion"], verified, 0, 0, [],
                {}, explore_agent.Budget(), "skill", True, {("10.1016/j.commatsci.2024.112809", "cites")}
            )
        self.assertTrue(seen_payloads[0]["citation_expansion_unused"])
        self.assertIn("cites", seen_payloads[0].get("hint", ""))
        self.assertFalse(seen_payloads[1]["citation_expansion_unused"])
        self.assertNotIn("hint", seen_payloads[1])

    def test_concurrent_judging_progress_and_cancel(self):
        import threading
        import time

        # 35 papers -> 3 batches (15 + 15 + 5), all run concurrently under JUDGE_WORKERS=4
        entries = [
            {
                "_agent_local_id": i,
                "doi": f"10.1/p{i}",
                "title": f"Epoxy water diffusion study {i}",
                "abstract": f"Epoxy water diffusion evidence sentence {i}.",
                "year": 2025,
                "score": 8.0,
            }
            for i in range(1, 36)
        ]
        active = 0
        peak = 0
        lock = threading.Lock()
        stages = []

        def fake_complete(config, instruction, payload, limit=4096):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            items = [
                {
                    "id": c["id"],
                    "tier": "high",
                    "reason": "直接研究环氧水扩散",
                    "evidence": f"Epoxy water diffusion evidence sentence {c['id']}.",
                }
                for c in payload["candidates"]
            ]
            return json.dumps({"items": items})

        budget = explore_agent.Budget()
        warnings = []
        with patch("core.explore_ai._complete", side_effect=fake_complete):
            counts = explore_agent._judge_round(
                entries, "环氧水扩散", {}, budget, warnings, 1, "skill",
                progress_cb=lambda m: stages.append(m),
            )
        self.assertEqual(counts["judged"], 35)
        self.assertEqual(counts["high"], 35)
        self.assertEqual(counts["failed"], 0)
        self.assertGreaterEqual(peak, 2, "expected concurrent LLM judge batches")
        self.assertTrue(any("并发判读" in s for s in stages))

        # Verify cancel stops agent cleanly before round 2
        cancel = threading.Event()
        rule = {
            "queries": ["epoxy diffusion"],
            "concepts": [],
            "exclude": [],
            "year_from": 0,
            "year_to": 0,
            "type": "",
            "cas": [],
            "jcr": [],
            "scu": [],
            "top": False,
            "limit": 0,
            "note": "",
        }
        params = dict(mode="keyword", query="环氧水扩散", keywords="epoxy diffusion", extra_queries=[], sources=["openalex"], year_from=0, year_to=0, type="", limit=0, agent=True)

        def fake_search(p, **kw):
            return {"papers": [dict(entries[0])], "pool": [dict(entries[0])], "queries": ["q"], "warnings": []}

        def cancel_after_judge(config, instruction, payload, limit=4096):
            cancel.set()
            return fake_complete(config, instruction, payload, limit)

        run_stages = []
        with patch("core.explore_search.search", side_effect=fake_search), \
                patch("core.explore_ai._complete", side_effect=cancel_after_judge):
            res = explore_agent.run(
                params, rule, {}, "x.db", planned=True,
                cancel=cancel, progress_cb=lambda m, u=None: run_stages.append(m),
            )
        self.assertEqual(res["agent"]["stop"], "stopped")
        self.assertEqual(len(res["papers"]), 1)
        self.assertTrue(any("正在检索" in s for s in run_stages))


if __name__ == "__main__":
    unittest.main()
