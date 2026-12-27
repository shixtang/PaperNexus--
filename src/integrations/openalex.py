"""
openalex.py - OpenAlex API 封装（无密钥使用页码，配置密钥后支持游标）

职责：
- DOI → OpenAlex work 详情
- 引文追踪：某文献的新引用列表
- 作者检索与作者新文章
统一返回与库内 article dict 兼容的规范化结构，供追踪流水线直接入库。
"""
import email.utils
import logging
import random
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional

import requests

from core.rate_limiter import get_domain_limiter

logger = logging.getLogger(__name__)

OPENALEX_BASE = "https://api.openalex.org"
OPENALEX_URL = f"{OPENALEX_BASE}/works"
_MAILTO = "your@email.com"
_API_KEY = ""
_session = requests.Session()
_request_config: dict[str, Any] = {}
_openalex_lock = threading.Lock()
_cooldown_lock = threading.Lock()
_cooldown_until = 0.0
# A throttled client may receive hours-long Retry-After values; sleeping the raw
# value serializes the whole pipeline. Shared cooldown caps are always applied.
MAX_COOLDOWN_SECONDS = 60.0
# Actual sleeps stay short: if the server demands more, fail fast instead of
# stalling the serial source group (cooldown still gates sibling sources).
_SLEEP_CAP_SECONDS = 60.0


def set_polite_email(email: str) -> None:
    """OpenAlex 礼貌池：带 mailto 可获得更高速率限制。"""
    global _MAILTO
    if email and email != "your@email.com":
        _MAILTO = email


def set_api_key(api_key: str) -> None:
    """OpenAlex 可选 API key：官方文档称非必需，但付费/更高额度账号需要。"""
    global _API_KEY
    _API_KEY = (api_key or "").strip()


def configure(config: Optional[dict[str, Any]] = None) -> None:
    """设置 OpenAlex 共享限速与认证所需的运行时配置。"""
    global _request_config
    _request_config = config or {}
    set_api_key((_request_config.get("openalex") or {}).get("api_key") or "")


