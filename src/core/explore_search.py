"""Bounded, read-only scholarly searches. No database writes or LLM calls."""
import math
import os
import re
import time
import unicodedata
from collections import Counter
from contextlib import nullcontext
from urllib.parse import quote, unquote

import requests

from core import explore_identity, explore_scope, explore_authors
from core.rate_limiter import get_domain_limiter
from integrations import openalex, crossref

_URL = dict(openalex=openalex.OPENALEX_URL, crossref='https://api.crossref.org/works',
            s2='https://api.semanticscholar.org/graph/v1/paper')
_EXTRA = explore_scope.EXTRA_SOURCES
_ALL_SOURCES = set(_URL) | set(_EXTRA)
_OA = ('id,doi,title,publication_year,abstract_inverted_index,referenced_works,is_retracted,'
       'authorships,primary_location,cited_by_count,open_access,type')
_S2 = 'externalIds,title,venue,year,authors,abstract,citationCount,isOpenAccess,publicationTypes,url'
_DOI = re.compile(r'\b10\.\d{4,9}/[^\s<>"?#]+', re.I)
_STOP = set('a an and the in of for with by to at on or from is are as using via through this that we our its these it be was were has have can into their which'.split())
_MAX_DEEP_REQUESTS = 30
_MAX_COMPONENT_LOOKUPS = 5
_PAGE_SIZE = 100


def _dois(text):
    return {s.lower().rstrip('.,;:。') for s in _DOI.findall(unquote(text))}


def pdf_doi(data: bytes) -> str:
    if not data.startswith(b'%PDF-') or len(data) > 20 * 1024 * 1024:
        raise ValueError('请选择 20 MB 以内的 PDF 文件')
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        with fitz.open(stream=data, filetype='pdf') as doc:
            found = _dois(doc[0].get_text())
    except Exception:
        raise ValueError('无法读取 PDF 首页，请直接输入 DOI') from None
    if len(found) != 1:
        raise ValueError('首页未识别出唯一 DOI，请核对后手动输入')
    return found.pop()


def _norm(text):
    return ' '.join(re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', text or '').casefold()))


def _stem(w):
    if len(w) > 4 and w.endswith('ies'):
        return w[:-3] + 'y'
    if len(w) > 5 and w.endswith(('ches', 'shes', 'sses', 'xes', 'zes')):
        return w[:-2]
    if len(w) > 4 and w.endswith('s') and not w.endswith(('ss', 'is', 'us', 'ics')):
        return w[:-1]
    if len(w) > 6 and w.endswith('ing'):
        base = w[:-3]
        if len(base) >= 4 and base[-1] == base[-2] and base[-1] not in 'lsz':
            base = base[:-1]
        return base
    if len(w) > 5 and w.endswith('ed') and not w.endswith(('eed', 'ied')):
        return w[:-2]
    return w


def _tokens(text):
    return [_stem(w) for w in _norm(text).split() if w not in _STOP]


def _raw_issns(values):
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, (list, tuple, set)):
        return []
    return explore_scope.normalize_issns(list(values))


def _paper(src, w):
    journal_issns = []
    component, parent_doi = False, ''
    if src == 'openalex':
        source = ((w.get('primary_location') or {}).get('source') or {})
        journal_issns = _raw_issns(source.get('issn'))
        a = openalex._normalize_work(w)
        linking = explore_scope.normalize_issn(source.get("issn_l"))
        if linking:
            a["journal_issn_l"] = linking
            if linking not in journal_issns:
                journal_issns.append(linking)
        sid = str(source.get("id") or "").rsplit("/",1)[-1].upper()
        if re.fullmatch(r"S\d+", sid):
            a["journal_source_id"] = sid
        if source.get("host_organization_name"):
            a["journal_publisher"] = source["host_organization_name"]
        a.update(authors=', '.join(a['authors']), year=w.get('publication_year'),
                 citations=w.get('cited_by_count'), oa=(w.get('open_access') or {}).get('is_oa'),
                 type=w.get('type'), _id=w.get('id'), _refs=w.get('referenced_works') or [],
                 _related=w.get('related_works') or [],
                 author_items=explore_authors.from_openalex_authorships(w.get('authorships')))
    elif src == 'crossref':
        component = explore_identity.is_component_item(w)
        if component:
            parent_doi = explore_identity.component_parent(w)
        raw_issns = _raw_issns(w.get('ISSN'))
        for entry in w.get('issn-type') or []:
            if isinstance(entry, dict) and entry.get('value'):
                raw_issns.append(entry['value'])
        journal_issns = _raw_issns(raw_issns)
        a = crossref._normalize_item(w)
        if w.get("publisher"):
            a["journal_publisher"] = w["publisher"]
        relations = explore_identity.crossref_relations(w)
        if relations:
            a['publication_relations'] = relations
            parents = {link['doi'] for link in relations if link['kind'] == 'is-supplement-to'}
            if parents:
                component = True
                if parent_doi:
                    parents.add(parent_doi)
                parent_doi = parents.pop() if len(parents) == 1 else ''
        date = (w.get('issued') or w.get('published') or {}).get('date-parts') or [[]]
        a.update(year=(date[0] or [0])[0], citations=w.get('is-referenced-by-count'),
                 type='article' if w.get('type') == 'journal-article' else w.get('type'),
                 author_items=explore_authors.from_crossref_authors(w.get('author')))
    else:
        types = w.get('publicationTypes') or []
        external = w.get('externalIds') or {}
        journal_issns = _raw_issns(external.get('ISSN') or w.get('ISSN') or [])
        a = dict(doi=external.get('DOI'), title=w.get('title'), year=w.get('year'),
                 authors=', '.join(x.get('name') or '' for x in w.get('authors') or []),
                 journal=w.get('venue') or '', citations=w.get('citationCount'), url=w.get('url'),
                 abstract=w.get('abstract'), oa=w.get('isOpenAccess'),
                 type='review' if 'Review' in types else 'article' if 'JournalArticle' in types else '',
                 author_items=explore_authors.from_s2_authors(w.get('authors')))
    a.update(doi=(a.get('doi') or '').lower(), title=(a.get('title') or '').strip(),
             year=int(a.get('year') or 0), abstract=a.get('abstract') or '', type=a.get('type') or '',
             citations=int(a.get('citations') or 0), oa=bool(a.get('oa')), sources=[src],
             journal_issns=journal_issns,
             shared_refs=0, cites_seed=False, in_seed_refs=False, reason='', score=0)
    if component:
        a['_is_component'] = True
        if parent_doi:
            a['_parent_doi'] = parent_doi
    if a['doi']:
        a['url'] = 'https://doi.org/' + a['doi']
    elif not re.match(r'^https?://', a.get('url') or '', re.I):
        a['url'] = ''
    if a['abstract']:
        a.update(abstract_source={'openalex': 'OpenAlex', 'crossref': 'Crossref',
                                  's2': 'Semantic Scholar'}.get(src, src),
                 abstract_url=a['url'])
    return a


