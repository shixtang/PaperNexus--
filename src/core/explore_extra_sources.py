"""Extra scholarly search sources for literature exploration.

Supports PubMed (NCBI E-utilities), Europe PMC (REST core + cursorMark) and
arXiv (official Atom API via :mod:`integrations.arxiv`).  Results are
normalized to the same paper fields used by :mod:`core.explore_search`.
No database writes, no API keys and no daily-report date windows.
"""
from __future__ import annotations

import re
import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup

from integrations import arxiv, europepmc
from core import explore_authors

_PUBMED_SEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
_PUBMED_FETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
_EUROPEPMC_SEARCH = europepmc.ENDPOINT
_ARXIV_API = "https://export.arxiv.org/api/query"
_TIMEOUT = (5, 20)
_HEADERS = {"User-Agent": "Daily-Paper-Digest/1.0"}
_DOI_RE = re.compile(r"^10\.\d{4,9}/[^\s<>\"?#]+$", re.I)
_ISSN_RE = re.compile(r"\b(\d{4}-\d{3}[\dXx])\b")

# NCBI allows at most 3 requests per second (no API key required).
_PUBMED_LOCK = threading.Lock()
_PUBMED_LAST = 0.0
_PUBMED_MIN_INTERVAL = 1.0 / 3.0 + 0.01


def _text(value) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(BeautifulSoup(value, "html.parser").get_text(" ", strip=True).split())


def _valid_doi(value) -> str:
    doi = str(value or "").strip().lower().rstrip(".,;:")
    return doi if _DOI_RE.fullmatch(doi) else ""


def _year(value) -> int:
    try:
        year = int(value)
    except (TypeError, ValueError):
        return 0
    return year if 1000 <= year <= 9999 else 0


def _issn_list(*values) -> list[str]:
    out: list[str] = []
    for value in values:
        if isinstance(value, (list, tuple, set)):
            items = value
        else:
            items = [value]
        for item in items:
            if not isinstance(item, str):
                continue
            for match in _ISSN_RE.findall(item):
                issn = match.upper()
                if issn not in out:
                    out.append(issn)
    return out


def _clean_issns(issns) -> list[str]:
    if not issns:
        return []
    if isinstance(issns, str):
        issns = [issns]
    out: list[str] = []
    for value in issns:
        if not isinstance(value, str):
            continue
        cleaned = re.sub(r"[^0-9Xx-]", "", value).upper()
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


def _paper(src: str, *, title: str, doi: str = "", journal: str = "", url: str = "",
           authors: str = "", abstract: str = "", year: int = 0, type_: str = "article",
           citations: int = 0, oa: bool = False, issns=None, pub_date: str = "",
           date_source: str = "missing", keep_url: bool = False, author_items=None) -> dict:
    doi = _valid_doi(doi)
    title = (title or "").strip()
    if doi and not keep_url:
        url = "https://doi.org/" + doi
    elif not re.match(r"^https?://", url or "", re.I):
        url = ""
    abstract = abstract or ""
    try:
        citations = max(0, int(citations or 0))
    except (TypeError, ValueError):
        citations = 0
    if isinstance(author_items, list) and author_items:
        items = [dict(x) for x in author_items if isinstance(x, dict)]
    else:
        items = explore_authors.from_names(authors)
    paper = {
        "doi": doi,
        "title": title,
        "journal": journal or "",
        "url": url,
        "authors": authors or "",
        "author_items": items,
        "abstract": abstract,
        "year": _year(year),
        "type": type_ if type_ in ("article", "review") else (type_ or ""),
        "citations": citations,
        "oa": bool(oa),
        "sources": [src],
        "issns": list(issns or []),
        "pub_date": pub_date or "",
        "date_source": date_source if pub_date else "missing",
        "has_fulltext": False,
        "shared_refs": 0,
        "cites_seed": False,
        "in_seed_refs": False,
        "reason": "",
        "score": 0,
    }
    if abstract:
        paper["abstract_source"] = {
            "pubmed": "PubMed",
            "europepmc": "Europe PMC",
            "arxiv": "arXiv",
        }.get(src, src)
        paper["abstract_url"] = url
    return paper


