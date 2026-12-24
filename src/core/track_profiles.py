"""Independent tracking lenses over shared discovery records. No external delivery."""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from threading import Lock

from core.analyzer import LLMAnalyzer, LLMQuotaExhaustedError
from processing import (_publication, _tz, admission_decision, build_queue,
                        validate_budget, validate_score_result)

_SOURCES = {"rss", "arxiv", "openalex_query", "citation_watch", "author_watch", "crossref_journal", "europepmc"}
_PUBLICATION_DAYS = (0, 3, 7, 14, 30)
_scoring = Lock()


def reserve_scoring():
    """Coordinate manual and scheduled scoring in the web process."""
    if not _scoring.acquire(blocking=False):
        raise ValueError("已有主题正在评分，请稍后重试")
    return _scoring


def init_schema(conn):
    # Individual statements avoid executescript's implicit pre-commit.
    for sql in (
        """CREATE TABLE IF NOT EXISTS candidate_archive_rules (
            profile_id INTEGER PRIMARY KEY, last_run TEXT)""",
        """CREATE TABLE IF NOT EXISTS track_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            topics TEXT NOT NULL, threshold REAL NOT NULL, sources TEXT NOT NULL,
            journals TEXT NOT NULL, enabled INTEGER NOT NULL, revision INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS track_profile_scores (
            profile_id INTEGER NOT NULL, revision INTEGER NOT NULL, article_id INTEGER NOT NULL,
            score REAL, reason TEXT, basis TEXT, model TEXT, prompt_version TEXT,
            error TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(profile_id, revision, article_id),
            FOREIGN KEY(article_id) REFERENCES articles(id) ON DELETE CASCADE)""",
        """CREATE TABLE IF NOT EXISTS track_profile_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT, profile_id INTEGER NOT NULL,
            revision INTEGER NOT NULL, period TEXT NOT NULL, day TEXT NOT NULL,
            snapshot TEXT NOT NULL, UNIQUE(profile_id, revision, period, day))""",
        """CREATE TABLE IF NOT EXISTS track_profile_windows (
            profile_id INTEGER PRIMARY KEY, days INTEGER NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS candidate_decisions (
            profile_id INTEGER NOT NULL, article_id INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
            state TEXT NOT NULL,
            PRIMARY KEY(profile_id,article_id))""",
    ):
        conn.execute(sql)


def _id(value):
    if not re.fullmatch(r"[1-9]\d{0,17}", str(value)):
        raise ValueError("请选择有效的追踪主题")
    return int(value)


def _strings(values, limit, length):
    if not isinstance(values, list) or len(values) > limit:
        raise ValueError(f"请提供列表，最多 {limit} 项")
    result = []
    for value in values:
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= length:
            raise ValueError(f"每项需要 1 到 {length} 个字符")
        if value.strip() not in result:
            result.append(value.strip())
    return result


def _load(conn, profile_id):
    row = conn.execute("SELECT * FROM track_profiles WHERE id=?", (_id(profile_id),)).fetchone()
    if row is None:
        raise ValueError("追踪主题不存在")
    p = dict(row)
    for key in ("topics", "sources", "journals"):
        p[key] = json.loads(p[key])
    p["enabled"] = bool(p["enabled"])
    window = conn.execute("SELECT days FROM track_profile_windows WHERE profile_id=?",
                          (p["id"],)).fetchone()
    p["publication_days"] = int(window[0]) if window else 0
    return p


def _run_date(config):
    raw = (config or {}).get("_run_date")
    if raw is None:
        return datetime.now(_tz(config)).date()
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    return date.fromisoformat(str(raw).strip())


def _in_window(raw_date, days, run_date, tz):
    if not days:
        return True
    pub = _publication(raw_date, tz)
    if not isinstance(pub, date):
        return False
    start = run_date - timedelta(days=days - 1)
    return start <= pub <= run_date


