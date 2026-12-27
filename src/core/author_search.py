"""Direct OpenAlex author exploration with evidence and unknown handling.

Author searches are locked to a confirmed OpenAlex author id.  They never call
the planning model and never screen works by title keywords; every returned
work carries author identity/role evidence and explicit unknown markers when
the source metadata is missing.
"""
from __future__ import annotations

import json
import re

from core import author_filters, explore_authors, explore_identity, explore_intent, explore_search
from integrations import openalex

_ROLES = ("any", "first", "corresponding")
MAX_AUTHOR_IDS = 20
_LABELS = {
    "first": "第一作者",
    "corresponding": "通讯作者",
    "any": "作者角色",
}


def normalize_role(value) -> str:
    text = str(value or "any").strip().lower()
    if text in ("correspond", "corresponding_author"):
        text = "corresponding"
    if text not in _ROLES:
        raise ValueError("作者角色须为 any、first 或 corresponding")
    return text


def parse_author_ids(raw, primary: str = "") -> list[str]:
    """Validate a strict bounded unique OpenAlex author-id list including primary."""
    primary_id = explore_authors.short_openalex_id(primary, "A").upper()
    if raw is None:
        if not primary_id:
            raise ValueError("缺少已确认的 OpenAlex 作者 ID")
        return [primary_id]
    if not isinstance(raw, list):
        raise ValueError("author_ids 须为 OpenAlex 作者 ID 列表")
    if not raw or len(raw) > MAX_AUTHOR_IDS:
        raise ValueError(f"author_ids 须包含 1 至 {MAX_AUTHOR_IDS} 个 OpenAlex 作者 ID")
    ids: list[str] = []
    for value in raw:
        if not isinstance(value, str):
            raise ValueError("author_ids 须为 OpenAlex 作者 ID 列表")
        text = value.strip().upper()
        if not re.fullmatch(r"A\d+", text):
            raise ValueError("author_ids 包含无效的 OpenAlex 作者 ID")
        if text in ids:
            raise ValueError("author_ids 不能包含重复作者")
        ids.append(text)
    if not primary_id:
        raise ValueError("缺少已确认的 OpenAlex 作者 ID")
    if primary_id not in ids:
        raise ValueError("author_ids 必须包含主作者 ID")
    return ids


def lookup_authors(
    query: str,
    config=None,
    *,
    limit: int = 10,
    affiliation: str = "",
    institution: str = "",
    institution_hint: str = "",
) -> list[dict]:
    """Resolve an author name/ORCID/OpenAlex id without any model call."""
    text = str(query or "").strip()
    if not text:
        raise ValueError("请输入作者姓名、ORCID 或 OpenAlex 作者 ID")
    if len(text) > 300:
        raise ValueError("作者查询内容过长")
    hint = " ".join(
        str(affiliation or institution or institution_hint or "").split()
    )
    candidates = explore_authors.resolve_authors(
        text,
        affiliation=hint,
        config=config,
        limit=max(1, min(int(limit or 10), 25)),
    )
    if isinstance(candidates, list):
        candidates = openalex.group_author_candidates(candidates)
    if hint and isinstance(candidates, list):
        aff_norm = explore_authors.normalize_name(hint)
        candidates = sorted(
            candidates,
            key=lambda item: (
                not explore_authors._affiliation_match(
                    [
                        *(item.get("affiliations") or []),
                        item.get("affiliation") or "",
                    ],
                    aff_norm,
                ),
                -int(item.get("works_count") or 0),
            ),
        )
    out = []
    seen = set()
    for item in candidates:
        if not isinstance(item, dict):
            continue
        aid = explore_authors.short_openalex_id(
            item.get("openalex_id") or item.get("id"), "A"
        ).upper()
        if not aid:
            continue
        ids = [aid]
        raw_ids = item.get("author_ids")
        if isinstance(raw_ids, (list, tuple)):
            for raw_id in raw_ids:
                sid = explore_authors.short_openalex_id(raw_id, "A").upper()
                if sid and sid not in ids:
                    ids.append(sid)
        primary = ids[0]
        if primary in seen:
            continue
        seen.add(primary)
        affiliations: list[str] = []
        seen_aff = set()
        for value in item.get("affiliations") or []:
            name = " ".join(str(value or "").split()).strip()
            if name and name.casefold() not in seen_aff:
                seen_aff.add(name.casefold())
                affiliations.append(name)
        display_aff = " ".join(str(item.get("affiliation") or "").split())
        if display_aff and display_aff.casefold() not in seen_aff:
            seen_aff.add(display_aff.casefold())
            affiliations.insert(0, display_aff)
        merged = len(ids) > 1
        candidate = {
            "id": primary,
            "name": " ".join(str(item.get("name") or "").split()),
            "orcid": explore_authors.normalize_orcid(item.get("orcid")),
            "affiliation": display_aff,
            "works_count": int(item.get("works_count") or 0),
        }
        if merged:
            candidate["author_ids"] = ids
        if merged or len(affiliations) > 1:
            candidate["affiliations"] = affiliations[:100]
        out.append(candidate)
    return out


def _raw_affiliations(auth: dict) -> list[str]:
    values = []
    if not isinstance(auth, dict):
        return values
    for inst in auth.get("institutions") or []:
        if isinstance(inst, dict) and inst.get("display_name"):
            values.append(str(inst["display_name"]))
    raw = auth.get("raw_affiliation_strings") or auth.get("raw_affiliation_string")
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, (list, tuple)):
        for value in raw:
            if str(value or "").strip():
                values.append(str(value))
    return values


def _institution_matches(author_institution: str, affiliations: list[str]) -> bool:
    wanted = explore_authors.normalize_name(author_institution)
    if not wanted:
        return False
    tokens = wanted.split()
    for value in affiliations or []:
        norm = explore_authors.normalize_name(value)
        if norm and (wanted in norm or all(t in norm for t in tokens)):
            return True
    return False