def _extra_paper(src, item):
    raw = dict(item) if isinstance(item, dict) else {}
    authors = raw.get('authors')
    if isinstance(authors, (list, tuple)):
        authors = ', '.join(str(x.get('name') if isinstance(x, dict) else x or '') for x in authors)
    doi = str(raw.get('doi') or '').lower().strip()
    journal_issns = _raw_issns(
        raw.get('journal_issns') or raw.get('issns') or raw.get('issn') or raw.get('ISSN') or [])
    try:
        year = int(raw.get('year') or raw.get('publication_year') or 0)
    except (TypeError, ValueError):
        year = 0
    try:
        citations = int(raw.get('citations', raw.get('citationCount',
                        raw.get('cited_by_count'))) or 0)
    except (TypeError, ValueError):
        citations = 0
    abstract = str(raw.get('abstract') or '')
    url = raw.get('url') or ''
    if doi:
        url = 'https://doi.org/' + doi
    elif not re.match(r'^https?://', str(url), re.I):
        url = ''
    sources = raw.get('sources')
    if isinstance(sources, list):
        sources = list(dict.fromkeys([*[str(x) for x in sources if x], src]))
    else:
        sources = [src]
    a = dict(raw)
    a.update(doi=doi, title=str(raw.get('title') or '').strip(), year=year,
             authors=authors if isinstance(authors, str) else str(authors or ''),
             journal=str(raw.get('journal') or raw.get('venue') or ''),
             citations=citations, oa=bool(raw.get('oa', raw.get('isOpenAccess'))),
             abstract=abstract, type=str(raw.get('type') or ''), url=url,
             journal_issns=journal_issns, sources=sources,
             shared_refs=raw.get('shared_refs', 0), cites_seed=raw.get('cites_seed', False),
             in_seed_refs=raw.get('in_seed_refs', False), reason=raw.get('reason', ''),
             score=raw.get('score', 0))
    if not isinstance(a.get('author_items'), list) or not a['author_items']:
        a['author_items'] = explore_authors.from_names(
            authors if isinstance(authors, str) else str(authors or ''))
    if abstract and not a.get('abstract_source'):
        a.update(abstract_source={'pubmed': 'PubMed', 'europepmc': 'Europe PMC',
                                  'arxiv': 'arXiv', 'scopus': 'Elsevier Scopus API'}.get(src, src),
                 abstract_url=url)
    return a


def _extra_module():
    from core import explore_extra_sources
    return explore_extra_sources


def _get(source, path, params, api_key):
    url = _URL[source] + path
    headers = {'User-Agent': 'Daily-Paper-Digest/1.0'}
    if source == 'openalex':
        key = api_key or os.environ.get('OPENALEX_API_KEY') or openalex._API_KEY
        if key:
            params = dict(params, api_key=key)
    if source == 's2' and os.getenv('S2_API_KEY'):
        headers['x-api-key'] = os.environ['S2_API_KEY']
    for attempt in range(2):
        with openalex._openalex_lock if source == 'openalex' else nullcontext():
            if source == 'openalex' and openalex.is_cooling_down():
                raise ValueError('HTTP 429')
            if not get_domain_limiter().acquire(url, timeout=8):
                raise ValueError('本地请求限流')
            try:
                with requests.get(url, params=params, headers=headers, timeout=(5, 16)) as r:
                    if r.status_code == 429:
                        wait = openalex._retry_after(r.headers.get('Retry-After')) or 2
                        if source == 'openalex':
                            openalex._set_cooldown(wait)
                        if not attempt and wait <= 4:
                            time.sleep(wait)
                            continue
                    if not r.ok:
                        raise ValueError('HTTP %d' % r.status_code)
                    return r.json()
            except requests.RequestException:
                raise ValueError('连接失败或响应无效') from None


def _recency_score_delta(year, current_year):
    """Post-curve score adjustment (0..10 scale) for prefer_recent=True on topical papers.
    Applied outside exp-saturation so recent 2022-2026 top-relevant papers genuinely surface
    ahead of 1980s-2000s classics without ever promoting irrelevant papers."""
    if not year or not current_year or year > current_year:
        return 0.0
    if year >= current_year - 2:
        return 0.90
    if year >= current_year - 4:
        return 0.50
    if year >= current_year - 7:
        return 0.15
    if year < current_year - 10:
        return -0.35
    return 0.0


def _quality_bonus(paper, rank_index, current_year):
    """Modest, bounded quality signal (0..0.13) for already-topical candidates."""
    bonus = 0.0
    if rank_index:
        from utils.explore_ranks import Resolver
        lookup = rank_index if isinstance(rank_index, Resolver) else Resolver(rank_index)
        info = lookup.resolve(paper)
        if isinstance(info, dict):
            cas = info.get('cas_zone')
            jcr = str(info.get('jcr') or '').upper()
            if info.get('cas_top') or cas == 1:
                bonus += 0.07
            elif cas == 2 or jcr == 'Q1':
                bonus += 0.045
            elif cas == 3 or jcr == 'Q2':
                bonus += 0.02
    try:
        cites = max(0, int(paper.get('citations') or 0))
    except (TypeError, ValueError):
        cites = 0
    if cites > 0:
        bonus += min(0.04, 0.014 * math.log1p(cites))
    # Recency is applied only by the selected retrieval/ranking policy.
    return min(0.13, bonus)