def save_profile(conn, data):
    if not isinstance(data, dict):
        raise ValueError("追踪主题格式无效")
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        old = _load(conn, data["id"]) if data.get("id") not in (None, "", 0) else {}
        draft = {**old, **data}
        name = _strings([draft.get("name")], 1, 100)[0]
        topics = _strings(draft.get("topics"), 100, 600)
        if not topics or sum(map(len, topics)) > 12000:
            raise ValueError("请填写研究方向，总计不超过 12000 字符")
        threshold = draft.get("threshold", 5)
        if type(threshold) not in (int, float) or not 0 <= threshold <= 10:
            raise ValueError("阈值应为 0 到 10 的数值")
        enabled = draft.get("enabled", False)
        if type(enabled) is not bool:
            raise ValueError("自动追踪状态无效")
        sources = _strings(draft.get("sources", []), 10, 40)
        if set(sources) - _SOURCES:
            raise ValueError("不支持的追踪来源")
        journals = _strings(draft.get("journals", []), 100, 200)
        publication_days = draft.get("publication_days", old.get("publication_days", 0))
        if type(publication_days) is not int or publication_days not in _PUBLICATION_DAYS:
            raise ValueError("发表时间范围仅支持 0/3/7/14/30 天")
        revision = old.get("revision", 0) + (old.get("topics") != topics)
        values = (name, json.dumps(topics), threshold, json.dumps(sources),
                  json.dumps(journals), enabled, revision)
        if old:
            profile_id = old["id"]
            conn.execute("""UPDATE track_profiles SET name=?, topics=?, threshold=?, sources=?,
                            journals=?, enabled=?, revision=? WHERE id=?""", values + (profile_id,))
        else:
            profile_id = conn.execute("""INSERT INTO track_profiles
                (name,topics,threshold,sources,journals,enabled,revision)
                VALUES(?,?,?,?,?,?,?)""", values).lastrowid
        conn.execute("""INSERT INTO track_profile_windows(profile_id,days) VALUES(?,?)
            ON CONFLICT(profile_id) DO UPDATE SET days=excluded.days""",
                     (profile_id, publication_days))
    return get_profile(conn, profile_id)


def _alias(alias):
    if not re.fullmatch("[A-Za-z_][A-Za-z0-9_]*", alias):
        raise ValueError("查询别名无效")
    return alias


def candidate_filter(conn, profile_id, alias="a"):
    """Named parameters let the dashboard layer its own date and rank filters."""
    return _filter(_load(conn, profile_id), _alias(alias))


def _filter(p, a):
    clauses = [
        f"COALESCE({a}.discovered_via,'') NOT IN ('manual','explore','explorer')",
        f"COALESCE({a}.score_model,'') <> 'manual'",
        f"COALESCE({a}.score_basis,'') <> 'manual'",
        f"{a}.library_removed_at IS NULL",
    ]
    params = {}
    for field, values in (("journals", p["journals"]), ("sources", p["sources"])):
        if not values:
            continue
        keys = [f"profile_{field}_{i}" for i in range(len(values))]
        params.update(zip(keys, values))
        marks = ",".join(":" + key for key in keys)
        if field == "journals":
            clauses.append(f"trim({a}.journal) COLLATE NOCASE IN ({marks})")
        else:
            # A paper can be discovered by more than one feed or watch.
            # arXiv uses the RSS default on the base row. Prefer recorded journal
            # sources where available, otherwise retain the historic RSS fallback.
            clauses.append(f"""(({a}.discovered_via IN ({marks}) AND
                ({a}.discovered_via != 'rss' OR NOT EXISTS (
                    SELECT 1 FROM article_sources orig JOIN journals j
                      ON orig.source_key='journal:' || j.id
                    WHERE orig.article_id={a}.id))) OR EXISTS (
                SELECT 1 FROM article_sources src LEFT JOIN journals j
                  ON src.source_key='journal:' || j.id
                WHERE src.article_id={a}.id AND (src.source_key IN ({marks}) OR
                   (CASE j.source_type WHEN 'openalex' THEN 'openalex_query'
                    WHEN 'crossref' THEN 'crossref_journal' ELSE j.source_type END) IN ({marks}))))""")
    return " AND ".join(clauses), params


