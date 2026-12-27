"""Versioned searches. Only explicitly saved results enter the daily article store."""

import base64
import copy
import json
import logging
import re
import secrets
import sqlite3
import threading
import inspect
import time
from collections import deque
from contextlib import closing, contextmanager
from datetime import datetime, timedelta

from core import author_filters, author_search, explore_abstracts, explore_ai, explore_read, explore_intent, explore_search, explore_scope, explore_agent, explore_translations, explore_identity
from core.paper_identity import doi_key
from core import journal_links
from utils.explore_ranks import resolver as journal_resolver
from core import explore_candidates, explore_prescreen, explore_scholars
from core.db import open_database, article_index
from core.library_membership import promote

log = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS explorations(
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, params TEXT NOT NULL,
 created TEXT, updated TEXT, version INTEGER DEFAULT 0, status TEXT, error TEXT DEFAULT '',
 starred INTEGER DEFAULT 0, archived INTEGER DEFAULT 0, interval INTEGER DEFAULT 0,
 due TEXT, keywords TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS explore_versions(
 eid INTEGER REFERENCES explorations(id) ON DELETE CASCADE, version INTEGER,
 created TEXT, count INTEGER, added INTEGER, info TEXT, PRIMARY KEY(eid,version));
CREATE TABLE IF NOT EXISTS explore_hits(
 eid INTEGER, version INTEGER, key TEXT, rank INTEGER, paper TEXT, ai TEXT DEFAULT '{}',
 PRIMARY KEY(eid,version,key),
 FOREIGN KEY(eid,version) REFERENCES explore_versions(eid,version) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS explore_hit_key ON explore_hits(key);
CREATE INDEX IF NOT EXISTS explore_article_doi_nocase ON articles(doi COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS explore_answers(
 eid INTEGER, version INTEGER, created TEXT, question TEXT, answer TEXT, model TEXT, selection TEXT,
 FOREIGN KEY(eid,version) REFERENCES explore_versions(eid,version) ON DELETE CASCADE);
"""


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def stamp(days=0):
    return (datetime.now() + timedelta(days=days)).isoformat(timespec="seconds")


def _validate_adaptive(raw):
    if not isinstance(raw, dict):
        raise ValueError("检索计划格式无效")
    result = explore_intent.validate_adaptive(copy.deepcopy(raw))
    if not isinstance(result, dict):
        raise ValueError("检索计划格式无效")
    return result


def _adaptive_has_criteria(plan):
    criteria = plan.get("criteria") if isinstance(plan, dict) else None
    if not isinstance(criteria, list):
        return False
    return any(
        isinstance(item, dict)
        and (str(item.get("label") or "").strip() or item.get("terms"))
        for item in criteria
    )


def _adaptive_plan(config, query):
    rule = explore_intent.plan(config, query, adaptive=True)
    if not isinstance(rule, dict):
        raise ValueError("检索计划格式无效")
    return _validate_adaptive(rule)


def _author_discovery_module():
    """Lazy import so a missing optional author-discovery module is harmless."""
    try:
        from core import author_discovery
    except ImportError:
        return None
    return author_discovery


def _author_profile_module():
    try:
        from core import author_profile
    except ImportError:
        return None
    return author_profile


_IDENTITY_STATUSES = ("confirmed", "likely", "review", "excluded")
PROFILE_TOKEN_TTL = 1800
PROFILE_TOKEN_MAX = 128
PROFILE_TOKEN_PER_MINUTE = 60


def _clean_text_field(value, limit):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("字段须为文本")
    return " ".join(value.split())[:limit]


def _validate_profile_payload(data, *, allow_url_only=False):
    if not isinstance(data, dict):
        raise ValueError("参数格式错误")

    def text(key, limit, *, required=False, multiline=False):
        raw = data.get(key)
        if raw is None:
            raw = ""
        if not isinstance(raw, str):
            raise ValueError(f"{key} 须为文本")
        value = raw.strip() if multiline else " ".join(raw.split())
        if required and not value:
            raise ValueError("请输入作者姓名")
        if len(value) > limit:
            raise ValueError(f"{key} 内容过长")
        return value

    raw_doi = data.get("doi")
    if raw_doi is None:
        doi = ""
    elif isinstance(raw_doi, str):
        doi = raw_doi.strip()
    elif isinstance(raw_doi, list) and all(isinstance(x, str) for x in raw_doi):
        doi = "\n".join(x.strip() for x in raw_doi if x.strip())
    else:
        raise ValueError("doi 须为文本")
    if len(doi) > 20000:
        raise ValueError("doi 内容过长")
    fetch = data.get("fetch_homepage", False)
    if type(fetch) is not bool:
        raise ValueError("fetch_homepage 参数必须为布尔值")
    ai = data.get("profile_ai", False)
    if type(ai) is not bool:
        raise ValueError("profile_ai 参数必须为布尔值")
    return {
        "query": text("query", 300, required=not allow_url_only),
        "institution": text("institution", 200),
        "department": text("department", 200),
        "coauthor": text("coauthor", 200),
        "doi": doi,
        "profile_text": text("profile_text", 100000, multiline=True),
        "homepage": text("homepage", 1000),
        "fetch_homepage": fetch,
        "profile_ai": ai,
    }


def _profile_name_variants(profile):
    if not isinstance(profile, dict):
        return []
    out = []
    for raw in [profile.get("name"), *(profile.get("aliases") or [])]:
        if not isinstance(raw, str):
            continue
        value = " ".join(raw.split())
        if value and value not in out:
            out.append(value)
    return out


def _name_matches_profile(name, profile):
    text = " ".join(str(name or "").split())
    if not text:
        return False
    variants = _profile_name_variants(profile)
    if not variants:
        return False
    from core import explore_authors

    norm = explore_authors.normalize_name(text)
    for variant in variants:
        other = explore_authors.normalize_name(variant)
        if norm and other and norm == other:
            return True
        if explore_authors.name_matches(variant, text) or explore_authors.name_matches(text, variant):
            return True
    return False


def _profile_target_ids(profile):
    out = []
    if not isinstance(profile, dict):
        return out
    for ref in profile.get("references") or []:
        if not isinstance(ref, dict) or ref.get("status") != "verified":
            continue
        for raw in ref.get("author_ids") or []:
            aid = str(raw or "").strip().upper()
            if re.fullmatch(r"A\d+", aid) and aid not in out:
                out.append(aid)
    return out


def _normalize_author_id_safe(raw):
    text = str(raw or "").strip().upper()
    if text.startswith("HTTPS://OPENALEX.ORG/"):
        text = text.rsplit("/", 1)[-1]
    return text if re.fullmatch(r"A\d+", text) else ""


def _validate_profile_identity(profile, *, author_id="", author_ids=None, names=()):
    target_ids = _profile_target_ids(profile)
    selected = []
    for raw in [author_id, *(author_ids or [])]:
        aid = _normalize_author_id_safe(raw)
        if aid and aid not in selected:
            selected.append(aid)
    if target_ids and selected and not (set(target_ids) & set(selected)):
        raise ValueError("作者档案与所选作者身份不一致")
    if not target_ids and names:
        clean_names = [str(n or "").strip() for n in names if str(n or "").strip()]
        if clean_names and not any(_name_matches_profile(n, profile) for n in clean_names):
            raise ValueError("作者档案与当前作者不匹配")
    return True


def _selected_profile(profile, ids, requested):
    """Scope a copy, never the reusable homepage token or another exploration."""
    if not profile:
        return profile
    chosen = set(ids)
    if not profile.get("selected_ids_only") and not (
        requested and (len(chosen) > 1 or set(_profile_target_ids(profile)) - chosen)
    ):
        return profile
    refs = []
    for ref in profile.get("references") or []:
        linked = [aid for aid in ref.get("author_ids") or [] if aid in chosen]
        if linked:
            refs.append({**ref, "author_ids": linked})
    return {**profile, "selected_ids_only": True, "references": refs}


def _sync_identity_checks(paper):
    identity = paper.get("author_identity") or {}
    status = identity.get("status")
    if not status:
        return
    check_status = {"confirmed": "met", "excluded": "unmet"}.get(status, "unknown")
    for check in paper.get("agent_checks") or []:
        if not isinstance(check, dict):
            continue
        label = str(check.get("label") or "")
        if label.startswith("作者身份："):
            check["status"] = check_status
            reasons = list(identity.get("reasons") or [])
            if identity.get("manual"):
                reasons.reverse()
            check["evidence"] = "，".join(reasons + list(identity.get("conflicts") or []))[:600]
        elif label == "作者角色":
            check["status"] = check_status
            check["evidence"] = {"confirmed": "未限制作者角色", "excluded": "作者身份已排除"}.get(
                status, "作者身份尚未确认")


def _normalize_identity(paper, *, default_review=False):
    ident = paper.get("author_identity") if isinstance(paper, dict) else None
    if isinstance(ident, dict) and str(ident.get("status") or "").lower() in _IDENTITY_STATUSES:
        out = dict(ident)
        out["status"] = str(out.get("status")).lower()
        for field in ("reasons", "conflicts", "routes"):
            values = out.get(field)
            if isinstance(values, list):
                cleaned = []
                for raw in values:
                    text = " ".join(str(raw or "").split())[:500]
                    if text and text not in cleaned:
                        cleaned.append(text)
                out[field] = cleaned
            else:
                out[field] = []
        out["manual"] = bool(out.get("manual"))
        paper["author_identity"] = out
        paper["author_status"] = "confirmed" if out["status"] == "confirmed" else "unknown"
        _sync_identity_checks(paper)
        return out
    if default_review:
        out = {
            "status": "review",
            "reasons": ["缺少作者身份判定证据"],
            "conflicts": [],
            "routes": [],
            "manual": False,
        }
        paper["author_identity"] = out
        paper["author_status"] = "unknown"
        return out
    return None


def _paper_decision_key(paper, fallback=""):
    doi = doi_key(paper.get("doi")) if isinstance(paper, dict) else ""
    if doi:
        return doi.lower()
    if isinstance(paper, dict):
        key = paper.get("key") or explore_prescreen.candidate_key(paper)
        if key:
            return str(key).lower()
    return str(fallback or "").lower()


def _apply_manual_identity(paper, decision):
    ident = paper.get("author_identity") if isinstance(paper.get("author_identity"), dict) else {}
    out = dict(ident)
    out["status"] = "confirmed" if decision == "confirmed" else "excluded"
    reasons = [r for r in out.get("reasons") or []
               if r not in ("用户手动确认作者身份", "用户手动排除作者身份", "已由用户手动确认", "已由用户手动排除")]
    reason = "用户手动确认作者身份" if decision == "confirmed" else "用户手动排除作者身份"
    if reason not in reasons:
        reasons.append(reason)
    out["reasons"] = reasons
    out["conflicts"] = list(out.get("conflicts") or [])
    out["routes"] = list(out.get("routes") or [])
    out["manual"] = True
    paper["author_identity"] = out
    paper["author_status"] = "confirmed" if decision == "confirmed" else "unknown"
    _sync_identity_checks(paper)
    return out


def _auto_identity_from(ident):
    out = dict(ident) if isinstance(ident, dict) else {}
    auto = str(out.get("automatic_status") or "").strip().lower()
    if auto in _IDENTITY_STATUSES:
        out["status"] = auto
    out["manual"] = False
    out["reasons"] = [
        r for r in (out.get("reasons") or [])
        if "手动" not in str(r)
    ]
    return out


def _prepare_author_result(result, params, decisions=None):
    if not isinstance(result, dict):
        return result
    papers = result.get("papers") if isinstance(result.get("papers"), list) else []
    profile = params.get("author_profile") if isinstance(params, dict) else None
    decisions = decisions if isinstance(decisions, dict) else {}
    for paper in papers:
        if not isinstance(paper, dict):
            continue
        ident = _normalize_identity(paper, default_review=bool(profile))
        if ident is None:
            continue
        key = _paper_decision_key(paper)
        decision = decisions.get(key) or decisions.get(key.lower()) if key else None
        if decision in ("confirmed", "excluded"):
            if "_author_auto_baseline" not in paper:
                auto_ident = _auto_identity_from(ident)
                paper["_author_auto_baseline"] = {
                    "had_identity": True,
                    "identity": auto_ident,
                    "author_status": (
                        "confirmed"
                        if auto_ident.get("status") == "confirmed"
                        else "unknown"
                    ),
                }
            _apply_manual_identity(paper, decision)
    if profile:
        if not isinstance(result.get("author_filters"), dict):
            result["author_filters"] = {}
        incoming = result["author_filters"].get("identity")
        result["author_filters"]["identity"] = _identity_summary(
            papers,
            profile=profile,
            incoming=incoming if isinstance(incoming, dict) else None,
        )
    return result


def _identity_summary(papers, *, profile=None, previous=None, incoming=None):
    counts = {name: 0 for name in _IDENTITY_STATUSES}
    route_counts = {}
    route_order = []
    any_identity = False
    for paper in papers or []:
        if not isinstance(paper, dict):
            continue
        ident = paper.get("author_identity")
        if not isinstance(ident, dict):
            continue
        status = str(ident.get("status") or "").strip().lower()
        if status not in counts:
            continue
        any_identity = True
        counts[status] += 1
        for raw in ident.get("routes") or []:
            name = " ".join(str(raw or "").split())
            if not name:
                continue
            if name not in route_counts:
                route_order.append(name)
                route_counts[name] = 0
            route_counts[name] += 1
    prev = previous if isinstance(previous, dict) else {}
    inc = incoming if isinstance(incoming, dict) else {}
    if not any_identity and isinstance(inc.get("counts"), dict):
        for name in _IDENTITY_STATUSES:
            try:
                counts[name] = max(0, int(inc["counts"].get(name) or 0))
            except (TypeError, ValueError):
                counts[name] = 0
    ref_total = 0
    for source in (inc, prev):
        try:
            ref_total = max(ref_total, int(source.get("reference_total") or 0))
        except (TypeError, ValueError):
            pass
    ref_matched = 0
    for source in (prev, inc):
        try:
            ref_matched = max(ref_matched, int(source.get("reference_matched") or 0))
        except (TypeError, ValueError):
            pass
    if isinstance(profile, dict) and isinstance(profile.get("references"), list) and profile["references"]:
        ref_keys = set()
        for ref in profile["references"]:
            if not isinstance(ref, dict) or ref.get("status") != "verified":
                continue
            d = doi_key(ref.get("doi")) if ref.get("doi") else ""
            t = " ".join(str(ref.get("title") or "").lower().split())
            if d:
                ref_keys.add(("doi", d))
            elif t:
                ref_keys.add(("title", t))
        paper_keys = set()
        for paper in papers or []:
            if not isinstance(paper, dict):
                continue
            ident = paper.get("author_identity")
            if isinstance(ident, dict) and ident.get("status") not in ("confirmed", "likely"):
                continue
            d = doi_key(paper.get("doi")) if paper.get("doi") else ""
            t = " ".join(str(paper.get("title") or "").lower().split())
            if d:
                paper_keys.add(("doi", d))
            if t:
                paper_keys.add(("title", t))
        ref_total = len(ref_keys)
        ref_matched = len(ref_keys & paper_keys)
    if ref_total > 0:
        ref_matched = min(ref_matched, ref_total)
    else:
        ref_matched = 0
    routes = [
        {"name": name, "count": int(route_counts[name])}
        for name in route_order
        if route_counts[name] > 0
    ]
    if not routes:
        seen = {}
        order = []
        for source in (prev, inc):
            for item in source.get("routes") or []:
                if not isinstance(item, dict):
                    continue
                name = " ".join(str(item.get("name") or "").split())[:200]
                if not name:
                    continue
                try:
                    count = max(0, int(item.get("count") or 0))
                except (TypeError, ValueError):
                    count = 0
                if count <= 0:
                    continue
                if name not in seen:
                    order.append(name)
                    seen[name] = 0
                seen[name] = max(seen[name], count)
        routes = [{"name": name, "count": seen[name]} for name in order]
    warnings = []
    for source in (prev, inc):
        for raw in source.get("warnings") or []:
            text = " ".join(str(raw or "").split())[:500]
            if text and text not in warnings:
                warnings.append(text)
    return {
        "counts": counts,
        "reference_total": int(ref_total),
        "reference_matched": int(ref_matched),
        "routes": routes,
        "warnings": warnings,
    }


def _local_author_intent(query):
    module = _author_discovery_module()
    parser = getattr(module, "parse_intent", None) if module else None
    if not callable(parser):
        return None
    try:
        intent = parser(query)
    except Exception:
        return None
    return intent if isinstance(intent, dict) else None


_AUTHOR_QUERY_CUES = (
    "论文", "文章", "作者", "教授", "老师", "博士", "课题组", "团队",
    "发表", "通讯", "第一作者", "合作", "指导", "学生",
    "author", "professor", "prof", "dr", "phd", "publication",
    "publications", "paper", "papers", "researcher", "scholar",
    "corresponding", "first author", "coauthor", "co-author",
)


def _high_confidence_author_intent(query, intent):
    """Conservative check for a pure author request before blocking topics.

    The local parser is deliberately recall-oriented, so a bare Chinese phrase
    such as "中文描述" can yield a name-like fragment.  Only block when the
    intent also carries a clear author cue, identity token, constraint, or an
    exact/word-bounded name match.
    """
    if not isinstance(intent, dict) or intent.get("is_author") is not True:
        return False
    authors = intent.get("authors")
    if not isinstance(authors, list) or not authors:
        return False
    names = []
    for entry in authors:
        if not isinstance(entry, dict):
            continue
        name = " ".join(str(entry.get("name") or "").split())
        if name:
            names.append(name)
    if not names:
        return False
    text = " ".join(str(query or "").split())
    if not text:
        return False
    lower = text.casefold()
    if re.search(r"(?i)\borcid\b|https?://(?:www\.)?openalex\.org/", text):
        return True
    if re.search(r"(?i)\bA\d{3,}\b", text) or re.search(
        r"\b\d{4}-\d{4}-\d{4}-\d{3}[\dXx]\b", text
    ):
        return True
    if any(cue in lower for cue in _AUTHOR_QUERY_CUES):
        return True
    if str(intent.get("role") or "any").strip().lower() not in ("", "any"):
        return True
    if any(
        intent.get(key) not in (None, "", [], 0)
        for key in ("year_from", "year_to", "cas", "jcr", "type")
    ):
        return True
    if any(
        isinstance(entry, dict)
        and (
            str(entry.get("institution") or "").strip()
            or str(entry.get("department") or "").strip()
        )
        for entry in authors
    ):
        return True
    for name in names:
        normalized = " ".join(name.casefold().split())
        if not normalized:
            continue
        if normalized == lower:
            return True
        if normalized not in lower:
            continue
        if re.search(r"[a-z0-9]", normalized):
            if re.search(
                r"(?<![a-z0-9])" + re.escape(normalized) + r"(?![a-z0-9])",
                lower,
            ):
                return True
        elif normalized in lower.split() or len(names) >= 2:
            return True
    return False


def _resolve_author_ids(params, rule, author_id):
    raw_ids = params.get("author_ids")
    if raw_ids is None and isinstance(rule, dict):
        raw_ids = rule.get("author_ids")
    return author_search.parse_author_ids(raw_ids, author_id)


def params_for(data, *, validate_adaptive=True):
    mode = data.get("mode")
    query = str(data.get("query") or "").strip()
    if mode not in ("keyword", "research", "similar", "sentence") or not query or len(query) > 3000:
        raise ValueError("请输入有效的检索内容（最多 3000 字）")
    adaptive_raw = data.get("adaptive_plan")
    if adaptive_raw is not None and not isinstance(adaptive_raw, dict):
        raise ValueError("检索计划格式无效")
    if adaptive_raw is not None and mode != "sentence":
        raise ValueError("自适应检索计划仅支持一句话找文献模式")
    raw_author_id = str(data.get("author_id") or "").strip().upper()
    if raw_author_id and not re.fullmatch(r"A\d+", raw_author_id):
        raise ValueError("请选择有效的 OpenAlex 作者")
    if raw_author_id and mode != "sentence":
        raise ValueError("作者直达检索仅支持一句话找文献模式")
    raw_author_ids = data.get("author_ids")
    if (
        raw_author_ids is None
        and isinstance(adaptive_raw, dict)
        and adaptive_raw.get("author_ids") is not None
    ):
        raw_author_ids = adaptive_raw.get("author_ids")
    if raw_author_ids is not None:
        if not raw_author_id:
            raise ValueError("缺少已确认的 OpenAlex 作者 ID")
        author_ids = author_search.parse_author_ids(raw_author_ids, raw_author_id)
    else:
        author_ids = [raw_author_id] if raw_author_id else []
    raw_author_role = data.get("author_role")
    if raw_author_role in (None, ""):
        raw_author_role = data.get("role")
    author_role = str(raw_author_role or "any").strip().lower()
    if author_role not in ("any", "first", "corresponding"):
        raise ValueError("作者角色须为 any、first 或 corresponding")
    author_name = " ".join(str(data.get("author_name") or "").split())[:200]
    author_institution = " ".join(
        str(data.get("author_institution") or "").split()
    )[:200]
    author_topic = author_filters.parse_topic(data.get("author_topic"))
    coauthor_ids = author_filters.parse_coauthor_ids(
        data.get("coauthor_ids"), author_ids
    )
    coauthor_name = author_filters.parse_coauthor_name(data.get("coauthor_name"))
    if coauthor_name and not coauthor_ids:
        raise ValueError("共同作者需要提供已确认的 OpenAlex 作者 ID")
    author_cas = author_filters.parse_cas(data.get("author_cas"))
    author_jcr = author_filters.parse_jcr(data.get("author_jcr"))
    if author_topic:
        # Validate Chinese topic translation synchronously so create/update
        # fail before any exploration row is inserted or run in background.
        author_filters.translate_topic(author_topic)
    if (
        author_topic
        or coauthor_ids
        or coauthor_name
        or author_cas
        or author_jcr
    ) and not raw_author_id:
        raise ValueError("作者主题、共同作者和作者分区条件仅支持已确认作者的直达检索")
    force_topic = data.get("force_topic", False)
    if "force_topic" in data and type(force_topic) is not bool:
        raise ValueError("force_topic 参数必须为布尔值")
    raw_evidence = data.get("author_evidence", False)
    if "author_evidence" in data and type(raw_evidence) is not bool:
        raise ValueError("author_evidence 参数必须为布尔值")
    author_evidence = raw_evidence is True
    if author_evidence and not raw_author_id:
        raise ValueError("请先选择并确认作者身份后再启用作者证据检索")
    identity_values = {}
    for field in ("identity_institution", "identity_department", "identity_coauthor"):
        raw = data.get(field)
        if raw is None:
            identity_values[field] = ""
        elif not isinstance(raw, str):
            raise ValueError(f"{field} 须为文本")
        else:
            identity_values[field] = " ".join(raw.split())[:200]
    raw_use_scopus = data.get("use_scopus", False)
    if "use_scopus" in data and type(raw_use_scopus) is not bool:
        raise ValueError("use_scopus 参数必须为布尔值")
    use_scopus = raw_use_scopus is True
    author_profile = None
    if data.get("author_profile") is not None:
        if not isinstance(data.get("author_profile"), dict):
            raise ValueError("作者档案格式无效")
        author_profile = explore_scholars.sanitize_profile(data.get("author_profile"))
    sources = data.get("sources", ["openalex", "crossref"])
    if (
        not isinstance(sources, list)
        or not sources
        or any(not isinstance(x, str) for x in sources)
        or not set(sources) <= set(explore_scope.ALL_SOURCES)
    ):
        raise ValueError("请选择数据来源")
    if mode == "similar" and not any(
        x in explore_scope.LEGACY_SOURCES for x in sources
    ):
        raise ValueError(
            "请至少选择 OpenAlex、Crossref 或 Semantic Scholar 中的一项来识别种子论文"
        )
    deep = data.get("deep", False)
    if type(deep) is not bool:
        raise ValueError("deep 参数必须为布尔值")
    agent = data.get("agent", False)
    if type(agent) is not bool:
        raise ValueError("agent 参数必须为布尔值")
    if agent and mode != "sentence":
        raise ValueError("智能体模式仅支持一句话找文献")
    if agent and raw_author_id:
        raise ValueError("作者直达检索无需智能体，请关闭智能体模式")
    options = {name: data.get(name, False) for name in ("local_embedding", "openalex_semantic")}
    if any(type(v) is not bool for v in options.values()):
        raise ValueError("初筛选项必须为布尔值")
    topic_sentence = mode == "sentence" and not agent and not raw_author_id
    author_topic_sentence = (
        mode == "sentence"
        and not agent
        and bool(raw_author_id)
        and bool(author_topic)
    )
    if options["openalex_semantic"] and not agent:
        raise ValueError("在线语义检索仅支持智能体主题探索")
    if options["local_embedding"] and not (
        agent or topic_sentence or author_topic_sentence
    ):
        raise ValueError("本地向量排序仅支持一句话找文献主题探索")
    if options["openalex_semantic"] and "openalex" not in sources:
        raise ValueError("在线语义检索需要选中 OpenAlex")
    prefer_recent = data.get("prefer_recent", False)
    if type(prefer_recent) is not bool:
        raise ValueError("prefer_recent 参数必须为布尔值")
    mode_pref = data.get("sort_preference") or ("recent" if prefer_recent else "relevance")
    if mode_pref not in ("latest", "recent", "relevance", "classic"):
        raise ValueError("无效的检索排序偏好")
    if "prefer_recent" in data and prefer_recent != (mode_pref in ("latest", "recent")):
        raise ValueError("排序偏好与近年优先开关不一致")
    prefer_recent = mode_pref in ("latest", "recent")
    raw_limit = data.get("limit", 0)
    if raw_limit in (None, ""):
        raw_limit = 0
    if isinstance(raw_limit, bool) or (isinstance(raw_limit, float) and not raw_limit.is_integer()):
        raise ValueError("请检查年份和检索数量")
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        raise ValueError("请检查年份和检索数量") from None
    raw_pause = data.get("pause_every", 500 if limit == 0 else 0)
    if raw_pause in (None, ""):
        raw_pause = 500 if limit == 0 else 0
    if isinstance(raw_pause, bool) or (isinstance(raw_pause, float) and not raw_pause.is_integer()):
        raise ValueError("请检查暂停篇数设置")
    try:
        pause_every = int(raw_pause)
    except (TypeError, ValueError):
        raise ValueError("请检查暂停篇数设置") from None
    raw_secs = data.get("pause_seconds", 120 if pause_every > 0 else 0)
    if raw_secs in (None, ""):
        raw_secs = 120 if pause_every > 0 else 0
    if isinstance(raw_secs, bool) or (isinstance(raw_secs, float) and not raw_secs.is_integer()):
        raise ValueError("请检查暂停时长设置")
    try:
        pause_seconds = int(raw_secs)
    except (TypeError, ValueError):
        raise ValueError("请检查暂停时长设置") from None
    try:
        start, end = (int(data.get(k) or 0) for k in ("year_from", "year_to"))
    except (TypeError, ValueError):
        raise ValueError("请检查年份和检索数量") from None
    if (
        limit < 0
        or pause_every < 0
        or pause_seconds < 0
        or (start and end and start > end)
        or any(y and not 1000 <= y <= 9999 for y in (start, end))
    ):
        raise ValueError("请检查年份和检索数量")
    kind = data.get("type") or ""
    if kind not in ("", "article", "review"):
        raise ValueError("无效文献类型")
    journal_scope = explore_scope.validate_journal_scope(data.get("journal_scope"))
    if journal_scope and set(sources) == {"arxiv"}:
        raise ValueError("arXiv 预印本不适用期刊筛选，请清除期刊范围或选择其他来源")
    plan = _validate_adaptive(adaptive_raw) if adaptive_raw is not None else None
    if raw_author_id and plan is not None:
        if data.get("author_role") in (None, "") and data.get("role") in (None, ""):
            author_role = str(plan.get("role") or "any")
        plan = dict(plan)
        plan["author_id"] = raw_author_id
        if author_name:
            plan["author_name"] = author_name
        elif not plan.get("author_name"):
            plan["author_name"] = ""
        plan["role"] = author_role
        if author_institution:
            plan["institution"] = author_institution
        if len(author_ids) > 1:
            plan["author_ids"] = author_ids
        else:
            plan.pop("author_ids", None)
    if raw_author_id:
        if not author_name and plan:
            author_name = str(plan.get("author_name") or "")
        if not author_name:
            author_name = raw_author_id
    elif plan and not author_name:
        author_name = str(plan.get("author_name") or "").strip()[:200]
    if validate_adaptive and agent and adaptive_raw is not None:
        if author_name and not raw_author_id:
            raise ValueError(
                "请先选择并确认作者身份后再检索，未确认的作者条件不会按关键词检索"
            )
        if not _adaptive_has_criteria(plan):
            raise ValueError(
                "自适应智能体检索计划缺少有效的研究判据，请重新生成计划后再检索"
            )
    result = dict(
        mode=mode,
        query=query,
        focus=str(data.get("focus") or "").strip()[:1000],
        year_from=start,
        year_to=end,
        limit=limit,
        pause_every=pause_every,
        pause_seconds=pause_seconds,
        deep=deep,
        agent=agent,
        prefer_recent=prefer_recent,
        sort_preference=mode_pref,
        reference_year=int(data.get("reference_year") or datetime.now().year) if not validate_adaptive else datetime.now().year,
        journal_scope=journal_scope,
        sources=list(dict.fromkeys(sources)),
        type=kind,
        use_ai=mode == "sentence" or (mode == "research" and data.get("use_ai") is True),
    )
    if agent or topic_sentence or author_topic_sentence:
        from core.explore_embeddings import MODEL, MODELS
        model = data.get("embedding_model", MODEL)
        if model not in MODELS:
            raise ValueError("请选择支持的本地模型")
        result.update(options, embedding_model=model)
        if topic_sentence or author_topic_sentence:
            result["openalex_semantic"] = False
    elif raw_author_id:
        # Direct author lookup keeps local vectors off unless an explicit topic
        # is supplied above.
        result.update(local_embedding=False, openalex_semantic=False)
    if plan is not None:
        result["adaptive_plan"] = plan
    if (
        raw_author_id
        or author_name
        or author_institution
        or author_role != "any"
        or (plan is not None and plan.get("author_name"))
    ):
        result.update(
            author_id=raw_author_id,
            author_name=author_name,
            author_role=author_role,
            author_institution=author_institution,
        )
        if (
            raw_author_id
            or author_topic
            or coauthor_ids
            or coauthor_name
            or author_cas
            or author_jcr
        ):
            result.update(
                author_topic=author_topic,
                coauthor_ids=coauthor_ids,
                coauthor_name=coauthor_name,
                author_cas=author_cas,
                author_jcr=author_jcr,
            )
        if len(author_ids) > 1:
            result["author_ids"] = author_ids
    if author_evidence:
        result.update(
            author_evidence=True,
            identity_institution=identity_values["identity_institution"],
            identity_department=identity_values["identity_department"],
            identity_coauthor=identity_values["identity_coauthor"],
            use_scopus=use_scopus,
        )
    elif "use_scopus" in data:
        result["use_scopus"] = use_scopus
    if author_profile is not None:
        result["author_profile"] = author_profile
    return result


def article_row(db, p):
    return article_index(db, [p]).match(p)[0]


def _topic(item, seed):
    return " ".join(filter(None, [item.get("query"), item.get("focus"), (seed or {}).get("title")]))


def _score_input(p, query):
    return explore_abstracts.digest(dump([query, p.get("title"), p.get("doi"), p.get("year"),
                                          (p.get("abstract") or "").strip()]))


def _related_hits(db, keys, eid):
    titles, others = {}, {}
    for i in range(0, len(keys), 500):
        chunk = keys[i:i+500]
        marks = ",".join("?" for _ in chunk)
        for r in db.execute(
            f"""SELECT key,json_extract(paper,'$.title'),ai FROM explore_hits
                WHERE key IN ({marks}) AND ai!='{{}}' AND length(json_extract(ai,'$.title_zh'))>0
                ORDER BY rowid DESC""", chunk
        ):
            titles.setdefault((r[0], r[1]), json.loads(r[2]))
        for key, name in db.execute(
            f"""SELECT DISTINCT h.key,e.name FROM explorations e JOIN explore_hits h ON e.id=h.eid
                WHERE h.key IN ({marks}) AND h.eid!=? ORDER BY h.eid""", [*chunk, eid]
        ):
            others.setdefault(key, []).append(name)
    return titles, others


def _insert_hits(db, eid, version, papers, query):
    keys = list(papers)
    previous = {}
    for i in range(0, len(keys), 500):
        chunk = keys[i:i+500]
        marks = ",".join("?" for _ in chunk)
        for key, ai in db.execute(
            f"""SELECT key,ai FROM explore_hits WHERE eid=? AND key IN ({marks})
                AND ai!='{{}}' ORDER BY version DESC""", [eid, *chunk]
        ):
            previous.setdefault(key, json.loads(ai))
    originals, _ = explore_abstracts.preload(db, list(previous))
    for key, p in papers.items():
        ai = previous.get(key, {})
        evidence = p
        if not p.get("abstract") and key in originals:
            evidence = dict(p, abstract=originals[key]["original"])
        # Legacy results without an input signature stay with their original version.
        if ai.get("_score_input") != _score_input(evidence, query):
            ai = {}
        db.execute("INSERT INTO explore_hits VALUES(?,?,?,?,?,?)",
                   (eid, version, key, p["rank"], dump(p), dump(ai)))


def _invoke_search(fn, *args, **kwargs):
    """Adapt optional progress hooks before starting a potentially expensive call."""
    target = getattr(fn, "side_effect", None)
    sig = inspect.signature(target if callable(target) else fn)
    if not any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
        for key in ("cancel", "progress_cb"):
            if key not in sig.parameters:
                kwargs.pop(key, None)
    sig.bind(*args, **kwargs)
    return fn(*args, **kwargs)


def _ordinary_topic(params, author_id="", rule=None):
    return (
        params.get("mode") == "sentence"
        and params.get("agent") is not True
        and not author_id
        and isinstance(rule, dict)
    )


def _ordinary_search_params(params, config=None):
    result = dict(params)
    result["_prescreen"] = True
    # Controlled quality tie-break only; ordinary retrieval never opens the
    # agent-only impact/citation lanes (see explore_recall._streams).
    result["_ordinary_quality"] = True
    # Read only the server task snapshot, never an override from a request.
    options = (config or {}).get("exploration")
    options = options if isinstance(options, dict) else {}
    result["_early_recent"] = options.get("early_recent_recall") is not False
    result["_age_weight"] = .04 if options.get("recent_score_experiment") is True else 0.0
    result.setdefault("local_embedding", False)
    return result


def _ordinary_policy(params):
    mode = params.get("sort_preference") or (
        "recent" if params.get("prefer_recent") else "relevance"
    )
    return dict(
        version=3,
        year=int(params.get("reference_year") or datetime.now().year),
        recall_version=2 if params.get("_early_recent", True) else 1,
        recent_score_cap=.04 if params.get("_age_weight") == .04 else 0.0,
        mode=mode,
        prefer_recent=bool(params.get("prefer_recent")),
    )


def _ordinary_frozen_policy(meta, fallback):
    source = meta.get("policy") if isinstance(meta.get("policy"), dict) else meta
    if not any(k in source for k in (
        "recall_version", "recent_score_cap", "year", "mode"
    )):
        return dict(fallback)
    return dict(
        version=source.get("version", fallback.get("version", 3)),
        year=int(source.get("year") or fallback.get("year") or datetime.now().year),
        recall_version=int(source.get("recall_version") or fallback.get("recall_version", 1)),
        recent_score_cap=(
            .04 if source.get("recent_score_cap", fallback.get("recent_score_cap")) == .04
            else 0.0
        ),
        mode=source.get("mode") or fallback.get("mode") or "relevance",
        prefer_recent=bool(source.get(
            "prefer_recent",
            source.get("mode") in ("recent", "latest")
            if source.get("mode") else fallback.get("prefer_recent"),
        )),
    )


def _apply_ordinary_policy(params, policy):
    params["_early_recent"] = policy.get("recall_version", 2) == 2
    params["_age_weight"] = .04 if policy.get("recent_score_cap") == .04 else 0.0
    if policy.get("year"):
        params["reference_year"] = int(policy["year"])
    mode = policy.get("mode")
    if mode in ("latest", "recent", "relevance", "classic"):
        params["sort_preference"] = mode
        params["prefer_recent"] = mode in ("latest", "recent")


def _ordinary_identity_record(paper):
    fields = ("doi", "title", "year", "journal", "authors", "url", "type", "openalex_id")
    return {
        key: paper.get(key) for key in fields
        if paper.get(key) not in (None, "", [], {})
    }


def _ordinary_track_identities(state, candidates=(), eligible=()):
    """Maintain server-only dedup identities for all candidates and eligible papers."""
    records = list(state.get("identities") or [])
    records.extend(
        _ordinary_identity_record(p) for p in (candidates or ())
        if explore_prescreen.candidate_key(p)
    )
    aliases = explore_prescreen.title_aliases(records) if records else {}
    by_key = {}
    for record in records:
        key = explore_prescreen.candidate_key(record)
        if not key:
            continue
        key = aliases.get(key, key) or key
        current = by_key.get(key)
        if current is None:
            by_key[key] = record
        else:
            merged = dict(current)
            for field, value in record.items():
                if value not in (None, "", [], {}) and not merged.get(field):
                    merged[field] = value
            if record.get("doi") and not current.get("doi"):
                merged["doi"] = record["doi"]
            by_key[key] = merged
    state["identities"] = list(by_key.values())

    def canonical(key):
        return aliases.get(key, key) or key

    eligible_keys = {
        canonical(key) for key in (state.get("eligible_keys") or []) if key
    }
    for paper in eligible or ():
        key = explore_prescreen.candidate_key(paper)
        if key:
            eligible_keys.add(canonical(key))
    state["eligible_keys"] = sorted(eligible_keys)
    return state


def _ordinary_known_keys(state):
    keys = set()
    for record in state.get("identities") or []:
        key = explore_prescreen.candidate_key(record)
        if key:
            keys.add(key)
    return keys


def _ordinary_ranking_meta(meta, *, eligible, selected, limit, policy=None, **extra):
    result = dict(meta)
    result.update(
        eligible=int(eligible),
        selected=int(selected),
        limit=int(limit),
    )
    if policy:
        for key in ("version", "year", "recall_version", "recent_score_cap",
                    "prefer_recent"):
            if key in policy:
                result[key] = policy[key]
        if "mode" in policy:
            result["sort_preference"] = policy["mode"]
        result["policy"] = dict(policy)
    result.update(extra)
    return result


def _merge_origins(current, incoming):
    merged, seen = [], set()
    for origin in [*(current or []), *(incoming or [])]:
        if not isinstance(origin, dict):
            continue
        marker = json.dumps(origin, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if marker not in seen:
            seen.add(marker)
            merged.append(origin)
    return merged


class Explorer:
    def __init__(self, ctx):
        self.ctx = ctx
        self.slots = threading.BoundedSemaphore(3)
        self.library_lock = threading.Lock()
        self.runs_lock = threading.Lock()
        self.active_runs = {}
        self.stopped = threading.Event()
        from core.author_workflow import Jobs
        self.author_jobs = Jobs(self)
        self._profile_lock = threading.Lock()
        self._profile_tokens = {}
        self._profile_issue_times = deque()
        self.abstracts = explore_abstracts.AbstractJobs(self)
        self.readings = explore_read.ReadJobs(self)
        self.translations = explore_translations.TranslationJobs(self)
        self.readonly = bool((ctx.config.get("web") or {}).get("readonly"))
        if self.readonly:
            with self.connection() as db:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"explorations", "explore_candidates", "explore_recall_state",
                        "explore_translations", "explore_readings"} <= tables:
                    raise ValueError("只读模式缺少探索表，请先以可写模式升级数据库")
            return
        with self.connection() as db:
            if db.execute(
                """SELECT count(*) FROM sqlite_master
                   WHERE name IN ('explore_readings','explore_translations','explore_article_doi_nocase',
                    'explore_candidates','explore_recall_state','explore_scholars',
                    'explore_scholar_watches','explore_author_decisions',
                    'explore_author_baselines')"""
            ).fetchone()[0] < 9:
                ctx.db._backup_before_migration(db)
            db.executescript(
                SCHEMA
                + explore_candidates.SCHEMA
                + explore_abstracts.SCHEMA
                + explore_read.SCHEMA
                + explore_translations.SCHEMA
                + explore_scholars.SCHEMA
            )
            if not getattr(ctx, "recover", True):
                return
            db.execute("""UPDATE explorations SET status='error',error='服务重启，请重新检索'
                       WHERE status='running'""")
            db.execute(
                """UPDATE explore_translations SET status='interrupted',
                error='服务已重启，任务已中断，可重试' WHERE status='running'"""
            )

    @contextmanager
    def connection(self):
        with closing(open_database(self.ctx.db_path, readonly=self.readonly, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db

    def _search_author(self, params, config, **options):
        from core import author_metadata
        with author_metadata.use(self.author_jobs.store.session(cancel=options.get("cancel"))):
            return author_search.search_author(params, config, **options)

    def _prune_profile_tokens(self, now):
        expired = [
            key for key, entry in self._profile_tokens.items()
            if float(entry.get("expires") or 0) <= now
        ]
        for key in expired:
            self._profile_tokens.pop(key, None)
        while len(self._profile_tokens) > PROFILE_TOKEN_MAX:
            oldest = min(
                self._profile_tokens,
                key=lambda k: float(self._profile_tokens[k].get("created") or 0),
            )
            self._profile_tokens.pop(oldest, None)

    def _issue_profile_token(self, profile, query):
        now = time.time()
        with self._profile_lock:
            self._prune_profile_tokens(now)
            while self._profile_issue_times and now - self._profile_issue_times[0] > 60:
                self._profile_issue_times.popleft()
            if len(self._profile_issue_times) >= PROFILE_TOKEN_PER_MINUTE:
                raise ValueError("作者档案解析过于频繁，请稍后再试")
            token = secrets.token_urlsafe(24)
            variants = _profile_name_variants(profile)
            bound_query = " ".join(str(query or "").split())
            if bound_query and bound_query not in variants:
                variants.append(bound_query)
            self._profile_tokens[token] = {
                "profile": copy.deepcopy(profile),
                "query": bound_query,
                "names": variants,
                "created": now,
                "expires": now + PROFILE_TOKEN_TTL,
            }
            self._profile_issue_times.append(now)
            return token

    def _resolve_profile_token(
        self, token, *, query="", author_name="", author_id="", author_ids=None,
        names=(),
    ):
        if not isinstance(token, str) or not token.strip() or len(token.strip()) > 200:
            raise ValueError("作者档案令牌无效")
        token = token.strip()
        now = time.time()
        with self._profile_lock:
            self._prune_profile_tokens(now)
            entry = self._profile_tokens.get(token)
            if not entry:
                raise ValueError("作者档案令牌无效")
            profile = copy.deepcopy(entry.get("profile") or {})
            bound = list(entry.get("names") or [])
        if bound:
            variants_profile = {"name": bound[0], "aliases": bound[1:]}
            requested = []
            if author_name:
                requested = [author_name]
            elif names:
                requested = [str(n) for n in names if str(n or "").strip()]
            elif query:
                requested = [query]
            if requested and not any(
                _name_matches_profile(name, variants_profile) for name in requested
            ):
                raise ValueError("作者档案令牌与当前作者不匹配")
        profile = explore_scholars.sanitize_profile(profile)
        if author_id or author_ids:
            _validate_profile_identity(
                profile, author_id=author_id, author_ids=author_ids, names=(),
            )
        return profile

    def _resolve_profile_context(
        self, db, data, *, query="", author_name="", author_id="", author_ids=None,
        names=(), basic=None,
    ):
        token = data.get("profile_token")
        if token not in (None, ""):
            profile = self._resolve_profile_token(
                token, query=query, author_name=author_name,
                author_id=author_id, author_ids=author_ids, names=names,
            )
            return profile, True
        scholar_id = data.get("profile_scholar_id")
        if scholar_id not in (None, ""):
            scholar = explore_scholars.get_scholar(db, scholar_id)
            if not scholar:
                raise ValueError("找不到要复用的学者档案")
            sid = _normalize_author_id_safe(scholar.get("id"))
            allowed = {sid, *[
                _normalize_author_id_safe(x) for x in scholar.get("author_ids") or []
            ]}
            if author_id and _normalize_author_id_safe(author_id) not in allowed:
                raise ValueError("复用的学者档案与本次主作者身份不一致")
            raw_profile = scholar.get("author_profile")
            if isinstance(raw_profile, dict):
                profile = explore_scholars.sanitize_profile(raw_profile)
            else:
                profile = explore_scholars.basic_profile(
                    scholar.get("name") or "",
                    scholar.get("institution") or scholar.get("affiliation") or "",
                    scholar.get("department") or "",
                    (scholar.get("coauthors") or [""])[0] if scholar.get("coauthors") else "",
                    aliases=[scholar.get("alias")] if scholar.get("alias") else [],
                    orcids=[scholar.get("orcid")] if scholar.get("orcid") else [],
                    homepage=scholar.get("homepage") or "",
                )
            _validate_profile_identity(
                profile, author_id=author_id, author_ids=author_ids,
                names=() if _profile_target_ids(profile) else names,
            )
            return profile, True
        profile_eid = data.get("profile_eid")
        if profile_eid not in (None, ""):
            try:
                peid = int(profile_eid)
            except (TypeError, ValueError):
                raise ValueError("探索编号无效") from None
            if peid <= 0:
                raise ValueError("探索编号无效")
            item = self.item(db, peid)
            item_ids = [item.get("author_id"), *(item.get("author_ids") or [])]
            item_ids = [x for x in (_normalize_author_id_safe(v) for v in item_ids) if x]
            if author_id and item_ids and _normalize_author_id_safe(author_id) not in item_ids:
                raise ValueError("复用的探索档案与本次主作者身份不一致")
            raw_profile = item.get("author_profile")
            if not isinstance(raw_profile, dict):
                raise ValueError("该探索没有可复用的作者档案")
            profile = explore_scholars.sanitize_profile(raw_profile)
            _validate_profile_identity(
                profile, author_id=author_id, author_ids=author_ids,
                names=() if _profile_target_ids(profile) else names,
            )
            return profile, True
        if basic is not None:
            profile = explore_scholars.basic_profile(**basic)
            return profile, True
        return None, False

    def schedule(self):
        while not self.stopped.wait(60):
            if self.ctx.config.get("web", {}).get("readonly"):
                continue
            try:
                with self.connection() as db:
                    ids = [
                        r[0]
                        for r in db.execute(
                            """SELECT id FROM explorations WHERE
                        interval>0 AND archived=0 AND due<=? AND status!='running'
                        AND coalesce(json_extract(params,'$.agent'),0)=0
                        ORDER BY due LIMIT 3""",
                            (stamp(),),
                        )
                    ]
                for eid in ids:
                    self.launch({}, eid, automatic=True)
            except ValueError:
                continue
            except Exception:
                log.error("文献探索定时检查失败")

    @staticmethod
    def item(db, eid):
        row = db.execute(
            """SELECT e.*,coalesce(v.count,0) AS count,coalesce(v.added,0) AS added
            FROM explorations e LEFT JOIN explore_versions v ON e.id=v.eid AND e.version=v.version
            WHERE e.id=?""",
            (eid,),
        ).fetchone()
        if not row:
            raise ValueError("找不到探索记录")
        item = dict(row)
        item.update(json.loads(item.pop("params")))
        for k in ("starred", "archived"):
            item[k] = bool(item[k])
        return item

    def highlights(self, date):
        """Surface newly discovered hits without enrolling them in the daily pipeline."""
        day = datetime.strptime(date, "%Y-%m-%d").date().isoformat()
        with self.connection() as db:
            rows = db.execute(
                """SELECT e.id,e.name,v.version,h.rank,h.paper,e.params
                FROM explorations e JOIN explore_versions v ON v.eid=e.id
                JOIN explore_hits h ON h.eid=v.eid AND h.version=v.version
                WHERE e.archived=0 AND e.interval>0 AND v.version>1 AND substr(v.created,1,10)=?
                ORDER BY v.created DESC,h.rank""",
                (day,),
            )
            hits = []
            for row in rows:
                threshold = json.loads(row["params"]).get("highlight")
                if threshold is None:
                    continue
                p = json.loads(row["paper"])
                identity = p.get("author_identity")
                if isinstance(identity, dict) and str(identity.get("status") or "") not in ("confirmed", "likely"):
                    continue
                if p["new"] and p["score"] >= threshold:
                    hits.append(
                        dict(
                            id=row["id"],
                            name=row["name"],
                            version=row["version"],
                            rank=row["rank"],
                            title=p["title"],
                            score=p["score"],
                        )
                    )
            return {"items": hits}

    def candidate_page(self, eid, version, **filters):
        with self.connection() as db:
            db.execute("BEGIN")
            return explore_candidates.page(db, eid, version, **filters)

    def read(self, eid=0, version=0):
        from integrations import elsevier

        model = explore_ai.model_name(self.ctx.config)
        scopus_available = bool(elsevier.api_key(self.ctx.config))
        with self.connection() as db:
            db.execute("BEGIN")
            if not eid:
                items = []
                for r in db.execute(
                    "SELECT id FROM explorations ORDER BY starred DESC,updated DESC,id DESC"
                ):
                    it = self.item(db, r[0])
                    counts = db.execute(
                        """SELECT count(CASE WHEN a.in_library=1 AND a.library_removed_at IS NULL THEN 1 END),
                               count(nullif(a.zotero_key,'')) FROM explore_hits h
                        JOIN articles a ON a.doi=h.key COLLATE NOCASE OR
                          (substr(h.key,1,6)='title:' AND a.id=(
                              SELECT min(x.id) FROM articles x WHERE x.title_hash=substr(h.key,7)
                              HAVING count(*)=1))
                        WHERE h.eid=? AND h.version=?""",
                        (it["id"], it["version"]),
                    ).fetchone()
                    it.update(saved_count=counts[0], zotero_count=counts[1])
                    items.append(it)
                return dict(
                    items=items,
                    model=model,
                    scopus_available=scopus_available,
                    prescreen_available=True,
                    translation_jobs=self.translations.list_all(db),
                )
            item = self.item(db, eid)
            version = version or item["version"]
            result = dict(
                item=item,
                model=model,
                scopus_available=scopus_available,
                prescreen_available=True,
                version=version,
                papers=[],
                answers=[],
                versions=[],
                seed={},
                queries=[],
                warnings=[],
                total=0,
                translation_jobs=[],
                has_more=False,
                paused_reason="",
                run_progress=self._run_progress(eid),
            )
            if not version:
                return result
            for row in db.execute(
                "SELECT * FROM explore_versions WHERE eid=? ORDER BY version DESC",
                (eid,),
            ):
                v = dict(row)
                info = json.loads(v.pop("info"))
                if v["version"] == version:
                    result.update(info)
                    if isinstance(result.get("ordinary_ranking"), dict):
                        # Ordinary cursors, fingerprints, dedup identities and pending
                        # papers stay server-side; continuation reloads raw DB info.
                        result.pop("_ordinary_state", None)
                        result.pop("pagination", None)
                    version_created = v["created"]
                    result["abstract_job"] = self.abstracts.status(eid, version)
                result["versions"].append(v)
            if not any(v["version"] == version for v in result["versions"]):
                raise ValueError("该检索版本不存在")
            result["translation_jobs"] = self.translations.list_for_version(
                db, eid, version
            )
            for r in db.execute(
                "SELECT * FROM explore_answers WHERE eid=? AND version=? ORDER BY rowid DESC",
                (eid, version),
            ):
                answer = dict(r)
                answer["keys"] = json.loads(answer.pop("selection"))
                result["answers"].append(answer)
            result["reading"] = self.readings.status(db, eid, version)
            journals = journal_resolver(self.ctx.db_path, db)
            result["scu_available"] = bool(journals.scu)
            hits = [(json.loads(r["paper"]), json.loads(r["ai"])) for r in db.execute(
                "SELECT paper,ai FROM explore_hits WHERE eid=? AND version=? ORDER BY rank",
                (eid, version),
            )]
            journal_links.enrich(db, (p for p, _ in hits))
            journals.prime(p for p, _ in hits)
            if result.get("prescreen"):
                retained = [p for p, _ in hits]
                result["retry_citation"] = explore_agent.retry_action(result, retained)
                year = int(result["prescreen"].get("policy", {}).get("year")
                           or str(version_created)[:4] or datetime.now().year)
                explore_candidates.display_stats(db, eid, version, result, retained, year)
            keys = [p["key"] for p, _ in hits]
            saved = article_index(db, [p for p, _ in hits])
            titles, others = _related_hits(db, keys, eid)
            abstracts = explore_abstracts.preload(db, keys)
            query = _topic(item, result.get("seed"))
            for p, ai in hits:
                explore_abstracts.enrich(db, p, version_created, preloaded=abstracts)
                signature = ai.pop("_score_input", None)
                if signature and signature != _score_input(p, query):
                    ai = {k: v for k, v in ai.items() if k in ("title_zh", "title_time", "title_model")}
                p.update(ai)
                warning = explore_identity.identity_warning(p)
                if warning:
                    p["identity_warning"] = warning
                else:
                    p.pop("identity_warning", None)
                a, _ = saved.match(p)
                if not p.get("title_zh") and a and a["title"] == p["title"] and a["title_zh"]:
                    p.update(title_zh=a["title_zh"], title_model="本地文献库")
                cached = titles.get((p["key"], p["title"]))
                if not p.get("title_zh") and cached:
                    p.update(title_zh=cached["title_zh"],
                             title_model=cached.get("title_model") or cached.get("model"))
                in_library = bool(a and a["in_library"] and a["library_removed_at"] is None)
                p.update(
                    saved=in_library, article_id=a["id"] if in_library else None,
                    zotero=bool(a and a["zotero_key"]), zotero_key=a["zotero_key"] if a else None,
                    others=others.get(p["key"], []),
                )
                p.update(journals.resolve(p))
                result["papers"].append(p)
            profile = result["item"].get("author_profile")
            if isinstance(profile, dict):
                try:
                    profile = explore_scholars.sanitize_profile(profile)
                except ValueError:
                    profile = None
                    result["item"].pop("author_profile", None)
                    result["item"].pop("profile_eid", None)
                    result["item"].pop("profile_scholar_id", None)
                else:
                    result["item"]["author_profile"] = profile
                    if not result["item"].get("profile_eid"):
                        result["item"]["profile_eid"] = eid
            else:
                profile = None
                result["item"].pop("profile_eid", None)
                result["item"].pop("profile_scholar_id", None)
            filters = result.get("author_filters")
            has_identity = any(
                isinstance(p.get("author_identity"), dict) for p in result["papers"]
            )
            if profile or (isinstance(filters, dict) and isinstance(filters.get("identity"), dict)) or has_identity:
                for p in result["papers"]:
                    if isinstance(p.get("author_identity"), dict) or profile:
                        _normalize_identity(p, default_review=bool(profile))
                base = filters.get("identity") if isinstance(filters, dict) else {}
                if not isinstance(base, dict):
                    base = {}
                summary = _identity_summary(
                    result["papers"], profile=profile, previous=base, incoming=base,
                )
                if not isinstance(filters, dict):
                    filters = {}
                    result["author_filters"] = filters
                filters["identity"] = summary
            return result

    def launch(self, data, eid=0, automatic=False):
        if not self.slots.acquire(blocking=False):
            raise ValueError("已有三项检索在运行，请稍后再试")
        try:
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if eid:
                    old = self.item(db, eid)
                    if old["status"] == "running":
                        raise ValueError("检索正在进行中")
                    if automatic and old.get("agent"):
                        raise ValueError("智能体探索每次更新会调用模型，不支持自动追踪更新")
                    if automatic and old.get("author_name") and not old.get("author_id"):
                        raise ValueError("尚未确认作者身份，不支持自动更新")
                    if automatic and (
                        old["archived"] or not old["interval"] or old["due"] > stamp()
                    ):
                        raise ValueError("追踪计划已调整")
                    db.execute(
                        "UPDATE explorations SET status='running',error='' WHERE id=?",
                        (eid,),
                    )
                else:
                    clean = {
                        k: v for k, v in data.items()
                        if k not in ("author_profile", "profile")
                    }
                    params = params_for(clean)
                    if params.get("author_id"):
                        author_id = params["author_id"]
                        author_ids = params.get("author_ids") or []
                        names = [
                            n for n in (
                                params.get("author_name") or "",
                                params.get("query") or "",
                            ) if n
                        ]
                        basic = None
                        if params.get("author_evidence") is True:
                            author_name = params.get("author_name") or params.get("query") or ""
                            aliases = []
                            for raw_alias in (data.get("author_alias"), data.get("query")):
                                if not isinstance(raw_alias, str):
                                    continue
                                alias = " ".join(raw_alias.split())[:120]
                                if alias and alias != author_name and alias not in aliases:
                                    aliases.append(alias)
                            orcids = []
                            raw_orcid = data.get("author_orcid")
                            if isinstance(raw_orcid, str):
                                from core import explore_authors
                                norm = explore_authors.normalize_orcid(raw_orcid)
                                if norm:
                                    orcids.append(norm)
                            basic = dict(
                                name=author_name,
                                institution=params.get("identity_institution") or "",
                                department=params.get("identity_department") or "",
                                coauthor=params.get("identity_coauthor") or "",
                                aliases=aliases,
                                orcids=orcids,
                            )
                        profile, used = self._resolve_profile_context(
                            db,
                            data,
                            query=params.get("query") or "",
                            author_name=params.get("author_name") or "",
                            author_id=author_id,
                            author_ids=author_ids,
                            names=names,
                            basic=basic,
                        )
                        if profile is not None:
                            params["author_profile"] = _selected_profile(
                                profile, [author_id, *author_ids],
                                data.get("author_selection_only") is True,
                            )
                            if used and not params.get("author_evidence"):
                                params["author_evidence"] = True
                            if (
                                not data.get("profile_token")
                                and data.get("profile_scholar_id") not in (None, "")
                            ):
                                try:
                                    params["profile_scholar_id"] = (
                                        explore_scholars.normalize_author_id(
                                            str(data.get("profile_scholar_id"))
                                        )
                                    )
                                except ValueError:
                                    pass
                    if params.get("author_name") and not params.get("author_id"):
                        raise ValueError(
                            "请先选择并确认作者身份后再检索，未确认的作者条件不会按关键词检索"
                        )
                    force_topic = data.get("force_topic", False)
                    if (
                        not params.get("author_id")
                        and params.get("mode") == "sentence"
                        and not params.get("agent")
                        and force_topic is not True
                    ):
                        intent = _local_author_intent(params["query"])
                        if _high_confidence_author_intent(
                            params["query"], intent
                        ):
                            raise ValueError(
                                "检测到纯作者检索需求，请先搜索并选择具体作者后再检索；"
                                "如确为普通主题检索，请显式确认按主题检索（force_topic=true）"
                            )
                    plan = params.get("adaptive_plan")
                    if isinstance(plan, dict):
                        keywords = dump(plan)
                    elif params.get("author_id"):
                        keywords = dump(
                            author_search.author_plan(
                                params,
                                params["author_id"],
                                params.get("author_name") or "",
                            )
                        )
                    else:
                        keywords = ""
                    name = (
                        str(data.get("name") or "").strip()[:180]
                        or params["query"][:80]
                    )
                    eid = db.execute(
                        """INSERT INTO explorations(name,params,created,updated,status,keywords)
                        VALUES(?,?,?,?,'running',?)""",
                        (name, dump(params), stamp(), stamp(), keywords),
                    ).lastrowid
                    if isinstance(params.get("author_profile"), dict):
                        params["profile_eid"] = eid
                        db.execute(
                            "UPDATE explorations SET params=? WHERE id=?",
                            (dump(params), eid),
                        )
                item = self.item(db, eid)
            threading.Thread(
                target=self.run,
                args=(item, copy.deepcopy(self.ctx.config), automatic),
                daemon=True,
            ).start()
        except Exception:
            self.slots.release()
            raise
        return dict(ok=True, id=eid, status="running")

    def _run_progress(self, eid):
        with self.runs_lock:
            st = self.active_runs.get(int(eid))
            if not st:
                return None
            return dict(
                fetched=st["fetched"],
                unique=st["unique"],
                source=st["source"],
                stage=st.get("stage", ""),
                mode=st["mode"],
                stopping=st["cancel"].is_set(),
            )

    def _begin_run(self, eid, mode="search"):
        cancel = threading.Event()
        with self.runs_lock:
            self.active_runs[int(eid)] = dict(
                cancel=cancel, fetched=0, unique=0, source="", stage="", mode=mode
            )
        return cancel

    def _update_progress(self, eid, fetched, unique, source, has_more):
        with self.runs_lock:
            st = self.active_runs.get(int(eid))
            if st:
                st["fetched"] = int(fetched)
                st["unique"] = int(unique)
                st["source"] = str(source or "")

    def _update_stage(self, eid, stage, unique=None):
        with self.runs_lock:
            st = self.active_runs.get(int(eid))
            if st:
                st["stage"] = str(stage or "")
                if unique is not None:
                    st["unique"] = int(unique)

    def _end_run(self, eid):
        with self.runs_lock:
            self.active_runs.pop(int(eid), None)

    def launch_continue(self, eid, version=0, pause_every=None, *, retry_citation=False, seed_key=""):
        if not self.slots.acquire(blocking=False):
            raise ValueError("已有三项检索在运行，请稍后再试")
        try:
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                old = self.item(db, eid)
                if old["status"] == "running":
                    raise ValueError("检索正在进行中")
                target_ver = int(version or old["version"] or 0)
                if target_ver <= 0:
                    raise ValueError("暂无可续拉的检索版本")
                vrow = db.execute(
                    "SELECT info FROM explore_versions WHERE eid=? AND version=?",
                    (eid, target_ver),
                ).fetchone()
                if not vrow:
                    raise ValueError("该检索版本不存在")
                info = json.loads(vrow["info"] or "{}")
                retry = None
                if retry_citation:
                    if not old.get("agent") or old.get("archived") or not version:
                        raise ValueError("请从活动任务的最新版本重试引文扩展")
                    hits = [json.loads(r[0]) for r in db.execute(
                        "SELECT paper FROM explore_hits WHERE eid=? AND version=?", (eid, target_ver))]
                    retry = explore_agent.retry_action(info, hits, seed_key)
                    if not retry or retry["kind"] == "choose":
                        raise ValueError("无法唯一确认原种子，请从已核验论文中选择")
                if old.get("agent"):
                    if target_ver != old["version"]:
                        raise ValueError("请从最新版本继续初筛")
                    if not retry and not info.get("prescreen", {}).get("has_more"):
                        raise ValueError("此版本没有可继续的初筛路径")
                elif not info.get("has_more") or not (
                    info.get("pagination")
                    or (
                        isinstance(info.get("ordinary_ranking"), dict)
                        and (info.get("_ordinary_state") or {}).get("pending")
                    )
                ):
                    raise ValueError("当前版本已拉取完毕，没有更多来源结果")
                db.execute(
                    "UPDATE explorations SET status='running',error='' WHERE id=?",
                    (eid,),
                )
                item = self.item(db, eid)
            threading.Thread(
                target=self.continue_run,
                args=(item, target_ver, info, copy.deepcopy(self.ctx.config), pause_every, retry),
                daemon=True,
            ).start()
        except Exception:
            self.slots.release()
            raise
        return dict(ok=True, id=eid, version=target_ver, status="running", message="正在继续拉取下一批文献…")

    def continue_run(self, item, version, prev_info, config, pause_every_override=None, retry=None):
        eid = item["id"]
        cancel = self._begin_run(eid, mode="continue")
        try:
            params = params_for(item, validate_adaptive=False)
            words = item["keywords"]
            rule = None
            if params["mode"] == "sentence" and words:
                rule = json.loads(words)
            author_id = str(params.get("author_id") or "").strip().upper()
            if not author_id and isinstance(rule, dict):
                author_id = str(rule.get("author_id") or "").strip().upper()
            author_name = str(
                params.get("author_name")
                or (rule or {}).get("author_name")
                or ""
            ).strip()
            if not author_id and author_name:
                raise ValueError(
                    "请先选择并确认作者身份后再检索，未确认的作者条件不会按关键词检索"
                )
            author_ids = []
            if author_id:
                author_ids = _resolve_author_ids(params, rule, author_id)
                author_id = author_ids[0]
            if author_id and not isinstance(rule, dict):
                rule = author_search.author_plan(params, author_id, author_name)
            if author_id and isinstance(rule, dict):
                rule = dict(rule)
                rule["author_id"] = author_id
                if len(author_ids) > 1:
                    rule["author_ids"] = author_ids
                else:
                    rule.pop("author_ids", None)
                if not rule.get("author_name") and author_name:
                    rule["author_name"] = author_name
                for key in (
                    "author_topic",
                    "coauthor_ids",
                    "coauthor_name",
                    "author_cas",
                    "author_jcr",
                    "journal_scope",
                    "local_embedding",
                    "embedding_model",
                    "sort_preference",
                    "prefer_recent",
                    "deep",
                    "limit",
                    "year_from",
                    "year_to",
                    "type",
                ):
                    if key in params:
                        rule[key] = params[key]
                words = dump(rule)
                if len(author_ids) > 1:
                    params["author_ids"] = author_ids
            from integrations import elsevier

            params.update(
                keywords=words,
                openalex_api_key=(config.get("openalex") or {}).get("api_key", ""),
                elsevier_api_key=elsevier.api_key(config),
                elsevier_inst_token=elsevier.inst_token(config),
            )
            if rule and not author_id:
                ordinary_topic = _ordinary_topic(params, author_id, rule)
                explore_intent.prepare(params, rule)
            else:
                ordinary_topic = False
            params["db_path"] = self.ctx.db_path
            if params.get("agent"):
                if not prev_info.get("intent"):
                    raise ValueError("缺少原始检索计划")
                with self.connection() as db:
                    previous = explore_candidates.restore(db, eid, version, prev_info)
                    created = db.execute("SELECT created FROM explore_versions WHERE eid=? AND version=?",
                                         (eid, version)).fetchone()[0]
                    params["reference_year"] = int(previous.get("policy", {}).get("year") or str(created)[:4])
                self._update_stage(eid, "正在续取候选并重新初筛，不调用判读模型…")
                snapshot = explore_agent.continue_prescreen(
                    params, prev_info["intent"], previous, cancel=cancel, retry=retry,
                    progress_cb=lambda f, u, s, m: self._update_progress(eid, f, u, s, m))
                self._save_continuation(eid, version, prev_info, snapshot, cancel)
                return
            if pause_every_override is not None:
                params["pause_every"] = max(0, int(pause_every_override))
            elif not params.get("pause_every"):
                params["pause_every"] = 500
            if not params.get("pause_seconds") and params.get("pause_every", 0) > 0:
                params["pause_seconds"] = 120
            with self.connection() as db:
                existing_rows = db.execute(
                    "SELECT key,rank,paper FROM explore_hits WHERE eid=? AND version=? ORDER BY rank",
                    (eid, version),
                ).fetchall()
                existing_keys = {r["key"] for r in existing_rows}
                max_rank = max((int(r["rank"]) for r in existing_rows), default=0)
            old_papers = [json.loads(r["paper"]) for r in existing_rows]
            pagination = prev_info.get("pagination")
            ordinary_resume = (
                ordinary_topic
                and not retry
                and isinstance(prev_info.get("ordinary_ranking"), dict)
                and (
                    isinstance(pagination, dict)
                    and isinstance(pagination.get("streams"), list)
                    or bool((prev_info.get("_ordinary_state") or {}).get("pending"))
                )
            )
            if ordinary_resume:
                self._continue_ordinary(
                    eid, version, item, prev_info, params, rule, existing_rows,
                    existing_keys, old_papers, cancel, config, words,
                )
                return
            resume_state = dict(
                cursors=prev_info.get("pagination") or {},
                existing_keys=existing_keys,
                existing_count=len(existing_keys),
            )
            decisions = {}
            if author_id:
                identity_key = explore_scholars.decision_identity(
                    author_id, params.get("author_profile"), author_name, author_ids,
                )
                with self.connection() as db:
                    decisions = explore_scholars.load_decisions(db, identity_key)
                params["_author_decisions"] = dict(decisions)
                result = self._search_author(
                    params,
                    config,
                    cancel=cancel,
                    progress_cb=lambda f, u, s, m: self._update_progress(
                        eid, f, u, s, m
                    ),
                    resume_state=resume_state,
                )
                _prepare_author_result(result, params, decisions)
            else:
                result = explore_search.search(
                    params,
                    cancel=cancel,
                    progress_cb=lambda f, u, s, m: self._update_progress(eid, f, u, s, m),
                    resume_state=resume_state,
                )
                if rule:
                    explore_intent.screen(result, rule, self.ctx.db_path)
            new_papers = {}
            new_baselines = {}
            incoming = result.get("papers") or []
            aliases = explore_prescreen.title_aliases([*old_papers, *incoming])
            known = {aliases.get(k, k) for k in existing_keys}
            known.update(aliases.get(explore_prescreen.candidate_key(p), explore_prescreen.candidate_key(p))
                         for p in old_papers)
            next_rank = max_rank
            for p in incoming:
                if explore_identity.excluded(p):
                    continue
                key = explore_prescreen.candidate_key(p)
                if aliases.get(key, key) in known or key in new_papers:
                    continue
                baseline = p.get("_author_auto_baseline")
                if baseline is not None:
                    new_baselines[key] = baseline
                clean_p = {
                    k: v for k, v in p.items() if k != "_author_auto_baseline"
                }
                next_rank += 1
                new_papers[key] = dict(clean_p, key=key, rank=next_rank, new=True)
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                _insert_hits(db, eid, version, new_papers, _topic(self.item(db, eid), prev_info.get("seed")))
                for key, baseline in new_baselines.items():
                    if explore_scholars.load_baseline(db, eid, version, key) is None:
                        explore_scholars.save_baseline(db, eid, version, key, baseline)
                # Re-rank merged hits by relevance score unless Q&A / readings already cite existing ranks.
                has_citations = bool(
                    db.execute(
                        "SELECT 1 FROM explore_answers WHERE eid=? AND version=? LIMIT 1",
                        (eid, version),
                    ).fetchone()
                    or db.execute(
                        "SELECT 1 FROM explore_readings WHERE eid=? AND version=? LIMIT 1",
                        (eid, version),
                    ).fetchone()
                )
                if new_papers and not has_citations:
                    all_rows = db.execute(
                        "SELECT key, rank, paper FROM explore_hits WHERE eid=? AND version=?",
                        (eid, version),
                    ).fetchall()
                    parsed = []
                    for row in all_rows:
                        item = json.loads(row["paper"] or "{}")
                        try:
                            sc = float(item.get("score") or 0)
                        except (TypeError, ValueError):
                            sc = 0.0
                        parsed.append((row["key"], int(row["rank"] or 0), sc, item))
                    parsed.sort(key=lambda x: (-x[2], x[1]))
                    for idx, (k, old_rk, _sc, item) in enumerate(parsed, 1):
                        if idx != old_rk or item.get("rank") != idx:
                            item["rank"] = idx
                            db.execute(
                                "UPDATE explore_hits SET rank=?, paper=? WHERE eid=? AND version=? AND key=?",
                                (idx, dump(item), eid, version, k),
                            )
                merged_info = dict(prev_info)
                merged_info["queries"] = list(prev_info.get("queries") or []) + list(result.get("queries") or [])
                merged_warnings = list(prev_info.get("warnings") or [])
                for w in result.get("warnings") or []:
                    if w and w not in merged_warnings:
                        merged_warnings.append(w)
                merged_info["warnings"] = merged_warnings
                merged_info["total"] = int(prev_info.get("total") or len(existing_keys)) + int(result.get("total") or len(new_papers))
                if "matched" in result:
                    merged_info["matched"] = int(prev_info.get("matched") or len(existing_keys)) + len(new_papers)
                merged_info["pagination"] = result.get("pagination") or {}
                merged_info["has_more"] = bool(result.get("has_more"))
                merged_info["paused_reason"] = str(result.get("paused_reason") or "")
                if "author_filters" in result:
                    previous_filters = merged_info.get("author_filters")
                    merged_info["author_filters"] = result["author_filters"]
                    if isinstance(previous_filters, dict) and isinstance(
                        result["author_filters"], dict
                    ):
                        merged_filters = dict(result["author_filters"])
                        previous_counts = previous_filters.get("excluded")
                        if isinstance(previous_counts, dict):
                            merged_excluded = dict(previous_counts)
                            for key, value in (
                                result["author_filters"].get("excluded") or {}
                            ).items():
                                merged_excluded[key] = int(
                                    merged_excluded.get(key) or 0
                                ) + int(value or 0)
                            merged_filters["excluded"] = merged_excluded
                        merged_filters["scanned"] = int(
                            previous_filters.get("scanned") or 0
                        ) + int(result["author_filters"].get("scanned") or 0)
                        for counter in ("returned", "matched"):
                            merged_filters[counter] = int(
                                previous_filters.get(counter) or 0
                            ) + int(result["author_filters"].get(counter) or 0)
                        merged_info["author_filters"] = merged_filters
                profile = params.get("author_profile") if isinstance(params.get("author_profile"), dict) else None
                all_papers = [*old_papers, *new_papers.values()]
                previous_filters = prev_info.get("author_filters") if isinstance(prev_info.get("author_filters"), dict) else {}
                incoming_filters = result.get("author_filters") if isinstance(result.get("author_filters"), dict) else {}
                if (
                    profile
                    or isinstance(previous_filters.get("identity"), dict)
                    or isinstance(incoming_filters.get("identity"), dict)
                    or any(isinstance(p.get("author_identity"), dict) for p in all_papers)
                ):
                    summary = _identity_summary(
                        all_papers,
                        profile=profile,
                        previous=previous_filters.get("identity") if isinstance(previous_filters.get("identity"), dict) else {},
                        incoming=incoming_filters.get("identity") if isinstance(incoming_filters.get("identity"), dict) else {},
                    )
                    if not isinstance(merged_info.get("author_filters"), dict):
                        merged_info["author_filters"] = {}
                    merged_info["author_filters"]["identity"] = summary
                new_count = len(existing_keys) + len(new_papers)
                db.execute(
                    "UPDATE explore_versions SET count=?, added=added+?, info=? WHERE eid=? AND version=?",
                    (new_count, len(new_papers), dump(merged_info), eid, version),
                )
                db.execute(
                    "UPDATE explorations SET status='ready', updated=?, error='', keywords=? WHERE id=?",
                    (stamp(), words, eid),
                )
            if new_papers:
                try:
                    pending = [p for p in new_papers.values() if p.get("doi") and not p.get("abstract")][:200]
                    if pending:
                        self.abstracts.start(eid, version, pending, config)
                except Exception as error:
                    log.warning("探索 %s 续拉摘要补查未启动 (%s)", eid, type(error).__name__)
        except Exception as exc:
            msg = (
                str(exc)[:400]
                if isinstance(exc, (ValueError, RuntimeError))
                else "继续拉取失败，请检查来源及网络连接"
            )
            log.warning("探索 %s 续拉未完成 (%s)", eid, type(exc).__name__)
            with self.connection() as db:
                db.execute(
                    "UPDATE explorations SET status='ready', error=? WHERE id=?",
                    (msg, eid),
                )
        finally:
            self._end_run(eid)
            self.slots.release()

    def _continue_ordinary(self, eid, version, item, prev_info, params, rule, existing_rows,
                           existing_keys, old_papers, cancel, config, words):
        frozen = prev_info.get("ordinary_ranking") or {}
        ordinary_params = _ordinary_search_params(params, config)
        policy = _ordinary_frozen_policy(frozen, _ordinary_policy(ordinary_params))
        _apply_ordinary_policy(ordinary_params, policy)
        base_limit = int(
            frozen.get("limit") if "limit" in frozen else (rule.get("limit") or 0)
        )
        state = copy.deepcopy(prev_info.get("_ordinary_state") or {})
        if not state:
            state = {
                "identities": [],
                "eligible_keys": [],
                "pending": [],
                "selection_cap": base_limit,
                "source_has_more": bool(prev_info.get("has_more")),
            }
            _ordinary_track_identities(state, old_papers, old_papers)
        else:
            _ordinary_track_identities(state)
        pending = list(state.get("pending") or [])
        previous_cap = int(state.get("selection_cap") or 0)
        if base_limit > 0:
            if previous_cap <= 0:
                previous_cap = max(len(existing_rows), base_limit)
            new_cap = previous_cap + base_limit
        else:
            new_cap = 0
        incoming_all = []
        eligible_incoming = []
        if pending:
            # Release buffered eligible papers first; never spend a source request
            # while server-side pending results can still be shown.
            result = {}
            warnings = list(prev_info.get("warnings") or [])
            queries = list(prev_info.get("queries") or [])
            pagination = prev_info.get("pagination") or {}
            paused_reason = str(prev_info.get("paused_reason") or "")
            source_has_more = bool(state.get("source_has_more", False))
        else:
            ordinary_params["_prior_identities"] = [*old_papers, *pending]
            streams = copy.deepcopy((prev_info.get("pagination") or {}).get("streams") or [])
            old_pages = sum(int(st.get("pages") or 0) for st in streams)
            resume_state = dict(
                streams=streams,
                existing_keys=set(existing_keys) | _ordinary_known_keys(state),
                aliases=explore_prescreen.title_aliases(
                    [*(state.get("identities") or []), *old_papers, *pending]
                ),
            )
            result = explore_search.search(
                ordinary_params,
                cancel=cancel,
                progress_cb=lambda f, u, s, m: self._update_progress(eid, f, u, s, m),
                resume_state=resume_state,
            )
            if cancel.is_set():
                raise ValueError("已停止续查，保留原版本")
            paths = result.get("paths") or []
            if (
                not (result.get("papers") or [])
                and any(p.get("failure") for p in paths)
                and sum(int(p.get("pages") or 0) for p in paths) == old_pages
            ):
                raise ValueError("来源暂时不可用，原版本和续查位置已保留")
            incoming_all = list(result.get("papers") or [])
            filtered = {"papers": incoming_all, "warnings": []}
            explore_intent.filter_eligible(filtered, rule, self.ctx.db_path)
            eligible_incoming = filtered["papers"]
            warnings = []
            for warning in [
                *(prev_info.get("warnings") or []),
                *(result.get("warnings") or []),
                *(filtered.get("warnings") or []),
            ]:
                if warning and warning not in warnings:
                    warnings.append(warning)
            queries = list(prev_info.get("queries") or []) + list(result.get("queries") or [])
            pagination = result.get("pagination") or prev_info.get("pagination") or {}
            paused_reason = str(result.get("paused_reason") or "")
            source_has_more = bool(result.get("has_more"))
            _ordinary_track_identities(state, incoming_all, eligible_incoming)
        from core.paper_identity import combine

        merged = list(combine([*old_papers, *pending, *eligible_incoming]))
        ranked, meta = explore_prescreen.rank_candidates(
            merged, rule, ordinary_params, cancel=cancel
        )
        if cancel.is_set():
            raise ValueError("已停止续查，保留原版本")
        aliases = explore_prescreen.title_aliases(
            [*old_papers, *pending, *eligible_incoming, *ranked]
        )
        old_by_canonical = {}
        for row in existing_rows:
            raw_key = row["key"]
            old_paper = json.loads(row["paper"] or "{}")
            canonical = aliases.get(raw_key, raw_key) or raw_key
            old_by_canonical[canonical] = raw_key
            old_by_canonical.setdefault(raw_key, raw_key)
            candidate = explore_prescreen.candidate_key(old_paper)
            old_by_canonical.setdefault(aliases.get(candidate, candidate), raw_key)
        inserted = []
        pending_next = []
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if cancel.is_set():
                raise ValueError("已停止续查，保留原版本")
            current_rows = db.execute(
                "SELECT key,rank,paper FROM explore_hits WHERE eid=? AND version=? ORDER BY rank",
                (eid, version),
            ).fetchall()
            current = {row["key"]: row for row in current_rows}
            has_citations = bool(
                db.execute(
                    "SELECT 1 FROM explore_answers WHERE eid=? AND version=? LIMIT 1",
                    (eid, version),
                ).fetchone()
                or db.execute(
                    "SELECT 1 FROM explore_readings WHERE eid=? AND version=? LIMIT 1",
                    (eid, version),
                ).fetchone()
            )

            def match_existing(paper):
                key = explore_prescreen.candidate_key(paper)
                canonical = aliases.get(key, key) or key
                for probe in (canonical, key, paper.get("key") or ""):
                    raw = old_by_canonical.get(probe)
                    if raw and raw in current:
                        return raw
                    if probe and probe in current:
                        return probe
                return ""

            if has_citations:
                # Cited ranks stay fixed; only append newly eligible papers and
                # refresh explanatory signals/origins on existing rows.
                next_rank = max((int(row["rank"] or 0) for row in current_rows), default=0)
                new_rows = {}
                seen_old = set()
                ordered_new = []
                seen_new = set()
                for paper in ranked:
                    raw = match_existing(paper)
                    if raw:
                        if raw in seen_old:
                            continue
                        seen_old.add(raw)
                        row = current.get(raw)
                        if not row or not isinstance(paper, dict):
                            continue
                        current_paper = json.loads(row["paper"] or "{}")
                        merged_paper = dict(current_paper)
                        for field in (
                            "prescreen_score", "prescreen_signals", "basic_rank", "topic_rank"
                        ):
                            if field in paper:
                                merged_paper[field] = paper[field]
                        merged_paper["origins"] = _merge_origins(
                            current_paper.get("origins"), paper.get("origins")
                        )
                        if merged_paper != current_paper:
                            db.execute(
                                "UPDATE explore_hits SET paper=? "
                                "WHERE eid=? AND version=? AND key=?",
                                (dump(merged_paper), eid, version, raw),
                            )
                        continue
                    key = explore_prescreen.candidate_key(paper)
                    if not key or key in current or key in seen_new:
                        continue
                    seen_new.add(key)
                    ordered_new.append((key, paper))
                slots = (
                    max(0, new_cap - len(current_rows)) if new_cap > 0
                    else len(ordered_new)
                )
                selected_new = set()
                for key, paper in ordered_new:
                    if len(selected_new) >= slots:
                        break
                    selected_new.add(key)
                    next_rank += 1
                    new_rows[key] = dict(paper, key=key, rank=next_rank, new=True)
                    inserted.append(new_rows[key])
                for key, paper in ordered_new:
                    if key not in selected_new:
                        pending_next.append(paper)
                if new_rows:
                    _insert_hits(
                        db, eid, version, new_rows,
                        _topic(self.item(db, eid), prev_info.get("seed")),
                    )
                selected_count = len(current_rows) + len(new_rows)
            else:
                order = []
                seen_keys = set()
                new_rows = {}
                for paper in ranked:
                    raw = match_existing(paper)
                    if raw:
                        if raw not in seen_keys:
                            order.append(("old", raw, paper))
                            seen_keys.add(raw)
                        continue
                    key = explore_prescreen.candidate_key(paper)
                    if not key or key in current or key in seen_keys:
                        continue
                    order.append(("new", key, paper))
                    seen_keys.add(key)
                for row in current_rows:
                    if row["key"] not in seen_keys:
                        order.append(("old", row["key"], None))
                        seen_keys.add(row["key"])
                if new_cap > 0:
                    slots = max(0, new_cap - len(current_rows))
                    selected_new = set()
                    for kind, key, _paper in order:
                        if kind == "new" and slots > 0:
                            selected_new.add(key)
                            slots -= 1
                    selected_entries = [
                        entry for entry in order
                        if entry[0] == "old" or entry[1] in selected_new
                    ]
                    for kind, key, paper in order:
                        if kind == "new" and key not in selected_new:
                            pending_next.append(paper)
                else:
                    selected_entries = order
                for index, (kind, key, paper) in enumerate(selected_entries, 1):
                    if kind == "new":
                        new_rows[key] = dict(paper, key=key, rank=index, new=True)
                        inserted.append(new_rows[key])
                        continue
                    row = current.get(key)
                    if not row:
                        continue
                    current_paper = json.loads(row["paper"] or "{}")
                    merged_paper = dict(current_paper)
                    merged_paper["rank"] = index
                    if isinstance(paper, dict):
                        for field in (
                            "prescreen_score", "prescreen_signals", "basic_rank", "topic_rank"
                        ):
                            if field in paper:
                                merged_paper[field] = paper[field]
                        merged_paper["origins"] = _merge_origins(
                            current_paper.get("origins"), paper.get("origins")
                        )
                    if int(row["rank"] or 0) != index or merged_paper != current_paper:
                        db.execute(
                            "UPDATE explore_hits SET rank=?, paper=? "
                            "WHERE eid=? AND version=? AND key=?",
                            (index, dump(merged_paper), eid, version, key),
                        )
                if new_rows:
                    _insert_hits(
                        db, eid, version, new_rows,
                        _topic(self.item(db, eid), prev_info.get("seed")),
                    )
                selected_count = len(selected_entries)
            state["pending"] = pending_next
            state["selection_cap"] = new_cap
            state["source_has_more"] = source_has_more
            eligible_count = len(state.get("eligible_keys") or [])
            total_count = len(state.get("identities") or [])
            has_more = bool(pending_next) or source_has_more
            merged_info = dict(prev_info)
            merged_info["queries"] = queries
            merged_info["warnings"] = warnings
            merged_info["intent"] = rule
            merged_info["total"] = total_count
            merged_info["matched"] = eligible_count
            merged_info["pagination"] = pagination
            merged_info["has_more"] = has_more
            merged_info["paused_reason"] = paused_reason if has_more else ""
            merged_info["_ordinary_state"] = state
            merged_info["ordinary_ranking"] = _ordinary_ranking_meta(
                meta,
                eligible=eligible_count,
                selected=selected_count,
                limit=base_limit,
                policy=policy,
                locked=has_citations,
                rank_locked=has_citations,
                rank_mode="locked_append" if has_citations else "rerank",
            )
            count = db.execute(
                "SELECT count(*) FROM explore_hits WHERE eid=? AND version=?",
                (eid, version),
            ).fetchone()[0]
            db.execute(
                "UPDATE explore_versions SET count=?, added=added+?, info=? WHERE eid=? AND version=?",
                (count, len(inserted), dump(merged_info), eid, version),
            )
            db.execute(
                "UPDATE explorations SET status='ready', updated=?, error='', keywords=? WHERE id=?",
                (stamp(), words, eid),
            )
        if inserted:
            try:
                pending_abstracts = [
                    p for p in inserted if p.get("doi") and not p.get("abstract")
                ][:200]
                if pending_abstracts:
                    self.abstracts.start(eid, version, pending_abstracts, config)
            except Exception as error:
                log.warning("探索 %s 续查摘要补查未启动 (%s)", eid, type(error).__name__)

    def _save_continuation(self, eid, version, info, snapshot, cancel):
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if cancel.is_set() or self.item(db, eid)["version"] != version:
                raise ValueError("续查已取消或版本已变化，原版本未改变")
            new_version = version + 1
            info = dict(info, prescreen=explore_candidates.summary(snapshot), total=snapshot["eligible"])
            db.execute("""INSERT INTO explore_versions
                        SELECT eid,?,?,count,0,? FROM explore_versions WHERE eid=? AND version=?""",
                       (new_version, stamp(), dump(info), eid, version))
            db.execute("""INSERT INTO explore_hits SELECT eid,?,key,rank,json_set(paper,'$.new',json('false')),ai
                        FROM explore_hits WHERE eid=? AND version=?""", (new_version, eid, version))
            explore_candidates.save(db, eid, new_version, snapshot)
            db.execute("UPDATE explorations SET version=?,status='ready',updated=?,error='' WHERE id=?",
                       (new_version, stamp(), eid))

    def run(self, item, config, automatic):
        eid = item["id"]
        cancel = self._begin_run(eid, mode="search")
        try:
            params = params_for(item, validate_adaptive=False)
            agent = params.get("agent") is True
            words = item["keywords"]
            rule = None
            planned_now = False
            if automatic and agent:
                raise ValueError("智能体探索每次更新会调用模型，不支持自动追踪更新")
            if params["mode"] == "sentence" and words:
                try:
                    rule = json.loads(words)
                except ValueError:
                    rule = None
            author_id = str(params.get("author_id") or "").strip().upper()
            if not author_id and isinstance(rule, dict):
                author_id = str(rule.get("author_id") or "").strip().upper()
            author_name = str(
                params.get("author_name")
                or (rule or {}).get("author_name")
                or ""
            ).strip()
            author_role = str(
                params.get("author_role")
                or (rule or {}).get("role")
                or "any"
            ).strip().lower()
            author_institution = str(
                params.get("author_institution") or ""
            ).strip()
            if not author_id and author_name:
                raise ValueError(
                    "请先选择并确认作者身份后再检索，未确认的作者条件不会按关键词检索"
                )
            author_ids = []
            if author_id:
                author_ids = _resolve_author_ids(params, rule, author_id)
                author_id = author_ids[0]
            from integrations import elsevier

            if author_id:
                if not isinstance(rule, dict):
                    rule = author_search.author_plan(params, author_id, author_name)
                else:
                    rule = dict(rule)
                rule["author_id"] = author_id
                if len(author_ids) > 1:
                    rule["author_ids"] = author_ids
                else:
                    rule.pop("author_ids", None)
                if author_name:
                    rule["author_name"] = author_name
                elif not rule.get("author_name"):
                    rule["author_name"] = ""
                rule["role"] = author_role
                if author_institution:
                    rule["institution"] = author_institution
                for key in (
                    "author_topic",
                    "coauthor_ids",
                    "coauthor_name",
                    "author_cas",
                    "author_jcr",
                    "journal_scope",
                    "local_embedding",
                    "embedding_model",
                    "sort_preference",
                    "prefer_recent",
                    "deep",
                    "limit",
                    "year_from",
                    "year_to",
                    "type",
                ):
                    if key in params:
                        rule[key] = params[key]
                words = dump(rule)
                if len(author_ids) > 1:
                    params["author_ids"] = author_ids
                params.update(
                    keywords=words,
                    openalex_api_key=(config.get("openalex") or {}).get("api_key", ""),
                    elsevier_api_key=elsevier.api_key(config),
                    elsevier_inst_token=elsevier.inst_token(config),
                )
                params["db_path"] = self.ctx.db_path
                identity_key = explore_scholars.decision_identity(
                    author_id, params.get("author_profile"), author_name, author_ids,
                )
                with self.connection() as db:
                    decisions = explore_scholars.load_decisions(db, identity_key)
                params["_author_decisions"] = dict(decisions)
                result = self._search_author(
                    params,
                    config,
                    cancel=cancel,
                    progress_cb=lambda f, u, s, m: self._update_progress(
                        eid, f, u, s, m
                    ),
                )
                _prepare_author_result(result, params, decisions)
            else:
                if params["mode"] == "sentence":
                    if automatic and not words:
                        raise ValueError("尚无英文检索计划，请手动更新一次")
                    if words:
                        rule = json.loads(words)
                        if isinstance(rule, dict) and (
                            params.get("adaptive_plan") is not None
                            or "criteria" in rule
                            or "author_name" in rule
                        ):
                            rule = _validate_adaptive(rule)
                    elif params.get("adaptive_plan") is not None:
                        rule = _validate_adaptive(params["adaptive_plan"])
                    else:
                        self._update_stage(eid, "正在生成英文检索计划…")
                        if agent:
                            rule = explore_intent.plan(
                                config, item["query"],
                                guidance=explore_agent.planning_guidance(),
                                adaptive=True,
                            )
                        else:
                            rule = explore_intent.plan(
                                config, item["query"], guidance="",
                            )
                        planned_now = True
                    if isinstance(rule, dict) and not author_id:
                        planned_author = str(rule.get("author_name") or "").strip()
                        if planned_author:
                            raise ValueError(
                                "请先选择并确认作者身份后再检索，未确认的作者条件不会按关键词检索"
                            )
                    if not agent:
                        words = dump(rule)
                elif params["use_ai"] and not words:
                    if automatic:
                        raise ValueError("尚无生成的检索词，请手动更新一次")
                    words = explore_ai.keywords(config, item["query"])

                params.update(
                    keywords=words,
                    openalex_api_key=(config.get("openalex") or {}).get("api_key", ""),
                    elsevier_api_key=elsevier.api_key(config),
                    elsevier_inst_token=elsevier.inst_token(config),
                )
                ordinary_topic = _ordinary_topic(params, author_id, rule)
                if rule:
                    explore_intent.prepare(params, rule)
                    if agent:
                        words = dump(rule)
                params["db_path"] = self.ctx.db_path
                if ordinary_topic:
                    params = _ordinary_search_params(params, config)
                if agent:
                    first_run = int(item.get("version") or 0) == 0
                    planned = planned_now or first_run
                    result = _invoke_search(
                        explore_agent.run, params, rule, config, self.ctx.db_path,
                        planned=planned, cancel=cancel,
                        progress_cb=lambda msg, u=None: self._update_stage(eid, msg, u),
                    )
                else:
                    result = _invoke_search(
                        explore_search.search, params, cancel=cancel,
                        progress_cb=lambda f, u, s, m: self._update_progress(eid, f, u, s, m),
                    )
                    if ordinary_topic:
                        if "papers" not in result and isinstance(result.get("pool"), list):
                            result["papers"] = list(result["pool"])
                        candidates = list(result.get("papers") or [])
                        explore_intent.filter_eligible(result, rule, self.ctx.db_path)
                        ranked, meta = explore_prescreen.rank_candidates(
                            result.get("papers") or [], rule, params, cancel=cancel
                        )
                        if cancel.is_set():
                            raise ValueError("已停止检索，未保存不完整的向量排序结果")
                        out_limit = int(rule.get("limit") or 0)
                        selected = ranked[:out_limit] if out_limit > 0 else ranked
                        pending = ranked[out_limit:] if out_limit > 0 else []
                        state = {
                            "identities": [],
                            "eligible_keys": [],
                            "pending": copy.deepcopy(pending),
                            "selection_cap": out_limit if out_limit > 0 else 0,
                            "source_has_more": bool(result.get("has_more")),
                        }
                        _ordinary_track_identities(state, candidates, ranked)
                        result["papers"] = selected
                        result["total"] = len(state["identities"])
                        result["matched"] = len(state["eligible_keys"])
                        result["has_more"] = bool(result.get("has_more")) or bool(pending)
                        result["intent"] = rule
                        result["_ordinary_state"] = state
                        result["ordinary_ranking"] = _ordinary_ranking_meta(
                            meta,
                            eligible=len(state["eligible_keys"]),
                            selected=len(selected),
                            limit=out_limit,
                            policy=_ordinary_policy(params),
                            locked=False,
                            rank_locked=False,
                            rank_mode="rerank",
                        )
                    elif rule:
                        explore_intent.screen(result, rule, self.ctx.db_path)
                if isinstance(rule, dict):
                    result.setdefault("intent", rule)
            missing = sum(
                1
                for p in result.get("papers", [])
                if p.get("doi") and not p.get("abstract")
            )
            if missing > 200:
                result.setdefault("warnings", []).append(
                    "单批检索仅自动补查前 200 篇缺失摘要，其余可按需补查"
                )
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                current = self.item(db, eid)
                version = current["version"] + 1
                previous = {
                    r[0]
                    for r in db.execute(
                        "SELECT DISTINCT key FROM explore_hits WHERE eid=?", (eid,)
                    )
                }
                papers = {}
                baselines = {}
                for p in result["papers"]:
                    if explore_identity.excluded(p):
                        continue
                    key = explore_prescreen.candidate_key(p)
                    baseline = p.get("_author_auto_baseline")
                    if baseline is not None and key not in baselines:
                        baselines[key] = baseline
                    clean_p = {
                        k: v for k, v in p.items() if k != "_author_auto_baseline"
                    }
                    if key not in papers:
                        papers[key] = dict(
                            clean_p, key=key, rank=len(papers) + 1, new=key not in previous
                        )
                profile = params.get("author_profile") if isinstance(params.get("author_profile"), dict) else None
                incoming_filters = result.get("author_filters") if isinstance(result.get("author_filters"), dict) else {}
                if (
                    profile
                    or isinstance(incoming_filters.get("identity"), dict)
                    or any(isinstance(p.get("author_identity"), dict) for p in papers.values())
                ):
                    summary = _identity_summary(
                        list(papers.values()),
                        profile=profile,
                        incoming=incoming_filters.get("identity") if isinstance(incoming_filters.get("identity"), dict) else {},
                    )
                    if not isinstance(result.get("author_filters"), dict):
                        result["author_filters"] = {}
                    result["author_filters"]["identity"] = summary
                info = {
                    k: result[k]
                    for k in ("seed", "warnings", "queries", "total", "intent", "matched", "agent",
                              "pagination", "has_more", "paused_reason", "ordinary_ranking",
                              "author_filters")
                    if k in result
                }
                if "prescreen" in result:
                    info["prescreen"] = explore_candidates.summary(result["prescreen"])
                if "_ordinary_state" in result:
                    info["_ordinary_state"] = result["_ordinary_state"]
                info.setdefault("total", len(papers))
                added = len(set(papers) - previous)
                db.execute(
                    "INSERT INTO explore_versions VALUES(?,?,?,?,?,?)",
                    (eid, version, stamp(), len(papers), added, dump(info)),
                )
                if "prescreen" in result:
                    explore_candidates.save(db, eid, version, result["prescreen"])
                _insert_hits(db, eid, version, papers, _topic(current, result.get("seed")))
                for key, baseline in baselines.items():
                    if explore_scholars.load_baseline(db, eid, version, key) is None:
                        explore_scholars.save_baseline(db, eid, version, key, baseline)
                db.execute(
                    """UPDATE explorations SET version=?,status='ready',updated=?,due=?,keywords=?
                            WHERE id=?""",
                    (version, stamp(), stamp(current["interval"]), words, eid),
                )
            try:
                read_papers = self.read(eid, version)["papers"]
                pending = [
                    p
                    for p in read_papers
                    if p.get("doi") and not p.get("abstract")
                ]
                if len(pending) > 200:
                    allowed = {p["key"] for p in pending[:200]}
                    read_papers = [
                        p
                        for p in read_papers
                        if not (p.get("doi") and not p.get("abstract"))
                        or p["key"] in allowed
                    ]
                if not agent and any(p.get("doi") and not p.get("abstract") for p in read_papers):
                    self.abstracts.start(eid, version, read_papers, config)
            except Exception as error:
                log.warning("探索 %s 摘要补查未启动 (%s)", eid, type(error).__name__)
        except Exception as exc:
            msg = (
                str(exc)[:400]
                if isinstance(exc, (ValueError, RuntimeError))
                else "检索失败，请检查来源及网络连接"
            )
            log.warning("探索 %s 未完成 (%s)", eid, type(exc).__name__)
            with self.connection() as db:
                db.execute(
                    """UPDATE explorations SET status='error',error=?,due=? WHERE id=?""",
                    (msg, stamp(1), eid),
                )
        finally:
            self._end_run(eid)
            self.slots.release()

    def _author_decision(self, data):
        if self.readonly:
            raise ValueError("只读模式，不能修改作者判定")
        try:
            eid = int(data.get("id") or 0)
            version = int(data.get("version") or 0)
        except (TypeError, ValueError):
            raise ValueError("请指定检索编号和版本") from None
        if eid <= 0 or version <= 0:
            raise ValueError("请指定检索编号和版本")
        key = data.get("key")
        if not isinstance(key, str) or not key.strip() or len(key.strip()) > 400:
            raise ValueError("请选择要判定的论文")
        key = key.strip()
        decision = str(data.get("decision") or "").strip().lower()
        if decision not in ("confirmed", "excluded", "reset"):
            raise ValueError("作者判定须为 confirmed、excluded 或 reset")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            item = self.item(db, eid)
            if item.get("archived"):
                raise ValueError("已归档的探索不能修改作者判定")
            if int(item.get("version") or 0) != version:
                raise ValueError("仅可修改当前版本的作者判定")
            if item.get("status") == "running":
                raise ValueError("检索进行中，暂不能修改作者判定")
            profile = item.get("author_profile") if isinstance(item.get("author_profile"), dict) else None
            author_id = item.get("author_id") or (item.get("author_ids") or [""])[0]
            if not author_id and not profile:
                raise ValueError("仅作者检索支持作者身份判定")
            identity_key = explore_scholars.decision_identity(
                author_id, profile, item.get("author_name") or "", item.get("author_ids"),
            )
            if not identity_key:
                raise ValueError("缺少可识别的作者身份")
            row = db.execute(
                "SELECT paper FROM explore_hits WHERE eid=? AND version=? AND key=?",
                (eid, version, key),
            ).fetchone()
            if not row:
                raise ValueError("论文不在当前检索版本中")
            target_paper = json.loads(row["paper"] or "{}")
            decision_key = _paper_decision_key(target_paper, key)
            if not decision_key:
                raise ValueError("无法确定论文键")
            explore_scholars.save_decision(
                db, identity_key, decision_key, decision, stamp(),
            )
            rows = db.execute(
                "SELECT key,paper FROM explore_hits WHERE eid=? AND version=?",
                (eid, version),
            ).fetchall()
            updated_papers = []
            for hit in rows:
                paper = json.loads(hit["paper"] or "{}")
                if _paper_decision_key(paper, hit["key"]) != decision_key:
                    updated_papers.append(paper)
                    continue
                if decision in ("confirmed", "excluded"):
                    baseline = explore_scholars.load_baseline(db, eid, version, hit["key"])
                    if baseline is None:
                        baseline = {
                            "had_identity": isinstance(paper.get("author_identity"), dict),
                            "identity": paper.get("author_identity") if isinstance(paper.get("author_identity"), dict) else None,
                            "author_status": paper.get("author_status"),
                        }
                        explore_scholars.save_baseline(db, eid, version, hit["key"], baseline)
                    _apply_manual_identity(paper, decision)
                else:
                    baseline = explore_scholars.load_baseline(db, eid, version, hit["key"])
                    if isinstance(baseline, dict):
                        if baseline.get("had_identity") and isinstance(baseline.get("identity"), dict):
                            paper["author_identity"] = baseline["identity"]
                            paper["author_status"] = (
                                "confirmed"
                                if baseline["identity"].get("status") == "confirmed"
                                else "unknown"
                            )
                        else:
                            paper.pop("author_identity", None)
                            if baseline.get("author_status") is None:
                                paper.pop("author_status", None)
                            else:
                                paper["author_status"] = baseline["author_status"]
                    elif isinstance(paper.get("author_identity"), dict):
                        ident = dict(paper["author_identity"])
                        ident["manual"] = False
                        paper["author_identity"] = ident
                _sync_identity_checks(paper)
                updated_papers.append(paper)
                db.execute(
                    "UPDATE explore_hits SET paper=? WHERE eid=? AND version=? AND key=?",
                    (dump(paper), eid, version, hit["key"]),
                )
            vrow = db.execute(
                "SELECT info FROM explore_versions WHERE eid=? AND version=?",
                (eid, version),
            ).fetchone()
            info = json.loads(vrow["info"] or "{}") if vrow else {}
            filters = info.get("author_filters") if isinstance(info.get("author_filters"), dict) else {}
            base = filters.get("identity") if isinstance(filters.get("identity"), dict) else {}
            summary = _identity_summary(
                updated_papers, profile=profile, previous=base, incoming=base,
            )
            if not isinstance(info.get("author_filters"), dict):
                info["author_filters"] = {}
            info["author_filters"]["identity"] = summary
            if vrow:
                db.execute(
                    "UPDATE explore_versions SET info=? WHERE eid=? AND version=?",
                    (dump(info), eid, version),
                )
        return {"ok": True}

    def _author_review(self, data):
        if self.readonly:
            raise ValueError("只读模式，不能调用 AI 复核")
        try:
            eid = int(data.get("id") or 0)
            version = int(data.get("version") or 0)
        except (TypeError, ValueError):
            raise ValueError("请指定检索编号和版本") from None
        if eid <= 0 or version <= 0:
            raise ValueError("请指定检索编号和版本")
        key = data.get("key")
        if not isinstance(key, str) or not key.strip() or len(key.strip()) > 400:
            raise ValueError("请选择要复核的论文")
        key = key.strip()
        with self.connection() as db:
            item = self.item(db, eid)
            if item.get("archived"):
                raise ValueError("已归档的探索不能调用 AI 复核")
            if int(item.get("version") or 0) != version:
                raise ValueError("仅可复核当前版本的论文")
            profile = item.get("author_profile") if isinstance(item.get("author_profile"), dict) else None
            author_id = item.get("author_id") or (item.get("author_ids") or [""])[0]
            if not profile and not author_id:
                raise ValueError("仅作者检索支持 AI 身份复核")
            if profile:
                profile = explore_scholars.sanitize_profile(profile)
            else:
                profile = explore_scholars.basic_profile(
                    item.get("author_name") or author_id,
                    item.get("author_institution") or "",
                    "",
                    "",
                )
            row = db.execute(
                "SELECT paper FROM explore_hits WHERE eid=? AND version=? AND key=?",
                (eid, version, key),
            ).fetchone()
            if not row:
                raise ValueError("论文不在当前检索版本中")
            paper = json.loads(row["paper"] or "{}")
            identity = _normalize_identity(paper, default_review=bool(profile))
            if identity is None:
                raise ValueError("该论文没有作者身份判定记录，无法复核")
            from core import author_review
            reviewer = getattr(author_review, "review", None)
            if not callable(reviewer):
                raise ValueError("AI 复核模块暂不可用")
            advice = reviewer(copy.deepcopy(self.ctx.config), profile, paper, identity)
            if not isinstance(advice, str) or not advice.strip():
                raise RuntimeError("AI 复核未返回有效建议，请稍后重试")
            return {"advice": advice.strip()[:2000]}

    def post(self, data):
        action = data.get("action")
        if action == "pdf":
            encoded = data.get("data")
            if not isinstance(encoded, str) or len(encoded) > 20 * 1024 * 1024:
                raise ValueError("请选择 15 MiB 以内的 PDF")
            return dict(
                ok=True,
                doi=explore_search.pdf_doi(base64.b64decode(encoded, validate=True)),
            )
        if action == "zoteroCollections":
            from integrations.explore_zotero import list_collections
            return list_collections(copy.deepcopy(self.ctx.config))
        if action == "zoteroSyncStatus":
            from integrations.explore_zotero import check_desktop_sync
            return check_desktop_sync(copy.deepcopy(self.ctx.config), data.get("target"))
        if action in ("startTranslation", "cancelTranslation", "retryTranslation"):
            config = copy.deepcopy(self.ctx.config)
            if action == "startTranslation":
                return self.translations.start(data, config)
            if action == "cancelTranslation":
                return self.translations.cancel(data)
            return self.translations.retry(data, config)
        if action in ("downloadEmbedding", "cancelEmbedding"):
            from core import explore_embeddings
            model = data.get("model")
            if action == "downloadEmbedding":
                return explore_embeddings.start_download(model, device=data.get("device", "auto"))
            return explore_embeddings.cancel_download(model)
        if action == "clearEmbeddingCache":
            from core import explore_embeddings
            explore_embeddings.clear_cache()
            return dict(ok=True, message="已清理本地探索向量缓存")
        if action == "adaptive_plan":
            query = data.get("query")
            if not isinstance(query, str) or not query.strip() or len(query.strip()) > 3000:
                raise ValueError("请输入有效的检索需求（最多 3000 字）")
            return dict(
                plan=_adaptive_plan(copy.deepcopy(self.ctx.config), query.strip())
            )
        if action == "author_lookup":
            query = data.get("query")
            if not isinstance(query, str) or not query.strip() or len(query.strip()) > 300:
                raise ValueError("请输入作者姓名、ORCID 或 OpenAlex 作者 ID")
            institution = " ".join(
                str(
                    data.get("institution")
                    or data.get("affiliation")
                    or data.get("institution_hint")
                    or ""
                ).split()
            )[:200]
            return dict(
                authors=author_search.lookup_authors(
                    query.strip(),
                    copy.deepcopy(self.ctx.config),
                    affiliation=institution,
                )
            )
        if action == "author_intent":
            query = data.get("query")
            if (
                not isinstance(query, str)
                or not query.strip()
                or len(query.strip()) > 3000
            ):
                raise ValueError("请输入有效的作者检索需求（最多 3000 字）")
            module = _author_discovery_module()
            parser = getattr(module, "parse_intent", None) if module else None
            if not callable(parser):
                raise ValueError("作者检索模块暂不可用")
            intent = parser(query.strip())
            if not isinstance(intent, dict):
                raise ValueError("作者需求解析结果格式无效")
            return dict(intent=intent)
        if action in ("author_resolve_start", "author_resolve_poll", "author_resolve_cancel"):
            if self.readonly:
                raise ValueError("只读模式，不能解析作者档案")
            if action != "author_resolve_start":
                return self.author_jobs.poll(data.get("job_id"), action == "author_resolve_cancel")
            payload = _validate_profile_payload(data, allow_url_only=True)
            options = {"page": 1, "cursor": "*"}
            for key in ("year_from", "year_to", "limit"):
                value = data.get(key, 0)
                if type(value) is not int or not 0 <= value <= (100000 if key == "limit" else 2100):
                    raise ValueError("年份或检索数量无效")
                if key == "limit":
                    options["per_page"] = min(100, value or 100)
                else:
                    options[key] = value
            return self.author_jobs.start(payload, options, data.get("refresh") is True)
        if action == "author_profile":
            if self.readonly:
                raise ValueError("只读模式，不能解析作者档案")
            payload = _validate_profile_payload(data)
            module = _author_profile_module()
            builder = getattr(module, "build_profile", None) if module else None
            if not callable(builder):
                raise ValueError("作者档案模块暂不可用")
            options = {}
            if data.get("previous_profile_token") not in (None, ""):
                if payload["fetch_homepage"]:
                    raise ValueError("修订代表作时请使用粘贴内容")
                options["previous"] = self._resolve_profile_token(
                    data["previous_profile_token"], query=payload["query"])
            from core import author_metadata
            with author_metadata.use(self.author_jobs.store.session(refresh=data.get("refresh") is True)):
                raw_profile = builder(payload, copy.deepcopy(self.ctx.config), **options)
            if not isinstance(raw_profile, dict):
                raise ValueError("作者档案解析结果格式无效")
            profile = explore_scholars.sanitize_profile(raw_profile)
            if not profile.get("name"):
                profile["name"] = payload["query"]
                profile = explore_scholars.sanitize_profile(profile)
            token = self._issue_profile_token(profile, payload["query"])
            return dict(profile=profile, profile_token=token)
        if action == "author_discover":
            query = data.get("query")
            if (
                not isinstance(query, str)
                or not query.strip()
                or len(query.strip()) > 300
            ):
                raise ValueError("请输入一个作者姓名、ORCID 或 OpenAlex 作者 ID")

            def optional_text(key, limit):
                raw = data.get(key)
                if raw is None:
                    return ""
                if not isinstance(raw, str):
                    raise ValueError(f"{key} 须为文本")
                text = raw.strip()
                if len(text) > limit:
                    raise ValueError(f"{key} 内容过长")
                return text

            profile = None
            raw_token = data.get("profile_token")
            if raw_token not in (None, ""):
                profile = self._resolve_profile_token(raw_token, query=query.strip())
            payload = {
                "query": query.strip(),
                "institution": " ".join(optional_text("institution", 200).split()),
                "department": " ".join(optional_text("department", 200).split()),
                "doi": optional_text("doi", 200),
                "coauthor": " ".join(optional_text("coauthor", 200).split()),
                "profile_text": optional_text("profile_text", 20000),
                # Discovery owns homepage validation and emits warnings for
                # unusable links; saved profiles still enforce strict URL rules.
                "homepage": optional_text("homepage", 1000),
            }
            if profile:
                if not payload["institution"]:
                    payload["institution"] = profile.get("institution") or ""
                if not payload["department"]:
                    payload["department"] = profile.get("department") or ""
                if not payload["coauthor"] and profile.get("coauthors"):
                    payload["coauthor"] = profile["coauthors"][0]
                if not payload["doi"]:
                    # A verified title may still lack a linked author. Prefer a
                    # reference that can actually identify the person's record.
                    for ref in profile.get("references") or []:
                        if isinstance(ref, dict) and ref.get("status") == "verified" and ref.get("doi"):
                            if not payload["doi"] or ref.get("author_ids"):
                                payload["doi"] = str(ref["doi"])[:200]
                            if ref.get("author_ids"):
                                break
                if not payload["profile_text"]:
                    clue_lines = []
                    if profile.get("topics"):
                        clue_lines.append("Research topics: " + ", ".join(profile["topics"][:10]))
                    if profile.get("coauthors"):
                        clue_lines.append("Coauthors: " + ", ".join(profile["coauthors"][:10]))
                    # These references have already been resolved in bulk.
                    # Replaying the first four via discovery distorts conflict
                    # checks when a professor has several split author IDs.
                    payload["profile_text"] = "\n".join(clue_lines)[:20000]
            module = _author_discovery_module()
            discover_fn = getattr(module, "discover", None) if module else None
            if not callable(discover_fn):
                raise ValueError("作者检索模块暂不可用")
            from core import author_metadata
            with author_metadata.use(self.author_jobs.store.session()):
                result = discover_fn(payload, copy.deepcopy(self.ctx.config))
            if not isinstance(result, dict):
                raise ValueError("作者检索结果格式无效")
            authors = [
                dict(item) for item in (result.get("authors") or [])
                if isinstance(item, dict)
            ]
            warnings = [str(w) for w in (result.get("warnings") or []) if str(w or "").strip()]
            if profile:
                def ref_paper(ref):
                    return {
                        "title": str(ref.get("title") or "")[:500],
                        "doi": str(ref.get("doi") or "")[:200],
                        "year": int(ref.get("year") or 0),
                    }

                def add_paper(candidate, ref):
                    papers = list(candidate.get("papers") or [])
                    paper = ref_paper(ref)
                    if not (paper["title"] or paper["doi"]):
                        return
                    for existing_paper in papers:
                        if not isinstance(existing_paper, dict):
                            continue
                        if paper["doi"] and str(existing_paper.get("doi") or "").lower() == paper["doi"].lower():
                            return
                        if paper["title"] and str(existing_paper.get("title") or "").strip().lower() == paper["title"].strip().lower():
                            return
                    papers.append(paper)
                    candidate["papers"] = papers[:30]

                target_refs = {}
                conflict_refs = {}
                loose_conflicts = []
                for ref in profile.get("references") or []:
                    if not isinstance(ref, dict):
                        continue
                    ids = []
                    for raw_id in ref.get("author_ids") or []:
                        aid = _normalize_author_id_safe(raw_id)
                        if aid and aid not in ids:
                            ids.append(aid)
                    status = str(ref.get("status") or "").lower()
                    if status == "verified":
                        for aid in ids:
                            target_refs.setdefault(aid, []).append(ref)
                    elif status in ("conflict", "ambiguous"):
                        if ids:
                            for aid in ids:
                                conflict_refs.setdefault(aid, []).append((ref, status))
                        else:
                            loose_conflicts.append((ref, status))
                target_ids = list(target_refs)
                by_id = {}
                for index, candidate in enumerate(authors):
                    cid = _normalize_author_id_safe(candidate.get("id") or candidate.get("openalex_id"))
                    if cid:
                        by_id[cid] = index
                for aid in target_ids:
                    refs = target_refs[aid]
                    marker = f"教授主页/简介代表作关联 {len(refs)} 篇"
                    index = by_id.get(aid)
                    if index is not None:
                        candidate = dict(authors[index])
                        evidence = list(candidate.get("evidence") or [])
                        for text in (marker, "教授主页/简介档案线索"):
                            if text not in evidence:
                                evidence.append(text)
                        candidate["evidence"] = evidence
                        ids = []
                        for raw_id in [candidate.get("id"), *(candidate.get("author_ids") or []), aid]:
                            norm = _normalize_author_id_safe(raw_id)
                            if norm and norm not in ids:
                                ids.append(norm)
                        if ids:
                            candidate["author_ids"] = ids[:20]
                        candidate["profile_reference_count"] = len(refs)
                        for ref in refs:
                            add_paper(candidate, ref)
                        if not candidate.get("affiliation") and profile.get("institution"):
                            candidate["affiliation"] = profile["institution"]
                        if not candidate.get("institution") and profile.get("institution"):
                            candidate["institution"] = profile["institution"]
                        if not candidate.get("department") and profile.get("department"):
                            candidate["department"] = profile["department"]
                        if not candidate.get("homepage") and profile.get("homepage"):
                            candidate["homepage"] = profile["homepage"]
                        if not candidate.get("coauthors") and profile.get("coauthors"):
                            candidate["coauthors"] = list(profile["coauthors"])
                        authors[index] = candidate
                    else:
                        aliases = [a for a in _profile_name_variants(profile) if a != profile.get("name")]
                        candidate = {
                            "id": aid,
                            "author_ids": [aid],
                            "name": profile.get("name") or payload["query"],
                            "affiliation": profile.get("institution") or "",
                            "affiliations": [profile["institution"]] if profile.get("institution") else [],
                            "institution": profile.get("institution") or "",
                            "department": profile.get("department") or "",
                            "homepage": profile.get("homepage") or "",
                            "works_count": 0,
                            "confidence": "high",
                            "evidence": ["教授主页/简介代表作核验", marker],
                            "conflicts": [],
                            "papers": [ref_paper(ref) for ref in refs if ref_paper(ref)["title"] or ref_paper(ref)["doi"]][:30],
                            "coauthors": list(profile.get("coauthors") or []),
                            "profile_reference_count": len(refs),
                        }
                        if aliases:
                            candidate["alias"] = aliases[0]
                        if profile.get("orcids"):
                            candidate["orcid"] = profile["orcids"][0]
                        by_id[aid] = len(authors)
                        authors.append(candidate)

                def conflict_reasons(entries):
                    refs = [entry[0] for entry in entries]
                    statuses = sorted({entry[1] for entry in entries})
                    reasons = []
                    for ref in refs:
                        reason = str(ref.get("reason") or "").strip()
                        if reason and reason not in reasons:
                            reasons.append(reason)
                    if not reasons:
                        reasons = ["主页代表作作者身份存在冲突或待核实"]
                    return refs, statuses, reasons

                def conflict_candidate(entries, aid=""):
                    refs, statuses, reasons = conflict_reasons(entries)
                    candidate = {
                        "id": aid,
                        "author_ids": [aid] if aid else [],
                        "name": profile.get("name") or payload["query"],
                        "affiliation": profile.get("institution") or "",
                        "affiliations": [profile["institution"]] if profile.get("institution") else [],
                        "institution": profile.get("institution") or "",
                        "department": profile.get("department") or "",
                        "homepage": profile.get("homepage") or "",
                        "works_count": 0,
                        "confidence": "conflict",
                        "evidence": [
                            f"主页代表作身份状态：{'/'.join(statuses)}，请独立核对",
                            f"教授主页/简介代表作关联 {len(refs)} 篇",
                        ],
                        "conflicts": reasons[:5],
                        "papers": [ref_paper(ref) for ref in refs if ref_paper(ref)["title"] or ref_paper(ref)["doi"]][:30],
                        "coauthors": list(profile.get("coauthors") or []),
                        "profile_reference_count": len(refs),
                    }
                    return candidate

                for aid, entries in conflict_refs.items():
                    if aid in by_id:
                        candidate = dict(authors[by_id[aid]])
                        refs, statuses, reasons = conflict_reasons(entries)
                        evidence = list(candidate.get("evidence") or [])
                        marker = f"主页代表作身份状态：{'/'.join(statuses)}，请独立核对"
                        if marker not in evidence:
                            evidence.append(marker)
                        candidate["evidence"] = evidence
                        conflicts = list(candidate.get("conflicts") or [])
                        for reason in reasons:
                            if reason not in conflicts:
                                conflicts.append(reason)
                        candidate["conflicts"] = conflicts[:10]
                        authors[by_id[aid]] = candidate
                        continue
                    candidate = conflict_candidate(entries, aid)
                    by_id[aid] = len(authors)
                    authors.append(candidate)
                if loose_conflicts:
                    authors.append(conflict_candidate(loose_conflicts))
                marker = "已结合教授主页/简介档案线索，请核对作者身份后选择"
                if marker not in warnings:
                    warnings.append(marker)
                if conflict_refs:
                    conflict_marker = "主页档案包含冲突或待核实的代表作，相关候选已单独列出，未按同名直接合并"
                    if conflict_marker not in warnings:
                        warnings.append(conflict_marker)
                for text in profile.get("warnings") or []:
                    text = str(text or "").strip()
                    if text and text not in warnings:
                        warnings.append(text)
            with self.connection() as db:
                scholars = explore_scholars.list_scholars(db)
            merged = explore_scholars.merge_discovered(
                {"authors": authors, "warnings": warnings},
                scholars,
                query=payload["query"],
                institution=payload["institution"],
            )
            if profile:
                merged["authors"].sort(key=lambda a: -int(a.get("profile_reference_count") or 0))
            return merged
        if action == "scholar_list":
            with self.connection() as db:
                return dict(scholars=explore_scholars.list_scholars(db))
        if action in ("scholar_save", "scholar_remove", "scholar_watch"):
            if self.readonly:
                raise ValueError("只读模式，不能修改我的学者档案")
            if action == "scholar_save":
                author = data.get("author")
                if not isinstance(author, dict):
                    raise ValueError("请选择要保存的学者")
                clean_author = {
                    k: v for k, v in author.items()
                    if k not in ("author_profile", "profile")
                }
                clean_author = explore_scholars.sanitize_candidate(clean_author)
                primary_id = clean_author["id"]
                selected_ids = clean_author["author_ids"]
                merge = data.get("merge_records") is True and len(selected_ids) > 1
                names = [
                    n for n in (
                        clean_author.get("name"), clean_author.get("alias"),
                    ) if isinstance(n, str) and n.strip()
                ]
                with self.connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    profile, _used = self._resolve_profile_context(
                        db, data, author_id=primary_id, author_ids=selected_ids, names=names,
                    )
                    if merge:
                        prior = explore_scholars.merge_bookmarks(db, clean_author)
                        primary_id = clean_author["id"]
                        if profile is None:
                            profile = prior or explore_scholars.basic_profile(
                                clean_author["name"], clean_author.get("institution", ""),
                                clean_author.get("department", ""),
                                aliases=[clean_author.get("alias") or ""],
                                orcids=[clean_author.get("orcid") or ""],
                            )
                    profile = _selected_profile(
                        profile, selected_ids, merge or data.get("author_selection_only") is True,
                    )
                    meta_scholar_id = ""
                    if profile is not None:
                        raw_sid = data.get("profile_scholar_id")
                        if raw_sid not in (None, ""):
                            try:
                                meta_scholar_id = explore_scholars.normalize_author_id(
                                    str(raw_sid)
                                )
                            except ValueError:
                                meta_scholar_id = ""
                        if merge or not meta_scholar_id:
                            meta_scholar_id = primary_id
                    explore_scholars.save_scholar(
                        db,
                        clean_author,
                        stamp(),
                        author_profile=profile,
                        profile_scholar_id=meta_scholar_id,
                        profile_eid=data.get("profile_eid") or "",
                    )
                    scholars = explore_scholars.list_scholars(db)
                return dict(ok=True, scholars=scholars)
            if action == "scholar_remove":
                author_id = explore_scholars.normalize_author_id(
                    data.get("author_id")
                )
                with self.connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    explore_scholars.remove_scholar(db, author_id)
                    scholars = explore_scholars.list_scholars(db)
                return dict(ok=True, scholars=scholars)
            author_id = explore_scholars.normalize_author_id(data.get("author_id"))
            enabled = data.get("enabled")
            if type(enabled) is not bool:
                raise ValueError("enabled 参数必须为布尔值")
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                explore_scholars.watch_scholar(db, author_id, enabled, stamp())
                scholars = explore_scholars.list_scholars(db)
            return dict(ok=True, scholars=scholars)
        if action == "author_decision":
            return self._author_decision(data)
        if action == "author_review":
            return self._author_review(data)
        if action == "create":
            return self.launch(data)
        if action == "deleteArchived":
            if data.get("confirm") is not True:
                raise ValueError("请确认永久删除已归档探索")
            raw_ids = data.get("ids")
            if not isinstance(raw_ids, list) or not raw_ids:
                raise ValueError("请选择要永久删除的已归档探索")
            ids = []
            seen = set()
            for raw in raw_ids:
                if type(raw) is not int or raw <= 0 or raw > 9007199254740991:
                    raise ValueError("探索编号必须为正整数")
                if raw in seen:
                    raise ValueError("探索编号不能重复")
                seen.add(raw)
                ids.append(raw)
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                found = {}
                for start in range(0, len(ids), 500):
                    chunk = ids[start:start + 500]
                    marks = ",".join("?" for _ in chunk)
                    for row in db.execute(
                        f"SELECT id,archived,status FROM explorations WHERE id IN ({marks})",
                        chunk,
                    ).fetchall():
                        found[row["id"]] = row
                if any(eid not in found for eid in ids):
                    raise ValueError("部分已归档探索不存在或已删除，本次未删除任何记录")
                if any(found[eid]["archived"] != 1 for eid in ids):
                    raise ValueError("只能永久删除已归档探索，本次未删除任何记录")
                if any(found[eid]["status"] == "running" for eid in ids):
                    raise ValueError("运行中的探索不能永久删除，本次未删除任何记录")
                cursor = db.executemany(
                    "DELETE FROM explorations WHERE id=? AND archived=1 AND status IS NOT 'running'",
                    [(eid,) for eid in ids],
                )
                if cursor.rowcount != len(ids):
                    raise ValueError("部分探索未能删除，本次未删除任何记录")
            return dict(
                ok=True,
                deleted=len(ids),
                message=f"已永久删除 {len(ids)} 条已归档探索",
            )
        eid = int(data.get("id") or 0)
        if not eid:
            raise ValueError("缺少探索编号")
        if action == "update":
            return self.launch({}, eid)
        if action == "stop":
            with self.runs_lock:
                st = self.active_runs.get(eid)
                if st:
                    st["cancel"].set()
                    return dict(ok=True, message="正在停止并保留已获取的文献…")
            return dict(ok=True, message="当前没有正在进行的检索")
        if action == "retryCitation":
            return self.launch_continue(eid, version=int(data.get("version") or 0),
                                        retry_citation=True, seed_key=str(data.get("seed_key") or ""))
        if action == "continue":
            return self.launch_continue(
                eid,
                version=int(data.get("version") or 0),
                pause_every=data.get("pause_every"),
            )
        if action == "finishMore":
            ver = int(data.get("version") or 0)
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                item = self.item(db, eid)
                ver = ver or item["version"]
                vrow = db.execute(
                    "SELECT info FROM explore_versions WHERE eid=? AND version=?",
                    (eid, ver),
                ).fetchone()
                if vrow:
                    info = json.loads(vrow["info"] or "{}")
                    info["has_more"] = False
                    info["paused_reason"] = ""
                    db.execute(
                        "UPDATE explore_versions SET info=? WHERE eid=? AND version=?",
                        (dump(info), eid, ver),
                    )
            return dict(ok=True, message="已结束本版续拉")
        if action in ("edit", "delete"):
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                item = self.item(db, eid)
                if action == "delete":
                    if item["status"] == "running":
                        raise ValueError("请在检索结束后删除")
                    db.execute("DELETE FROM explorations WHERE id=?", (eid,))
                else:
                    name = str(data.get("name", item["name"])).strip()
                    interval = int(data.get("interval", item["interval"]))
                    flags = [data.get(k, item[k]) for k in ("starred", "archived")]
                    if (
                        not name
                        or len(name) > 180
                        or interval not in (0, 1, 7, 30)
                        or not all(isinstance(x, bool) for x in flags)
                    ):
                        raise ValueError("请检查名称、收藏状态或更新间隔")
                    if item.get("agent") and interval != 0:
                        raise ValueError("智能体探索每次更新会调用模型，不支持自动追踪更新")
                    due = (
                        stamp(interval) if interval != item["interval"] else item["due"]
                    )
                    threshold = data.get("highlight", item.get("highlight"))
                    if threshold is not None and not 0 <= float(threshold) <= 10:
                        raise ValueError("精选分数必须在 0 至 10 之间")
                    params = params_for(item, validate_adaptive=False)
                    if any(k in data for k in ("profile_token", "profile_scholar_id", "profile_eid")):
                        primary = item.get("author_id") or (item.get("author_ids") or [""])[0]
                        if not primary:
                            raise ValueError("仅作者检索可复用作者档案")
                        names = [
                            n for n in (
                                item.get("author_name") or "",
                                item.get("query") or "",
                            ) if n
                        ]
                        profile, _used = self._resolve_profile_context(
                            db, data,
                            query=item.get("query") or "",
                            author_name=item.get("author_name") or "",
                            author_id=primary,
                            author_ids=item.get("author_ids") or [],
                            names=names,
                        )
                        if profile:
                            params["author_profile"] = profile
                            params["author_evidence"] = True
                            params["profile_eid"] = eid
                            if (
                                not data.get("profile_token")
                                and data.get("profile_scholar_id") not in (None, "")
                            ):
                                try:
                                    params["profile_scholar_id"] = (
                                        explore_scholars.normalize_author_id(
                                            str(data.get("profile_scholar_id"))
                                        )
                                    )
                                except ValueError:
                                    pass
                    params["highlight"] = (
                        None if threshold is None else float(threshold)
                    )
                    db.execute(
                        "UPDATE explorations SET name=?,starred=?,archived=?,interval=?,due=?,params=? WHERE id=?",
                        (name, *flags, interval, due, dump(params), eid),
                    )
            return dict(
                ok=True, message="已删除探索记录" if action == "delete" else "已更新"
            )
        if action == "journalSupplement":
            return journal_links.supplement(self, eid, int(data.get("version") or 0), data.get("keys"))
        if action == "readExcel":
            details = self.read(eid, int(data.get("version") or 0))
            details["papers"] = [
                p for p in details.get("papers") or []
                if not (
                    isinstance(p.get("author_identity"), dict)
                    and str(p["author_identity"].get("status") or "") in ("review", "excluded")
                )
            ]
            return explore_read.spreadsheet(details)
        if action == "export":
            from utils.citation import export_papers

            details = self.read(eid, int(data.get("version") or 0))
            all_papers = details["papers"]
            req_keys = data.get("keys")
            if isinstance(req_keys, list) and req_keys:
                by_key = {p["key"]: p for p in all_papers}
                chosen = [by_key[k] for k in req_keys if isinstance(k, str) and k in by_key]
            else:
                chosen = [
                    p for p in all_papers
                    if not (
                        isinstance(p.get("author_identity"), dict)
                        and str(p["author_identity"].get("status") or "") in ("review", "excluded")
                    )
                ]
            topic_name = str((details.get("item") or {}).get("name") or "")
            out = export_papers(
                chosen,
                fmt=str(data.get("format") or "ris"),
                include_abstract=bool(data.get("include_abstract", True)),
                include_notes=bool(data.get("include_notes", True)),
                include_tags=bool(data.get("include_tags", True)),
                only_with_doi=bool(data.get("only_with_doi", False)),
                doi_style=str(data.get("doi_style") or "plain"),
                doi_sep=str(data.get("doi_sep") or "newline"),
                topic_tag=topic_name,
                filename_prefix=f"explore_{eid}_v{details.get('version') or 1}",
            )
            return dict(ok=True, **out)
        if action not in ("readBatch", "score", "ask", "save", "zotero", "translate", "abstracts", "translateAbstract"):
            raise ValueError("不支持的操作")
        keys = data.get("keys")
        limit = {"readBatch": 200, "abstracts": 200, "translateAbstract": 3, "translate": 10, "ask": 20, "score": 20, "zotero": 50, "save": 200}[
            action
        ]
        if (
            not isinstance(keys, list)
            or not 1 <= len(keys) <= limit
            or not all(isinstance(k, str) for k in keys)
        ):
            raise ValueError(f"请选择 1 至 {limit} 篇论文")
        version = int(data.get("version") or 0)
        if version <= 0:
            raise ValueError("请指定检索版本")
        details = self.read(eid, version)
        selected = set(keys)
        papers = [p for p in details["papers"] if p["key"] in selected]
        if len(papers) != len(selected):
            raise ValueError("论文与检索版本不匹配，请刷新")
        if action in ("save", "zotero") and any(
            p.get("identity_warning") or explore_identity.excluded(p) for p in papers
        ):
            raise ValueError(
                "所选候选包含附件或非研究性条目，无法保存或导入 Zotero；请更新检索后重试"
            )
        config = copy.deepcopy(self.ctx.config)
        if action == "readBatch":
            return self.readings.start(details, papers, config, data.get("focus"))
        if action == "abstracts":
            return self.abstracts.start(eid, version, papers, config)
        if action == "translateAbstract":
            return explore_abstracts.translate(self.connection, config, papers)
        item = details["item"]
        query = _topic(item, details.get("seed"))
        if action == "ask":
            question = str(data.get("question") or "").strip()
            if not 1 <= len(question) <= 3000:
                raise ValueError("请输入 1 至 3000 字的问题")
            answer = explore_ai.ask(config, query, papers, question)
            with self.connection() as db:
                db.execute(
                    "INSERT INTO explore_answers VALUES(?,?,?,?,?,?,?)",
                    (
                        eid,
                        version,
                        stamp(),
                        question,
                        answer,
                        explore_ai.model_name(config),
                        dump(keys),
                    ),
                )
            return dict(ok=True, message="调研结果已保存")
        if action == "translate":
            pending = [p for p in papers if not p.get("title_zh")]
            if pending:
                translations = explore_ai.translate_titles(config, pending)
                if not translations:
                    raise ValueError("未取得有效的中文译名，请检查模型输出")
                with self.connection() as db:
                    for p in pending:
                        if p["rank"] in translations:
                            db.execute(
                                """UPDATE explore_hits SET ai=json_set(ai,
                                '$.title_zh',?,'$.title_model',?,'$.title_time',?)
                                WHERE eid=? AND version=? AND key=?
                                AND coalesce(json_extract(ai,'$.title_zh'),'')=''""",
                                (
                                    translations[p["rank"]],
                                    explore_ai.model_name(config),
                                    stamp(),
                                    eid,
                                    version,
                                    p["key"],
                                ),
                            )
            latest = self.read(eid, version)["papers"]
            return dict(
                ok=True,
                titles=[
                    {
                        k: p.get(k)
                        for k in ("key", "title_zh", "title_model", "title_time")
                    }
                    for p in latest
                    if p["key"] in selected and p.get("title_zh")
                ],
            )
        if action == "score":
            results = explore_ai.score(config, query, papers)
            errors = [r["error"] for r in results if r.get("error")]
            if len(errors) == len(papers):
                raise ValueError(errors[0])
            with self.connection() as db:
                if len(papers) != len(results):
                    raise ValueError("评分结果数量与输入论文不一致")
                for p, r in zip(papers, results):
                    if not r.get("error"):
                        r = dict(r, _score_input=_score_input(p, query))
                        if p.get("title_zh"):
                            r.update(
                                title_zh=p["title_zh"],
                                title_model=p.get("title_model") or p.get("model"),
                                title_time=p.get("title_time"),
                            )
                        db.execute(
                            "UPDATE explore_hits SET ai=json_patch(ai,?) WHERE eid=? AND version=? AND key=?",
                            (dump(r), eid, version, p["key"]),
                        )
            msg = f"已评估 {len(papers)-len(errors)} 篇"
            if errors:
                msg += f"，{len(errors)} 篇失败：{errors[0]}"
            return dict(ok=True, message=msg)
        with self.library_lock:
            if action == "zotero" and any(not p.get("doi") for p in papers):
                raise ValueError(
                    "所选论文缺少 DOI，无法可靠查重，请取消勾选无 DOI 的条目"
                )
            added = 0
            for p in papers:
                with self.connection() as db:
                    existing = article_row(db, p)
                    if existing:
                        added += promote(db, [existing["id"]])
                if existing:
                    p.update(article_id=existing["id"], zotero_key=existing["zotero_key"])
                else:
                    aid = self.ctx.db.save_manual_article(
                        dict(
                            p,
                            pub_date=str(p.get("year") or ""),
                            relevance=p.get("ai_score", p["score"]),
                        ),
                        score_origin="explore_ai" if "ai_score" in p else "explore_search",
                    )
                    if not aid:
                        raise ValueError(f"已新增 {added} 篇，部分记录冲突，请刷新核对")
                    p.update(article_id=aid, zotero_key=None)
                    added += 1
            msg = f"新增入库 {added} 篇，已有 {len(papers)-added} 篇"
            if action == "zotero":
                from integrations.explore_zotero import CollectionError, push_detailed

                try:
                    result = push_detailed(config, data, papers, self.ctx.db, check_sync=True)
                except CollectionError as exc:
                    raise ValueError(msg + "。" + str(exc)) from None
                except Exception as exc:
                    log.warning("探索导出失败 (%s)", type(exc).__name__)
                    raise ValueError(
                        msg + "。Zotero 导入未完成，请检查连接、写入权限和分类后重试"
                    ) from None
                return dict(
                    ok=True,
                    message=msg + "。" + result["report"],
                    cloud_saved=True,
                    zotero_sync=result["sync"],
                    zotero_target=result["target"],
                )
            return dict(ok=True, message=msg)
