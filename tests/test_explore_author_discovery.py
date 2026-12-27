"""Offline tests for local author-intent parsing and author discovery.

All OpenAlex HTTP calls are intercepted at ``integrations.openalex._get``;
the real requests session is patched to fail if anything tries to go online.
"""
from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import patch

from core import author_discovery
from core.author_discovery import discover, name_variants, parse_intent
from integrations import openalex


def _author(aid, name, *, orcid="", insts=(), works=10, alts=()):
    entries = [
        {"id": f"https://openalex.org/{iid}", "display_name": iname}
        for iid, iname in insts
    ]
    return {
        "id": f"https://openalex.org/{aid}",
        "display_name": name,
        "orcid": f"https://orcid.org/{orcid}" if orcid else None,
        "works_count": works,
        "last_known_institutions": entries,
        "affiliations": [{"institution": entry} for entry in entries],
        "display_name_alternatives": list(alts),
        "topics": [{"display_name": "Catalysis"}],
    }


def _authorship(aid, name, *, orcid="", insts=(), raw=(), raw_author_name=""):
    author = {
        "id": f"https://openalex.org/{aid}" if aid else None,
        "display_name": name,
        "orcid": f"https://orcid.org/{orcid}" if orcid else None,
    }
    entry = {
        "author": author,
        "institutions": [
            {"id": f"https://openalex.org/{iid}", "display_name": iname}
            for iid, iname in insts
        ],
        "raw_affiliation_strings": list(raw),
    }
    if raw_author_name:
        entry["raw_author_name"] = raw_author_name
    return entry


def _work(doi, title, year, authorships, *, cited=0):
    return {
        "doi": f"https://doi.org/{doi}" if doi else None,
        "title": title,
        "publication_year": year,
        "authorships": authorships,
        "cited_by_count": cited,
    }


class _Stub:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def __call__(self, path, params, **kwargs):
        params = dict(params or {})
        self.calls.append((path, params, kwargs))
        result = self.handler(path, params)
        if isinstance(result, Exception):
            raise result
        return result


def _run(handler, fn):
    stub = _Stub(handler)
    with patch.object(openalex, "_get", side_effect=stub), patch.object(
        openalex._session,
        "get",
        side_effect=AssertionError("unexpected direct HTTP request"),
    ):
        result = fn()
    return result, stub