def score_join(profile_id, alias="a"):
    pid = _id(profile_id)
    return f""" LEFT JOIN track_profile_scores ps ON ps.article_id={_alias(alias)}.id
        AND ps.profile_id={pid} AND ps.revision=(SELECT revision FROM track_profiles WHERE id={pid}) """


def _active(p):
    where, params = _filter(p, "a")
    params["profile_id"] = p["id"]
    params["rev"] = p["revision"]
    return f"""FROM articles a LEFT JOIN track_profile_scores ps
        ON ps.article_id=a.id AND ps.profile_id=:profile_id AND ps.revision=:rev
        WHERE {where} AND NOT EXISTS (
          SELECT 1 FROM candidate_decisions cd WHERE cd.profile_id=:profile_id
          AND cd.article_id=a.id AND cd.state IN ('ignored','archived'))""", params


def get_profile(conn, profile_id, config=None):
    p = _load(conn, profile_id)
    sql, params = _active(p)
    counts = conn.execute(f"""SELECT count(*) total, count(ps.score) scored,
        count(CASE WHEN ps.score >= :threshold THEN 1 END) relevant
        {sql}""", dict(params, threshold=p["threshold"])).fetchone()
    counts = dict(counts)
    days = p["publication_days"]
    if days:
        run_date = _run_date(config)
        tz = _tz(config or {})
        rows = conn.execute(f"""SELECT a.pub_date,
            CASE WHEN ps.score IS NULL AND a.processing_status='eligible' THEN 1 ELSE 0 END pending_flag,
            CASE WHEN ps.basis='title' AND a.processing_status='eligible'
                 AND trim(coalesce(a.abstract,'')) <> '' THEN 1 ELSE 0 END abstract_flag
            {sql} AND (ps.score IS NULL OR ps.basis='title')""", params)
        counts["pending"] = 0
        counts["has_new_abstract"] = 0
        for row in rows:
            if _in_window(row["pub_date"], days, run_date, tz):
                counts["pending"] += row["pending_flag"]
                counts["has_new_abstract"] += row["abstract_flag"]
    else:
        extra = conn.execute(f"""SELECT
            count(CASE WHEN ps.score IS NULL AND a.processing_status='eligible' THEN 1 END) pending,
            count(CASE WHEN ps.basis='title' AND a.processing_status='eligible'
                       AND trim(coalesce(a.abstract,'')) <> '' THEN 1 END) has_new_abstract
            {sql}""", params).fetchone()
        counts.update(dict(extra))
    return {**p, **counts}


def list_profiles(conn, config=None):
    return [get_profile(conn, row[0], config) for row in conn.execute("SELECT id FROM track_profiles ORDER BY id")]


def _pending_rows(conn, p, config):
    """Pending candidates for one profile, including abstract rescores.

    Successful scores for the current revision are filtered in SQL so callers
    naturally reuse the (profile_id, revision, article_id) cache.  A topic
    direction change bumps only that profile's revision.
    """
    sql, params = _active(p)
    rows = conn.execute(f"""SELECT a.id, a.title, a.abstract, a.doi, a.pub_date, a.created_at, a.queued_at,
        a.journal, a.discovered_via, a.processing_status, ps.score AS profile_score,
        ps.basis AS profile_basis, ps.error AS profile_error
        {sql} AND a.processing_status='eligible'
        AND (ps.score IS NULL OR (ps.basis='title' AND trim(coalesce(a.abstract,'')) <> ''))""", params)
    days = p["publication_days"]
    today = _run_date(config)
    tz = _tz(config)
    pending = []
    for row in rows:
        if not _in_window(row["pub_date"], days, today, tz):
            continue
        profile_score = row["profile_score"]
        profile_error = row["profile_error"]
        candidate = {k: row[k] for k in row.keys() if k not in (
            "profile_score", "profile_basis", "profile_error")}
        candidate["score"] = profile_score
        candidate["error"] = profile_error
        candidate["profile_basis"] = row["profile_basis"]
        candidate["profile_rescore"] = profile_score is not None
        if profile_score is not None and admission_decision(candidate, today, config)["decision"] != "eligible":
            continue
        candidate["score_status"] = "failed" if profile_error else ""
        candidate["score_error"] = profile_error
        pending.append(candidate)
    return pending


