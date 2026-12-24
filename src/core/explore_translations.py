"""Durable background title/abstract translation jobs for exploration versions."""

from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
import json
import logging
import threading
import uuid
from datetime import datetime

from core import explore_abstracts, explore_ai

log = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS explore_translations(
 job_id TEXT PRIMARY KEY,
 eid INTEGER NOT NULL,
 version INTEGER NOT NULL,
 kind TEXT NOT NULL,
 status TEXT NOT NULL,
 total INTEGER NOT NULL DEFAULT 0,
 completed INTEGER NOT NULL DEFAULT 0,
 failed INTEGER NOT NULL DEFAULT 0,
 skipped INTEGER NOT NULL DEFAULT 0,
 error TEXT NOT NULL DEFAULT '',
 keys TEXT NOT NULL,
 done_keys TEXT NOT NULL DEFAULT '[]',
 failed_keys TEXT NOT NULL DEFAULT '[]',
 skipped_keys TEXT NOT NULL DEFAULT '[]',
 created TEXT NOT NULL,
 updated TEXT NOT NULL,
 FOREIGN KEY(eid,version) REFERENCES explore_versions(eid,version) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS explore_translation_scope
 ON explore_translations(eid,version,kind,status);
"""

TITLE_CHUNK = 10
ABSTRACT_CHUNK = 3
WORKERS = 2
MAX_KEYS = 1000


def now():
    return datetime.now().isoformat(timespec="seconds")


def _view(row):
    return dict(
        job_id=row["job_id"],
        id=row["eid"],
        version=row["version"],
        kind=row["kind"],
        status=row["status"],
        total=row["total"],
        completed=row["completed"],
        failed=row["failed"],
        skipped=row["skipped"],
        error=row["error"],
    )


def _positive(value, message):
    if isinstance(value, bool):
        raise ValueError(message)
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(message) from None
    if number <= 0:
        raise ValueError(message)
    return number


class TranslationJobs:
    def __init__(self, owner):
        self.owner = owner
        self._slots = threading.BoundedSemaphore(WORKERS)

    def list_all(self, db):
        return [
            _view(row)
            for row in db.execute(
                """SELECT job_id,eid,version,kind,status,total,completed,failed,skipped,error
                FROM explore_translations WHERE status='running' OR rowid IN
                (SELECT rowid FROM explore_translations ORDER BY rowid DESC LIMIT 50)
                ORDER BY rowid DESC"""
            )
        ]

    def list_for_version(self, db, eid, version):
        return [
            _view(row)
            for row in db.execute(
                """SELECT * FROM explore_translations
                WHERE eid=? AND version=? ORDER BY rowid DESC""",
                (eid, version),
            )
        ]

    def _writable(self):
        if (self.owner.ctx.config.get("web") or {}).get("readonly"):
            raise ValueError("只读模式，无法修改翻译任务")

    def start(self, data, config):
        self._writable()
        kind = data.get("kind")
        if kind not in ("title", "abstract"):
            raise ValueError("不支持的翻译类型")
        eid = _positive(data.get("id"), "请指定检索编号和版本")
        version = _positive(data.get("version"), "请指定检索编号和版本")
        raw_keys = data.get("keys")
        if (
            not isinstance(raw_keys, list)
            or not 1 <= len(raw_keys) <= MAX_KEYS
            or not all(isinstance(k, str) and k for k in raw_keys)
        ):
            raise ValueError(f"请选择 1 至 {MAX_KEYS} 篇论文")
        keys = list(dict.fromkeys(raw_keys))
        return self._submit(eid, version, kind, keys, copy.deepcopy(config))

    def cancel(self, data):
        self._writable()
        eid = _positive(data.get("id"), "请指定检索编号和版本")
        version = _positive(data.get("version"), "请指定检索编号和版本")
        job_id = str(data.get("job_id") or "").strip()
        if not job_id:
            raise ValueError("缺少翻译任务编号")
        with self.owner.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT * FROM explore_translations
                WHERE job_id=? AND eid=? AND version=?""",
                (job_id, eid, version),
            ).fetchone()
            if not row:
                raise ValueError("找不到翻译任务")
            if row["status"] == "cancelled":
                return dict(ok=True, job=_view(row))
            if row["status"] != "running":
                raise ValueError("该翻译任务已结束")
            db.execute(
                """UPDATE explore_translations SET status='cancelled',error=?,updated=?
                WHERE job_id=?""",
                ("已取消", now(), job_id),
            )
            row = db.execute(
                "SELECT * FROM explore_translations WHERE job_id=?", (job_id,)
            ).fetchone()
            return dict(ok=True, job=_view(row))

    def retry(self, data, config):
        self._writable()
        eid = _positive(data.get("id"), "请指定检索编号和版本")
        version = _positive(data.get("version"), "请指定检索编号和版本")
        job_id = str(data.get("job_id") or "").strip()
        if not job_id:
            raise ValueError("缺少翻译任务编号")
        with self.owner.connection() as db:
            row = db.execute(
                """SELECT * FROM explore_translations
                WHERE job_id=? AND eid=? AND version=?""",
                (job_id, eid, version),
            ).fetchone()
            if not row:
                raise ValueError("找不到翻译任务")
            if row["status"] == "running":
                raise ValueError("该翻译任务仍在运行")
            keys = json.loads(row["keys"])
            done = set(json.loads(row["done_keys"]))
            skipped = set(json.loads(row["skipped_keys"]))
            retry_keys = [k for k in keys if k not in done and k not in skipped]
            if not retry_keys:
                raise ValueError("没有可重试的失败或未完成条目")
            kind = row["kind"]
        return self._submit(eid, version, kind, retry_keys, copy.deepcopy(config))

    def _submit(self, eid, version, kind, keys, config):
        self._writable()
        details = self.owner.read(eid, version)
        by_key = {p["key"]: p for p in details["papers"]}
        if any(key not in by_key for key in keys):
            raise ValueError("论文与检索版本不匹配，请刷新")
        selected = [by_key[key] for key in keys]
        skipped = []
        pending = []
        for paper in selected:
            if kind == "title":
                skip = bool(paper.get("title_zh"))
            else:
                skip = bool(paper.get("abstract_zh")) or not (
                    paper.get("abstract") or ""
                ).strip()
            if skip:
                skipped.append(paper["key"])
            else:
                pending.append(
                    copy.deepcopy(
                        {
                            k: paper.get(k)
                            for k in ("key", "rank", "title", "abstract", "doi")
                        }
                    )
                )
        job_id = uuid.uuid4().hex
        created = now()
        status = "done" if not pending else "running"
        total = len(keys)
        with self.owner.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute(
                "SELECT 1 FROM explore_versions WHERE eid=? AND version=?",
                (eid, version),
            ).fetchone():
                raise ValueError("该检索版本不存在")
            running = db.execute(
                """SELECT 1 FROM explore_translations
                WHERE eid=? AND version=? AND kind=? AND status='running' LIMIT 1""",
                (eid, version, kind),
            ).fetchone()
            if running:
                raise ValueError("该版本正在翻译，请等待完成或先取消")
            db.execute(
                """INSERT INTO explore_translations(
                job_id,eid,version,kind,status,total,completed,failed,skipped,error,
                keys,done_keys,failed_keys,skipped_keys,created,updated)
                VALUES(?,?,?,?,?,?,0,0,?,'',?,'[]','[]',?,?,?)""",
                (
                    job_id,
                    eid,
                    version,
                    kind,
                    status,
                    total,
                    len(skipped),
                    json.dumps(keys, ensure_ascii=False),
                    json.dumps(skipped, ensure_ascii=False),
                    created,
                    created,
                ),
            )
            row = db.execute(
                "SELECT * FROM explore_translations WHERE job_id=?", (job_id,)
            ).fetchone()
            job = _view(row)
        if pending:
            threading.Thread(
                target=self._run,
                args=(job_id, eid, version, kind, pending, config),
                daemon=True,
            ).start()
        return dict(ok=True, job=job)

    @staticmethod
    def _final_status(completed, failed):
        if failed == 0:
            return "done"
        if completed > 0:
            return "partial"
        return "failed"

    def _stop_check(self, job_id):
        if self.owner.stopped.is_set() or (
            self.owner.ctx.config.get("web") or {}
        ).get("readonly"):
            self._mark_interrupted(job_id, "任务已中断，可重试")
            return "interrupted"
        with self.owner.connection() as db:
            row = db.execute(
                "SELECT status FROM explore_translations WHERE job_id=?", (job_id,)
            ).fetchone()
            if not row:
                return "deleted"
            if row["status"] != "running":
                return row["status"]
        return ""

    def _mark_interrupted(self, job_id, message):
        with self.owner.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT status FROM explore_translations WHERE job_id=?", (job_id,)
            ).fetchone()
            if row and row["status"] == "running":
                db.execute(
                    """UPDATE explore_translations SET status='interrupted',error=?,updated=?
                    WHERE job_id=? AND status='running'""",
                    (message[:300], now(), job_id),
                )

    def _apply_outcome(self, db, job, key, outcome, error=""):
        done = json.loads(job["done_keys"])
        failed = json.loads(job["failed_keys"])
        skipped = json.loads(job["skipped_keys"])
        if key in done or key in failed or key in skipped:
            return
        if outcome == "completed":
            done.append(key)
        elif outcome == "failed":
            failed.append(key)
        else:
            skipped.append(key)
        message = job["error"]
        if outcome == "failed" and error:
            message = error[:300]
        db.execute(
            """UPDATE explore_translations SET completed=?,failed=?,skipped=?,
            done_keys=?,failed_keys=?,skipped_keys=?,error=?,updated=?
            WHERE job_id=?""",
            (
                len(done),
                len(failed),
                len(skipped),
                json.dumps(done, ensure_ascii=False),
                json.dumps(failed, ensure_ascii=False),
                json.dumps(skipped, ensure_ascii=False),
                message,
                now(),
                job["job_id"],
            ),
        )

    def _record_failure(self, job_id, key, error):
        with self.owner.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute(
                "SELECT * FROM explore_translations WHERE job_id=?", (job_id,)
            ).fetchone()
            if not job or job["status"] != "running":
                return False
            self._apply_outcome(db, job, key, "failed", error)
            return True

    def _save_title(self, job_id, eid, version, key, title, model):
        with self.owner.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute(
                "SELECT * FROM explore_translations WHERE job_id=?", (job_id,)
            ).fetchone()
            if not job or job["status"] != "running":
                return False
            cursor = db.execute(
                """UPDATE explore_hits SET ai=json_set(ai,
                '$.title_zh',?,'$.title_model',?,'$.title_time',?)
                WHERE eid=? AND version=? AND key=?
                AND coalesce(json_extract(ai,'$.title_zh'),'')=''""",
                (title, model, now(), eid, version, key),
            )
            if cursor.rowcount:
                self._apply_outcome(db, job, key, "completed")
                return True
            hit = db.execute(
                "SELECT 1 FROM explore_hits WHERE eid=? AND version=? AND key=?",
                (eid, version, key),
            ).fetchone()
            if not hit:
                return False
            self._apply_outcome(db, job, key, "skipped")
            return True

    def _save_abstract(self, job_id, eid, version, paper, text, model):
        with self.owner.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute(
                "SELECT * FROM explore_translations WHERE job_id=?", (job_id,)
            ).fetchone()
            if not job or job["status"] != "running":
                return False
            hit = db.execute(
                "SELECT 1 FROM explore_hits WHERE eid=? AND version=? AND key=?",
                (eid, version, paper["key"]),
            ).fetchone()
            if not hit:
                return False
            db.execute(
                "INSERT OR IGNORE INTO explore_abstract_translations VALUES(?,?,?,?,?)",
                (
                    paper["key"],
                    explore_abstracts.digest(paper["abstract"]),
                    text,
                    model,
                    now(),
                ),
            )
            self._apply_outcome(db, job, paper["key"], "completed")
            return True

    def _finalize(self, job_id):
        with self.owner.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute(
                "SELECT * FROM explore_translations WHERE job_id=?", (job_id,)
            ).fetchone()
            if not job or job["status"] != "running":
                return
            status = self._final_status(job["completed"], job["failed"])
            error = "" if status == "done" else job["error"]
            db.execute(
                """UPDATE explore_translations SET status=?,error=?,updated=?
                WHERE job_id=? AND status='running'""",
                (status, error, now(), job_id),
            )

    def _mark_failed(self, job_id, message):
        with self.owner.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute(
                "SELECT * FROM explore_translations WHERE job_id=?", (job_id,)
            ).fetchone()
            if not job or job["status"] != "running":
                return
            status = "partial" if job["completed"] > 0 else "failed"
            db.execute(
                """UPDATE explore_translations SET status=?,error=?,updated=?
                WHERE job_id=? AND status='running'""",
                (status, message[:300], now(), job_id),
            )

    def _run(self, job_id, eid, version, kind, papers, config):
        try:
            if kind == "title":
                self._run_titles(job_id, eid, version, papers, config)
            else:
                self._run_abstracts(job_id, eid, version, papers, config)
        except Exception as exc:
            log.warning("翻译任务未完成 (%s)", type(exc).__name__)
            self._mark_failed(job_id, "翻译任务未完成，请重试")
        finally:
            self._finalize(job_id)

    def _translate(self, job_id, fn, config, payload):
        with self._slots:
            if self._stop_check(job_id):
                return None
            return fn(config, payload)

    def _run_titles(self, job_id, eid, version, papers, config):
        model = explore_ai.model_name(config)
        for start in range(0, len(papers), TITLE_CHUNK):
            if self._stop_check(job_id):
                return
            chunk = papers[start : start + TITLE_CHUNK]
            try:
                translations = self._translate(
                    job_id, explore_ai.translate_titles, config, copy.deepcopy(chunk)
                )
            except (ValueError, RuntimeError) as exc:
                message = str(exc) or "标题翻译失败"
                for paper in chunk:
                    if not self._record_failure(job_id, paper["key"], message):
                        return
                continue
            except Exception:
                for paper in chunk:
                    if not self._record_failure(
                        job_id, paper["key"], "标题翻译失败，请重试"
                    ):
                        return
                continue
            if not isinstance(translations, dict):
                translations = {}
            for paper in chunk:
                title = translations.get(paper["rank"])
                if not isinstance(title, str) or not title.strip():
                    if not self._record_failure(
                        job_id,
                        paper["key"],
                        "未取得有效的中文译名，请检查模型输出",
                    ):
                        return
                    continue
                if not self._save_title(
                    job_id, eid, version, paper["key"], " ".join(title.split()), model
                ):
                    return

    def _run_abstracts(self, job_id, eid, version, papers, config):
        model = explore_ai.model_name(config)
        for start in range(0, len(papers), ABSTRACT_CHUNK):
            if self._stop_check(job_id):
                return
            chunk = papers[start : start + ABSTRACT_CHUNK]
            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                futures = {
                    pool.submit(
                        self._translate, job_id, explore_ai.translate_abstract, config, copy.deepcopy(paper)
                    ): paper
                    for paper in chunk
                }
                for future in as_completed(futures):
                    paper = futures[future]
                    try:
                        text = future.result()
                    except (ValueError, RuntimeError) as exc:
                        message = str(exc) or "摘要翻译失败"
                        if not self._record_failure(job_id, paper["key"], message):
                            for other in futures:
                                other.cancel()
                            return
                        continue
                    except Exception:
                        if not self._record_failure(
                            job_id, paper["key"], "摘要翻译失败，请重试"
                        ):
                            for other in futures:
                                other.cancel()
                            return
                        continue
                    if not self._save_abstract(
                        job_id, eid, version, paper, text, model
                    ):
                        for other in futures:
                            other.cancel()
                        return