def _retry_after(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        try:
            when = email.utils.parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


def _set_cooldown(seconds: float) -> None:
    """Record the earliest next-allowed request, capped to stay responsive."""
    global _cooldown_until
    with _cooldown_lock:
        _cooldown_until = max(_cooldown_until, time.monotonic() + min(seconds, MAX_COOLDOWN_SECONDS))


def _wait_cooldown() -> None:
    with _cooldown_lock:
        wait = max(0.0, _cooldown_until - time.monotonic())
    if wait:
        time.sleep(wait)


def retry_wait_seconds(seconds: float) -> float:
    """The wait any caller may sleep for, always capped like the cooldown."""
    return max(0.0, min(float(seconds), _SLEEP_CAP_SECONDS))


def is_cooling_down() -> bool:
    """True while another caller's 429 cooldown still applies (batch fast-fail)."""
    with _cooldown_lock:
        return time.monotonic() < _cooldown_until


def _redact(text: str) -> str:
    """Remove API key material from logs and exception messages."""
    value = str(text or "")
    if _API_KEY:
        value = value.replace(_API_KEY, "***")
    return re.sub(r"(api_key=)[^&\s'\"]+", r"\1***", value)


def _get(path: str, params: dict[str, Any], *, timeout: int = 20) -> Optional[dict[str, Any]]:
    """请求 OpenAlex；共享限速、串行门控并尊重 429 Retry-After（封顶等待）。"""
    params = {**params, "mailto": _MAILTO}
    if _API_KEY:
        params["api_key"] = _API_KEY
    last_error: Exception | None = None
    limiter = get_domain_limiter(_request_config)
    for attempt in range(3):
        retry_wait = 0.0
        with _openalex_lock:
            _wait_cooldown()
            if not limiter.acquire(OPENALEX_URL, timeout=60):
                raise RuntimeError(f"OpenAlex rate_limited: limiter timeout ({path})")
            try:
                resp = _session.get(f"{OPENALEX_BASE}{path}", params=params, timeout=timeout)
            except Exception as exc:  # noqa: BLE001
                safe = _redact(str(exc))
                last_error = RuntimeError(safe)
                logger.warning("OpenAlex 请求失败 (%s/%s): %s", attempt + 1, 3, safe)
                retry_wait = 1.5 * (attempt + 1)
            else:
                status = getattr(resp, "status_code", 0)
                if status == 404:
                    return None
                if status in (401, 403):
                    # Fast-fail auth/permission errors; never expose key-bearing URLs.
                    raise RuntimeError(
                        f"OpenAlex 认证或权限失败 (HTTP {status})，请检查 API key 配置"
                    ) from None
                if status == 429:
                    retry_wait = _retry_after(resp.headers.get("Retry-After")) or (2 ** (attempt + 1) + random.uniform(0, 1))
                    _set_cooldown(retry_wait)
                    last_error = RuntimeError(f"HTTP 429 rate_limited attempt {attempt + 1}")
                elif status >= 400:
                    last_error = RuntimeError(f"HTTP {status}")
                    logger.warning("OpenAlex 请求失败 (%s/%s): HTTP %s", attempt + 1, 3, status)
                    retry_wait = 1.5 * (attempt + 1)
                else:
                    try:
                        return resp.json()
                    except Exception as exc:  # noqa: BLE001
                        safe = _redact(str(exc))
                        last_error = RuntimeError(safe)
                        logger.warning("OpenAlex 响应解析失败 (%s/%s): %s", attempt + 1, 3, safe)
                        retry_wait = 1.5 * (attempt + 1)
        if attempt < 2 and retry_wait:
            time.sleep(retry_wait_seconds(retry_wait) + random.uniform(0, 1))
    raise RuntimeError(f"OpenAlex 请求重试耗尽 ({path}, rate_limited={isinstance(last_error, RuntimeError) and '429' in str(last_error)})") from last_error


def _clean_abstract(inverted_index: Optional[dict]) -> str:
    """OpenAlex 倒排索引摘要还原为纯文本。"""
    if not inverted_index:
        return ""
    positions: list[tuple[int, str]] = []
    for word, idxs in inverted_index.items():
        for i in idxs:
            positions.append((i, word))
    positions.sort()
    return re.sub(r"\s+", " ", " ".join(w for _, w in positions)).strip()


def _normalize_work(work: dict[str, Any]) -> dict[str, Any]:
    authorships = work.get("authorships") or []
    authors = [a.get("author", {}).get("display_name", "") for a in authorships]
    authors = [a for a in authors if a]
    primary = work.get("primary_location") or {}
    source = (primary.get("source") or {}) or {}
    pub = work.get("publication_date") or ""
    doi_url = work.get("doi") or ""
    doi = doi_url.replace("https://doi.org/", "").strip() if doi_url else ""
    return {
        "doi": doi,
        "title": re.sub(r"\s+", " ", work.get("title") or "").strip(),
        "journal": source.get("display_name") or "",
        "journal_issns": source.get("issn") or [],
        "journal_issn_l": source.get("issn_l") or "",
        "authors": authors,
        "pub_date": pub,
        "url": f"https://doi.org/{doi}" if doi else (primary.get("landing_page_url") or ""),
        "abstract": _clean_abstract(work.get("abstract_inverted_index")),
        "cited_count": work.get("cited_by_count"),
        "openalex_id": (work.get("id") or "").rsplit("/", 1)[-1],
    }


def _normalize_from_date(value: str) -> str:
    """OpenAlex from_publication_date 仅接受 yyyy-mm-dd。

    last_run 等水位线常带时间（2026-09-13T13:02:38），必须截断，
    否则 API 返回 400 Invalid date，整刊抓取失败。
    """
    s = (value or "").strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    return ""


def get_work_by_doi(doi: str) -> Optional[dict[str, Any]]:
    if not doi:
        return None
    data = _get(f"/works/doi:{doi.strip()}", {})
    return _normalize_work(data) if data else None


class WorkList(list):
    """List-compatible work results with a conservative completeness marker."""
    def __init__(self, rows, *, complete=True, next_cursor=None):
        super().__init__(rows)
        self.complete = complete
        self.next_cursor = next_cursor


def _work_list(data, limit):
    raw = data.get("results") or []
    meta = data.get("meta") or {}
    count = meta.get("count")
    complete = len(raw) < min(limit, 200) and not meta.get("next_cursor")
    if isinstance(count, int):
        complete = count <= len(raw)
    return WorkList([w for w in (_normalize_work(r) for r in raw) if w["title"]],
                    complete=complete, next_cursor=meta.get("next_cursor"))


def get_citing_works(doi: str, from_date: str = "", limit: int = 50) -> list[dict[str, Any]]:
    """获取引用了 doi 的文献列表（按发表日期倒序）。

    from_date: 只返回该日期（含）之后发表的引用，用于增量追踪。
    """
    seed = get_work_by_doi(doi)
    if not seed or not seed.get("openalex_id"):
        return []
    work_id = seed["openalex_id"]
    from_day = _normalize_from_date(from_date)
    params: dict[str, Any] = {
        "filter": f"cites:{work_id}" + (f",from_publication_date:{from_day}" if from_day else ""),
        "sort": "publication_date:desc",
        "per-page": min(limit, 200),
    }
    data = _get("/works", params)
    if not data:
        return []
    return _work_list(data, limit)


def search_authors(name: str, limit: int = 5) -> list[dict[str, Any]]:
    data = _get("/authors", {"search": name, "per-page": limit})
    if not data:
        return []
    out = []
    for a in (data.get("results") or []):
        last = (a.get("last_known_institutions") or [None])[0] or {}
        affil = last.get("display_name") if isinstance(last, dict) else None
        out.append({
            "openalex_id": (a.get("id") or "").rsplit("/", 1)[-1],
            "name": a.get("display_name") or "",
            "affiliation": affil or "",
            "works_count": a.get("works_count"),
            "cited_count": a.get("cited_by_count"),
        })
    return out


def _author_affiliation_history(a: dict[str, Any]) -> list[str]:
    """Collect every known institution name, preserving order and bounded to 100."""
    names: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        if not isinstance(value, str):
            return
        name = " ".join(value.split()).strip()
        if not name:
            return
        key = name.casefold()
        if key in seen:
            return
        seen.add(key)
        names.append(name)

    for entry in a.get("last_known_institutions") or []:
        if isinstance(entry, dict):
            add(entry.get("display_name"))
    for entry in a.get("affiliations") or []:
        if not isinstance(entry, dict):
            continue
        inst = entry.get("institution") or entry
        if isinstance(inst, dict):
            add(inst.get("display_name"))
    return names[:100]


def _normalize_author(a: dict[str, Any]) -> dict[str, Any]:
    raw_id = str(a.get("id") or "")
    aff_names = _author_affiliation_history(a)
    affil = aff_names[0] if aff_names else ""
    topics = []
    for entry in (a.get("topics") or a.get("x_concepts") or []):
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("display_name") or "").strip()
        if name and name not in topics:
            topics.append(name)
        if len(topics) >= 4:
            break
    summary = a.get("summary_stats") or {}
    if not isinstance(summary, dict):
        summary = {}
    return {
        "openalex_id": raw_id.rsplit("/", 1)[-1] if raw_id else "",
        "name": a.get("display_name") or "",
        "orcid": _normalize_orcid(a.get("orcid")),
        "affiliation": affil,
        "affiliations": aff_names,
        "works_count": a.get("works_count") or 0,
        "cited_by_count": a.get("cited_by_count") or 0,
        "h_index": summary.get("h_index") or 0,
        "topics": topics,
    }


