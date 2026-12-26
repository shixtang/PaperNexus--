"""DOI enrichment independent of ranking, scoring, publication and Zotero."""

from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
import logging
from pathlib import Path
import queue
import re
import sqlite3
import threading
import time

from bs4 import BeautifulSoup
import requests

from core import explore_ai, explore_identity

log = logging.getLogger(__name__)
RETRACTED = "OpenAlex 已撤稿"
ABSTRACT_TABLE = """CREATE TABLE IF NOT EXISTS explore_abstracts(
    key TEXT PRIMARY KEY, original TEXT NOT NULL, source TEXT, url TEXT,
    fetched TEXT, errors TEXT NOT NULL)"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS explore_abstracts(
    key TEXT PRIMARY KEY, original TEXT NOT NULL, source TEXT, url TEXT,
    fetched TEXT, errors TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS explore_abstract_translations(
    key TEXT, digest TEXT, translated TEXT NOT NULL, model TEXT, created TEXT,
    PRIMARY KEY(key,digest));
"""


def now():
    return datetime.now().isoformat(timespec="seconds")


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def europe_pmc(dois):
    # Only public identifiers, never search text, private notes, or API credentials.
    ids = [d for d in dois if re.fullmatch(r"10\.\d{4,9}/[-a-z0-9._;()/]+", d)]
    if not ids:
        return {}
    response = requests.get(
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        params={
            "format": "json",
            "resultType": "core",
            "pageSize": 100,
            "query": " OR ".join(f'DOI:"{doi}"' for doi in ids),
        },
        timeout=12,
    )
    response.raise_for_status()
    out = {}
    for r in response.json()["resultList"]["result"]:
        doi = (r.get("doi") or "").lower()
        if doi not in ids or not r.get("abstractText") or r.get("isRetracted") == "Y":
            continue
        soup = BeautifulSoup(r["abstractText"], "html.parser")
        for heading in soup.select("h4, h3, p"):
            heading.insert_before("\n")
            heading.insert_after("\n")
        abstract = soup.get_text().strip()
        if abstract:
            out[doi] = dict(
                abstract=abstract,
                abstract_source="Europe PMC",
                abstract_url=f"https://europepmc.org/article/{r['source']}/{r['id']}",
            )
    return out


def preload(db, keys):
    originals, translations = {}, {}
    for i in range(0, len(keys), 500):
        chunk = keys[i:i+500]
        where = " WHERE key IN (" + ",".join("?" for _ in chunk) + ")"
        for r in db.execute("SELECT * FROM explore_abstracts" + where, chunk):
            originals[r["key"]] = r
        for r in db.execute("SELECT * FROM explore_abstract_translations" + where, chunk):
            translations[r["key"], r["digest"]] = r
    return originals, translations


def enrich(db, paper, created, *, preloaded=None):
    key = paper["key"]
    original = (paper.get("abstract") or "").strip()
    cached = preloaded[0].get(key) if preloaded is not None else db.execute(
        "SELECT * FROM explore_abstracts WHERE key=?", (key,)
    ).fetchone()
    if not original and cached:
        original = cached["original"]
        paper.update(
            abstract_source=cached["source"],
            abstract_url=cached["url"],
            abstract_date=cached["fetched"],
            abstract_errors=json.loads(cached["errors"]),
        )
    if original:
        paper["abstract"] = original
        paper.setdefault(
            "abstract_source", "原检索记录 · " + " / ".join(paper.get("sources", []))
        )
        paper.setdefault("abstract_date", created)
        paper.setdefault("abstract_url", paper.get("url") or "")
        t = preloaded[1].get((key, digest(original))) if preloaded is not None else db.execute(
            "SELECT * FROM explore_abstract_translations WHERE key=? AND digest=?",
            (key, digest(original)),
        ).fetchone()
        if t:
            paper.update(
                abstract_zh=t["translated"],
                abstract_model=t["model"],
                abstract_zh_date=t["created"],
            )
    else:
        paper["abstract"] = ""
        if not paper.get("doi"):
            paper["abstract_errors"] = ["缺少 DOI，无法精确补查"]