def _raise_status(response) -> None:
    """Translate HTTP errors to ValueError without closing the response."""
    status = getattr(response, "status_code", 200)
    if status == 429:
        raise ValueError("HTTP 429")
    if isinstance(status, int) and status >= 400:
        raise ValueError(f"HTTP {status}")
    response.raise_for_status()


def _get_json(url: str, params: dict, *, label: str):
    try:
        response = requests.get(url, params=params, headers=_HEADERS, timeout=_TIMEOUT)
    except requests.RequestException:
        raise ValueError(f"{label} 连接失败或响应无效") from None
    try:
        try:
            _raise_status(response)
            payload = response.json()
        except ValueError:
            raise
        except requests.RequestException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            raise ValueError(f"HTTP {status}" if status else f"{label} 连接失败或响应无效") from None
        except Exception:
            raise ValueError(f"{label} 响应格式错误") from None
    finally:
        response.close()
    if not isinstance(payload, dict):
        raise ValueError(f"{label} 响应格式错误")
    return payload


def _pubmed_get(url: str, params: dict, *, label: str, as_json: bool):
    global _PUBMED_LAST
    with _PUBMED_LOCK:
        wait = _PUBMED_MIN_INTERVAL - (time.monotonic() - _PUBMED_LAST)
        if wait > 0:
            time.sleep(wait)
        _PUBMED_LAST = time.monotonic()
        try:
            response = requests.get(url, params=params, headers=_HEADERS, timeout=_TIMEOUT)
        except requests.RequestException:
            raise ValueError(f"{label} 连接失败或响应无效") from None
        try:
            try:
                _raise_status(response)
                if as_json:
                    payload = response.json()
                else:
                    payload = getattr(response, "text", "")
                    if isinstance(payload, bytes):
                        payload = payload.decode("utf-8", "replace")
                return payload
            except ValueError:
                raise
            except requests.RequestException as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                raise ValueError(f"HTTP {status}" if status else f"{label} 连接失败或响应无效") from None
            except Exception:
                raise ValueError(f"{label} 响应格式错误") from None
        finally:
            response.close()


def _pubmed_get_json(url: str, params: dict, *, label: str):
    payload = _pubmed_get(url, params, label=label, as_json=True)
    if not isinstance(payload, dict):
        raise ValueError(f"{label} 响应格式错误")
    return payload


def _pubmed_get_text(url: str, params: dict, *, label: str) -> str:
    return _pubmed_get(url, params, label=label, as_json=False)


def _pubmed_query(text: str, start: int, end: int, kind: str, issns: list[str], author_query: str = "") -> str:
    parts = []
    if text.strip():
        parts.append(f"({text.strip()})")
    if author_query:
        parts.append(f'"{author_query}"[Author]')
    if start or end:
        parts.append(f"{start or 1800}:{end or 3000}[dp]")
    if issns:
        parts.append("(" + " OR ".join(f'"{issn}"[is]' for issn in issns) + ")")
    if kind == "review":
        parts.append("review[pt]")
    return " AND ".join(parts) + (" NOT review[pt]" if kind == "article" else "")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find_all(elem, name: str):
    return [node for node in elem.iter() if _local(node.tag) == name]


def _first_text(elem, name: str) -> str:
    for node in _find_all(elem, name):
        value = " ".join("".join(node.itertext()).split())
        if value:
            return value
    return ""


def _pubmed_year(article) -> int:
    for name in ("PubDate", "ArticleDate"):
        for node in _find_all(article, name):
            year = _first_text(node, "Year")
            if _year(year):
                return _year(year)
            medline = _first_text(node, "MedlineDate")
            match = re.search(r"\b(1[89]\d{2}|20\d{2}|21\d{2})\b", medline)
            if match:
                return _year(match.group(1))
    return 0


