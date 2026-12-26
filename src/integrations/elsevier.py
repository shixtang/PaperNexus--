"""Elsevier 官方摘要 API（仅摘要，绝不下载全文）。

- ScienceDirect Article Retrieval（首选）: view=META_ABS
- Scopus Abstract Retrieval（兜底）: abstracts-retrieval-response

凭据优先读 config["elsevier"]，回退环境变量；占位符视为未配置。
所有函数绝不抛异常、绝不泄露 Key / insttoken。
"""

import os
import re
import threading
import time
from urllib.parse import quote

import requests

from core import explore_authors
from core.rate_limiter import get_domain_limiter

ELSEVIER_PREFIXES = (
    "10.1016/",
    "10.1006/",
    "10.1053/",
    "10.1054/",
    "10.1067/",
    "10.1078/",
)

_DOI_RE = re.compile(r"10\.\d{4,9}/\S+")
_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.I)

# 占位符标记（不区分大小写）；your_ 覆盖 YOUR_ / YOUR_KEY / your_
_PLACEHOLDER_MARKERS = ("填入", "your_", "example", "placeholder")

# 模块级熔断时间（time.monotonic 基准，线程安全）
_disabled_until = 0.0
_state_lock = threading.Lock()


def _is_placeholder(value):
    low = str(value or "").lower()
    return any(marker in low for marker in _PLACEHOLDER_MARKERS)


def _from_config(config, field, envvar):
    node = (config or {}).get("elsevier")
    raw = node.get(field) if isinstance(node, dict) else ""
    if not raw:
        raw = os.environ.get(envvar)
    if raw is None:
        return ""
    value = str(raw).strip()
    return "" if _is_placeholder(value) else value


def api_key(config=None):
    """优先 config["elsevier"]["api_key"]，回退 ELSEVIER_API_KEY；占位符视为空。"""
    return _from_config(config, "api_key", "ELSEVIER_API_KEY")


def inst_token(config=None):
    """优先 config["elsevier"]["inst_token"]，回退 ELSEVIER_INST_TOKEN；占位符视为空。"""
    return _from_config(config, "inst_token", "ELSEVIER_INST_TOKEN")


def is_elsevier_doi(doi):
    """去掉 DOI 前缀/doi: 前缀并转小写后，判断是否属于 Elsevier 前缀。"""
    text = re.sub(
        r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)",
        "",
        str(doi or "").strip().lower(),
    )
    return text.startswith(ELSEVIER_PREFIXES)


def _strip_copyright(text):
    """裁掉末尾版权声明（© 或 Copyright ©，其后到结尾 <= 200 字符）。"""
    cpos = text.rfind("©")
    if cpos < 0:
        return text
    low = text.lower()
    rpos = low.rfind("copyright", 0, cpos + 1)
    marker = cpos
    if rpos >= 0 and cpos - rpos <= 12:
        marker = rpos
    if len(text) - marker <= 200:
        return text[:marker].strip()
    return text


def _clean(text):
    """清洗 Elsevier 返回的摘要文本；非 str 或过短返回空字符串。"""
    if not isinstance(text, str):
        return ""
    t = re.sub(r"^abstract\b[\s:.\-]*", "", " ".join(text.split()), flags=re.I).strip()
    t = _strip_copyright(t)
    return t if len(t) >= 80 else ""


def _set_disabled(seconds):
    global _disabled_until
    with _state_lock:
        _disabled_until = max(_disabled_until, time.monotonic() + max(0.0, seconds))


def _reset_state():
    """清空模块级停用时间（供单测使用）。"""
    global _disabled_until
    with _state_lock:
        _disabled_until = 0.0