def translate(connection, config, papers):
    results = []
    failures = []
    for p in papers:
        if not p.get("abstract"):
            failures.append("缺少原文摘要")
            continue
        if not p.get("abstract_zh"):
            try:
                text = explore_ai.translate_abstract(config, p)
            except (RuntimeError, ValueError) as exc:
                failures.append(str(exc))
                break
            with connection() as db:
                db.execute(
                    "INSERT OR IGNORE INTO explore_abstract_translations VALUES(?,?,?,?,?)",
                    (
                        p["key"],
                        digest(p["abstract"]),
                        text,
                        explore_ai.model_name(config),
                        now(),
                    ),
                )
                enrich(db, p, "")
        results.append(
            {
                k: p.get(k)
                for k in ("key", "abstract_zh", "abstract_model", "abstract_zh_date")
            }
        )
    if not results:
        raise ValueError(failures[0])
    message = f"已取得 {len(results)} 篇译文"
    if failures:
        message += "，部分未完成：" + failures[0]
    return dict(ok=True, translations=results, message=message)


def _canonical_doi(value):
    from core import abstract_sources

    try:
        return abstract_sources._doi(value)
    except Exception:
        return ""


def _new_entry(**extra):
    entry = dict(
        abstract="", abstract_source="", abstract_url="", oa_pdf="", errors=[]
    )
    for key, value in extra.items():
        if key == "errors":
            entry["errors"] = [str(err) for err in (value or []) if str(err)]
        else:
            entry[key] = value
    return entry


def _has_retracted(errors):
    return any("撤稿" in str(err) for err in (errors or []))


def _extend_errors(entry, errors):
    target = entry.setdefault("errors", [])
    for err in errors or []:
        text = str(err)
        if text and text not in target:
            target.append(text)


def _merge_entry(entry, incoming):
    from core import abstract_sources

    if not isinstance(incoming, dict):
        return
    text = str(incoming.get("abstract") or "").strip()
    if text and abstract_sources._is_better_abstract(text, entry.get("abstract")):
        entry["abstract"] = text
        entry["abstract_source"] = str(incoming.get("abstract_source") or "").strip()
        entry["abstract_url"] = str(incoming.get("abstract_url") or "").strip()
    if incoming.get("oa_pdf") and not entry.get("oa_pdf"):
        entry["oa_pdf"] = str(incoming.get("oa_pdf") or "")
    _extend_errors(entry, incoming.get("errors"))


def read_cached(db, dois):
    """Read local successful abstracts (and retraction markers) by DOI."""
    out = {}
    ids = []
    for value in dois or []:
        doi = _canonical_doi(value) or str(value or "").strip().lower()
        if doi and doi not in ids:
            ids.append(doi)
    if not ids:
        return out
    for start in range(0, len(ids), 400):
        chunk = ids[start : start + 400]
        marks = ",".join("?" for _ in chunk)
        try:
            rows = db.execute(
                f"""SELECT key, original, source, url, fetched, errors
                FROM explore_abstracts WHERE key COLLATE NOCASE IN ({marks})""",
                chunk,
            ).fetchall()
        except (sqlite3.Error, AttributeError, TypeError):
            continue
        for row in rows:
            try:
                key = str(row[0] or "").strip().lower()
                if not key:
                    continue
                try:
                    errors = json.loads(row[5] or "[]")
                except (TypeError, ValueError):
                    errors = []
                if not isinstance(errors, list):
                    errors = []
                entry = _new_entry(
                    abstract=str(row[1] or "").strip(),
                    abstract_source=str(row[2] or ""),
                    abstract_url=str(row[3] or ""),
                    abstract_date=str(row[4] or ""),
                    errors=errors,
                )
            except (IndexError, TypeError, ValueError):
                continue
            previous = out.get(key)
            if previous is None or (
                entry.get("abstract") and not previous.get("abstract")
            ):
                out[key] = entry
        # A similar-paper search may have received the abstract in its initial
        # response. Such records never went through the recovery cache.
        missing = {k for k in chunk if not _has_retracted(out.get(k, {}).get("errors"))
                   and (not out.get(k, {}).get("abstract") or
                        out[k].get("abstract_source", "").startswith("OpenAIRE"))}
        if not missing:
            continue
        try:
            hits = db.execute(
                f"SELECT key,paper FROM explore_hits WHERE key IN ({marks}) ORDER BY eid DESC,version DESC",
                chunk,
            )
            for key, raw in hits:
                if key not in missing:
                    continue
                try:
                    paper = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                if not isinstance(paper, dict) or _canonical_doi(paper.get("doi")) != key:
                    continue
                text = str(paper.get("abstract") or "").strip()
                source = str(paper.get("abstract_source") or "历史检索记录")
                if not text or source.startswith("OpenAIRE") or explore_identity.excluded(paper):
                    continue
                out[key] = _new_entry(abstract=text, abstract_source=source,
                                      abstract_url=paper.get("abstract_url") or "")
                missing.remove(key)
                if not missing:
                    break
        except sqlite3.OperationalError:
            # Standalone metadata callers may only have the abstract cache.
            pass
    return out


