"""Bounded round-robin retrieval for topic agents. Cursors stay server-side."""
from __future__ import annotations

import hashlib
import re
import time
from urllib.parse import quote

from core.explore_prescreen import candidate_key, title_aliases
from core.paper_identity import citation_doi, source_id


def _stream(source, branch, query, lane, start=0):
    return dict(source=source, branch=branch, query=query, lane=lane, year_from=start,
                pages=0, raw_count=0, unique_count=0, stop_reason="未执行", has_more=True,
                state={}, seen=[], cursor="", offset=0)


def _streams(params, sources, recent):
    start = params.get("year_from") or 0
    seed = params.get("internal_seed")
    if seed:
        first = seed["direction"]
        other = "references" if first == "cites" else "cites"
        seeds = [citation_doi(v) or source_id(v) for v in [seed["doi"], *params.get("_other_seeds", [])]]
        return [dict(_stream("openalex", direction, doi, "citation", start),
                     seed_source_id=source_id(doi) or source_id(params.get("_seed_ids", {}).get(doi)))
                for direction in (first, other) for doi in dict.fromkeys(seeds) if doi]
    queries = list(dict.fromkeys([params["keywords"], *params.get("extra_queries", [])]))
    # Give each query and provider an early turn before repeating a provider
    # across all rewrites. A full page may already reach the user's checkpoint.
    lanes = [_stream(sources[(i + shift) % len(sources)], q, q, "relevance", start)
             for shift in range(len(sources)) for i, q in enumerate(queries)]
    if "openalex" in sources and params.get("_impact") and params.get("agent") is True:
        lanes.insert(len(queries), _stream("openalex", queries[0], queries[0], "impact", start))
    if "openalex" in sources and params.get("openalex_semantic") and params.get("agent") is True:
        lanes.insert(0, _stream("openalex", "语义", params["query"][:1500], "semantic", start))
    if recent and not params.get("_early_recent", True):
        lanes.extend(_stream(s, q, q, "recent", recent) for q in queries for s in sources)
    elif recent and sources:
        # Offer both the precise recent and unrestricted primary request before the
        # checkpoint. Rotate providers and queries for the remaining first pages.
        fresh = [_stream(s, q, q, "recent", recent) for q in queries for s in sources]
        primary = next(x for x in lanes if x["lane"] == "relevance" and
                       x["query"] == queries[0] and x["source"] == sources[1 % len(sources)])
        lanes.remove(primary)
        first = [fresh.pop(0), primary]
        offered = {x["source"] for x in first}
        for src in sources:
            if src not in offered:
                item = next(x for x in lanes if x["source"] == src and x["lane"] == "relevance")
                first.append(item)
                lanes.remove(item)
        if params.get("sort_preference") == "latest":
            broader = int(params.get("reference_year") or time.gmtime().tm_year) - 4
            if start < broader < recent:
                first.append(_stream(sources[0], queries[0], queries[0], "recent", broader))
        while fresh or lanes:
            if lanes:
                first.append(lanes.pop(0))
            if fresh:
                first.append(fresh.pop(0))
        lanes = first
    elif params.get("sort_preference") == "classic":
        lanes.sort(key=lambda x: x["lane"] != "impact")
    return lanes