def _parse_pubmed_xml(text: str) -> list[dict]:
    try:
        root = ET.fromstring(text or "")
    except ET.ParseError:
        raise ValueError("PubMed 响应格式错误") from None
    papers = []
    for article in _find_all(root, "PubmedArticle"):
        citation = next((n for n in article.iter() if _local(n.tag) == "MedlineCitation"), article)
        pmid = _first_text(citation, "PMID")
        title = _first_text(citation, "ArticleTitle")
        if not title:
            continue
        abstract_parts = []
        for node in _find_all(citation, "AbstractText"):
            part = " ".join("".join(node.itertext()).split())
            if part:
                abstract_parts.append(part)
        abstract = " ".join(abstract_parts)
        journal = _first_text(citation, "Title") or _first_text(citation, "ISOAbbreviation")
        doi = ""
        # Never use a DOI from the reference list.
        for node in (article.findall("./PubmedData/ArticleIdList/ArticleId")
                     + citation.findall("./Article/ArticleIdList/ArticleId")):
            if (node.get("IdType") or "").lower() == "doi":
                doi = (node.text or "").strip()
                if doi:
                    break
        if not doi:
            for node in _find_all(citation, "ELocationID"):
                if (node.get("EIdType") or "").lower() == "doi":
                    doi = (node.text or "").strip()
                    if doi:
                        break
        authors = []
        for author in _find_all(citation, "Author"):
            last = _first_text(author, "LastName")
            fore = _first_text(author, "ForeName")
            collective = _first_text(author, "CollectiveName")
            name = " ".join(x for x in (fore, last) if x) or collective
            if name:
                authors.append(name)
        pub_types = [
            " ".join("".join(node.itertext()).split())
            for node in _find_all(citation, "PublicationType")
        ]
        is_review = any("review" in p.lower() for p in pub_types if p)
        issns = _issn_list(
            [node.text for node in _find_all(citation, "ISSN")],
            _first_text(citation, "ISSNLinking"),
        )
        year = _pubmed_year(citation)
        pub_date = f"{year:04d}" if year else ""
        url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else ""
        papers.append(_paper(
            "pubmed",
            title=_text(title),
            doi=doi,
            journal=_text(journal),
            url=url,
            authors=", ".join(authors),
            abstract=_text(abstract),
            year=year,
            type_="review" if is_review else "article",
            citations=0,
            oa=False,
            issns=issns,
            pub_date=pub_date,
            date_source="pubmed_publication_date" if pub_date else "missing",
        ))
    return papers


def _search_pubmed(text: str, start: int, end: int, kind: str, offset: int, limit: int,
                   issns: list[str], author_query: str = "") -> tuple[list[dict], bool]:
    term = _pubmed_query(text, start, end, kind, issns, author_query)
    search_params = {
        "db": "pubmed",
        "term": term,
        "retstart": str(offset),
        "retmax": str(limit),
        "retmode": "json",
    }
    payload = _pubmed_get_json(_PUBMED_SEARCH, search_params, label="PubMed")
    result = payload.get("esearchresult")
    if not isinstance(result, dict):
        raise ValueError("PubMed 响应格式错误")
    try:
        count = int(result.get("count") or 0)
    except (TypeError, ValueError):
        count = 0
    id_list = result.get("idlist") or []
    if not isinstance(id_list, list):
        raise ValueError("PubMed 响应格式错误")
    ids = [str(pmid).strip() for pmid in id_list if str(pmid).strip()][:limit]
    if not ids:
        return [], False
    fetch_params = {
        "db": "pubmed",
        "id": ",".join(ids),
        "retmode": "xml",
    }
    xml_text = _pubmed_get_text(_PUBMED_FETCH, fetch_params, label="PubMed")
    papers = _parse_pubmed_xml(xml_text)
    has_more = bool(ids) and offset + len(ids) < count
    return papers[:limit], has_more


