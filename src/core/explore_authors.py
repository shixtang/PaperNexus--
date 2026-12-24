"""Structured author metadata and author-entity resolution for literature exploration.

Every source normalizes its authors into a shared ``author_items`` list of dicts
so author/institution search, disambiguation and workspace statistics work
uniformly across OpenAlex, Crossref, Semantic Scholar, Scopus and the extra
sources.  All network access is lazy (imported inside the resolver functions)
so importing this module never touches the network.
"""
from __future__ import annotations

import re
import unicodedata

_ORCID_RE = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$")
_AUTHOR_ID_RE = re.compile(r"^A\d+$")
_INSTITUTION_ID_RE = re.compile(r"^I\d+$")
_SPLIT_RE = re.compile(r"[;；|]")

# Fields that participate in ``merge_author_items`` backfilling.
_ID_FIELDS = ("id", "orcid", "scopus_id")


def normalize_name(name: str) -> str:
    """NFKC normalize, strip diacritics, lowercase, keep letters/digits single-spaced."""
    text = unicodedata.normalize("NFKC", str(name or ""))
    text = "".join(
        ch for ch in unicodedata.normalize("NFD", text)
        if unicodedata.category(ch) != "Mn"
    )
    text = text.casefold()
    return " ".join(re.findall(r"[^\W_]+", text))


def normalize_orcid(raw: str) -> str:
    """Return a normalized ``0000-0002-5611-3325`` ORCID, or ``""`` when invalid."""
    text = str(raw or "").strip()
    text = re.sub(r"^https?://(?:www\.)?orcid\.org/", "", text, flags=re.I)
    text = re.sub(r"^orcid:?\s*", "", text, flags=re.I)
    text = re.sub(r"[\s-]+", "", text).upper()
    if len(text) != 16 or not text[:-1].isdigit() or text[-1] not in "0123456789X":
        return ""
    normalized = "-".join([text[0:4], text[4:8], text[8:12], text[12:16]])
    return normalized if _ORCID_RE.fullmatch(normalized) else ""


def short_openalex_id(raw: str, prefix: str = "A") -> str:
    """Extract a short OpenAlex entity id (e.g. ``A5023888391``), else ``""``."""
    text = str(raw or "").strip()
    text = re.sub(r"^https?://(?:www\.)?openalex\.org/", "", text, flags=re.I)
    text = text.strip().upper()
    return text if re.fullmatch(rf"{re.escape(prefix)}\d+", text) else ""


def _author_item(name: str, **kwargs) -> dict:
    item = dict(
        name=" ".join(str(name or "").split()),
        norm="",
        id="",
        scopus_id="",
        orcid="",
        pos="middle",
        corresponding=None,
        affil="",
    )
    item.update(kwargs)
    item["name"] = item["name"].strip()
    item["norm"] = normalize_name(item["name"])
    item["affil"] = str(item.get("affil") or "")[:140]
    item["id"] = str(item.get("id") or "")
    item["scopus_id"] = str(item.get("scopus_id") or "")
    item["orcid"] = normalize_orcid(item.get("orcid"))
    if item.get("pos") not in ("first", "middle", "last"):
        item["pos"] = "middle"
    raw_corresponding = item.get("corresponding")
    item["corresponding"] = (
        None if raw_corresponding is None else bool(raw_corresponding)
    )
    return item


def _infer_positions(items: list) -> None:
    n = len(items)
    for i, item in enumerate(items):
        if n == 1:
            item["pos"] = "first"
        elif i == 0:
            item["pos"] = "first"
        elif i == n - 1:
            item["pos"] = "last"
        else:
            item["pos"] = "middle"