def _normalize_orcid(raw: Any) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"^https?://(?:www\.)?orcid\.org/", "", text, flags=re.I)
    text = re.sub(r"[\s-]+", "", text).upper()
    if len(text) != 16 or not text[:-1].isdigit() or text[-1] not in "0123456789X":
        return ""
    normalized = "-".join([text[0:4], text[4:8], text[8:12], text[12:16]])
    return normalized if re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", normalized) else ""


def _short_author_id(raw: Any) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"^https?://(?:www\.)?openalex\.org/", "", text, flags=re.I)
    text = text.strip().upper()
    return text if re.fullmatch(r"A\d+", text) else ""


def _candidate_author_ids(candidate: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for raw in (
        candidate.get("id"),
        candidate.get("openalex_id"),
        *(candidate.get("author_ids") or [] if isinstance(candidate.get("author_ids"), list) else []),
    ):
        aid = _short_author_id(raw)
        if aid and aid not in ids:
            ids.append(aid)
    return ids


def group_author_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge OpenAlex profiles only when they share a valid non-empty ORCID.

    Names never merge candidates.  The profile with the highest works_count is
    primary and its works_count is kept as-is (never summed across overlapping
    profiles).  Merged candidates expose all IDs (primary first) and the full
    known institution history (bounded to 100).
    """
    out: list[dict[str, Any]] = []
    by_orcid: dict[str, int] = {}
    for raw in candidates or []:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        orcid = _normalize_orcid(item.get("orcid"))
        item["orcid"] = orcid
        ids = _candidate_author_ids(item)
        if ids:
            item["openalex_id"] = ids[0]
        if not orcid:
            out.append(item)
            continue
        if orcid not in by_orcid:
            by_orcid[orcid] = len(out)
            out.append(item)
            continue
        base = out[by_orcid[orcid]]
        base_ids = _candidate_author_ids(base)
        merged_ids = list(base_ids)
        for aid in ids:
            if aid not in merged_ids:
                merged_ids.append(aid)
        base_affs = list(base.get("affiliations") or [])
        incoming_affs = list(item.get("affiliations") or [])
        incoming_wins = int(item.get("works_count") or 0) > int(
            base.get("works_count") or 0
        )
        primary, secondary = (item, base) if incoming_wins else (base, item)
        primary_id = (
            (_candidate_author_ids(primary) or [""])[0]
            or (_candidate_author_ids(secondary) or [""])[0]
        )
        ordered_ids = [primary_id] + [x for x in merged_ids if x != primary_id]
        ordered_affs: list[str] = []
        seen_affs: set[str] = set()
        for value in (incoming_affs + base_affs if incoming_wins else base_affs + incoming_affs):
            name = " ".join(str(value or "").split()).strip()
            if not name or name.casefold() in seen_affs:
                continue
            seen_affs.add(name.casefold())
            ordered_affs.append(name)
        merged = dict(primary)
        merged["openalex_id"] = primary_id
        if primary.get("name"):
            merged["name"] = primary.get("name")
        elif secondary.get("name"):
            merged["name"] = secondary.get("name")
        if primary.get("affiliation"):
            merged["affiliation"] = primary.get("affiliation")
        elif secondary.get("affiliation"):
            merged["affiliation"] = secondary.get("affiliation")
        merged["orcid"] = orcid
        merged["works_count"] = max(
            int(base.get("works_count") or 0), int(item.get("works_count") or 0)
        )
        merged["affiliations"] = ordered_affs[:100]
        if len(ordered_ids) > 1:
            merged["author_ids"] = ordered_ids
        out[by_orcid[orcid]] = merged
    return out


def search_authors_detailed(query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Resolve author names, ORCIDs or OpenAlex author ids into rich dicts."""
    text = str(query or "").strip()
    if not text:
        return []
    limit = max(1, min(int(limit or 8), 25))
    orcid_match = re.search(r"(?:^|orcid\.org/)(\d{4}[- ]?\d{4}[- ]?\d{4}[- ]?\d{3}[\dX])", text, re.I)
    author_match = re.search(r"(?:openalex\.org/)?(A\d+)", text, re.I)
    if orcid_match:
        orcid = _normalize_orcid(orcid_match.group(1))
        if orcid:
            data = _get("/authors", {"filter": f"orcid:{orcid}", "per-page": 5})
            raw = (data or {}).get("results") or []
            return group_author_candidates(
                [_normalize_author(a) for a in raw if isinstance(a, dict)]
            )
    if author_match:
        aid = author_match.group(1).upper()
        data = _get(f"/authors/{aid}", {})
        if isinstance(data, dict):
            return [_normalize_author(data)]
        return []
    data = _get("/authors", {"search": text, "per-page": limit})
    raw = (data or {}).get("results") or []
    return group_author_candidates(
        [_normalize_author(a) for a in raw if isinstance(a, dict)]
    )


def _normalize_institution(inst: dict[str, Any]) -> dict[str, Any]:
    raw_id = str(inst.get("id") or "")
    geo = inst.get("geo") or {}
    return {
        "openalex_id": raw_id.rsplit("/", 1)[-1] if raw_id else "",
        "name": inst.get("display_name") or "",
        "country_code": str(inst.get("country_code") or (geo.get("country_code") if isinstance(geo, dict) else "") or ""),
        "type": inst.get("type") or "",
        "works_count": inst.get("works_count") or 0,
        "cited_by_count": inst.get("cited_by_count") or 0,
    }


def search_institutions(query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Resolve institution names or OpenAlex institution ids into rich dicts."""
    text = str(query or "").strip()
    if not text:
        return []
    limit = max(1, min(int(limit or 8), 25))
    inst_match = re.search(r"(?:openalex\.org/)?(I\d+)", text, re.I)
    if inst_match:
        iid = inst_match.group(1).upper()
        data = _get(f"/institutions/{iid}", {})
        if isinstance(data, dict):
            return [_normalize_institution(data)]
        return []
    data = _get("/institutions", {"search": text, "per-page": limit})
    raw = (data or {}).get("results") or []
    return [_normalize_institution(i) for i in raw if isinstance(i, dict)]


def get_author_recent_works(openalex_id: str, from_date: str, limit: int = 25) -> list[dict[str, Any]]:
    from_day = _normalize_from_date(from_date)
    params: dict[str, Any] = {
        "filter": f"author.id:{openalex_id}" + (f",from_publication_date:{from_day}" if from_day else ""),
        "sort": "publication_date:desc",
        "per-page": min(limit, 200),
    }
    data = _get("/works", params)
    if not data:
        return []
    return _work_list(data, limit)


MAX_AUTHOR_IDS = 20


def _validate_author_ids(author_id: str = "", author_ids: Any = None) -> list[str]:
    if author_ids is None:
        raw_ids = [author_id] if isinstance(author_id, (list, tuple)) else [author_id]
    else:
        raw_ids = author_ids
    if not isinstance(raw_ids, (list, tuple)):
        raise ValueError("无效的 OpenAlex 作者 ID")
    ids: list[str] = []
    for raw in raw_ids:
        if not isinstance(raw, str):
            raise ValueError("无效的 OpenAlex 作者 ID")
        aid = raw.strip().upper()
        aid = aid.rsplit("/", 1)[-1] if aid.startswith("HTTPS://OPENALEX.ORG/") else aid
        if not re.fullmatch(r"A\d+", aid):
            raise ValueError("无效的 OpenAlex 作者 ID")
        if aid in ids:
            raise ValueError("OpenAlex 作者 ID 重复")
        ids.append(aid)
    if not ids or len(ids) > MAX_AUTHOR_IDS:
        raise ValueError("OpenAlex 作者 ID 数量无效")
    primary = _short_author_id(author_id)
    if author_ids is not None and primary and primary not in ids:
        raise ValueError("author_ids 必须包含主作者 ID")
    return ids


def get_author_works_page(
    author_id: str = "",
    *,
    author_ids: Any = None,
    year_from: int = 0,
    year_to: int = 0,
    cursor: str = "*",
    page: int = 1,
    per_page: int = 100,
    timeout: int = 20,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return one raw OpenAlex author-works page with completeness metadata.

    Uses cursor pagination when a project API key is configured and falls back
    to bounded page numbers otherwise.  Raw works keep authorships so callers
    can verify identity/role evidence without a title screen.
    """
    ids = _validate_author_ids(author_id, author_ids)
    filt = "author.id:" + "|".join(ids)
    if year_from:
        filt += f",from_publication_date:{int(year_from)}-01-01"
    if year_to:
        filt += f",to_publication_date:{int(year_to)}-12-31"
    per_page = max(1, min(int(per_page or 100), 200))
    params: dict[str, Any] = {
        "filter": filt,
        "sort": "publication_date:desc",
        "per-page": per_page,
    }
    if _API_KEY:
        params["cursor"] = cursor or "*"
    else:
        page = max(1, int(page or 1))
        match = re.fullmatch(r"page:(\d+)", str(cursor or "").strip())
        if match:
            page = max(1, int(match.group(1)))
        offset = (page - 1) * per_page
        if offset >= MAX_SEARCH_RESULTS:
            return [], {
                "complete": False,
                "truncated": True,
                "next_cursor": None,
                "raw_count": 0,
                "page": page,
                "use_cursor": False,
            }
        params["page"] = page
    data = _get("/works", params, timeout=timeout)
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise RuntimeError("OpenAlex 响应为空或格式无效")
    raw_results = data["results"]
    meta = data.get("meta") or {}
    raw = len(raw_results)
    count = meta.get("count")
    if isinstance(count, bool) or not isinstance(count, int):
        count = None
    if _API_KEY:
        nxt = meta.get("next_cursor")
        complete = not bool(nxt) and (
            raw < per_page or (count is not None and raw >= count)
        )
        return raw_results, {
            "complete": complete,
            "truncated": not complete,
            "next_cursor": nxt,
            "raw_count": raw,
            "page": page,
            "use_cursor": True,
            "count": count,
        }
    offset = (page - 1) * per_page
    if raw == 0:
        if count is not None and count > offset:
            raise RuntimeError("OpenAlex 返回空页但结果总数尚未完成")
        return raw_results, {
            "complete": True,
            "truncated": False,
            "next_cursor": None,
            "raw_count": 0,
            "page": page,
            "use_cursor": False,
            "count": count,
        }
    if count is not None and raw < per_page and offset + raw < count:
        return raw_results, {
            "complete": False,
            "truncated": True,
            "next_cursor": None,
            "raw_count": raw,
            "page": page,
            "use_cursor": False,
            "count": count,
        }
    has_more = (count is not None and offset + raw < count) or (
        count is None and raw >= per_page
    )
    if not has_more:
        return raw_results, {
            "complete": True,
            "truncated": False,
            "next_cursor": None,
            "raw_count": raw,
            "page": page,
            "use_cursor": False,
            "count": count,
        }
    if page * per_page >= MAX_SEARCH_RESULTS:
        return raw_results, {
            "complete": False,
            "truncated": True,
            "next_cursor": None,
            "raw_count": raw,
            "page": page,
            "use_cursor": False,
            "count": count,
        }
    return raw_results, {
        "complete": False,
        "truncated": True,
        "next_cursor": f"page:{page + 1}",
        "raw_count": raw,
        "page": page,
        "use_cursor": False,
        "count": count,
    }


MAX_SEARCH_RESULTS = 10000


def search_works_page(query: str, from_date: str = "", limit: int = 50, *, to_date: str = "",
                      cursor: str = "*", timeout: int = 20) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return one OpenAlex page and its completeness metadata."""
    if not query:
        return [], {"complete": True, "truncated": False, "next_cursor": None, "raw_count": 0}
    filt = query.removeprefix("filter:") if query.startswith("filter:") else f"default.search:{query}"
    from_day = _normalize_from_date(from_date)
    to_day = _normalize_from_date(to_date)
    if from_day: filt += f",from_publication_date:{from_day}"
    if to_day: filt += f",to_publication_date:{to_day}"
    per_page = max(1, min(int(limit), 200))
    params: dict[str, Any] = {
        "filter": filt, "sort": "publication_date:desc", "per-page": per_page,
    }
    if _API_KEY:
        params["cursor"] = cursor or "*"
    else:
        page = 1
        match = re.fullmatch(r"page:(\d+)", str(cursor or "").strip())
        if match:
            page = max(1, int(match.group(1)))
        offset = (page - 1) * per_page
        if offset >= MAX_SEARCH_RESULTS:
            return [], {"complete": False, "truncated": True, "next_cursor": None,
                        "raw_count": 0, "page": page}
        params["page"] = page
    data = _get("/works", params, timeout=timeout)
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise RuntimeError("OpenAlex 响应为空或格式无效")
    raw_results = data["results"]
    works = [_normalize_work(w) for w in raw_results]
    rows = [w for w in works if w["title"]]
    meta = data.get("meta") or {}
    raw = len(raw_results)
    count = meta.get("count")
    if isinstance(count, bool) or not isinstance(count, int):
        count = None
    if _API_KEY:
        nxt = meta.get("next_cursor")
        complete = not bool(nxt) and (raw < per_page or (count is not None and raw >= count))
        return rows, {"complete": complete, "truncated": not complete,
                      "next_cursor": nxt, "raw_count": raw}
    # Page-number fallback (no API key): OpenAlex caps page mode at 10000 results.
    if raw == 0:
        if count is None:
            raise RuntimeError("OpenAlex 空页缺少结果总数")
        if count > offset:
            raise RuntimeError("OpenAlex 返回空页但结果总数尚未完成")
        return rows, {"complete": True, "truncated": False, "next_cursor": None,
                      "raw_count": 0, "page": page}
    if count is not None and raw < per_page and offset + raw < count:
        # Skipping to the next fixed-size page would silently miss records.
        return rows, {"complete": False, "truncated": True, "next_cursor": None,
                      "raw_count": raw, "page": page}
    has_more = (count is not None and offset + raw < count) or (
        count is None and raw >= per_page)
    if not has_more:
        return rows, {"complete": True, "truncated": False, "next_cursor": None,
                      "raw_count": raw, "page": page}
    if page * per_page >= MAX_SEARCH_RESULTS:
        return rows, {"complete": False, "truncated": True, "next_cursor": None,
                      "raw_count": raw, "page": page}
    return rows, {"complete": False, "truncated": True, "next_cursor": f"page:{page + 1}",
                  "raw_count": raw, "page": page}


def search_works(query: str, from_date: str = "", limit: int = 50) -> list[dict[str, Any]]:
    """按检索式订阅新文献（OpenAlex default.search）。

    query 以 ``filter:`` 开头时作为原生 OpenAlex filter 使用（例如期刊订阅：
    ``filter:primary_location.source.id:S111155417``），不再包裹 default.search。
    """
    if not query:
        return []
    if query.startswith("filter:"):
        filt = query.removeprefix("filter:")
    else:
        filt = f"default.search:{query}"
    from_day = _normalize_from_date(from_date)
    if from_day:
        filt += f",from_publication_date:{from_day}"
    data = _get("/works", {"filter": filt, "sort": "publication_date:desc",
                           "per-page": min(limit, 200)})
    if not data:
        return []
    return _work_list(data, limit)


# ---------------------------------------------------------------------------
# Author-discovery extensions.  Everything below is additive; the legacy
# functions above keep their exact behavior and return shapes.
# ---------------------------------------------------------------------------

def _call_get(path: str, params: dict[str, Any], timeout: int = 20) -> Optional[dict[str, Any]]:
    """Call ``_get`` while remaining compatible with simple test doubles."""
    if timeout and int(timeout) != 20:
        return _get(path, params, timeout=timeout)
    return _get(path, params)


# Narrow field selections keep author-discovery responses small and fast.
_AUTHOR_SELECT = (
    "id,display_name,display_name_alternatives,orcid,works_count,cited_by_count,"
    "last_known_institutions,affiliations,topics"
)
_INSTITUTION_SELECT = (
    "id,display_name,display_name_alternatives,ror,country_code,type,works_count,cited_by_count"
)
_WORK_SELECT = (
    "id,doi,title,display_name,publication_year,publication_date,authorships,"
    "cited_by_count,primary_topic,topics,primary_location,type"
)


def _normalize_ror(raw: Any) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"^https?://(?:www\.)?ror\.org/", "", text, flags=re.I)
    text = text.strip().strip("/").lower()
    return text if re.fullmatch(r"0[a-z0-9]{8}", text) else ""


def _short_institution_id(raw: Any) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"^https?://(?:www\.)?openalex\.org/", "", text, flags=re.I)
    text = text.strip().upper()
    return text if re.fullmatch(r"I\d+", text) else ""


def _normalize_institution_rich(inst: dict[str, Any]) -> dict[str, Any]:
    base = _normalize_institution(inst)
    aliases: list[str] = []
    seen: set[str] = set()

    def add(value: Any) -> None:
        name = " ".join(str(value or "").split()).strip()
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            aliases.append(name)

    add(inst.get("display_name"))
    for value in inst.get("display_name_alternatives") or []:
        add(value)
    base.update({
        "ror": _normalize_ror(inst.get("ror")),
        "display_name_alternatives": aliases[1:21],
        "aliases": aliases[:25],
    })
    return base


def _normalize_author_rich(a: dict[str, Any]) -> dict[str, Any]:
    """Author profile with institution ids, aliases, topics and raw history."""
    base = _normalize_author(a)
    entries: list[dict[str, str]] = []
    by_key: dict[str, dict[str, str]] = {}

    def add_entry(raw_entry: Any) -> None:
        if not isinstance(raw_entry, dict):
            return
        inst = raw_entry.get("institution") if isinstance(raw_entry.get("institution"), dict) else raw_entry
        if not isinstance(inst, dict):
            return
        name = " ".join(str(inst.get("display_name") or "").split()).strip()
        iid = _short_institution_id(inst.get("id"))
        ror = _normalize_ror(inst.get("ror") or inst.get("ror_id"))
        if not (name or iid or ror):
            return
        key = iid or name.casefold() or ror
        existing = by_key.get(key)
        if existing is None:
            existing = {"name": name, "openalex_id": iid, "ror": ror}
            by_key[key] = existing
            entries.append(existing)
            return
        if not existing["name"] and name:
            existing["name"] = name
        if not existing["openalex_id"] and iid:
            existing["openalex_id"] = iid
        if not existing["ror"] and ror:
            existing["ror"] = ror

    for entry in a.get("last_known_institutions") or []:
        add_entry(entry)
    for entry in a.get("affiliations") or []:
        add_entry(entry)

    current_entries: list[dict[str, str]] = []
    current_seen: set[str] = set()
    for raw_entry in a.get("last_known_institutions") or []:
        if not isinstance(raw_entry, dict):
            continue
        inst = raw_entry
        name = " ".join(str(inst.get("display_name") or inst.get("name") or "").split()).strip()
        iid = _short_institution_id(inst.get("id") or inst.get("openalex_id"))
        ror = _normalize_ror(inst.get("ror") or inst.get("ror_id"))
        if not (name or iid or ror):
            continue
        key = iid or name.casefold() or ror
        if key in current_seen:
            continue
        current_seen.add(key)
        current_entries.append({"name": name, "openalex_id": iid, "ror": ror})

    alternatives: list[str] = []
    seen_alt: set[str] = set()
    for value in a.get("display_name_alternatives") or []:
        name = " ".join(str(value or "").split()).strip()
        if name and name.casefold() not in seen_alt:
            seen_alt.add(name.casefold())
            alternatives.append(name)

    topics: list[str] = []
    for entry in (a.get("topics") or a.get("x_concepts") or []):
        if not isinstance(entry, dict):
            continue
        name = " ".join(str(entry.get("display_name") or "").split()).strip()
        if name and name not in topics:
            topics.append(name)
        if len(topics) >= 10:
            break
    concepts: list[str] = []
    for entry in a.get("x_concepts") or []:
        if not isinstance(entry, dict):
            continue
        name = " ".join(str(entry.get("display_name") or "").split()).strip()
        if name and name not in concepts:
            concepts.append(name)
        if len(concepts) >= 10:
            break
    base.update({
        "display_name_alternatives": alternatives[:20],
        "institution_entries": entries[:50],
        "institution_ids": [e["openalex_id"] for e in entries if e["openalex_id"]][:50],
        "ror_ids": [e["ror"] for e in entries if e["ror"]][:50],
        "last_known_institution_entries": current_entries[:20],
        "last_known_institution_ids": [
            e["openalex_id"] for e in current_entries if e["openalex_id"]
        ][:20],
        "topics": topics,
        "concepts": concepts,
        "id": base.get("openalex_id", ""),
    })
    return base


def search_authors_page(
    name: str,
    *,
    institution_id: str = "",
    page: int = 1,
    per_page: int = 100,
    timeout: int = 20,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return one page of rich OpenAlex author search results.

    ``filter=affiliations.institution.id:I...`` is applied when an institution
    id is supplied.  Callers bound the number of pages they request.
    """
    text = " ".join(str(name or "").split()).strip()
    if not text:
        return [], {
            "page": 1, "count": 0, "raw_count": 0, "per_page": per_page,
            "complete": True, "has_more": False, "next_page": None,
        }
    per_page = max(1, min(int(per_page or 100), 200))
    page = max(1, int(page or 1))
    params: dict[str, Any] = {
        "search": text, "per-page": per_page, "page": page, "select": _AUTHOR_SELECT,
    }
    iid = _short_institution_id(institution_id)
    if iid:
        params["filter"] = f"affiliations.institution.id:{iid}"
    data = _call_get("/authors", params, timeout)
    if not isinstance(data, dict):
        return [], {
            "page": page, "count": 0, "raw_count": 0, "per_page": per_page,
            "complete": False, "has_more": False, "next_page": None,
        }
    raw = data.get("results") if isinstance(data.get("results"), list) else []
    authors = [_normalize_author_rich(a) for a in raw if isinstance(a, dict)]
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    count = meta.get("count")
    if isinstance(count, bool) or not isinstance(count, int):
        count = None
    raw_count = len(raw)
    has_more = (count is not None and page * per_page < count) or (
        count is None and raw_count >= per_page
    )
    return authors, {
        "page": page,
        "count": count,
        "raw_count": raw_count,
        "per_page": per_page,
        "complete": not has_more,
        "has_more": has_more,
        "next_page": page + 1 if has_more else None,
    }


def get_author_profile(author_id: str, *, timeout: int = 20) -> Optional[dict[str, Any]]:
    aid = _short_author_id(author_id)
    if not aid:
        return None
    data = _call_get(f"/authors/{aid}", {"select": _AUTHOR_SELECT}, timeout)
    if not isinstance(data, dict):
        return None
    return _normalize_author_rich(data)


def get_authors_by_orcid(orcid: str, *, timeout: int = 20) -> list[dict[str, Any]]:
    normalized = _normalize_orcid(orcid)
    if not normalized:
        return []
    data = _call_get(
        "/authors",
        {"filter": f"orcid:{normalized}", "per-page": 25, "select": _AUTHOR_SELECT},
        timeout,
    )
    if not isinstance(data, dict):
        return []
    raw = data.get("results") if isinstance(data.get("results"), list) else []
    return [_normalize_author_rich(a) for a in raw if isinstance(a, dict)]


def search_institutions_rich(
    query: str,
    limit: int = 8,
    *,
    timeout: int = 20,
) -> list[dict[str, Any]]:
    """Resolve institution names, OpenAlex institution ids or ROR ids."""
    text = " ".join(str(query or "").split()).strip()
    if not text:
        return []
    limit = max(1, min(int(limit or 8), 25))
    iid_match = re.search(r"(?:openalex\.org/)?(I\d+)", text, re.I)
    if iid_match:
        iid = iid_match.group(1).upper()
        data = _call_get(f"/institutions/{iid}", {"select": _INSTITUTION_SELECT}, timeout)
        if isinstance(data, dict):
            return [_normalize_institution_rich(data)]
        return []
    ror_text = text.strip().rstrip("/")
    ror_match = re.search(r"ror\.org/(0[a-z0-9]{8})", ror_text, re.I)
    if ror_match:
        ror = ror_match.group(1).lower()
        data = _call_get(
            "/institutions",
            {"filter": f"ror:{ror}", "per-page": limit, "select": _INSTITUTION_SELECT},
            timeout,
        )
        raw = data.get("results") if isinstance(data, dict) and isinstance(data.get("results"), list) else []
        return [_normalize_institution_rich(i) for i in raw if isinstance(i, dict)]
    data = _call_get(
        "/institutions",
        {"search": text, "per-page": limit, "select": _INSTITUTION_SELECT},
        timeout,
    )
    raw = data.get("results") if isinstance(data, dict) and isinstance(data.get("results"), list) else []
    return [_normalize_institution_rich(i) for i in raw if isinstance(i, dict)]


def normalize_doi(raw: Any) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", text, flags=re.I)
    text = re.sub(r"^doi:\s*", "", text, flags=re.I)
    text = text.strip().rstrip(".,;:。；，")
    return text.lower() if re.fullmatch(r"10\.\d{4,9}/[^\s,;\"'<>]+", text, re.I) else ""


def get_work_raw_by_doi(doi: str, *, timeout: int = 20) -> Optional[dict[str, Any]]:
    """Return the raw OpenAlex work (with authorships) for a DOI."""
    normalized = normalize_doi(doi)
    if not normalized:
        return None
    data = _call_get(f"/works/doi:{normalized}", {"select": _WORK_SELECT}, timeout)
    return data if isinstance(data, dict) else None


def search_works_raw(
    filter_expr: str = "",
    *,
    search: str = "",
    sort: str = "",
    per_page: int = 100,
    page: int = 1,
    timeout: int = 20,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return one page of raw OpenAlex works (keeping authorships)."""
    filt = " ".join(str(filter_expr or "").split()).strip()
    query = " ".join(str(search or "").split()).strip()
    if not filt and not query:
        return [], {
            "page": 1, "count": 0, "raw_count": 0, "per_page": per_page,
            "complete": True, "has_more": False, "next_page": None,
        }
    per_page = max(1, min(int(per_page or 100), 200))
    page = max(1, int(page or 1))
    params: dict[str, Any] = {"per-page": per_page, "page": page, "select": _WORK_SELECT}
    if filt:
        params["filter"] = filt
    if query:
        params["search"] = query
    if sort:
        params["sort"] = sort
    data = _call_get("/works", params, timeout)
    if not isinstance(data, dict):
        return [], {
            "page": page, "count": 0, "raw_count": 0, "per_page": per_page,
            "complete": False, "has_more": False, "next_page": None,
        }
    raw = data.get("results") if isinstance(data.get("results"), list) else []
    results = [w for w in raw if isinstance(w, dict)]
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    count = meta.get("count")
    if isinstance(count, bool) or not isinstance(count, int):
        count = None
    raw_count = len(raw)
    has_more = (count is not None and page * per_page < count) or (
        count is None and raw_count >= per_page
    )
    return results, {
        "page": page,
        "count": count,
        "raw_count": raw_count,
        "per_page": per_page,
        "complete": not has_more,
        "has_more": has_more,
        "next_page": page + 1 if has_more else None,
    }


def get_works_raw_by_author_ids(
    author_ids: Any,
    *,
    per_page: int = 100,
    page: int = 1,
    sort: str = "cited_by_count:desc",
    timeout: int = 20,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Batch-fetch raw works for up to 20 OpenAlex author ids."""
    if isinstance(author_ids, str):
        author_ids = [author_ids]
    ids = _validate_author_ids("", author_ids)
    filt = "author.id:" + "|".join(ids)
    return search_works_raw(
        filt, sort=sort, per_page=per_page, page=page, timeout=timeout
    )