def _europepmc_query(text: str, start: int, end: int, kind: str, issns: list[str], author_query: str = "") -> str:
    cleaned = re.sub(r"[\r\n\t]+", " ", text).strip()
    escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    parts = []
    if escaped:
        parts.append(f'TITLE_ABS:"{escaped}"')
    if author_query:
        parts.append(f'AUTH:"{author_query}"')
    if start or end:
        date_from = f"{start or 1800}-01-01"
        date_to = f"{end or 3000}-12-31"
        parts.append(f"FIRST_PDATE:[{date_from} TO {date_to}]")
    if issns:
        parts.append("(" + " OR ".join(f'ISSN:"{issn}"' for issn in issns) + ")")
    if kind == "review":
        parts.append('PUB_TYPE:"review"')
    return " AND ".join(parts) + (' NOT PUB_TYPE:"review"' if kind == "article" else "")


def _europepmc_type(item: dict) -> str:
    types = []
    pub_type_list = item.get("pubTypeList")
    if isinstance(pub_type_list, dict):
        types = pub_type_list.get("pubType") or []
    elif isinstance(pub_type_list, list):
        types = pub_type_list
    if isinstance(types, str):
        types = [types]
    if not types and item.get("pubType"):
        types = [item.get("pubType")]
    if any("review" in str(value).lower() for value in types):
        return "review"
    return "article"