def from_openalex_authorships(authorships) -> list:
    """Parse OpenAlex ``authorships`` into ``author_items`` (capped at 60)."""
    items: list = []
    if not isinstance(authorships, (list, tuple)):
        return items
    for auth in authorships:
        if not isinstance(auth, dict):
            continue
        author = auth.get("author") or {}
        if not isinstance(author, dict):
            author = {}
        name = " ".join(str(author.get("display_name") or "").split()).strip()
        if not name:
            continue
        pos = str(auth.get("author_position") or "").strip().lower()
        if pos not in ("first", "middle", "last"):
            pos = "middle"
        affil = ""
        institutions = auth.get("institutions") or []
        if isinstance(institutions, (list, tuple)) and institutions:
            first = institutions[0]
            if isinstance(first, dict):
                affil = " ".join(str(first.get("display_name") or "").split())
        if not affil:
            raw_aff = auth.get("raw_affiliation_strings") or auth.get("raw_affiliation_string")
            if isinstance(raw_aff, str):
                raw_aff = [raw_aff]
            if isinstance(raw_aff, (list, tuple)) and raw_aff:
                affil = " ".join(str(raw_aff[0] or "").split())
        items.append(_author_item(
            name,
            id=short_openalex_id(author.get("id"), "A"),
            orcid=author.get("orcid"),
            pos=pos,
            corresponding=auth.get("is_corresponding"),
            affil=affil,
        ))
    if len(items) > 60:
        # Keep first 30 + last 30 + any corresponding beyond those windows.
        first = items[:30]
        last = items[-30:]
        seen = {id(x) for x in first + last}
        extra = [x for x in items if id(x) not in seen and x.get("corresponding")]
        items = first + last + extra
    return items


def from_crossref_authors(authors) -> list:
    items: list = []
    if not isinstance(authors, (list, tuple)):
        return items
    for author in authors:
        if not isinstance(author, dict):
            continue
        given = " ".join(str(author.get("given") or "").split()).strip()
        family = " ".join(str(author.get("family") or "").split()).strip()
        name = " ".join(str(author.get("name") or "").split()).strip()
        if name and not given and not family:
            display = name
        else:
            display = " ".join(x for x in (given, family) if x)
        if not display:
            continue
        affil = ""
        aff = author.get("affiliation") or []
        if isinstance(aff, (list, tuple)) and aff:
            first = aff[0]
            if isinstance(first, dict):
                affil = " ".join(str(first.get("name") or "").split())
        items.append(_author_item(
            display,
            orcid=author.get("ORCID"),
            affil=affil,
        ))
    _infer_positions(items)
    return items


def from_s2_authors(authors) -> list:
    items: list = []
    if not isinstance(authors, (list, tuple)):
        return items
    for author in authors:
        if isinstance(author, dict):
            name = " ".join(str(author.get("name") or "").split()).strip()
        else:
            name = " ".join(str(author or "").split()).strip()
        if not name:
            continue
        items.append(_author_item(name))
    _infer_positions(items)
    return items


def from_scopus_authors(raw_authors, creator: str = "") -> list:
    items: list = []
    if isinstance(raw_authors, list):
        for a in raw_authors:
            if not isinstance(a, dict):
                continue
            name = " ".join(str(a.get("authname") or "").split()).strip()
            if not name:
                given = " ".join(str(a.get("given-name") or "").split()).strip()
                surname = " ".join(str(a.get("surname") or "").split()).strip()
                name = " ".join(x for x in (given, surname) if x)
            if not name:
                continue
            authid = re.sub(r"\D", "", str(a.get("authid") or ""))
            affil = " ".join(str(a.get("affilname") or a.get("affiliation") or "").split())
            items.append(_author_item(
                name,
                scopus_id=authid,
                affil=affil,
            ))
    if not items and creator:
        name = " ".join(str(creator).split()).strip()
        if name:
            items.append(_author_item(name))
    _infer_positions(items)
    return items


def from_names(authors) -> list:
    """Accept a comma/semicolon string or a list of strings/dicts."""
    items: list = []
    if isinstance(authors, str):
        raw = [s.strip() for s in re.split(r"[,;；|]", authors) if s.strip()]
    elif isinstance(authors, (list, tuple)):
        raw = authors
    else:
        return items
    names: list = []
    for value in raw:
        if isinstance(value, dict):
            name = " ".join(str(value.get("name") or value.get("display_name") or "").split()).strip()
            if not name:
                given = " ".join(str(value.get("given") or value.get("given-name") or "").split()).strip()
                family = " ".join(str(value.get("family") or value.get("surname") or "").split()).strip()
                name = " ".join(x for x in (given, family) if x)
        else:
            name = " ".join(str(value or "").split()).strip()
        if name:
            names.append(name)
    for name in names:
        items.append(_author_item(name))
    _infer_positions(items)
    return items


