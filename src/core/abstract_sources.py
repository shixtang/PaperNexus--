"""Metadata-only abstract recovery. Match by DOI, never by response order."""

import os
import re
from urllib.parse import quote, urlsplit

import requests

from core.explore_search import _get
from core.rate_limiter import get_domain_limiter
from integrations import crossref, elsevier, openalex


_TERMINAL_PUNCT = (".", "!", "?", "。", "！", "？", ")", "]", '"', "'", "”", "’")


def _clearly_truncated(text):
    """元数据层/探索层的截断识别，不得误伤短测试桩（"one two"、"Text"）。"""
    t = (text or "").strip()
    if not t:
        return True
    if t.endswith(("...", "…", ". . .")):
        return True
    words = t.split()
    if words and len(words[-1]) > 40:
        return True
    if len(t) >= 80 and not t.endswith(_TERMINAL_PUNCT):
        return True
    return False


def _is_better_abstract(new_text, old_text):
    """new_text 是否优于 old_text（旧为空/截断时替换，绝不因同样完整而替换）。"""
    new_text = (new_text or "").strip()
    old_text = (old_text or "").strip()
    if not new_text:
        return False
    if not old_text:
        return True
    new_trunc = _clearly_truncated(new_text)
    old_trunc = _clearly_truncated(old_text)
    if old_trunc and not new_trunc:
        return True
    if old_trunc and new_trunc and len(new_text) > len(old_text):
        return True
    return False


def _doi(value):
    text = re.sub(
        r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)",
        "",
        str(value or "").strip().lower(),
    )
    return text if re.fullmatch(r"10\.\d{4,9}/\S+", text) else ""


def _s2(dois):
    url = "https://api.semanticscholar.org/graph/v1/paper/batch"
    headers = {"User-Agent": "Daily-Paper-Digest/1.0"}
    if os.getenv("S2_API_KEY"):
        headers["x-api-key"] = os.environ["S2_API_KEY"]
    limiter = get_domain_limiter()
    if not limiter.acquire(url, timeout=8):
        raise ValueError("本地请求限流")
    with requests.post(
        url,
        params={"fields": "externalIds,abstract"},
        json={"ids": ["DOI:" + d for d in dois]},
        headers=headers,
        allow_redirects=False,
        timeout=(5, 16),
    ) as response:
        if response.status_code != 200:
            if response.status_code == 429:
                limiter.notify_throttled(url, 429)
            raise ValueError("HTTP %d" % response.status_code)
        return response.json()


def _records(source, dois, key):
    if source == "OpenAlex":
        return _get(
            "openalex",
            "",
            {
                "filter": "doi:" + "|".join(dois),
                "per_page": 100,
                "select": "doi,abstract_inverted_index,best_oa_location,locations,is_retracted",
            },
            key,
        )["results"]
    if source == "Crossref":
        if len(dois) == 1:
            return [_get("crossref", "/" + quote(dois[0], safe=""), {}, None)["message"]]
        return _get(
            "crossref",
            "",
            {
                "filter": ",".join("doi:" + d for d in dois),
                "select": "DOI,abstract",
                "rows": len(dois),
            },
            None,
        )["message"]["items"]
    return _s2(dois)


def _pdf(work):
    for location in [work.get("best_oa_location"), *(work.get("locations") or [])]:
        if not isinstance(location, dict) or not location.get("is_oa"):
            continue
        url = location.get("pdf_url") or ""
        parts = urlsplit(url)
        if (
            parts.scheme == "https"
            and parts.hostname
            and not parts.username
            and not parts.password
        ):
            return url
    return ""


def _batch(source, batch, output, key):
    try:
        records = _records(source, batch, key)
        if not isinstance(records, list):
            raise ValueError()
    except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
        text = str(exc)
        error = (
            text
            if re.fullmatch(r"HTTP \d{3}|本地请求限流|连接失败或响应无效", text)
            else "查询失败"
        )
        for doi in batch:
            output[doi]["errors"].append(f"{source} {error}")
        return
    for record in records:
        if not isinstance(record, dict):
            continue
        ids = record.get("externalIds") if source == "Semantic Scholar" else record
        if not isinstance(ids, dict):
            continue
        doi = _doi(ids.get("doi") or ids.get("DOI"))
        if doi not in batch:
            continue
        entry = output[doi]
        if entry["abstract"] and not _clearly_truncated(entry["abstract"]):
            continue
        try:
            if source == "OpenAlex":
                if record.get("is_retracted"):
                    entry["errors"].append("OpenAlex 已撤稿")
                    continue
                text = openalex._clean_abstract(record.get("abstract_inverted_index"))
                entry["oa_pdf"] = _pdf(record)
                url = "https://api.openalex.org/works/doi:" + quote(doi)
            elif source == "Crossref":
                text = crossref._normalize_item(record)["abstract"]
                url = "https://api.crossref.org/works/" + quote(doi)
            else:
                text = (record.get("abstract") or "").strip()
                url = (
                    "https://api.semanticscholar.org/graph/v1/paper/DOI:"
                    + quote(doi)
                    + "?fields=abstract"
                )
            if text and text.lower() not in {
                "abstract",
                "no abstract available",
                "n/a",
                "[removed]",
            }:
                if _is_better_abstract(text, entry["abstract"]):
                    entry.update(abstract=text, abstract_source=source, abstract_url=url)
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            entry["errors"].append(f"{source} 响应格式错误")


def lookup(papers, config):
    """Return only candidates without abstracts. No storage or model calls."""
    config = config or {}
    output = {}
    for p in papers:
        doi = _doi(p.get("doi"))
        if doi and not (p.get("abstract") or "").strip():
            output[doi] = dict(
                abstract="", abstract_source="", abstract_url="", oa_pdf="", errors=[]
            )
    key = (config.get("openalex") or {}).get("api_key")
    for source in ("OpenAlex", "Crossref", "Semantic Scholar"):
        pending = [
            d
            for d, item in output.items()
            if (not item["abstract"] or _clearly_truncated(item["abstract"]))
            and "OpenAlex 已撤稿" not in item["errors"]
        ]
        batch = []
        for doi in pending:
            if source == "OpenAlex" and re.search(r"[,|]", doi):
                continue
            if source == "Crossref" and "," in doi:
                _batch(source, [doi], output, key)
                continue
            if len(batch) >= 40 or sum(map(len, batch)) + len(doi) > 1400:
                _batch(source, batch, output, key)
                batch = []
            batch.append(doi)
        if batch:
            _batch(source, batch, output, key)

    # 免费源之后接入 Elsevier：仅对有 Key、Elsevier DOI、未撤稿且仍缺/截断摘要的条目
    els_key = elsevier.api_key(config)
    if els_key:
        els_inst = elsevier.inst_token(config)
        for doi, entry in output.items():
            if "OpenAlex 已撤稿" in entry["errors"]:
                continue
            if not elsevier.is_elsevier_doi(doi):
                continue
            if entry["abstract"] and not _clearly_truncated(entry["abstract"]):
                continue
            hit = elsevier.fetch_abstract(doi, els_key, els_inst)
            if _is_better_abstract(hit["abstract"], entry["abstract"]):
                entry["abstract"] = hit["abstract"]
                entry["abstract_source"] = hit["abstract_source"]
                entry["abstract_url"] = hit["abstract_url"]
            elif hit["error"]:
                entry["errors"].append(hit["error"])
    return output