def _normalize_europepmc(item: dict) -> dict | None:
    if not isinstance(item, dict):
        return None
    title = _text(item.get("title"))
    if not title:
        return None
    journal_info = item.get("journalInfo") if isinstance(item.get("journalInfo"), dict) else {}
    journal_obj = journal_info.get("journal") if isinstance(journal_info.get("journal"), dict) else {}
    journal = _text(journal_obj.get("title")) or _text(item.get("journalTitle"))
    doi = _valid_doi(item.get("doi"))
    year = _year(item.get("pubYear"))
    pub_date = ""
    first_date = item.get("firstPublicationDate")
    if isinstance(first_date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", first_date.strip()):
        pub_date = first_date.strip()
        if not year:
            year = _year(pub_date[:4])
    if not pub_date and year:
        pub_date = f"{year:04d}"
    issns = _issn_list(
        journal_obj.get("issn"),
        journal_obj.get("essn"),
        item.get("issn"),
    )
    source = str(item.get("source") or "").strip()
    source_id = str(item.get("id") or "").strip()
    if doi:
        url = "https://doi.org/" + doi
    elif source and source_id:
        url = f"https://europepmc.org/article/{source}/{source_id}"
    else:
        url = ""
    authors = _text(item.get("authorString"))
    if not authors:
        author_list = item.get("authorList")
        names = []
        if isinstance(author_list, dict):
            for author in author_list.get("author") or []:
                if not isinstance(author, dict):
                    continue
                name = author.get("fullName") or " ".join(
                    x for x in (author.get("firstName"), author.get("lastName")) if x
                )
                if name:
                    names.append(str(name))
        authors = ", ".join(names)
    try:
        citations = int(item.get("citedByCount") or 0)
    except (TypeError, ValueError):
        citations = 0
    oa = str(item.get("isOpenAccess") or "").upper() == "Y"
    return _paper(
        "europepmc",
        title=title,
        doi=doi,
        journal=journal,
        url=url,
        authors=authors,
        abstract=_text(item.get("abstractText")),
        year=year,
        type_=_europepmc_type(item),
        citations=citations,
        oa=oa,
        issns=issns,
        pub_date=pub_date,
        date_source="europepmc_first_publication_date" if pub_date else "missing",
    )


def _cursor_value(state, cursor):
    if cursor:
        return str(cursor)
    if isinstance(state, str) and state.strip():
        return state.strip()
    if isinstance(state, dict):
        for key in ("cursor", "next_cursor", "nextCursorMark", "cursorMark"):
            value = state.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _europepmc_page(query: str, cursor: str, page_size: int, timeout=_TIMEOUT):
    params = {
        "query": query,
        "format": "json",
        "resultType": "core",
        "pageSize": int(page_size),
        "cursorMark": cursor,
    }
    payload = _get_json(_EUROPEPMC_SEARCH, params, label="Europe PMC")
    result_list = payload.get("resultList")
    if not isinstance(result_list, dict) or not isinstance(result_list.get("result", []), list):
        raise ValueError("Europe PMC 响应格式错误")
    raw_items = [item for item in result_list.get("result", []) if isinstance(item, dict)]
    hit_count = payload.get("hitCount")
    try:
        hit_count = int(hit_count) if hit_count is not None and not isinstance(hit_count, bool) else None
    except (TypeError, ValueError):
        hit_count = None
    return raw_items, hit_count, payload.get("nextCursorMark")


def _search_europepmc(text: str, start: int, end: int, kind: str, offset: int, limit: int,
                      issns: list[str], state=None, cursor=None, author_query: str = "") -> tuple[list[dict], bool]:
    query = _europepmc_query(text, start, end, kind, issns, author_query)
    explicit = _cursor_value(state, cursor)
    if explicit:
        raw_items, hit_count, next_cursor = _europepmc_page(query, explicit, limit)
        skip = 0
        req_cursor = explicit
    elif offset <= 0:
        raw_items, hit_count, next_cursor = _europepmc_page(query, "*", limit)
        skip = 0
        req_cursor = "*"
    elif offset + limit <= 1000:
        raw_items, hit_count, next_cursor = _europepmc_page(query, "*", offset + limit)
        skip = offset
        req_cursor = "*"
    else:
        remaining = offset
        req_cursor = "*"
        raw_items, hit_count, next_cursor = [], None, "*"
        while remaining > 0:
            page_items, hit_count, next_cursor = _europepmc_page(query, req_cursor, min(1000, remaining + limit))
            if len(page_items) <= remaining:
                remaining -= len(page_items)
                if not next_cursor or next_cursor == req_cursor or not page_items:
                    return [], False
                req_cursor = next_cursor
            else:
                raw_items = page_items
                skip = remaining
                break
        else:
            raw_items = []
            skip = 0
        if not raw_items:
            return [], False
    if isinstance(state, dict):
        state["cursor"] = next_cursor
    if skip:
        raw_items = raw_items[skip:skip + limit]
    else:
        raw_items = raw_items[:limit]
    if not raw_items:
        return [], False
    papers = []
    for item in raw_items:
        paper = _normalize_europepmc(item)
        if paper:
            papers.append(paper)
    if hit_count is not None:
        has_more = offset + len(raw_items) < hit_count
    else:
        has_more = bool(next_cursor and next_cursor != req_cursor)
    return papers, has_more


def _arxiv_query(text: str, start: int, end: int, author_query: str = "") -> str:
    cleaned = re.sub(r'["\r\n\t]+', " ", text).strip()
    parts = []
    if cleaned:
        parts.append(f'all:"{cleaned}"')
    if author_query:
        parts.append(f'au:"{author_query}"')
    query = " AND ".join(parts) if parts else 'all:""'
    if start or end:
        date_from = f"{start or 1991}01010000"
        date_to = f"{end or 3000}12312359"
        query += f" AND submittedDate:[{date_from} TO {date_to}]"
    return query


def _normalize_arxiv_entry(entry) -> dict | None:
    normalized = arxiv._normalize_entry(entry)
    if not normalized or not normalized.get("title"):
        return None
    # Never treat Atom `updated` as publication date: only `published` counts.
    published = entry.get("published")
    pub_date = ""
    year = 0
    if isinstance(published, str):
        published = published.strip()
        match = re.match(r"^(\d{4})(?:-(\d{2})-(\d{2}))?", published)
        if match:
            year = _year(match.group(1))
            if match.group(2) and match.group(3):
                pub_date = f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
            elif year:
                pub_date = f"{year:04d}"
    arxiv_id = normalized.get("arxiv_id") or arxiv.parse_id(entry.get("id", "") or "")
    url = f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else normalized.get("url", "")
    authors = normalized.get("authors") or []
    if isinstance(authors, list):
        authors = ", ".join(a for a in authors if a)
    journal_ref = entry.get("arxiv_journal_ref") or entry.get("journal_ref") or ""
    issns = _issn_list(journal_ref)
    return _paper(
        "arxiv",
        title=_text(normalized.get("title", "")),
        doi=_valid_doi(normalized.get("doi")),
        journal=normalized.get("journal") or "arXiv",
        url=url,
        authors=authors or "",
        abstract=_text(normalized.get("abstract", "")),
        year=year,
        type_="article",
        citations=0,
        oa=True,
        issns=issns,
        pub_date=pub_date,
        date_source="arxiv_published" if pub_date else "missing",
        keep_url=True,
    )


def _search_arxiv(text: str, start: int, end: int, kind: str, offset: int, limit: int,
                  issns: list[str], author_query: str = "") -> tuple[list[dict], bool]:
    params = {
        "search_query": _arxiv_query(text, start, end, author_query),
        "start": offset,
        "max_results": limit + 1,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
    }
    url = _ARXIV_API + "?" + urlencode(params)
    try:
        feed = arxiv.fetch_feed(url, timeout=30)
    except Exception:
        raise ValueError("arXiv 请求失败") from None
    if feed is None:
        raise ValueError("arXiv 请求失败")
    entries = list(getattr(feed, "entries", []) or [])
    if entries and str(entries[0].get("title", "")).strip().lower() == "error":
        raise ValueError("arXiv 检索式无效")
    feed_info = getattr(feed, "feed", {}) or {}
    total_raw = None
    if hasattr(feed_info, "get"):
        raw_total = feed_info.get("opensearch_totalresults")
        try:
            total_raw = int(raw_total) if raw_total is not None else None
        except (TypeError, ValueError):
            total_raw = None
    if total_raw is not None:
        has_more = offset + min(len(entries), limit) < total_raw
    else:
        has_more = len(entries) > limit
    entries = entries[:limit]
    papers = []
    for entry in entries:
        paper = _normalize_arxiv_entry(entry)
        if not paper:
            continue
        if kind and paper["type"] != kind:
            continue
        if issns and not any(issn in paper["issns"] for issn in issns):
            continue
        papers.append(paper)
    return papers, has_more


def search_page(src: str, text: str, *, start: int = 0, end: int = 0, kind: str = "",
                offset: int = 0, limit: int = 50, issns=None, state=None, cursor=None,
                api_key: str = "", inst_token: str = "", author_query: str = "",
                author_id: str = ""):
    """Search one source page, returning ``(papers, has_more)``.

    ``start``/``end`` are optional year bounds (0 means open).  ``issns`` is a
    flat list of ISSN strings combined with OR; empty means no restriction.
    ``state``/``cursor`` are optional cursor state (Europe PMC / Scopus).
    """
    if src not in ("pubmed", "europepmc", "arxiv", "scopus"):
        raise ValueError("不支持的数据库")
    text = str(text or "").strip()
    author_query = " ".join(str(author_query or "").split()).strip()
    clean_author = re.sub(r'[()"{}\[\]\\:*?]', " ", author_query)
    clean_author = " ".join(clean_author.split()).strip()
    author_id = re.sub(r"\D", "", str(author_id or ""))
    if not text and not clean_author and not author_id:
        raise ValueError("请输入检索词")
    try:
        start = max(0, int(start or 0))
        end = max(0, int(end or 0))
        offset = max(0, int(offset or 0))
        limit = max(1, min(1000, int(limit or 50)))
    except (TypeError, ValueError):
        raise ValueError("请检查年份与分页参数") from None
    if start and end and start > end:
        raise ValueError("请检查年份范围")
    kind = kind if kind in ("", "article", "review") else ""
    issns = _clean_issns(issns)
    if src == "pubmed":
        return _search_pubmed(text, start, end, kind, offset, limit, issns, clean_author)
    if src == "europepmc":
        return _search_europepmc(text, start, end, kind, offset, limit, issns,
                                 state=state, cursor=cursor, author_query=clean_author)
    if src == "scopus":
        from integrations import elsevier

        return elsevier.search_scopus(
            text,
            api_key,
            insttoken=inst_token,
            start_year=start,
            end_year=end,
            kind=kind,
            issns=issns,
            offset=offset,
            limit=limit,
            cursor_state=state,
            author_query=clean_author,
            author_id=author_id,
        )
    return _search_arxiv(text, start, end, kind, offset, limit, issns, clean_author)
