"""Versioned searches. Only explicitly saved results enter the daily article store."""

import base64
import copy
import json
import logging
import re
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timedelta

from core import author_search, explore_abstracts, explore_ai, explore_read, explore_intent, explore_search, explore_scope, explore_agent, explore_translations, explore_identity
from utils.explore_ranks import annotate, name_key, ranks, scu_ranks
from core.db import _compute_title_hash
from core.library_membership import promote

log = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS explorations(
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, params TEXT NOT NULL,
 created TEXT, updated TEXT, version INTEGER DEFAULT 0, status TEXT, error TEXT DEFAULT '',
 starred INTEGER DEFAULT 0, archived INTEGER DEFAULT 0, interval INTEGER DEFAULT 0,
 due TEXT, keywords TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS explore_versions(
 eid INTEGER REFERENCES explorations(id) ON DELETE CASCADE, version INTEGER,
 created TEXT, count INTEGER, added INTEGER, info TEXT, PRIMARY KEY(eid,version));
CREATE TABLE IF NOT EXISTS explore_hits(
 eid INTEGER, version INTEGER, key TEXT, rank INTEGER, paper TEXT, ai TEXT DEFAULT '{}',
 PRIMARY KEY(eid,version,key),
 FOREIGN KEY(eid,version) REFERENCES explore_versions(eid,version) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS explore_hit_key ON explore_hits(key);
CREATE INDEX IF NOT EXISTS explore_article_doi_nocase ON articles(doi COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS explore_answers(
 eid INTEGER, version INTEGER, created TEXT, question TEXT, answer TEXT, model TEXT, selection TEXT,
 FOREIGN KEY(eid,version) REFERENCES explore_versions(eid,version) ON DELETE CASCADE);
"""


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def stamp(days=0):
    return (datetime.now() + timedelta(days=days)).isoformat(timespec="seconds")


def _validate_adaptive(raw):
    if not isinstance(raw, dict):
        raise ValueError("检索计划格式无效")
    result = explore_intent.validate_adaptive(copy.deepcopy(raw))
    if not isinstance(result, dict):
        raise ValueError("检索计划格式无效")
    return result


def _adaptive_has_criteria(plan):
    criteria = plan.get("criteria") if isinstance(plan, dict) else None
    if not isinstance(criteria, list):
        return False
    return any(
        isinstance(item, dict)
        and (str(item.get("label") or "").strip() or item.get("terms"))
        for item in criteria
    )


def _adaptive_plan(config, query):
    rule = explore_intent.plan(config, query, adaptive=True)
    if not isinstance(rule, dict):
        raise ValueError("检索计划格式无效")
    return _validate_adaptive(rule)


def _resolve_author_ids(params, rule, author_id):
    raw_ids = params.get("author_ids")
    if raw_ids is None and isinstance(rule, dict):
        raw_ids = rule.get("author_ids")
    return author_search.parse_author_ids(raw_ids, author_id)


def params_for(data, *, validate_adaptive=True):
    mode = data.get("mode")
    query = str(data.get("query") or "").strip()
    if mode not in ("keyword", "research", "similar", "sentence") or not query or len(query) > 3000:
        raise ValueError("请输入有效的检索内容（最多 3000 字）")
    adaptive_raw = data.get("adaptive_plan")
    if adaptive_raw is not None and not isinstance(adaptive_raw, dict):
        raise ValueError("检索计划格式无效")
    if adaptive_raw is not None and mode != "sentence":
        raise ValueError("自适应检索计划仅支持一句话找文献模式")
    raw_author_id = str(data.get("author_id") or "").strip().upper()
    if raw_author_id and not re.fullmatch(r"A\d+", raw_author_id):
        raise ValueError("请选择有效的 OpenAlex 作者")
    if raw_author_id and mode != "sentence":
        raise ValueError("作者直达检索仅支持一句话找文献模式")
    raw_author_ids = data.get("author_ids")
    if (
        raw_author_ids is None
        and isinstance(adaptive_raw, dict)
        and adaptive_raw.get("author_ids") is not None
    ):
        raw_author_ids = adaptive_raw.get("author_ids")
    if raw_author_ids is not None:
        if not raw_author_id:
            raise ValueError("缺少已确认的 OpenAlex 作者 ID")
        author_ids = author_search.parse_author_ids(raw_author_ids, raw_author_id)
    else:
        author_ids = [raw_author_id] if raw_author_id else []
    raw_author_role = data.get("author_role")
    if raw_author_role in (None, ""):
        raw_author_role = data.get("role")
    author_role = str(raw_author_role or "any").strip().lower()
    if author_role not in ("any", "first", "corresponding"):
        raise ValueError("作者角色须为 any、first 或 corresponding")
    author_name = " ".join(str(data.get("author_name") or "").split())[:200]
    author_institution = " ".join(
        str(data.get("author_institution") or "").split()
    )[:200]
    sources = data.get("sources", ["openalex", "crossref"])
    if (
        not isinstance(sources, list)
        or not sources
        or any(not isinstance(x, str) for x in sources)
        or not set(sources) <= set(explore_scope.ALL_SOURCES)
    ):
        raise ValueError("请选择数据来源")
    if mode == "similar" and not any(
        x in explore_scope.LEGACY_SOURCES for x in sources
    ):
        raise ValueError(
            "请至少选择 OpenAlex、Crossref 或 Semantic Scholar 中的一项来识别种子论文"
        )
    deep = data.get("deep", False)
    if type(deep) is not bool:
        raise ValueError("deep 参数必须为布尔值")
    agent = data.get("agent", False)
    if type(agent) is not bool:
        raise ValueError("agent 参数必须为布尔值")
    if agent and mode != "sentence":
        raise ValueError("智能体模式仅支持一句话找文献")
    if agent and raw_author_id:
        raise ValueError("作者直达检索无需智能体，请关闭智能体模式")
    prefer_recent = data.get("prefer_recent", False)
    if type(prefer_recent) is not bool:
        raise ValueError("prefer_recent 参数必须为布尔值")
    raw_limit = data.get("limit", 0)
    if raw_limit in (None, ""):
        raw_limit = 0
    if isinstance(raw_limit, bool) or (isinstance(raw_limit, float) and not raw_limit.is_integer()):
        raise ValueError("请检查年份和检索数量")
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        raise ValueError("请检查年份和检索数量") from None
    raw_pause = data.get("pause_every", 500 if limit == 0 else 0)
    if raw_pause in (None, ""):
        raw_pause = 500 if limit == 0 else 0
    if isinstance(raw_pause, bool) or (isinstance(raw_pause, float) and not raw_pause.is_integer()):
        raise ValueError("请检查暂停篇数设置")
    try:
        pause_every = int(raw_pause)
    except (TypeError, ValueError):
        raise ValueError("请检查暂停篇数设置") from None
    raw_secs = data.get("pause_seconds", 120 if pause_every > 0 else 0)
    if raw_secs in (None, ""):
        raw_secs = 120 if pause_every > 0 else 0
    if isinstance(raw_secs, bool) or (isinstance(raw_secs, float) and not raw_secs.is_integer()):
        raise ValueError("请检查暂停时长设置")
    try:
        pause_seconds = int(raw_secs)
    except (TypeError, ValueError):
        raise ValueError("请检查暂停时长设置") from None
    try:
        start, end = (int(data.get(k) or 0) for k in ("year_from", "year_to"))
    except (TypeError, ValueError):
        raise ValueError("请检查年份和检索数量") from None
    if (
        limit < 0
        or pause_every < 0
        or pause_seconds < 0
        or (start and end and start > end)
        or any(y and not 1000 <= y <= 9999 for y in (start, end))
    ):
        raise ValueError("请检查年份和检索数量")
    kind = data.get("type") or ""
    if kind not in ("", "article", "review"):
        raise ValueError("无效文献类型")
    journal_scope = explore_scope.validate_journal_scope(data.get("journal_scope"))
    if journal_scope and set(sources) == {"arxiv"}:
        raise ValueError("arXiv 预印本不适用期刊筛选，请清除期刊范围或选择其他来源")
    plan = _validate_adaptive(adaptive_raw) if adaptive_raw is not None else None
    if raw_author_id and plan is not None:
        if data.get("author_role") in (None, "") and data.get("role") in (None, ""):
            author_role = str(plan.get("role") or "any")
        plan = dict(plan)
        plan["author_id"] = raw_author_id
        if author_name:
            plan["author_name"] = author_name
        elif not plan.get("author_name"):
            plan["author_name"] = ""
        plan["role"] = author_role
        if author_institution:
            plan["institution"] = author_institution
        if len(author_ids) > 1:
            plan["author_ids"] = author_ids
        else:
            plan.pop("author_ids", None)
    if raw_author_id:
        if not author_name and plan:
            author_name = str(plan.get("author_name") or "")
        if not author_name:
            author_name = raw_author_id
    elif plan and not author_name:
        author_name = str(plan.get("author_name") or "").strip()[:200]
    if validate_adaptive and agent and adaptive_raw is not None:
        if author_name and not raw_author_id:
            raise ValueError(
                "请先选择并确认作者身份后再检索，未确认的作者条件不会按关键词检索"
            )
        if not _adaptive_has_criteria(plan):
            raise ValueError(
                "自适应智能体检索计划缺少有效的研究判据，请重新生成计划后再检索"
            )
    result = dict(
        mode=mode,
        query=query,
        focus=str(data.get("focus") or "").strip()[:1000],
        year_from=start,
        year_to=end,
        limit=limit,
        pause_every=pause_every,
        pause_seconds=pause_seconds,
        deep=deep,
        agent=agent,
        prefer_recent=prefer_recent,
        journal_scope=journal_scope,
        sources=list(dict.fromkeys(sources)),
        type=kind,
        use_ai=mode == "sentence" or (mode == "research" and data.get("use_ai") is True),
    )
    if plan is not None:
        result["adaptive_plan"] = plan
    if (
        raw_author_id
        or author_name
        or author_institution
        or author_role != "any"
        or (plan is not None and plan.get("author_name"))
    ):
        result.update(
            author_id=raw_author_id,
            author_name=author_name,
            author_role=author_role,
            author_institution=author_institution,
        )
        if len(author_ids) > 1:
            result["author_ids"] = author_ids
    return result


def article_row(db, p):
    if p.get("doi"):
        row = db.execute(
            "SELECT id,zotero_key,title_zh,in_library,library_removed_at FROM articles WHERE doi=? COLLATE NOCASE",
            (p["doi"],),
        ).fetchone()
        if row:
            return row
    return db.execute(
        """SELECT id,zotero_key,title_zh,in_library,library_removed_at FROM articles WHERE title_hash=?
                      AND (coalesce(doi,'')='' OR ?='')""",
        (_compute_title_hash(p["title"]), p.get("doi") or ""),
    ).fetchone()


class Explorer:
    def __init__(self, ctx):
        self.ctx = ctx
        self.slots = threading.BoundedSemaphore(3)
        self.library_lock = threading.Lock()
        self.runs_lock = threading.Lock()
        self.active_runs = {}
        self.stopped = threading.Event()
        self.abstracts = explore_abstracts.AbstractJobs(self)
        self.readings = explore_read.ReadJobs(self)
        self.translations = explore_translations.TranslationJobs(self)
        with self.connection() as db:
            if db.execute(
                """SELECT count(*) FROM sqlite_master
                   WHERE name IN ('explore_readings','explore_translations','explore_article_doi_nocase')"""
            ).fetchone()[0] < 3:
                ctx.db._backup_before_migration(db)
            db.executescript(
                SCHEMA
                + explore_abstracts.SCHEMA
                + explore_read.SCHEMA
                + explore_translations.SCHEMA
            )
            db.execute("""UPDATE explorations SET status='error',error='服务重启，请重新检索'
                       WHERE status='running'""")
            db.execute(
                """UPDATE explore_translations SET status='interrupted',
                error='服务已重启，任务已中断，可重试' WHERE status='running'"""
            )

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.ctx.db_path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db

    def schedule(self):
        while not self.stopped.wait(60):
            if self.ctx.config.get("web", {}).get("readonly"):
                continue
            try:
                with self.connection() as db:
                    ids = [
                        r[0]
                        for r in db.execute(
                            """SELECT id FROM explorations WHERE
                        interval>0 AND archived=0 AND due<=? AND status!='running'
                        AND coalesce(json_extract(params,'$.agent'),0)=0
                        ORDER BY due LIMIT 3""",
                            (stamp(),),
                        )
                    ]
                for eid in ids:
                    self.launch({}, eid, automatic=True)
            except ValueError:
                continue
            except Exception:
                log.error("文献探索定时检查失败")

    @staticmethod
    def item(db, eid):
        row = db.execute(
            """SELECT e.*,coalesce(v.count,0) AS count,coalesce(v.added,0) AS added
            FROM explorations e LEFT JOIN explore_versions v ON e.id=v.eid AND e.version=v.version
            WHERE e.id=?""",
            (eid,),
        ).fetchone()
        if not row:
            raise ValueError("找不到探索记录")
        item = dict(row)
        item.update(json.loads(item.pop("params")))
        for k in ("starred", "archived"):
            item[k] = bool(item[k])
        return item

    def highlights(self, date):
        """Surface newly discovered hits without enrolling them in the daily pipeline."""
        day = datetime.strptime(date, "%Y-%m-%d").date().isoformat()
        with self.connection() as db:
            rows = db.execute(
                """SELECT e.id,e.name,v.version,h.rank,h.paper,e.params
                FROM explorations e JOIN explore_versions v ON v.eid=e.id
                JOIN explore_hits h ON h.eid=v.eid AND h.version=v.version
                WHERE e.archived=0 AND e.interval>0 AND v.version>1 AND substr(v.created,1,10)=?
                ORDER BY v.created DESC,h.rank""",
                (day,),
            )
            hits = []
            for row in rows:
                threshold = json.loads(row["params"]).get("highlight")
                if threshold is None:
                    continue
                p = json.loads(row["paper"])
                if p["new"] and p["score"] >= threshold:
                    hits.append(
                        dict(
                            id=row["id"],
                            name=row["name"],
                            version=row["version"],
                            rank=row["rank"],
                            title=p["title"],
                            score=p["score"],
                        )
                    )
            return {"items": hits}

    def read(self, eid=0, version=0):
        from integrations import elsevier

        model = explore_ai.model_name(self.ctx.config)
        scopus_available = bool(elsevier.api_key(self.ctx.config))
        with self.connection() as db:
            db.execute("BEGIN")
            if not eid:
                items = []
                for r in db.execute(
                    "SELECT id FROM explorations ORDER BY starred DESC,updated DESC,id DESC"
                ):
                    it = self.item(db, r[0])
                    counts = db.execute(
                        """SELECT count(CASE WHEN a.in_library=1 AND a.library_removed_at IS NULL THEN 1 END),
                               count(nullif(a.zotero_key,'')) FROM explore_hits h
                        JOIN articles a ON a.doi=h.key COLLATE NOCASE OR
                          (substr(h.key,1,6)='title:' AND a.title_hash=substr(h.key,7))
                        WHERE h.eid=? AND h.version=?""",
                        (it["id"], it["version"]),
                    ).fetchone()
                    it.update(saved_count=counts[0], zotero_count=counts[1])
                    items.append(it)
                return dict(
                    items=items,
                    model=model,
                    scopus_available=scopus_available,
                    translation_jobs=self.translations.list_all(db),
                )
            item = self.item(db, eid)
            version = version or item["version"]
            result = dict(
                item=item,
                model=model,
                scopus_available=scopus_available,
                version=version,
                papers=[],
                answers=[],
                versions=[],
                seed={},
                queries=[],
                warnings=[],
                total=0,
                translation_jobs=[],
                has_more=False,
                paused_reason="",
                run_progress=self._run_progress(eid),
            )
            if not version:
                return result
            for row in db.execute(
                "SELECT * FROM explore_versions WHERE eid=? ORDER BY version DESC",
                (eid,),
            ):
                v = dict(row)
                info = json.loads(v.pop("info"))
                if v["version"] == version:
                    result.update(info)
                    version_created = v["created"]
                    result["abstract_job"] = self.abstracts.status(eid, version)
                result["versions"].append(v)
            if not any(v["version"] == version for v in result["versions"]):
                raise ValueError("该检索版本不存在")
            result["translation_jobs"] = self.translations.list_for_version(
                db, eid, version
            )
            for r in db.execute(
                "SELECT * FROM explore_answers WHERE eid=? AND version=? ORDER BY rowid DESC",
                (eid, version),
            ):
                answer = dict(r)
                answer["keys"] = json.loads(answer.pop("selection"))
                result["answers"].append(answer)
            result["reading"] = self.readings.status(db, eid, version)
            index = ranks(self.ctx.db_path)
            scu = scu_ranks(self.ctx.db_path)
            result["scu_available"] = bool(scu)
            metrics = {
                name_key(k): m
                for m in db.execute("SELECT * FROM journal_metrics")
                for k in (m["name"], m["full_name"])
                if k
            }
            for r in db.execute(
                "SELECT * FROM explore_hits WHERE eid=? AND version=? ORDER BY rank",
                (eid, version),
            ):
                p = {**json.loads(r["paper"]), **json.loads(r["ai"])}
                warning = explore_identity.identity_warning(p)
                if warning:
                    p["identity_warning"] = warning
                else:
                    p.pop("identity_warning", None)
                a = article_row(db, p)
                if not p.get("title_zh") and a and a["title_zh"]:
                    p.update(title_zh=a["title_zh"], title_model="本地文献库")
                if not p.get("title_zh"):
                    cached = db.execute(
                        """SELECT ai FROM explore_hits
                        WHERE key=? AND ai!='{}' AND json_extract(paper,'$.title')=?
                        AND length(json_extract(ai,'$.title_zh'))>0 ORDER BY rowid DESC LIMIT 1""",
                        (p["key"], p["title"]),
                    ).fetchone()
                    if cached:
                        saved = json.loads(cached[0])
                        p.update(
                            title_zh=saved["title_zh"],
                            title_model=saved.get("title_model") or saved.get("model"),
                        )
                in_library = bool(a and a["in_library"] and a["library_removed_at"] is None)
                p.update(
                    saved=in_library,
                    article_id=a[0] if in_library else None,
                    zotero=bool(a and a[1]),
                    zotero_key=a[1] if a else None,
                )
                p["others"] = [
                    other[0]
                    for other in db.execute(
                        """SELECT DISTINCT e.name FROM
                    explorations e JOIN explore_hits h ON e.id=h.eid WHERE h.key=? AND h.eid!=?""",
                        (p["key"], eid),
                    )
                ]
                explore_abstracts.enrich(db, p, version_created)
                annotate(p, index, metrics, scu)
                result["papers"].append(p)
            return result

    def launch(self, data, eid=0, automatic=False):
        if not self.slots.acquire(blocking=False):
            raise ValueError("已有三项检索在运行，请稍后再试")
        try:
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if eid:
                    old = self.item(db, eid)
                    if old["status"] == "running":
                        raise ValueError("检索正在进行中")
                    if automatic and old.get("agent"):
                        raise ValueError("智能体探索每次更新会调用模型，不支持自动追踪更新")
                    if automatic and old.get("author_name") and not old.get("author_id"):
                        raise ValueError("尚未确认作者身份，不支持自动更新")
                    if automatic and (
                        old["archived"] or not old["interval"] or old["due"] > stamp()
                    ):
                        raise ValueError("追踪计划已调整")
                    db.execute(
                        "UPDATE explorations SET status='running',error='' WHERE id=?",
                        (eid,),
                    )
                else:
                    params = params_for(data)
                    if params.get("author_name") and not params.get("author_id"):
                        raise ValueError(
                            "请先选择并确认作者身份后再检索，未确认的作者条件不会按关键词检索"
                        )
                    plan = params.get("adaptive_plan")
                    if isinstance(plan, dict):
                        keywords = dump(plan)
                    elif params.get("author_id"):
                        keywords = dump(
                            author_search.author_plan(
                                params,
                                params["author_id"],
                                params.get("author_name") or "",
                            )
                        )
                    else:
                        keywords = ""
                    name = (
                        str(data.get("name") or "").strip()[:180]
                        or params["query"][:80]
                    )
                    eid = db.execute(
                        """INSERT INTO explorations(name,params,created,updated,status,keywords)
                        VALUES(?,?,?,?,'running',?)""",
                        (name, dump(params), stamp(), stamp(), keywords),
                    ).lastrowid
                item = self.item(db, eid)
            threading.Thread(
                target=self.run,
                args=(item, copy.deepcopy(self.ctx.config), automatic),
                daemon=True,
            ).start()
        except Exception:
            self.slots.release()
            raise
        return dict(ok=True, id=eid, status="running")

    def _run_progress(self, eid):
        with self.runs_lock:
            st = self.active_runs.get(int(eid))
            if not st:
                return None
            return dict(
                fetched=st["fetched"],
                unique=st["unique"],
                source=st["source"],
                stage=st.get("stage", ""),
                mode=st["mode"],
                stopping=st["cancel"].is_set(),
            )

    def _begin_run(self, eid, mode="search"):
        cancel = threading.Event()
        with self.runs_lock:
            self.active_runs[int(eid)] = dict(
                cancel=cancel, fetched=0, unique=0, source="", stage="", mode=mode
            )
        return cancel

    def _update_progress(self, eid, fetched, unique, source, has_more):
        with self.runs_lock:
            st = self.active_runs.get(int(eid))
            if st:
                st["fetched"] = int(fetched)
                st["unique"] = int(unique)
                st["source"] = str(source or "")

    def _update_stage(self, eid, stage, unique=None):
        with self.runs_lock:
            st = self.active_runs.get(int(eid))
            if st:
                st["stage"] = str(stage or "")
                if unique is not None:
                    st["unique"] = int(unique)

    def _end_run(self, eid):
        with self.runs_lock:
            self.active_runs.pop(int(eid), None)

    def launch_continue(self, eid, version=0, pause_every=None):
        if not self.slots.acquire(blocking=False):
            raise ValueError("已有三项检索在运行，请稍后再试")
        try:
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                old = self.item(db, eid)
                if old["status"] == "running":
                    raise ValueError("检索正在进行中")
                target_ver = int(version or old["version"] or 0)
                if target_ver <= 0:
                    raise ValueError("暂无可续拉的检索版本")
                vrow = db.execute(
                    "SELECT info FROM explore_versions WHERE eid=? AND version=?",
                    (eid, target_ver),
                ).fetchone()
                if not vrow:
                    raise ValueError("该检索版本不存在")
                info = json.loads(vrow["info"] or "{}")
                if not info.get("has_more") or not info.get("pagination"):
                    raise ValueError("当前版本已拉取完毕，没有更多来源结果")
                db.execute(
                    "UPDATE explorations SET status='running',error='' WHERE id=?",
                    (eid,),
                )
                item = self.item(db, eid)
            threading.Thread(
                target=self.continue_run,
                args=(item, target_ver, info, copy.deepcopy(self.ctx.config), pause_every),
                daemon=True,
            ).start()
        except Exception:
            self.slots.release()
            raise
        return dict(ok=True, id=eid, version=target_ver, status="running", message="正在继续拉取下一批文献…")

    def continue_run(self, item, version, prev_info, config, pause_every_override=None):
        eid = item["id"]
        cancel = self._begin_run(eid, mode="continue")
        try:
            params = params_for(item, validate_adaptive=False)
            words = item["keywords"]
            rule = None
            if params["mode"] == "sentence" and words:
                rule = json.loads(words)
            author_id = str(params.get("author_id") or "").strip().upper()
            if not author_id and isinstance(rule, dict):
                author_id = str(rule.get("author_id") or "").strip().upper()
            author_name = str(
                params.get("author_name")
                or (rule or {}).get("author_name")
                or ""
            ).strip()
            if not author_id and author_name:
                raise ValueError(
                    "请先选择并确认作者身份后再检索，未确认的作者条件不会按关键词检索"
                )
            author_ids = []
            if author_id:
                author_ids = _resolve_author_ids(params, rule, author_id)
                author_id = author_ids[0]
            if author_id and not isinstance(rule, dict):
                rule = author_search.author_plan(params, author_id, author_name)
            if author_id and isinstance(rule, dict):
                rule = dict(rule)
                rule["author_id"] = author_id
                if len(author_ids) > 1:
                    rule["author_ids"] = author_ids
                else:
                    rule.pop("author_ids", None)
                if not rule.get("author_name") and author_name:
                    rule["author_name"] = author_name
                words = dump(rule)
                if len(author_ids) > 1:
                    params["author_ids"] = author_ids
            from integrations import elsevier

            params.update(
                keywords=words,
                openalex_api_key=(config.get("openalex") or {}).get("api_key", ""),
                elsevier_api_key=elsevier.api_key(config),
                elsevier_inst_token=elsevier.inst_token(config),
            )
            if rule and not author_id:
                explore_intent.prepare(params, rule)
            params["db_path"] = self.ctx.db_path
            if pause_every_override is not None:
                params["pause_every"] = max(0, int(pause_every_override))
            elif not params.get("pause_every"):
                params["pause_every"] = 500
            if not params.get("pause_seconds") and params.get("pause_every", 0) > 0:
                params["pause_seconds"] = 120
            with self.connection() as db:
                existing_rows = db.execute(
                    "SELECT key, rank FROM explore_hits WHERE eid=? AND version=?",
                    (eid, version),
                ).fetchall()
                existing_keys = {r["key"] for r in existing_rows}
                max_rank = max((int(r["rank"]) for r in existing_rows), default=0)
            resume_state = dict(
                cursors=prev_info.get("pagination") or {},
                existing_keys=existing_keys,
                existing_count=len(existing_keys),
            )
            if author_id:
                result = author_search.search_author(
                    params,
                    config,
                    cancel=cancel,
                    progress_cb=lambda f, u, s, m: self._update_progress(
                        eid, f, u, s, m
                    ),
                    resume_state=resume_state,
                )
            else:
                result = explore_search.search(
                    params,
                    cancel=cancel,
                    progress_cb=lambda f, u, s, m: self._update_progress(eid, f, u, s, m),
                    resume_state=resume_state,
                )
                if rule:
                    explore_intent.screen(result, rule, self.ctx.db_path)
            new_papers = {}
            next_rank = max_rank
            for p in result.get("papers") or []:
                if explore_identity.excluded(p):
                    continue
                key = (p.get("doi") or "").lower().strip() or "title:" + _compute_title_hash(p["title"])
                if key in existing_keys or key in new_papers:
                    continue
                next_rank += 1
                new_papers[key] = dict(p, key=key, rank=next_rank, new=True)
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                for k, p in new_papers.items():
                    db.execute(
                        """INSERT INTO explore_hits VALUES(?,?,?,?,?,coalesce((SELECT ai
                        FROM explore_hits WHERE eid=? AND key=? AND ai!='{}' ORDER BY version DESC LIMIT 1),'{}'))""",
                        (eid, version, k, p["rank"], dump(p), eid, k),
                    )
                # Re-rank merged hits by relevance score unless Q&A / readings already cite existing ranks.
                has_citations = bool(
                    db.execute(
                        "SELECT 1 FROM explore_answers WHERE eid=? AND version=? LIMIT 1",
                        (eid, version),
                    ).fetchone()
                    or db.execute(
                        "SELECT 1 FROM explore_readings WHERE eid=? AND version=? LIMIT 1",
                        (eid, version),
                    ).fetchone()
                )
                if new_papers and not has_citations:
                    all_rows = db.execute(
                        "SELECT key, rank, paper FROM explore_hits WHERE eid=? AND version=?",
                        (eid, version),
                    ).fetchall()
                    parsed = []
                    for row in all_rows:
                        item = json.loads(row["paper"] or "{}")
                        try:
                            sc = float(item.get("score") or 0)
                        except (TypeError, ValueError):
                            sc = 0.0
                        parsed.append((row["key"], int(row["rank"] or 0), sc, item))
                    parsed.sort(key=lambda x: (-x[2], x[1]))
                    for idx, (k, old_rk, _sc, item) in enumerate(parsed, 1):
                        if idx != old_rk or item.get("rank") != idx:
                            item["rank"] = idx
                            db.execute(
                                "UPDATE explore_hits SET rank=?, paper=? WHERE eid=? AND version=? AND key=?",
                                (idx, dump(item), eid, version, k),
                            )
                merged_info = dict(prev_info)
                merged_info["queries"] = list(prev_info.get("queries") or []) + list(result.get("queries") or [])
                merged_warnings = list(prev_info.get("warnings") or [])
                for w in result.get("warnings") or []:
                    if w and w not in merged_warnings:
                        merged_warnings.append(w)
                merged_info["warnings"] = merged_warnings
                merged_info["total"] = int(prev_info.get("total") or len(existing_keys)) + int(result.get("total") or len(new_papers))
                if "matched" in result:
                    merged_info["matched"] = int(prev_info.get("matched") or len(existing_keys)) + len(new_papers)
                merged_info["pagination"] = result.get("pagination") or {}
                merged_info["has_more"] = bool(result.get("has_more"))
                merged_info["paused_reason"] = str(result.get("paused_reason") or "")
                new_count = len(existing_keys) + len(new_papers)
                db.execute(
                    "UPDATE explore_versions SET count=?, added=added+?, info=? WHERE eid=? AND version=?",
                    (new_count, len(new_papers), dump(merged_info), eid, version),
                )
                db.execute(
                    "UPDATE explorations SET status='ready', updated=?, error='', keywords=? WHERE id=?",
                    (stamp(), words, eid),
                )
            if new_papers:
                try:
                    pending = [p for p in new_papers.values() if p.get("doi") and not p.get("abstract")][:200]
                    if pending:
                        self.abstracts.start(eid, version, pending, config)
                except Exception as error:
                    log.warning("探索 %s 续拉摘要补查未启动 (%s)", eid, type(error).__name__)
        except Exception as exc:
            msg = (
                str(exc)[:400]
                if isinstance(exc, (ValueError, RuntimeError))
                else "继续拉取失败，请检查来源及网络连接"
            )
            log.warning("探索 %s 续拉未完成 (%s)", eid, type(exc).__name__)
            with self.connection() as db:
                db.execute(
                    "UPDATE explorations SET status='ready', error=? WHERE id=?",
                    (msg, eid),
                )
        finally:
            self._end_run(eid)
            self.slots.release()

    def run(self, item, config, automatic):
        eid = item["id"]
        cancel = self._begin_run(eid, mode="search")
        try:
            params = params_for(item, validate_adaptive=False)
            agent = params.get("agent") is True
            words = item["keywords"]
            rule = None
            planned_now = False
            if automatic and agent:
                raise ValueError("智能体探索每次更新会调用模型，不支持自动追踪更新")
            if params["mode"] == "sentence" and words:
                try:
                    rule = json.loads(words)
                except ValueError:
                    rule = None
            author_id = str(params.get("author_id") or "").strip().upper()
            if not author_id and isinstance(rule, dict):
                author_id = str(rule.get("author_id") or "").strip().upper()
            author_name = str(
                params.get("author_name")
                or (rule or {}).get("author_name")
                or ""
            ).strip()
            author_role = str(
                params.get("author_role")
                or (rule or {}).get("role")
                or "any"
            ).strip().lower()
            author_institution = str(
                params.get("author_institution") or ""
            ).strip()
            if not author_id and author_name:
                raise ValueError(
                    "请先选择并确认作者身份后再检索，未确认的作者条件不会按关键词检索"
                )
            author_ids = []
            if author_id:
                author_ids = _resolve_author_ids(params, rule, author_id)
                author_id = author_ids[0]
            from integrations import elsevier

            if author_id:
                if not isinstance(rule, dict):
                    rule = author_search.author_plan(params, author_id, author_name)
                else:
                    rule = dict(rule)
                rule["author_id"] = author_id
                if len(author_ids) > 1:
                    rule["author_ids"] = author_ids
                else:
                    rule.pop("author_ids", None)
                if author_name:
                    rule["author_name"] = author_name
                elif not rule.get("author_name"):
                    rule["author_name"] = ""
                rule["role"] = author_role
                if author_institution:
                    rule["institution"] = author_institution
                words = dump(rule)
                if len(author_ids) > 1:
                    params["author_ids"] = author_ids
                params.update(
                    keywords=words,
                    openalex_api_key=(config.get("openalex") or {}).get("api_key", ""),
                    elsevier_api_key=elsevier.api_key(config),
                    elsevier_inst_token=elsevier.inst_token(config),
                )
                params["db_path"] = self.ctx.db_path
                result = author_search.search_author(
                    params,
                    config,
                    cancel=cancel,
                    progress_cb=lambda f, u, s, m: self._update_progress(
                        eid, f, u, s, m
                    ),
                )
            else:
                if params["mode"] == "sentence":
                    if automatic and not words:
                        raise ValueError("尚无英文检索计划，请手动更新一次")
                    if words:
                        rule = json.loads(words)
                        if isinstance(rule, dict) and (
                            params.get("adaptive_plan") is not None
                            or "criteria" in rule
                            or "author_name" in rule
                        ):
                            rule = _validate_adaptive(rule)
                    elif params.get("adaptive_plan") is not None:
                        rule = _validate_adaptive(params["adaptive_plan"])
                    else:
                        self._update_stage(eid, "正在生成英文检索计划…")
                        if agent:
                            rule = explore_intent.plan(
                                config, item["query"],
                                guidance=explore_agent.planning_guidance(),
                                adaptive=True,
                            )
                        else:
                            rule = explore_intent.plan(
                                config, item["query"], guidance="",
                            )
                        planned_now = True
                    if isinstance(rule, dict) and not author_id:
                        planned_author = str(rule.get("author_name") or "").strip()
                        if planned_author:
                            raise ValueError(
                                "请先选择并确认作者身份后再检索，未确认的作者条件不会按关键词检索"
                            )
                    if not agent:
                        words = dump(rule)
                elif params["use_ai"] and not words:
                    if automatic:
                        raise ValueError("尚无生成的检索词，请手动更新一次")
                    words = explore_ai.keywords(config, item["query"])

                params.update(
                    keywords=words,
                    openalex_api_key=(config.get("openalex") or {}).get("api_key", ""),
                    elsevier_api_key=elsevier.api_key(config),
                    elsevier_inst_token=elsevier.inst_token(config),
                )
                if rule:
                    explore_intent.prepare(params, rule)
                    if agent:
                        words = dump(rule)
                params["db_path"] = self.ctx.db_path
                if agent:
                    first_run = int(item.get("version") or 0) == 0
                    planned = planned_now or first_run
                    try:
                        result = explore_agent.run(
                            params,
                            rule,
                            config,
                            self.ctx.db_path,
                            planned=planned,
                            cancel=cancel,
                            progress_cb=lambda msg, u=None: self._update_stage(eid, msg, u),
                        )
                    except TypeError:
                        result = explore_agent.run(
                            params, rule, config, self.ctx.db_path, planned=planned
                        )
                else:
                    try:
                        result = explore_search.search(
                            params,
                            cancel=cancel,
                            progress_cb=lambda f, u, s, m: self._update_progress(eid, f, u, s, m),
                        )
                    except TypeError:
                        # 兼容测试里用单参 lambda/mock 替换 explore_search.search 的情况
                        result = explore_search.search(params)
                    if rule:
                        explore_intent.screen(result, rule, self.ctx.db_path)
                if isinstance(rule, dict):
                    result.setdefault("intent", rule)
            missing = sum(
                1
                for p in result.get("papers", [])
                if p.get("doi") and not p.get("abstract")
            )
            if missing > 200:
                result.setdefault("warnings", []).append(
                    "单批检索仅自动补查前 200 篇缺失摘要，其余可按需补查"
                )
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                current = self.item(db, eid)
                version = current["version"] + 1
                previous = {
                    r[0]
                    for r in db.execute(
                        "SELECT DISTINCT key FROM explore_hits WHERE eid=?", (eid,)
                    )
                }
                papers = {}
                for p in result["papers"]:
                    if explore_identity.excluded(p):
                        continue
                    key = (
                        p.get("doi") or ""
                    ).lower().strip() or "title:" + _compute_title_hash(p["title"])
                    if key not in papers:
                        papers[key] = dict(
                            p, key=key, rank=len(papers) + 1, new=key not in previous
                        )
                info = {
                    k: result[k]
                    for k in ("seed", "warnings", "queries", "total", "intent", "matched", "agent",
                              "pagination", "has_more", "paused_reason")
                    if k in result
                }
                info.setdefault("total", len(papers))
                added = len(set(papers) - previous)
                db.execute(
                    "INSERT INTO explore_versions VALUES(?,?,?,?,?,?)",
                    (eid, version, stamp(), len(papers), added, dump(info)),
                )
                for k, p in papers.items():
                    db.execute(
                        """INSERT INTO explore_hits VALUES(?,?,?,?,?,coalesce((SELECT ai
                        FROM explore_hits WHERE eid=? AND key=? AND ai!='{}' ORDER BY version DESC LIMIT 1),'{}'))""",
                        (eid, version, k, p["rank"], dump(p), eid, k),
                    )
                db.execute(
                    """UPDATE explorations SET version=?,status='ready',updated=?,due=?,keywords=?
                            WHERE id=?""",
                    (version, stamp(), stamp(current["interval"]), words, eid),
                )
            try:
                read_papers = self.read(eid, version)["papers"]
                pending = [
                    p
                    for p in read_papers
                    if p.get("doi") and not p.get("abstract")
                ]
                if len(pending) > 200:
                    allowed = {p["key"] for p in pending[:200]}
                    read_papers = [
                        p
                        for p in read_papers
                        if not (p.get("doi") and not p.get("abstract"))
                        or p["key"] in allowed
                    ]
                if not agent and any(p.get("doi") and not p.get("abstract") for p in read_papers):
                    self.abstracts.start(eid, version, read_papers, config)
            except Exception as error:
                log.warning("探索 %s 摘要补查未启动 (%s)", eid, type(error).__name__)
        except Exception as exc:
            msg = (
                str(exc)[:400]
                if isinstance(exc, (ValueError, RuntimeError))
                else "检索失败，请检查来源及网络连接"
            )
            log.warning("探索 %s 未完成 (%s)", eid, type(exc).__name__)
            with self.connection() as db:
                db.execute(
                    """UPDATE explorations SET status='error',error=?,due=? WHERE id=?""",
                    (msg, stamp(1), eid),
                )
        finally:
            self._end_run(eid)
            self.slots.release()

    def post(self, data):
        action = data.get("action")
        if action == "pdf":
            encoded = data.get("data")
            if not isinstance(encoded, str) or len(encoded) > 20 * 1024 * 1024:
                raise ValueError("请选择 15 MiB 以内的 PDF")
            return dict(
                ok=True,
                doi=explore_search.pdf_doi(base64.b64decode(encoded, validate=True)),
            )
        if action == "zoteroCollections":
            from integrations.explore_zotero import list_collections
            return list_collections(copy.deepcopy(self.ctx.config))
        if action == "zoteroSyncStatus":
            from integrations.explore_zotero import check_desktop_sync
            return check_desktop_sync(copy.deepcopy(self.ctx.config), data.get("target"))
        if action in ("startTranslation", "cancelTranslation", "retryTranslation"):
            config = copy.deepcopy(self.ctx.config)
            if action == "startTranslation":
                return self.translations.start(data, config)
            if action == "cancelTranslation":
                return self.translations.cancel(data)
            return self.translations.retry(data, config)
        if action == "adaptive_plan":
            query = data.get("query")
            if not isinstance(query, str) or not query.strip() or len(query.strip()) > 3000:
                raise ValueError("请输入有效的检索需求（最多 3000 字）")
            return dict(
                plan=_adaptive_plan(copy.deepcopy(self.ctx.config), query.strip())
            )
        if action == "author_lookup":
            query = data.get("query")
            if not isinstance(query, str) or not query.strip() or len(query.strip()) > 300:
                raise ValueError("请输入作者姓名、ORCID 或 OpenAlex 作者 ID")
            institution = " ".join(
                str(
                    data.get("institution")
                    or data.get("affiliation")
                    or data.get("institution_hint")
                    or ""
                ).split()
            )[:200]
            return dict(
                authors=author_search.lookup_authors(
                    query.strip(),
                    copy.deepcopy(self.ctx.config),
                    affiliation=institution,
                )
            )
        if action == "create":
            return self.launch(data)
        eid = int(data.get("id") or 0)
        if not eid:
            raise ValueError("缺少探索编号")
        if action == "update":
            return self.launch({}, eid)
        if action == "stop":
            with self.runs_lock:
                st = self.active_runs.get(eid)
                if st:
                    st["cancel"].set()
                    return dict(ok=True, message="正在停止并保留已获取的文献…")
            return dict(ok=True, message="当前没有正在进行的检索")
        if action == "continue":
            return self.launch_continue(
                eid,
                version=int(data.get("version") or 0),
                pause_every=data.get("pause_every"),
            )
        if action == "finishMore":
            ver = int(data.get("version") or 0)
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                item = self.item(db, eid)
                ver = ver or item["version"]
                vrow = db.execute(
                    "SELECT info FROM explore_versions WHERE eid=? AND version=?",
                    (eid, ver),
                ).fetchone()
                if vrow:
                    info = json.loads(vrow["info"] or "{}")
                    info["has_more"] = False
                    info["paused_reason"] = ""
                    db.execute(
                        "UPDATE explore_versions SET info=? WHERE eid=? AND version=?",
                        (dump(info), eid, ver),
                    )
            return dict(ok=True, message="已结束本版续拉")
        if action in ("edit", "delete"):
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                item = self.item(db, eid)
                if action == "delete":
                    if item["status"] == "running":
                        raise ValueError("请在检索结束后删除")
                    db.execute("DELETE FROM explorations WHERE id=?", (eid,))
                else:
                    name = str(data.get("name", item["name"])).strip()
                    interval = int(data.get("interval", item["interval"]))
                    flags = [data.get(k, item[k]) for k in ("starred", "archived")]
                    if (
                        not name
                        or len(name) > 180
                        or interval not in (0, 1, 7, 30)
                        or not all(isinstance(x, bool) for x in flags)
                    ):
                        raise ValueError("请检查名称、收藏状态或更新间隔")
                    if item.get("agent") and interval != 0:
                        raise ValueError("智能体探索每次更新会调用模型，不支持自动追踪更新")
                    due = (
                        stamp(interval) if interval != item["interval"] else item["due"]
                    )
                    threshold = data.get("highlight", item.get("highlight"))
                    if threshold is not None and not 0 <= float(threshold) <= 10:
                        raise ValueError("精选分数必须在 0 至 10 之间")
                    params = params_for(item, validate_adaptive=False)
                    params["highlight"] = (
                        None if threshold is None else float(threshold)
                    )
                    db.execute(
                        "UPDATE explorations SET name=?,starred=?,archived=?,interval=?,due=?,params=? WHERE id=?",
                        (name, *flags, interval, due, dump(params), eid),
                    )
            return dict(
                ok=True, message="已删除探索记录" if action == "delete" else "已更新"
            )
        if action == "readExcel":
            return explore_read.spreadsheet(self.read(eid, int(data.get("version") or 0)))
        if action == "export":
            from utils.citation import export_papers

            details = self.read(eid, int(data.get("version") or 0))
            all_papers = details["papers"]
            req_keys = data.get("keys")
            if isinstance(req_keys, list) and req_keys:
                by_key = {p["key"]: p for p in all_papers}
                chosen = [by_key[k] for k in req_keys if isinstance(k, str) and k in by_key]
            else:
                chosen = all_papers
            topic_name = str((details.get("item") or {}).get("name") or "")
            out = export_papers(
                chosen,
                fmt=str(data.get("format") or "ris"),
                include_abstract=bool(data.get("include_abstract", True)),
                include_notes=bool(data.get("include_notes", True)),
                include_tags=bool(data.get("include_tags", True)),
                only_with_doi=bool(data.get("only_with_doi", False)),
                doi_style=str(data.get("doi_style") or "plain"),
                doi_sep=str(data.get("doi_sep") or "newline"),
                topic_tag=topic_name,
                filename_prefix=f"explore_{eid}_v{details.get('version') or 1}",
            )
            return dict(ok=True, **out)
        if action not in ("readBatch", "score", "ask", "save", "zotero", "translate", "abstracts", "translateAbstract"):
            raise ValueError("不支持的操作")
        keys = data.get("keys")
        limit = {"readBatch": 200, "abstracts": 200, "translateAbstract": 3, "translate": 10, "ask": 20, "score": 20, "zotero": 50, "save": 200}[
            action
        ]
        if (
            not isinstance(keys, list)
            or not 1 <= len(keys) <= limit
            or not all(isinstance(k, str) for k in keys)
        ):
            raise ValueError(f"请选择 1 至 {limit} 篇论文")
        version = int(data.get("version") or 0)
        if version <= 0:
            raise ValueError("请指定检索版本")
        details = self.read(eid, version)
        selected = set(keys)
        papers = [p for p in details["papers"] if p["key"] in selected]
        if len(papers) != len(selected):
            raise ValueError("论文与检索版本不匹配，请刷新")
        if action in ("save", "zotero") and any(
            p.get("identity_warning") or explore_identity.excluded(p) for p in papers
        ):
            raise ValueError(
                "所选候选包含附件或非研究性条目，无法保存或导入 Zotero；请更新检索后重试"
            )
        config = copy.deepcopy(self.ctx.config)
        if action == "readBatch":
            return self.readings.start(details, papers, config, data.get("focus"))
        if action == "abstracts":
            return self.abstracts.start(eid, version, papers, config)
        if action == "translateAbstract":
            return explore_abstracts.translate(self.connection, config, papers)
        item = details["item"]
        query = " ".join(
            filter(
                None,
                [
                    item["query"],
                    item["focus"],
                    (details.get("seed") or {}).get("title"),
                ],
            )
        )
        if action == "ask":
            question = str(data.get("question") or "").strip()
            if not 1 <= len(question) <= 3000:
                raise ValueError("请输入 1 至 3000 字的问题")
            answer = explore_ai.ask(config, query, papers, question)
            with self.connection() as db:
                db.execute(
                    "INSERT INTO explore_answers VALUES(?,?,?,?,?,?,?)",
                    (
                        eid,
                        version,
                        stamp(),
                        question,
                        answer,
                        explore_ai.model_name(config),
                        dump(keys),
                    ),
                )
            return dict(ok=True, message="调研结果已保存")
        if action == "translate":
            pending = [p for p in papers if not p.get("title_zh")]
            if pending:
                translations = explore_ai.translate_titles(config, pending)
                if not translations:
                    raise ValueError("未取得有效的中文译名，请检查模型输出")
                with self.connection() as db:
                    for p in pending:
                        if p["rank"] in translations:
                            db.execute(
                                """UPDATE explore_hits SET ai=json_set(ai,
                                '$.title_zh',?,'$.title_model',?,'$.title_time',?)
                                WHERE eid=? AND version=? AND key=?
                                AND coalesce(json_extract(ai,'$.title_zh'),'')=''""",
                                (
                                    translations[p["rank"]],
                                    explore_ai.model_name(config),
                                    stamp(),
                                    eid,
                                    version,
                                    p["key"],
                                ),
                            )
            latest = self.read(eid, version)["papers"]
            return dict(
                ok=True,
                titles=[
                    {
                        k: p.get(k)
                        for k in ("key", "title_zh", "title_model", "title_time")
                    }
                    for p in latest
                    if p["key"] in selected and p.get("title_zh")
                ],
            )
        if action == "score":
            results = explore_ai.score(config, query, papers)
            errors = [r["error"] for r in results if r.get("error")]
            if len(errors) == len(papers):
                raise ValueError(errors[0])
            with self.connection() as db:
                if len(papers) != len(results):
                    raise ValueError("评分结果数量与输入论文不一致")
                for p, r in zip(papers, results):
                    if not r.get("error"):
                        if p.get("title_zh"):
                            r.update(
                                title_zh=p["title_zh"],
                                title_model=p.get("title_model") or p.get("model"),
                                title_time=p.get("title_time"),
                            )
                        db.execute(
                            "UPDATE explore_hits SET ai=json_patch(ai,?) WHERE eid=? AND version=? AND key=?",
                            (dump(r), eid, version, p["key"]),
                        )
            msg = f"已评估 {len(papers)-len(errors)} 篇"
            if errors:
                msg += f"，{len(errors)} 篇失败：{errors[0]}"
            return dict(ok=True, message=msg)
        with self.library_lock:
            if action == "zotero" and any(not p.get("doi") for p in papers):
                raise ValueError(
                    "所选论文缺少 DOI，无法可靠查重，请取消勾选无 DOI 的条目"
                )
            added = 0
            for p in papers:
                with self.connection() as db:
                    existing = article_row(db, p)
                    if existing:
                        added += promote(db, [existing[0]])
                if existing:
                    p.update(article_id=existing[0], zotero_key=existing[1])
                else:
                    aid = self.ctx.db.save_manual_article(
                        dict(
                            p,
                            pub_date=str(p.get("year") or ""),
                            relevance=p.get("ai_score", p["score"]),
                        )
                    )
                    if not aid:
                        raise ValueError(f"已新增 {added} 篇，部分记录冲突，请刷新核对")
                    p.update(article_id=aid, zotero_key=None)
                    added += 1
            msg = f"新增入库 {added} 篇，已有 {len(papers)-added} 篇"
            if action == "zotero":
                from integrations.explore_zotero import CollectionError, push_detailed

                try:
                    result = push_detailed(config, data, papers, self.ctx.db, check_sync=True)
                except CollectionError as exc:
                    raise ValueError(msg + "。" + str(exc)) from None
                except Exception as exc:
                    log.warning("探索导出失败 (%s)", type(exc).__name__)
                    raise ValueError(
                        msg + "。Zotero 导入未完成，请检查连接、写入权限和分类后重试"
                    ) from None
                return dict(
                    ok=True,
                    message=msg + "。" + result["report"],
                    cloud_saved=True,
                    zotero_sync=result["sync"],
                    zotero_target=result["target"],
                )
            return dict(ok=True, message=msg)
