"""Integration contracts for exploration reliability. No network or model calls."""
import copy
import unittest
from unittest.mock import patch

from core import explore_agent as agent, explore_prescreen as screen, explore_recall as recall
from core import explore_search as search, explore_intent as intent, paper_identity as identity

SPECIAL = "10.1002/(sici)1099-0488(20000301)38:5<792::aid-polb16>3.0.co;2-h"


def query(**changes):
    return dict(dict(query="reading evidence", mode="keyword", keywords="reading",
                     agent=True, _prescreen=True, sources=["openalex"], max_requests=8,
                     extra_queries=["comprehension", "experiment", "delayed"], prefer_recent=True), **changes)


def check(label, status="met"):
    return dict(kind="must", label=label, status=status, evidence="observed" if status=="met" else "")


class Contracts(unittest.TestCase):
    def test_same_title_publication_conflict(self):
        a = dict(title="Remote work", year=2024, journal="A", abstract="first", doi="")
        b = dict(title="Remote work", year=2026, journal="B", abstract="second", doi="10.1234/b")
        for papers in ([a, b], [b, a]):
            self.assertEqual(len(list(identity.combine(papers))), 2)
            self.assertFalse(screen.title_aliases(papers))
        self.assertNotEqual(screen.candidate_key(a), screen.candidate_key(dict(b, doi="")))

    def test_explicit_versions_stay_separate_and_visible_in_snapshot(self):
        from test_explore_identity import crossref_item
        from core.explore_identity import excluded
        title = "A paper with a preprint and a conference version"
        first = crossref_item("10.1234/pre", title, relation={
            "is-preprint-of": [{"id-type": "doi", "id": "10.1234/J"},
                               {"id-type": "doi", "id": "10.1234/j"},
                               {"id": "https://example.invalid/other"}],
            "references": [{"id": "10.1234/other"}]})
        first.update(type="posted-content", abstract="Preprint evidence")
        pre = search._paper("crossref", first)
        journal = search._paper("crossref", crossref_item("10.1234/j", title))
        meeting = dict(journal, type="proceedings-article", doi="10.1234/conf")
        extra = dict(pre, publication_relations=[], sources=["openalex"])
        for rows in ([extra, pre, meeting, journal], [journal, meeting, pre, extra]):
            merged = list(identity.combine(rows))
            self.assertEqual(len(merged), 3)
            ranked, meta = screen.rank_candidates(merged, {}, query())
            snapshot = screen.Snapshot()
            snapshot.record({}, ranked, [], 1, meta)
            stored = snapshot.rows
            self.assertEqual(stored["10.1234/pre"]["publication_relations"],
                             [dict(doi="10.1234/j", kind="is-preprint-of", label="正式版", source="Crossref")])
            self.assertFalse(stored["10.1234/j"]["abstract"])
            self.assertIn("同题", stored["10.1234/conf"]["identity_note"])
        self.assertTrue(excluded(dict(journal, type="editorial")))
        child = search._paper("crossref", crossref_item("10.1234/child", title, relation={
            "is-supplement-to": [{"id-type": "doi", "id": "10.1234/J"}]}))
        self.assertTrue(excluded(child))
        self.assertEqual(child["_parent_doi"], journal["doi"])
        records = [crossref_item("10.1234/J", title),
                   crossref_item("10.1234/child", title, relation={
                       "is-supplement-to": [{"id-type": "doi", "id": "10.1234/J"}]})]
        with patch.object(search, "_get", return_value={"message":{"items":records}}):
            result = search.search(query(sources=["crossref"], extra_queries=[], prefer_recent=False))
        self.assertEqual(len(result["pool"]), 1)
        self.assertEqual(result["pool"][0]["publication_relations"][0]["doi"], "10.1234/child")

    def test_weak_dates_and_conflicting_source_identifiers(self):
        early = dict(title="Paper", journal="J", year=2025, openalex_id="W20")
        final = dict(early, year=2026, doi="10.1234/final")
        self.assertTrue(identity.compatible(early, final))
        a = dict(early, year=None, openalex_id="")
        self.assertFalse(identity.compatible(a, dict(a, doi="10.1234/x")))
        rows = list(identity.combine([final, dict(final, doi="10.1234/other")]))
        self.assertEqual(len(rows), 2)
        for p in rows:
            self.assertTrue(p["source_id_conflict"])
            self.assertFalse(identity.citation_source_id(p))
            self.assertEqual(identity.citation_key(p), p["doi"])

    def test_sici_seed_survives_both_directions(self):
        par = query(internal_seed=dict(doi=SPECIAL, direction="cites"))
        self.assertEqual(len(recall._streams(par, ["openalex"], None)), 2)
        with patch.object(search, "_get", return_value={}) as api:
            result = search.search(par)
        self.assertIn("%3C", api.call_args.args[1])
        self.assertTrue(result["warnings"])

    def test_must_jointly_supported(self):
        a = dict(agent_tier="uncertain", agent_checks=[check("test"), check("lyrics","unknown")])
        b = dict(agent_tier="irrelevant", agent_checks=[check("lyrics")])
        criteria = [check("test"), check("lyrics")]
        self.assertTrue(agent._coverage_gaps([a,b], criteria))
        valid = dict(agent_tier="high", agent_verified=True, agent_checks=criteria)
        self.assertFalse(agent._coverage_gaps([valid], criteria))

    def test_recent_gets_early_turn(self):
        streams = recall._streams(query(), ["openalex","crossref","scopus"], 2022)
        self.assertEqual([s["lane"] for s in streams[:2]], ["recent", "relevance"])
        self.assertEqual(streams[0]["query"], streams[1]["query"])

    def test_invalid_seed_falls_back_and_isolated_paths(self):
        p = query(internal_seed=dict(doi="bad", direction="cites"), _other_seeds=[SPECIAL],
                  _seed_ids={SPECIAL:"W2088686106"})
        with patch.object(search, "_get", side_effect=[{"results":[]},ValueError("HTTP 429")]) as api:
            result = search.search(p)
        self.assertEqual(api.call_args_list[0].args[2]["filter"], "cites:W2088686106")
        self.assertEqual(result["paths"][1]["failure"], "HTTP 429")
        self.assertEqual(result["paths"][0]["pages"], 1)
        for bad in ("https://invalid/a", "10.1234/hello?token", "10.1234/%0Axx", "10.1234/x#y"):
            self.assertFalse(identity.citation_doi(bad))

    def test_legacy_seed_retry_only_one_path(self):
        from test_explore_prescreen import plan, work
        hit = dict(key="k", title="Test", doi=SPECIAL, openalex_id="W123",
                   agent_tier="high", agent_verified=True)
        info = dict(agent=dict(stop="search_failed", rounds=[{"next":dict(seed_title="Test",direction="cites")},{}]),
                    prescreen={"eligible":1})
        self.assertEqual(agent.retry_action(info,[hit,dict(hit,key="j")])["kind"], "choose")
        retry = agent.retry_action(info,[hit])
        previous = screen.Snapshot().finish()
        old = copy.deepcopy(previous)
        with patch.object(search,"_get",return_value={"results":[work(7)]}) as api, \
             patch("utils.explore_ranks.ranks",return_value={}), \
             patch("utils.explore_ranks.scu_ranks",return_value={}):
            result = agent.continue_prescreen(query(db_path=""),plan(),previous,retry=retry)
        self.assertEqual(previous,old)
        self.assertEqual(api.call_count,1)
        self.assertEqual((result["selected"],result["eligible"]), (0,1))
        self.assertTrue(result["citation_recovered"])
        self.assertTrue(result["paths"][0]["branch"]=="cites")


    def test_exclusions_alternatives_and_missing_evidence(self):
        criteria = [dict(check("lab"),any_of="design"),dict(check("field"),any_of="design")]
        doc = dict(agent_verified=True,agent_tier="high",agent_checks=[check("lab")])
        self.assertEqual(agent._coverage([doc],criteria)["joint"],1)
        self.assertEqual(agent._coverage([dict(doc,agent_error="timeout")],criteria)["status"], "无法评估")
        self.assertTrue(agent._coverage_gaps([dict(doc,agent_tier="irrelevant")],criteria))
        self.assertEqual(agent._coverage([doc],[])["status"], "不适用")
        mixed = [doc,dict(doc,agent_tier="uncertain",agent_error="failed"),
                 dict(doc,agent_tier="uncertain",agent_conflict="conflict")]
        counts = agent._outcomes(mixed)
        self.assertEqual((counts["failed"], counts["uncertain"], counts["conflicts"]),(1,0,1))


    def test_year_policy_and_compatibility(self):
        from core.explorer import params_for
        base = dict(mode="keyword",query="transport")
        self.assertEqual(params_for(base)["sort_preference"],"relevance")
        self.assertEqual(params_for(dict(base,prefer_recent=True))["sort_preference"],"recent")
        with self.assertRaises(ValueError):
            params_for(dict(base,sort_preference="latest",prefer_recent=False))
        for mode in ("latest","recent","relevance","classic"):
            p = params_for(dict(base,sort_preference=mode))
            self.assertEqual(p["prefer_recent"],mode in ("latest","recent"))
        for yr in [0,2027,None]:
            self.assertEqual(screen.preference_bonus(dict(year=yr),query(reference_year=2026),1),0)
        self.assertEqual(screen.preference_bonus(dict(year=2025),query(reference_year=2026),1),0)
        self.assertEqual(screen.preference_bonus(dict(year=2025),query(reference_year=2026,_age_weight=.04),1),.04)
        with patch.object(search,"_get",return_value={"results":[]}) as api:
            p = query(sort_preference="latest",reference_year=2026,year_from=2010,year_to=2015)
            res=search.search(p)
            self.assertFalse(any(x["lane"]=="recent" for x in res["paths"]))
            res=search.search(query(reference_year=2026,sort_preference="latest"))
            self.assertEqual(res["paths"][0]["year_from"],2025)
            self.assertIn(2022,[r["year_from"] for r in res["paths"]])

    def test_evidence_and_bounded_time_preference(self):
        docs = [dict(title="Reading comprehension experiment",year=y,doi=f"10.1234/{y}",type="article")
                for y in (1988,2026)]
        docs.extend([dict(title="Reading unrelated",year=2026,doi="10.1234/3"),
                     dict(docs[1],doi="10.1234/r",type="study-registration")])
        rule = dict(queries=["reading comprehension experiment"],
                    concepts=[dict(terms=["reading"]),dict(terms=["comprehension"])])
        ranked,_=screen.rank_candidates(docs,rule,query(query="实际测量",reference_year=2026,_age_weight=.04))
        self.assertEqual([d["year"] for d in ranked[:2]], [2026,1988])
        self.assertEqual(ranked[0]["type"],"article")
        self.assertTrue(ranked[0]["prescreen_signals"]["preference_bonus"])
        self.assertEqual(ranked[-1]["prescreen_signals"]["preference_bonus"],0)

    def test_precise_anchor_and_duplicate_term_vote(self):
        from test_explore_prescreen import plan
        rule=plan()
        rule["queries"]=["retrieval practice retention","retrieval practice delay","delayed recall"]
        rule["concepts"]=[dict(terms=["retrieval","retrieval practice"]),dict(terms=["retention"])]
        p=query(year_from=0,year_to=0,limit=0,type="")
        intent.prepare(p,rule)
        self.assertEqual(p["keywords"],rule["queries"][0])
        self.assertTrue(set(rule["queries"])<=set([p["keywords"],*p["extra_queries"]]))
        groups=screen._groups(dict(concepts=[dict(terms=["survey","survey data"]),
                                             dict(terms=["survey","field study"])]))
        self.assertEqual(screen._context(dict(title="A survey"),groups)[1],["survey"])

    def test_boundary_abstract_single_batch_and_original_snapshot(self):
        from test_explore_prescreen import plan, paper, args, fake_judge
        docs=[paper(i,abstract="") for i in range(50)]
        def enrich(items,*a,**kw):
            items[-1]["abstract"]="molecular mechanism water epoxy resin diffusion"
        with patch.object(search,"search",return_value={"pool":docs}), \
             patch.object(agent,"_enrich_abstracts",side_effect=enrich) as lookup, \
             patch.object(agent,"_judge_round",side_effect=fake_judge), \
             patch.object(agent,"_decide",return_value={"action":"finish"}):
            r=agent.run(args(),plan(),{"exploration":{"boundary_abstract_experiment":True}},
                        db_path="fixture.db",planned=True)
        self.assertTrue(r["prescreen"]["policy"]["boundary_enabled"])
        self.assertEqual(r["prescreen"]["policy"]["recent_score_cap"],0)
        self.assertEqual(lookup.call_count,1)
        self.assertLessEqual(len(lookup.call_args.args[0]),47)
        self.assertEqual(r["prescreen"]["rounds"][0]["abstracts_added"],1)
        changed=next(p for p in r["prescreen"]["candidates"] if p.get("rank_before_lookup"))
        self.assertFalse(changed["abstract"])
        self.assertTrue(changed["enriched_abstract"])


    def test_retrieval_and_ranking_experiments_can_roll_back_independently(self):
        from test_explore_prescreen import plan, paper, args, fake_judge
        for config, early, weight in [({}, True, 0), ({"early_recent_recall": False,
                                                       "recent_score_experiment": True}, False, .04)]:
            docs = [paper(i, abstract="") for i in range(50)]
            params = args(prefer_recent=True, sort_preference="recent", reference_year=2026,
                          _age_weight=.15, _early_recent=not early)
            with patch.object(search, "search", return_value={"pool":docs}) as fetch, \
                 patch.object(agent, "_enrich_abstracts") as lookup, \
                 patch.object(agent, "_judge_round", side_effect=fake_judge), \
                 patch.object(agent, "_decide", return_value={"action":"finish"}):
                r = agent.run(params, plan(), {"exploration":config}, db_path="fixture.db", planned=True)
            policy = r["prescreen"]["policy"]
            self.assertEqual(policy["recent_score_cap"], weight)
            self.assertFalse(policy["boundary_enabled"])
            self.assertEqual(len(lookup.call_args.args[0]), 42)
            self.assertEqual(recall._streams(fetch.call_args.args[0], ["openalex"], 2022)[0]["lane"],
                             "recent" if early else "relevance")
            self.assertEqual(bool(r["papers"][0]["final_preference_bonus"]), bool(weight))

    def test_independent_domain_pairs_and_old_classic(self):
        # Synthetic held-out pairs. The direct work must beat an off-target newer
        # record even with both sharing a method, year mode, and retrieval rank.
        fields = [
            ("handwriting", "digitization", "posters"),
            ("wind turbine", "fault detection", "software"),
            ("peatland", "carbon uptake", "ocean"),
            ("limestone", "weathering", "plastic"),
            ("rail noise", "sleep disruption", "nutrition"),
            ("dialect", "phonetic variation", "typography"),
        ]
        for target, method, other in fields:
            rule = dict(queries=[target+" "+method], concepts=[dict(terms=[target]),dict(terms=[method])])
            docs = [dict(title="Measuring "+method+" in "+name,doi="10.1234/"+str(i),year=yr)
                    for i,(name,yr) in enumerate([(target,1982),(target,2025),(other,2026)])]
            for mode in ("latest","recent","classic","relevance"):
                p=dict(query=rule["queries"][0],sort_preference=mode,reference_year=2026)
                ranked,_=screen.rank_candidates(docs,rule,p)
                self.assertEqual(ranked[-1]["doi"],docs[-1]["doi"])
                if mode in ("latest","recent"):
                    self.assertEqual(ranked[0]["year"],2025)

    def test_live_and_historical_counters_do_not_overlap(self):
        import sqlite3
        import json
        from core import explore_candidates as snaps
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(snaps.SCHEMA)
        outcomes=["高相关","待核实","判读失败","不相关"]
        for i,name in enumerate(outcomes):
            p=dict(outcome=name,selected_round=1,year=[2025,2022,None,1990][i])
            db.execute("INSERT INTO explore_candidates VALUES(1,1,?,1,?,1,?)",(str(i),i,json.dumps(p)))
        info=dict(prescreen=dict(eligible=4),agent=dict(rounds=[dict(round=1,candidates=4,uncertain=2)]))
        snaps.display_stats(db,1,1,info,[],2026)
        self.assertEqual(info["agent"]["rounds"][0]["uncertain"],1)
        self.assertEqual(info["prescreen"]["year_stats"]["eligible"],dict(recent=2,total=4,unknown=1,future=0))

    def test_all_citation_sources_fail_no_next_decision(self):
        from test_explore_prescreen import plan, paper, args, fake_judge
        failure=dict(source="openalex", lane="citation",stop_reason="失败或限流",
                     attempts=1, failure="HTTP 503", has_more=True, pages=0)
        first={"pool":[paper(1)]}
        second={"pool":[],"paths":[failure],"pagination":{"streams":[dict(failure,seen=[])]}}
        followup=dict(action="cites",direction="cites",doi=paper(1)["doi"],seed_title=paper(1)["title"])
        with patch.object(search,"search",side_effect=[first,second]), \
             patch.object(agent,"_judge_round",side_effect=fake_judge), \
             patch.object(agent,"_decide",return_value=followup) as decide:
            r=agent.run(args(),plan(),{},db_path="fixture.db")
        self.assertEqual(decide.call_count,1)
        self.assertEqual(r["agent"]["stop"],"search_failed")
        self.assertEqual(agent.retry_action(r,[])["kind"],"paths")
        self.assertEqual(r["prescreen"]["eligible"],1)

    def test_same_title_conflict_in_saved_index(self):
        row=dict(title="Study",journal="Journal A",year=2024,doi="",url="")
        idx=identity.ArticleIndex([row])
        self.assertIsNone(idx.match(dict(row,doi="10.1000/b",journal="Journal B",year=2026))[0])
        self.assertIs(idx.match(dict(row,doi="10.1000/b"))[0],row)
        self.assertEqual(len(list(identity.combine([row,dict(row,year=2026)]))),2)


    def test_known_openalex_id_without_doi(self):
        from test_explore_prescreen import work
        p = query(internal_seed=dict(doi="W1001",direction="cites"))
        with patch.object(search,"_get",side_effect=[{"results":[work(2)]},work(1)]) as api:
            r=search.search(p)
        self.assertEqual(len(r["pool"]),1)
        self.assertEqual(api.call_args_list[1].args[1],"/W1001")
        self.assertEqual(identity.source_id("https://example.org/W123"),"")

    def test_failed_only_retry_retains_other_paths(self):
        from test_explore_prescreen import plan, work
        p=query(internal_seed=dict(doi=SPECIAL,direction="cites"),_seed_ids={SPECIAL:"W1001"})
        with patch.object(search,"_get",side_effect=[ValueError("HTTP 429"),dict(work(1),doi=SPECIAL)]):
            r=search.search(p)
        snap=screen.Snapshot()
        snap.record(r,[],[],1,{"mode":"basic"})
        prev=snap.finish()
        self.assertEqual(len(prev["paths"]),2)
        with patch.object(search,"_get",return_value={"results":[work(9)]}) as api, \
             patch("utils.explore_ranks.ranks",return_value={}), \
             patch("utils.explore_ranks.scu_ranks",return_value={}):
            new=agent.continue_prescreen(query(db_path=""),plan(),prev,retry={"kind":"paths"})
        self.assertEqual(api.call_count,1)
        self.assertEqual(len(new["paths"]),2)
        self.assertEqual(new["eligible"],1)
        self.assertFalse(any(p.get("failure") for p in new["paths"]))
        self.assertTrue(prev["paths"][0].get("failure"))
