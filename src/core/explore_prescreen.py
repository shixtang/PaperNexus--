"""Deterministic, model-optional ranking of the eligible topic pool."""
from __future__ import annotations

from copy import deepcopy
import math
import re
import time
from collections import Counter
from core.paper_identity import citation_key, doi_key, groups, weak_key
from core.explore_search import _tokens


def candidate_key(paper):
    return doi_key(paper.get("doi")) or weak_key(paper)


def title_aliases(papers):
    aliases = {}
    for group in groups(papers):
        doi = next((doi_key(p["doi"]) for p in group if p.get("doi")), None)
        if doi:
            for p in group:
                if not p.get("doi"):
                    aliases[weak_key(p)] = doi
    return aliases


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
    matched, score, voted = [], 0.0, set()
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
        term_key = tuple(_tokens(best[1]))
        if best[0] and term_key not in voted:
            voted.add(term_key)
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
        family = (item["source"], "relevance" if lane == "recent" else lane, families.get(branch, branch))
        rank = max(1, item["rank"])
        best[family] = min(rank, best.get(family, rank))
    return math.fsum(1 / (60 + rank) for rank in best.values())


def _votes(scores):
    ranks = {value: i for i, value in reversed(list(enumerate(sorted(
        (s for s in scores if s > 0), reverse=True), 1)))}
    return [1 / (60 + ranks[s]) if s > 0 else 0.0 for s in scores]


def _journal_quality(paper):
    """Bounded journal-metric tie-break; never overrides the topical score."""
    metrics = paper.get("screen_metrics")
    metrics = metrics if isinstance(metrics, dict) else {}

    def field(name):
        value = paper.get(name)
        return metrics.get(name) if value is None else value

    score = 0.0
    if field("cas_top"):
        score += 1.5
    try:
        zone = int(field("cas_zone") or 0)
    except (TypeError, ValueError):
        zone = 0
    if 1 <= zone <= 4:
        score += (5 - zone) * .5
    jcr = str(field("jcr") or "").upper()
    if jcr in ("Q1", "Q2", "Q3", "Q4"):
        score += (5 - int(jcr[1])) * .4
    try:
        impact = max(0.0, float(field("impact_factor") or 0))
    except (TypeError, ValueError):
        impact = 0.0
    score += min(.5, math.log1p(impact) / 8)
    return round(score, 6)


def preference_bonus(p, params, topic_score):
    """Bound preference to a fraction of the topical score. No reward for missing years."""
    year = int(p.get("year") or 0)
    age = int(params.get("reference_year") or time.gmtime().tm_year) - year
    mode = params.get("sort_preference", "recent" if params.get("prefer_recent") else "relevance")
    if mode == "classic":
        return .04 * topic_score * min(1, math.log1p(max(0, int(p.get("citations") or 0))) / 8)
    if mode not in ("recent", "latest") or not year or age < 0:
        return 0.0
    # Overrides are for offline ablations only; the public request parser drops them.
    weight = params.get("_age_weight", 0.0)
    factor = (1 if age < 2 else .6 if age < 5 else .2 if age < 10 else 0)
    if mode == "latest" and age >= 2:
        factor *= .5
    return weight * factor * topic_score