def read_cached_from_path(db_path, dois):
    if not db_path:
        return {}
    try:
        path = Path(str(db_path))
        if not path.is_file():
            return {}
        with closing(sqlite3.connect(str(path), timeout=5)) as db:
            return read_cached(db, dois)
    except (sqlite3.Error, OSError, TypeError, ValueError):
        return {}


def save_cached_from_path(db_path, doi, entry):
    key = _canonical_doi(doi)
    if not key or not db_path or not isinstance(entry, dict):
        return False
    try:
        path = Path(str(db_path))
        if not path.is_file():
            return False
        text = str(entry.get("abstract") or "").strip()
        errors = (
            []
            if text
            else [
                str(err) for err in (entry.get("errors") or []) if str(err).strip()
            ]
            or ["所查来源未提供可核验摘要"]
        )
        with closing(sqlite3.connect(str(path), timeout=5)) as db:
            with db:
                db.execute(ABSTRACT_TABLE)
                db.execute(
                    """INSERT INTO explore_abstracts(key,original,source,url,fetched,errors)
                    VALUES(?,?,?,?,?,?)
                    ON CONFLICT(key) DO UPDATE SET original=excluded.original,
                    source=excluded.source,url=excluded.url,fetched=excluded.fetched,
                    errors=excluded.errors
                    WHERE explore_abstracts.original=''
                       OR ((explore_abstracts.original LIKE '%...'
                            OR explore_abstracts.original LIKE '%…')
                           AND excluded.original<>'')""",
                    (
                        key,
                        text,
                        str(entry.get("abstract_source") or ""),
                        str(entry.get("abstract_url") or ""),
                        now(),
                        json.dumps(errors, ensure_ascii=False),
                    ),
                )
        return True
    except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
        log.warning("摘要缓存写入失败 (%s)", type(exc).__name__)
        return False


