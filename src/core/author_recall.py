"""Bounded multi-route recall for profile-driven author exploration.

Routes are limited and explicitly reported: OpenAlex author pagination remains
the main path, while verified homepage references are fetched in DOI batches
first (with structured fallback), followed by reference-linked author ids,
ORCID, name+institution/history, stable coauthor/topic/email clues and an
explicitly requested Scopus supplement.  No route calls a model.
"""
from __future__ import annotations

import re

from core import author_evidence, author_intent, author_metadata, explore_authors, explore_intent, explore_search
from core.paper_identity import doi_key
from utils.explore_ranks import merge_journal
from integrations import openalex

MAX_REFERENCE_BATCHES = 5
REFERENCE_BATCH_SIZE = 20
MAX_LINKED_PAGES = 2
MAX_ORCID_PAGES = 2
MAX_CLUE_QUERIES = 6
_CLUE_LABELS = {
    "name-institution": "姓名与单位", "name-history": "曾任单位", "name-recent": "近期署名",
    "coauthor": "合作者", "topic": "研究方向", "email": "公开邮箱", "name": "姓名",
}


def _redact(exc) -> str:
    try:
        message = openalex._redact(str(exc))
    except Exception:
        return "元数据服务请求失败"
    return re.sub(r"[\w.%+\-]+(?:@|%40)[\w.\-]+", "（邮箱已隐藏）", message, flags=re.I)[:300]


def _year_filter(start: int, end: int) -> str:
    parts = []
    if start:
        parts.append(f"from_publication_date:{int(start)}-01-01")
    if end:
        parts.append(f"to_publication_date:{int(end)}-12-31")
    return ("," + ",".join(parts)) if parts else ""


def _clean_filter_value(value: str) -> str:
    text = " ".join(str(value or "").replace(",", " ").replace("|", " ").split())
    return text[:200]


def _works_from(result):
    if isinstance(result, tuple) and len(result) >= 2:
        works, meta = result[0], result[1]
    elif isinstance(result, list):
        works, meta = result, {}
    else:
        works, meta = [], {}
    if not isinstance(works, list):
        works = []
    meta = meta if isinstance(meta, dict) else {}
    return works, meta


def _paper_from_scopus(item) -> dict | None:
    if not isinstance(item, dict):
        return None
    if isinstance(item.get("title"), str) and item.get("title").strip():
        paper = explore_search._extra_paper("scopus", item)
    else:
        try:
            from integrations import elsevier
            paper = elsevier._normalize_scopus_entry(item)
        except Exception:
            paper = None
    if not isinstance(paper, dict) or not str(paper.get("title") or "").strip():
        return None
    paper["sources"] = list(dict.fromkeys([*(paper.get("sources") or []), "scopus"]))
    return paper