def evidence_factor(paper, rule, params):
    """Downweight missing primary concepts, without treating missing evidence as rejection."""
    groups = list(_groups({"concepts": rule.get("concepts", [])}))
    matched = sum(bool(_context(paper, [group])[1]) for group in groups)
    factor = 1.0
    reasons = []
    if len(groups) >= 2 and matched < len(groups):
        factor *= .89 if matched else .75
        reasons.append("核心概念仅部分命中" if matched else "核心概念未直接命中")
    if (paper.get("type") in ("study-registration", "protocol", "research-proposal")
            and re.search(r"实测|实际|实验|测了|结果|测量|实证|observed|measured|outcomes?",
                          params.get("query", ""), re.I)
            and not re.search(r"注册|研究方案|protocol|registration", params.get("query", ""), re.I)):
        factor *= .65
        reasons.append("研究方案或注册记录，结果尚待核验")
    question = params.get("query", "")
    abstract = str(paper.get("abstract") or "")
    if (re.search(r"实际实施|已经落地|实测|实机|真实实验|实际影响|observed data|real.world data", question, re.I)
            and re.search(r"analytical model|numerical simulation|hypothetical|simulated (?:network|data)", abstract, re.I)
            and not re.search(r"observed|field (?:data|study|survey)|measured|real.world|empirical|data (?:from|of)", abstract, re.I)):
        factor *= .75
        reasons.append("摘要主要提供模型或模拟信息，实测证据待核实")
    # Direct measurements and identification designs are useful even when terminology
    # differs from the query, e.g. an observed intervention rather than a forecast.
    if (re.search(r"实际实施|已经落地|实测|实机|真实实验|实际影响|observed data|real.world data", question, re.I)
            and re.search(r"regression discontinuity|difference.in.differences|before.and.after|"
                          r"field experiment|randomi[sz]ed trial|in.situ measurements?", abstract, re.I)
            and re.search(r"data (?:from|of|on)|measured|observations?|participants?|measures?", abstract, re.I)):
        factor = min(1.12, factor * 1.14)
        reasons.append("摘要含实证设计与数据线索，仍需核对研究对象")
    return factor, reasons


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
        factor, reasons = evidence_factor(paper, rule, params)
        paper["prescreen_signals"] = dict(
            rrf=_origin_score(paper, families), bm25=max(scores, default=0),
            concept=round(concept, 6), matched_terms=terms, embedding=None,
            evidence_factor=factor, evidence_notes=reasons,
            best_query=labels[queries[scores.index(max(scores))]] if any(scores) else "",
        )
    enabled = bool(params.get("local_embedding"))
    meta = dict(mode="basic", requested_local=enabled, fallback_reason="",
                model="", device="", cache_hits=0)
    columns = [_votes([p["prescreen_signals"][k] for p in rows])
               for k in ("rrf", "bm25", "concept")]

    def order():
        for i, p in enumerate(rows):
            sig = p["prescreen_signals"]
            topic = math.fsum(v[i] for v in columns) * 61 / len(columns) * sig["evidence_factor"]
            bonus = preference_bonus(p, params, topic) if (sig["concept"] or sig["bm25"]) and sig["evidence_factor"] == 1 else 0.0
            sig.update(topic_score=round(topic, 8), preference_bonus=round(bonus, 8))
            p["prescreen_score"] = round(topic + bonus, 8)
        def tie(p):
            # Legacy records without path metadata retain their retrieval tie-break.
            prior = 0 if p.get("origins") else float(p.get("score") or 0)
            citations = int(p.get("citations") or 0) if (
                params.get("_impact") or params.get("_ordinary_quality")
            ) else 0
            journal = _journal_quality(p) if params.get("_ordinary_quality") else 0.0
            recent = params.get("sort_preference") in ("recent", "latest") or params.get("prefer_recent")
            year = int(p.get("year") or 0) if recent and not params.get("_age_weight") else 0
            if not 1000 <= year <= int(params.get("reference_year") or time.gmtime().tm_year):
                year = 0
            return (-p["prescreen_score"], -year, -citations, -journal, -prior, candidate_key(p))
        for rank, p in enumerate(sorted(rows, key=lambda x: (-x["prescreen_signals"]["topic_score"],
                                                             candidate_key(x))), 1):
            p["topic_rank"] = rank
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
    elif enabled and rows and cancel and cancel.is_set():
        from core import explore_embeddings
        meta["fallback_reason"] = explore_embeddings.reason(InterruptedError())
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
    for paper in sorted(verified, key=lambda p: citation_key(p) != primary):
        doi = citation_key(paper)
        branch = paper.get("prescreen_signals", {}).get("best_query", "")
        if doi and doi != primary and branch not in branches:
            seeds.append(doi)
        branches.add(branch)
    return seeds[:2]


def _snapshot_row(p):
    fields = ("doi", "title", "openalex_id", "url", "authors", "abstract", "abstract_source", "year", "journal", "sources",
              "type", "citations", "citation_source", "screen_metrics", "score",
              "publication_relations", "identity_note", "source_id_conflict",
              "prescreen_score", "prescreen_signals", "basic_rank", "topic_rank", "rank_before_lookup")
    row = {k: p[k] for k in fields if k in p}
    if p.get("rank_before_lookup") and p.get("abstract"):
        row.update(enriched_abstract=p["abstract"], enriched_source=p.get("abstract_source") or "",
                   abstract="", abstract_source="")
    return row


class Snapshot:
    """One copy per identity, with the original inputs and each round's decision."""

    def __init__(self, previous=None):
        previous = previous or {}
        self.rows = {}
        self.previous_keys = {}
        for original in previous.get("candidates", []):
            row = deepcopy(original)
            key = candidate_key(row)
            self.previous_keys[row["candidate_key"]] = key
            row["candidate_key"] = key
            self.rows[key] = row
        self.aliases = {}
        self.promoted = {}
        self.rounds = list(previous.get("rounds", []))
        self.streams = []
        self.paths = []
        self.fetched = set()
        self.requests = previous.get("requests", 0)

    def reconcile(self, papers):
        self.aliases = {**self.promoted, **title_aliases([*self.rows.values(), *papers])}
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
            stream["seen"] = [self.previous_keys.get(k, k) for k in stream["seen"]]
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
            if p.get("identity_note"):
                row["identity_note"] = p["identity_note"]
            for link in p.get("publication_relations") or []:
                links = row.setdefault("publication_relations", [])
                if link not in links and len(links) < 20:
                    links.append(link)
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