def resolve_abstracts(
    papers,
    config,
    *,
    cache=None,
    on_result=None,
    active=None,
    cancel=None,
    deadline=None,
    web_workers=3,
    batch_size=20,
    on_stage=None,
):
    """Shared multi-source abstract recovery for AbstractJobs and the agent.

    Existing abstracts, attachments/notices and cached local successes are
    never re-queried. Sources run in order: local cache, abstract_sources,
    Europe PMC, OpenAIRE (description), then publisher pages/OA PDFs.
    """
    from core import abstract_sources, abstract_web

    cache = cache if isinstance(cache, dict) else {}
    results = {}
    state = {"stopped": False, "timed_out": False, "cancelled": False}

    def stopped():
        if state["stopped"]:
            return True
        if cancel is not None and cancel.is_set():
            state["cancelled"] = True
            state["stopped"] = True
            return True
        if deadline is not None:
            try:
                if time.monotonic() >= deadline:
                    state["timed_out"] = True
                    state["stopped"] = True
                    return True
            except (TypeError, ValueError):
                pass
        if active is not None:
            try:
                ok = active()
            except Exception:
                ok = False
            if not ok:
                state["cancelled"] = True
                state["stopped"] = True
                return True
        return False

    def stage(name):
        if on_stage is not None:
            try:
                on_stage(name)
            except Exception:
                pass

    by_doi = {}
    existing_by_doi = {}
    for paper in papers or []:
        if not isinstance(paper, dict):
            continue
        existing = str(paper.get("abstract") or "").strip()
        if existing and not abstract_sources._clearly_truncated(existing):
            continue
        if explore_identity.excluded(paper):
            continue
        doi = abstract_sources._doi(paper.get("doi"))
        if not doi:
            continue
        by_doi.setdefault(doi, []).append(paper)
        if existing:
            existing_by_doi.setdefault(doi, existing)

    entries = {}

    def finish(doi, entry):
        results[doi] = entry
        for paper in by_doi.get(doi, []):
            if on_result is None:
                continue
            try:
                on_result(paper, entry)
            except Exception as exc:
                log.warning("摘要补查结果处理失败 (%s)", type(exc).__name__)
        entries.pop(doi, None)

    if stopped():
        return dict(
            results=results,
            stopped=True,
            timed_out=state["timed_out"],
            cancelled=state["cancelled"],
        )

    for doi, plist in by_doi.items():
        if any(p.get("is_retracted") or p.get("retracted") is True for p in plist):
            finish(doi, _new_entry(errors=[RETRACTED]))
            continue
        cached = cache.get(doi)
        if not isinstance(cached, dict):
            cached = cache.get(doi.lower())
        seed = existing_by_doi.get(doi, "")
        if isinstance(cached, dict):
            cached_text = str(cached.get("abstract") or "").strip()
            if cached_text and not abstract_sources._clearly_truncated(cached_text):
                finish(
                    doi,
                    _new_entry(
                        abstract=cached_text,
                        abstract_source=str(cached.get("abstract_source") or ""),
                        abstract_url=str(cached.get("abstract_url") or ""),
                        abstract_date=str(
                            cached.get("abstract_date")
                            or cached.get("fetched")
                            or ""
                        ),
                        errors=[
                            str(err) for err in (cached.get("errors") or []) if err
                        ],
                    ),
                )
                continue
            if _has_retracted(cached.get("errors")):
                finish(doi, _new_entry(errors=[RETRACTED]))
                continue
            if cached_text and abstract_sources._is_better_abstract(cached_text, seed):
                seed = cached_text
        entries[doi] = _new_entry(abstract=seed)

    pending_dois = list(entries)
    if not pending_dois:
        return dict(
            results=results,
            stopped=False,
            timed_out=False,
            cancelled=False,
        )
    if stopped():
        return dict(
            results=results,
            stopped=True,
            timed_out=state["timed_out"],
            cancelled=state["cancelled"],
        )

    stage("metadata")
    size = max(1, int(batch_size or 20))
    for start in range(0, len(pending_dois), size):
        if stopped():
            break
        batch = [
            doi for doi in pending_dois[start : start + size] if doi in entries
        ]
        if not batch:
            continue
        payload = [
            dict(
                doi=doi,
                title=str(by_doi[doi][0].get("title") or ""),
                abstract="",
            )
            for doi in batch
        ]
        failed = False
        found = None
        try:
            found = abstract_sources.lookup(payload, config)
        except Exception as exc:
            log.warning("摘要数据库查询失败 (%s)", type(exc).__name__)
            failed = True
        normalized = {}
        if isinstance(found, dict):
            for key, value in found.items():
                if not isinstance(key, str) or not isinstance(value, dict):
                    continue
                doi = abstract_sources._doi(key) or key.strip().lower()
                if doi:
                    normalized[doi] = value
        elif not failed:
            failed = True
        if failed:
            for doi in batch:
                if doi in entries:
                    _extend_errors(entries[doi], ["元数据服务暂不可用"])
        for doi in batch:
            if doi in entries and doi in normalized:
                _merge_entry(entries[doi], normalized[doi])
        for doi in batch:
            entry = entries.get(doi)
            if entry and (
                _has_retracted(entry.get("errors"))
                or (
                    str(entry.get("abstract") or "").strip()
                    and not abstract_sources._clearly_truncated(entry["abstract"])
                )
            ):
                finish(doi, entry)
        if stopped():
            break

    for name, fetch, chunk_size in (
        ("Europe PMC", europe_pmc, 20),
        ("OpenAIRE", openaire, 10),
    ):
        if state["stopped"]:
            break
        stage(name)
        remaining = [doi for doi in pending_dois if doi in entries]
        for pos in range(0, len(remaining), chunk_size):
            if stopped():
                break
            chunk = [
                doi
                for doi in remaining[pos : pos + chunk_size]
                if doi in entries
            ]
            if not chunk:
                continue
            failed = False
            raw = None
            try:
                raw = fetch(chunk)
                if not isinstance(raw, dict):
                    failed = True
            except Exception as exc:
                log.warning("%s 查询失败 (%s)", name, type(exc).__name__)
                failed = True
            normalized = {}
            if isinstance(raw, dict):
                for key, value in raw.items():
                    if not isinstance(key, str) or not isinstance(value, dict):
                        continue
                    doi = abstract_sources._doi(key) or key.strip().lower()
                    if doi:
                        normalized[doi] = value
            if failed:
                for doi in chunk:
                    if doi in entries:
                        _extend_errors(entries[doi], [f"{name} 请求失败"])
            for doi in chunk:
                hit = normalized.get(doi)
                if hit is None or doi not in entries:
                    continue
                text = str(hit.get("abstract") or "").strip()
                if text:
                    source = str(hit.get("abstract_source") or "").strip()
                    if name == "OpenAIRE":
                        if not source or source == "OpenAIRE" or "文献描述" not in source:
                            source = "OpenAIRE · 文献描述"
                    elif not source:
                        source = name
                    hit = dict(hit, abstract_source=source)
                _merge_entry(entries[doi], hit)
            for doi in chunk:
                entry = entries.get(doi)
                if entry and (
                    _has_retracted(entry.get("errors"))
                    or (
                        str(entry.get("abstract") or "").strip()
                        and not abstract_sources._clearly_truncated(entry["abstract"])
                    )
                ):
                    finish(doi, entry)
            if stopped():
                break

    web_dois = [doi for doi in pending_dois if doi in entries]
    if web_dois and not stopped():
        stage("web")
        task_queue = queue.Queue()
        result_queue = queue.Queue()
        for doi in web_dois:
            task_queue.put(
                (
                    doi,
                    by_doi[doi][0],
                    str(entries[doi].get("oa_pdf") or ""),
                )
            )

        def web_worker():
            while True:
                item = task_queue.get()
                if item is None:
                    return
                if stopped():
                    return
                doi, paper, oa_pdf = item
                try:
                    result = abstract_web.lookup(paper, oa_pdf)
                except Exception:
                    result = {"errors": ["网页或 PDF 暂不可用"]}
                if not isinstance(result, dict):
                    result = {"errors": ["网页或 PDF 暂不可用"]}
                result_queue.put((doi, result))

        worker_count = min(
            max(1, int(web_workers or 1)),
            len(web_dois),
        )
        workers = [
            threading.Thread(target=web_worker, daemon=True)
            for _ in range(worker_count)
        ]
        for worker in workers:
            worker.start()
        completed = 0
        try:
            while completed < len(web_dois):
                if stopped():
                    break
                timeout = None
                if deadline is not None:
                    try:
                        timeout = max(0.0, deadline - time.monotonic())
                    except (TypeError, ValueError):
                        timeout = None
                    if timeout is not None and timeout <= 0:
                        stopped()
                        break
                try:
                    doi, web = result_queue.get(timeout=min(0.5, timeout) if timeout is not None else 0.5)
                except queue.Empty:
                    continue
                completed += 1
                entry = entries.get(doi)
                if not entry:
                    continue
                _merge_entry(entry, web)
                finish(doi, entry)
        finally:
            # Daemon workers never block process exit. Sentinels let normal
            # completion stop idle workers; after cancellation workers check
            # stopped() before touching any queued DOI and exit without network.
            for _ in workers:
                task_queue.put(None)

    # Only finalize still-pending entries on normal completion (not when
    # cancelled/timed out), so truncated abstracts are preserved without
    # marking un-queried entries as failed.
    if not state["stopped"]:
        for doi in list(entries):
            finish(doi, entries[doi])

    return dict(
        results=results,
        stopped=state["stopped"],
        timed_out=state["timed_out"],
        cancelled=state["cancelled"],
    )