def collect(
    params: dict,
    config,
    ctx: dict,
    *,
    cancel=None,
    progress_cb=None,
    resume_state=None,
    plan=None,
) -> dict:
    """Collect candidate works from all enabled routes with resumable state."""
    params = params if isinstance(params, dict) else {}
    profile = ctx["profile"]
    start, end = (int(params.get(k) or 0) for k in ("year_from", "year_to"))
    saved_cursors = (resume_state or {}).get("cursors") or {}
    if not isinstance(saved_cursors, dict):
        saved_cursors = {}
    existing_keys = set((resume_state or {}).get("existing_keys") or ())
    pagination: dict = {}
    queries: list[str] = []
    warnings: list[str] = []
    route_stats: dict[str, dict] = {}
    candidates: list[dict] = []
    by_doi: dict[str, int] = {}
    by_title: dict[str, int] = {}
    matched_refs: set[str] = set()
    stopped = False
    paused_reason = ""
    has_more = False
    main_error = ""
    main_added = 0

    def ref_token(ref) -> str:
        return ref.get("doi") or ("title:" + author_evidence._title_key(ref.get("title")))

    def candidate_key(paper: dict, raw) -> str:
        doi = doi_key(paper.get("doi"))
        if doi:
            return doi
        title = explore_intent.norm(paper.get("title") or "")
        if title:
            return "title:" + title
        work_id = explore_authors.short_openalex_id(
            (raw or {}).get("id") if isinstance(raw, dict) else "", "W"
        ).upper()
        return "work:" + work_id if work_id else ""

    def skip_existing(paper: dict, key: str) -> bool:
        if not existing_keys:
            return False
        try:
            db_key = explore_intent.norm(key)
        except Exception:
            db_key = key
        return (
            key in existing_keys
            or db_key in existing_keys
            or (bool(paper.get("doi")) and doi_key(paper.get("doi")) in existing_keys)
        )

    def add_candidate(paper: dict, raw, route: str, ref=None) -> None:
        if not isinstance(paper, dict):
            return
        key = candidate_key(paper, raw)
        if not key:
            return
        if ref is None:
            ref = author_evidence.find_reference(paper, ctx)
        doi = doi_key(paper.get("doi"))
        if ref and ref.get("status") == "verified" and doi and doi == doi_key(ref.get("doi")):
            merge_journal(paper, ref)
        title = explore_intent.norm(paper.get("title") or "")
        idx = by_doi.get(doi) if doi else None
        if idx is None and title and not doi:
            idx = by_title.get(title)
        if idx is not None:
            existing = candidates[idx]
            if raw is not None and existing["raw"] is None:
                existing["raw"] = raw
            elif (
                isinstance(raw, dict)
                and isinstance(raw.get("authorships"), list) and raw["authorships"]
                and not (
                    isinstance(existing.get("raw"), dict)
                    and existing["raw"].get("authorships")
                )
            ):
                existing["raw"] = raw
            old_paper = existing["paper"]
            merge_journal(old_paper, paper)
            for field in ("doi", "title", "year", "authors", "abstract"):
                if not old_paper.get(field) and paper.get(field):
                    old_paper[field] = paper[field]
            merged_sources = list(old_paper.get("sources") or [])
            for src in paper.get("sources") or []:
                if src and src not in merged_sources:
                    merged_sources.append(src)
            old_paper["sources"] = merged_sources
            if route and route not in existing["routes"]:
                existing["routes"].append(route)
            if ref is not None and existing.get("ref") is None:
                existing["ref"] = ref
            if existing.get("ref") is not None:
                matched_refs.add(ref_token(existing["ref"]))
            return
        if skip_existing(paper, key):
            if ref is not None:
                matched_refs.add(ref_token(ref))
            return
        idx = len(candidates)
        candidates.append({
            "paper": paper,
            "raw": raw,
            "routes": [route] if route else [],
            "ref": ref,
        })
        if doi:
            by_doi[doi] = idx
        if title and not doi:
            by_title[title] = idx
        if ref is not None:
            matched_refs.add(ref_token(ref))

    def route_state(name: str) -> dict:
        state = saved_cursors.get(name)
        return dict(state) if isinstance(state, dict) else {}

    def save_route(name: str, **state) -> None:
        current = route_state(name)
        current.update(state)
        pagination[name] = current

    def mark_route(name: str, route: str, added_before: int, failure: str = "") -> None:
        entry = route_stats.setdefault(route, {"name": route, "count": 0, "requests": 0})
        entry["requests"] += 1
        if failure:
            entry["failure"] = failure

    def add_openalex_works(works, route: str) -> int:
        before = len(candidates)
        for raw in works:
            if not isinstance(raw, dict):
                continue
            paper = explore_search._paper("openalex", raw)
            if not paper.get("sources"):
                paper["sources"] = ["openalex"]
            add_candidate(paper, raw, route)
        added = max(0, len(candidates) - before)
        entry = route_stats.setdefault(route, {"name": route, "count": 0, "requests": 0})
        entry["count"] = len(candidates) and sum(
            1 for c in candidates if route in c.get("routes", [])
        ) or entry.get("count", 0)
        return added

    if cancel is not None and cancel.is_set():
        return {
            "candidates": [], "pagination": {}, "queries": [], "warnings": [],
            "routes": [], "main_error": "", "paused_reason": "stopped",
            "has_more": True, "stopped": True,
        }

    # 1. Verified homepage references fetched directly by DOI (batched).
    verified = ctx["verified_references"]
    doi_refs = [r for r in verified if r.get("doi")]
    ref_state = route_state("profile-reference-doi")
    if not ref_state.get("done") and doi_refs:
        failures = 0
        for start_idx in range(0, len(doi_refs), REFERENCE_BATCH_SIZE):
            batch_index = start_idx // REFERENCE_BATCH_SIZE
            if batch_index >= MAX_REFERENCE_BATCHES:
                warnings.append("代表作 DOI 补查达到批量上限，其余已核实题录按结构化题录保留")
                break
            if cancel is not None and cancel.is_set():
                stopped = True
                break
            batch = [r["doi"] for r in doi_refs[start_idx:start_idx + REFERENCE_BATCH_SIZE] if r.get("doi")]
            if not batch:
                continue
            session = author_metadata.current()
            if session:
                cached = [session.find("doi", doi) for doi in batch]
                pairs = list(zip(batch, cached))
                batch = [doi for doi, work in pairs if not work]
                ready = [work for _, work in pairs if work]
                if ready:
                    add_openalex_works(ready, "reference-doi")
                    queries.append(f"openalex · 复用代表作题录 · {len(ready)} 篇")
                if not batch:
                    continue
            queries.append(f"openalex · 代表作 DOI 批量补查 · {len(batch)} 篇")
            route_stats.setdefault("reference-doi", {"name": "reference-doi", "count": 0, "requests": 0})
            route_stats["reference-doi"]["requests"] += 1
            try:
                works, _meta = _works_from(openalex.search_works_raw(
                    "doi:" + "|".join(batch), per_page=50, page=1,
                ))
                add_openalex_works(works, "reference-doi")
            except Exception as exc:
                failures += 1
                error = _redact(exc)
                route_stats["reference-doi"]["failure"] = error
                message = f"代表作 DOI 补查失败：{error}；未收录的已核实题录将按结构化题录构造"
                if message not in warnings:
                    warnings.append(message)
                break
        route_stats["reference-doi"]["count"] = sum(
            1 for c in candidates if "reference-doi" in c.get("routes", [])
        )
        save_route("profile-reference-doi", done=True, failures=failures)

    # 2. Reference-linked author ids (split profiles from verified references).
    linked_ids = [
        aid for aid in ctx["reference_ids"] if aid not in ctx["param_ids"]
    ][:20]
    linked_state = route_state("profile-reference-linked")
    if not linked_state.get("done") and linked_ids:
        page = max(1, int(linked_state.get("page") or 1))
        route_stats.setdefault("reference-linked-id", {"name": "reference-linked-id", "count": 0, "requests": 0})
        while page <= MAX_LINKED_PAGES:
            if cancel is not None and cancel.is_set():
                stopped = True
                break
            filt = "author.id:" + "|".join(linked_ids) + _year_filter(start, end)
            queries.append(f"openalex · 代表作关联作者档案 · /works filter={filt} page={page}")
            route_stats["reference-linked-id"]["requests"] += 1
            try:
                works, meta = _works_from(openalex.search_works_raw(
                    filt, sort="cited_by_count:desc", per_page=50, page=page,
                ))
                add_openalex_works(works, "reference-linked-id")
            except Exception as exc:
                error = _redact(exc)
                route_stats["reference-linked-id"]["failure"] = error
                warnings.append(f"代表作关联作者档案补查失败：{error}")
                break
            if not meta.get("has_more") or not meta.get("next_page"):
                page = MAX_LINKED_PAGES + 1
                break
            if page >= MAX_LINKED_PAGES:
                warnings.append("代表作关联作者档案补查达到分页上限，可能仍有未覆盖文献")
            page = int(meta.get("next_page") or page + 1)
            save_route("profile-reference-linked", page=page)
        route_stats["reference-linked-id"]["count"] = sum(
            1 for c in candidates if "reference-linked-id" in c.get("routes", [])
        )
        save_route(
            "profile-reference-linked",
            page=page, done=page > MAX_LINKED_PAGES,
        )
    elif not linked_ids:
        save_route("profile-reference-linked", done=True)

    # 3. ORCID route.
    # A manually scoped set still uses profile clues for attribution, but
    # name and ORCID expansion must not bring back deselected author records.
    scoped = bool(ctx["param_ids"] and (params.get("author_profile") or {}).get("selected_ids_only"))
    orcids = [] if scoped else [o for o in ctx["orcids"] if o][:3]
    orcid_state = route_state("profile-orcid")
    if not orcid_state.get("done") and orcids:
        page = max(1, int(orcid_state.get("page") or 1))
        route_stats.setdefault("orcid", {"name": "orcid", "count": 0, "requests": 0})
        while page <= MAX_ORCID_PAGES:
            if cancel is not None and cancel.is_set():
                stopped = True
                break
            filt = "author.orcid:" + "|".join(orcids) + _year_filter(start, end)
            queries.append(f"openalex · ORCID 补查 · /works filter={filt} page={page}")
            route_stats["orcid"]["requests"] += 1
            try:
                works, meta = _works_from(openalex.search_works_raw(
                    filt, sort="cited_by_count:desc", per_page=50, page=page,
                ))
                add_openalex_works(works, "orcid")
            except Exception as exc:
                error = _redact(exc)
                route_stats["orcid"]["failure"] = error
                warnings.append(f"ORCID 补查失败：{error}")
                break
            if not meta.get("has_more") or not meta.get("next_page"):
                page = MAX_ORCID_PAGES + 1
                break
            if page >= MAX_ORCID_PAGES:
                warnings.append("ORCID 补查达到分页上限，可能仍有未覆盖文献")
            page = int(meta.get("next_page") or page + 1)
            save_route("profile-orcid", page=page)
        route_stats["orcid"]["count"] = sum(
            1 for c in candidates if "orcid" in c.get("routes", [])
        )
        save_route("profile-orcid", page=page, done=page > MAX_ORCID_PAGES)
    elif not orcids:
        save_route("profile-orcid", done=True)

    # 4. Name + institution/history, coauthor, topic and email clue routes.
    name = next((n for n in ctx["names"] if n.isascii() and " " in n), profile["name"])
    clue_queries: list[tuple[str, str, str, str]] = []
    if name and not scoped:
        safe_name = _clean_filter_value(name)
        if safe_name:
            seen_terms = set()
            inst_clues = []
            if profile["institution"]:
                university = next((n for n in ctx["institutions_local"] if n.isascii()), profile["institution"])
                inst_clues.append(("name-institution", university))
            # Never submit a whole CV sentence to a metadata service.
            for old in profile["history"]:
                former = author_evidence.former_institution(old, ctx["institutions_local"])
                if not former:
                    continue
                aliases = author_intent.institution_aliases(former)
                if not set(aliases).intersection(ctx["institutions_local"]):
                    inst_clues.append(("name-history", next((n for n in aliases if n.isascii()), former)))
                    break
            for route_name, term in inst_clues[:2]:
                safe_term = _clean_filter_value(term)
                if safe_term and (route_name, safe_term) not in seen_terms:
                    seen_terms.add((route_name, safe_term))
                    department = next((a for a in ctx["departments_local"] if a.isascii() and " " in a), "")
                    parts = [safe_term]
                    if department and route_name == "name-institution":
                        parts.insert(0, department)
                    address = " AND ".join('"' + part.replace('"', '') + '"' for part in parts)
                    clue_queries.append((route_name, "",
                        f"raw_author_name.search:{safe_name},raw_affiliation_strings.search:{address}",
                        safe_name))
            # Some sources have the school but no department on the newest
            # papers. Restrict the supplementary query to a full-name phrase.
            quoted = '"' + safe_name.replace('"', '') + '"'
            if profile["institution"] and profile["department"] and ctx["verified_references"]:
                school = _clean_filter_value(university).replace('"', '')
                if school:
                    clue_queries.append(("name-recent", "",
                        f'raw_author_name.search:{quoted},raw_affiliation_strings.search:"{school}"', safe_name))
            if profile["coauthors"]:
                # Coauthors are signatures, not words in titles/abstracts.
                peers = [_clean_filter_value(a).replace('"', '') for a in profile["coauthors"][:8]]
                clauses = ['"' + a + '"' for a in peers if a and a.casefold() != safe_name.casefold()]
                if clauses:
                    target_pair = quoted + " AND (" + " OR ".join(clauses) + ")"
                    clue_queries.append(("coauthor", "", f"raw_author_name.search:{target_pair}", safe_name))
            if profile["topics"]:
                safe_term = _clean_filter_value(profile["topics"][0])
                if safe_term:
                    clue_queries.append((
                        "topic", safe_term,
                        f"raw_author_name.search:{safe_name}", safe_name,
                    ))
        if profile["emails"]:
            safe_email = _clean_filter_value(profile["emails"][0]).lower()
            if safe_email:
                clue_queries.append((
                    "email", "",
                    f"raw_affiliation_strings.search:{safe_email}", safe_email,
                ))
        if not ctx["param_ids"] and not ctx["verified_references"] and not clue_queries:
            clue_queries.append((
                "name", "",
                f"raw_author_name.search:{safe_name}", safe_name,
            ))
    clue_queries = clue_queries[:MAX_CLUE_QUERIES]
    clue_state = route_state("profile-clues")
    done_routes = set(clue_state.get("done_routes") or [])
    for route_name, search_term, filter_expr, label in clue_queries:
        if route_name in done_routes:
            continue
        if cancel is not None and cancel.is_set():
            stopped = True
            break
        filt = filter_expr + _year_filter(start, end)
        queries.append("openalex · 本人邮箱检索" if route_name == "email" else
                       f"openalex · {label} · /works filter={filt}" + (f" search={search_term}" if search_term else ""))
        route_stats.setdefault(route_name, {"name": route_name, "count": 0, "requests": 0})
        route_stats[route_name]["requests"] += 1
        try:
            options = {"sort": "publication_date:desc"} if route_name == "name-recent" else {}
            page_size = {"name-institution": 100, "name-recent": 50, "coauthor": 100}.get(route_name, 25)
            works, _meta = _works_from(openalex.search_works_raw(
                filt, search=search_term, per_page=page_size, page=1, **options,
            ))
            if _meta.get("has_more"):
                warnings.append(f"{_CLUE_LABELS[route_name]}补查仅取首批候选，可能仍有遗漏")
            add_openalex_works(works, route_name)
        except Exception as exc:
            error = _redact(exc)
            route_stats[route_name]["failure"] = error
            warnings.append(f"{_CLUE_LABELS[route_name]}补查失败，{error}")
        route_stats[route_name]["count"] = sum(
            1 for c in candidates if route_name in c.get("routes", [])
        )
        done_routes.add(route_name)
        save_route("profile-clues", done_routes=sorted(done_routes))
    if not clue_queries:
        save_route("profile-clues", done_routes=[])

    # 5. Explicitly requested Scopus supplement (never implicit).
    scopus_state = route_state("profile-scopus")
    if params.get("use_scopus") and not scopus_state.get("done"):
        try:
            from integrations import elsevier
            key = elsevier.api_key(config or {}) or str(params.get("elsevier_api_key") or "")
            insttoken = elsevier.inst_token(config or {}) or str(params.get("elsevier_inst_token") or "")
        except Exception:
            key, insttoken = "", ""
        if not key:
            warnings.append("已选择 Scopus，但未配置 Elsevier API Key，已回退到 OpenAlex 与代表作核验")
            save_route("profile-scopus", done=True, skipped=True)
        else:
            route_stats.setdefault("scopus", {"name": "scopus", "count": 0, "requests": 0})
            route_stats["scopus"]["requests"] += 1
            queries.append(f"scopus · 作者补充检索 · {name or profile['name']}")
            try:
                raw = elsevier.search_scopus(
                    "", key, insttoken=insttoken,
                    start_year=start, end_year=end, offset=0, limit=25,
                    author_query=name or profile["name"],
                )
                items = raw[0] if isinstance(raw, tuple) and raw else raw
                if isinstance(items, list):
                    for item in items:
                        paper = _paper_from_scopus(item)
                        if paper:
                            add_candidate(paper, None, "scopus")
                save_route("profile-scopus", done=True)
            except Exception as exc:
                error = _redact(exc)
                route_stats["scopus"]["failure"] = error
                warnings.append(f"Scopus 补充路径失败：{error}；已回退到 OpenAlex 与代表作核验")
                save_route("profile-scopus", done=True, failed=True)
            route_stats["scopus"]["count"] = sum(
                1 for c in candidates if "scopus" in c.get("routes", [])
            )
    elif not params.get("use_scopus"):
        save_route("profile-scopus", done=True, skipped=True)

    # 6. Main OpenAlex author pagination path.
    param_ids = ctx["param_ids"]
    main_state = route_state("openalex-author")
    main_done = bool(main_state.get("done"))
    cursor = str(main_state.get("cursor") or "*") or "*"
    page = int(main_state.get("page") or 1)
    limit = max(0, int(params.get("limit") or 0))
    pause_every = max(0, int(params.get("pause_every") or 0))
    per_page = 100 if not limit else max(1, min(100, limit))
    if param_ids and not main_done:
        author_id = param_ids[0]
        first_request = True
        while True:
            if cancel is not None and cancel.is_set():
                stopped = True
                paused_reason = "stopped"
                has_more = True
                break
            if pause_every and main_added >= pause_every:
                paused_reason = "checkpoint_count"
                has_more = True
                break
            filt = "author.id:" + "|".join(param_ids) + _year_filter(start, end)
            queries.append(
                f"openalex · 作者论文 · /works filter={filt} "
                f"per-page={per_page} {'cursor=' + cursor if openalex._API_KEY else 'page=' + str(page)}"
            )
            route_stats.setdefault("openalex-author", {"name": "openalex-author", "count": 0, "requests": 0})
            route_stats["openalex-author"]["requests"] += 1
            try:
                if len(param_ids) > 1:
                    raw_works, meta = author_metadata.author_page(
                        author_id, author_ids=param_ids,
                        year_from=start, year_to=end,
                        cursor=cursor, page=page, per_page=per_page,
                    )
                else:
                    raw_works, meta = author_metadata.author_page(
                        author_id, year_from=start, year_to=end,
                        cursor=cursor, page=page, per_page=per_page,
                    )
            except Exception as exc:
                error = _redact(exc)
                main_error = error
                route_stats["openalex-author"]["failure"] = error
                if first_request and not candidates and not ctx["verified_references"]:
                    warnings.append(f"OpenAlex 作者论文请求失败：{error}")
                else:
                    warnings.append(
                        f"OpenAlex 作者论文第 {page} 页请求失败：{error}；"
                        f"当前结果仅覆盖已成功获取的候选与代表作核验结果"
                    )
                has_more = False
                main_done = True
                break
            first_request = False
            raw_works = raw_works if isinstance(raw_works, list) else []
            page_aborted = False
            for raw in raw_works:
                if cancel is not None and cancel.is_set():
                    stopped = True
                    paused_reason = "stopped"
                    has_more = True
                    page_aborted = True
                    break
                if not isinstance(raw, dict):
                    continue
                before = len(candidates)
                paper = explore_search._paper("openalex", raw)
                if not paper.get("sources"):
                    paper["sources"] = ["openalex"]
                add_candidate(paper, raw, "openalex-author")
                if len(candidates) > before:
                    main_added += 1
            route_stats["openalex-author"]["count"] = sum(
                1 for c in candidates if "openalex-author" in c.get("routes", [])
            )
            if page_aborted:
                # Keep the current cursor so continuation refetches this page.
                break
            next_cursor = meta.get("next_cursor")
            page = int(meta.get("page") or page)
            if next_cursor:
                if str(next_cursor) == cursor and not meta.get("complete"):
                    next_cursor = None
                else:
                    cursor = str(next_cursor)
            if meta.get("truncated") and not next_cursor:
                msg = (
                    "OpenAlex 未配置 API Key 时页码翻页上限为 10000 篇，"
                    "当前作者结果可能不完整"
                    if not openalex._API_KEY
                    else "OpenAlex 作者论文结果被来源截断，当前结果可能不完整"
                )
                if msg not in warnings:
                    warnings.append(msg)
            if progress_cb is not None:
                try:
                    progress_cb(meta.get("raw_count", len(raw_works)), len(candidates), "openalex", bool(next_cursor))
                except Exception:
                    pass
            save_route("openalex-author", cursor=cursor, page=page,
                       use_cursor=bool(openalex._API_KEY), done=False)
            if not next_cursor or meta.get("complete"):
                main_done = True
                has_more = False
                break
            page += 1
            if pause_every and main_added >= pause_every:
                paused_reason = "checkpoint_count"
                has_more = True
                break
        save_route(
            "openalex-author", cursor=cursor, page=page,
            use_cursor=bool(openalex._API_KEY),
            done=bool(main_done and not has_more),
        )
    elif not param_ids:
        save_route("openalex-author", cursor="*", page=1,
                   use_cursor=bool(openalex._API_KEY), done=True)

    # 7. Structured fallback for verified references not present in any source.
    for ref in verified:
        token = ref_token(ref)
        if token in matched_refs:
            continue
        doi = ref.get("doi") or ""
        paper = {
            "doi": doi,
            "title": ref.get("title") or "",
            "year": int(ref.get("year") or 0),
            "journal": ref.get("journal") or "",
            "authors": ", ".join(ref.get("authors") or []),
            "author_items": explore_authors.from_names(ref.get("authors") or []),
            "abstract": "",
            "citations": 0,
            "oa": False,
            "type": "",
            "url": ("https://doi.org/" + doi) if doi else "",
            "sources": ["profile_reference"],
            "journal_issns": list(ref.get("journal_issns") or []),
            "shared_refs": 0,
            "cites_seed": False,
            "in_seed_refs": False,
            "reason": "",
            "score": 0,
            "author_profile_reference": True,
            "author_profile_source": ref.get("source") or "homepage",
        }
        add_candidate(paper, None, "reference-structured", ref=ref)

    # Route overview with stable order.
    routes_overview = []
    for route_name in (
        "openalex-author", "reference-doi", "reference-structured",
        "reference-linked-id", "orcid", "name-institution", "name-recent", "name-history",
        "coauthor", "topic", "email", "name", "scopus",
    ):
        count = sum(1 for c in candidates if route_name in c.get("routes", []))
        if count or route_name in route_stats:
            entry = {"name": route_name, "count": count}
            if route_stats.get(route_name, {}).get("failure"):
                entry["failure"] = route_stats[route_name]["failure"]
            routes_overview.append(entry)

    if stopped:
        paused_reason = "stopped"
        has_more = True
    return {
        "candidates": candidates,
        "pagination": pagination,
        "queries": queries,
        "warnings": warnings,
        "routes": routes_overview,
        "route_stats": route_stats,
        "main_error": main_error,
        "paused_reason": paused_reason,
        "has_more": True if stopped else bool(has_more),
        "stopped": stopped,
    }