def _evaluate_author_record(
    aid: str,
    raw: dict | None,
    item: dict | None,
    *,
    author_name: str,
    role: str,
    author_institution: str,
) -> list[dict]:
    raw = raw if isinstance(raw, dict) else None
    item = item if isinstance(item, dict) else None
    raw_author = (
        raw.get("author") if raw and isinstance(raw.get("author"), dict) else {}
    )
    display = (
        (item or {}).get("name")
        or raw_author.get("display_name")
        or author_name
        or aid
    )
    affil = ""
    if item and item.get("affil"):
        affil = str(item["affil"])
    elif raw:
        raws = _raw_affiliations(raw)
        affil = raws[0] if raws else ""
    checks = []
    identity_status = "met"
    evidence = f"OpenAlex 作者 ID {aid} 与署名「{display}」一致"
    if affil:
        evidence += f"（{affil}）"
    checks.append(
        dict(
            label=f"作者身份：{display}",
            kind="must",
            status=identity_status,
            evidence=evidence,
        )
    )

    # Role evidence is based only on the target author's own authorship record.
    if role == "corresponding":
        if raw is None:
            role_status, role_evidence = (
                "unknown",
                "未确认目标作者本人署名记录，无法判断通讯身份",
            )
        elif raw.get("is_corresponding") is True:
            role_status, role_evidence = (
                "met",
                f"目标作者「{display}」本人记录标记为通讯作者",
            )
        elif "is_corresponding" in raw and raw.get("is_corresponding") is False:
            role_status, role_evidence = (
                "unmet",
                f"目标作者「{display}」本人记录明确标记为非通讯作者（其他作者通讯或末位不计）",
            )
        else:
            role_status, role_evidence = (
                "unknown",
                "来源未提供目标作者的通讯作者标记，留待核验",
            )
    elif role == "first":
        if raw is None:
            role_status, role_evidence = (
                "unknown",
                "未确认目标作者本人署名记录，无法判断第一作者身份",
            )
        else:
            pos = str(raw.get("author_position") or "").strip().lower()
            if pos == "first":
                role_status, role_evidence = (
                    "met",
                    f"目标作者「{display}」本人记录为第一作者",
                )
            elif pos in ("middle", "last"):
                role_status, role_evidence = (
                    "unmet",
                    f"目标作者「{display}」本人记录为 {pos}，不是第一作者",
                )
            else:
                role_status, role_evidence = (
                    "unknown",
                    "来源未提供目标作者署名位置，留待核验",
                )
    else:
        role_status, role_evidence = (
            "met" if identity_status == "met" else identity_status,
            "未限制作者角色" if identity_status == "met" else "作者身份尚未确认",
        )
    checks.append(
        dict(
            label=_LABELS[role],
            kind="must",
            status=role_status,
            evidence=role_evidence,
        )
    )

    if author_institution:
        if raw is None and item is None:
            inst_status, inst_evidence = (
                "unknown",
                f"未确认目标作者署名记录，无法核对署名机构「{author_institution}」",
            )
        else:
            affiliations = _raw_affiliations(raw or {})
            if item and item.get("affil"):
                affiliations.append(str(item["affil"]))
            affiliations = [a for a in affiliations if str(a or "").strip()]
            if not affiliations:
                inst_status, inst_evidence = (
                    "unknown",
                    f"来源缺少目标作者署名机构，无法核对「{author_institution}」",
                )
            elif _institution_matches(author_institution, affiliations):
                inst_status, inst_evidence = (
                    "met",
                    f"目标作者署名机构「{affiliations[0]}」匹配「{author_institution}」",
                )
            else:
                inst_status, inst_evidence = (
                    "unmet",
                    f"目标作者署名机构「{affiliations[0]}」不匹配「{author_institution}」",
                )
        checks.append(
            dict(
                label=f"署名机构：{author_institution}",
                kind="must",
                status=inst_status,
                evidence=inst_evidence,
            )
        )
    return checks


def _evaluate_coauthor_record(
    raw,
    *,
    primary_ids,
    coauthor_ids,
    coauthor_name: str = "",
) -> dict:
    """Verify the second author by a distinct OpenAlex authorship record."""
    label_name = coauthor_name or "、".join(coauthor_ids)
    label = f"共同作者：{label_name}"
    authorships = (
        raw.get("authorships")
        if isinstance(raw, dict) and isinstance(raw.get("authorships"), list)
        else []
    )
    if not authorships:
        return dict(
            label=label,
            kind="must",
            status="unknown",
            evidence="来源缺少作者署名信息，无法确认共同作者身份",
        )
    primary_indices, coauthor_indices, all_ids = [], [], []
    coauthor_names = []
    for index, auth in enumerate(authorships):
        if not isinstance(auth, dict):
            continue
        author = auth.get("author") if isinstance(auth.get("author"), dict) else {}
        aid = explore_authors.short_openalex_id(author.get("id"), "A").upper()
        if not aid:
            continue
        all_ids.append(aid)
        if aid in primary_ids:
            primary_indices.append(index)
        if aid in coauthor_ids:
            coauthor_indices.append(index)
            display = " ".join(str(author.get("display_name") or "").split())
            if display and display not in coauthor_names:
                coauthor_names.append(display)
    if not coauthor_indices:
        if not all_ids:
            return dict(
                label=label,
                kind="must",
                status="unknown",
                evidence="来源署名缺少 OpenAlex 作者 ID，无法确认共同作者身份",
            )
        return dict(
            label=label,
            kind="must",
            status="unmet",
            evidence=f"署名中的 OpenAlex 作者 ID 不含共同作者 {label_name}",
        )
    distinct = [index for index in coauthor_indices if index not in primary_indices]
    if not distinct:
        return dict(
            label=label,
            kind="must",
            status="unmet",
            evidence="共同作者与主作者为同一署名记录，须为不同作者的真实署名",
        )
    if not primary_indices:
        display = coauthor_names[0] if coauthor_names else label_name
        return dict(
            label=label,
            kind="must",
            status="unknown",
            evidence=f"已找到共同作者「{display}」的署名，但未找到主作者的独立署名记录",
        )
    matched_ids = [
        aid for aid in coauthor_ids if aid in set(all_ids)
    ]
    display = coauthor_names[0] if coauthor_names else label_name
    shown_ids = matched_ids or coauthor_ids
    return dict(
        label=label,
        kind="must",
        status="met",
        evidence=(
            f"共同作者「{display}」在独立署名记录中与主作者同时出现"
            f"（OpenAlex 作者 ID {'、'.join(shown_ids[:3])}）"
        ),
    )