def paper_author_items(paper: dict) -> list:
    """Return validated ``author_items`` from a paper, or derive from legacy authors."""
    if isinstance(paper, dict):
        items = paper.get("author_items")
        if isinstance(items, list) and items:
            return [dict(x) for x in items if isinstance(x, dict)]
        return from_names(paper.get("authors") or "")
    return []


def _author_key(item: dict) -> str:
    return item.get("id") or item.get("orcid") or item.get("norm") or ""


def _same_author(a: dict, b: dict) -> bool:
    if a.get("id") and b.get("id") and a["id"] == b["id"]:
        return True
    if a.get("orcid") and b.get("orcid") and a["orcid"] == b["orcid"]:
        return True
    if a.get("scopus_id") and b.get("scopus_id") and a["scopus_id"] == b["scopus_id"]:
        return True
    return name_matches(a.get("name") or "", b.get("name") or "") or (
        bool(a.get("norm")) and a.get("norm") == b.get("norm")
    )


def _backfill(dst: dict, src: dict) -> None:
    for field in _ID_FIELDS:
        if not dst.get(field) and src.get(field):
            dst[field] = src[field]
    if not dst.get("affil") and src.get("affil"):
        dst["affil"] = src["affil"]
    if src.get("corresponding"):
        dst["corresponding"] = True
    if dst.get("pos") == "middle" and src.get("pos") in ("first", "last"):
        dst["pos"] = src["pos"]
    # Prefer the longer display name for readability.
    if len(src.get("name") or "") > len(dst.get("name") or ""):
        dst["name"] = src["name"]


def merge_author_items(existing, incoming) -> list:
    """Merge two ``author_items`` lists, preferring OpenAlex-enriched entries."""
    existing = [dict(x) for x in existing if isinstance(x, dict)] if isinstance(existing, list) else []
    incoming = [dict(x) for x in incoming if isinstance(x, dict)] if isinstance(incoming, list) else []
    if not existing:
        return incoming
    if not incoming:
        return existing
    merged = [dict(x) for x in existing]
    for inc in incoming:
        matched = False
        for m in merged:
            if _same_author(m, inc):
                _backfill(m, inc)
                matched = True
                break
        if not matched:
            merged.append(dict(inc))
    return merged


def _name_orders(tokens):
    """Yield ``(given_tokens, surname)`` interpretations of a normalized token list."""
    if not tokens:
        return
    if len(tokens) == 1:
        yield (), tokens[0]
        return
    yield tuple(tokens[:-1]), tokens[-1]
    yield tuple(tokens[1:]), tokens[0]


def _token_match(candidate_token: str, query_token: str) -> bool:
    if candidate_token == query_token:
        return True
    if len(query_token) == 1 and candidate_token.startswith(query_token):
        return True
    if len(candidate_token) == 1 and query_token.startswith(candidate_token):
        return True
    return False


def _given_match(c_given, q_given) -> bool:
    """Every query given-name token matches a distinct candidate given token."""
    if not q_given:
        return True  # surname-only query
    if not c_given:
        return False  # query demands a given name the candidate lacks
    used = set()
    for q in q_given:
        matched = False
        for idx, c in enumerate(c_given):
            if idx in used:
                continue
            if _token_match(c, q):
                used.add(idx)
                matched = True
                break
        if not matched:
            return False
    return True


