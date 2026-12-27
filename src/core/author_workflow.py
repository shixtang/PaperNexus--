"""Short-lived, cancellable homepage jobs. Exploration writes stay in Explorer.create."""
import copy
import secrets
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from core import author_discovery, author_intent, author_metadata, author_profile as ap
from core import author_resolution
from integrations import openalex


class Resolution:
    def __init__(self, session, report, options):
        self.session, self.report, self.options = session, report, options
        self.assistance = {}
        self.uncertain = False
        self.warnings = []
        self.index = defaultdict(list)

    def identify(self, html, name, institution, department, ai, config):
        text, _ = ap._prepare_text(html)
        owner, school, college = author_resolution.page_owner(html, text)
        self.report(stage="extract", name=owner or name, institution=institution or school)
        if ai:
            self.report(stage="ai")
            try:
                self.assistance = author_resolution.assist(text, name, config)
            except author_metadata.Cancelled:
                raise
            except Exception:
                self.warnings.append("AI 辅助未完成，已继续使用本地解析。")
            suggestion = author_resolution._name(self.assistance.get("owner", ""))
            if suggestion and not owner:
                owner = suggestion
                self.uncertain = not name
            if suggestion and owner and not ap._name_matches(suggestion, author_discovery.name_variants(owner)):
                self.uncertain = True
                self.warnings.append("AI 提取的页面姓名与标题不一致，请核对。")
            if not school and not institution and self.assistance.get("institution"):
                school = self.assistance["institution"]
                self.uncertain = True
        self.session.check()
        if owner and author_intent.normalize_orcid(name):
            name = owner
        if owner and name and not ap._name_matches(name, author_discovery.name_variants(owner)):
            raise ValueError(f"官网显示的作者是「{owner}」，与输入姓名不一致。请核对姓名或更换链接。")
        if not name and not owner:
            raise ValueError("未能从主页标题或简介确定作者，请补充姓名后重试。")
        if school and institution and not author_discovery._any_alias_matches(
                author_intent.institution_aliases(institution), school):
            self.uncertain = True
            self.warnings.append("官网标注的学校与输入单位不同，请核对任职经历。")
        if not owner or not html:
            self.uncertain = True
        return name or owner, institution or school, department or college

    def extracted(self, profile, collector):
        profile["warnings"].extend(self.warnings)
        self.report(stage="verify", total=len(collector.items), name=profile["name"],
                    institution=profile["institution"], department=profile["department"])

    def _prefetch(self, aid):
        # Lookup is speculative. Only a completed identity decision may create an exploration.
        with author_metadata.use(self.session):
            try:
                works, _ = author_metadata.author_page(aid, prefetch=True, **self.options)
            except author_metadata.Cancelled:
                raise
            except Exception:
                return {}
            index = defaultdict(list)
            for work in works:
                if isinstance(work, dict) and work.get("doi") and work.get("authorships"):
                    index[ap._normalize_title(work.get("title") or work.get("display_name"))].append(work)
            return index

    def _verified_from_page(self, item, target):
        if item.get("doi") or item.get("ai_nomination"):
            return None
        records = self.index.get(ap._normalize_title(item.get("title")), [])
        if len(records) != 1:
            return None
        work = records[0]
        detail = ap._normalize_work(work)
        # Require independent bibliographic evidence, not just a shared title.
        locator = ap.citation_locator(item)
        if not locator or (detail["volume"], detail["first_page"]) != locator:
            return None
        verified = ap._verify_title_ref(item, [detail], target)
        if verified["status"] != "verified" or not verified["author_ids"]:
            return None
        self.session.remember("doi", verified["doi"], work)
        self.session.count("matched_from_page")
        return verified

    def resolve(self, items, profile, target, config, warnings, verify):
        def priority(item):
            raw = item.get("raw", "")
            lead = raw.split(",", 1)[0]
            first = any(v.lower() in lead.lower() for v in target["variants"] if len(v) > 3)
            return (bool(item.get("ai_nomination")), not item.get("doi"), not first,
                    not ap.citation_locator(item), -min(len(item.get("title", "")), 120))

        ordered = sorted(items, key=priority)
        results = {}
        future = None
        def publish():
            verified = [r for r in results.values() if r["status"] == "verified"]
            self.report(stage="verify", done=len(results), total=len(items), verified=len(verified),
                        preview=[{k: r[k] for k in ("title", "year", "doi")} for r in verified[:8]])

        # Process a bounded group before scheduling more requests. This allows
        # cancellation and a usable preview even for a 500-paper publication list.
        with ThreadPoolExecutor(max_workers=1) as pool:
            while ordered:
                self.session.check()
                size = 25 if ordered[0].get("doi") else 18
                batch, ordered = ordered[:size], ordered[size:]
                if future is not None and future.done():
                    self.index = future.result()
                remaining = []
                for item in batch:
                    ref = self._verified_from_page(item, target)
                    if ref:
                        results[item["order"]] = ref
                    else:
                        remaining.append(item)
                found = ap.verify_batch_titles(remaining, target)
                results.update(found)
                if found:
                    publish()
                pending = [r for r in remaining if r["order"] not in results]
                while True:
                    if (results and not future and not self.uncertain
                            and any(r["author_ids"] for r in results.values())):
                        partial = dict(profile, references=list(results.values()))
                        match = author_resolution.decision(partial, self.session)
                        if match["automatic"] and len(match["candidate"]["author_ids"]) == 1:
                            future = pool.submit(self._prefetch, match["candidate"]["id"])
                    if not pending:
                        break
                    self.session.check()
                    n = 25 if pending[0].get("doi") else (4 if not results else 6)
                    need, pending = pending[:n], pending[n:]
                    for item, result in zip(need, verify(need, target, config, warnings), strict=True):
                        results[item["order"]] = result
                    publish()
                publish()
        return [results[r["order"]] for r in items]


