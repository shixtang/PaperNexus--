"""Read-only collection statistics. Manual saves are outside the daily pipeline."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import date, timedelta

from utils.explore_ranks import annotate_articles


_AUTO = """COALESCE(discovered_via, '') NOT IN ('manual', 'explore', 'explorer')
           AND COALESCE(score_model, '') <> 'manual'
           AND COALESCE(score_basis, '') <> 'manual'"""
_DAY = "date(created_at, 'localtime')"
# Only complete, real calendar dates are usable as publication dates.
_PUB_DAY = (
    "CASE WHEN typeof(pub_date) = 'text' "
    "AND trim(pub_date) GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' "
    "AND date(trim(pub_date), '+0 days') = trim(pub_date) THEN trim(pub_date) ELSE NULL END"
)
_TOPIC = "COALESCE(NULLIF(trim(topic), ''), '未分类')"
_SCORED = "(COALESCE(score_status, '') = 'ok' AND relevance IS NOT NULL)"
_SCOPES = {
    "all": "NOT ignored",
    "saved": "in_library=1 AND NOT ignored",
    "ignored": "ignored",
    "relevant": f"{_SCORED} AND relevance >= :threshold",
    "high": f"{_SCORED} AND relevance >= 8",
    "starred": "starred = 1",
    "pending": f"NOT {_SCORED}",
    "unread": "COALESCE(trim(read_status), '') <> 'read'",
}


class DashboardQueryError(ValueError):
    """Safe, user-facing query validation errors."""


def _labels(journal):
    labels = []
    if journal.get("cas_zone"):
        labels.append(f"中科院 {journal['cas_zone']}区")
    if journal.get("cas_top"):
        labels.append("TOP")
    if journal.get("jcr"):
        labels.append(f"JCR {journal['jcr']}")
    if not (journal.get("cas_zone") or journal.get("cas_top") or journal.get("jcr")):
        labels.append("分区未匹配")
    if journal.get("scu_grade"):
        labels.append(f"川大 {journal['scu_grade']}")
    return labels


_RANKS = {"top", "1", "2", "3", "4", "Q1", "Q2", "Q3", "Q4", "none"}
_SCUS = {"A", "A-", "B", "C", "D", "E", "none"}
_ABSTRACTS = {"available", "missing", "translated", "pending"}
_LIBRARIES = {"in", "out", "zotero"}
_SORTS = {"", "score", "newest", "impact", "impact_factor"}


def _normalize_rank(value, scu):
    text = (value or "").strip()
    if not text:
        return "", scu
    if text.startswith("川大"):
        grade = text[2:].strip()
        if grade in ("", "未匹配"):
            grade = "none"
        if grade not in _SCUS:
            raise DashboardQueryError("川大分级筛选无效")
        if scu and scu != grade:
            raise DashboardQueryError("川大分级筛选无效")
        return "", grade
    aliases = {"TOP": "top", "中科院 TOP": "top", "分区未匹配": "none"}
    text = aliases.get(text, text)
    for zone in (1, 2, 3, 4):
        if text in (str(zone), f"中科院 {zone}区"):
            text = str(zone)
            break
    if text.startswith("JCR "):
        text = text[4:].strip()
    if text not in _RANKS:
        raise DashboardQueryError("期刊分区筛选无效")
    return text, scu


def _normalize_scu(value):
    text = (value or "").strip()
    if not text:
        return ""
    if text.startswith("川大"):
        text = text[2:].strip()
    if text in ("", "未匹配", "分区未匹配"):
        return "none"
    if text not in _SCUS:
        raise DashboardQueryError("川大分级筛选无效")
    return text


def _rank_matches(rank, journal):
    if rank == "top":
        return bool(journal.get("cas_top"))
    if rank in ("1", "2", "3", "4"):
        return journal.get("cas_zone") == int(rank)
    if rank in ("Q1", "Q2", "Q3", "Q4"):
        return journal.get("jcr") == rank
    if rank == "none":
        return not (journal.get("cas_zone") or journal.get("cas_top") or journal.get("jcr"))
    return False


def _scu_matches(scu, journal):
    if scu == "none":
        return not journal.get("scu_grade")
    return journal.get("scu_grade") == scu


def _distribution(counter):
    return [{"name": k, "count": n} for k, n in counter.most_common()]


_MEANINGLESS = {
    "", "default", "unknown", "none", "null", "n/a", "na", "未识别", "other", "其他",
    "-", "—", "publisher", "publisher unknown",
}
_OPEN_INDEXES = {
    "openalex", "openalex api", "crossref", "pubmed", "pmc", "europe pmc", "doaj",
    "semantic scholar", "scopus", "web of science", "wos", "google scholar",
    "dimensions", "researchgate",
}
_PREPRINTS = {
    "arxiv", "chemrxiv", "biorxiv", "medrxiv", "ssrn", "research square", "preprint",
    "预印本",
}


def _clean_publisher(value):
    text = str(value or "").strip()
    key = text.casefold()
    if key in _MEANINGLESS or key in _OPEN_INDEXES:
        return ""
    if key in _PREPRINTS or key.startswith(("arxiv", "chemrxiv", "biorxiv", "medrxiv")):
        return "预印本"
    return text


def _publisher_resolver(conn, config):
    from core.fetcher import _get_publisher_from_doi, detect_publisher_from_url

    journals = {}
    for row in conn.execute("SELECT name, publisher FROM journals"):
        name = str(row["name"] or "").strip().casefold()
        cleaned = _clean_publisher(row["publisher"])
        if name and cleaned:
            journals[name] = cleaned
    for journal in (config or {}).get("journals", []) or []:
        if not isinstance(journal, dict):
            continue
        name = str(journal.get("name") or "").strip().casefold()
        cleaned = _clean_publisher(journal.get("publisher"))
        if name and cleaned:
            journals.setdefault(name, cleaned)

    def resolve(journal, doi, url):
        for candidate in (
            _clean_publisher(_get_publisher_from_doi(str(doi or "").strip())),
            _clean_publisher(detect_publisher_from_url(str(url or "").strip())),
            journals.get(str(journal or "").strip().casefold(), ""),
        ):
            if candidate:
                return candidate
        return "未识别"

    return resolve


def _start_end(period, day, today, monday, trend_end):
    if period == "week":
        return monday, today
    if period in ("month", "recent"):
        return trend_end - timedelta(days=29), trend_end
    if period == "today":
        return today, today
    if period == "last7":
        return today - timedelta(days=6), today
    if period == "all":
        return None, None
    if period == "day":
        try:
            chosen = date.fromisoformat(day)
            if chosen.isoformat() == day:
                return chosen, chosen
        except ValueError:
            pass
        raise DashboardQueryError("请选择有效的入库日期")
    raise DashboardQueryError("时间范围无效")


def pool_sql(conn, pid):
    """Project one topic's score over shared bibliographic records."""
    from core import track_profiles as tp
    args = {"pid": pid}
    if pid:
        where, filters = tp.candidate_filter(conn, pid)
        args.update(filters)
        join = tp.score_join(pid)
        scores = """ps.score relevance, ps.reason relevance_reason,
            CASE WHEN ps.score IS NOT NULL THEN 'ok' WHEN ps.error IS NOT NULL THEN 'failed' ELSE '' END score_status"""
    else:
        where = _AUTO + " AND a.library_removed_at IS NULL"
        join = ""
        scores = "a.relevance,a.relevance_reason,a.score_status"
    return f"""(SELECT a.id,a.title,a.title_zh,a.journal,a.url,a.authors,a.doi,a.pub_date,
        a.created_at,a.topic,a.starred,a.read_status,a.evidence_level,a.discovered_via,
        a.abstract,a.in_library,a.library_removed_at,a.zotero_key,a.processing_status,
        length(COALESCE(a.analysis,''))>0 has_analysis,
        cd.state IS NOT NULL ignored, COALESCE(cd.state='archived',0) archived, {scores}
        FROM articles a {join} LEFT JOIN candidate_decisions cd
        ON cd.article_id=a.id AND cd.profile_id=:pid WHERE {where})""", args


