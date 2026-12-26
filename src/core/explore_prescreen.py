"""Deterministic, model-optional ranking of the eligible topic pool."""
from __future__ import annotations

from copy import deepcopy
import math
import re
from collections import Counter
from core.db import _compute_title_hash
from core.paper_identity import doi_key
from core.explore_search import _tokens


def candidate_key(paper):
    return doi_key(paper.get("doi")) or "title:" + _compute_title_hash(paper["title"])


def title_aliases(papers):
    """Only a title with one known DOI can alias a title-only key."""
    aliases = {}
    for paper in papers:
        doi = doi_key(paper.get("doi"))
        if doi and paper.get("title"):
            key = "title:" + _compute_title_hash(paper["title"])
            if aliases.setdefault(key, doi) != doi:
                aliases[key] = None
    return {k: v for k, v in aliases.items() if v}


def _bm25(fields, queries):
    """Score each branch independently against a single field."""
    n = len(fields)
    counts = [Counter(tokens) for tokens in fields]
    df = Counter(t for row in counts for t in row.keys())
    average = sum(map(len, fields)) / max(n, 1) or 1
    idf = {t: math.log((n + 1) / (v + .5)) for t, v in df.items()}
    for row, tokens in zip(counts, fields):
        norm = 1.5 * (.25 + .75 * len(tokens) / average)
        yield [sum(idf[t] * row[t] * 2.5 / (row[t] + norm) for t in query if row[t])
               for query in queries]


def _groups(rule):
    seen = set()
    for group in [*rule.get("concepts", []), *rule.get("criteria", [])]:
        if group.get("kind") == "exclude":
            continue
        words = {tuple(_tokens(term)): term for term in group.get("terms", []) if term}
        words.pop((), None)
        identity = frozenset(words)
        if words and identity not in seen:
            seen.add(identity)
            yield (1.0 if group.get("kind") != "prefer" else .8), words


def _context(paper, groups):
    # Synonyms within one criterion share one vote. Near matches must be in
    # the same sentence, but do not require a literal phrase or a fixed order.
    sentences = []
    for field in ("title", "abstract"):
        for part in re.split(r"[.!?。！？;\n]+", paper.get(field) or ""):
            tokens = _tokens(part)
            if tokens:
                sentences.append((tokens, set(tokens), " ".join(tokens), field == "title"))
    matched, score = [], 0.0
    for weight, words in groups:
        best = (0, "")
        for phrase, term in words.items():
            for tokens, bag, line, title in sentences:
                if not all(t in bag for t in phrase):
                    continue
                if " " + " ".join(phrase) + " " in " " + line + " ":
                    hit = 1
                elif any(set(phrase).issubset(tokens[i:i + 9])
                         for i, t in enumerate(tokens) if t in phrase):
                    hit = .85
                else:
                    continue
                best = max(best, (hit * (1.2 if title else 1), term))
        if best[0]:
            score += best[0] * weight
            matched.append(best[1])
    return score, matched


def _query_family(query, groups):
    """Collapse synonym and word-order rewrites, keeping distinct topic modifiers."""
    tokens = set(_tokens(query))
    concepts, covered = set(), set()
    for i, (_, terms) in enumerate(groups):
        for phrase in terms:
            if tokens.issuperset(phrase):
                concepts.add(i)
                covered.update(phrase)
    return frozenset(concepts), frozenset(tokens - covered)


def _origin_score(paper, families):
    # Query rewrites in the same source and family must not multiply votes.
    best = {}
    for item in paper.get("origins", []):
        lane = item["lane"]
        branch = item["branch"]
        family = (item["source"], lane, families.get(branch, branch))
        rank = max(1, item["rank"])
        best[family] = min(rank, best.get(family, rank))
    return math.fsum(1 / (60 + rank) for rank in best.values())


def _votes(scores):
    ranks = {value: i for i, value in reversed(list(enumerate(sorted(
        (s for s in scores if s > 0), reverse=True), 1)))}
    return [1 / (60 + ranks[s]) if s > 0 else 0.0 for s in scores]


