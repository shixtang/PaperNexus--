"""Versioned, resumable readings of original abstracts."""

import base64
import hashlib
import io
import json
import logging
import threading
from datetime import datetime

from core import explore_ai, read_ai

SCHEMA = """
CREATE TABLE IF NOT EXISTS explore_readings(
 eid INTEGER, version INTEGER, token TEXT, updated TEXT, body TEXT,
 PRIMARY KEY (eid,version,token),
 FOREIGN KEY (eid,version) REFERENCES explore_versions(eid,version) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS reading_latest ON explore_readings(eid,version,updated);
"""
log = logging.getLogger(__name__)


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def original(p):
    return bool((p.get("abstract") or "").strip()) and not (
        p.get("abstract_source") or ""
    ).startswith("OpenAIRE")


def latest(db, eid, version):
    row = db.execute(
        "SELECT body FROM explore_readings WHERE eid=? AND version=? ORDER BY updated DESC LIMIT 1",
        (eid, version),
    ).fetchone()
    return json.loads(row[0]) if row else None


class ReadJobs:
    def __init__(self, owner):
        self.owner = owner
        self.lock = threading.Lock()
        self.active = set()
        self.slots = threading.Semaphore(2)

    def status(self, db, eid, version):
        job = latest(db, eid, version)
        if job and job["running"]:
            with self.lock:
                if (eid, version) not in self.active:
                    job.update(running=False, error="服务已重启，可继续统读。")
        return job

    def save(self, ident, job):
        with self.owner.connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO explore_readings VALUES(?,?,?,?,?)",
                (
                    *ident,
                    job["token"],
                    datetime.now().isoformat(timespec="microseconds"),
                    json.dumps(job, ensure_ascii=False),
                ),
            )

    def start(self, details, papers, config, focus):
        focus = str(focus or "").strip()
        if len(focus) > 1000:
            raise ValueError("统读要求最多 1000 字")
        item = details["item"]
        ident = (item["id"], details["version"])
        topic = " ".join(filter(None, [item["query"], item.get("focus")]))
        papers = [p for p in papers if original(p)]
        if not papers:
            raise ValueError("所选范围没有原文摘要，请先补查。")
        provider = explore_ai._provider(config)
        model = explore_ai.model_name(config)
        if not model or not provider.get("base_url") or not provider.get("api_key"):
            raise ValueError("请先配置模型 API。")
        recipe = digest(model, provider["base_url"], topic, focus)
        hashes = {p["key"]: digest(recipe, p["title"], p["abstract"]) for p in papers}
        token = digest(hashes)
        with self.lock:
            if ident in self.active:
                raise ValueError("该版本正在统读，请稍候。")
            self.active.add(ident)
        try:
            cards = {}
            overview = []
            with self.owner.connection() as db:
                for row in db.execute(
                    "SELECT body,version FROM explore_readings WHERE eid=? ORDER BY updated DESC",
                    (ident[0],),
                ):
                    old = json.loads(row[0])
                    for k, c in old["cards"].items():
                        if hashes.get(k) == old["hashes"][k]:
                            cards.setdefault(k, c)
                    if (
                        row["version"] == ident[1]
                        and old["token"] == token
                        and len(old["cards"]) == len(papers)
                        and old["overview"]
                    ):
                        overview = old["overview"]
                        break
            job = dict(
                token=token,
                model=model,
                focus=focus,
                hashes=hashes,
                cards=cards,
                overview=overview,
                failed=[],
                error="",
                running=True,
                phase="等待执行",
                reused=len(cards),
            )
            self.save(ident, job)
            threading.Thread(
                target=self.run, args=(ident, job, papers, config, topic), daemon=True
            ).start()
            return dict(ok=True)
        except Exception:
            with self.lock:
                self.active.discard(ident)
            raise

    def enabled(self, ident):
        if self.owner.stopped.is_set() or self.owner.ctx.config.get("web", {}).get(
            "readonly"
        ):
            return False
        with self.owner.connection() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM explore_versions WHERE eid=? AND version=?", ident
                ).fetchone()
            )

    def run(self, ident, job, papers, config, topic):
        try:
            with self.slots:
                job["phase"] = "逐篇统读"
                self.save(ident, job)
                consecutive = 0
                for p in papers:
                    key = p["key"]
                    if key in job["cards"]:
                        continue
                    if not self.enabled(ident):
                        job["error"] = "任务已中断，可继续统读。"
                        return
                    try:
                        job["cards"][key] = read_ai.card(config, p, job["focus"], topic)
                        consecutive = 0
                    except (ValueError, RuntimeError):
                        job["failed"].append(p["rank"])
                        consecutive += 1
                    self.save(ident, job)
                    if consecutive >= 3:
                        job["error"] = "连续三篇失败，已暂停。请检查模型设置或额度。"
                        return
                if job["cards"] and not job["overview"] and self.enabled(ident):
                    job["phase"] = "整体归纳"
                    self.save(ident, job)
                    rows = [
                        dict(job["cards"][p["key"]], rank=p["rank"])
                        for p in papers
                        if p["key"] in job["cards"]
                    ]
                    job["overview"] = read_ai.overview(
                        config, rows, job["focus"], topic
                    )
        except Exception as e:
            log.warning("统读中断 (%s)", type(e).__name__)
            job["error"] = job["phase"] + "未完成，已保存成功的卡片，可重试。"
        finally:
            job["running"] = False
            try:
                if self.enabled(ident):
                    self.save(ident, job)
            finally:
                with self.lock:
                    self.active.discard(ident)