def _retry_after_seconds(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return 600
    return max(0.0, min(seconds, 3600))


def _rate_limit_reset_seconds(value):
    try:
        reset = float(value)
    except (TypeError, ValueError):
        return 600
    return max(60, min(reset - time.time(), 3600))


def _empty():
    return {"abstract": "", "abstract_source": "", "abstract_url": "", "error": ""}


def _extract(data, path):
    node = data
    for part in path:
        node = node[part]
    return node


def fetch_abstract(doi, key, insttoken="", timeout=(5, 15)):
    """按 DOI 取 Elsevier 摘要；永不抛异常，凭据绝不进入返回值/错误/日志。"""
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", str(doi or "").strip().lower())
    if not _DOI_RE.fullmatch(doi):
        return _empty()
    key = (key or "").strip()
    if not key:
        return _empty()
    with _state_lock:
        disabled = _disabled_until
    if time.monotonic() < disabled:
        return dict(
            _empty(),
            error="Elsevier API 暂停使用（限流或鉴权失败）",
        )

    headers = {
        "X-ELS-APIKey": key,
        "Accept": "application/json",
        "User-Agent": "Daily-Paper-Digest/1.0",
    }
    insttoken = (insttoken or "").strip()
    if insttoken:
        headers["X-ELS-Insttoken"] = insttoken

    limiter = get_domain_limiter()
    endpoints = (
        (
            "https://api.elsevier.com/content/article/doi/" + quote(doi, safe="/()"),
            {"view": "META_ABS"},
            ("full-text-retrieval-response", "coredata", "dc:description"),
            "Elsevier ScienceDirect API",
        ),
        (
            "https://api.elsevier.com/content/abstract/doi/" + quote(doi, safe="/()"),
            None,
            ("abstracts-retrieval-response", "coredata", "dc:description"),
            "Elsevier Scopus API",
        ),
    )

    for url, params, path, source in endpoints:
        with _state_lock:
            disabled = _disabled_until
        if time.monotonic() < disabled:
            return dict(
                _empty(),
                error="Elsevier API 暂停使用（限流或鉴权失败）",
            )
        if not limiter.acquire(url, timeout=8):
            return dict(_empty(), error="本地请求限流")
        try:
            with requests.get(
                url,
                params=params,
                headers=headers,
                allow_redirects=False,
                timeout=timeout,
            ) as resp:
                status = resp.status_code
                if status in (401, 403):
                    _set_disabled(3600)
                    return dict(_empty(), error="Elsevier API Key 无效或无权限")
                if status == 429:
                    limiter.notify_throttled(url, 429)
                    _set_disabled(_retry_after_seconds(resp.headers.get("Retry-After")))
                    return dict(_empty(), error="Elsevier API 限流")
                if status == 200:
                    rem = resp.headers.get("X-RateLimit-Remaining")
                    if rem is not None:
                        try:
                            if int(str(rem).strip()) <= 0:
                                _set_disabled(
                                    _rate_limit_reset_seconds(
                                        resp.headers.get("X-RateLimit-Reset")
                                    )
                                )
                        except ValueError:
                            pass
                    try:
                        data = resp.json()
                    except Exception:
                        return dict(_empty(), error="Elsevier 请求失败")
                    try:
                        text = _clean(_extract(data, path))
                    except (KeyError, TypeError, IndexError):
                        text = ""
                    if text:
                        return dict(
                            _empty(),
                            abstract=text,
                            abstract_source=source,
                            abstract_url="https://doi.org/" + doi,
                        )
                    continue  # 未拿到有效摘要，尝试下一个端点
                if status == 404:
                    continue  # 未收录，尝试下一个端点
                return dict(_empty(), error=f"Elsevier HTTP {status}")
        except requests.RequestException:
            return dict(_empty(), error="Elsevier 请求失败")

    return _empty()


_SCOPUS_STOP = frozenset(
    "a an and the in of for with by to at on or from is are as using via through "
    "into over under between study research investigation analysis behavior behaviour "
    "effect effects micro microscopic macroscopic mechanism mechanisms "
    "simulation simulations modeling modelling approach method methods "
    "property properties system systems".split()
)


def build_scopus_query(text, *, start_year=0, end_year=0, kind="", issns=None,
                       author_query="", author_id=""):
    """Build a safe Scopus query string from plain English terms and/or an author."""
    parts = []
    cleaned = re.sub(r'[()"{}\[\]\\:*?]', " ", str(text or ""))
    raw_tokens = [t for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-/+]*", cleaned) if len(t) >= 2]
    tokens = []
    seen = set()
    for t in raw_tokens:
        low = t.lower()
        if low in seen:
            continue
        seen.add(low)
        tokens.append(t)
    # Scopus treats spaces/AND strictly; drop filler modifiers when >=3 core terms remain.
    if len(tokens) > 3:
        narrowed = [t for t in tokens if t.lower() not in _SCOPUS_STOP]
        if len(narrowed) >= 3:
            tokens = narrowed
    if tokens:
        if len(tokens) <= 4:
            expr = " AND ".join(tokens)
        else:
            # Keep first 3 core terms with AND, remaining modifiers with OR for balanced recall.
            expr = " AND ".join(tokens[:3]) + " AND (" + " OR ".join(tokens[3:10]) + ")"
        parts.append(f"TITLE-ABS-KEY({expr})")
    clean_id = re.sub(r"\D", "", str(author_id or ""))
    if clean_id:
        parts.append(f"AU-ID({clean_id})")
    else:
        clean_author = re.sub(r'[()"{}\[\]\\:*?]', " ", str(author_query or ""))
        clean_author = " ".join(clean_author.split())
        if clean_author:
            parts.append(f'AUTH("{clean_author}")')
    if not parts:
        return ""
    if start_year:
        parts.append(f"PUBYEAR > {int(start_year) - 1}")
    if end_year:
        parts.append(f"PUBYEAR < {int(end_year) + 1}")
    if kind == "article":
        parts.append("DOCTYPE(ar)")
    elif kind == "review":
        parts.append("DOCTYPE(re)")
    clean_issns = [re.sub(r"[^0-9X]", "", str(x or "").upper()) for x in (issns or [])]
    clean_issns = [x for x in clean_issns if len(x) == 8]
    if clean_issns:
        parts.append("(" + " OR ".join(f"ISSN({x})" for x in clean_issns[:50]) + ")")
    return " AND ".join(parts)


def _normalize_scopus_entry(entry):
    if not isinstance(entry, dict) or entry.get("error"):
        return None
    title = " ".join(str(entry.get("dc:title") or "").split()).strip()
    if not title:
        return None
    doi = re.sub(
        r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)",
        "",
        str(entry.get("prism:doi") or "").strip().lower(),
    )
    if doi and not _DOI_RE.fullmatch(doi):
        doi = ""
    authors = []
    raw_authors = entry.get("author")
    if isinstance(raw_authors, list):
        for a in raw_authors:
            if not isinstance(a, dict):
                continue
            name = str(a.get("authname") or "").strip()
            if not name:
                given = str(a.get("given-name") or "").strip()
                surname = str(a.get("surname") or "").strip()
                name = " ".join(x for x in (given, surname) if x)
            if name:
                authors.append(name)
    if not authors and entry.get("dc:creator"):
        authors = [str(entry["dc:creator"]).strip()]
    cover = str(entry.get("prism:coverDate") or "")
    ym = re.match(r"(\d{4})", cover)
    year = int(ym.group(1)) if ym else 0
    issns = []
    for field in ("prism:issn", "prism:eIssn"):
        raw = str(entry.get(field) or "").strip().upper()
        for tok in re.findall(r"[0-9]{4}-?[0-9]{3}[0-9X]", raw):
            norm = tok if "-" in tok else tok[:4] + "-" + tok[4:]
            if norm not in issns:
                issns.append(norm)
    subtype = str(entry.get("subtype") or "").strip().lower()
    ptype = "review" if subtype == "re" else ("article" if subtype == "ar" else "")
    abstract = _clean(entry.get("dc:description"))
    try:
        citations = int(entry.get("citedby-count") or 0)
    except (TypeError, ValueError):
        citations = 0
    oa_flag = entry.get("openaccessFlag")
    if isinstance(oa_flag, str):
        oa = oa_flag.lower() in ("true", "1", "yes")
    else:
        oa = bool(oa_flag)
    url = f"https://doi.org/{doi}" if doi else ""
    if not url:
        for link in entry.get("link") or []:
            if isinstance(link, dict) and link.get("@ref") == "scopus" and link.get("@href"):
                url = str(link["@href"])
                break
    out = dict(
        doi=doi,
        title=title,
        authors=", ".join(authors),
        journal=str(entry.get("prism:publicationName") or "").strip(),
        issns=issns,
        year=year,
        abstract=abstract,
        citations=citations,
        oa=oa,
        type=ptype,
        url=url,
        sources=["scopus"],
        author_items=explore_authors.from_scopus_authors(
            entry.get("author"), entry.get("dc:creator") or ""
        ),
    )
    if abstract:
        out["abstract_source"] = "Elsevier Scopus API"
        out["abstract_url"] = url
    return out


