"""Shared identity rules for harvested papers and exploration candidates."""
from collections import defaultdict
import re
from urllib.parse import unquote


def doi_key(value):
    value = unquote(str(value or "").strip()).casefold()
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value).strip()


def title_key(value):
    return " ".join(str(value or "").lower().split())


def _unique(mapping, key):
    matches = mapping.get(key, ())
    return next(iter(matches)) if len(matches) == 1 else None


def groups(papers):
    """Resolve weak identifiers only after seeing all DOI conflicts in this batch."""
    titles, urls = defaultdict(set), defaultdict(set)
    entries = []
    for p in papers:
        doi = doi_key(p.get("doi"))
        title = title_key(p.get("title"))
        url = (p.get("url") or "").strip()
        if not (doi or title or url):
            continue
        if doi and "/figshare." not in doi:
            if title:
                titles[title].add(doi)
            if url:
                urls[url].add(doi)
        entries.append((p, doi, title, url))
    result, weak_urls = {}, {}
    for p, doi, title, url in entries:
        # Figshare supplements sometimes carry the exact parent title.
        if "/figshare." in doi and _unique(titles, title):
            continue
        strong = doi or _unique(urls, url) or _unique(titles, title)
        if strong:
            key = ("doi", strong)
        else:
            key = ("title", title) if title else ("url", url)
            if url:
                key = weak_urls.setdefault(url, key)
        result.setdefault(key, []).append(p)
    return result.values()


def combine(papers):
    """Combine compatible exploration records while retaining every search origin."""
    for group in groups(papers):
        old = dict(group[0])
        origins = list(old.get("origins") or [])
        sources = set(old.get("sources") or [])
        for p in group[1:]:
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
                other = doi_key(rows[0]["doi"])
                if not (doi and other and doi != other):
                    return rows[0], reason
        return None, ""