class AuthorIntentTests(unittest.TestCase):
    def test_chinese_author_intent_exact_shape(self):
        intent = parse_intent(
            "找四川大学化学学院王欣教授2020-2024年发表的关于MOF吸附的通讯作者综述，"
            "中科院一区，JCR Q1"
        )
        self.assertEqual(
            set(intent),
            {
                "is_author",
                "authors",
                "role",
                "year_from",
                "year_to",
                "topic",
                "cas",
                "jcr",
                "type",
            },
        )
        self.assertTrue(intent["is_author"])
        self.assertEqual(
            intent["authors"],
            [{"name": "王欣", "institution": "四川大学", "department": "化学学院"}],
        )
        self.assertEqual(intent["role"], "corresponding")
        self.assertEqual(intent["year_from"], 2020)
        self.assertEqual(intent["year_to"], 2024)
        self.assertEqual(intent["topic"], "MOF吸附")
        self.assertEqual(intent["cas"], [1])
        self.assertEqual(intent["jcr"], ["Q1"])
        self.assertEqual(intent["type"], "review")

    def test_english_author_intent(self):
        intent = parse_intent(
            "Find papers by Dingguo Xu, corresponding author, JCR Q1, 2020-2024, "
            "review on MOF adsorption at Sichuan University"
        )
        self.assertTrue(intent["is_author"])
        self.assertEqual(intent["authors"][0]["name"], "Dingguo Xu")
        self.assertEqual(intent["authors"][0]["institution"], "Sichuan University")
        self.assertEqual(intent["role"], "corresponding")
        self.assertEqual(intent["year_from"], 2020)
        self.assertEqual(intent["year_to"], 2024)
        self.assertEqual(intent["topic"], "MOF adsorption")
        self.assertEqual(intent["jcr"], ["Q1"])
        self.assertEqual(intent["type"], "review")

    def test_two_coauthors_same_and_different_institutions(self):
        same = parse_intent("找四川大学化学学院的王欣和徐定国教授的论文")
        self.assertTrue(same["is_author"])
        self.assertEqual([a["name"] for a in same["authors"]], ["王欣", "徐定国"])
        self.assertTrue(
            all(
                a["institution"] == "四川大学" and a["department"] == "化学学院"
                for a in same["authors"]
            )
        )

        different = parse_intent(
            "找四川大学化学学院王欣和清华大学化学系李明共同发表的论文"
        )
        self.assertTrue(different["is_author"])
        self.assertEqual(
            different["authors"],
            [
                {"name": "王欣", "institution": "四川大学", "department": "化学学院"},
                {"name": "李明", "institution": "清华大学", "department": "化学系"},
            ],
        )

        english = parse_intent(
            "Find papers by Xin Wang and Dingguo Xu at Sichuan University"
        )
        self.assertEqual([a["name"] for a in english["authors"]], ["Xin Wang", "Dingguo Xu"])
        self.assertTrue(all(a["institution"] == "Sichuan University" for a in english["authors"]))

    def test_role_years_metrics_and_type_variants(self):
        intent = parse_intent("找王欣教授近五年的第一作者论文")
        self.assertEqual(intent["role"], "first")
        current = date.today().year
        self.assertEqual(intent["year_from"], current - 4)
        self.assertEqual(intent["year_to"], current)

        intent = parse_intent("找王欣教授2020年以后的论文，中科院二区，JCR Q2")
        self.assertEqual(intent["year_from"], 2021)
        self.assertEqual(intent["year_to"], 0)
        self.assertEqual(intent["cas"], [2])
        self.assertEqual(intent["jcr"], ["Q2"])

        intent = parse_intent("找王欣教授的论文，不要综述")
        self.assertEqual(intent["type"], "article")
        intent = parse_intent("找王欣教授的综述")
        self.assertEqual(intent["type"], "review")
        intent = parse_intent("Find Dingguo Xu original articles excluding reviews")
        self.assertEqual(intent["type"], "article")

    def test_orcid_and_openalex_ids(self):
        intent = parse_intent("找 0000-0002-1825-0097 的论文")
        self.assertTrue(intent["is_author"])
        self.assertEqual(intent["authors"][0]["name"], "0000-0002-1825-0097")

        intent = parse_intent("找 A123456 的论文")
        self.assertTrue(intent["is_author"])
        self.assertEqual(intent["authors"][0]["name"], "A123456")

        intent = parse_intent("找四川大学化学学院徐定国教授（0000-0002-1825-0097）的论文")
        self.assertEqual(intent["authors"][0]["name"], "徐定国")
        self.assertEqual(intent["authors"][0]["institution"], "四川大学")

    def test_ordinary_topic_queries_are_not_authors(self):
        topics = [
            "找环氧树脂微观扩散机理",
            "找关于金属有机框架MOF气体吸附分离的论文",
            "MOF ethane ethylene separation",
            "Find papers on epoxy resin diffusion mechanism",
            "找四川大学关于MOF的论文",
            "找四川大学化学学院关于MOF吸附的论文",
            "找2020-2024年关于钙钛矿的论文",
            "找催化领域高被引论文",
            "找中科院一区的论文",
            "找关于MOF吸附分离的综述",
            "machine learning for materials discovery",
            "四川大学化学学院有哪些教授",
            "四川大学化学学院教授名单",
            "find authors at Sichuan University",
            "找四川大学",
            "MOF",
        ]
        for query in topics:
            with self.subTest(query=query):
                intent = parse_intent(query)
                self.assertFalse(intent["is_author"])
                self.assertEqual(intent["authors"], [])
                self.assertEqual(intent["topic"], "")

    def test_topic_institution_and_department_aliases(self):
        intent = parse_intent("找川大化学学院王欣教授关于四川大学的论文")
        self.assertTrue(intent["is_author"])
        self.assertEqual(intent["authors"][0]["name"], "王欣")
        self.assertEqual(intent["authors"][0]["institution"], "四川大学")
        self.assertEqual(intent["topic"], "四川大学")

        intent = parse_intent("Sichuan University, College of Chemistry, Professor Dingguo Xu")
        self.assertEqual(intent["authors"][0]["institution"], "Sichuan University")
        self.assertEqual(intent["authors"][0]["department"], "College of Chemistry")

        intent = parse_intent("找四川大学化学学院做MOF吸附的徐定国教授")
        self.assertEqual(intent["authors"][0]["name"], "徐定国")
        self.assertEqual(intent["authors"][0]["department"], "化学学院")

        self.assertIn("Sichuan University", author_discovery._intent_institution_aliases("川大"))
        self.assertIn("College of Chemistry", author_discovery._intent_department_aliases("化学学院"))

    def test_university_name_is_not_a_prefix_match(self):
        match = author_discovery._alias_matches_text
        self.assertFalse(match("Sichuan University", "Sichuan University of Science and Engineering"))
        self.assertFalse(match("Sichuan University", "WestSichuan University"))
        self.assertTrue(match("Sichuan University", "College of Chemistry, Sichuan Univ., Chengdu"))

    def test_topic_phrases_with_author_like_words_stay_topics(self):
        topics = [
            "帮我找一下环氧树脂微观扩散机理研究的高质量文献",
            "查找高质量文献",
            "热传导",
            "交通流量",
            "冰川消融",
            "太阳能",
            "冠心病",
            "石油",
            "聚乙烯",
            "乙烯",
            "查找高影响力的综述",
            "Hydrogen production",
            "Hydrogen Evolution",
            "Li Ion",
            "Graph Attention",
        ]
        for query in topics:
            with self.subTest(query=query):
                intent = parse_intent(query)
                self.assertFalse(intent["is_author"])
                self.assertEqual(intent["authors"], [])
                self.assertEqual(intent["topic"], "")

    def test_typical_names_recent_suffix_and_title_word_boundaries(self):
        for name in ("王欣", "徐定国", "Dingguo Xu"):
            with self.subTest(name=name):
                intent = parse_intent(name)
                self.assertTrue(intent["is_author"])
                self.assertEqual(intent["authors"][0]["name"], name)

        intent = parse_intent("王欣最近的论文")
        self.assertTrue(intent["is_author"])
        self.assertEqual(intent["authors"][0]["name"], "王欣")

        intent = parse_intent(
            "Find papers by Dingguo Xu on hydrogen production at Sichuan University"
        )
        self.assertTrue(intent["is_author"])
        self.assertEqual(intent["authors"][0]["name"], "Dingguo Xu")
        self.assertEqual(intent["topic"], "hydrogen production")

    def test_names_and_schools_are_not_topics(self):
        intent = parse_intent("找四川大学化学学院王欣教授的论文")
        self.assertTrue(intent["is_author"])
        self.assertEqual(intent["authors"][0]["name"], "王欣")
        self.assertEqual(intent["authors"][0]["institution"], "四川大学")
        self.assertEqual(intent["authors"][0]["department"], "化学学院")
        self.assertEqual(intent["topic"], "")

        intent = parse_intent("Sichuan University, College of Chemistry, Professor Dingguo Xu")
        self.assertEqual(intent["authors"][0]["name"], "Dingguo Xu")
        self.assertEqual(intent["authors"][0]["institution"], "Sichuan University")
        self.assertEqual(intent["authors"][0]["department"], "College of Chemistry")
        self.assertEqual(intent["topic"], "")

        intent = parse_intent("找四川大学化学学院王欣教授关于MOF吸附的论文")
        self.assertEqual(intent["topic"], "MOF吸附")

    def test_pinyin_variants_compound_and_polyphonic_surnames(self):
        self.assertIn("Dingguo Xu", name_variants("徐定国"))
        self.assertIn("Xu Dingguo", name_variants("徐定国"))
        self.assertIn("Ouyang Xiu", name_variants("欧阳修"))
        self.assertIn("Shan Xiongxin", name_variants("单雄信"))
        self.assertIn("Xu Dingguo", name_variants("Dingguo Xu"))
        self.assertIn("Xu, Dingguo", name_variants("Dingguo Xu"))
        with patch.object(author_discovery, "_PINYIN_AVAILABLE", False):
            self.assertIn("徐定国", name_variants("徐定国"))