def name_matches(candidate_name: str, query_name: str) -> bool:
    """Surname + given-initial tolerant name matching (handles inverted order)."""
    cand = normalize_name(candidate_name)
    qry = normalize_name(query_name)
    if not qry:
        return True
    if not cand:
        return False
    if cand == qry:
        return True
    cand_tokens = cand.split()
    qry_tokens = qry.split()
    # Contiguous token-substring match (e.g. "M. Yaghi" inside "Omar M. Yaghi").
    if len(qry_tokens) <= len(cand_tokens):
        for i in range(len(cand_tokens) - len(qry_tokens) + 1):
            if cand_tokens[i:i + len(qry_tokens)] == qry_tokens:
                return True
    for c_given, c_surname in _name_orders(cand_tokens):
        for q_given, q_surname in _name_orders(qry_tokens):
            if c_surname != q_surname:
                continue
            if _given_match(c_given, q_given):
                return True
    return False


def _split_ids(author_id) -> list:
    if not author_id:
        return []
    if isinstance(author_id, (list, tuple)):
        raw = [str(x).strip() for x in author_id if str(x).strip()]
    else:
        raw = [s.strip() for s in re.split(r"[,;；|\s]+", str(author_id)) if s.strip()]
    return [x for x in raw if x]


def _no_conflicting_id(item: dict, ids: list) -> bool:
    """True when the item has no same-system id conflicting with the provided ids."""
    item_id = item.get("id") or ""
    item_orcid = item.get("orcid") or ""
    item_scopus = item.get("scopus_id") or ""
    for aid in ids:
        if aid == item_id or aid == item_orcid or aid == item_scopus:
            continue
        if _AUTHOR_ID_RE.fullmatch(aid) and item_id and item_id != aid:
            return False
        if _ORCID_RE.fullmatch(aid) and item_orcid and item_orcid != aid:
            return False
        if aid.isdigit() and item_scopus and item_scopus != aid:
            return False
    return True


def author_item_matches(item: dict, *, query: str = "", author_id: str = "",
                        role: str = "any", total_authors: int = 1) -> bool:
    if not isinstance(item, dict):
        return False
    if role == "first" and item.get("pos") != "first":
        return False
    if role == "last_or_corr" and not (
        item.get("corresponding") or item.get("pos") == "last" or total_authors == 1
    ):
        return False
    if author_id:
        ids = _split_ids(author_id)
        item_ids = {item.get("id") or "", item.get("orcid") or "", item.get("scopus_id") or ""}
        if any(aid in item_ids for aid in ids):
            return True
        if query and _no_conflicting_id(item, ids):
            return name_matches(item.get("name") or "", query)
        return False
    if query:
        return name_matches(item.get("name") or "", query)
    return True


def paper_matches_author(paper: dict, *, query: str = "", author_id: str = "",
                         role: str = "any", mode: str = "any") -> bool:
    if not isinstance(paper, dict):
        return False
    items = paper_author_items(paper)
    total = len(items) or 1
    names = [s.strip() for s in _SPLIT_RE.split(str(query or "")) if s.strip()]
    ids = _split_ids(author_id)
    terms = [("name", n) for n in names] + [("id", i) for i in ids]
    if not terms:
        return True

    def term_ok(kind, value):
        for item in items:
            if kind == "name":
                if author_item_matches(item, query=value, role=role, total_authors=total):
                    return True
            else:
                if author_item_matches(item, author_id=value, role=role, total_authors=total):
                    return True
        return False

    if mode == "all":
        return all(term_ok(k, v) for k, v in terms)
    return any(term_ok(k, v) for k, v in terms)


def _affiliation_match(candidate_affiliations, aff_norm: str) -> bool:
    if not aff_norm:
        return False
    aff_tokens = aff_norm.split()
    for value in candidate_affiliations or []:
        value_norm = normalize_name(value)
        if aff_norm in value_norm or all(t in value_norm for t in aff_tokens):
            return True
    return False