class AbstractJobs:
    def __init__(self, owner):
        self.owner = owner
        self.lock = threading.Lock()
        self.jobs = {}
        self.queue = threading.Semaphore(2)

    def status(self, eid, version):
        with self.lock:
            return dict(self.jobs.get((eid, version), {}))

    def start(self, eid, version, papers, config):
        from core import abstract_sources

        pending = [
            p
            for p in papers
            if (
                not str(p.get("abstract") or "").strip()
                or abstract_sources._clearly_truncated(p.get("abstract"))
            )
            and p.get("doi")
            and not explore_identity.excluded(p)
        ]
        if not pending:
            return dict(ok=True, message="没有可按 DOI 补查的缺失摘要")
        job_id = (eid, version)
        with self.lock:
            if self.jobs.get(job_id, {}).get("running"):
                raise ValueError("该版本正在补查，请等待完成")
            job = self.jobs[job_id] = dict(
                running=True, total=len(pending), done=0, found=0, message="等待补查",
                keys=[p.get("key") or p["doi"] for p in pending],
            )
            old = [k for k, v in self.jobs.items() if not v["running"]]
            for k in old[:-50]:
                del self.jobs[k]
        threading.Thread(
            target=self._run, args=(job_id, job, pending, config), daemon=True
        ).start()
        return dict(ok=True, message="已开始补查摘要")

    def _active(self, job_id):
        if self.owner.stopped.is_set() or self.owner.ctx.config.get("web", {}).get(
            "readonly"
        ):
            return False
        with self.owner.connection() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM explore_versions WHERE eid=? AND version=?", job_id
                ).fetchone()
            )

    def _save(self, job, p, entry):
        text = (entry.get("abstract") or "").strip()
        errors = [] if text else entry.get("errors") or ["所查来源未提供可核验摘要"]
        key = p.get("key") or _canonical_doi(p.get("doi"))
        with self.owner.connection() as db:
            db.execute(
                """INSERT INTO explore_abstracts VALUES(?,?,?,?,?,?)
                ON CONFLICT(key) DO UPDATE SET original=excluded.original, source=excluded.source,
                url=excluded.url, fetched=excluded.fetched, errors=excluded.errors
                WHERE explore_abstracts.original=''
                   OR ((explore_abstracts.original LIKE '%...'
                        OR explore_abstracts.original LIKE '%…')
                       AND excluded.original<>'')""",
                (
                    key,
                    text,
                    entry.get("abstract_source", ""),
                    entry.get("abstract_url", ""),
                    now(),
                    json.dumps(errors, ensure_ascii=False),
                ),
            )
        with self.lock:
            job["done"] += 1
            job["found"] += int(bool(text))

    def _run(self, job_id, job, papers, config):
        message = "补查已中止，可重试"
        try:
            with self.queue:
                dois = []
                for paper in papers:
                    doi = _canonical_doi(paper.get("doi"))
                    if doi and doi not in dois:
                        dois.append(doi)
                with self.owner.connection() as db:
                    cache = read_cached(db, dois)

                def on_stage(name):
                    with self.lock:
                        job["message"] = (
                            "正在核对出版页面及开放 PDF"
                            if name == "web"
                            else "正在按 DOI 查询文献数据库"
                        )

                outcome = resolve_abstracts(
                    papers,
                    config,
                    cache=cache,
                    on_result=lambda paper, entry: self._save(job, paper, entry),
                    active=lambda: self._active(job_id),
                    on_stage=on_stage,
                    web_workers=3,
                )
                if outcome.get("stopped"):
                    return
                message = f"补回 {job['found']} 篇，仍缺 {job['total']-job['found']} 篇"
        except Exception as exc:
            log.warning("摘要补查未完成 (%s)", type(exc).__name__)
        finally:
            with self.lock:
                job.update(running=False, message=message)