def pending_rows(conn, profile_id, config):
    """Return the profile snapshot and its pending article rows."""
    p = _load(conn, profile_id)
    return p, _pending_rows(conn, p, config)


def _queue(conn, p, config, budget):
    pending = _pending_rows(conn, p, config)
    return build_queue(pending, config, budget=budget, run_date=_run_date(config),
                       research_topics=p["topics"], use_vectors=True)


def _current_profile_state(conn, profile_id):
    row = conn.execute("SELECT revision, enabled FROM track_profiles WHERE id=?",
                       (_id(profile_id),)).fetchone()
    return (row["revision"], bool(row["enabled"])) if row else (None, False)


def persist_profile_score(conn, profile_id, revision, article_id, result):
    """Persist one validated profile score if the direction revision is current."""
    current, enabled = _current_profile_state(conn, profile_id)
    if not enabled or current != revision:
        return False
    normalized = validate_score_result(result)
    key = (_id(profile_id), int(revision), int(article_id))
    with conn:
        conn.execute("""INSERT INTO track_profile_scores
            (profile_id,revision,article_id,score,reason,basis,model,prompt_version)
            VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(profile_id,revision,article_id)
            DO UPDATE SET score=excluded.score, reason=excluded.reason, basis=excluded.basis,
              model=excluded.model,prompt_version=excluded.prompt_version,
              error=NULL,updated_at=CURRENT_TIMESTAMP""", key + (
            normalized["score"], normalized["reason"], normalized["basis"],
            normalized["model"], normalized["prompt_version"]))
    return True


def persist_profile_error(conn, profile_id, revision, article_id, message):
    """Record a failed profile attempt without discarding an earlier success."""
    current, enabled = _current_profile_state(conn, profile_id)
    if not enabled or current != revision:
        return False
    key = (_id(profile_id), int(revision), int(article_id), str(message)[:500])
    with conn:
        conn.execute("""INSERT INTO track_profile_scores(profile_id,revision,article_id,error)
            VALUES(?,?,?,?) ON CONFLICT(profile_id,revision,article_id)
            DO UPDATE SET error=excluded.error, updated_at=CURRENT_TIMESTAMP""", key)
    return True