def rank_candidates(papers, rule, params, *, cancel=None):
    rows = [dict(p) for p in papers]
    branches = [params.get("keywords"), *params.get("extra_queries", []),
                *rule.get("queries", [])]
    labels = {tuple(sorted(set(_tokens(q)))): q for q in sorted(set(filter(None, branches)))}
    if not labels:
        query = params.get("query", "")
        labels[tuple(_tokens(query))] = query
    queries = sorted(labels)
    groups = list(_groups(rule))
    families = {q: _query_family(q, groups) for q in {
        o["branch"] for p in rows for o in p.get("origins", []) if o["lane"] in ("relevance", "recent")
    }}
    titles = _bm25([_tokens(p.get("title")) for p in rows], queries)
    abstracts = _bm25([_tokens(p.get("abstract")) for p in rows], queries)
    for paper, title, abstract in zip(rows, titles, abstracts):
        concept, terms = _context(paper, groups)
        scores = [2 * a + b for a, b in zip(title, abstract)]
        paper["prescreen_signals"] = dict(
            rrf=_origin_score(paper, families), bm25=max(scores, default=0),
            concept=round(concept, 6), matched_terms=terms, embedding=None,
            best_query=labels[queries[scores.index(max(scores))]] if any(scores) else "",
        )
    enabled = bool(params.get("local_embedding"))
    meta = dict(mode="basic", requested_local=enabled, fallback_reason="",
                model="", device="", cache_hits=0)
    columns = [_votes([p["prescreen_signals"][k] for p in rows])
               for k in ("rrf", "bm25", "concept")]

    def order():
        for i, p in enumerate(rows):
            p["prescreen_score"] = round(math.fsum(v[i] for v in columns) * 61 / len(columns), 8)
        def tie(p):
            recent = int(p.get("year") or 0) if params.get("prefer_recent") else 0
            # Legacy records without path metadata retain their retrieval tie-break.
            prior = 0 if p.get("origins") else float(p.get("score") or 0)
            citations = int(p.get("citations") or 0) if params.get("_impact") else 0
            return (-p["prescreen_score"], -recent, -citations, -prior, candidate_key(p))
        return sorted(rows, key=tie)

    ranked = order()
    for i, p in enumerate(ranked, 1):
        p["basic_rank"] = i
    if enabled and rows and not (cancel and cancel.is_set()):
        from core import explore_embeddings
        try:
            model = params.get("embedding_model", explore_embeddings.MODEL)
            query = params["query"]
            if model == explore_embeddings.MINI:
                # Use the English plan for the English-language MiniLM encoder.
                query = " ".join(dict.fromkeys(q for q in branches if q)) or query
            sims, details = explore_embeddings.similarities(query, rows, cancel, model=model)
            if len(sims) != len(rows) or not all(math.isfinite(x) for x in sims):
                raise ValueError("invalid batch")
        except Exception as exc:
            meta["fallback_reason"] = explore_embeddings.reason(exc)
        else:
            meta.update(details, mode="local")
            columns.append(_votes(sims))
            for p, value in zip(rows, sims):
                p["prescreen_signals"]["embedding"] = round(value, 6)
            ranked = order()
    return ranked, meta


def select_queue(ranked, limit):
    """Reserve one close alternative only if one query fills the whole queue."""
    queue = ranked[:limit]
    if len(queue) < 3 or len(ranked) <= limit:
        return queue
    branches = {p["prescreen_signals"]["best_query"] for p in queue}
    if len(branches) != 1 or "" in branches:
        return queue
    last = queue[-1]
    for alternative in ranked[limit:]:
        if alternative["prescreen_score"] < .9 * last["prescreen_score"]:
            break
        signals = alternative["prescreen_signals"]
        if (signals["best_query"] and signals["best_query"] not in branches
                and signals["concept"] >= last["prescreen_signals"]["concept"]
                and signals["concept"] > 0):
            alternative["selection_reason"] = "前列被单一检索式占满，补入概念匹配不低于末位的另一分支"
            last["selection_reason"] = "为得分接近的另一检索分支保留一个位置"
            queue[-1] = alternative
            break
    return queue


def representative_seeds(verified, primary):
    """Round-robin at most one verified paper per additional topic."""
    branches, seeds = set(), []
    for paper in sorted(verified, key=lambda p: p.get("doi") != primary):
        doi = str(paper.get("doi") or "").lower()
        branch = paper.get("prescreen_signals", {}).get("best_query", "")
        if doi and doi != primary and branch not in branches:
            seeds.append(doi)
        branches.add(branch)
    return seeds[:2]


def _snapshot_row(p):
    fields = ("doi", "title", "abstract", "abstract_source", "year", "journal", "sources",
              "type", "citations", "citation_source", "screen_metrics", "score",
              "prescreen_score", "prescreen_signals", "basic_rank")
    return {k: p[k] for k in fields if k in p}


