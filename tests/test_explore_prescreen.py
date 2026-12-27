"""Offline acceptance checks. All sources, generators and encoders are local doubles."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from core import explore_agent, explore_candidates, explore_embeddings, explore_search
from core import explore_prescreen as screen
from core.db import Database
from core.explorer import Explorer, params_for


def plan():
    return dict(queries=["epoxy diffusion", "epoxy molecular diffusion simulation"],
                concepts=[dict(label="环氧", terms=["epoxy", "epoxy resin"]),
                          dict(label="扩散", terms=["diffusion", "transport"])],
                criteria=[dict(label="材料", kind="must", terms=["epoxy network", "epoxy resin"]),
                          dict(label="研究现象", kind="must", terms=["diffusion mechanism"]),
                          dict(label="微观证据", kind="prefer", terms=["free volume", "hydrogen bonding"]),
                          dict(label="微观方法", kind="prefer", terms=["molecular dynamics"])],
                hard_exclude=[], year_from=0, year_to=0, limit=0, type="", note="")


def paper(i, title=None, abstract="water diffusion in epoxy resin"):
    return dict(doi=f"10.1234/test{i}", title=title or f"Epoxy diffusion study {i}",
                abstract=abstract, year=2024, sources=["openalex"], journal="Example", score=5,
                origins=[dict(source="openalex", branch="epoxy diffusion", lane="relevance",
                              query="epoxy diffusion", rank=i + 1, page=1)])


def work(i):
    return dict(id=f"https://openalex.org/W{1000+i}", doi=f"https://doi.org/10.1234/test{i}",
                title=f"Epoxy diffusion study {i}", publication_year=2024, type="article",
                primary_location={"source": {"display_name": "Example"}},
                abstract_inverted_index={"water": [0], "diffusion": [1], "in": [2],
                                         "epoxy": [3], "resin": [4]}, referenced_works=[])


def args(**kw):
    return dict(dict(mode="keyword", query="环氧微观扩散", keywords="epoxy diffusion",
                     extra_queries=[], sources=["openalex"], year_from=0, year_to=0,
                     agent=True, deep=True, limit=0, pause_every=500, pause_seconds=120,
                     type="", _prescreen=True), **kw)


def fake_judge(entries, *a, **kw):
    for p in entries:
        p.update(agent_tier="high", agent_verified=True, agent_evidence="water diffusion")
    return dict(high=len(entries), medium=0, uncertain=0, judged=len(entries), failed=0,
                unjudged=0, irrelevant=0)


class RankingTests(unittest.TestCase):
    def test_mechanism_words_reordered_and_branch_votes(self):
        items = [paper(0, "Magnetic epoxy resin slurry and grouting diffusion mechanism",
                       "Grouting diffusion mechanism for filling underground cracks"),
                 paper(1, "Mechanism Study of Water Diffusion in Cross-Linked Epoxy Networks via Molecular Dynamics",
                       "Water transport depends on free volume and hydrogen bonding in epoxy networks.")]
        old = explore_agent._pre_rank(items, plan()["criteria"])
        self.assertIs(old[0], items[0])
        ordered, meta = screen.rank_candidates(items, plan(), args())
        self.assertEqual(ordered[0]["doi"], items[1]["doi"])
        self.assertIn("diffusion mechanism", ordered[0]["prescreen_signals"]["matched_terms"])
        self.assertEqual(meta["mode"], "basic")
        items[0]["origins"] *= 10
        again, _ = screen.rank_candidates(items[::-1], plan(), args())
        self.assertEqual([(p["doi"], p["prescreen_score"]) for p in ordered],
                         [(p["doi"], p["prescreen_score"]) for p in again])

    def test_synonyms_share_one_vote_distinct_branches_add_evidence(self):
        p = paper(0)
        p["origins"].append(dict(p["origins"][0], branch="epoxy transport"))
        first = screen.rank_candidates([p], plan(), args())[0][0]["prescreen_signals"]
        self.assertAlmostEqual(first["rrf"], 1 / 61)
        p["origins"].append(dict(p["origins"][0], branch="epoxy diffusion simulation"))
        second = screen.rank_candidates([p], plan(), args())[0][0]["prescreen_signals"]
        self.assertAlmostEqual(second["rrf"], 2 / 61)
        self.assertIn(second["best_query"], plan()["queries"])

    def test_unseen_fields_and_legacy_comparison(self):
        for query, a, b, evidence, synonyms in [
            ("MOF adsorption simulation", "Molecular simulation of adsorption in a MOF",
             "Survey of synthesis methods", "Grand canonical Monte Carlo sampling of adsorption",
             ["grand canonical Monte Carlo", "GCMC"]),
            ("information retrieval ranking", "Ranking for information retrieval",
             "Database engineering survey", "Reciprocal rank fusion of retrieval lists",
             ["reciprocal rank fusion", "RRF"]),
        ]:
            with self.subTest(query=query):
                rule = dict(queries=[query], criteria=[dict(kind="must", label=query, terms=[query]),
                                                      dict(kind="prefer", label="evidence", terms=synonyms)])
                docs = [paper(0, b, "Methods and applications"), paper(1, a, evidence)]
                old = explore_agent._pre_rank(docs, rule["criteria"])
                new, _ = screen.rank_candidates(docs, rule, dict(query=query))
                self.assertEqual(new[0]["title"], a)
                self.assertGreaterEqual(int(new[0]["title"] == a), int(old[0]["title"] == a))
                docs[1]["abstract"] = synonyms[-1]
                self.assertEqual(screen.rank_candidates(docs, rule, dict(query=query))[0][0]["title"], a)

    def test_no_encoder_import_or_download_and_whole_round_fallback(self):
        items = [paper(i) for i in range(6)]
        with patch.object(explore_embeddings, "similarities") as encode:
            baseline, _ = screen.rank_candidates(items, plan(), args())
            encode.assert_not_called()
        for problem in [MemoryError(), TimeoutError(), FileNotFoundError(), RuntimeError(), ValueError()]:
            with patch.object(explore_embeddings, "similarities", side_effect=problem):
                actual, meta = screen.rank_candidates(items, plan(), args(local_embedding=True))
                self.assertEqual(actual, baseline)
                self.assertTrue(meta["fallback_reason"])
        for scores in [[.9], [float("nan")] * 6]:
            with patch.object(explore_embeddings, "similarities", return_value=(scores, {})):
                self.assertEqual(screen.rank_candidates(items, plan(), args(local_embedding=True))[0], baseline)
        with patch.object(explore_embeddings, "similarities", return_value=([0, 0, 0, 0, 0, .9], {"device": "cpu"})):
            enhanced, meta = screen.rank_candidates(items, plan(), args(local_embedding=True))
            self.assertEqual(meta["mode"], "local")
            self.assertEqual(enhanced[0]["basic_rank"], 6)
            self.assertEqual(len(enhanced), len(baseline))

    def test_encoder_batch_cache_invalidation_and_cleanup(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("optional numpy")
        calls = []
        class Encoder:
            def encode(self, texts, batch_size, **kw):
                calls.append(batch_size)
                if len(calls) == 1:
                    raise MemoryError()
                return np.tile(np.eye(1, 1024, dtype=np.float32), (len(texts), 1))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model = root / "model"
            model.mkdir()
            cache = root / "cache.db"
            def run(docs):
                return explore_embeddings._encode(model, cache, ["question", *docs], Encoder, "cpu", np)
            self.assertEqual(run(["a", "b"])["hits"], 0)
            self.assertEqual(calls[:2], [4, 2])
            self.assertEqual(run(["a", "b"])["hits"], 2)
            self.assertEqual(run(["a", "changed"])["hits"], 1)
            (model / "config.json").write_text("{}")
            self.assertEqual(run(["a", "b"])["hits"], 0)
            with patch.object(explore_embeddings, "_paths", return_value=(model, cache)):
                explore_embeddings.clear_cache()
            self.assertEqual(run(["a", "b"])["hits"], 0)

    def test_alternate_branch_only_for_near_ties_with_evidence(self):
        rows = [paper(i) for i in range(5)]
        for i, p in enumerate(rows):
            p.update(prescreen_score=1 - .02 * i,
                     prescreen_signals=dict(best_query="a" if i < 3 else "b", concept=2))
        rows[3]["prescreen_signals"]["concept"] = 0
        picked = screen.select_queue(rows, 3)
        self.assertEqual(picked, [rows[0], rows[1], rows[4]])
        self.assertIn("selection_reason", rows[2])
        self.assertIn("selection_reason", rows[4])
        rows[4]["prescreen_score"] = .5
        self.assertEqual(screen.select_queue(rows, 3), rows[:3])

    def test_minilm_uses_english_plan_and_only_approved_models(self):
        with patch.object(explore_embeddings, "similarities", return_value=([.75], {})) as encode:
            screen.rank_candidates([paper(0)], plan(), args(local_embedding=True,
                                                            embedding_model=explore_embeddings.MINI))
            self.assertIn("epoxy molecular diffusion", encode.call_args.args[0])
            self.assertNotIn("环氧", encode.call_args.args[0])
        with self.assertRaises(ValueError):
            explore_embeddings.status("../untrusted")

    def test_switch_validation(self):
        from core.explore_embeddings import MINI, MODEL
        for local in (False, True):
            for semantic in (False, True):
                p = params_for(dict(mode="sentence", query="test", agent=True,
                                    local_embedding=local, openalex_semantic=semantic))
                self.assertIs(p["local_embedding"], local)
                self.assertIs(p["openalex_semantic"], semantic)
        # Ordinary sentence topics may opt into local vectors, but online semantic
        # retrieval stays agent-only and the stored flag is always false.
        for local in (False, True):
            p = params_for(dict(mode="sentence", query="test", agent=False,
                                local_embedding=local, embedding_model=MINI))
            self.assertIs(p["local_embedding"], local)
            self.assertIs(p["openalex_semantic"], False)
            self.assertEqual(p["embedding_model"], MINI)
        legacy = params_for(dict(mode="sentence", query="test", agent=False))
        self.assertIs(legacy["local_embedding"], False)
        self.assertIs(legacy["openalex_semantic"], False)
        self.assertEqual(legacy["embedding_model"], MODEL)
        legacy_agent = params_for(dict(mode="sentence", query="test", agent=True))
        self.assertIs(legacy_agent["local_embedding"], False)
        self.assertIs(legacy_agent["openalex_semantic"], False)
        base = dict(mode="sentence", query="test", agent=True)
        for invalid in [dict(base, local_embedding=1),
                        dict(base, openalex_semantic="true"),
                        dict(base, openalex_semantic=True, sources=["crossref"]),
                        dict(base, embedding_model="bad-model"),
                        dict(mode="sentence", query="test", agent=False, openalex_semantic=True),
                        dict(mode="sentence", query="test", agent=False, author_id="A123", local_embedding=True),
                        dict(mode="keyword", query="test", local_embedding=True),
                        dict(mode="similar", query="10.1234/x", local_embedding=True),
                        dict(mode="sentence", query="test", agent=False, embedding_model="bad-model")]:
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    params_for(invalid)


class RecallTests(unittest.TestCase):
    def test_cross_page_doi_and_abstract_upgrades_preserve_previous_snapshot(self):
        for variant in ("first_weak", "second_weak", "missing_abstract"):
            with self.subTest(variant=variant):
                def get(src, path, opts, key):
                    first = opts["page"] == 1
                    items = [work(i) for i in range(100)] if first else [work(99)]
                    if variant == ("first_weak" if first else "second_weak"):
                        items[-1]["doi"] = None
                    if first and variant == "missing_abstract":
                        items[-1]["abstract_inverted_index"] = None
                    return {"results": items}

                with patch.object(explore_search, "_get", side_effect=get), \
                     patch("utils.explore_ranks.ranks", return_value={}), \
                     patch("utils.explore_ranks.scu_ranks", return_value={}):
                    params = args(pause_every=100)
                    result = explore_search.search(params)
                    ranked, meta = screen.rank_candidates(result["pool"], plan(), params)
                    snap = screen.Snapshot()
                    snap.record(result, ranked, ranked[:3], 1, meta)
                    previous = snap.finish()
                    saved = copy.deepcopy(previous)
                    resumed = explore_agent.continue_prescreen(args(db_path=""), plan(), previous)
                    self.assertEqual(saved, previous)
                    self.assertEqual((resumed["fetched_unique"], resumed["eligible"],
                                      resumed["added_candidates"], resumed["selected"]), (100, 100, 0, 3))
                    row = next(p for p in resumed["candidates"] if p["doi"] == "10.1234/test99")
                    self.assertEqual(len(row["origins"]), 2)
                    self.assertTrue(row["abstract"])
                    full = explore_search.search(args())
                    self.assertEqual({screen.candidate_key(r) for r in full["pool"]},
                                     {r["candidate_key"] for r in resumed["candidates"]})

    def test_coverage_semantic_optional_impact_and_secrets(self):
        for enabled in [False, True]:
            calls = []
            def get(src, path, opts, key):
                calls.append(opts)
                return dict(results=[work(1), work(2)], meta={"count": 2})
            with patch.object(explore_search, "_get", side_effect=get):
                r = explore_search.search(args(openalex_api_key="secret-key", prefer_recent=True,
                    extra_queries=["epoxy transport"], openalex_semantic=enabled, _impact=True))
            self.assertEqual(sum("search.semantic" in q for q in calls), int(enabled))
            keyword = [q for q in calls if "search" in q]
            self.assertIn("filter", keyword[0])
            self.assertNotIn("filter", keyword[1])
            self.assertEqual(keyword[0]["search"], keyword[1]["search"])
            self.assertTrue(any(q.get("sort") == "cited_by_count:desc" for q in calls))
            self.assertEqual(len(r["pool"]), 2)
            self.assertEqual(len(r["pool"][0]["origins"]), len(calls))
            self.assertNotIn("secret-key", json.dumps(r))

    def test_budget_covers_distinct_queries_and_sanitizes_transport_errors(self):
        def get(src, path, opts, key):
            if src == "crossref":
                raise ValueError("HTTP 429 https://example.org?api_key=private-credential")
            return dict(results=[work(i) for i in range(100)])
        p = args(sources=["openalex", "crossref"], extra_queries=["epoxy transport"],
                 max_requests=2, prefer_recent=True)
        with patch.object(explore_search, "_get", side_effect=get):
            r = explore_search.search(p)
        self.assertEqual(r["requests_used"], 2)
        self.assertEqual(r["paths"][1]["query"], "epoxy diffusion")
        self.assertEqual([s["lane"] for s in r["paths"][:2]], ["recent", "relevance"])
        self.assertEqual(r["paths"][1]["stop_reason"], "失败或限流")
        self.assertIn("429", str(r["warnings"]))
        self.assertNotIn("private-credential", json.dumps(r))
        self.assertTrue(all(s["stop_reason"].startswith("未执行") for s in r["paths"][2:]))

    def test_citation_metric_is_traceable_and_missing_is_distinct_from_zero(self):
        def get(src, path, opts, key):
            return dict(results=[work(0), dict(work(1), cited_by_count=0),
                                 dict(work(2), cited_by_count=15)])
        with patch.object(explore_search, "_get", side_effect=get):
            rows = {p["doi"]: p for p in explore_search.search(args())["pool"]}
        self.assertNotIn("citation_source", rows["10.1234/test0"])
        self.assertEqual(rows["10.1234/test1"]["citation_source"], "openalex")
        self.assertEqual(rows["10.1234/test2"]["citations"], 15)

    def test_exhausted_and_resumed_sets_agree(self):
        def get(src, path, opts, key):
            numbers = range(100) if opts["page"] == 1 else range(95, 107)
            return dict(results=[work(i) for i in numbers])
        with patch.object(explore_search, "_get", side_effect=get):
            full = explore_search.search(args())
            first = explore_search.search(args(pause_every=100))
            following = explore_search.search(args(), resume_state=first["pagination"])
        self.assertEqual({p["doi"] for p in full["pool"]},
                         {p["doi"] for p in first["pool"] + following["pool"]})
        self.assertFalse(following["has_more"])

    def test_resume_repeated_pages_and_partial_failure(self):
        def get(src, path, opts, key):
            if src == "crossref":
                raise ValueError("HTTP 429")
            return dict(results=[work(i) for i in range(100)])
        p = args(sources=["openalex", "crossref"], pause_every=100)
        with patch.object(explore_search, "_get", side_effect=get):
            result = explore_search.search(p)
            self.assertTrue(result["paths"][1]["stop_reason"].startswith("未执行"))
            r = explore_search.search(p, resume_state=result["pagination"])
            self.assertEqual(r["paths"][0]["stop_reason"], "重复页，已暂停")
            self.assertEqual(r["paths"][1]["stop_reason"], "失败或限流")
            self.assertTrue(r["has_more"])

    def test_multiple_seed_directions_with_request_cap(self):
        def get(src, path, opts, key):
            if path:
                i = int(path[-1])
                return dict(work(i), referenced_works=["https://openalex.org/W202"])
            return dict(results=[work(55)])
        seed = dict(doi="10.1234/test1", direction="cites")
        with patch.object(explore_search, "_get", side_effect=get) as api:
            result = explore_search.search(args(internal_seed=seed, _other_seeds=["10.1234/test2"],
                                                max_requests=6))
        self.assertEqual(api.call_count, 6)
        self.assertEqual({p["branch"] for p in result["paths"]}, {"cites", "references"})
        self.assertEqual(len(result["pool"][0]["origins"]), 4)

    def test_screen_before_enrichment_and_inclusive_counts(self):
        def enrich(rows, *a, **kw):
            for p in rows:
                p["abstract"] = "new later evidence"
        with patch.object(explore_search, "search", return_value={"pool": [paper(i) for i in range(100)]}), \
             patch.object(explore_agent, "_enrich_abstracts", side_effect=enrich), \
             patch.object(explore_agent, "_judge_round", side_effect=fake_judge), \
             patch.object(explore_agent, "MAX_ROUNDS", 1):
            r = explore_agent.run(args(), plan(), {}, db_path="fixture.db")
        s = r["prescreen"]
        self.assertEqual(s["eligible"], 100)
        self.assertEqual(s["selected"] + s["outside_queue"], 100)
        self.assertGreater(s["outside_queue"], 0)
        self.assertEqual(s["candidates"][0]["abstract"], paper(0)["abstract"])
        self.assertEqual(r["papers"][0]["abstract"], "new later evidence")
        self.assertEqual(s["candidates"][0]["enriched_abstract"], "new later evidence")
        self.assertTrue(s["candidates"][0]["retained"])
        self.assertEqual(s["candidates"][0]["outcome"], "高相关")


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "sandbox.db"
        ctx = SimpleNamespace(db_path=path, db=Database(str(path)),
                              config={"web": {}, "llm": {"provider": "mock", "mock": {"model": "fake"}}})
        self.addCleanup(ctx.db.close)
        self.ex = Explorer(ctx)

    def settled(self, eid):
        for _ in range(200):
            with self.ex.connection() as conn:
                row = self.ex.item(conn, eid)
            if row["status"] != "running":
                self.assertFalse(row["error"], row["error"])
                return self.ex.read(eid)
            time.sleep(.025)
        self.fail("worker timeout")

    def test_versioned_retrieval_only_no_model_calls(self):
        calls = []
        def get(src, path, opts, key):
            calls.append(opts)
            return dict(results=[work(i) for i in (range(100) if len(calls) == 1 else [99, 100, 101])])
        rule = plan()
        rule["queries"] = ["epoxy diffusion"]
        with patch.object(explore_search, "_get", side_effect=get), \
             patch.object(explore_agent, "_judge_round", side_effect=fake_judge), \
             patch.object(explore_agent, "MAX_ROUNDS", 1), \
             patch("core.explore_ai._complete", side_effect=AssertionError()) as llm:
            eid = self.ex.launch(dict(mode="sentence", agent=True, query="epoxy diffusion",
                                      sources=["openalex"], adaptive_plan=rule, pause_every=100))["id"]
            v1 = self.settled(eid)
            self.assertEqual(v1["prescreen"]["eligible"], 100)
            self.assertTrue(v1["prescreen"]["has_more"])
            self.assertNotIn("resume", v1["prescreen"])
            self.assertNotIn("candidates", v1["prescreen"])
            self.ex.post(dict(action="continue", id=eid, version=1))
            v2 = self.settled(eid)
            self.assertEqual([q["page"] for q in calls], [1, 2])
            self.assertEqual(v2["version"], 2)
            self.assertEqual(v2["prescreen"]["added_candidates"], 2)
            self.assertEqual(v2["prescreen"]["eligible"], 102)
            self.assertEqual(v1["prescreen"]["selected"], v2["prescreen"]["selected"])
            self.assertEqual([p["key"] for p in v1["papers"]], [p["key"] for p in v2["papers"]])
            self.assertEqual(self.ex.read(eid, 1)["prescreen"], v1["prescreen"])
            self.assertEqual(self.ex.candidate_page(eid, 2, search="study 101")["total"], 1)
            self.assertEqual(self.ex.candidate_page(eid, 1, search="study 101")["total"], 0)
            with self.assertRaises(ValueError):
                self.ex.launch_continue(eid, 1)
            llm.assert_not_called()

    def test_paging_full_pool_filters_and_cascade(self):
        items = [paper(i) for i in range(978)]
        ranked, meta = screen.rank_candidates(items, plan(), args())
        snap = screen.Snapshot()
        snap.record(dict(pool=items), ranked, ranked[:57], 1, meta)
        data = snap.finish()
        self.assertEqual((data["eligible"], data["selected"], data["outside_queue"]), (978, 57, 921))
        with self.ex.connection() as db:
            db.execute("INSERT INTO explorations(id, name, params, version) VALUES(1,'x','{}',1)")
            db.execute("INSERT INTO explore_versions VALUES(1,1,'x',49,49,'{}')")
            explore_candidates.save(db, 1, 1, data)
            self.assertEqual(db.execute("SELECT count(*) FROM articles").fetchone()[0], 0)
        self.assertEqual(self.ex.candidate_page(1, 1, selection="outside")["total"], 921)
        self.assertEqual(self.ex.candidate_page(1, 1, selection="selected", source="openalex",
                                               branch="epoxy diffusion")["total"], 57)
        self.assertEqual(len(self.ex.candidate_page(1, 1, page=40)["candidates"]), 3)
        self.assertEqual(self.ex.candidate_page(1, 1, source="scopus")["total"], 0)
        with self.assertRaises(ValueError):
            self.ex.candidate_page(2, 1)
        with self.assertRaises(ValueError):
            self.ex.candidate_page(1, 2)
        with self.ex.connection() as db:
            db.execute("DELETE FROM explorations WHERE id=1")
            self.assertEqual(db.execute("SELECT count(*) FROM explore_candidates").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM explore_recall_state").fetchone()[0], 0)

    def test_old_version_and_cancel(self):
        with self.ex.connection() as db:
            db.execute("INSERT INTO explorations(id, name, params, version) VALUES(1,'x','{}',1)")
            db.execute("INSERT INTO explore_versions VALUES(1,1,'x',0,0,'{}')")
        self.assertNotIn("prescreen", self.ex.read(1))
        with self.assertRaises(ValueError):
            self.ex.candidate_page(1, 1)
        event = threading.Event()
        event.set()
        with self.assertRaises(ValueError):
            self.ex._save_continuation(1, 1, {}, {}, event)
        self.assertEqual(self.ex.read(1)["version"], 1)