def author_checks_and_status(
    paper: dict,
    raw_work: dict,
    *,
    author_id: str,
    author_ids: list[str] | None = None,
    author_name: str = "",
    role: str = "any",
    author_institution: str = "",
    plan: dict | None = None,
    coauthor_ids: list[str] | None = None,
    coauthor_name: str = "",
) -> tuple[str, list[dict]]:
    """Evaluate identity, role and optional per-paper affiliation restriction.

    With several selected OpenAlex IDs, all evidence is evaluated per single
    authorship record so role from one author and institution from another are
    never mixed.  Any confirmed matching record wins; otherwise an unknown
    record is kept distinct from confirmed ones.
    """
    selected = parse_author_ids(
        author_ids if author_ids is not None else None,
        author_id,
    )
    primary = selected[0]
    coauthor_ids = (
        author_filters.parse_coauthor_ids(list(coauthor_ids), selected)
        if coauthor_ids
        else []
    )
    coauthor_primary = set(selected)
    coauthor_group = set(coauthor_ids)

    def with_coauthor(checks):
        if not coauthor_ids:
            return checks
        return [
            *checks,
            _evaluate_coauthor_record(
                raw_work,
                primary_ids=coauthor_primary,
                coauthor_ids=coauthor_group,
                coauthor_name=coauthor_name,
            ),
        ]

    role = normalize_role(role)
    authorships = (
        raw_work.get("authorships")
        if isinstance(raw_work, dict)
        and isinstance(raw_work.get("authorships"), list)
        else []
    )
    items = paper.get("author_items") or []

    def matching_item(aid: str):
        return next(
            (
                it
                for it in items
                if isinstance(it, dict)
                and explore_authors.short_openalex_id(it.get("id"), "A").upper()
                == aid
            ),
            None,
        )

    evaluated = []
    for auth in authorships:
        if not isinstance(auth, dict):
            continue
        author = auth.get("author") if isinstance(auth.get("author"), dict) else {}
        raw_id = explore_authors.short_openalex_id(
            author.get("id"), "A"
        ).upper()
        if raw_id and raw_id in selected:
            item = matching_item(raw_id)
            checks = _evaluate_author_record(
                raw_id,
                auth,
                item,
                author_name=author_name,
                role=role,
                author_institution=author_institution,
            )
            evaluated.append(checks)

    if not evaluated:
        # Fall back to a normalized author item only when it carries a selected id.
        item = next(
            (
                it
                for aid in selected
                for it in [matching_item(aid)]
                if it is not None
            ),
            None,
        )
        if item is not None:
            aid = explore_authors.short_openalex_id(
                item.get("id"), "A"
            ).upper()
            checks = _evaluate_author_record(
                aid,
                None,
                item,
                author_name=author_name,
                role=role,
                author_institution=author_institution,
            )
            checks = with_coauthor(checks)
            status = (
                "confirmed"
                if all(c["status"] == "met" for c in checks)
                else "unknown"
            )
            return status, checks

        display = author_name or primary
        other_ids = []
        for auth in authorships:
            if not isinstance(auth, dict):
                continue
            author = auth.get("author") if isinstance(auth.get("author"), dict) else {}
            rid = explore_authors.short_openalex_id(author.get("id"), "A")
            if rid:
                other_ids.append(rid)
        if not authorships:
            identity_status = "unknown"
            evidence = "来源缺少作者署名信息，无法确认目标作者身份"
        elif not other_ids:
            identity_status = "unknown"
            evidence = "来源署名缺少 OpenAlex 作者 ID，无法确认目标作者身份"
        else:
            identity_status = "unmet"
            evidence = f"署名中的 OpenAlex 作者 ID 均不等于目标作者 {primary}"
        checks = [
            dict(
                label=f"作者身份：{display}",
                kind="must",
                status=identity_status,
                evidence=evidence,
            )
        ]
        if role == "corresponding":
            role_status, role_evidence = (
                "unknown",
                "未确认目标作者本人署名记录，无法判断通讯身份",
            )
        elif role == "first":
            role_status, role_evidence = (
                "unknown",
                "未确认目标作者本人署名记录，无法判断第一作者身份",
            )
        else:
            role_status, role_evidence = (
                "met" if identity_status == "met" else identity_status,
                "未限制作者角色" if identity_status == "met" else "作者身份尚未确认",
            )
        checks.append(
            dict(
                label=_LABELS[role],
                kind="must",
                status=role_status,
                evidence=role_evidence,
            )
        )
        if author_institution:
            checks.append(
                dict(
                    label=f"署名机构：{author_institution}",
                    kind="must",
                    status="unknown",
                    evidence=f"未确认目标作者署名记录，无法核对署名机构「{author_institution}」",
                )
            )
        return "unknown", with_coauthor(checks)

    confirmed = [
        checks
        for checks in evaluated
        if all(c["status"] == "met" for c in checks)
    ]
    if confirmed:
        chosen = confirmed[0]
    else:
        no_unmet = [
            checks
            for checks in evaluated
            if not any(c["status"] == "unmet" for c in checks)
        ]
        if no_unmet:
            chosen = max(
                no_unmet,
                key=lambda checks: sum(c["status"] == "met" for c in checks),
            )
        else:
            chosen = min(
                evaluated,
                key=lambda checks: sum(c["status"] == "unmet" for c in checks),
            )
    chosen = with_coauthor(chosen)
    status = (
        "confirmed" if all(c["status"] == "met" for c in chosen) else "unknown"
    )
    return status, chosen


def _resolve_plan(params: dict) -> dict:
    plan = params.get("adaptive_plan")
    if not isinstance(plan, dict):
        raw = params.get("keywords")
        if isinstance(raw, str) and raw.strip().startswith("{"):
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                plan = parsed
    return dict(plan) if isinstance(plan, dict) else {}


def _paper_key(paper: dict) -> str:
    doi = str(paper.get("doi") or "").strip().lower()
    if doi:
        return doi
    title = explore_intent.norm(paper.get("title") or "")
    return "title:" + title if title else ""


