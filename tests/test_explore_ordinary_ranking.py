"""Offline regression contracts for ordinary sentence-topic ranking.

All sources, encoders and model calls are local doubles; no network or real DB.
"""
import copy
import json
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from core import explore_agent, explore_ai, explore_embeddings, explore_intent
from core import explore_prescreen as screen, explore_recall, explore_search
from core.db import Database
from core.explorer import Explorer, params_for


def inverted(text):
    out = {}
    for index, word in enumerate(text.split()):
        out.setdefault(word, []).append(index)
    return out


def work(i, *, title=None, abstract="water diffusion in epoxy resin",
         year=2024, citations=0, doi=True):
    return dict(
        id=f"https://openalex.org/W{1000 + i}",
        doi=f"https://doi.org/10.1234/test{i}" if doi else None,
        title=title or f"Epoxy diffusion study {i}",
        publication_year=year,
        type="article",
        primary_location={"source": {"display_name": "Example"}},
        abstract_inverted_index=inverted(abstract),
        cited_by_count=citations,
        referenced_works=[],
    )


def crossref_item(doi, title, *, year=2024, citations=0):
    return dict(
        DOI=doi, title=[title], author=[{"given": "Alice", "family": "Smith"}],
        **{"container-title": ["Example"], "issued": {"date-parts": [[year]]},
           "type": "journal-article", "is-referenced-by-count": citations},
    )


def ordinary_plan(limit=0, **changes):
    rule = dict(
        queries=["epoxy diffusion"],
        concepts=[
            dict(label="环氧", terms=["epoxy"]),
            dict(label="扩散", terms=["diffusion", "transport"]),
        ],
        exclude=[],
        year_from=0, year_to=0, type="", cas=[], jcr=[], scu=[], top=False,
        limit=limit, note="", model="fixture",
    )
    rule.update(changes)
    return rule


def paper(i, *, origins=None, title=None, abstract="water diffusion in epoxy resin",
          year=2024, citations=0, doi=None):
    return dict(
        doi=doi or f"10.1234/test{i}",
        title=title or f"Epoxy diffusion study {i}",
        abstract=abstract,
        year=year,
        journal="Example",
        sources=["openalex"],
        citations=citations,
        score=5,
        origins=origins if origins is not None else [dict(
            source="openalex", branch="epoxy diffusion", query="epoxy diffusion",
            lane="relevance", rank=i + 1, page=1,
        )],
    )


def search_args(**changes):
    args = dict(
        mode="keyword", query="环氧微观扩散", keywords="epoxy diffusion",
        extra_queries=[], sources=["openalex"], year_from=0, year_to=0, type="",
        limit=0, deep=True, pause_every=500, pause_seconds=0,
        sort_preference="relevance", agent=False, local_embedding=False,
        embedding_model=explore_embeddings.MODEL, _prescreen=True,
        _ordinary_quality=True, _age_weight=0.0, reference_year=2026,
    )
    args.update(changes)
    return args


class OrdinaryRankingTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        path = self.folder / "lib.db"
        self.ctx = SimpleNamespace(
            db_path=path,
            db=Database(str(path)),
            api_token="",
            config={"web": {}, "llm": {"provider": "mock", "mock": {"model": "fixture"}}},
        )
        self.addCleanup(self.ctx.db.close)
        self.ctx.explorer = Explorer(self.ctx)
        self.ctx.explorer.abstracts.start = lambda *a, **k: None
        self.plan = ordinary_plan()
        self.plan_calls = 0

    def plan_side_effect(self, *args, **kwargs):
        self.plan_calls += 1
        return copy.deepcopy(self.plan)

    def wait(self, eid, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            data = self.ctx.explorer.read(eid)
            if data["item"]["status"] != "running":
                return data
            time.sleep(.02)
        self.fail("exploration did not finish")

    def create(self, *, get, plan=None, **data):
        self.plan = plan or self.plan
        payload = dict(
            mode="sentence", query="环氧微观扩散", sources=["openalex"],
            sort_preference="relevance", pause_every=500, pause_seconds=0,
            limit=0, deep=True,
        )
        payload.update(data)
        with patch("core.explore_intent.plan", side_effect=self.plan_side_effect), \
             patch.object(explore_search, "_get", side_effect=get):
            eid = self.ctx.explorer.launch(payload)["id"]
            return eid, self.wait(eid)

    def test_ordinary_end_to_end_basic_ranking_plan_reuse_and_no_model(self):
        self.plan = ordinary_plan(exclude=["review"])
        works = [
            work(0, title="Epoxy diffusion study 0"),
            work(1, title="Epoxy diffusion review"),
            work(2, title="Epoxy transport in resin",
                 abstract="water diffusion in epoxy resin"),
            work(3, title="Epoxy diffusion study 3"),
            work(4, title="Epoxy diffusion study 4"),
        ]
        opts_seen = []

        def get(src, path, opts, key):
            opts_seen.append(dict(opts))
            return {"results": works, "meta": {"count": len(works)}}

        model_calls = []
        with patch.object(explore_embeddings, "status",
                          side_effect=AssertionError("device checked while disabled")), \
             patch.object(explore_embeddings, "similarities",
                          side_effect=AssertionError("inference while disabled")), \
             patch.object(explore_embeddings, "start_download",
                          side_effect=AssertionError("automatic download")), \
             patch.object(explore_agent, "_judge_round",
                          side_effect=AssertionError("unexpected judge")), \
             patch.object(explore_ai, "_complete",
                          side_effect=lambda *a, **k: model_calls.append(a)):
            eid, data = self.create(get=get)
            self.assertEqual(self.plan_calls, 1)
            self.assertEqual(model_calls, [])
            self.assertTrue(all("search.semantic" not in o for o in opts_seen))
            self.assertTrue(all(o.get("sort") != "cited_by_count:desc" for o in opts_seen))
            self.assertEqual(data["item"]["status"], "ready")
            self.assertEqual(data["version"], 1)
            self.assertIs(data["item"]["local_embedding"], False)
            self.assertIs(data["item"]["openalex_semantic"], False)
            self.assertEqual(data["item"]["embedding_model"], explore_embeddings.MODEL)
            self.assertFalse(data.get("agent"))
            self.assertNotIn("prescreen", data)
            meta = data["ordinary_ranking"]
            self.assertEqual(set(meta), {
                "mode", "requested_local", "fallback_reason", "model", "device",
                "cache_hits", "eligible", "selected", "limit", "version", "year",
                "recall_version", "recent_score_cap", "prefer_recent",
                "sort_preference", "policy", "locked", "rank_locked", "rank_mode",
            })
            self.assertEqual(meta["mode"], "basic")
            self.assertEqual(meta["recent_score_cap"], 0.0)
            self.assertEqual(meta["recall_version"], 2)
            self.assertEqual(meta["year"], datetime.now().year)
            self.assertEqual(meta["sort_preference"], "relevance")
            self.assertFalse(meta["locked"])
            self.assertFalse(meta["rank_locked"])
            self.assertEqual(meta["rank_mode"], "rerank")
            self.assertIs(meta["requested_local"], False)
            self.assertEqual(meta["fallback_reason"], "")
            self.assertEqual(meta["limit"], 0)
            papers = data["papers"]
            self.assertEqual(len(papers), 4)
            self.assertEqual(meta["eligible"], 4)
            self.assertEqual(meta["selected"], 4)
            self.assertEqual(data["matched"], 4)
            self.assertTrue(all(p["doi"] != "10.1234/test1" for p in papers))
            scores = [p["prescreen_score"] for p in papers]
            self.assertEqual(scores, sorted(scores, reverse=True))
            self.assertEqual(sorted(p["basic_rank"] for p in papers), [1, 2, 3, 4])
            for p in papers:
                self.assertIsNotNone(p["prescreen_signals"])
                self.assertIn("rrf", p["prescreen_signals"])
                self.assertIn("bm25", p["prescreen_signals"])
                self.assertIsNone(p["prescreen_signals"]["embedding"])
                self.assertTrue(p["origins"])
                for origin in p["origins"]:
                    self.assertEqual(set(origin), {
                        "source", "branch", "query", "lane", "rank", "page",
                    })
                    self.assertGreaterEqual(origin["rank"], 1)
            # Update reuses the stored plan and never calls a model again.
            with patch.object(explore_search, "_get", side_effect=get):
                self.ctx.explorer.post({"action": "update", "id": eid})
                updated = self.wait(eid)
            self.assertEqual(self.plan_calls, 1)
            self.assertEqual(updated["version"], 2)
            self.assertEqual(model_calls, [])
            # Automatic tracking also reuses the plan and does not re-judge.
            with self.ctx.explorer.connection() as db:
                db.execute("UPDATE explorations SET interval=1,due='2000-01-01T00:00:00' WHERE id=?", (eid,))
            with patch.object(explore_search, "_get", side_effect=get):
                self.ctx.explorer.launch({}, eid, automatic=True)
                tracked = self.wait(eid)
            self.assertEqual(self.plan_calls, 1)
            self.assertEqual(tracked["version"], 3)
            self.assertEqual(model_calls, [])
            self.assertFalse(tracked.get("agent"))
            self.assertNotIn("prescreen", tracked)
            self.assertIn("ordinary_ranking", tracked)
            self.assertTrue(all(p["doi"] != "10.1234/test1" for p in tracked["papers"]))

    def test_local_embedding_success_failure_metadata_and_no_auto_download(self):
        works = [
            work(0, title="Epoxy diffusion study 0"),
            work(1, title="Epoxy diffusion study 1"),
            work(2, title="Epoxy diffusion study 2"),
        ]

        def get(src, path, opts, key):
            return {"results": works, "meta": {"count": len(works)}}

        # Disabled baseline for fallback comparison.
        _, basic = self.create(get=get)
        basic_order = [p["doi"] for p in basic["papers"]]

        seen = []

        def encode(query, papers, cancel=None, *, model=explore_embeddings.MODEL):
            seen.append((query, len(papers), model, cancel is not None))
            return [.1, .9, .2], dict(model=model, device="cuda", cache_hits=2)

        with patch.object(explore_embeddings, "similarities", side_effect=encode), \
             patch.object(explore_embeddings, "status",
                          side_effect=AssertionError("status must be inside encoder")), \
             patch.object(explore_embeddings, "start_download",
                          side_effect=AssertionError("automatic download")):
            _, local = self.create(
                get=get, local_embedding=True, embedding_model=explore_embeddings.MINI,
            )
        meta = local["ordinary_ranking"]
        self.assertEqual(meta["mode"], "local")
        self.assertIs(meta["requested_local"], True)
        self.assertEqual(meta["fallback_reason"], "")
        self.assertEqual(meta["model"], explore_embeddings.MINI)
        self.assertEqual(meta["device"], "cuda")
        self.assertEqual(meta["cache_hits"], 2)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][1], 3)
        self.assertEqual(seen[0][2], explore_embeddings.MINI)
        self.assertTrue(seen[0][3])
        self.assertTrue(all(p["prescreen_signals"]["embedding"] is not None
                            for p in local["papers"]))
        # Highest embedding score is reflected in the saved signal.
        by_doi = {p["doi"]: p for p in local["papers"]}
        self.assertEqual(
            max(by_doi.values(), key=lambda p: p["prescreen_signals"]["embedding"])["doi"],
            "10.1234/test1",
        )

        with patch.object(explore_embeddings, "similarities",
                          side_effect=RuntimeError("encoder failed")):
            _, failed = self.create(
                get=get, local_embedding=True, embedding_model=explore_embeddings.MINI,
            )
        meta = failed["ordinary_ranking"]
        self.assertEqual(meta["mode"], "basic")
        self.assertIs(meta["requested_local"], True)
        self.assertTrue(meta["fallback_reason"])
        self.assertEqual([p["doi"] for p in failed["papers"]], basic_order)
        self.assertEqual(
            [p["prescreen_score"] for p in failed["papers"]],
            [p["prescreen_score"] for p in basic["papers"]],
        )
        self.assertTrue(all(p["prescreen_signals"]["embedding"] is None
                            for p in failed["papers"]))

    def test_cancel_during_vector_ranking_commits_nothing(self):
        # Direct rank_candidates cancel paths.
        items = [paper(i) for i in range(3)]
        cancel = threading.Event()
        with patch.object(explore_embeddings, "similarities",
                          side_effect=AssertionError("must not encode when already cancelled")):
            ordered, meta = screen.rank_candidates(
                items, ordinary_plan(), search_args(local_embedding=True), cancel=cancel,
            )
        cancel.set()
        with patch.object(explore_embeddings, "similarities",
                          side_effect=AssertionError("must not encode when already cancelled")):
            ordered, meta = screen.rank_candidates(
                items, ordinary_plan(), search_args(local_embedding=True), cancel=cancel,
            )
        self.assertEqual(meta["mode"], "basic")
        self.assertEqual(meta["fallback_reason"], "用户已停止")
        self.assertEqual(len(ordered), 3)

        # End-to-end paused version, then cancel after search during vector ranking.
        self.plan = ordinary_plan(queries=["epoxy diffusion", "epoxy transport"])
        works1 = [work(i) for i in range(100)]

        def get1(src, path, opts, key):
            return {"results": works1, "meta": {"count": 100}}

        def encode_first(query, papers, cancel=None, *, model=explore_embeddings.MODEL):
            return [0.0] * len(papers), dict(model=model, device="cpu", cache_hits=0)

        with patch.object(explore_embeddings, "similarities", side_effect=encode_first):
            eid, data = self.create(
                get=get1, local_embedding=True, pause_every=100, limit=0,
            )
        self.assertEqual(data["version"], 1)
        self.assertTrue(data["has_more"])
        before = self.ctx.explorer.read(eid)
        with self.ctx.explorer.connection() as db:
            rows = db.execute(
                "SELECT key,rank,paper FROM explore_hits WHERE eid=? AND version=1 ORDER BY rank",
                (eid,),
            ).fetchall()
            info = json.loads(db.execute(
                "SELECT info FROM explore_versions WHERE eid=? AND version=1", (eid,),
            ).fetchone()[0])
        existing_rows = [dict(row) for row in rows]
        existing_keys = {row["key"] for row in existing_rows}
        old_papers = [json.loads(row["paper"]) for row in existing_rows]
        item = before["item"]
        params = params_for(item, validate_adaptive=False)
        rule = json.loads(item["keywords"])
        explore_intent.prepare(params, rule)
        cancel2 = threading.Event()

        def encode_cancel(query, papers, cancel=None, *, model=explore_embeddings.MODEL):
            cancel2.set()
            raise InterruptedError()

        new_works = [work(200 + i) for i in range(3)]

        def get2(src, path, opts, key):
            return {"results": new_works, "meta": {"count": 3}}

        with patch.object(explore_search, "_get", side_effect=get2), \
             patch.object(explore_embeddings, "similarities", side_effect=encode_cancel):
            with self.assertRaises(ValueError) as raised:
                self.ctx.explorer._continue_ordinary(
                    eid, 1, item, info, params, rule, existing_rows, existing_keys,
                    old_papers, cancel2, self.ctx.config, item["keywords"],
                )
        self.assertIn("已停止", str(raised.exception))
        after = self.ctx.explorer.read(eid)
        self.assertEqual(after["version"], 1)
        self.assertEqual([p["key"] for p in after["papers"]],
                         [p["key"] for p in before["papers"]])
        self.assertEqual(after["ordinary_ranking"], before["ordinary_ranking"])
        with self.ctx.explorer.connection() as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM explore_hits WHERE eid=? AND version=1", (eid,),
                ).fetchone()[0],
                len(existing_rows),
            )
            stored_info = json.loads(db.execute(
                "SELECT info FROM explore_versions WHERE eid=? AND version=1", (eid,),
            ).fetchone()[0])
        self.assertEqual(stored_info["ordinary_ranking"], info["ordinary_ranking"])
        self.assertEqual(stored_info["has_more"], info["has_more"])

    def test_real_origins_cross_page_dedup_and_no_fake_votes(self):
        page1 = [work(i) for i in range(99)]
        weak = work(99, doi=False)
        page1.append(weak)
        page2 = [work(99), work(100), work(101)]

        def get(src, path, opts, key):
            if src == "openalex":
                items = page1 if opts.get("page", 1) == 1 else page2
                return {"results": items, "meta": {"count": 103}}
            if src == "crossref":
                return {"message": {
                    "items": [
                        crossref_item("10.1234/test0", "Epoxy diffusion study 0"),
                        crossref_item("10.5678/cr.1", "Epoxy diffusion crossref"),
                    ],
                    "total-results": 2,
                }}
            raise AssertionError(src)

        rule = ordinary_plan()
        params = search_args(sources=["openalex", "crossref"], db_path=str(self.ctx.db_path))
        with patch.object(explore_search, "_get", side_effect=get):
            result = explore_search.search(params)
        self.assertEqual(result["requests_used"], 3)
        self.assertEqual(len(result["paths"]), 2)
        rows = {p["doi"]: p for p in result["papers"]}
        # Cross-source duplicate keeps every real origin.
        merged = rows["10.1234/test0"]["origins"]
        self.assertEqual({(o["source"], o["lane"], o["rank"], o["page"]) for o in merged},
                         {("openalex", "relevance", 1, 1), ("crossref", "relevance", 1, 1)})
        # Cross-page weak->strong identity promotion keeps both page ranks.
        promoted = rows["10.1234/test99"]["origins"]
        self.assertEqual({(o["source"], o["page"], o["rank"]) for o in promoted},
                         {("openalex", 1, 100), ("openalex", 2, 101)})
        # Cross-page duplicate with known DOI also keeps both origins.
        duplicate = rows["10.1234/test99"]["origins"]
        self.assertEqual(len([o for o in duplicate if o["page"] == 1]), 1)
        self.assertEqual(len([o for o in duplicate if o["page"] == 2]), 1)
        # Filtering and ranking are done on the full eligible pool.
        eligible = explore_intent.filter_eligible(
            {"papers": copy.deepcopy(result["papers"]), "warnings": []},
            copy.deepcopy(rule), str(self.ctx.db_path),
        )
        ranked, _ = screen.rank_candidates(eligible, rule, params)
        self.assertEqual(len(ranked), len(eligible))
        # Real origins drive RRF: recent and relevance of the same source/branch
        # share one vote; another source is a distinct vote.
        p = paper(0, origins=[
            dict(source="openalex", branch="epoxy diffusion", query="epoxy diffusion",
                 lane="relevance", rank=5, page=1),
            dict(source="openalex", branch="epoxy diffusion", query="epoxy diffusion",
                 lane="recent", rank=2, page=1),
            dict(source="crossref", branch="epoxy diffusion", query="epoxy diffusion",
                 lane="relevance", rank=4, page=1),
        ])
        signals = screen.rank_candidates([p], rule, params)[0][0]["prescreen_signals"]
        self.assertAlmostEqual(signals["rrf"], 1 / 62 + 1 / 64)
        self.assertEqual({o["rank"] for o in rows["10.1234/test99"]["origins"]}, {100, 101})

    def test_continue_reranks_merged_pool_protects_citations_and_concurrent_fields(self):
        self.plan = ordinary_plan(queries=["epoxy diffusion", "epoxy transport"])
        page1 = [work(i) for i in range(100)]
        page2 = [
            work(500, title="Epoxy diffusion transport mechanism",
                 abstract="epoxy diffusion transport diffusion mechanism epoxy diffusion"),
            work(0),  # duplicate of an old paper
            work(501, title="Epoxy diffusion study 501"),
        ]

        def get(src, path, opts, key):
            items = page1 if opts.get("page", 1) == 1 else page2
            return {"results": items, "meta": {"count": 103}}

        eid, first = self.create(get=get, pause_every=100, limit=0)
        self.assertEqual(first["version"], 1)
        self.assertTrue(first["has_more"])
        old = {p["key"]: p for p in first["papers"]}
        self.assertEqual(len(old), 100)
        old_scores = {k: p["prescreen_score"] for k, p in old.items()}
        with patch.object(explore_search, "_get", side_effect=get):
            self.ctx.explorer.post({"action": "continue", "id": eid, "version": 1})
            # Wait until continuation finishes (same version updated in place).
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                mid = self.ctx.explorer.read(eid)
                if mid["item"]["status"] != "running" and not mid["has_more"]:
                    break
                time.sleep(.02)
            second = self.ctx.explorer.read(eid)
        self.assertEqual(second["version"], 1)
        self.assertFalse(second["has_more"])
        keys = [p["key"] for p in second["papers"]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(keys), 102)
        self.assertIn("10.1234/test500", keys)
        self.assertIn("10.1234/test501", keys)
        by_key = {p["key"]: p for p in second["papers"]}
        # New high-BM25 paper is ranked above the other new paper after merging
        # and reranking the pool (not appended in retrieval order).
        self.assertLess(keys.index("10.1234/test500"), keys.index("10.1234/test501"))
        self.assertEqual(
            max(second["papers"], key=lambda p: p["prescreen_signals"]["bm25"])["key"],
            "10.1234/test500",
        )
        # Existing papers were re-ranked from the merged pool, not appended by batch.
        self.assertTrue(any(by_key[k]["prescreen_score"] != old_scores[k] for k in old))
        self.assertEqual(sorted(p["rank"] for p in second["papers"]), list(range(1, 103)))
        self.assertLess(by_key["10.1234/test500"]["rank"], 102)
        # Duplicate old paper merged its new page origin instead of duplicating rows.
        origins = by_key["10.1234/test0"]["origins"]
        self.assertEqual({o["page"] for o in origins}, {1, 2})
        meta = second["ordinary_ranking"]
        self.assertEqual(meta["eligible"], 102)
        self.assertEqual(meta["selected"], 102)
        self.assertEqual(meta["limit"], 0)
        scores = [p["prescreen_score"] for p in second["papers"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

        # Cited version: ranks stay fixed; new papers append and signals/origins refresh.
        eid2, first2 = self.create(get=get, pause_every=100, limit=0)
        with self.ctx.explorer.connection() as db:
            db.execute(
                "INSERT INTO explore_answers VALUES(?,?,?,?,?,?,?)",
                (eid2, 1, "2025-01-01T00:00:00", "q", "answer [#1]", "fixture", "[]"),
            )
        before_ranks = [(p["key"], p["rank"]) for p in first2["papers"]]
        with patch.object(explore_search, "_get", side_effect=get):
            self.ctx.explorer.post({"action": "continue", "id": eid2, "version": 1})
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                mid = self.ctx.explorer.read(eid2)
                if mid["item"]["status"] != "running" and not mid["has_more"]:
                    break
                time.sleep(.02)
            cited = self.ctx.explorer.read(eid2)
        self.assertEqual([(p["key"], p["rank"]) for p in cited["papers"]][:100], before_ranks)
        self.assertEqual(cited["papers"][0]["key"], "10.1234/test0")
        appended = cited["papers"][100:]
        self.assertEqual(len(appended), 2)
        self.assertEqual([p["rank"] for p in appended], [101, 102])
        self.assertTrue(all(p.get("new") for p in appended))
        cited_by_key = {p["key"]: p for p in cited["papers"]}
        self.assertEqual({o["page"] for o in cited_by_key["10.1234/test0"]["origins"]}, {1, 2})
        self.assertTrue(cited["ordinary_ranking"]["locked"])
        self.assertTrue(cited["ordinary_ranking"]["rank_locked"])
        self.assertEqual(cited["ordinary_ranking"]["rank_mode"], "locked_append")

        # Concurrent edit to an existing row's paper JSON must survive re-ranking.
        eid3, first3 = self.create(get=get, pause_every=100, limit=0)
        with self.ctx.explorer.connection() as db:
            rows = [dict(r) for r in db.execute(
                "SELECT key,rank,paper FROM explore_hits WHERE eid=? AND version=1 ORDER BY rank",
                (eid3,),
            )]
            info3 = json.loads(db.execute(
                "SELECT info FROM explore_versions WHERE eid=? AND version=1", (eid3,),
            ).fetchone()[0])
            db.execute(
                "UPDATE explore_hits SET paper=json_set(paper,'$.concurrent_note','keep') "
                "WHERE eid=? AND version=1 AND key='10.1234/test0'", (eid3,),
            )
        item3 = self.ctx.explorer.read(eid3)["item"]
        params3 = params_for(item3, validate_adaptive=False)
        rule3 = json.loads(item3["keywords"])
        explore_intent.prepare(params3, rule3)
        existing_keys3 = {r["key"] for r in rows}
        old_papers3 = [json.loads(r["paper"]) for r in rows]
        with patch.object(explore_search, "_get", side_effect=get):
            self.ctx.explorer._continue_ordinary(
                eid3, 1, item3, info3, params3, rule3, rows, existing_keys3,
                old_papers3, threading.Event(), self.ctx.config, item3["keywords"],
            )
        after3 = self.ctx.explorer.read(eid3)
        test0 = next(p for p in after3["papers"] if p["key"] == "10.1234/test0")
        self.assertEqual(test0.get("concurrent_note"), "keep")
        self.assertEqual({o["page"] for o in test0["origins"]}, {1, 2})

    def test_filter_rank_then_limit_year_preference_and_quality_tiebreak(self):
        works = [
            work(0, title="Epoxy diffusion study 0"),
            work(1, title="Epoxy diffusion review"),
            work(2, title="Epoxy diffusion study 2"),
            work(3, title="Epoxy synthesis study", abstract="polymer chemistry"),
            work(4, title="Epoxy diffusion study 4"),
            work(5, title="Epoxy diffusion study 5"),
        ]

        def get(src, path, opts, key):
            return {"results": works, "meta": {"count": len(works)}}

        _, full = self.create(get=get, plan=ordinary_plan(limit=0, exclude=["review"]))
        self.assertEqual(len(full["papers"]), 4)
        self.assertEqual(full["matched"], 4)
        self.assertTrue(all(p["doi"] != "10.1234/test1" for p in full["papers"]))
        self.assertTrue(all(p["doi"] != "10.1234/test3" for p in full["papers"]))
        _, limited = self.create(get=get, plan=ordinary_plan(limit=2, exclude=["review"]))
        self.assertEqual(len(limited["papers"]), 2)
        self.assertEqual(limited["matched"], 4)
        self.assertEqual(limited["ordinary_ranking"]["eligible"], 4)
        self.assertEqual(limited["ordinary_ranking"]["selected"], 2)
        self.assertEqual(limited["ordinary_ranking"]["limit"], 2)
        self.assertEqual([p["doi"] for p in limited["papers"]],
                         [p["doi"] for p in full["papers"][:2]])

        # Year preference is applied exactly once after fusion and recomputed
        # (not accumulated) when local vectors add a column.
        docs = [
            paper(0, title="Epoxy diffusion", year=2010, citations=500,
                  origins=[dict(source="openalex", branch="epoxy diffusion",
                                query="epoxy diffusion", lane="relevance", rank=1, page=1)]),
            paper(1, title="Epoxy diffusion", year=2024, citations=0,
                  origins=[dict(source="openalex", branch="epoxy diffusion",
                                query="epoxy diffusion", lane="relevance", rank=1, page=1)]),
        ]
        params = search_args(sort_preference="recent", prefer_recent=True, _age_weight=.04)
        ranked, _ = screen.rank_candidates(docs, ordinary_plan(), params)
        self.assertEqual(ranked[0]["doi"], "10.1234/test1")
        for p in ranked:
            sig = p["prescreen_signals"]
            self.assertAlmostEqual(
                p["prescreen_score"], round(sig["topic_score"] + sig["preference_bonus"], 8),
            )
        new_sig = ranked[0]["prescreen_signals"]
        self.assertAlmostEqual(new_sig["preference_bonus"],
                               round(.04 * .6 * new_sig["topic_score"], 8))
        old_sig = ranked[1]["prescreen_signals"]
        self.assertEqual(old_sig["preference_bonus"], 0.0)
        # Embedding flips the order and still applies preference bonus once.
        origin = [dict(source="openalex", branch="epoxy diffusion",
                       query="epoxy diffusion", lane="relevance", rank=1, page=1)]
        docs2 = [paper(9, title="Epoxy diffusion", year=2024, origins=origin),
                 paper(1, title="Epoxy diffusion", year=2024, origins=origin)]
        base2, _ = screen.rank_candidates(docs2, ordinary_plan(), params)
        self.assertEqual(base2[0]["doi"], "10.1234/test1")
        with patch.object(explore_embeddings, "similarities",
                          return_value=([.9, .1], dict(model="m", device="cpu", cache_hits=0))):
            enhanced, meta = screen.rank_candidates(
                docs2, ordinary_plan(), dict(params, local_embedding=True),
            )
        self.assertEqual(meta["mode"], "local")
        self.assertEqual(enhanced[0]["doi"], "10.1234/test9")
        for p in enhanced:
            sig = p["prescreen_signals"]
            self.assertAlmostEqual(
                p["prescreen_score"], round(sig["topic_score"] + sig["preference_bonus"], 8),
            )
            self.assertAlmostEqual(sig["preference_bonus"],
                                   round(.04 * .6 * sig["topic_score"], 8))
        self.assertNotEqual(enhanced[0]["basic_rank"], 1)

        # Controlled quality tie-break uses citations only for ordinary/agent quality paths.
        a = paper(0, doi="10.1234/a", title="Epoxy diffusion", citations=0,
                  origins=[dict(source="openalex", branch="epoxy diffusion",
                                query="epoxy diffusion", lane="relevance", rank=1, page=1)])
        z = paper(1, doi="10.1234/z", title="Epoxy diffusion", citations=100,
                  origins=[dict(source="openalex", branch="epoxy diffusion",
                                query="epoxy diffusion", lane="relevance", rank=1, page=1)])
        plain, _ = screen.rank_candidates([a, z], ordinary_plan(),
                                          search_args(_ordinary_quality=False))
        self.assertEqual([p["doi"] for p in plain], ["10.1234/a", "10.1234/z"])
        quality, _ = screen.rank_candidates(
            [a, z], ordinary_plan(), search_args(_ordinary_quality=True),
        )
        self.assertEqual([p["doi"] for p in quality], ["10.1234/z", "10.1234/a"])
        # Journal partition is a bounded tie-break too, not a topical override.
        a["citations"] = z["citations"] = 0
        a["screen_metrics"] = {}
        z["screen_metrics"] = {"cas_top": True, "cas_zone": 1, "jcr": "Q1", "impact_factor": 12}
        plain_j, _ = screen.rank_candidates([a, z], ordinary_plan(),
                                            search_args(_ordinary_quality=False))
        self.assertEqual([p["doi"] for p in plain_j], ["10.1234/a", "10.1234/z"])
        quality_j, _ = screen.rank_candidates([a, z], ordinary_plan(),
                                              search_args(_ordinary_quality=True))
        self.assertEqual([p["doi"] for p in quality_j], ["10.1234/z", "10.1234/a"])

        # Hard year limits stay enforced regardless of recent preference.
        year_works = [work(10, year=2019), work(11, year=2021), work(12, year=2023)]

        def year_get(src, path, opts, key):
            return {"results": year_works, "meta": {"count": 3}}

        _, years = self.create(
            get=year_get, year_from=2020, year_to=2022, sort_preference="recent",
            prefer_recent=True,
        )
        self.assertEqual([p["doi"] for p in years["papers"]], ["10.1234/test11"])
        self.assertEqual(years["intent"]["year_from"], 2020)
        self.assertEqual(years["intent"]["year_to"], 2022)

    def test_ordinary_policy_defaults_experiment_and_frozen_continuation(self):
        works = [
            work(0, year=2024),
            work(1, year=2015),
            work(2, year=2024),
            work(3, year=2024),
        ]

        def get(src, path, opts, key):
            return {"results": works, "meta": {"count": len(works)}}

        _, default = self.create(get=get, sort_preference="recent")
        meta = default["ordinary_ranking"]
        self.assertEqual(meta["mode"], "basic")
        self.assertEqual(meta["sort_preference"], "recent")
        self.assertEqual(meta["recent_score_cap"], 0.0)
        self.assertEqual(meta["recall_version"], 2)
        self.assertEqual(meta["version"], 3)
        self.assertEqual(meta["year"], datetime.now().year)
        self.assertTrue(all(p["prescreen_signals"]["preference_bonus"] == 0.0
                            for p in default["papers"]))

        self.ctx.config["exploration"] = {
            "recent_score_experiment": True,
            "early_recent_recall": False,
        }
        self.plan = ordinary_plan(limit=2)
        eid, experiment = self.create(get=get, sort_preference="recent")
        meta = experiment["ordinary_ranking"]
        self.assertEqual(meta["recent_score_cap"], .04)
        self.assertEqual(meta["recall_version"], 1)
        self.assertEqual(meta["sort_preference"], "recent")
        self.assertEqual(meta["year"], datetime.now().year)
        self.assertTrue(any(p["prescreen_signals"]["preference_bonus"] > 0
                            for p in experiment["papers"]))
        self.assertTrue(experiment["has_more"])

        # Default cap 0 keeps the same-score recent-year tie-break active.
        origin = [dict(source="openalex", branch="epoxy diffusion",
                       query="epoxy diffusion", lane="relevance", rank=1, page=1)]
        tied = [
            paper(20, title="Epoxy diffusion", year=2015, origins=origin),
            paper(21, title="Epoxy diffusion", year=2024, origins=origin),
        ]
        tied_ranked, _ = screen.rank_candidates(
            tied, ordinary_plan(), search_args(sort_preference="recent", _age_weight=0.0),
        )
        self.assertEqual([p["year"] for p in tied_ranked], [2024, 2015])
        self.assertTrue(all(p["prescreen_signals"]["preference_bonus"] == 0.0
                            for p in tied_ranked))

        # Changing server config later must not alter the frozen continuation policy.
        self.ctx.config["exploration"] = {
            "recent_score_experiment": False,
            "early_recent_recall": True,
        }
        with patch.object(explore_search, "_get",
                          side_effect=AssertionError("buffer must be released first")):
            self.ctx.explorer.post({"action": "continue", "id": eid, "version": 1})
            continued = self.wait(eid)
        self.assertEqual(len(continued["papers"]), 4)
        frozen = continued["ordinary_ranking"]
        self.assertEqual(frozen["recent_score_cap"], .04)
        self.assertEqual(frozen["recall_version"], 1)
        self.assertEqual(frozen["year"], meta["year"])
        self.assertEqual(frozen["sort_preference"], "recent")
        self.assertEqual(frozen["policy"]["mode"], "recent")
        self.assertTrue(any(p["prescreen_signals"]["preference_bonus"] > 0
                            for p in continued["papers"]))

    def test_empty_ordinary_result_does_not_report_local_fallback(self):
        def get(src, path, opts, key):
            return {"results": [], "meta": {"count": 0}}

        with patch.object(explore_embeddings, "similarities",
                          side_effect=AssertionError("must not encode empty pool")):
            _, empty = self.create(
                get=get, local_embedding=True, embedding_model=explore_embeddings.MINI,
            )
        meta = empty["ordinary_ranking"]
        self.assertEqual(empty["papers"], [])
        self.assertIs(meta["requested_local"], True)
        self.assertEqual(meta["mode"], "basic")
        self.assertEqual(meta["fallback_reason"], "")

    def test_filter_eligible_transfers_journal_metrics_to_ordinary_ranking(self):
        self.ctx.db_path.with_name("cas2025.csv").write_text(
            "name,issn,if,quartile,cas,top\n"
            "Good Journal,1111-2222,12,Q1,1,1\n",
            encoding="utf8",
        )
        rule = ordinary_plan()
        origin = [dict(source="openalex", branch="epoxy diffusion",
                       query="epoxy diffusion", lane="relevance", rank=1, page=1)]
        good = paper(0, doi="10.1234/zgood", title="Epoxy diffusion", origins=origin)
        plain = paper(1, doi="10.1234/aplain", title="Epoxy diffusion", origins=origin)
        good["journal"] = "Good Journal"
        plain["journal"] = "Plain Journal"
        filtered = explore_intent.filter_eligible(
            {"papers": [good, plain], "warnings": []}, rule, str(self.ctx.db_path),
        )
        self.assertEqual(filtered[0]["screen_metrics"]["cas_zone"], 1)
        self.assertTrue(filtered[0]["screen_metrics"]["cas_top"])
        self.assertEqual(filtered[0]["screen_metrics"]["jcr"], "Q1")
        self.assertEqual(filtered[0]["screen_metrics"]["impact_factor"], 12)
        self.assertNotIn("screen_metrics", filtered[1])
        metadata = explore_intent.metadata_filter(
            [dict(good), dict(plain)], rule, str(self.ctx.db_path),
        )
        self.assertEqual(metadata[0]["screen_metrics"], filtered[0]["screen_metrics"])
        ranked, _ = screen.rank_candidates(
            filtered, rule, search_args(_ordinary_quality=True),
        )
        self.assertEqual(ranked[0]["doi"], "10.1234/zgood")
        plain_ranked, _ = screen.rank_candidates(
            filtered, rule, search_args(_ordinary_quality=False),
        )
        self.assertEqual(plain_ranked[0]["doi"], "10.1234/aplain")

    def test_limit_buffer_releases_on_continue_without_network(self):
        works = [work(i) for i in range(4)]
        calls = []

        def get(src, path, opts, key):
            calls.append(dict(opts))
            return {"results": works, "meta": {"count": len(works)}}

        eid, first = self.create(get=get, plan=ordinary_plan(limit=2))
        self.assertEqual(len(first["papers"]), 2)
        self.assertEqual(first["matched"], 4)
        self.assertEqual(first["total"], 4)
        self.assertEqual(first["ordinary_ranking"]["eligible"], 4)
        self.assertEqual(first["ordinary_ranking"]["selected"], 2)
        self.assertEqual(first["ordinary_ranking"]["limit"], 2)
        self.assertTrue(first["has_more"])
        self.assertNotIn("_ordinary_state", first)
        self.assertNotIn("pagination", first)
        raw = json.dumps(first)
        self.assertNotIn('"pending"', raw)
        self.assertNotIn('"fingerprints"', raw)
        self.assertNotIn('"identities"', raw)
        self.assertNotIn('"streams"', raw)
        self.assertNotIn('"cursor"', raw)
        self.assertNotIn('"pagination"', raw)
        first_keys = {p["key"] for p in first["papers"]}
        calls_before = len(calls)
        with patch.object(explore_search, "_get",
                          side_effect=AssertionError("must release buffer first")):
            self.ctx.explorer.post({"action": "continue", "id": eid, "version": 1})
            second = self.wait(eid)
        self.assertEqual(len(calls), calls_before)
        self.assertEqual(second["version"], 1)
        self.assertFalse(second["has_more"])
        self.assertEqual(len(second["papers"]), 4)
        self.assertEqual(sorted(p["rank"] for p in second["papers"]), [1, 2, 3, 4])
        self.assertTrue(first_keys <= {p["key"] for p in second["papers"]})
        self.assertEqual(second["ordinary_ranking"]["eligible"], 4)
        self.assertEqual(second["ordinary_ranking"]["selected"], 4)
        self.assertEqual(second["ordinary_ranking"]["limit"], 2)
        self.assertEqual(second["matched"], 4)
        self.assertEqual(second["total"], 4)

    def test_cross_batch_filtered_candidates_counts_and_dedup(self):
        page1 = [
            work(i, title=f"Epoxy diffusion review {i}") if i < 20
            else work(i, title=f"Epoxy diffusion study {i}")
            for i in range(100)
        ]
        page2 = [
            page1[0],
            page1[20],
            work(100, title="Epoxy diffusion review new 100"),
            work(101, title="Epoxy diffusion review new 101"),
            *[work(100 + i, title=f"Epoxy diffusion study {100 + i}") for i in range(2, 6)],
        ]

        def get(src, path, opts, key):
            items = page1 if opts.get("page", 1) == 1 else page2
            return {"results": items, "meta": {"count": 106}}

        eid, first = self.create(
            get=get, plan=ordinary_plan(exclude=["review"]), pause_every=100, limit=0,
        )
        self.assertEqual(first["total"], 100)
        self.assertEqual(first["matched"], 80)
        self.assertEqual(first["ordinary_ranking"]["eligible"], 80)
        self.assertTrue(first["has_more"])
        first_keys = {p["key"] for p in first["papers"]}
        self.assertEqual(len(first_keys), 80)
        self.assertFalse(any("review" in p["title"] for p in first["papers"]))
        with patch.object(explore_search, "_get", side_effect=get):
            self.ctx.explorer.post({"action": "continue", "id": eid, "version": 1})
            second = self.wait(eid)
        self.assertFalse(second["has_more"])
        keys = [p["key"] for p in second["papers"]]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(keys), 84)
        self.assertTrue(first_keys <= set(keys))
        self.assertFalse(any("review" in p["title"] for p in second["papers"]))
        # 100 from batch 1 + 6 new unique candidates in batch 2 (duplicates excluded).
        self.assertEqual(second["total"], 106)
        self.assertEqual(second["matched"], 84)
        self.assertEqual(second["ordinary_ranking"]["eligible"], 84)
        self.assertEqual(second["ordinary_ranking"]["selected"], 84)
        by_key = {p["key"]: p for p in second["papers"]}
        self.assertEqual({o["page"] for o in by_key["10.1234/test20"]["origins"]}, {1, 2})

    def test_legacy_ordinary_record_and_mode_isolation(self):
        # Old ordinary version without ordinary_ranking/local switches.
        legacy_rule = ordinary_plan()
        with self.ctx.explorer.connection() as db:
            db.execute(
                """INSERT INTO explorations(id,name,params,version,status,keywords)
                VALUES(1,'旧普通记录',?,1,'ready',?)""",
                (json.dumps({
                    "mode": "sentence", "query": "旧普通记录", "agent": False,
                    "sources": ["openalex"], "limit": 0, "deep": True,
                    "pause_every": 500, "pause_seconds": 0,
                    "sort_preference": "relevance",
                }, ensure_ascii=False), json.dumps(legacy_rule, ensure_ascii=False)),
            )
            db.execute(
                "INSERT INTO explore_versions VALUES(1,1,'2025-01-01',1,0,?)",
                (json.dumps({
                    "pagination": {"openalex:0": {
                        "page": 2, "offset": 0, "cursor": "", "use_cursor": False,
                        "cursor_state": {}, "done": False,
                    }},
                    "has_more": True, "queries": [],
                }),),
            )
            db.execute(
                "INSERT INTO explore_hits VALUES(1,1,'10.1234/old',1,?, '{}')",
                (json.dumps(dict(
                    doi="10.1234/old", title="Epoxy diffusion old",
                    abstract="water diffusion in epoxy resin", year=2024,
                    journal="Example", sources=["openalex"], score=8, rank=1, key="10.1234/old",
                )),),
            )
        legacy = self.ctx.explorer.read(1)
        self.assertNotIn("ordinary_ranking", legacy)
        self.assertEqual(legacy["papers"][0]["key"], "10.1234/old")
        self.assertEqual(legacy["item"]["status"], "ready")
        with self.ctx.explorer.connection() as db:
            legacy_item = self.ctx.explorer.item(db, 1)
            legacy_info = json.loads(db.execute(
                "SELECT info FROM explore_versions WHERE eid=1 AND version=1"
            ).fetchone()[0])
        legacy_params = params_for(legacy_item, validate_adaptive=False)
        self.assertIs(legacy_params["local_embedding"], False)
        self.assertIs(legacy_params["openalex_semantic"], False)
        self.assertEqual(legacy_params["embedding_model"], explore_embeddings.MODEL)

        def legacy_get(src, path, opts, key):
            return {"results": [work(50), work(51)], "meta": {"count": 2}}

        with patch.object(explore_search, "_get", side_effect=legacy_get), \
             patch.object(explore_ai, "_complete",
                          side_effect=AssertionError("unexpected model")):
            self.ctx.explorer.slots.acquire()
            self.ctx.explorer.continue_run(
                legacy_item, 1, legacy_info, copy.deepcopy(self.ctx.config),
            )
        continued = self.ctx.explorer.read(1)
        self.assertEqual(continued["version"], 1)
        self.assertNotIn("ordinary_ranking", continued)
        keys = {p["key"] for p in continued["papers"]}
        self.assertIn("10.1234/old", keys)
        self.assertIn("10.1234/test50", keys)
        self.assertEqual(continued["item"]["status"], "ready")

        # Mode isolation: impact/semantic lanes remain agent-only.
        ordinary_streams = explore_recall._streams(dict(
            keywords="epoxy diffusion", extra_queries=[], query="环氧扩散",
            _impact=True, openalex_semantic=True, agent=False,
        ), ["openalex"], None)
        self.assertEqual([s["lane"] for s in ordinary_streams], ["relevance"])
        agent_streams = explore_recall._streams(dict(
            keywords="epoxy diffusion", extra_queries=[], query="环氧扩散",
            _impact=True, openalex_semantic=True, agent=True,
        ), ["openalex"], None)
        lanes = [s["lane"] for s in agent_streams]
        self.assertIn("semantic", lanes)
        self.assertIn("impact", lanes)
        # Ordinary search with forbidden flags still never issues semantic/impact requests.
        calls = []

        def record_get(src, path, opts, key):
            calls.append(dict(opts))
            return {"results": [work(0)], "meta": {"count": 1}}

        with patch.object(explore_search, "_get", side_effect=record_get):
            explore_search.search(search_args(
                _impact=True, openalex_semantic=True, local_embedding=True,
            ))
        self.assertTrue(all("search.semantic" not in c for c in calls))
        self.assertTrue(all(c.get("sort") != "cited_by_count:desc" for c in calls))


if __name__ == "__main__":
    unittest.main()