def resolve_authors(query: str, *, affiliation: str = "", config=None, limit: int = 8) -> list:
    from integrations import openalex

    if config is not None:
        openalex.configure(config)
    limit = max(1, int(limit or 8))
    candidates = openalex.search_authors_detailed(query, limit=max(limit, 10))
    grouper = getattr(openalex, "group_author_candidates", None)
    if callable(grouper):
        candidates = grouper(candidates)
    aff_norm = normalize_name(affiliation)
    out = []
    for c in candidates:
        if not isinstance(c, dict):
            continue
        c = dict(c)
        c["affiliation_matched"] = _affiliation_match(c.get("affiliations"), aff_norm)
        out.append(c)
    if aff_norm:
        out.sort(key=lambda x: (not x.get("affiliation_matched"), -(x.get("works_count") or 0)))
    return out[:limit]


def resolve_institutions(query: str, *, config=None, limit: int = 8) -> list:
    from integrations import openalex

    if config is not None:
        openalex.configure(config)
    return openalex.search_institutions(query, limit=max(1, int(limit or 8)))


def aggregate_workspace_stats(papers: list, *, top_n: int = 12) -> dict:
    """Pure local aggregation over already-fetched papers."""
    papers = [p for p in papers if isinstance(p, dict)]
    top_n = max(1, int(top_n or 12))
    total = len(papers)

    author_agg = {}
    for p in papers:
        for item in paper_author_items(p):
            key = item.get("id") or item.get("norm") or ""
            if not key:
                continue
            agg = author_agg.setdefault(key, dict(
                name=item.get("name") or "", id=item.get("id") or "",
                orcid=item.get("orcid") or "", affil=item.get("affil") or "",
                count=0, first_count=0, last_corr_count=0, citations=0,
            ))
            agg["count"] += 1
            if item.get("pos") == "first":
                agg["first_count"] += 1
            if item.get("corresponding") or item.get("pos") == "last":
                agg["last_corr_count"] += 1
            try:
                agg["citations"] += int(p.get("citations") or 0)
            except (TypeError, ValueError):
                pass
            if len(item.get("name") or "") > len(agg["name"]):
                agg["name"] = item.get("name")
            for field in ("id", "orcid", "affil"):
                if not agg[field] and item.get(field):
                    agg[field] = item[field]
    top_authors = sorted(
        author_agg.values(), key=lambda x: (-x["count"], -x["citations"])
    )[:top_n]
    top_corresponding = sorted(
        (a for a in author_agg.values() if a["last_corr_count"] > 0),
        key=lambda x: (-x["last_corr_count"], -x["citations"], -x["count"]),
    )[:top_n]

    affil_agg = {}
    for p in papers:
        seen = set()
        for item in paper_author_items(p):
            aff = item.get("affil") or ""
            if not aff:
                continue
            key = normalize_name(aff)
            if not key or key in seen:
                continue
            seen.add(key)
            entry = affil_agg.setdefault(key, {"name": aff, "count": 0})
            entry["count"] += 1
    top_affiliations = sorted(affil_agg.values(), key=lambda x: -x["count"])[:top_n]

    journal_agg = {}
    for p in papers:
        journal = str(p.get("journal") or "").strip()
        if not journal:
            continue
        key = journal.casefold()
        entry = journal_agg.setdefault(key, dict(
            name=journal, count=0, cas_zone=None, jcr=None, impact_factor=None,
        ))
        entry["count"] += 1
        for field in ("cas_zone", "jcr", "impact_factor"):
            if entry[field] is None and p.get(field) is not None:
                entry[field] = p[field]
    top_journals = sorted(journal_agg.values(), key=lambda x: -x["count"])[:top_n]

    year_agg = {}
    for p in papers:
        try:
            year = int(p.get("year") or 0)
        except (TypeError, ValueError):
            year = 0
        if year:
            year_agg[year] = year_agg.get(year, 0) + 1
    year_distribution = [
        {"year": y, "count": c}
        for y, c in sorted(year_agg.items(), reverse=True)[:15]
    ]

    with_abstract = sum(1 for p in papers if p.get("abstract"))
    return {
        "total": total,
        "top_authors": top_authors,
        "top_corresponding": top_corresponding,
        "top_affiliations": top_affiliations,
        "top_journals": top_journals,
        "year_distribution": year_distribution,
        "abstract_coverage": {"with_abstract": with_abstract, "without_abstract": total - with_abstract},
    }