def _rank(rows, seed, text, *, title_floor=False, query_list=None, db_path='', quality_boost=False, prefer_recent=False, reference_year=None, sort_preference=None):
    """similar-papers weighting with multi-branch anti-dilution and optional quality/recency signal."""
    branches = [str(q).strip() for q in (query_list or []) if str(q or '').strip()]
    if not branches:
        branches = [str(text or '')]
    seed_doc = seed or dict(title=text, abstract='')
    row_vectors = [Counter(_tokens(p['title'])*4 + _tokens(p['abstract'])) for p in rows]
    branch_raw = [Counter(_tokens(b)*4) for b in branches] if not seed and len(branches) > 1 else [Counter(_tokens(seed_doc['title'])*4 + _tokens(seed_doc['abstract']))]
    all_vectors = branch_raw + row_vectors
    df = Counter(t for v in all_vectors for t in v)
    n_docs = len(all_vectors)

    def unit(v):
        z = {k: math.log1p(n)*(1+math.log((n_docs+1)/(df[k]+1))) for k, n in v.items()}
        length = math.hypot(*z.values()) or 1
        return {k: x/length for k, x in z.items()}

    targets = [unit(v) for v in branch_raw]
    branch_term_sets = [set(_tokens(b)) for b in branches if _tokens(b)] or [set(_tokens(text))]
    all_terms = set().union(*branch_term_sets)
    pairs = [set(_tokens(s)) for s in re.findall(r'\b\w+/\w+\b', unicodedata.normalize('NFKC', text))]
    refs = set(seed.get('_refs', []))

    rank_index = {}
    current_year = reference_year or time.gmtime().tm_year
    if quality_boost and db_path:
        try:
            from utils.explore_ranks import resolver
            rank_index = resolver(db_path).prime(rows)
        except Exception:
            rank_index = {}

    denom = 1.25 if quality_boost else 1.12
    for a, vector in zip(rows, row_vectors):
        title_toks = _tokens(a['title'])
        title_set = set(title_toks)
        hits = all_terms.intersection(title_set)
        hit_ratio = max(len(bt & title_set) / max(1, len(bt)) for bt in branch_term_sets)
        uvec = unit(vector)
        cos = max((sum(tgt.get(k, 0)*x for k, x in uvec.items()) for tgt in targets), default=0.0)
        # A longer abstract must not dilute an otherwise identical title match
        # before the agent chooses its limited set of candidates to inspect.
        if title_floor and a.get('abstract'):
            title_vector = unit(Counter(title_toks * 4))
            tcos = max((sum(tgt.get(k, 0)*x for k, x in title_vector.items()) for tgt in targets), default=0.0)
            cos = max(cos, tcos)
        links = set(a.get('_refs', []))
        shared = len(links & refs)
        graph = shared / math.sqrt(max(1, len(links)*len(refs)))
        a.update(shared_refs=shared, cites_seed=seed.get('_id') in links, in_seed_refs=a.get('_id') in refs)
        q_bonus = _quality_bonus(a, rank_index, current_year) if (quality_boost and (cos > 0.05 or hits)) else 0.0
        raw_score = (.45*cos + .4*hit_ratio + .12*graph +
                     .03*(a['cites_seed'] or a['in_seed_refs']) + .12*any(len(p)==2 and p <= hits for p in pairs) +
                     q_bonus)
        base_score = 10*(1-math.exp(-3*raw_score))/(1-math.exp(-3*denom))
        a['topic_retrieval_score'] = round(base_score, 3)
        if sort_preference == 'classic' and (cos > 0.05 or hits) and base_score >= 3.5:
            base_score += min(.4, math.log1p(max(0, int(a.get('citations') or 0))) / 20)
        if prefer_recent and (cos > 0.05 or hits) and base_score >= 3.5:
            try:
                yr = int(a.get('year') or 0)
            except (TypeError, ValueError):
                yr = 0
            base_score = min(9.99, max(0.0, base_score + _recency_score_delta(yr, current_year) * (1.25 if sort_preference == "latest" else 1)))
        a['score'] = round(base_score, 3)
        reasons = []
        if hits:
            reasons.append('标题匹配 ' + ', '.join(sorted(hits)[:8]))
        if a['cites_seed']:
            reasons.append('引用种子论文')
        if a['in_seed_refs']:
            reasons.append('种子论文的参考文献')
        if shared:
            reasons.append(f'共同参考文献 {shared} 篇')
        a['reason'] = '；'.join(reasons) or '数据库候选，需核实主题相关性'
    rows.sort(key=lambda x: -x['score'])