def collect(params, sources, recent, *, resume, fetch, extra, oa, cr_filter, oa_fields,
            s2_fields, warnings, pool, cancelled, progress, remaining, passes):
    streams = resume["streams"] if resume else _streams(params, sources, recent)
    previous = set((resume or {}).get("existing_keys", ()))
    new, blocked, seeds = set(), set(), {}
    aliases = dict((resume or {}).get("aliases", {}))
    prior = params.get("_prior_identities", [])
    weak_present = any(not row.get("doi") for row in prior)
    started = time.monotonic()
    cap = min((n for n in (params.get("limit"), params.get("pause_every", 500)) if n), default=0)
    seconds = params.get("pause_seconds", 120)
    end = params.get("year_to") or 0
    for st in streams:
        st["seen"] = set(st["seen"])
        st["year_to"] = end
    # Re-open unfinished families with the fewest fetched pages first.
    def page(st):
        src, lane, q = st["source"], st["lane"], st["query"]
        year = st["year_from"]
        offset = st["offset"]
        label = {"recent": f"近期优先（{year} 年起）", "semantic": "语义", "impact": "高被引",
                 "citation": "引文扩展"}.get(lane, "主题检索")
        if src == "openalex":
            if lane == "semantic":
                items, meta = fetch(src, label, select=oa_fields, per_page=50,
                                    **{"search.semantic": q})
                return items, meta, False
            args = {}
            if lane == "citation":
                doi = citation_doi(q)
                oid = source_id(st.get("seed_source_id"))
                if not doi and not oid:
                    raise ValueError("种子标识不支持")
                if st["branch"] == "cites" and oid:
                    seed = {"_id": oid}
                else:
                    if q not in seeds:
                        path = "/" + oid if oid else "/doi:" + quote(doi, safe="/")
                        matches, _ = fetch(src, "种子", path, True, select=oa_fields + ",related_works")
                        if len(warnings) > before:
                            raise ValueError("种子请求失败")
                        seeds[q] = next((p for p in matches if (not doi or citation_doi(p.get("doi")) == doi)
                                         and (not oid or source_id(p.get("_id")) == oid)), None)
                    seed = seeds[q]
                    if not seed:
                        raise ValueError("种子未找到")
                if remaining() <= 0 or cancelled():
                    return None
                if st["branch"] == "references":
                    refs = [ref.split("/")[-1] for ref in seed["_refs"]]
                    ids = refs[offset:offset + 40]
                    if not ids:
                        return [], {}, False
                    items, meta = oa(label, filt="openalex:" + "|".join(ids))
                    st["offset"] += len(ids)
                    return items, meta, st["offset"] < len(refs)
                args["filt"] = "cites:" + seed["_id"].split("/")[-1]
            else:
                args["search"] = q
                if lane == "impact":
                    args["sort"] = "cited_by_count:desc"
            if st.setdefault("use_cursor", bool(params.get("openalex_api_key"))):
                args["cursor"] = st["cursor"] or "*"
            else:
                args["page"] = st["pages"] + 1
            items, meta = oa(label, start_override=year or None, **args)
            full = meta.get("raw_count", len(items)) >= 100
            if "cursor" in args:
                nc = meta.get("next_cursor")
                more = full and bool(nc and nc != args["cursor"])
                if more:
                    st["cursor"] = nc
            else:
                more = full and args["page"] < 100
                if full and not more:
                    st["bounded"] = True
            return items, meta, more
        if src == "crossref":
            filters = cr_filter(year or None)
            opts = {"filter": filters} if filters else {}
            if offset:
                opts["offset"] = offset
            else:
                opts["cursor"] = st["cursor"] or "*"
            items, meta = fetch(src, label, rows=100, **{"query.title": q}, **opts)
            nc = meta.get("next_cursor")
            more = meta.get("raw_count", len(items)) >= 100
            if nc and not offset:
                st["cursor"] = nc
            else:
                st["offset"] += 100
                if more and st["offset"] >= 10000:
                    st["bounded"], more = True, False
            return items, meta, more
        if src == "s2":
            yr = {"year": f"{year or ''}-{end or ''}"} if year or end else {}
            items, meta = fetch(src, label, "/search", query=q, fields=s2_fields, limit=100, offset=offset, **yr)
            st["offset"] += 100
            full = meta.get("raw_count", len(items)) >= 100
            if full and st["offset"] >= 1000:
                st["bounded"] = True
            return items, meta, full and not st.get("bounded")
        size = 25 if src == "scopus" else 100
        if src == "scopus":
            from integrations.elsevier import build_scopus_query
            st["expression"] = build_scopus_query(q, start_year=year, end_year=end, kind=params.get("type"))
            if not params.get("elsevier_api_key"):
                raise ValueError("缺少 Scopus 配置")
        items, more = extra(src, q, offset, size, st["state"], start_override=year or None)
        st["offset"] += size
        return items, {}, more

    stop = "达到请求上限"
    while remaining() > 0:
        if cancelled():
            stop = "用户停止"
            break
        if cap and len(new) >= cap:
            stop = "达到候选检查点"
            break
        if seconds and time.monotonic() - started >= seconds:
            stop = "达到时间检查点"
            break
        active = [s for s in streams if s["has_more"] and id(s) not in blocked]
        if not active:
            break
        # Stable tie-break within the same page. Repeated low-yield paths yield to
        # lanes contributing distinct eligible records without starving a provider.
        if params.get("_early_recent", True):
            st = min(active, key=lambda s: (s["pages"], s.get("attempts", 0),
                                            -s.get("added", 0) / max(1, s["raw_count"])))
        else:
            st = min(active, key=lambda s: s["pages"])
        before = len(warnings)
        st.pop("failure", None)
        st["attempts"] = st.get("attempts", 0) + 1
        saved = {k: st[k] for k in ("offset", "cursor")}
        saved["state"] = dict(st["state"])
        try:
            result = page(st)
            if result is None:
                stop = "用户停止" if cancelled() else "达到请求上限"
                break
            items, meta, more = result
            if len(warnings) > before:
                raise ValueError("来源返回异常")
        except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
            st.update(saved)
            st["stop_reason"] = "失败或限流"
            blocked.add(id(st))
            # Never persist arbitrary exception text, request URLs or headers.
            error = re.search(r"\bHTTP (\d{3})\b", " ".join(warnings[before:]))
            if error:
                missing_seed = (st["lane"] == "citation" and error[1] == "404"
                                and "种子" in " ".join(warnings[before:]))
                message = "种子未找到（HTTP 404）" if missing_seed else error.group()
            elif str(exc) in ("种子未找到", "种子标识不支持"):
                message = str(exc)
            elif any("连接失败" in w or "超时" in w for w in warnings[before:]):
                message = "来源连接失败或超时"
            else:
                message = "检索失败，请检查来源和配置"
            st["failure"] = message
            warnings[before:] = [st["source"] + " " + message]
            continue
        weak_present = weak_present or any(not row.get("doi") for row in items)
        promotions = title_aliases([*prior, *pool, *items]) if weak_present else {}
        for weak, strong in promotions.items():
            if aliases.setdefault(weak, strong) != strong:
                aliases[weak] = None
            elif weak in previous:
                previous.add(strong)
            elif weak in new:
                new.discard(weak)
                new.add(strong)
        keys = [candidate_key(p) for p in items]
        fp = hashlib.sha256("\n".join(keys).encode()).hexdigest()
        st["pages"] += 1
        st.update(source_total=meta.get("source_total", st.get("source_total")))
        repeated = bool(keys and fp in st.setdefault("fingerprints", []))
        if keys:
            st["fingerprints"].append(fp)
        if not repeated:
            before_unique = len(new)
            for i, (key, p) in enumerate(zip(keys, items), 1):
                key = aliases.get(key) or key
                st["seen"].add(key)
                if passes(p) and key not in previous:
                    new.add(key)
                p["origins"] = [dict(source=st["source"], lane=st["lane"], branch=st["branch"],
                                     query=st["query"], page=st["pages"], rank=st["raw_count"] + p.pop("_source_pos", i))]
                pool.append(p)
            st["added"] = st.get("added", 0) + len(new) - before_unique
        st["raw_count"] += meta.get("raw_count", len(items))
        st["unique_count"] = len(st["seen"])
        st["has_more"] = bool(more and not repeated)
        if repeated:
            st["stop_reason"] = "重复页，已暂停"
        elif st.get("bounded") or (st["lane"] == "semantic" and len(items) == 50):
            st["stop_reason"] = "达到来源上限"
        elif not more:
            st["stop_reason"] = "来源已取完"
        if progress:
            progress(sum(s["raw_count"] for s in streams), len(new), st["source"], bool(more))
    paths = []
    for st in streams:
        if st["has_more"] and id(st) not in blocked:
            st["stop_reason"] = stop if st["pages"] else "未执行 · " + stop
        st["seen"] = sorted(st["seen"])
        st["state"] = {k: v for k, v in st["state"].items() if k in ("cursor", "view", "use_start")}
        paths.append({k: st[k] for k in ("source", "lane", "branch", "query", "year_from", "year_to",
                                         "pages", "attempts", "raw_count", "unique_count", "added", "source_total", "expression",
                                         "stop_reason", "has_more", "failure") if k in st})
    return paths, {"streams": streams}