def search_author(
    params: dict,
    config=None,
    *,
    cancel=None,
    progress_cb=None,
    resume_state=None,
) -> dict:
    """Fetch one author's OpenAlex works directly, preserving search contract."""
    profile = params.get("author_profile") if isinstance(params, dict) else None
    if isinstance(profile, dict) and profile:
        return _search_author_profile(
            params,
            config,
            cancel=cancel,
            progress_cb=progress_cb,
            resume_state=resume_state,
        )
    openalex.configure(config or {})
    if not openalex._API_KEY and params.get("openalex_api_key"):
        openalex.set_api_key(str(params.get("openalex_api_key") or ""))
    plan = _resolve_plan(params)
    author_id = explore_authors.short_openalex_id(
        params.get("author_id") or plan.get("author_id"), "A"
    ).upper()
    if not author_id:
        raise ValueError("缺少已确认的 OpenAlex 作者 ID")
    raw_author_ids = params.get("author_ids")
    if raw_author_ids is None and isinstance(plan, dict):
        raw_author_ids = plan.get("author_ids")
    author_ids = parse_author_ids(raw_author_ids, author_id)
    author_id = author_ids[0]
    author_name = (
        str(params.get("author_name") or plan.get("author_name") or "").strip()
    )
    role = normalize_role(
        params.get("author_role") or params.get("role") or plan.get("role") or "any"
    )
    # Institution in the plan is for recognizing the person; only an explicit
    # create-time author_institution restricts per-paper affiliations.
    author_institution = str(params.get("author_institution") or "").strip()
    start, end = (int(params.get(k) or 0) for k in ("year_from", "year_to"))
    if any(y and not 1000 <= y <= 9999 for y in (start, end)) or (
        start and end and start > end
    ):
        raise ValueError("请检查年份范围")
    kind = str(params.get("type") or plan.get("type") or "").strip().lower()
    if kind not in ("", "article", "review"):
        raise ValueError("无效文献类型")

    def option(key, default=None):
        if key in params and params.get(key) is not None:
            return params.get(key)
        if isinstance(plan, dict) and plan.get(key) is not None:
            return plan.get(key)
        return default

    author_topic = author_filters.parse_topic(option("author_topic", ""))
    coauthor_ids = author_filters.parse_coauthor_ids(
        option("coauthor_ids", []), author_ids
    )
    coauthor_name = author_filters.parse_coauthor_name(option("coauthor_name", ""))
    if coauthor_name and not coauthor_ids:
        raise ValueError("共同作者需要提供已确认的 OpenAlex 作者 ID")
    author_cas = author_filters.parse_cas(option("author_cas", []))
    author_jcr = author_filters.parse_jcr(option("author_jcr", []))
    requested_local = bool(option("local_embedding", False))
    if requested_local and not author_topic:
        raise ValueError("本地向量排序仅支持已填写作者主题的检索")
    topic_spec = (
        author_filters.translate_topic(author_topic) if author_topic else None
    )
    local_embedding = requested_local if author_topic else False
    embedding_model = ""
    if author_topic:
        from core.explore_embeddings import MODEL, MODELS
        embedding_model = str(option("embedding_model", "") or MODEL)
        if embedding_model not in MODELS:
            raise ValueError("请选择支持的本地模型")
    metadata_filters = author_filters.prepare_metadata_filters({
        "journal_scope": option("journal_scope"),
        "author_cas": author_cas,
        "author_jcr": author_jcr,
        "db_path": params.get("db_path") or params.get("_db_path"),
    })
    sort_preference = str(option("sort_preference", "") or "").strip().lower()
    if sort_preference not in ("latest", "recent", "relevance", "classic"):
        sort_preference = (
            "recent" if option("prefer_recent", False) else "relevance"
        )
    prefer_recent = bool(option("prefer_recent", False)) or (
        sort_preference in ("latest", "recent")
    )
    topic_params = {
        "query": topic_spec["query"] if topic_spec else "",
        "local_embedding": local_embedding,
        "embedding_model": embedding_model,
        "sort_preference": sort_preference,
        "prefer_recent": prefer_recent,
    }
    limit = max(0, int(params.get("limit") or 0))
    pause_every = max(0, int(params.get("pause_every") or 0))
    saved_cursors = (resume_state or {}).get("cursors") or {}
    saved = saved_cursors.get("openalex-author") or {}
    cursor = str(saved.get("cursor") or "*") or "*"
    page = int(saved.get("page") or 1)
    existing_keys = set((resume_state or {}).get("existing_keys") or ())
    seen_keys = set(existing_keys)
    seen_works: set[str] = set()
    papers: list[dict] = []
    warnings: list[str] = []
    for message in [
        *(metadata_filters.get("warnings") or []),
        *((topic_spec or {}).get("warnings") or []),
    ]:
        if message and message not in warnings:
            warnings.append(message)
    applied = ["author_id"]
    if role != "any":
        applied.append("role")
    if author_institution:
        applied.append("author_institution")
    if coauthor_ids:
        applied.append("coauthor")
    if topic_spec:
        applied.append("author_topic")
    if start or end:
        applied.append("year")
    if kind:
        applied.append("type")
    if metadata_filters.get("journal_scope"):
        applied.append("journal_scope")
    if author_cas:
        applied.append("author_cas")
    if author_jcr:
        applied.append("author_jcr")
    if local_embedding:
        applied.append("local_embedding")
    filter_status = {
        "applied": applied,
        "author_id": author_id,
        "author_ids": list(author_ids),
        "author_name": author_name,
        "role": role,
        "author_institution": author_institution,
        "coauthor_ids": list(coauthor_ids),
        "coauthor_name": coauthor_name,
        "year_from": start,
        "year_to": end,
        "type": kind,
        "journal_scope": params.get("journal_scope") or None,
        "author_cas": list(author_cas),
        "author_jcr": list(author_jcr),
        "author_topic": author_topic,
        "topic_query": topic_spec["query"] if topic_spec else "",
        "topic_concepts": (
            list(topic_spec["concepts"]) if topic_spec else []
        ),
        "local_embedding": local_embedding,
        "embedding_model": embedding_model if local_embedding else "",
        "scanned": 0,
        "returned": 0,
        "matched": 0,
        "topic_ranking": None,
        "excluded": {
            "retracted_or_invalid": 0,
            "year": 0,
            "type": 0,
            "duplicate": 0,
            "author_checks": 0,
            "coauthor": 0,
            "journal_scope": 0,
            "author_cas": 0,
            "author_jcr": 0,
            "topic": 0,
        },
    }
    queries: list[str] = []
    has_more = False
    paused_reason = ""
    per_page = 100 if not limit else max(1, min(100, limit))
    done = False
    first_request = True
    if cancel is not None and cancel.is_set():
        filter_status["returned"] = 0
        filter_status["warnings"] = list(warnings)
        return dict(
            seed={},
            papers=[],
            total=0,
            queries=[],
            warnings=[],
            pagination={
                "openalex-author": {
                    "cursor": cursor,
                    "page": page,
                    "use_cursor": bool(openalex._API_KEY),
                    "done": False,
                }
            },
            has_more=True,
            paused_reason="stopped",
            intent=plan,
            matched=0,
            author_filters=filter_status,
        )
    while not done:
        if cancel is not None and cancel.is_set():
            paused_reason = "stopped"
            has_more = True
            break
        if limit and len(papers) >= limit:
            paused_reason = "limit_reached"
            has_more = False
            done = True
            break
        if pause_every and len(papers) >= pause_every:
            paused_reason = "checkpoint_count"
            has_more = True
            break
        filt = "author.id:" + "|".join(author_ids)
        if start:
            filt += f",from_publication_date:{start}-01-01"
        if end:
            filt += f",to_publication_date:{end}-12-31"
        queries.append(
            f"openalex · 作者论文 · /works filter={filt} "
            f"per-page={per_page} {'cursor=' + cursor if openalex._API_KEY else 'page=' + str(page)}"
        )
        try:
            if len(author_ids) > 1:
                raw_works, meta = openalex.get_author_works_page(
                    author_id,
                    author_ids=author_ids,
                    year_from=start,
                    year_to=end,
                    cursor=cursor,
                    page=page,
                    per_page=per_page,
                )
            else:
                raw_works, meta = openalex.get_author_works_page(
                    author_id,
                    year_from=start,
                    year_to=end,
                    cursor=cursor,
                    page=page,
                    per_page=per_page,
                )
        except Exception as exc:
            error = openalex._redact(str(exc))
            if first_request and not papers:
                raise ValueError(f"OpenAlex 作者论文请求失败：{error}") from None
            warnings.append(
                f"OpenAlex 作者论文第 {page} 页请求失败：{error}；"
                f"当前结果仅覆盖已成功获取的 {len(papers)} 篇"
            )
            has_more = False
            break
        first_request = False
        raw_works = raw_works if isinstance(raw_works, list) else []
        page_candidates = []
        page_aborted = False
        for raw in raw_works:
            if cancel is not None and cancel.is_set():
                paused_reason = "stopped"
                has_more = True
                page_aborted = True
                break
            filter_status["scanned"] += 1
            if not isinstance(raw, dict) or raw.get("is_retracted"):
                filter_status["excluded"]["retracted_or_invalid"] += 1
                continue
            paper = explore_search._paper("openalex", raw)
            if not paper.get("title") or explore_identity.excluded(paper):
                filter_status["excluded"]["retracted_or_invalid"] += 1
                continue
            year = int(paper.get("year") or 0)
            if start and (not year or year < start):
                filter_status["excluded"]["year"] += 1
                continue
            if end and (not year or year > end):
                filter_status["excluded"]["year"] += 1
                continue
            if kind and str(raw.get("type") or "").strip().lower() != kind:
                filter_status["excluded"]["type"] += 1
                continue
            key = _paper_key(paper)
            raw_work_id = explore_authors.short_openalex_id(
                raw.get("id"), "W"
            ).upper()
            if not key or key in seen_keys:
                filter_status["excluded"]["duplicate"] += 1
                continue
            if raw_work_id and raw_work_id in seen_works:
                filter_status["excluded"]["duplicate"] += 1
                continue
            paper["author_items"] = explore_authors.from_openalex_authorships(
                raw.get("authorships")
            )
            status, checks = author_checks_and_status(
                paper,
                raw,
                author_id=author_id,
                author_ids=author_ids if len(author_ids) > 1 else None,
                author_name=author_name,
                role=role,
                author_institution=author_institution,
                plan=plan,
                coauthor_ids=coauthor_ids or None,
                coauthor_name=coauthor_name,
            )
            if any(c.get("status") == "unmet" for c in checks):
                coauthor_failed = any(
                    str(c.get("label") or "").startswith("共同作者")
                    and c.get("status") == "unmet"
                    for c in checks
                )
                filter_status["excluded"][
                    "coauthor" if coauthor_failed else "author_checks"
                ] += 1
                continue
            rejected = author_filters.metadata_rejection(paper, metadata_filters)
            if rejected:
                filter_status["excluded"][rejected] += 1
                continue
            paper["author_status"] = status
            paper["agent_checks"] = checks
            paper["sources"] = ["openalex"]
            if topic_spec:
                seen_keys.add(key)
                if raw_work_id:
                    seen_works.add(raw_work_id)
                page_candidates.append(paper)
                continue
            seen_keys.add(key)
            if raw_work_id:
                seen_works.add(raw_work_id)
            papers.append(paper)
            if limit and len(papers) >= limit:
                break
        if topic_spec and page_candidates and not paused_reason and not (
            cancel is not None and cancel.is_set()
        ):
            kept, topic_meta = author_filters.apply_topic_filter(
                page_candidates, topic_spec, topic_params, cancel=cancel
            )
            if cancel is not None and cancel.is_set():
                paused_reason = "stopped"
                has_more = True
                break
            filter_status["excluded"]["topic"] += len(page_candidates) - len(kept)
            filter_status["topic_ranking"] = topic_meta
            if (
                topic_meta.get("requested_local")
                and topic_meta.get("fallback_reason")
            ):
                message = (
                    "本地向量排序不可用，已使用基础主题匹配："
                    + str(topic_meta["fallback_reason"])
                )
                if message not in warnings:
                    warnings.append(message)
            for paper in kept:
                if limit and len(papers) >= limit:
                    break
                papers.append(paper)
        elif topic_spec and page_candidates and not paused_reason:
            filter_status["excluded"]["topic"] += len(page_candidates)
        if page_aborted:
            # Cancelled mid-page: keep the current cursor so continuation
            # re-fetches this page instead of skipping its remaining works.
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
                progress_cb(
                    meta.get("raw_count", len(raw_works)),
                    len(papers),
                    "openalex",
                    bool(next_cursor),
                )
            except Exception:
                pass
        if paused_reason:
            break
        if limit and len(papers) >= limit:
            paused_reason = "limit_reached"
            has_more = False
            done = True
            break
        if not next_cursor or meta.get("complete"):
            has_more = False
            done = True
            break
        if pause_every and len(papers) >= pause_every:
            paused_reason = "checkpoint_count"
            has_more = True
            break
        has_more = True
        page = page + 1
        continue
    if done:
        paused_reason = paused_reason if paused_reason == "limit_reached" else ""
    pagination = {
        "openalex-author": {
            "cursor": cursor,
            "page": page,
            "use_cursor": bool(openalex._API_KEY),
            "done": bool(done and not has_more),
        }
    }
    filter_status["returned"] = len(papers)
    filter_status["matched"] = len(papers)
    filter_status["has_more"] = bool(has_more and not done)
    filter_status["warnings"] = list(warnings)
    result = dict(
        seed={},
        papers=papers,
        total=len(papers),
        queries=queries,
        warnings=warnings,
        pagination=pagination,
        has_more=bool(has_more and not done),
        paused_reason=paused_reason,
        intent=plan,
        matched=len(papers),
        author_filters=filter_status,
    )
    return result