def search(params: dict, *, cancel=None, progress_cb=None, resume_state=None) -> dict:
    mode = params.get('mode', 'keyword')
    query = str(params.get('query') or '').strip()
    focus = str(params.get('focus') or '').strip()
    keywords = str(params.get('keywords') or query).strip()
    # ---- Author / institution entity mode (Wave 1) ----
    author_ids = [str(x) for x in (params.get('author_ids') or [])
                  if isinstance(x, str) and re.fullmatch(r'A\d+', str(x))]
    author_names = [str(x).strip() for x in (params.get('author_names') or [])
                    if isinstance(x, str) and str(x).strip()]
    author_match = 'all' if params.get('author_match') == 'all' else 'any'
    author_role = params.get('author_role') or ''
    institution_ids = [str(x) for x in (params.get('institution_ids') or [])
                       if isinstance(x, str) and re.fullmatch(r'I\d+', str(x))]
    scopus_author_id = re.sub(r'\D', '', str(params.get('scopus_author_id') or ''))
    internal_seeds = params.get('internal_seeds')
    if mode == 'author' and not author_names:
        author_names = [query] if query else []
    author_query_text = author_names[0] if author_names else ''
    if mode == 'author':
        keywords = focus
    sources = params.get('sources', ['openalex', 'crossref'])
    kind = params.get('type') or ''
    start, end = (int(params.get(k) or 0) for k in ('year_from', 'year_to'))
    deep = params.get('deep') is True
    prefer_recent = params.get('prefer_recent') is True
    current_year = int(params.get("reference_year") or time.gmtime().tm_year)
    recent_start = current_year - 4
    if params.get("sort_preference") == "latest" and (not end or end >= current_year - 1):
        recent_start = current_year - 1
    use_recent_pass = bool(
        prefer_recent
        and (not start or start < recent_start)
        and (not end or end >= recent_start)
    )
    raw_limit = params.get('limit', 50)
    if raw_limit is None or raw_limit == '':
        limit = 0
    else:
        limit = max(0, int(raw_limit))
    unlimited = limit == 0
    default_pause = 500 if (unlimited or resume_state is not None) else 0
    raw_pause = params.get('pause_every', default_pause)
    pause_every = max(0, int(default_pause if raw_pause in (None, '') else raw_pause))
    default_secs = 120 if (unlimited or resume_state is not None) else 0
    raw_secs = params.get('pause_seconds', default_secs)
    pause_seconds = max(0, int(default_secs if raw_secs in (None, '') else raw_secs))
    if not isinstance(sources, list) or not sources or any(not isinstance(x, str) or x not in _ALL_SOURCES for x in sources):
        raise ValueError('请选择有效数据库')
    has_entity = bool(author_ids or institution_ids or author_query_text or scopus_author_id or internal_seeds)
    if (mode not in ('keyword', 'similar', 'research', 'author') or kind not in ('', 'article', 'review')
            or (not query and not has_entity) or max(map(len, (query, focus, keywords))) > 3000
            or any(y and not 1000 <= y <= 9999 for y in (start, end)) or start and end and start > end):
        raise ValueError('请检查模式、检索词和年份范围')
    if mode == 'similar' and not any(s in explore_scope.LEGACY_SOURCES for s in sources):
        raise ValueError('请至少选择 OpenAlex、Crossref 或 Semantic Scholar 中的一项来识别种子论文')
    warnings, queries, pool, seed, components = [], [], [], {}, []
    successful = 0
    excluded = set()
    scope = params.get('journal_scope')
    resolved = explore_scope.resolve_scope(scope, params.get('db_path')) if scope else None
    issns = list(resolved['issns']) if resolved else []
    can_oa_push = bool(resolved and len(issns) <= explore_scope.MAX_PUSH_ISSNS
                       and len('|'.join(issns)) <= 1200)
    can_cr_push = bool(resolved and len(issns) <= explore_scope.MAX_PUSH_ISSNS
                       and len(','.join('issn:' + x for x in issns)) <= 1200)
    if resolved:
        warnings.extend(resolved['warnings'])
        if len(issns) > explore_scope.MAX_PUSH_ISSNS and {'pubmed','europepmc'}.intersection(sources):
            warnings.append('期刊范围较大，PubMed 和 Europe PMC 仅对取回的候选做本地筛选，非全库筛选')
        if 'openalex' in sources and not can_oa_push:
            warnings.append('期刊范围较大，OpenAlex 仅对取回的候选做本地筛选（非全库筛选）')
        if 'crossref' in sources and not can_cr_push:
            warnings.append('期刊范围较大，Crossref 仅对取回的候选做本地筛选（非全库筛选）')
        if 's2' in sources:
            warnings.append('Semantic Scholar 仅对取回的候选做本地筛选（非全库筛选）')
        if 'arxiv' in sources:
            warnings.append('arXiv 不支持期刊范围匹配，已跳过')
    requests_left = int(params['max_requests']) if params.get('max_requests') else None
    prescreen = bool(params.get('_prescreen'))
    if prescreen and params.get('agent') is True:
        requests_left = min(requests_left or _MAX_DEEP_REQUESTS, _MAX_DEEP_REQUESTS)
    paths = []
    requests_used = 0
    budget_warned = False
    started_at = time.monotonic()

    def is_cancelled():
        return cancel is not None and cancel.is_set()

    def take_budget():
        nonlocal requests_left, budget_warned, requests_used
        if requests_left is None:
            requests_used += 1
            return True
        if requests_left <= 0:
            if not budget_warned:
                warnings.append('检索达到单次请求上限，已保留已获取结果')
                budget_warned = True
            return False
        requests_left -= 1
        requests_used += 1
        return True

    def log_query(src, label, path, args):
        shown = {}
        for k, v in args.items():
            if k in ('select', 'fields', 'cursor', 'api_key', 'apiKey', 'token'):
                continue
            if k == 'filter' and isinstance(v, str) and 'issn:' in v:
                v = re.sub(r'issn:[^,]+', 'issn:<期刊范围>', v)
            shown[k] = v
        queries.append(f'{src} · {label} · {path} ' + ' '.join(f'{k}={v}' for k, v in shown.items()))

    def fetch_raw(src, label, path='', single=False, **args):
        nonlocal successful
        if not take_budget():
            return [], {}
        log_query(src, label, path, args)
        try:
            raw = _get(src, path, args, params.get('openalex_api_key') if src == 'openalex' else None)
            meta = {}
            if src == 'crossref':
                msg = raw['message']
                if isinstance(msg, dict) and msg.get('next-cursor'):
                    meta['next_cursor'] = msg['next-cursor']
                data = msg
            else:
                if src == 'openalex' and isinstance(raw, dict):
                    nc = (raw.get('meta') or {}).get('next_cursor')
                    if nc:
                        meta['next_cursor'] = nc
                data = raw
            items = [data] if single else data[dict(openalex='results', crossref='items', s2='data')[src]]
            out = []
            if prescreen:
                meta['raw_count'] = len(items)
                meta['source_total'] = (data.get('total-results') if src == 'crossref'
                                        else (data.get('meta') or {}).get('count') if src == 'openalex'
                                        else data.get('total')) if not single else None
            for position, item in enumerate(items, 1):
                a = _paper(src, item)
                if prescreen:
                    a['_source_pos'] = position
                    field = {'openalex': 'cited_by_count', 'crossref': 'is-referenced-by-count',
                             's2': 'citationCount'}[src]
                    if item.get(field) is not None:
                        a['citation_source'] = src
                if a.get('_is_component') or a.get('_parent_doi'):
                    components.append(a)
                    continue
                if item.get('is_retracted'):
                    if a['doi']:
                        excluded.add(a['doi'])
                elif a['title']:
                    out.append(a)
            if label not in ('种子', '题名确认'):
                successful += 1
            return out, meta
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
            error = str(exc) if isinstance(exc, ValueError) and str(exc).startswith(('HTTP ', '本地请求', '连接失败')) else '响应格式错误'
            warnings.append(f'{src} {label}：{error}')
            return [], {}

    def fetch(src, label, path='', single=False, **args):
        out, _ = fetch_raw(src, label, path, single=single, **args)
        return out

    def extra_fetch(src, text, offset, page_size, cursor_state=None, start_override=None):
        nonlocal successful
        if resolved and src == 'arxiv':
            return [], False
        if src == 'scopus' and not params.get('elsevier_api_key'):
            msg = 'Scopus 检索需要配置 Elsevier API Key，已跳过'
            if msg not in warnings:
                warnings.append(msg)
            return [], False
        if not take_budget():
            return [], False
        eff_size = min(25, page_size) if src == 'scopus' else page_size
        eff_start = start_override if start_override is not None else start
        label = '近5年优先' if start_override is not None else '主题检索'
        queries.append(f'{src} · {label} · offset={offset} limit={eff_size}')
        try:
            extra_kw = {}
            if src in ('europepmc', 'scopus') and cursor_state is not None:
                extra_kw['state'] = cursor_state
            if src == 'scopus':
                extra_kw['api_key'] = params.get('elsevier_api_key') or ''
                extra_kw['inst_token'] = params.get('elsevier_inst_token') or ''
            if author_query_text:
                extra_kw['author_query'] = author_query_text
            if scopus_author_id:
                extra_kw['author_id'] = scopus_author_id
            items, has_more = _extra_module().search_page(
                src, text, start=eff_start, end=end, kind=kind,
                offset=offset, limit=eff_size,
                issns=issns if len(issns) <= explore_scope.MAX_PUSH_ISSNS else [],
                **extra_kw)
            out = []
            for position, item in enumerate(items or [], 1):
                a = _extra_paper(src, item)
                if prescreen:
                    a['_source_pos'] = position
                    if isinstance(item, dict) and any(item.get(k) is not None for k in
                                                     ('citations', 'citationCount', 'cited_by_count')):
                        a['citation_source'] = src
                if a['title']:
                    out.append(a)
            successful += 1
            return out, bool(has_more)
        except Exception as exc:
            error = str(exc) if isinstance(exc, ValueError) and str(exc).startswith(('HTTP ', '本地请求', '连接失败', 'Elsevier', '未配置')) else '响应格式错误'
            warnings.append(f'{src} 主题检索：{error}')
            return [], False

    n = _PAGE_SIZE if unlimited else min(100, max(50, limit))
    page_size = _PAGE_SIZE
    oa_filters, cr_filters = [], []
    for year, side, md in [(start, 'from', '-01-01'), (end, 'until', '-12-31')]:
        if year:
            oa_side = 'to' if side == 'until' else side
            oa_filters.append(f'{oa_side}_publication_date:{year}{md}')
            cr_filters.append(f'{side}-pub-date:{year}{md}')
    if kind:
        oa_filters.append('type:'+kind)
    if author_ids:
        if author_match == 'all' and len(author_ids) > 1:
            oa_filters.extend(f'author.id:{aid}' for aid in author_ids)
        else:
            oa_filters.append('author.id:' + '|'.join(author_ids))
    if institution_ids:
        oa_filters.append('authorships.institutions.id:' + '|'.join(institution_ids))
    if resolved and can_oa_push:
        oa_filters.append('primary_location.source.issn:' + '|'.join(issns))
    if resolved and can_cr_push:
        cr_filters.extend('issn:' + x for x in issns)

    def oa(label, filt='', start_override=None, **kw):
        base = (
            [f for f in oa_filters if not f.startswith('from_publication_date:')]
            + [f'from_publication_date:{start_override}-01-01']
            if start_override is not None
            else oa_filters
        )
        filters = ','.join(x for x in base + [filt] if x)
        if filters:
            kw['filter'] = filters
        return fetch('openalex', label, select=_OA, per_page=100, **kw)

    def oa_raw(label, filt='', start_override=None, **kw):
        base = (
            [f for f in oa_filters if not f.startswith('from_publication_date:')]
            + [f'from_publication_date:{start_override}-01-01']
            if start_override is not None
            else oa_filters
        )
        filters = ','.join(x for x in base + [filt] if x)
        if filters:
            kw['filter'] = filters
        return fetch_raw('openalex', label, select=_OA, per_page=100, **kw)

    def cr_filter_str(start_override=None):
        base = (
            [f for f in cr_filters if not f.startswith('from-pub-date:')]
            + [f'from-pub-date:{start_override}-01-01']
            if start_override is not None
            else cr_filters
        )
        return ','.join(base)

    entity_mode = bool(author_ids or institution_ids)

    def oa_text_kw(text):
        """OpenAlex search kwargs honoring entity filters and empty topic text."""
        kw = {}
        if text:
            kw['search'] = text
        elif entity_mode:
            kw['sort'] = 'publication_year:desc' if prefer_recent else 'cited_by_count:desc'
        return kw

    def lookup(src, text, resolve=False, start_override=None):
        label = '题名确认' if resolve else ('近5年优先' if start_override is not None else '主题检索')
        if src == 'openalex':
            if resolve:
                return fetch(src, label, search=text, select=_OA+',related_works', per_page=5)
            return oa(label, start_override=start_override, **oa_text_kw(text))
        if src == 'crossref':
            cr_f = cr_filter_str(start_override)
            extra = {'filter': cr_f} if cr_f and not resolve else {}
            q = {}
            if text:
                q['query.title'] = text
            if mode == 'author' and author_query_text:
                q['query.author'] = author_query_text
            return fetch(src, label, rows=5 if resolve else n, **q, **extra)
        eff_start = start_override if start_override is not None else start
        extra = {'year': f'{eff_start or ""}-{end or ""}'} if (eff_start or end) and not resolve else {}
        s2_query = (author_query_text + ' ' + text).strip() if mode == 'author' else text
        return fetch(src, label, '/search', query=s2_query, fields=_S2, limit=5 if resolve else n, **extra)

    def expand(directions=('cites', 'refs', 'related')):
        if not seed.get('_id'):
            warnings.append('无 OpenAlex 种子记录，仅进行文本检索')
            return
        if 'cites' in directions:
            pool.extend(oa('引用种子的论文', 'cites:'+seed['_id'].split('/')[-1]))
        for key, label, direction in [('_refs', '参考文献', 'refs'), ('_related', '关联论文', 'related')]:
            if direction not in directions:
                continue
            ids = [x.split('/')[-1] for x in seed[key][:100]]
            if not ids:
                if internal_only:
                    warnings.append(f'种子论文没有{label}记录')
                continue
            for i in range(0, len(ids), 40):
                pool.extend(oa(label, 'openalex:'+'|'.join(ids[i:i+40])))

    def _paper_passes(a):
        if not a.get('title') or a.get('doi') in excluded or explore_identity.excluded(a):
            return False
        if resolved and not explore_scope.matches_paper(a, resolved):
            return False
        if start and (a.get('year') or 0) < start:
            return False
        if end and not (0 < (a.get('year') or 0) <= end):
            return False
        if kind and a.get('type') != kind:
            return False
        if not _author_passes(a):
            return False
        return True

    def _author_passes(a):
        if author_role in ('first', 'last_or_corr') and (author_ids or author_names):
            if not explore_authors.paper_matches_author(
                    a, query=';'.join(author_names), author_id=','.join(author_ids),
                    role=author_role, mode=author_match):
                return False
        if mode == 'author' and not author_ids and author_names:
            if not explore_authors.paper_matches_author(
                    a, query=';'.join(author_names), role=author_role or 'any', mode=author_match):
                return False
        return True

    def _paper_key(a):
        from core.explore_prescreen import candidate_key
        return candidate_key(a) if a.get("title") else a.get("doi") or ""

    pagination_out = {}
    has_more_out = False
    paused_reason = ''

    def collect_paginated(active_sources, texts):
        nonlocal has_more_out, paused_reason
        use_oa_cursor = bool(params.get('openalex_api_key'))
        saved_cursors = (resume_state or {}).get('cursors') or {}
        existing_keys = set((resume_state or {}).get('existing_keys') or ())
        existing_count = int((resume_state or {}).get('existing_count') or len(existing_keys))
        seen_keys = set(existing_keys)
        for a in pool:
            if _paper_passes(a):
                seen_keys.add(_paper_key(a))
        batch_new = 0
        raw_fetched = 0
        streams = []
        # Promote scopus (returns full abstracts directly) and interleave by query index
        # so multi-query batches never starve later sources before hitting pause_every.
        ordered_sources = (
            (['scopus'] + [s for s in active_sources if s != 'scopus'])
            if 'scopus' in active_sources
            else list(active_sources)
        )
        def _make_stream_state(sid, src):
            prev = saved_cursors.get(sid)
            if isinstance(prev, dict):
                st = dict(prev)
                st['cursor_state'] = dict(prev.get('cursor_state') or {})
                st['seen_fp'] = set()
                return st
            return dict(
                page=1,
                offset=0,
                cursor='*' if (src == 'openalex' and use_oa_cursor) or src == 'crossref' else '',
                use_cursor=(src == 'openalex' and use_oa_cursor) or src == 'crossref',
                cursor_state={},
                done=False,
                seen_fp=set(),
            )

        if use_recent_pass:
            # Recent-window streams (last 5 years) run ahead of all-years streams in every batch
            # so cutting-edge papers stay prioritized across both Batch 1 and continue-loading.
            for t_idx, text in enumerate(texts):
                for src in ordered_sources:
                    if src == 'openalex' and mode == 'similar' and not focus and 'crossref' in sources and pool and resume_state is None:
                        continue
                    if resolved and src == 'arxiv':
                        continue
                    sid = f'{src}:{t_idx}:recent'
                    streams.append((sid, src, text, _make_stream_state(sid, src), recent_start, False))

        for t_idx, text in enumerate(texts):
            for src in ordered_sources:
                if src == 'openalex' and mode == 'similar' and not focus and 'crossref' in sources and pool and resume_state is None:
                    continue
                if resolved and src == 'arxiv':
                    continue
                sid = f'{src}:{t_idx}'
                streams.append((sid, src, text, _make_stream_state(sid, src), None, False))

        # Soft raw-page guard when pause_every > 0 and filters are very selective,
        # so the user gets a checkpoint instead of waiting silently forever.
        max_raw_pages = max(20, (pause_every // 25) + 12) if pause_every > 0 else 0
        pages_this_batch = 0
        sources_ran_in_batch = set()
        target_new = 0
        if resume_state is not None:
            target_new = pause_every or 500
        elif limit > 0:
            target_new = max(1, limit - max(0, len(seen_keys) - existing_count))
            if pause_every > 0:
                target_new = min(target_new, pause_every)
        elif pause_every > 0:
            target_new = pause_every

        def _all_sources_sampled():
            return all(st['done'] or s in sources_ran_in_batch for _, s, _, st, _, _ in streams)

        while any(not st['done'] for _, _, _, st, _, _ in streams):
            progressed = False
            for sid, src, text, st, start_ov, one_shot in streams:
                if st['done']:
                    continue
                # Scopus COMPLETE returns max 25 items/page vs 100 for OpenAlex/Crossref;
                # pull up to 3 sub-pages (75 items; 2 for one-shot recent) per turn for balanced share.
                max_sc = 2 if one_shot else 3
                subpages = (
                    (max(1, min(max_sc, math.ceil(target_new / 25))) if target_new > 0 else max_sc)
                    if src == 'scopus'
                    else 1
                )
                req_label = '近5年优先' if start_ov is not None else '主题检索'
                for _ in range(subpages):
                    if st['done']:
                        break
                    if is_cancelled():
                        paused_reason = 'stopped'
                        break
                    if pause_seconds > 0 and pages_this_batch > 0 and (time.monotonic() - started_at) >= pause_seconds:
                        paused_reason = 'checkpoint_time'
                        break
                    if target_new > 0 and batch_new >= target_new and _all_sources_sampled():
                        paused_reason = 'checkpoint_count' if (unlimited or resume_state is not None or (pause_every > 0 and target_new == pause_every and (limit == 0 or existing_count + batch_new < limit))) else 'limit_reached'
                        break
                    if max_raw_pages > 0 and pages_this_batch >= max_raw_pages and _all_sources_sampled():
                        paused_reason = 'checkpoint_count'
                        break

                    before_warn = len(warnings)
                    items = []
                    meta = {}
                    source_has_more = False
                    if src in _EXTRA:
                        step = min(25, page_size) if src == 'scopus' else page_size
                        items, source_has_more = extra_fetch(src, text, st['offset'], step, st['cursor_state'], start_override=start_ov)
                        if len(warnings) > before_warn or (not items and not source_has_more):
                            st['done'] = True
                        else:
                            st['offset'] += step
                            if not source_has_more:
                                st['done'] = True
                    elif src == 'openalex':
                        if st.get('use_cursor'):
                            items, meta = oa_raw(req_label, start_override=start_ov, cursor=st['cursor'], **oa_text_kw(text))
                            if len(warnings) > before_warn or not items:
                                st['done'] = True
                            else:
                                nc = meta.get('next_cursor') or ''
                                if nc and nc != st['cursor'] and len(items) >= page_size:
                                    st['cursor'] = nc
                                else:
                                    st['done'] = True
                        else:
                            items, meta = oa_raw(req_label, start_override=start_ov, page=st['page'], **oa_text_kw(text))
                            if len(warnings) > before_warn or not items:
                                st['done'] = True
                            else:
                                st['page'] += 1
                                if len(items) < page_size:
                                    st['done'] = True
                                elif st['page'] > 100:
                                    st['done'] = True
                                    warnings.append('OpenAlex 无 API Key 时页码翻页上限为 10000 篇；配置免费 OpenAlex Key 后可启用游标继续全量翻页')
                    elif src == 'crossref':
                        cr_f = cr_filter_str(start_ov)
                        extra = {'filter': cr_f} if cr_f else {}
                        q = {}
                        if text:
                            q['query.title'] = text
                        if mode == 'author' and author_query_text:
                            q['query.author'] = author_query_text
                        if st.get('use_cursor'):
                            items, meta = fetch_raw(src, req_label, rows=page_size, cursor=st['cursor'], **q, **extra)
                            if len(warnings) > before_warn or not items:
                                st['done'] = True
                            else:
                                nc = meta.get('next_cursor') or ''
                                if nc and nc != st['cursor'] and len(items) >= page_size:
                                    st['cursor'] = nc
                                elif not nc and len(items) >= page_size:
                                    # Mock/legacy response without next-cursor: fall back to offset
                                    st['use_cursor'] = False
                                    st['offset'] += page_size
                                else:
                                    st['done'] = True
                        else:
                            items, _ = fetch_raw(src, req_label, rows=page_size, offset=st['offset'], **q, **extra)
                            if len(warnings) > before_warn or not items:
                                st['done'] = True
                            else:
                                st['offset'] += page_size
                                if len(items) < page_size or st['offset'] >= 10000:
                                    st['done'] = True
                    else:
                        eff_s = start_ov if start_ov is not None else start
                        extra = {'year': f'{eff_s or ""}-{end or ""}'} if (eff_s or end) else {}
                        s2_query = (author_query_text + ' ' + text).strip() if mode == 'author' else text
                        items, _ = fetch_raw(src, req_label, '/search', query=s2_query, fields=_S2, limit=page_size, offset=st['offset'], **extra)
                        if len(warnings) > before_warn or not items:
                            st['done'] = True
                        else:
                            st['offset'] += page_size
                            if len(items) < page_size or st['offset'] >= 1000:
                                st['done'] = True

                    pages_this_batch += 1
                    sources_ran_in_batch.add(src)
                    progressed = True
                    if items:
                        fp = tuple(a.get('doi') or a.get('_id') or _norm(a['title']) for a in items)
                        if fp in st['seen_fp']:
                            st['done'] = True
                        else:
                            st['seen_fp'].add(fp)
                            raw_fetched += len(items)
                            pool.extend(items)
                            for a in items:
                                if _paper_passes(a):
                                    k = _paper_key(a)
                                    if k and k not in seen_keys:
                                        seen_keys.add(k)
                                        batch_new += 1
                    if progress_cb is not None:
                        try:
                            progress_cb(raw_fetched, len(seen_keys), src, any(not s[3]['done'] for s in streams))
                        except Exception:
                            pass
                    if target_new > 0 and batch_new >= target_new and _all_sources_sampled():
                        paused_reason = 'checkpoint_count' if (unlimited or resume_state is not None or (pause_every > 0 and target_new == pause_every and (limit == 0 or existing_count + batch_new < limit))) else 'limit_reached'
                        break
                    if pause_seconds > 0 and (time.monotonic() - started_at) >= pause_seconds:
                        paused_reason = 'checkpoint_time'
                        break
                    if is_cancelled():
                        paused_reason = 'stopped'
                        break
                if one_shot and not paused_reason:
                    st['done'] = True
                if paused_reason:
                    break
            if paused_reason or not progressed:
                break

        has_more_out = any(not st['done'] for _, _, _, st, _, _ in streams)
        if not has_more_out:
            paused_reason = ''
        for sid, _, _, st, _, _ in streams:
            pagination_out[sid] = dict(
                page=st.get('page', 1),
                offset=st.get('offset', 0),
                cursor=st.get('cursor', ''),
                use_cursor=bool(st.get('use_cursor')),
                cursor_state=dict(st.get('cursor_state') or {}),
                done=bool(st.get('done')),
            )

    from core.paper_identity import citation_doi, source_id
    internal_seed = params.get('internal_seed')
    internal_only = False
    if internal_seed is not None:
        if not isinstance(internal_seed, dict) or set(internal_seed) - {'doi', 'direction'}:
            raise ValueError('无效的种子参数')
        direction = internal_seed.get('direction')
        doi = citation_doi(internal_seed.get('doi'))
        if not doi and prescreen:
            doi = source_id(internal_seed.get('doi'))
        if direction not in ('cites', 'references'):
            raise ValueError('无效的种子参数')
        if not doi and prescreen:
            doi = next((value for item in params.get('_other_seeds', [])
                        if (value := citation_doi(item) or source_id(item))), '')
            if doi:
                warnings.append('主种子标识不支持，改用已核验的备选论文')
        if not doi:
            raise ValueError('无效的种子参数')
        params = dict(params, internal_seed=dict(doi=doi, direction=direction))
        if 'openalex' not in sources:
            raise ValueError('引用扩展需要选择 OpenAlex 来源')
        internal_only = True
        if not prescreen:
            matches = fetch('openalex', '种子', '/doi:' + quote(doi, safe='/'), True,
                            select=_OA + ',related_works')
            match = next((a for a in matches if a['doi'] == doi), None)
            if not match:
                raise ValueError('无法确认种子论文。' + ' '.join(warnings))
            seed = match
            keywords = seed['title'] or keywords
            expand(('cites',) if direction == 'cites' else ('refs',))

    if internal_seeds is not None and not internal_only:
        if not isinstance(internal_seeds, dict) or set(internal_seeds) - {'dois', 'direction', 'min_shared'}:
            raise ValueError('无效的多种子参数')
        direction = internal_seeds.get('direction')
        dois_raw = internal_seeds.get('dois') or []
        if isinstance(dois_raw, (str, dict)):
            dois_raw = [dois_raw]
        dois = []
        for d in (dois_raw or []):
            d = citation_doi(d)
            if d:
                if d not in dois:
                    dois.append(d)
        if not 1 <= len(dois) <= 10:
            raise ValueError('请提供 1 至 10 篇种子论文的 DOI')
        if direction not in ('common_references', 'common_cites', 'references', 'cites'):
            raise ValueError('无效的扩展方向')
        if 'openalex' not in sources:
            raise ValueError('引用扩展需要选择 OpenAlex 来源')
        min_shared = internal_seeds.get('min_shared')
        if min_shared in (None, ''):
            min_shared = 0
        try:
            min_shared = max(0, int(min_shared))
        except (TypeError, ValueError):
            min_shared = 0
        internal_only = True
        resolved_seeds = []
        for d in dois:
            matches = fetch('openalex', '种子', '/doi:' + quote(d, safe='/'), True,
                            select=_OA + ',related_works')
            m = next((a for a in matches if a['doi'] == d), None)
            if not m:
                warnings.append(f'未找到种子论文 {d}，已跳过')
                continue
            resolved_seeds.append(m)
        if not resolved_seeds:
            raise ValueError('无法确认任何种子论文。' + ' '.join(warnings))
        default_min = min(2, len(resolved_seeds))
        n_seeds = len(resolved_seeds)
        if direction in ('common_references', 'references'):
            ref_count = {}
            for m in resolved_seeds:
                for wid in (m.get('_refs') or []):
                    ref_count[wid] = ref_count.get(wid, 0) + 1
            if direction == 'common_references':
                threshold = min_shared if min_shared > 0 else default_min
                candidates = {wid: c for wid, c in ref_count.items() if c >= threshold}
                if not candidates and threshold > 1:
                    candidates = {wid: c for wid, c in ref_count.items() if c >= 1}
                    warnings.append('未找到共同参考文献，已回退展示合并参考文献')
            else:
                candidates = ref_count
            top = sorted(candidates.items(), key=lambda x: -x[1])[:160]
            ids = [wid.split('/')[-1] for wid, _ in top]
            count_by_id = {wid.split('/')[-1]: c for wid, c in top}
            for i in range(0, len(ids), 40):
                batch = ids[i:i + 40]
                for a in oa('共同参考文献', 'openalex:' + '|'.join(batch)):
                    wid = (a.get('_id') or '').split('/')[-1]
                    count = count_by_id.get(wid, 0)
                    a['shared_refs'] = count
                    a['in_seed_refs'] = True
                    a['reason'] = f'被 {count}/{n_seeds} 篇种子论文共同引用'
                    pool.append(a)
        else:
            cite_count = {}
            for m in resolved_seeds:
                wid = (m.get('_id') or '').split('/')[-1]
                if not wid:
                    continue
                for a in oa('引用种子的论文', 'cites:' + wid):
                    key = a.get('doi') or a.get('_id') or _norm(a.get('title') or '')
                    entry = cite_count.setdefault(key, dict(paper=a, count=0, wids=set()))
                    entry['count'] += 1
                    entry['wids'].add(wid)
            if direction == 'common_cites':
                threshold = min_shared if min_shared > 0 else default_min
                kept = {k: v for k, v in cite_count.items() if v['count'] >= threshold}
                if not kept and threshold > 1:
                    kept = {k: v for k, v in cite_count.items() if v['count'] >= 1}
                    warnings.append('未找到共同引用文献，已回退展示合并引用文献')
            else:
                kept = cite_count
            for v in kept.values():
                a = v['paper']
                a['shared_refs'] = v['count']
                a['cites_seed'] = True
                a['reason'] = f'引用了 {v["count"]}/{n_seeds} 篇种子论文'
                pool.append(a)

    if mode == 'similar' and not internal_only and resume_state is None:
        found = _dois(query)
        if len(found) > 1:
            raise ValueError('请提供单篇论文的 DOI')
        doi = next(iter(found), '')
        for src in _URL:
            if src not in sources:
                continue
            if doi:
                prefix = dict(openalex='/doi:', crossref='/', s2='/DOI:')[src]
                args = dict(openalex={'select': _OA+',related_works'}, crossref={}, s2={'fields': _S2})[src]
                matches = [a for a in fetch(src, '种子', prefix+quote(doi, safe='/'), True, **args) if a['doi'] == doi]
            else:
                matches = [a for a in lookup(src, query, True) if _norm(a['title']) == _norm(query)]
            if len(matches) == 1:
                seed = matches[0]
                break
            if len(matches) > 1:
                raise ValueError('题名对应多篇论文，请输入 DOI')
        if not seed:
            raise ValueError('无法确认种子，请核对 DOI 或完整题名。' + ' '.join(warnings))
        keywords = focus or seed['title']
        expand()
    if prescreen:
        from core import explore_recall
        paths, pagination_out = explore_recall.collect(
            dict(params, keywords=keywords), [s for s in sources if not (resolved and s == 'arxiv')],
            recent_start if use_recent_pass else None, resume=resume_state, fetch=fetch_raw,
            extra=extra_fetch, oa=oa_raw, cr_filter=cr_filter_str, oa_fields=_OA, s2_fields=_S2,
            warnings=warnings, pool=pool, cancelled=is_cancelled, progress=progress_cb,
            remaining=lambda: requests_left if requests_left is not None else float('inf'),
            passes=_paper_passes)
        has_more_out = any(p['has_more'] for p in paths)
        if params.get('agent') is not True:
            reasons = {p.get('stop_reason', '') for p in paths if p.get('has_more')}
            if any('时间检查点' in r for r in reasons):
                paused_reason = 'checkpoint_time'
            elif any('候选检查点' in r for r in reasons):
                paused_reason = 'checkpoint_count'
            elif any('用户停止' in r for r in reasons):
                paused_reason = 'stopped'
            elif any('请求上限' in r for r in reasons):
                paused_reason = 'limit_reached'
            elif has_more_out:
                paused_reason = 'checkpoint_count'
            else:
                paused_reason = ''
    elif not internal_only:
        texts = [keywords, *params.get('extra_queries', [])]
        use_paginated = deep or unlimited or limit > page_size or resume_state is not None
        if use_paginated:
            active_sources = [s for s in sources if not (resolved and s == 'arxiv')]
            collect_paginated(active_sources, texts)
        else:
            for src in list(_URL) + list(_EXTRA):
                if src not in sources:
                    continue
                if src == 'openalex' and mode == 'similar' and not focus and 'crossref' in sources and pool:
                    continue
                if src in _EXTRA:
                    if resolved and src == 'arxiv':
                        continue
                    items = []
                    if use_recent_pass:
                        if src == 'scopus':
                            sc_state = {}
                            for p_idx in range(min(2, max(1, math.ceil(n / 25)))):
                                more, has_more = extra_fetch(src, keywords, p_idx * 25, 25, sc_state, start_override=recent_start)
                                items.extend(more)
                                if not has_more or not more:
                                    break
                        else:
                            more, _ = extra_fetch(src, keywords, 0, n, start_override=recent_start)
                            items.extend(more)
                    for qtext in [keywords, *params.get('extra_queries', [])]:
                        if src == 'scopus':
                            sc_pages = max(1, min(3, math.ceil(n / 25)))
                            sc_state = {}
                            for p_idx in range(sc_pages):
                                more, has_more = extra_fetch(src, qtext, p_idx * 25, 25, sc_state)
                                items.extend(more)
                                if not has_more or not more:
                                    break
                        else:
                            more, _ = extra_fetch(src, qtext, 0, n)
                            items.extend(more)
                else:
                    items = []
                    if use_recent_pass:
                        items.extend(lookup(src, keywords, start_override=recent_start))
                    items.extend(lookup(src, keywords))
                    for alternative in params.get('extra_queries', []):
                        items.extend(lookup(src, alternative))
                if src == 'crossref' and mode == 'similar' and 'openalex' in sources:
                    ids = [a['doi'] for a in items if a['doi'] and not re.search(r'[,|]', a['doi'])]
                    for i in range(0, len(ids), 40):
                        pool.extend(oa('题名补全', 'doi:'+'|'.join(ids[i:i+40])))
                pool.extend(items)
    if not successful and not internal_only and resume_state is None and not is_cancelled():
        raise ValueError('检索失败。' + ' '.join(warnings))
    if components:
        by_doi = {a['doi']: a for a in pool if a.get('doi')}
        tried, skipped = set(), 0
        for comp in list(components):
            parent = comp.get('_parent_doi') or ''
            if not parent:
                skipped += 1
                continue
            if parent in by_doi:
                continue
            if parent in tried:
                skipped += 1
                continue
            if len(tried) >= _MAX_COMPONENT_LOOKUPS:
                skipped += 1
                if '附件父论文回查达到上限，已跳过部分附件' not in warnings:
                    warnings.append('附件父论文回查达到上限，已跳过部分附件')
                continue
            tried.add(parent)
            found = fetch(
                'crossref', '附件正文', '/' + quote(parent, safe='/'), True
            )
            parent_paper = next(
                (
                    a
                    for a in found
                    if a.get('doi') == parent
                    and not a.get('_is_component')
                    and not a.get('_parent_doi')
                ),
                None,
            )
            if parent_paper:
                if parent not in by_doi:
                    pool.append(parent_paper)
                    by_doi[parent] = parent_paper
            else:
                skipped += 1
        # Only the detailed prescreen snapshot carries reverse attachment links.
        # Standalone keyword results must stay free of attachment identifiers.
        for comp in (components if prescreen else ()):
            parent = by_doi.get(comp.get('_parent_doi'))
            child = citation_doi(comp.get('doi'))
            if parent and child and child != parent['doi']:
                links = parent.setdefault('publication_relations', [])
                if len(links) < 20 and not any(link['doi'] == child for link in links):
                    links.append(dict(doi=child, kind='has-component', label='附属条目', source='Crossref'))
        if skipped and '部分附件无法回查正文，已跳过' not in warnings:
            warnings.append('部分附件无法回查正文，已跳过')
    if resolved:
        pool = [a for a in pool if explore_scope.matches_paper(a, resolved)]
    if mode == 'research' and not internal_only and resume_state is None and 'openalex' in sources and not is_cancelled():
        # Expand the strongest topical result, keeping it in the results as well.
        candidates = [a for a in pool if a.get('_id')]
        if candidates:
            _rank(candidates, {}, keywords)
            seed = candidates[0].copy()
            expand()
            if resolved:
                pool = [a for a in pool if explore_scope.matches_paper(a, resolved)]
    from core.paper_identity import combine
    valid = []
    for a in pool:
        title, doi = _norm(a['title']), a['doi']
        if (not title or doi in excluded or explore_identity.excluded(a)
                or (mode == 'similar' and
                    (title == _norm(seed['title']) or doi and doi == seed['doi']))):
            continue
        valid.append(a)
    rows = list(combine(valid))
    rows = [a for a in rows if (not start or (a['year'] or 0) >= start) and (not end or 0 < (a['year'] or 0) <= end)
            and (not kind or a['type'] == kind)]
    if kind == 'review' and 'crossref' in sources:
        warnings.append('Crossref 期刊元数据未细分综述，仅保留其他来源明确标注的综述')
    all_q = [keywords, *params.get('extra_queries', [])]
    _rank(
        rows,
        seed,
        ' '.join(all_q),
        title_floor=not seed and (params.get('agent') is True or 'extra_queries' in params),
        query_list=all_q,
        db_path=str(params.get('db_path') or ''),
        quality_boost=bool(params.get('agent') is True or 'extra_queries' in params
                           or params.get('_ordinary_quality')),
        prefer_recent=prefer_recent and not prescreen,
        reference_year=current_year,
        sort_preference=None if prescreen else params.get("sort_preference"),
    )
    for a in rows+[seed]:
        for k in ('_id', '_refs', '_related', '_parent_doi', '_is_component'):
            a.pop(k, None)
    out_papers = rows if ((prescreen and params.get('agent') is not True)
                          or 'extra_queries' in params or unlimited or resume_state is not None) else rows[:limit]
    result = dict(seed=seed, papers=out_papers,
                  total=len(rows), queries=queries, warnings=warnings,
                  pagination=pagination_out, has_more=has_more_out, paused_reason=paused_reason)
    if prescreen:
        result['paths'] = paths
        result['requests_used'] = requests_used
    if params.get('agent') is True:
        result['pool'] = rows
    return result