class AuthorDiscoveryTests(unittest.TestCase):
    def test_institution_resolution_pagination_and_target_at_36(self):
        all_authors = []
        for index in range(120):
            if index == 35:
                all_authors.append(
                    _author(
                        "A1035",
                        "Xin Wang",
                        insts=[("I123", "Sichuan University")],
                        works=5,
                    )
                )
            else:
                all_authors.append(
                    _author(
                        f"A2{index:03d}",
                        "Xin Wang",
                        insts=[("I999", "Other University")],
                        works=500 - index,
                    )
                )

        def handler(path, params):
            if path == "/institutions":
                self.assertEqual(params.get("search"), "Sichuan University")
                return {
                    "results": [
                        {
                            "id": "https://openalex.org/I123",
                            "display_name": "Sichuan University",
                            "display_name_alternatives": ["四川大学"],
                            "ror": "https://ror.org/012345678",
                            "country_code": "CN",
                        }
                    ],
                    "meta": {"count": 1},
                }
            if path == "/authors":
                filt = params.get("filter", "")
                if filt == "affiliations.institution.id:I123":
                    page = int(params.get("page") or 1)
                    per_page = int(params.get("per-page") or 100)
                    start = (page - 1) * per_page
                    return {
                        "results": all_authors[start:start + per_page],
                        "meta": {"count": len(all_authors)},
                    }
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            return None

        result, stub = _run(
            handler,
            lambda: discover({"query": "王欣", "institution": "四川大学"}, {}),
        )
        authors = result["authors"]
        self.assertEqual(authors[0]["id"], "A1035")
        self.assertEqual(authors[0]["confidence"], "medium")
        self.assertEqual(authors[0]["institution"], "四川大学")
        self.assertEqual(len(authors), 50)
        self.assertTrue(any("仅显示前 50" in w for w in result["warnings"]))
        author_calls = [c for c in stub.calls if c[0] == "/authors"]
        filtered = [c for c in author_calls if c[1].get("filter") == "affiliations.institution.id:I123"]
        self.assertEqual([c[1]["page"] for c in filtered], [1, 2])
        self.assertTrue(all(c[1]["per-page"] == 100 for c in filtered))

    def test_same_school_candidates_all_aggregated_before_truncation(self):
        all_authors = []
        for index in range(70):
            aid = "A1035" if index == 35 else f"A3{index:03d}"
            works = 1 if index == 35 else 1000
            all_authors.append(
                _author(aid, "Xin Wang", insts=[("I123", "Sichuan University")], works=works)
            )

        def handler(path, params):
            if path == "/institutions":
                return {
                    "results": [
                        {
                            "id": "https://openalex.org/I123",
                            "display_name": "Sichuan University",
                        }
                    ],
                    "meta": {"count": 1},
                }
            if path == "/authors":
                if params.get("filter") == "affiliations.institution.id:I123":
                    return {"results": all_authors, "meta": {"count": len(all_authors)}}
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            return None

        result, _ = _run(
            handler,
            lambda: discover({"query": "王欣", "institution": "四川大学"}, {}),
        )
        ids = [c["id"] for c in result["authors"]]
        self.assertEqual(len(ids), 50)
        self.assertIn("A1035", ids)
        self.assertLess(ids.index("A1035"), ids.index("A3036"))
        self.assertTrue(any("仅显示前 50" in w for w in result["warnings"]))

    def test_institution_and_department_priority_beats_works_count(self):
        profiles = [
            _author("A1", "Xin Wang", insts=[("I999", "Harvard University")], works=1000),
            _author("A2", "Xin Wang", insts=[("I123", "Sichuan University")], works=50),
            _author("A3", "Xin Wang", insts=[("I123", "Sichuan University")], works=3),
        ]
        works = [
            _work(
                "10.1000/a1",
                "Foreign work",
                2022,
                [_authorship("A1", "Xin Wang", insts=[("I999", "Harvard University")],
                             raw=["Department of Chemistry, Harvard University"])],
                cited=500,
            ),
            _work(
                "10.1000/a2",
                "Physics work",
                2021,
                [_authorship("A2", "Xin Wang", insts=[("I123", "Sichuan University")],
                             raw=["College of Physics, Sichuan University"])],
                cited=100,
            ),
            _work(
                "10.1000/a3",
                "Chemistry work",
                2023,
                [_authorship("A3", "Xin Wang", insts=[("I123", "Sichuan University")],
                             raw=["College of Chemistry, Sichuan University"])],
                cited=2,
            ),
        ]

        def handler(path, params):
            if path == "/institutions":
                return {
                    "results": [
                        {
                            "id": "https://openalex.org/I123",
                            "display_name": "Sichuan University",
                            "display_name_alternatives": ["四川大学"],
                        }
                    ],
                    "meta": {"count": 1},
                }
            if path == "/authors":
                if params.get("filter") == "affiliations.institution.id:I123":
                    return {"results": profiles, "meta": {"count": len(profiles)}}
                return {"results": [], "meta": {"count": 0}}
            if path == "/works":
                filt = params.get("filter", "")
                if filt.startswith("author.id:"):
                    return {"results": works, "meta": {"count": len(works)}}
                return {"results": [], "meta": {"count": 0}}
            return None

        result, _ = _run(
            handler,
            lambda: discover(
                {
                    "query": "Xin Wang",
                    "institution": "四川大学",
                    "department": "化学学院",
                },
                {},
            ),
        )
        authors = result["authors"]
        self.assertEqual([a["id"] for a in authors], ["A3", "A2", "A1"])
        self.assertEqual(authors[0]["confidence"], "medium")
        self.assertEqual(authors[0]["department"], "化学学院")
        self.assertEqual(authors[0]["institution"], "四川大学")
        self.assertEqual(authors[1]["confidence"], "low")
        self.assertEqual(authors[2]["confidence"], "low")
        self.assertEqual(authors[2]["works_count"], 1000)
        self.assertTrue(any("院系" in c for c in authors[1]["conflicts"]))
        self.assertTrue(any("未匹配指定机构" in c for c in authors[2]["conflicts"]))

    def test_doi_reverse_lookup_binds_only_target_authorship(self):
        doi_work = _work(
            "10.1000/test.doi",
            "Representative MOF paper",
            2023,
            [
                _authorship(
                    "A123",
                    "Dingguo Xu",
                    orcid="0000-0002-1825-0097",
                    insts=[("I123", "Sichuan University")],
                    raw=["College of Chemistry, Sichuan University"],
                ),
                _authorship(
                    "B456",
                    "Co Author",
                    insts=[("I999", "Harvard University")],
                    raw=["Department of Chemistry, Harvard University"],
                ),
            ],
            cited=42,
        )
        target_profile = _author(
            "A123",
            "Dingguo Xu",
            orcid="0000-0002-1825-0097",
            works=10,
        )
        distractor = _author(
            "A999",
            "Dingguo Xu",
            insts=[("I123", "Sichuan University")],
            works=999,
        )

        def handler(path, params):
            if path == "/institutions":
                return {
                    "results": [
                        {"id": "https://openalex.org/I123", "display_name": "Sichuan University"}
                    ],
                    "meta": {"count": 1},
                }
            if path == "/works/doi:10.1000/test.doi":
                return doi_work
            if path == "/authors/A123":
                return target_profile
            if path == "/authors":
                if params.get("search") == "Dingguo Xu" and not params.get("filter"):
                    return {"results": [distractor], "meta": {"count": 1}}
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            return None

        result, _ = _run(
            handler,
            lambda: discover(
                {
                    "query": "Dingguo Xu",
                    "institution": "四川大学",
                    "doi": "https://doi.org/10.1000/TEST.DOI",
                },
                {},
            ),
        )
        authors = result["authors"]
        by_id = {a["id"]: a for a in authors}
        target = by_id["A123"]
        self.assertEqual(authors[0]["id"], "A123")
        self.assertEqual(target["confidence"], "high")
        self.assertEqual(target["orcid"], "0000-0002-1825-0097")
        self.assertIn("10.1000/test.doi", [p["doi"] for p in target["papers"]])
        self.assertIn("College of Chemistry, Sichuan University", target["raw_affiliations"])
        all_aff = " ".join([target["affiliation"], *target["affiliations"], *target["raw_affiliations"]])
        self.assertNotIn("Harvard", all_aff)
        self.assertIn("Co Author", target["coauthors"])
        self.assertTrue(any("DOI" in e for e in target["evidence"]))

        conflict = by_id["A999"]
        self.assertEqual(conflict["confidence"], "conflict")
        self.assertTrue(any("DOI" in c and "A123" in c for c in conflict["conflicts"]))

    def test_representative_doi_recovers_split_author_profiles_without_global_search(self):
        orcid = "0000-0002-1825-0097"
        main = _author("A123", "Xin Wang", orcid=orcid, works=25)
        work = _work("10.1000/split", "Representative paper", 2023, [
            _authorship("A123", "Xin Wang", orcid=orcid),
            _authorship("A789", "Another Author", orcid="0000-0003-2968-2634"),
        ])

        def handler(path, params):
            if path == "/works/doi:10.1000/split":
                return work
            if path == "/authors/A123":
                return main
            if path == "/authors" and params.get("filter") == f"orcid:{orcid}":
                return {"results": [
                    main, _author("A456", "Xin Wang", orcid=orcid),
                    _author("A999", "Xin Wang", orcid="0000-0003-2968-2634"),
                    _author("A789", "Another Author", orcid=orcid),
                ], "meta": {"count": 4}}
            return {"results": [], "meta": {"count": 0}}

        result, stub = _run(handler, lambda: discover({"query": "Xin Wang", "doi": "10.1000/split"}, {}))
        self.assertEqual([a["author_ids"] for a in result["authors"]], [["A123", "A456"]])
        self.assertEqual(result["authors"][0]["confidence"], "high")
        self.assertEqual([p.get("filter") for path, p, _ in stub.calls if path == "/authors"], [f"orcid:{orcid}"])

    def test_orcid_grouping_preserves_conflict_and_merges_same_person(self):
        def handler_conflict(path, params):
            if path == "/authors":
                if params.get("filter") == "orcid:0000-0002-1825-0097":
                    return {
                        "results": [
                            _author("A1", "Dingguo Xu", orcid="0000-0002-1825-0097", works=5),
                            _author("A2", "John Smith", orcid="0000-0002-1825-0097", works=50),
                        ],
                        "meta": {"count": 2},
                    }
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            return None

        result, _ = _run(
            handler_conflict,
            lambda: discover({"query": "0000-0002-1825-0097"}, {}),
        )
        self.assertEqual(len(result["authors"]), 1)
        candidate = result["authors"][0]
        self.assertEqual(candidate["author_ids"], ["A2", "A1"])
        self.assertEqual(candidate["works_count"], 50)
        self.assertEqual(candidate["confidence"], "conflict")
        self.assertEqual(candidate["orcid"], "0000-0002-1825-0097")
        self.assertTrue(any("不同显示名" in c for c in candidate["conflicts"]))

        def handler_same(path, params):
            if path == "/authors":
                if params.get("filter") == "orcid:0000-0002-1825-0097":
                    return {
                        "results": [
                            _author("A1", "Dingguo Xu", orcid="0000-0002-1825-0097", works=5),
                            _author("A2", "Xu, Dingguo", orcid="0000-0002-1825-0097", works=50),
                        ],
                        "meta": {"count": 2},
                    }
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            return None

        result, _ = _run(
            handler_same,
            lambda: discover({"query": "0000-0002-1825-0097"}, {}),
        )
        self.assertEqual(len(result["authors"]), 1)
        candidate = result["authors"][0]
        self.assertEqual(candidate["author_ids"], ["A2", "A1"])
        self.assertEqual(candidate["confidence"], "high")
        self.assertEqual(candidate["conflicts"], [])

    def test_profile_text_doi_binding_homepage_and_no_fetch(self):
        doi_work = _work(
            "10.1000/test.doi",
            "Representative MOF paper",
            2023,
            [
                _authorship(
                    "A123",
                    "Dingguo Xu",
                    insts=[("I123", "Sichuan University")],
                    raw=["College of Chemistry, Sichuan University"],
                )
            ],
        )

        def handler(path, params):
            if path == "/institutions":
                return {
                    "results": [
                        {
                            "id": "https://openalex.org/I123",
                            "display_name": "Sichuan University",
                            "display_name_alternatives": ["四川大学"],
                        }
                    ],
                    "meta": {"count": 1},
                }
            if path == "/works/doi:10.1000/test.doi":
                return doi_work
            if path == "/authors/A123":
                return _author("A123", "Dingguo Xu", works=12)
            if path == "/authors":
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            return None

        profile_text = (
            "Dingguo Xu is a professor at Sichuan University.\n"
            "Email: dingguo.xu@example.edu\n"
            "Co-authors: Xin Wang, Li Ming\n"
            "Research interests: MOF adsorption, catalysis\n"
            "Representative DOI: 10.1000/test.doi"
        )
        result, stub = _run(
            handler,
            lambda: discover(
                {
                    "query": "Dingguo Xu",
                    "institution": "四川大学",
                    "department": "化学学院",
                    "profile_text": profile_text,
                    "homepage": "https://example.edu/xu",
                },
                {},
            ),
        )
        candidate = result["authors"][0]
        self.assertEqual(candidate["id"], "A123")
        self.assertEqual(candidate["confidence"], "high")
        self.assertEqual(candidate["homepage"], "https://example.edu/xu")
        self.assertTrue(any("未自动访问" in w or "不会自动访问" in w for w in result["warnings"]))
        evidence = " ".join(candidate["evidence"])
        self.assertIn("dingguo.xu@example.edu", evidence)
        self.assertIn("Xin Wang", candidate["coauthors"])
        self.assertIn("Li Ming", candidate["coauthors"])
        self.assertTrue(any("MOF adsorption" in e for e in candidate["evidence"]))
        self.assertIn("10.1000/test.doi", [p["doi"] for p in candidate["papers"]])
        # Homepage is only preserved, never fetched.
        for path, _params, _kwargs in stub.calls:
            self.assertFalse(str(path).startswith("http"))

    def test_invalid_or_http_homepage_is_ignored_with_warning(self):
        def handler(path, params):
            if path == "/authors":
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            return None

        result, _ = _run(
            handler,
            lambda: discover(
                {"query": "Dingguo Xu", "homepage": "http://example.edu/xu"}, {}
            ),
        )
        self.assertEqual(result["authors"], [])
        self.assertTrue(any("https" in w for w in result["warnings"]))

    def test_coauthor_reverse_lookup_is_not_high_confidence(self):
        coauthor_work = _work(
            "10.1000/coauth",
            "Coauthored paper",
            2024,
            [
                _authorship(
                    "A321",
                    "Xin Wang",
                    insts=[("I123", "Sichuan University")],
                    raw=["College of Chemistry, Sichuan University"],
                ),
                _authorship(
                    "A777",
                    "Dingguo Xu",
                    insts=[("I123", "Sichuan University")],
                    raw=["College of Chemistry, Sichuan University"],
                ),
            ],
        )

        def handler(path, params):
            if path == "/institutions":
                return {
                    "results": [
                        {"id": "https://openalex.org/I123", "display_name": "Sichuan University"}
                    ],
                    "meta": {"count": 1},
                }
            if path == "/authors":
                if params.get("search") in ("Dingguo Xu", "Xu Dingguo"):
                    return {
                        "results": [
                            _author("A777", "Dingguo Xu", insts=[("I123", "Sichuan University")])
                        ],
                        "meta": {"count": 1},
                    }
                return {"results": [], "meta": {"count": 0}}
            if path == "/authors/A321":
                return _author("A321", "Xin Wang", insts=[("I123", "Sichuan University")], works=8)
            if path == "/works":
                filt = params.get("filter", "")
                if "author.id:A777" in filt and "raw_author_name.search" in filt:
                    return {"results": [coauthor_work], "meta": {"count": 1}}
                return {"results": [], "meta": {"count": 0}}
            return None

        result, _ = _run(
            handler,
            lambda: discover(
                {
                    "query": "王欣",
                    "institution": "四川大学",
                    "coauthor": "徐定国",
                },
                {},
            ),
        )
        candidate = next(a for a in result["authors"] if a["id"] == "A321")
        self.assertNotEqual(candidate["confidence"], "high")
        self.assertEqual(candidate["confidence"], "medium")
        self.assertIn("10.1000/coauth", [p["doi"] for p in candidate["papers"]])
        self.assertIn("Dingguo Xu", candidate["coauthors"])
        self.assertTrue(any("合作者" in e for e in candidate["evidence"]))

    def test_errors_empty_and_pagination_truncation_warnings(self):
        result, stub = _run(
            lambda path, params: None,
            lambda: discover({"query": ""}, {}),
        )
        self.assertEqual(result["authors"], [])
        self.assertTrue(result["warnings"])
        self.assertEqual(stub.calls, [])

        def failing_institution(path, params):
            if path == "/institutions":
                return RuntimeError("institution service down")
            if path == "/authors":
                if params.get("search") == "Xin Wang" and not params.get("filter"):
                    return {
                        "results": [_author("A1", "Xin Wang", works=4)],
                        "meta": {"count": 1},
                    }
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            return None

        result, _ = _run(
            failing_institution,
            lambda: discover({"query": "王欣", "institution": "四川大学"}, {}),
        )
        self.assertTrue(result["authors"])
        self.assertTrue(any("机构" in w for w in result["warnings"]))

        def failing_authors(path, params):
            if path == "/institutions":
                return {
                    "results": [
                        {"id": "https://openalex.org/I123", "display_name": "Sichuan University"}
                    ],
                    "meta": {"count": 1},
                }
            if path == "/authors":
                return RuntimeError("author service down")
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            return None

        result, _ = _run(
            failing_authors,
            lambda: discover({"query": "王欣", "institution": "四川大学"}, {}),
        )
        self.assertEqual(result["authors"], [])
        self.assertTrue(any("请求失败" in w for w in result["warnings"]))

        def endless(path, params):
            if path == "/institutions":
                return {
                    "results": [
                        {"id": "https://openalex.org/I123", "display_name": "Sichuan University"}
                    ],
                    "meta": {"count": 1},
                }
            if path == "/authors":
                if params.get("filter") == "affiliations.institution.id:I123":
                    page = int(params.get("page") or 1)
                    rows = [
                        _author(f"A{page}{i:02d}", "Xin Wang",
                                insts=[("I123", "Sichuan University")], works=1)
                        for i in range(100)
                    ]
                    return {"results": rows, "meta": {"count": 10000}}
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            return None

        result, stub = _run(
            endless,
            lambda: discover({"query": "王欣", "institution": "四川大学"}, {}),
        )
        self.assertTrue(any("分页上限" in w for w in result["warnings"]))
        filtered_pages = [
            c[1].get("page")
            for c in stub.calls
            if c[0] == "/authors" and c[1].get("filter") == "affiliations.institution.id:I123"
        ]
        self.assertEqual(filtered_pages, [1, 2, 3, 4, 5])

    def test_joint_affiliation_recent_and_multi_doi_outrank_other_schools(self):
        current_year = date.today().year

        def profile(aid, *, works, current=(), history=(), orcid=None):
            entries = [
                {"id": f"https://openalex.org/{iid}", "display_name": name}
                for iid, name in current
            ]
            affs = [
                {"institution": {"id": f"https://openalex.org/{iid}", "display_name": name}}
                for iid, name in [*current, *history]
            ]
            return {
                "id": f"https://openalex.org/{aid}",
                "display_name": "Xin Wang",
                "orcid": f"https://orcid.org/{orcid}" if orcid else None,
                "works_count": works,
                "last_known_institutions": entries,
                "affiliations": affs,
                "display_name_alternatives": [],
                "topics": [{"display_name": "Catalysis"}],
            }

        target = profile(
            "A100", works=5,
            current=[("I123", "Sichuan University")],
        )
        other_medical = profile(
            "A200", works=900,
            current=[("I999", "Other Medical University")],
            history=[("I123", "Sichuan University")],
        )
        merged_1 = profile(
            "A300", works=800,
            current=[("I888", "Another Medical University")],
            history=[("I123", "Sichuan University")],
            orcid="0000-0002-1111-2222",
        )
        merged_2 = profile(
            "A301", works=850,
            current=[("I888", "Another Medical University")],
            history=[("I123", "Sichuan University")],
            orcid="0000-0002-1111-2222",
        )

        def work(doi, title, year, aid, iid, inst_name, raw, cited, coauthor=""):
            authorships = [
                _authorship(aid, "Xin Wang", insts=[(iid, inst_name)], raw=[raw])
            ]
            if coauthor:
                authorships.append(
                    _authorship("", coauthor, insts=[(iid, inst_name)])
                )
            return _work(doi, title, year, authorships, cited=cited)

        works = [
            work(
                "10.1000/target.1", "Target Chemistry I", current_year - 1,
                "A100", "I123", "Sichuan University",
                "College of Chemistry, Sichuan University", 20, coauthor="Li Ming",
            ),
            work(
                "10.1000/target.2", "Target Chemistry II", current_year - 2,
                "A100", "I123", "Sichuan University",
                "College of Chemistry, Sichuan University", 15, coauthor="Li Ming",
            ),
            work(
                "10.1000/other.1", "Other School Chemistry", current_year - 1,
                "A200", "I999", "Other Medical University",
                "College of Chemistry, Other Medical University", 300,
            ),
            work(
                "10.1000/merged.1", "Another School Chemistry", current_year - 1,
                "A300", "I888", "Another Medical University",
                "College of Chemistry, Another Medical University", 400,
            ),
        ]

        def handler(path, params):
            if path == "/institutions":
                return {
                    "results": [
                        {
                            "id": "https://openalex.org/I123",
                            "display_name": "Sichuan University",
                            "display_name_alternatives": ["四川大学"],
                        }
                    ],
                    "meta": {"count": 1},
                }
            if path == "/authors":
                if params.get("filter") == "affiliations.institution.id:I123":
                    return {
                        "results": [target, other_medical, merged_1, merged_2],
                        "meta": {"count": 4},
                    }
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/works"):
                filt = params.get("filter", "")
                if filt.startswith("author.id:"):
                    return {"results": works, "meta": {"count": len(works)}}
                return {"results": [], "meta": {"count": 0}}
            return None

        result, _ = _run(
            handler,
            lambda: discover(
                {"query": "Xin Wang", "institution": "四川大学", "department": "化学学院"},
                {},
            ),
        )
        authors = result["authors"]
        by_id = {a["id"]: a for a in authors}
        self.assertEqual(authors[0]["id"], "A100")
        self.assertEqual(authors[0]["confidence"], "medium")
        self.assertEqual(authors[0]["department"], "化学学院")
        target_evidence = " ".join(authors[0]["evidence"])
        self.assertIn("机构与院系同条署名匹配", target_evidence)
        self.assertIn("当前单位匹配", target_evidence)
        self.assertIn("近期署名", target_evidence)
        self.assertIn("多次独立 DOI", target_evidence)
        self.assertTrue(any("合作者频率" in e for e in authors[0]["evidence"]))

        other = by_id["A200"]
        self.assertEqual(other["department"], "")
        self.assertTrue(any("院系" in c for c in other["conflicts"]))
        self.assertTrue(any("当前单位" in c for c in other["conflicts"]))
        self.assertFalse(any("院系匹配" in e for e in other["evidence"]))
        self.assertGreater(
            [a["id"] for a in authors].index("A100"),
            -1,
        )
        self.assertEqual(authors[0]["works_count"], 5)
        merged = next(a for a in authors if "A300" in a["author_ids"])
        self.assertGreater(merged["works_count"], authors[0]["works_count"])

    def test_pasted_profile_email_and_homepage_not_attached_to_unrelated_candidate(self):
        doi_work = _work(
            "10.1000/test.doi",
            "Representative MOF paper",
            2023,
            [
                _authorship(
                    "A123",
                    "Dingguo Xu",
                    insts=[("I123", "Sichuan University")],
                    raw=["College of Chemistry, Sichuan University"],
                )
            ],
        )
        unrelated = _author(
            "A999",
            "Dingguo Xu",
            insts=[("I123", "Sichuan University")],
            works=999,
        )

        def handler(path, params):
            if path == "/works/doi:10.1000/test.doi":
                return doi_work
            if path == "/authors/A123":
                return _author("A123", "Dingguo Xu", works=12)
            if path == "/authors":
                if params.get("search") and not params.get("filter"):
                    return {"results": [unrelated], "meta": {"count": 1}}
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            if path == "/institutions":
                return {"results": [], "meta": {"count": 0}}
            return None

        profile_text = (
            "Dingguo Xu is a professor at Sichuan University.\n"
            "Email: dingguo.xu@example.edu\n"
            "Research interests: MOF adsorption\n"
            "Representative DOI: 10.1000/test.doi"
        )
        result, _ = _run(
            handler,
            lambda: discover(
                {
                    "query": "Dingguo Xu",
                    "institution": "四川大学",
                    "department": "化学学院",
                    "profile_text": profile_text,
                    "homepage": "https://example.edu/xu",
                },
                {},
            ),
        )
        by_id = {a["id"]: a for a in result["authors"]}
        tied = by_id["A123"]
        other = by_id["A999"]
        self.assertEqual(tied["homepage"], "https://example.edu/xu")
        self.assertTrue(any("dingguo.xu@example.edu" in e for e in tied["evidence"]))
        self.assertEqual(other["homepage"], "")
        self.assertFalse(any("dingguo.xu@example.edu" in e for e in other["evidence"]))
        self.assertFalse(any("example.edu/xu" in e for e in other["evidence"]))
        self.assertFalse(any("MOF adsorption" in e for e in other["evidence"]))

    def test_orcid_and_doi_queries_skip_unrelated_broad_requests_and_narrow_fields(self):
        def orcid_handler(path, params):
            if path == "/authors":
                if params.get("filter", "").startswith("orcid:"):
                    return {
                        "results": [
                            _author("A1", "Xin Wang", orcid="0000-0002-1825-0097", works=5)
                        ],
                        "meta": {"count": 1},
                    }
                raise AssertionError("unexpected broad author search for ORCID query")
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            if path == "/institutions":
                raise AssertionError("unexpected institution lookup for ORCID query")
            return None

        result, stub = _run(
            orcid_handler,
            lambda: discover({"query": "0000-0002-1825-0097"}, {}),
        )
        self.assertEqual(result["authors"][0]["id"], "A1")
        self.assertFalse(any(c[0] == "/institutions" for c in stub.calls))
        for path, params, _kwargs in stub.calls:
            if path in ("/authors", "/works", "/institutions"):
                self.assertIn("select", params)
        self.assertFalse(
            any(
                c[0] == "/authors"
                and "affiliations.institution.id" in str(c[1].get("filter") or "")
                for c in stub.calls
            )
        )

        doi_work = _work(
            "10.1000/test.doi",
            "Representative paper",
            2023,
            [
                _authorship(
                    "A123",
                    "Dingguo Xu",
                    insts=[("I123", "Sichuan University")],
                    raw=["College of Chemistry, Sichuan University"],
                )
            ],
        )

        def doi_handler(path, params):
            if path == "/works/doi:10.1000/test.doi":
                return doi_work
            if path == "/authors/A123":
                return _author("A123", "Dingguo Xu", works=10)
            if path == "/authors":
                if params.get("filter"):
                    raise AssertionError("unexpected filtered author search for DOI query")
                return {
                    "results": [
                        _author("A999", "Dingguo Xu", insts=[("I123", "Sichuan University")])
                    ],
                    "meta": {"count": 1},
                }
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            if path == "/institutions":
                raise AssertionError("unexpected institution lookup for DOI query")
            return None

        result, stub = _run(
            doi_handler,
            lambda: discover(
                {
                    "query": "Dingguo Xu",
                    "institution": "四川大学",
                    "department": "化学学院",
                    "doi": "10.1000/test.doi",
                },
                {},
            ),
        )
        self.assertEqual(result["authors"][0]["id"], "A123")
        author_search_calls = [
            c for c in stub.calls if c[0] == "/authors" and c[1].get("search")
        ]
        self.assertEqual(len(author_search_calls), 1)
        self.assertEqual(int(author_search_calls[0][1].get("page") or 1), 1)
        self.assertFalse(
            any(
                c[0] == "/works"
                and "raw_author_name.search" in str(c[1].get("filter") or "")
                for c in stub.calls
            )
        )
        for path, params, _kwargs in stub.calls:
            if path in ("/authors", "/works", "/institutions"):
                self.assertIn("select", params)
            if path == "/works" and str(params.get("filter") or "").startswith("author.id:"):
                self.assertLessEqual(int(params.get("per-page") or 100), 50)

    def test_large_same_name_sample_avoids_per_author_profile_fetches(self):
        profiles = [
            _author(
                f"A{100 + i}",
                "Xin Wang",
                insts=[("I123", "Sichuan University")],
                works=1000 - i,
            )
            for i in range(80)
        ]
        raw_works = [
            _work(
                f"10.2000/w{i}",
                f"Raw paper {i}",
                2024,
                [
                    _authorship(
                        f"A{5000 + i}",
                        "Xin Wang",
                        insts=[("I123", "Sichuan University")],
                        raw=["College of Chemistry, Sichuan University"],
                    )
                ],
            )
            for i in range(12)
        ]

        def handler(path, params):
            if path == "/institutions":
                return {
                    "results": [
                        {"id": "https://openalex.org/I123", "display_name": "Sichuan University"}
                    ],
                    "meta": {"count": 1},
                }
            if path == "/authors":
                if params.get("filter") == "affiliations.institution.id:I123":
                    return {"results": profiles, "meta": {"count": len(profiles)}}
                return {"results": [], "meta": {"count": 0}}
            if path.startswith("/authors/"):
                raise AssertionError("unexpected per-author profile request")
            if path.startswith("/works"):
                filt = params.get("filter", "")
                if "raw_author_name.search" in filt:
                    return {"results": raw_works, "meta": {"count": len(raw_works)}}
                return {"results": [], "meta": {"count": 0}}
            return None

        result, stub = _run(
            handler,
            lambda: discover(
                {"query": "王欣", "institution": "四川大学", "department": "化学学院"},
                {},
            ),
        )
        self.assertTrue(result["authors"])
        self.assertFalse(any(c[0].startswith("/authors/") for c in stub.calls))
        enrichment_calls = [
            c for c in stub.calls
            if c[0] == "/works" and str(c[1].get("filter") or "").startswith("author.id:")
        ]
        self.assertLessEqual(len(enrichment_calls), 3)
        self.assertTrue(
            all(int(c[1].get("per-page") or 100) <= 50 for c in enrichment_calls)
        )
        for path, params, _kwargs in stub.calls:
            if path in ("/authors", "/works", "/institutions"):
                self.assertIn("select", params)

    def test_no_hardcoded_professor_or_sample_identifiers(self):
        with open(author_discovery.__file__, "r", encoding="utf-8") as handle:
            source = handle.read()
        for forbidden in ("徐定国", "王欣", "Dingguo Xu", "0000-0002-1825-0097", "A1035"):
            self.assertNotIn(forbidden, source)