def tracking_id(value):
    if not str(value).isascii() or not str(value).isdigit() or len(str(value)) > 18:
        raise DashboardQueryError("追踪主题无效")
    return int(value)


def tracking_dashboard(ctx, query, *, today=None):
    """Period-wide KPIs and facets; only the paginated paper list uses other filters."""
    def param(key, default=""):
        return query.get(key, [default])[0].strip()

    period, scope = param("period", "week"), param("scope", "all")
    if scope not in _SCOPES:
        raise DashboardQueryError("筛选范围无效")
    show_read = param("show_read", "").strip().lower() in ("1", "true", "yes", "on")
    basis = param("basis", "collected") or "collected"
    if basis not in ("collected", "published"):
        raise DashboardQueryError("日期依据无效")
    sort = param("sort", "")
    if sort not in _SORTS:
        raise DashboardQueryError("排序方式无效")
    if sort == "impact_factor":
        sort = "impact"
    publisher_filter = param("publisher", "")
    journal_filter = param("journal", "")
    search_text = param("q", "")
    abstract_filter = param("abstract", "")
    if abstract_filter and abstract_filter not in _ABSTRACTS:
        raise DashboardQueryError("摘要状态筛选无效")
    library_filter = param("library", "")
    if library_filter and library_filter not in _LIBRARIES:
        raise DashboardQueryError("入库与 Zotero 筛选无效")
    raw_min_score = param("min_score", "")
    if raw_min_score:
        try:
            min_score = int(raw_min_score)
        except ValueError as exc:
            raise DashboardQueryError("最低主题分无效") from exc
        if min_score not in (5, 7, 8, 9):
            raise DashboardQueryError("最低主题分无效")
    else:
        min_score = None
    rank_filter, rank_scu = _normalize_rank(param("rank", ""), "")
    scu_filter = _normalize_scu(param("scu", ""))
    if rank_scu:
        if scu_filter and scu_filter != rank_scu:
            raise DashboardQueryError("川大分级筛选无效")
        scu_filter = rank_scu
    try:
        limit = max(1, min(int(param("limit", "20")), 100))
        offset = max(0, min(int(param("offset", "0")), 2**63 - 1))
    except ValueError as exc:
        raise DashboardQueryError("分页参数应为整数") from exc

    today = today or date.today()
    monday = today - timedelta(days=today.weekday())
    threshold = float(ctx.config.get("relevance_threshold", 4))
    params = dict(threshold=threshold, topic=param("topic"),
                  limit=limit, offset=offset)
    with closing(ctx.connect_db()) as conn:
        # The total, facets and page should describe one snapshot even during a run.
        conn.execute("BEGIN")
        pid = tracking_id(param("profile_id", "0"))
        try:
            pool, extra = pool_sql(conn, pid)
        except ValueError as exc:
            raise DashboardQueryError("未找到该追踪主题") from exc
        params.update(extra)
        if pid:
            threshold = params["threshold"] = conn.execute(
                "SELECT threshold FROM track_profiles WHERE id=?", (pid,)).fetchone()[0]
        publisher_of = _publisher_resolver(conn, ctx.config)
        conn.create_function("dashboard_publisher", 3, publisher_of)
        date_expr = _PUB_DAY if basis == "published" else _DAY
        params["today"] = today.isoformat()
        if basis == "published":
            available = conn.execute(f"SELECT count(*) FROM {pool}", params).fetchone()[0]
            latest = conn.execute(
                f"SELECT max({date_expr}) FROM {pool} "
                f"WHERE {date_expr} IS NOT NULL AND {date_expr} <= :today", params
            ).fetchone()[0]
        else:
            available, latest = conn.execute(
                f"SELECT count(*), max({date_expr}) FROM {pool}", params
            ).fetchone()
        trend_end = (date.fromisoformat(latest)
                     if period in ("recent", "all") and latest else today)
        start, end = _start_end(period, param("date"), today, monday, trend_end)
        if period == "day":
            trend_end = end
        try:
            trend_start = trend_end - timedelta(days=29)
        except OverflowError as exc:
            raise DashboardQueryError("请选择有效的入库日期") from exc
        daily = dict(conn.execute(
            f"SELECT {date_expr}, count(*) FROM {pool} WHERE {date_expr} IS NOT NULL "
            f"AND {date_expr} BETWEEN :t0 AND :t1 GROUP BY 1",
            dict(params, t0=trend_start.isoformat(), t1=trend_end.isoformat()),
        ))
        trend = []
        for i in range(30):
            day = (trend_start + timedelta(days=i)).isoformat()
            trend.append({"date": day, "count": daily.get(day, 0)})

        where = "1=1"
        if start:
            where += f" AND {date_expr} BETWEEN :start AND :end"
            if basis == "published":
                where += f" AND {date_expr} <= :today"
            params.update(start=start.isoformat(), end=end.isoformat())
        pub_counts = Counter()
        pub_rows = conn.execute(
            f"""SELECT dashboard_publisher(journal, doi, url) AS publisher,
                SUM(CASE WHEN ignored THEN 1 ELSE 0 END) AS ignored_count,
                SUM(CASE WHEN NOT ignored THEN 1 ELSE 0 END) AS visible_count
                FROM {pool} WHERE {where} GROUP BY 1""", params
        )
        for row in pub_rows:
            count = row["ignored_count" if scope == "ignored" else "visible_count"] or 0
            if count:
                pub_counts[row["publisher"]] += count
        publishers = _distribution(pub_counts)
        if publisher_filter:
            where += " AND dashboard_publisher(journal, doi, url) = :publisher"
            params["publisher"] = publisher_filter
        # Resolve ranks once per distinct journal rather than once per article.
        scopes = {k: v if k in ("ignored", "all", "saved") else f"NOT ignored AND ({v})"
                  for k, v in _SCOPES.items()}
        if not show_read:
            # Recommendation defaults hide read articles; explicit "show read"
            # or the original non-recommendation scopes keep their old behavior.
            scopes["relevant"] = (
                f"{scopes['relevant']} AND COALESCE(trim(read_status), '') <> 'read'")
        groups = conn.execute(
            f"""SELECT journal, {_TOPIC} AS direction, SUM(NOT ignored) AS total, SUM(ignored) AS ignored,
                SUM({_SCOPES["saved"]}) AS saved,
                SUM({scopes['relevant']}) AS relevant, SUM({scopes['high']}) AS high,
                SUM(COALESCE(starred, 0) = 1 AND NOT ignored) AS starred, SUM({scopes['pending']}) AS pending
                FROM {pool} WHERE {where} GROUP BY journal, direction""", params
        ).fetchall()
        journals = {r["journal"]: {"journal": r["journal"]} for r in groups}
        annotate_articles(list(journals.values()), ctx.db_path, conn)
        ranks = {name: _labels(j) for name, j in journals.items()}
        conn.create_function(
            "dashboard_journal", 1,
            lambda name: journals.get(name, {}).get("journal") or name or "",
        )
        counts = dict.fromkeys(["total", "relevant", "high", "starred", "pending", "saved", "ignored"], 0)
        topics, rank_counts, journal_counts = Counter(), Counter(), Counter()
        for row in groups:
            for field in counts:
                counts[field] += row[field]
            visible = row["ignored" if scope == "ignored" else "total"]
            if not visible:
                continue
            journal_counts[journals[row["journal"]]["journal"] or row["journal"] or ""] += visible
            topics[row["direction"]] += visible
            labels = ranks[row["journal"]]
            for label in labels:
                rank_counts[label] += visible

        if journal_filter:
            where += " AND dashboard_journal(journal) = :journal"
            params["journal"] = journal_filter
        if params["topic"]:
            where += f" AND {_TOPIC} = :topic"
        if rank_filter:
            conn.create_function(
                "matches_rank", 1,
                lambda name: _rank_matches(rank_filter, journals.get(name, {})),
            )
            where += " AND matches_rank(journal)"
        if scu_filter:
            conn.create_function(
                "matches_scu", 1,
                lambda name: _scu_matches(scu_filter, journals.get(name, {})),
            )
            where += " AND matches_scu(journal)"
        if min_score is not None:
            where += f" AND {_SCORED} AND relevance >= :min_score"
            params["min_score"] = min_score
        if library_filter == "in":
            where += " AND in_library=1 AND library_removed_at IS NULL"
        elif library_filter == "out":
            where += " AND NOT (in_library=1 AND library_removed_at IS NULL)"
        elif library_filter == "zotero":
            where += " AND COALESCE(trim(zotero_key), '') <> ''"
        if search_text or abstract_filter:
            from core import candidate_read
            rows = conn.execute(
                f"SELECT id, title, title_zh, authors, doi, abstract FROM {pool} WHERE {where}",
                params,
            ).fetchall()
            candidates = [dict(row) for row in rows]
            candidate_read.attach_abstracts(conn, candidates)
            matches, states = {}, {}
            needle = search_text.casefold()
            for item in candidates:
                abstract = str(item.get("abstract") or "")
                has_abstract = bool(abstract.strip())
                translated = bool(str(item.get("abstract_zh") or "").strip())
                states[item["id"]] = (
                    "missing" if not has_abstract else "translated" if translated else "pending"
                )
                if search_text:
                    haystack = "\n".join(str(item.get(field) or "") for field in (
                        "title", "title_zh", "authors", "doi", "abstract",
                    )).casefold()
                    matches[item["id"]] = needle in haystack
            if search_text:
                conn.create_function("dashboard_matches_q", 1,
                                     lambda aid: matches.get(aid, False))
                where += " AND dashboard_matches_q(id)"
            if abstract_filter:
                def abstract_ok(aid):
                    state = states.get(aid, "missing")
                    if abstract_filter == "available":
                        return state != "missing"
                    if abstract_filter == "missing":
                        return state == "missing"
                    return state == abstract_filter
                conn.create_function("dashboard_matches_abstract", 1, abstract_ok)
                where += " AND dashboard_matches_abstract(id)"

        total = conn.execute(
            f"SELECT count(*) FROM {pool} WHERE {where} AND ({scopes[scope]})", params
        ).fetchone()[0]
        items = []
        if sort == "impact":
            conn.create_function(
                "dashboard_impact", 1,
                lambda name: journals.get(name, {}).get("impact_factor"),
            )
            order = ("dashboard_impact(journal) IS NULL, dashboard_impact(journal) DESC, "
                     f"{_SCORED} DESC, relevance DESC, created_at DESC, id DESC")
        elif sort == "newest":
            order = (f"{_PUB_DAY} IS NULL, {_PUB_DAY} DESC, "
                     f"{_SCORED} DESC, relevance DESC, created_at DESC, id DESC")
        else:
            order = f"{_SCORED} DESC, relevance DESC, created_at DESC, id DESC"
        if total > offset:
            # Keep private notes, cached full text and model responses out of this endpoint.
            page = conn.execute(
                f"""SELECT id, title, title_zh, journal, url, authors, doi, pub_date,
                    created_at, {date_expr} AS date, {_DAY} AS collected_date,
                    dashboard_publisher(journal, doi, url) AS publisher,
                    {_TOPIC} AS topic, starred, score_status,
                    CASE WHEN {_SCORED} THEN relevance END AS relevance,
                    relevance_reason, read_status, evidence_level, discovered_via,
                    has_analysis, abstract, in_library, ignored, archived, library_removed_at,
                    processing_status, COALESCE(zotero_key, '') <> '' AS zotero
                    FROM {pool} WHERE {where} AND ({scopes[scope]})
                    ORDER BY {order}
                    LIMIT :limit OFFSET :offset""", params
            )
            for row in page:
                item = {**dict(row), **journals[row["journal"]]}
                if not (item["url"] or "").lower().startswith(("https://", "http://")):
                    item["url"] = ""
                if item["relevance"] is None:
                    item["hold_reason"] = "评分失败" if item["score_status"] == "failed" else "未评分"
                items.append(item)
    return dict(today=today.isoformat(), week_start=monday.isoformat(), period=period,
                basis=basis, show_read=show_read, latest_date=latest, available_total=available,
                trend_end=trend_end.isoformat(), threshold=threshold, counts=counts,
                trend=trend, topics=_distribution(topics), ranks=_distribution(rank_counts),
                publishers=publishers, journals=_distribution(journal_counts),
                items=items, total=total, offset=offset, limit=limit)
