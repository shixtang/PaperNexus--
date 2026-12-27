"""Europe PMC search source: PubMed, preprints, and general Europe PMC."""
from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

ENDPOINT = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
DEFAULT_PAGE_SIZE = 100
CHANNELS = ("europepmc", "pubmed", "biorxiv", "medrxiv", "chemrxiv", "arxiv")
_PREPRINT_PUBLISHERS = {
    "biorxiv": "bioRxiv",
    "medrxiv": "medRxiv",
    "chemrxiv": "ChemRxiv",
}


def split_query(value: str) -> tuple[str, str]:
    """Parse the stored '<channel>:<keyword>' query format."""
    raw = (value or "").strip()
    if ":" not in raw:
        raise ValueError("Europe PMC query must be '<channel>:<keyword>'")
    channel, keyword = raw.split(":", 1)
    channel = channel.strip().lower()
    if channel not in CHANNELS:
        raise ValueError(f"Unsupported Europe PMC channel: {channel}")
    keyword = keyword.strip()
    if not keyword:
        raise ValueError("Europe PMC keyword is required")
    return channel, keyword


def _phrase(keyword: str) -> str:
    cleaned = re.sub(r"[\r\n\t]+", " ", keyword).strip()
    escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'TITLE_ABS:"{escaped}"'


def base_query(value: str) -> str:
    """Build the source-restricted query without a date window."""
    channel, keyword = split_query(value)
    phrase = _phrase(keyword)
    if channel == "pubmed":
        return f"SRC:MED AND {phrase}"
    if channel in _PREPRINT_PUBLISHERS:
        return f'SRC:PPR AND PUBLISHER:"{_PREPRINT_PUBLISHERS[channel]}" AND {phrase}'
    return phrase


def build_query(value: str, *, days: int = 3, today: date | None = None) -> str:
    today = today or date.today()
    days = max(1, int(days or 1))
    start = today - timedelta(days=days - 1)
    return f"{base_query(value)} AND FIRST_PDATE:[{start.isoformat()} TO {today.isoformat()}]"


def canonical_params(value: str, *, page_size: int = DEFAULT_PAGE_SIZE) -> dict[str, object]:
    channel, keyword = split_query(value)
    return {
        "query": f"{channel}:{keyword}",
        "format": "json",
        "resultType": "core",
        "pageSize": int(page_size),
    }


def canonical_url(value: str, *, page_size: int = DEFAULT_PAGE_SIZE) -> str:
    """Stable dedup URL: fixed endpoint and query params, no date window."""
    return ENDPOINT + "?" + urlencode(canonical_params(value, page_size=page_size))


def _text(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(BeautifulSoup(value, "html.parser").get_text(" ", strip=True).split())


def _valid_date(value) -> str:
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return ""
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        return ""


def _normalize(item: dict) -> dict:
    source = str(item.get("source") or "").strip()
    source_id = str(item.get("id") or "").strip()
    doi = str(item.get("doi") or "").strip().lower()
    pub_date = _valid_date(item.get("firstPublicationDate"))
    journal_info = item.get("journalInfo")
    journal = ""
    issns = []
    if isinstance(journal_info, dict):
        journal_obj = journal_info.get("journal")
        if isinstance(journal_obj, dict):
            journal = _text(journal_obj.get("title"))
            issns = [journal_obj[k] for k in ("issn", "essn", "electronicIssn") if journal_obj.get(k)]
    if doi:
        url = f"https://doi.org/{doi}"
    elif source and source_id:
        url = f"https://europepmc.org/article/{source}/{source_id}"
    else:
        url = ""
    return {
        "title": _text(item.get("title")),
        "journal": journal,
        "journal_issns": issns,
        "publisher": "DEFAULT",
        "url": url,
        "doi": doi,
        "abstract": _text(item.get("abstractText")),
        "authors": _text(item.get("authorString")),
        "pub_date": pub_date,
        "date_source": "europepmc_first_publication_date" if pub_date else "missing",
        "quarantine": not bool(pub_date),
        "has_fulltext": False,
        "discovered_via": "europepmc",
    }


def fetch_articles(
    value: str,
    *,
    limit: int = DEFAULT_PAGE_SIZE,
    days: int = 3,
    today: date | None = None,
    timeout: float = 15,
) -> tuple[list[dict], dict]:
    """Fetch one Europe PMC page; errors propagate so cursors do not advance."""
    page_size = max(1, min(int(limit or DEFAULT_PAGE_SIZE), 1000))
    query = build_query(value, days=days, today=today)
    params = {
        "query": query,
        "format": "json",
        "resultType": "core",
        "pageSize": page_size,
    }
    timeout = max(1.0, min(float(timeout), 60.0))
    response = requests.get(ENDPOINT, params=params, timeout=timeout)
    try:
        response.raise_for_status()
        payload = response.json()
    finally:
        response.close()
    if not isinstance(payload, dict):
        raise RuntimeError("Europe PMC response is not an object")
    result_list = payload.get("resultList")
    if not isinstance(result_list, dict) or not isinstance(result_list.get("result", []), list):
        raise RuntimeError("Europe PMC response missing resultList.result")
    raw_items = [item for item in result_list.get("result", []) if isinstance(item, dict)]
    hit_count = payload.get("hitCount")
    if isinstance(hit_count, bool):
        hit_count = None
    else:
        try:
            hit_count = int(hit_count) if hit_count is not None else None
        except (TypeError, ValueError):
            hit_count = None
    if hit_count is not None:
        truncated = hit_count > len(raw_items)
    else:
        truncated = len(raw_items) >= page_size
    articles = []
    for item in raw_items[:page_size]:
        article = _normalize(item)
        if article["title"]:
            articles.append(article)
    meta = {
        "raw_count": len(raw_items),
        "returned_count": len(articles),
        "hit_count": hit_count,
        "truncated": bool(truncated),
        "complete": not truncated,
        "page_size": page_size,
        "query": query,
    }
    return articles, meta


def search_articles(value: str, **kwargs) -> list[dict]:
    """List-returning convenience wrapper around fetch_articles."""
    articles, _meta = fetch_articles(value, **kwargs)
    return articles