class OpenAlexHelperTests(unittest.TestCase):
    def test_additive_openalex_helpers(self):
        calls = []

        def fake_get(path, params, **kwargs):
            calls.append((path, dict(params)))
            if path == "/authors":
                if params.get("filter", "").startswith("affiliations.institution.id"):
                    return {
                        "results": [
                            _author("A1", "Xin Wang", insts=[("I123", "Sichuan University")])
                        ],
                        "meta": {"count": 1},
                    }
                if params.get("filter", "").startswith("orcid:"):
                    return {"results": [_author("A1", "Xin Wang", orcid="0000-0002-1825-0097")],
                            "meta": {"count": 1}}
                return {"results": [_author("A1", "Xin Wang")], "meta": {"count": 1}}
            if path == "/institutions":
                return {
                    "results": [
                        {
                            "id": "https://openalex.org/I123",
                            "display_name": "Sichuan University",
                            "ror": "https://ror.org/012345678",
                            "display_name_alternatives": ["四川大学"],
                        }
                    ],
                    "meta": {"count": 1},
                }
            if path.startswith("/works/doi:"):
                return _work(
                    "10.1000/x",
                    "Paper",
                    2024,
                    [_authorship("A1", "Xin Wang", insts=[("I123", "Sichuan University")])],
                )
            if path == "/works":
                return {
                    "results": [
                        _work(
                            "10.1000/x",
                            "Paper",
                            2024,
                            [_authorship("A1", "Xin Wang")],
                        )
                    ],
                    "meta": {"count": 1},
                }
            return None

        with patch.object(openalex, "_get", side_effect=fake_get):
            authors, meta = openalex.search_authors_page(
                "Xin Wang", institution_id="I123", page=1, per_page=100
            )
            self.assertEqual(authors[0]["id"], "A1")
            self.assertEqual(authors[0]["institution_ids"], ["I123"])
            self.assertEqual(meta["count"], 1)
            self.assertEqual(calls[-1][1]["search"], "Xin Wang")
            self.assertEqual(calls[-1][1]["filter"], "affiliations.institution.id:I123")
            self.assertEqual(calls[-1][1]["per-page"], 100)

            orcid_profiles = openalex.get_authors_by_orcid("0000-0002-1825-0097")
            self.assertEqual(orcid_profiles[0]["orcid"], "0000-0002-1825-0097")
            self.assertEqual(calls[-1][1]["filter"], "orcid:0000-0002-1825-0097")

            institutions = openalex.search_institutions_rich("四川大学")
            self.assertEqual(institutions[0]["openalex_id"], "I123")
            self.assertEqual(institutions[0]["ror"], "012345678")

            raw_work = openalex.get_work_raw_by_doi("https://doi.org/10.1000/X")
            self.assertEqual(raw_work["authorships"][0]["author"]["display_name"], "Xin Wang")
            self.assertEqual(calls[-1][0], "/works/doi:10.1000/x")

            raw_works, _ = openalex.get_works_raw_by_author_ids(["A1", "A2"])
            self.assertEqual(raw_works[0]["authorships"][0]["author"]["id"],
                             "https://openalex.org/A1")
            self.assertIn("author.id:A1|A2", calls[-1][1]["filter"])

        self.assertEqual(openalex.normalize_doi("https://doi.org/10.1000/X."), "10.1000/x")
        self.assertEqual(openalex.normalize_doi("not a doi"), "")

    def test_author_discovery_helpers_request_narrow_select_fields(self):
        calls = []

        def fake_get(path, params, **kwargs):
            calls.append((path, dict(params)))
            if path == "/authors":
                return {
                    "results": [
                        {
                            "id": "https://openalex.org/A1",
                            "display_name": "Xin Wang",
                            "works_count": 3,
                            "last_known_institutions": [
                                {
                                    "id": "https://openalex.org/I123",
                                    "display_name": "Sichuan University",
                                }
                            ],
                            "affiliations": [
                                {
                                    "institution": {
                                        "id": "https://openalex.org/I123",
                                        "display_name": "Sichuan University",
                                    }
                                }
                            ],
                        }
                    ],
                    "meta": {"count": 1},
                }
            if path == "/institutions":
                return {
                    "results": [
                        {"id": "https://openalex.org/I123", "display_name": "Sichuan University"}
                    ],
                    "meta": {"count": 1},
                }
            if path.startswith("/works"):
                return {"results": [], "meta": {"count": 0}}
            return None

        with patch.object(openalex, "_get", side_effect=fake_get):
            authors, _ = openalex.search_authors_page("Xin Wang", page=1, per_page=100)
            self.assertEqual(
                authors[0]["last_known_institution_ids"], ["I123"]
            )
            self.assertEqual(
                authors[0]["last_known_institution_entries"][0]["name"],
                "Sichuan University",
            )
            openalex.get_author_profile("A1")
            openalex.get_authors_by_orcid("0000-0002-1825-0097")
            openalex.search_institutions_rich("四川大学")
            openalex.get_work_raw_by_doi("10.1000/x")
            openalex.get_works_raw_by_author_ids(["A1", "A2"])
        self.assertTrue(calls)
        for path, params in calls:
            self.assertIn("select", params, path)
            self.assertTrue(params["select"])


if __name__ == "__main__":
    unittest.main()
