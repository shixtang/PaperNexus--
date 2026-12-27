"""Conservative paper identity checks for attachments and non-research notices."""

import re
import unicodedata
from urllib.parse import unquote
from core.paper_identity import citation_doi

_RELATIONS = {
    "is-preprint-of": "正式版", "has-preprint": "预印本",
    "is-version-of": "原版本", "has-version": "其他版本",
    "is-new-version-of": "旧版本", "is-previous-version-of": "新版本",
    "is-supplement-to": "对应正文", "is-supplemented-by": "补充材料",
    "has-component": "附属条目", "is-component-of": "对应正文",
}


def crossref_relations(item):
    """Keep explicit version links as metadata only. Never copy evidence along a link."""
    raw = item.get("relation")
    if not isinstance(raw, dict):
        return []
    own = citation_doi(item.get("DOI"))
    links = []
    for kind, label in _RELATIONS.items():
        entries = raw.get(kind, [])
        for entry in (entries if isinstance(entries, list) else [entries]):
            if not isinstance(entry, dict) or str(entry.get("id-type") or "doi").lower() not in ("doi", "doi-uri"):
                continue
            doi = citation_doi(entry.get("id"))
            link = dict(doi=doi, kind=kind, label=label, source="Crossref")
            if doi and doi != own and link not in links:
                links.append(link)
                if len(links) == 20:
                    return links
    return links

_DOI_FULL = re.compile(r'^10\.\d{4,9}/[^\s<>"?#]+$', re.I)
_ATTACHMENT_DOI = re.compile(
    r'[._\-](?:s\d{1,4}|suppl(?:ement(?:al|ary)?)?\d*|supp\d*'
    r'|fig(?:ure)?s?\d*[a-z]?|table?s?\d*[a-z]?|appendix\d*'
    r'|movie\d*|video\d*)$',
    re.I,
)
_ATTACHMENT_TITLE = re.compile(
    r'^(?:'
    r'(?:supporting|supplementary|supplemental|electronic\s+supplementary)\s+'
    r'(?:online\s+)?(?:information|materials?|data|files?|notes?|figures?|tables?|text|methods?|movie|video|appendix)\b'
    r'|(?:supporting|supplementary|supplemental)\s+(?:information\s+)?(?:for|to)\b'
    r'|(?:figure|fig\.?|table|scheme|chart|movie|video)\s*(?:s\d+|\d+[a-z]?)\b'
    r'|appendix\s*(?:[a-z0-9]+)?\s*[:.\-]'
    r'|\[(?:supporting|supplementary)\s+information\]'
    r')',
    re.I,
)
_NOTICE_TITLE = re.compile(
    r'^(?:'
    r'retraction(?:\s+(?:notice|note|statement))?(?:\s*[:\-]|\s+(?:to|of|for|in)\s*:|\s*$)'
    r'|retracted(?:\s+article)?(?:\s*[:\-]|\s*$)'
    r'|notice\s+of\s+retraction\b'
    r'|expression\s+of\s+concern\b'
    r'|erratum(?:\s+notice)?(?:\s*[:\-]|\s+to\b|\s*$)'
    r'|corrigendum(?:\s+notice)?(?:\s*[:\-]|\s+to\b|\s*$)'
    r'|(?:author\s+|publisher\s+)?correction(?:\s*[:\-]|\s+to\b|\s*$)'
    r'|(?:guest\s+)?editorial(?:\s*[:\-]|\s+board\b|\s*$)'
    r'|editorial\s+board\b'
    r'|(?:conference|meeting)\s+abstracts?(?:\s*[:\-]|\s*$)'
    r'|abstracts?\s+(?:from|of|presented)\b'
    r'|late[- ]breaking\s+abstracts?\b'
    r'|abstract\s+\d+\s*[:.\-]'
    r')',
    re.I,
)
_CONFERENCE_JOURNAL = re.compile(
    r'^(?:meeting\s+abstracts?|conference\s+abstracts?|abstracts?\s+(?:from|of)\b)',
    re.I,
)
_ATTACHMENT_TYPES = {
    'component', 'supplement', 'supplementary-material', 'supplementary_material',
    'supplementary-materials', 'supplementary_materials',
    'figure', 'table', 'dataset', 'peer-review', 'peer_review',
}
_NOTICE_TYPES = {
    'retraction', 'erratum', 'editorial', 'correction', 'paratext',
    'expression-of-concern', 'expression_of_concern',
    'conference-abstract', 'meeting-abstract', 'proceedings-abstract',
}
_WARNINGS = {
    'attachment': '该条目为附件或补充材料，不是独立论文，无法保存或导入 Zotero；请更新检索后重试',
    'notice': '该条目为撤稿通知、勘误、社论或会议摘要等非研究性条目，无法保存或导入 Zotero；请更新检索后重试',
}


def _norm_doi(value):
    text = unquote(str(value or '')).strip()
    text = re.sub(r'^https?://(?:dx\.)?doi\.org/', '', text, flags=re.I)
    text = re.sub(r'^doi:\s*', '', text, flags=re.I)
    text = text.strip().rstrip('.,;:。').lower()
    return text if len(text) <= 300 and _DOI_FULL.fullmatch(text) else ''


def _norm_text(value):
    text = unicodedata.normalize('NFKC', str(value or '')).casefold()
    return ' '.join(text.split())


def _component_entries(item):
    if not isinstance(item, dict):
        return []
    relation = item.get('relation')
    if not isinstance(relation, dict):
        return []
    raw = relation.get('is-component-of')
    if isinstance(raw, dict):
        return [raw] if raw else []
    if isinstance(raw, str):
        return [raw] if raw.strip() else []
    if isinstance(raw, (list, tuple)):
        return [entry for entry in raw if entry]
    return []


def is_component_item(item):
    return bool(_component_entries(item))


def component_parent(item):
    """Return the unambiguous explicit DOI in relation.is-component-of."""
    parents = []
    for entry in _component_entries(item):
        if isinstance(entry, dict):
            id_type = str(entry.get('id-type') or '').strip().lower()
            if id_type and id_type not in ('doi', 'doi-uri'):
                continue
            value = entry.get('id')
        elif isinstance(entry, str):
            value = entry
        else:
            continue
        doi = _norm_doi(value)
        if doi and doi not in parents:
            parents.append(doi)
    return parents[0] if len(parents) == 1 else ''


def identity_kind(paper):
    if not isinstance(paper, dict):
        return ''
    if paper.get('_is_component') or paper.get('_parent_doi') or is_component_item(paper):
        return 'attachment'
    doi = _norm_doi(paper.get('doi'))
    if doi and _ATTACHMENT_DOI.search(doi):
        return 'attachment'
    kind = str(paper.get('type') or '').strip().lower()
    if kind in _ATTACHMENT_TYPES:
        return 'attachment'
    title = _norm_text(paper.get('title'))
    if title and _ATTACHMENT_TITLE.search(title):
        return 'attachment'
    if kind in _NOTICE_TYPES:
        return 'notice'
    if title and _NOTICE_TITLE.search(title):
        return 'notice'
    journal = _norm_text(paper.get('journal') or paper.get('venue'))
    if journal and _CONFERENCE_JOURNAL.search(journal):
        return 'notice'
    return ''


def excluded(paper):
    return bool(identity_kind(paper))


def identity_warning(paper):
    return _WARNINGS.get(identity_kind(paper), '')