class Snapshot:
    """One copy per identity, with the original inputs and each round's decision."""

    def __init__(self, previous=None):
        previous = previous or {}
        self.rows = {p["candidate_key"]: deepcopy(p) for p in previous.get("candidates", [])}
        self.aliases = {}
        self.promoted = {}
        self.rounds = list(previous.get("rounds", []))
        self.streams = []
        self.paths = []
        self.fetched = set()
        self.requests = previous.get("requests", 0)

    def reconcile(self, papers):
        self.aliases = title_aliases([*self.rows.values(), *papers])
        for weak, strong in self.aliases.items():
            if weak in self.rows and strong not in self.rows:
                self.promoted[weak] = strong
                row = self.rows.pop(weak)
                row.update(doi=strong, candidate_key=strong)
                self.rows[strong] = row
        for p in papers:
            key = candidate_key(p)
            if key in self.aliases:
                p["doi"] = self.aliases[key]

    def record(self, result, ranked, selected, number, meta, *, continuation=False):
        self.reconcile(ranked)
        keys = {candidate_key(p) for p in selected}
        self.requests += result.get("requests_used", 0)
        for stream in result.get("pagination", {}).get("streams", []):
            stream.setdefault("round", number)
            self.fetched.update(stream["seen"])
            self.streams.append(stream)
        for path in result.get("paths", []):
            self.paths.append({"round": number, **path})
        for p in result.get("pool", []) or []:
            if isinstance(p, dict) and p.get("title"):
                self.fetched.add(candidate_key(p))
        self.rounds.append(dict(meta, round=number, continuation=continuation))
        for rank, p in enumerate(ranked, 1):
            key = candidate_key(p)
            row = self.rows.get(key)
            if row is None:
                row = dict(_snapshot_row(p), candidate_key=key, round=number, selected=False,
                           prescreen_rank=rank, history=[], origins=[])
                self.rows[key] = row
            if continuation:
                row.update(_snapshot_row(p), prescreen_rank=rank)
            origins = p.get("origins") or []
            for origin in origins:
                if origin not in row["origins"]:
                    row["origins"].append(origin)
            row["sources"] = sorted(set(row.get("sources") or []) | set(p.get("sources") or []))
            entry = dict(round=number, rank=rank, selected=key in keys,
                         score=p["prescreen_score"], signals=p["prescreen_signals"])
            if p.get("abstract") != row.get("abstract"):
                entry["abstract"] = p.get("abstract")
                entry["abstract_source"] = p.get("abstract_source")
            if p.get("selection_reason"):
                entry["selection_reason"] = p["selection_reason"]
            row["history"].append(entry)
            if key in keys:
                row["selected"] = True
                row["selected_round"] = number

    def annotate(self, queued, retained):
        kept = {candidate_key(p) for p in retained}
        for paper in queued:
            key = candidate_key(paper)
            row = self.rows[self.promoted.get(key, self.aliases.get(key, key))]
            row["retained"] = key in kept
            if paper.get("abstract") and paper["abstract"] != row.get("abstract"):
                row["enriched_abstract"] = paper["abstract"]
                row["enriched_source"] = paper.get("abstract_source") or ""
            if paper.get("agent_unjudged") or not paper.get("agent_tier"):
                outcome = "队列内未判读"
            elif paper.get("agent_error"):
                outcome = "判读失败"
            elif paper.get("agent_conflict"):
                outcome = "判据冲突"
            else:
                outcome = {"irrelevant": "不相关", "uncertain": "待核实",
                           "high": "高相关", "medium": "部分相关"}.get(paper["agent_tier"], "已判读")
            row["outcome"] = outcome

    def finish(self):
        selected = sum(p["selected"] for p in self.rows.values())
        self.fetched = {self.aliases.get(k, k) for k in self.fetched}
        for stream, path in zip(self.streams, self.paths):
            stream["seen"] = sorted({self.aliases.get(k, k) for k in stream["seen"]})
            path["unique_count"] = stream["unique_count"] = len(stream["seen"])
        return dict(candidates=list(self.rows.values()), paths=self.paths, rounds=self.rounds,
                    fetched_unique=len(self.fetched | self.rows.keys()), eligible=len(self.rows),
                    selected=selected, outside_queue=len(self.rows) - selected,
                    requests=self.requests, has_more=any(p["has_more"] for p in self.paths),
                    resume={"streams": self.streams})