_SCOPUS_MAX_START = 5000


def search_scopus(
    text,
    key,
    *,
    insttoken="",
    start_year=0,
    end_year=0,
    kind="",
    issns=None,
    offset=0,
    limit=25,
    cursor_state=None,
    sort="relevancy",
    timeout=(5, 20),
    author_query="",
    author_id="",
):
    """Search Scopus via Elsevier API with view=COMPLETE (fallback STANDARD).

    Uses ``start`` pagination when sorting by ``relevancy`` (Scopus's ``cursor``
    mode silently breaks relevancy ranking), capped at 5000 results per query.
    Other sort orders use deep ``cursor`` pagination with automatic ``start`` fallback.
    """
    key = (key or "").strip()
    if not key:
        raise ValueError("未配置 Elsevier API Key")
    with _state_lock:
        disabled = _disabled_until
    if time.monotonic() < disabled:
        raise ValueError("Elsevier API 暂停使用（限流或鉴权失败）")
    query = build_scopus_query(text, start_year=start_year, end_year=end_year, kind=kind, issns=issns,
                               author_query=author_query, author_id=author_id)
    if not query:
        return [], False

    url = "https://api.elsevier.com/content/search/scopus"
    headers = {
        "X-ELS-APIKey": key,
        "Accept": "application/json",
        "User-Agent": "Daily-Paper-Digest/1.0",
    }
    insttoken = (insttoken or "").strip()
    if insttoken:
        headers["X-ELS-Insttoken"] = insttoken

    state = cursor_state if isinstance(cursor_state, dict) else {}
    view = str(state.get("view") or "COMPLETE")
    count = min(25, max(1, int(limit or 25))) if view == "COMPLETE" else min(100, max(1, int(limit or 25)))
    cursor = str(state.get("cursor") or "*")
    sort_val = str(sort or "").strip()
    relevancy_sort = sort_val.lstrip("+-").lower() == "relevancy"
    use_start = bool(state.get("use_start") or relevancy_sort)
    start_offset = max(0, int(offset or 0))
    if use_start and start_offset >= _SCOPUS_MAX_START:
        return [], False
    limiter = get_domain_limiter()

    for attempt_view in ((view, "STANDARD") if view == "COMPLETE" else (view,)):
        req_count = min(25, count) if attempt_view == "COMPLETE" else count
        params = {"query": query, "count": req_count, "view": attempt_view}
        if sort_val:
            params["sort"] = sort_val
        if use_start:
            params["start"] = start_offset
        else:
            params["cursor"] = cursor
        if not limiter.acquire(url, timeout=8):
            raise ValueError("本地请求限流")
        try:
            with requests.get(url, params=params, headers=headers, allow_redirects=False, timeout=timeout) as resp:
                status = resp.status_code
                if status in (401, 403):
                    if attempt_view == "COMPLETE":
                        state["view"] = "STANDARD"
                        continue
                    _set_disabled(3600)
                    raise ValueError(f"HTTP {status}")
                if status == 429:
                    limiter.notify_throttled(url, 429)
                    _set_disabled(_retry_after_seconds(resp.headers.get("Retry-After")))
                    raise ValueError("HTTP 429")
                if status == 400 and not use_start and "cursor" in params:
                    state["use_start"] = True
                    use_start = True
                    params.pop("cursor", None)
                    params["start"] = start_offset
                    with requests.get(url, params=params, headers=headers, allow_redirects=False, timeout=timeout) as r2:
                        if r2.status_code != 200:
                            raise ValueError(f"HTTP {r2.status_code}")
                        data = r2.json()
                elif status == 400 and use_start and start_offset > 0:
                    # Reached Scopus start-offset pagination cap for this account/query.
                    return [], False
                elif status != 200:
                    raise ValueError(f"HTTP {status}")
                else:
                    rem = resp.headers.get("X-RateLimit-Remaining")
                    if rem is not None:
                        try:
                            if int(str(rem).strip()) <= 0:
                                _set_disabled(
                                    _rate_limit_reset_seconds(resp.headers.get("X-RateLimit-Reset"))
                                )
                        except ValueError:
                            pass
                    data = resp.json()
        except requests.RequestException:
            raise ValueError("连接失败或响应无效") from None

        sr = (data or {}).get("search-results") or {}
        entries = sr.get("entry") or []
        if not isinstance(entries, list):
            return [], False
        papers = []
        for entry in entries:
            norm = _normalize_scopus_entry(entry)
            if norm:
                papers.append(norm)
        cur_obj = sr.get("cursor") or {}
        next_cur = str(cur_obj.get("@next") or "")
        total_raw = sr.get("opensearch:totalResults")
        try:
            total = int(total_raw) if total_raw is not None else None
        except (TypeError, ValueError):
            total = None
        if not use_start:
            has_more = bool(next_cur and next_cur != cursor and len(entries) >= req_count)
            if has_more:
                state["cursor"] = next_cur
        else:
            next_offset = start_offset + len(entries)
            if next_offset >= _SCOPUS_MAX_START:
                has_more = False
            elif total is not None:
                has_more = bool(papers) and next_offset < total
            else:
                has_more = bool(papers) and len(entries) >= req_count
        state["view"] = attempt_view
        return papers, has_more
    return [], False