def spreadsheet(details):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    job = details["reading"]
    if not job or not job["cards"]:
        raise ValueError("暂无统读结果")
    book = Workbook()
    sheet = book.active
    sheet.title = "逐篇统读"
    sheet.append(
        [
            "编号",
            "英文题名",
            "中文题名",
            "期刊",
            "年份",
            "检索分",
            "AI 分",
            "方向",
            "一句话总结",
            "问题",
            "方法",
            "发现",
            "启发（AI 推断）",
            "待核实",
            "自定义回答",
            "DOI",
            "摘要来源",
        ]
    )
    for p in details["papers"]:
        c = job["cards"].get(p["key"])
        if c:
            sheet.append(
                [
                    p["rank"],
                    p["title"],
                    c["title_zh"],
                    p.get("journal"),
                    p.get("year"),
                    p.get("score"),
                    p.get("ai_score"),
                    *[
                        c[k]
                        for k in (
                            "topic",
                            "summary",
                            "problem",
                            "method",
                            "findings",
                            "insight",
                            "limits",
                            "focus_answer",
                        )
                    ],
                    p.get("doi"),
                    p.get("abstract_source"),
                ]
            )
    sheet.auto_filter.ref = sheet.dimensions
    meta = book.create_sheet("整体归纳")
    meta.append(["栏目", "内容", "文献编号"])
    meta.append(["检索主题", details["item"]["query"]])
    meta.append(["统读要求", job["focus"]])
    meta.append(["模型", job["model"]])
    for r in job["overview"]:
        meta.append([r["section"], r["text"], ", ".join(map(str, r["ranks"]))])
    for ws, widths in [
        (sheet, [8, 48, 36, 22, 9, 10, 10, 18, 48, 32, 35, 44, 36, 32, 38, 32, 22]),
        (meta, [22, 86, 26]),
    ]:
        ws.freeze_panes = "B2"
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        for row in ws:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                if cell.row == 1:
                    cell.font = Font(color="FFFFFF", bold=True)
                    cell.fill = PatternFill("solid", fgColor="11615E")
    buf = io.BytesIO()
    book.save(buf)
    return dict(ok=True, file=base64.b64encode(buf.getvalue()).decode())