def score_profile(conn, config, profile_id, limit=None):
    """Use the active model without changing global relevance or holding a DB transaction during HTTP."""
    budget = validate_budget(config)
    if limit is not None:
        if type(limit) is not int or limit < 0:
            raise ValueError("评分上限必须为非负整数")
        budget = min(limit, budget)
    reserve_scoring()
    analyzer = None
    try:
        p = _load(conn, profile_id)
        stats = dict(attempted=0, scored=0, failed=0, errors=[])
        queue = _queue(conn, p, config, budget) if budget else []
        if queue:
            try:
                analyzer = LLMAnalyzer({**config, "research_topics": p["topics"]})
            except Exception:
                raise ValueError("请检查已保存的模型和连接配置") from None
        for row in queue:
            if _load(conn, p["id"]) != p:
                stats["errors"].append("主题已变更，本轮评分停止")
                break
            article = conn.execute("""SELECT title, abstract, doi FROM articles a
                WHERE a.id=? AND a.processing_status='eligible' AND a.library_removed_at IS NULL
                AND NOT EXISTS (SELECT 1 FROM candidate_decisions cd WHERE cd.profile_id=?
                  AND cd.article_id=a.id AND cd.state IN ('ignored','archived'))""",
                                   (row["id"], p["id"])).fetchone()
            if not article:
                continue
            stats["attempted"] += 1
            key = (p["id"], p["revision"], row["id"])
            try:
                result = analyzer.filter_relevance({k: v or "" for k, v in dict(article).items()})
            except Exception as exc:
                stats["failed"] += 1
                message = "模型配额不足或请求频率过高" if isinstance(exc, LLMQuotaExhaustedError) else "模型评分未完成，请检查模型设置后重试"
                if message not in stats["errors"]:
                    stats["errors"].append(message)
                with conn:
                    conn.execute("""INSERT INTO track_profile_scores(profile_id,revision,article_id,error)
                        VALUES(?,?,?,?) ON CONFLICT(profile_id,revision,article_id)
                        DO UPDATE SET error=excluded.error, updated_at=CURRENT_TIMESTAMP""", key + (message,))
                if isinstance(exc, LLMQuotaExhaustedError) or stats["failed"] >= 3:
                    break
                continue
            with conn:
                conn.execute("""INSERT INTO track_profile_scores
                    (profile_id,revision,article_id,score,reason,basis,model,prompt_version)
                    VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(profile_id,revision,article_id)
                    DO UPDATE SET score=excluded.score, reason=excluded.reason, basis=excluded.basis,
                      model=excluded.model,prompt_version=excluded.prompt_version,
                      error=NULL,updated_at=CURRENT_TIMESTAMP""", key + (
                    result["score"], result["reason"], result["basis"], result["model"], result["prompt_version"]))
            stats["scored"] += 1
        stats["pending"] = get_profile(conn, p["id"], config)["pending"]
        return stats
    finally:
        _scoring.release()
        if analyzer is not None:
            analyzer.client.close()


def make_report(conn, profile_id, period="daily", day=None, limit=None):
    """A dated, reproducible list of recommended articles. Re-running updates that edition."""
    if period not in ("daily", "weekly"):
        raise ValueError("请选择日报或周报")
    try:
        end = date.fromisoformat(str(day)) if day is not None else date.today()
        start = end - timedelta(days=6 if period == "weekly" else 0)
    except (ValueError, OverflowError):
        raise ValueError("报告日期无效") from None
    if limit is None:
        limit = 10 if period == "daily" else 30
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("报告篇数应为 1 至 200")
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        p = _load(conn, profile_id)
        sql, params = _active(p)
        items = conn.execute(f"""SELECT a.id,a.title,a.title_zh,a.journal,a.doi,
            ps.score,ps.reason,ps.basis,ps.model,ps.updated_at
            {sql} AND date(a.created_at,'localtime') BETWEEN :start AND :end
            AND ps.score>=:threshold ORDER BY ps.score DESC,a.created_at DESC,a.id DESC LIMIT :limit""",
                             dict(params, start=start.isoformat(), end=end.isoformat(),
                                  threshold=p["threshold"], limit=limit))
        snapshot = dict(profile_id=p["id"], name=p["name"], revision=p["revision"], period=period,
                        threshold=p["threshold"], day=end.isoformat(), start=start.isoformat(),
                        items=[dict(item) for item in items])
        key = (p["id"], p["revision"], period, snapshot["day"])
        conn.execute("""INSERT INTO track_profile_reports(profile_id,revision,period,day,snapshot)
            VALUES(?,?,?,?,?) ON CONFLICT(profile_id,revision,period,day) DO UPDATE SET snapshot=excluded.snapshot""",
                     key + (json.dumps(snapshot, ensure_ascii=False),))
        snapshot["id"] = conn.execute("""SELECT id FROM track_profile_reports
            WHERE profile_id=? AND revision=? AND period=? AND day=?""", key).fetchone()[0]
    return snapshot


def reports(conn, profile_id):
    rows = conn.execute("""SELECT id,snapshot FROM track_profile_reports
        WHERE profile_id=? ORDER BY day DESC,id DESC LIMIT 30""", (_id(profile_id),))
    return [dict(json.loads(row[1]), id=row[0]) for row in rows]