def _search_author_profile(
    params: dict,
    config=None,
    *,
    cancel=None,
    progress_cb=None,
    resume_state=None,
) -> dict:
    """Profile-evidence author search with multi-route recall and per-paper checks."""
    from core import author_evidence, author_recall

    openalex.configure(config or {})
    if not openalex._API_KEY and params.get("openalex_api_key"):
        openalex.set_api_key(str(params.get("openalex_api_key") or ""))
    plan = _resolve_plan(params)
    ctx = author_evidence.build_context(params.get("author_profile"), params)
    profile = ctx["profile"]
    author_id = explore_authors.short_openalex_id(
        params.get("author_id") or plan.get("author_id"), "A"
    ).upper()
    raw_author_ids = params.get("author_ids")
    if raw_author_ids is None and isinstance(plan, dict):
        raw_author_ids = plan.get("author_ids")
    if raw_author_ids:
        primary = author_id or (ctx["param_ids"][0] if ctx["param_ids"] else "")
        if not primary:
            raise ValueError("缺少已确认的 OpenAlex 作者 ID")
        author_ids = parse_author_ids(raw_author_ids, primary)
        author_id = author_ids[0]
    else:
        author_ids = list(ctx["param_ids"])
        if author_id and author_id not in author_ids:
            author_ids.insert(0, author_id)
    author_name = (
        str(params.get("author_name") or plan.get("author_name") or profile.get("name") or "").strip()
    )
    role = normalize_role(
        params.get("author_role") or params.get("role") or plan.get("role") or "any"
    )
    author_institution = str(params.get("author_institution") or "").strip()
    start, end = (int(params.get(k) or 0) for k in ("year_from", "year_to"))
    if any(y and not 1000 <= y <= 9999 for y in (start, end)) or (
        start and end and start > end
    ):
        raise ValueError("请检查年份范围")
    kind = str(params.get("type") or plan.get("type") or "").strip().lower()
    if kind not in ("", "article", "review"):
        raise ValueError("无效文献类型")

    def option(key, default=None):
        if key in params and params.get(key) is not None:
            return params.get(key)
        if isinstance(plan, dict) and plan.get(key) is not None:
            return plan.get(key)
        return default

    author_topic = author_filters.parse_topic(option("author_topic", ""))
    coauthor_ids = author_filters.parse_coauthor_ids(
        option("coauthor_ids", []), author_ids or ctx["target_ids"]
    )
    coauthor_name = author_filters.parse_coauthor_name(option("coauthor_name", ""))
    if coauthor_name and not coauthor_ids:
        raise ValueError("共同作者需要提供已确认的 OpenAlex 作者 ID")
    author_cas = author_filters.parse_cas(option("author_cas", []))
    author_jcr = author_filters.parse_jcr(option("author_jcr", []))
    requested_local = bool(option("local_embedding", False))
    if requested_local and not author_topic:
        raise ValueError("本地向量排序仅支持已填写作者主题的检索")
    topic_spec = (
        author_filters.translate_topic(author_topic) if author_topic else None
    )
    local_embedding = requested_local if author_topic else False
    embedding_model = ""
    if author_topic:
        from core.explore_embeddings import MODEL, MODELS
        embedding_model = str(option("embedding_model", "") or MODEL)
        if embedding_model not in MODELS:
            raise ValueError("请选择支持的本地模型")
    metadata_filters = author_filters.prepare_metadata_filters({
        "journal_scope": option("journal_scope"),
        "author_cas": author_cas,
        "author_jcr": author_jcr,
        "db_path": params.get("db_path") or params.get("_db_path"),
    })
    sort_preference = str(option("sort_preference", "") or "").strip().lower()
    if sort_preference not in ("latest", "recent", "relevance", "classic"):
        sort_preference = (
            "recent" if option("prefer_recent", False) else "relevance"
        )
    prefer_recent = bool(option("prefer_recent", False)) or (
        sort_preference in ("latest", "recent")
    )
    topic_params = {
        "query": topic_spec["query"] if topic_spec else "",
        "local_embedding": local_embedding,
        "embedding_model": embedding_model,
        "sort_preference": sort_preference,
        "prefer_recent": prefer_recent,
    }
    limit = max(0, int(params.get("limit") or 0))
    decisions = params.get("_author_decisions")
    if not isinstance(decisions, dict):
        decisions = {}

    recall = author_recall.collect(
        params, config, ctx,
        cancel=cancel, progress_cb=progress_cb,
        resume_state=resume_state, plan=plan,
    )
    if recall.get("main_error") and not recall["candidates"] and not ctx["verified_references"]:
        raise ValueError(f"OpenAlex 作者论文请求失败：{recall['main_error']}")
    warnings = list(recall.get("warnings") or [])
    for message in [
        *(metadata_filters.get("warnings") or []),
        *((topic_spec or {}).get("warnings") or []),
        *(profile.get("warnings") or []),
    ]:
        if message and message not in warnings:
            warnings.append(message)
    if not ctx["enhanced"]:
        weak_hint = "档案缺少增强资料，仅依据姓名/ID 的弱证据结果标为待核实，请补充主页或代表作"
        if weak_hint not in warnings:
            warnings.append(weak_hint)
    applied = ["author_id", "author_profile"]
    if role != "any":
        applied.append("role")
    if author_institution:
        applied.append("author_institution")
    if coauthor_ids:
        applied.append("coauthor")
    if topic_spec:
        applied.append("author_topic")
    if start or end:
        applied.append("year")
    if kind:
        applied.append("type")
    if metadata_filters.get("journal_scope"):
        applied.append("journal_scope")
    if author_cas:
        applied.append("author_cas")
    if author_jcr:
        applied.append("author_jcr")
    if local_embedding:
        applied.append("local_embedding")
    if params.get("use_scopus"):
        applied.append("scopus")
    filter_status = {
        "applied": applied,
        "author_id": author_id,
        "author_ids": list(author_ids),
        "author_name": author_name,
        "role": role,
        "author_institution": author_institution,
        "coauthor_ids": list(coauthor_ids),
        "coauthor_name": coauthor_name,
        "year_from": start,
        "year_to": end,
        "type": kind,
        "journal_scope": params.get("journal_scope") or None,
        "author_cas": list(author_cas),
        "author_jcr": list(author_jcr),
        "author_topic": author_topic,
        "topic_query": topic_spec["query"] if topic_spec else "",
        "topic_concepts": list(topic_spec["concepts"]) if topic_spec else [],
        "local_embedding": local_embedding,
        "embedding_model": embedding_model if local_embedding else "",
        "scanned": 0,
        "returned": 0,
        "matched": 0,
        "topic_ranking": None,
        "excluded": {
            "retracted_or_invalid": 0,
            "year": 0,
            "type": 0,
            "duplicate": 0,
            "author_checks": 0,
            "coauthor": 0,
            "journal_scope": 0,
            "author_cas": 0,
            "author_jcr": 0,
            "topic": 0,
        },
    }
    if cancel is not None and cancel.is_set():
        pagination = recall.get("pagination") or {
            "openalex-author": {
                "cursor": "*", "page": 1,
                "use_cursor": bool(openalex._API_KEY), "done": False,
            }
        }
        filter_status["warnings"] = list(warnings)
        return dict(
            seed={}, papers=[], total=0, queries=list(recall.get("queries") or []),
            warnings=warnings, pagination=pagination, has_more=True,
            paused_reason="stopped", intent=plan, matched=0,
            author_filters=filter_status,
        )

    retained: list[dict] = []
    for cand in recall["candidates"]:
        raw = cand.get("raw")
        paper = cand["paper"]
        filter_status["scanned"] += 1
        if isinstance(raw, dict) and raw.get("is_retracted"):
            filter_status["excluded"]["retracted_or_invalid"] += 1
            continue
        if not paper.get("title") or explore_identity.excluded(paper):
            filter_status["excluded"]["retracted_or_invalid"] += 1
            continue
        year = int(paper.get("year") or 0)
        if start and (not year or year < start):
            filter_status["excluded"]["year"] += 1
            continue
        if end and (not year or year > end):
            filter_status["excluded"]["year"] += 1
            continue
        if kind:
            raw_type = (
                str(raw.get("type") or "").strip().lower()
                if isinstance(raw, dict) else str(paper.get("type") or "").strip().lower()
            )
            if raw_type != kind:
                filter_status["excluded"]["type"] += 1
                continue
        result = author_evidence.classify_identity(
            paper, raw, ctx,
            ref=cand.get("ref"), routes=cand.get("routes"),
            decisions=decisions, role=role,
            author_institution=author_institution,
            coauthor_ids=coauthor_ids, coauthor_name=coauthor_name,
        )
        identity = result["identity"]
        checks = result["checks"]
        # Hard author checks: unmet excludes; unknown downgrades confirmed/likely.
        role_label = {"first": "第一作者", "corresponding": "通讯作者"}.get(role, "作者角色")
        hard_unmet = False
        for check in checks:
            label = str(check.get("label") or "")
            status = check.get("status")
            if label.startswith("作者身份："):
                continue
            if role == "any" and label == "作者角色":
                continue
            if status == "unmet":
                if label.startswith("共同作者"):
                    filter_status["excluded"]["coauthor"] += 1
                else:
                    filter_status["excluded"]["author_checks"] += 1
                hard_unmet = True
                break
            if (
                status == "unknown"
                and not identity.get("manual")
                and identity["status"] in ("confirmed", "likely")
                and (
                    (role != "any" and label == role_label)
                    or label.startswith("署名机构：")
                    or label.startswith("共同作者")
                )
            ):
                identity["status"] = "review"
                reason = f"硬条件未证实：{label}"
                if reason not in identity["reasons"]:
                    identity["reasons"].append(reason)
        if hard_unmet:
            continue
        rejected = author_filters.metadata_rejection(paper, metadata_filters)
        if rejected:
            filter_status["excluded"][rejected] += 1
            continue
        paper["author_identity"] = identity
        paper["author_status"] = "confirmed" if identity["status"] == "confirmed" else "unknown"
        paper["agent_checks"] = checks
        if not paper.get("author_items"):
            paper["author_items"] = explore_authors.from_names(paper.get("authors") or "")
        retained.append(paper)

    if topic_spec and retained:
        kept, topic_meta = author_filters.apply_topic_filter(
            retained, topic_spec, topic_params, cancel=cancel
        )
        if cancel is not None and cancel.is_set():
            # Preserve partial deterministic results without topic pruning.
            kept = []
            topic_meta = {}
        filter_status["excluded"]["topic"] += len(retained) - len(kept)
        if topic_meta:
            filter_status["topic_ranking"] = topic_meta
            if topic_meta.get("requested_local") and topic_meta.get("fallback_reason"):
                message = (
                    "本地向量排序不可用，已使用基础主题匹配："
                    + str(topic_meta["fallback_reason"])
                )
                if message not in warnings:
                    warnings.append(message)
        retained = kept

    priority = {"confirmed": 0, "likely": 1, "review": 2, "excluded": 3}
    indexed = list(enumerate(retained))
    indexed.sort(key=lambda entry: (
        priority.get((entry[1].get("author_identity") or {}).get("status"), 2),
        entry[0],
    ))
    ordered = [paper for _idx, paper in indexed]
    truncated_by_limit = False
    if limit and len(ordered) > limit:
        ordered = ordered[:limit]
        truncated_by_limit = True
    papers = ordered
    paused_reason = str(recall.get("paused_reason") or "")
    has_more = bool(recall.get("has_more"))
    if truncated_by_limit and not paused_reason:
        paused_reason = "limit_reached"
        has_more = False

    counts = {"confirmed": 0, "likely": 0, "review": 0, "excluded": 0}
    matched_refs: set[str] = set()
    for paper in papers:
        identity = paper.get("author_identity") or {}
        status = identity.get("status")
        if status in counts:
            counts[status] += 1
        ref = author_evidence.find_reference(paper, ctx)
        if ref and ref.get("status") == "verified" and status in ("confirmed", "likely"):
            matched_refs.add(ref.get("doi") or "title:" + author_evidence._title_key(ref.get("title")))
    route_names = [r.get("name") for r in recall.get("routes") or [] if isinstance(r, dict)]
    routes_overview = []
    for name in route_names:
        if not name:
            continue
        count = sum(
            1 for p in papers
            if name in ((p.get("author_identity") or {}).get("routes") or [])
        )
        entry = {"name": name, "count": count}
        if entry not in routes_overview:
            routes_overview.append(entry)
    identity_warnings = list(warnings)
    if not ctx["enhanced"]:
        hint = "档案缺少增强资料，仅依据姓名/ID 的弱证据，请补充主页或代表作"
        if hint not in identity_warnings:
            identity_warnings.append(hint)
    filter_status["identity"] = {
        "counts": counts,
        "reference_total": len(ctx["verified_references"]),
        "reference_matched": len(matched_refs),
        "routes": routes_overview,
        "warnings": identity_warnings,
    }
    pagination = recall.get("pagination") or {}
    if "openalex-author" not in pagination:
        pagination["openalex-author"] = {
            "cursor": "*", "page": 1,
            "use_cursor": bool(openalex._API_KEY),
            "done": bool(not has_more),
        }
    filter_status["returned"] = len(papers)
    filter_status["matched"] = len(papers)
    filter_status["has_more"] = bool(has_more)
    filter_status["warnings"] = list(warnings)
    return dict(
        seed={},
        papers=papers,
        total=len(papers),
        queries=list(recall.get("queries") or []),
        warnings=warnings,
        pagination=pagination,
        has_more=bool(has_more),
        paused_reason=paused_reason,
        intent=plan,
        matched=len(papers),
        author_filters=filter_status,
    )