class Jobs:
    """Opaque handles with bounded capacity, lifetime and cooperative cancellation."""
    def __init__(self, explorer):
        self.owner = explorer
        self.store = author_metadata.MetadataStore()
        self.lock = threading.Lock()
        self.jobs = {}
        self.slots = threading.BoundedSemaphore(3)

    def start(self, payload, options, refresh):
        if not payload["fetch_homepage"] or not payload["homepage"]:
            raise ValueError("请填写公开的 HTTPS 教师主页。")
        if not self.slots.acquire(blocking=False):
            raise ValueError("已有多个官网任务，请稍后再试。")
        key = secrets.token_urlsafe(24)
        cancel = threading.Event()
        session = self.store.session(cancel, refresh)
        with self.lock:
            now = time.monotonic()
            stale = [k for k, j in self.jobs.items() if now - j["last"] > 900]
            for k in stale:
                self.jobs.pop(k)["cancel"].set()
            if len(self.jobs) >= 64:
                oldest = next((k for k, v in self.jobs.items() if v["data"]["status"] != "running"), None)
                if oldest:
                    self.jobs.pop(oldest)
            job = self.jobs[key] = {"last": now, "cancel": cancel, "session": session,
                                    "data": dict(status="running", stage="fetch", done=0, total=0)}
        def report(**updates):
            if self.owner.stopped.is_set() or time.monotonic() - job["last"] > 120:
                cancel.set()
            session.check()
            if updates.get("verified") and "first_result_ms" not in session.stats:
                session.count("first_result_ms", session.metrics()["elapsed_ms"])
            with self.lock:
                if not cancel.is_set():
                    job["data"].update(updates)

        config = copy.deepcopy(self.owner.ctx.config)
        def run():
            try:
                with author_metadata.use(session):
                    openalex.configure(config)
                    flow = Resolution(session, report, options)
                    profile = ap.build_profile(payload, config, workflow=flow)
                    session.check()
                    choice = author_resolution.decision(profile, session, uncertain=flow.uncertain)
                    if not choice["automatic"] and payload["profile_ai"] and flow.assistance:
                        report(stage="compare")
                        try:
                            choice["advice"] = author_resolution.explain_conflict(profile, config)
                        except author_metadata.Cancelled:
                            raise
                        except Exception:
                            choice["advice"] = "AI 比较未完成，请按下方代表作核对。"
                    session.check()
                    token = self.owner._issue_profile_token(profile, profile["name"])
                    report(status="ready", stage="complete", profile=profile, profile_token=token,
                           resolution=choice)
            except author_metadata.Cancelled:
                with self.lock:
                    job["data"]["status"] = "cancelled"
            except Exception as exc:
                with self.lock:
                    if not cancel.is_set():
                        job["data"].update(status="error", error=str(exc)[:240] if isinstance(exc, ValueError)
                                           else "官网核验中断，请重试或使用粘贴内容。")
            finally:
                self.slots.release()
        threading.Thread(target=run, name="author-homepage", daemon=True).start()
        return {"job_id": key}

    def poll(self, key, cancel=False):
        with self.lock:
            job = self.jobs.get(key) if isinstance(key, str) else None
            if not job or time.monotonic() - job["last"] > 900:
                raise ValueError("官网解析任务已过期，请重新开始。")
            job["last"] = time.monotonic()
            if cancel and job["data"]["status"] == "running":
                job["cancel"].set()
                job["data"]["status"] = "cancelled"
            result = copy.deepcopy(job["data"])
        return dict(result, metrics=job["session"].metrics())