def openaire(dois):
    """Accept only unambiguous DOI matches, excluding merged preprint records."""
    ids = [d for d in dois if re.fullmatch(r"10\.\d{4,9}/[-a-z0-9._;()/]+", d)]
    if not ids:
        return {}
    url = "https://api.openaire.eu/search/publications"
    response = requests.get(
        url, params={"doi": ",".join(ids), "format": "json", "size": 20}, timeout=15
    )
    response.raise_for_status()
    records = response.json()["response"].get("results") or {}

    def many(value):
        return value if isinstance(value, list) else [value] if value else []

    out = {}
    for row in many(records.get("result")):
        data = row["metadata"]["oaf:entity"]["oaf:result"]
        pids = {
            p["$"].lower() for p in many(data.get("pid")) if p.get("@classid") == "doi"
        }
        if len(pids) != 1 or not pids.intersection(ids):
            continue
        doi = pids.pop()
        for description in many(data.get("description")):
            value = BeautifulSoup(description.get("$") or "", "html.parser").get_text(
                " ", strip=True
            )
            if (
                len(value) < 200
                or value.endswith(("...", "…"))
                or re.match(
                    r"^(?:funding|copyright|supplementary|this dataset|acknowledg)",
                    value,
                    re.I,
                )
            ):
                continue
            out[doi] = dict(
                abstract=value,
                abstract_source="OpenAIRE · 文献描述",
                abstract_url=f"{url}?doi={doi}&format=json",
            )
            break
    return out
