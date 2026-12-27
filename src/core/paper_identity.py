"""Shared identity rules for harvested papers and exploration candidates."""
from collections import defaultdict
import re
import json
import hashlib
from urllib.parse import unquote


def doi_key(value):
    value = unquote(str(value or "").strip()).casefold()
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value).strip()


def citation_doi(value):
    """Return an identifier, never a URL or query. SICI uses balanced angle brackets."""
    raw = str(value or "")
    if re.search(r"[\x00-\x1f\x7f]", raw):
        return ""
    doi = doi_key(raw)
    if (len(doi) > 250 or not re.fullmatch(r'10\.\d{4,9}/[^\s"?#\\\x00-\x1f\x7f]+', doi)
            or re.search(r"[<>]", re.sub(r"<[a-z0-9._:;()/-]+>", "", doi))):
        return ""
    return doi


def source_id(value):
    match = re.fullmatch(r"(?:https?://openalex\.org/)?(W[0-9]+)", str(value or ""), re.I)
    return match[1].upper() if match else ""


def citation_key(paper):
    return citation_doi(paper.get("doi")) or citation_source_id(paper)


def citation_source_id(paper):
    return "" if paper.get("source_id_conflict") else source_id(paper.get("openalex_id"))


def title_key(value):
    return " ".join(str(value or "").lower().split())


def _authors(p):
    names = p.get("authors") or ()
    if isinstance(names, str):
        try:
            names = json.loads(names)
        except (ValueError, TypeError):
            names = [names]
    if not isinstance(names, (tuple, list)):
        names = [names]
    return tuple(title_key(n) for n in names if n)


def _traits(p):
    year = str(p.get("year") or p.get("pub_date") or "")[:4]
    return (year if year.isdigit() and year != "0" else "", title_key(p.get("journal")),
            _authors(p), source_id(p.get("openalex_id")))


def weak_key(p):
    """Two same-title publications may both lack a DOI. Never key by title alone."""
    url = (p.get("url") or "").strip()
    title = title_key(p.get("title"))
    if url:
        title = re.sub(r"\s*\((?:early online|online first|advance online publication)\)$", "", title)
    material = (title, _traits(p), url, p.get("type") or "")
    return "title:" + hashlib.sha256(json.dumps(material, ensure_ascii=False).encode()).hexdigest()[:32]


def compatible(a, b):
    """Only use weak evidence when it corroborates rather than contradicts metadata."""
    da, db = doi_key(a.get("doi")), doi_key(b.get("doi"))
    if da and db:
        return da == db
    ya, ja, aa, ia = _traits(a)
    yb, jb, ab, ib = _traits(b)
    if ia and ib:
        return ia == ib
    if (ya and yb and ya != yb) or (ja and jb and ja != jb) or (aa and ab and aa[0] != ab[0]):
        return False
    if a.get("type") and b.get("type") and a["type"] != b["type"]:
        return False
    url = (a.get("url") or "").strip()
    same_url = bool(url and url == (b.get("url") or "").strip())
    ta, tb = title_key(a.get("title")), title_key(b.get("title"))
    if same_url and weak_key(a) == weak_key(b):
        return True
    if ta and tb and ta != tb:
        return False
    if same_url:
        return True
    evidence = sum(bool(x and x == y) for x, y in ((ya, yb), (ja, jb), (aa, ab)))
    return bool(ta and ta == tb and (evidence >= 2 or
                (not da and not db and weak_key(a) == weak_key(b))))


def groups(papers):
    """Only promote a missing DOI when there is a single compatible identity."""
    titles, urls, ids = defaultdict(list), defaultdict(list), defaultdict(list)
    entries = []
    for p in papers:
        doi = doi_key(p.get("doi"))
        title = title_key(p.get("title"))
        url = (p.get("url") or "").strip()
        if not (doi or title or url):
            continue
        oid = _traits(p)[3]
        if doi and "/figshare." not in doi:
            for table, value in ((titles, title), (urls, url), (ids, oid)):
                if value:
                    table[value].append(p)
        entries.append((p, doi, title, url, oid))
    result = {}
    for p, doi, title, url, oid in entries:
        if "/figshare." in doi and len({doi_key(x.get("doi")) for x in titles.get(title, ())}) == 1:
            continue
        if not doi:
            options = [*ids.get(oid, ()), *urls.get(url, ()), *titles.get(title, ())]
            matches = {doi_key(x["doi"]) for x in options if compatible(x, p)}
            if len(matches) == 1:
                doi = matches.pop()
        result.setdefault(doi or weak_key(p), []).append(p)
    return result.values()


def combine(papers):
    """Combine compatible exploration records while retaining every search origin."""
    batches = list(groups(papers))
    names, ids = defaultdict(set), defaultdict(set)
    for i, group in enumerate(batches):
        for item in group:
            title = title_key(item.get("title"))
            oid = source_id(item.get("openalex_id"))
            if title:
                names[title].add(i)
            if oid:
                ids[oid].add(i)
    for group in batches:
        old = dict(group[0])
        links = []
        for item in group:
            for link in item.get("publication_relations") or []:
                if link not in links and len(links) < 20:
                    links.append(link)
        if links:
            old["publication_relations"] = links
        if (any(len(ids[source_id(p.get("openalex_id"))]) > 1 for p in group)
                or len({v for p in group if (v := source_id(p.get("openalex_id")))}) > 1):
            old["source_id_conflict"] = True
            old["identity_note"] = "来源标识与 DOI 对应关系有冲突，请核对原文"
        elif any(len(names[title_key(p.get("title"))]) > 1 for p in group):
            old["identity_note"] = "存在同题记录，身份未合并"
        origins = list(old.get("origins") or [])
        sources = set(old.get("sources") or [])
        for p in group[1:]:
            from utils.explore_ranks import merge_journal
            merge_journal(old, p)
            origins.extend(p.get("origins") or [])
            sources.update(p.get("sources") or [])
            if p.get("citation_source") and (p.get("citations") or 0) > (old.get("citations") or 0):
                old.update(citations=p["citations"], citation_source=p["citation_source"])
            if not old.get("abstract") and p.get("abstract"):
                old.update(abstract=p["abstract"], abstract_source=p.get("abstract_source") or
                           " / ".join(p.get("sources") or []))
            for k, v in p.items():
                if not old.get(k) and k not in ("abstract_source", "citation_source"):
                    old[k] = v
        if origins:
            old["origins"] = origins
        old["sources"] = sorted(sources)
        yield old


class ArticleIndex:
    """Resolve a saved row by DOI, then an unambiguous compatible URL or title."""
    def __init__(self, rows):
        self.dois, self.urls, self.titles = (defaultdict(list) for _ in range(3))
        for row in rows:
            for index, value in ((self.dois, doi_key(row["doi"])), (self.urls, row["url"]),
                                 (self.titles, title_key(row["title"]))):
                if value:
                    index[value].append(row)

    def match(self, paper, *, title=True):
        doi = doi_key(paper.get("doi"))
        url = (paper.get("url") or "").strip()
        fields = [(self.dois, doi, "DOI"), (self.urls, url, "URL")]
        if title:
            fields.append((self.titles, title_key(paper.get("title")), "标题精确"))
        for index, key, reason in fields:
            rows = index.get(key, ())
            if len(rows) == 1:
                if compatible(paper, rows[0]):
                    return rows[0], reason
        return None, ""