def author_plan(params: dict, author_id: str, author_name: str = "") -> dict:
    """Build a persistable plan for a direct author selection."""
    aid = explore_authors.short_openalex_id(author_id, "A").upper()
    raw_ids = params.get("author_ids")
    author_ids = parse_author_ids(raw_ids, aid) if raw_ids is not None else [aid]
    aid = author_ids[0]
    name = str(author_name or "").strip()
    role = normalize_role(params.get("author_role") or params.get("role") or "any")
    institution = str(
        params.get("author_institution") or params.get("institution") or ""
    ).strip()
    topic = author_filters.parse_topic(params.get("author_topic"))
    if topic:
        # Validate unknown Chinese terms synchronously before the caller stores
        # or runs the exploration; never defer this to a background failure.
        author_filters.translate_topic(topic)
    coauthor_ids = author_filters.parse_coauthor_ids(
        params.get("coauthor_ids"), author_ids
    )
    coauthor_name = author_filters.parse_coauthor_name(params.get("coauthor_name"))
    if coauthor_name and not coauthor_ids:
        raise ValueError("共同作者需要提供已确认的 OpenAlex 作者 ID")
    author_cas = author_filters.parse_cas(params.get("author_cas"))
    author_jcr = author_filters.parse_jcr(params.get("author_jcr"))
    local_embedding = bool(params.get("local_embedding")) if topic else False
    embedding_model = ""
    if topic:
        from core.explore_embeddings import MODEL, MODELS
        embedding_model = str(params.get("embedding_model") or MODEL)
        if embedding_model not in MODELS:
            raise ValueError("请选择支持的本地模型")
    sort_preference = str(params.get("sort_preference") or "").strip().lower()
    if sort_preference not in ("latest", "recent", "relevance", "classic"):
        sort_preference = (
            "recent" if params.get("prefer_recent") else "relevance"
        )
    plan = {
        "queries": [name or aid],
        "concepts": [],
        "exclude": [],
        "year_from": int(params.get("year_from") or 0),
        "year_to": int(params.get("year_to") or 0),
        "type": str(params.get("type") or ""),
        "cas": [],
        "jcr": [],
        "scu": [],
        "top": False,
        "limit": int(params.get("limit") or 0),
        "deep": bool(params.get("deep")),
        "note": "",
        "criteria": [],
        "author_name": name,
        "institution": institution,
        "role": role,
        "author_id": aid,
        "author_topic": topic,
        "coauthor_ids": coauthor_ids,
        "coauthor_name": coauthor_name,
        "author_cas": author_cas,
        "author_jcr": author_jcr,
        "journal_scope": params.get("journal_scope") or None,
        "local_embedding": local_embedding,
        "embedding_model": embedding_model if local_embedding else "",
        "sort_preference": sort_preference,
        "prefer_recent": bool(params.get("prefer_recent"))
        or sort_preference in ("latest", "recent"),
        "model": "",
    }
    if len(author_ids) > 1:
        plan["author_ids"] = author_ids
    return plan
