"""Pure admission and deterministic processing queue policy."""
from __future__ import annotations
from datetime import datetime, date, timezone, timedelta
from zoneinfo import ZoneInfo
from collections import defaultdict
from typing import Any
from local_priority import rank_candidates, semantic_matches

DEFAULT_TIMEZONE = "Asia/Shanghai"
_QUEUE_STATUSES = {"eligible", "queued", "processing", "failed"}
_LOCAL_PRIORITY_MIN = 0.25

def _tz(config=None, timezone_name=None):
    name = timezone_name or (config or {}).get("scheduler", {}).get("timezone", DEFAULT_TIMEZONE)
    try: return ZoneInfo(name or DEFAULT_TIMEZONE)
    except Exception as exc: raise ValueError(f"invalid timezone: {name}") from exc

def _publication(value, tz):
    if value is None or str(value).strip() == "": return None
    text = str(value).strip()
    if len(text) in (4, 7): return "partial"
    try:
        if len(text) == 10: return date.fromisoformat(text)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None: dt = dt.replace(tzinfo=tz)
        return dt.astimezone(tz).date()
    except (ValueError, TypeError): return "invalid"


def task_status_and_error(stats):
    """由运行统计计算任务状态与面向用户的可读错误摘要。

    状态口径：failed = 日报失败 / 批次熔断 / 全部评分尝试失败；
    partial = 存在真实步骤失败（评分、解读、来源、库写入、投递或日报部分失败）；
    success = 其余情况，包括"来源达到单源条数上限"这类常态截断（下轮续采）。
    错误摘要给出可操作的失败类型与样例，不再落到无信息的兜底文案。
    """
    stats = stats or {}
    hard_failure = bool(
        stats.get("digest_overall_status") == "failed"
        or stats.get("score_abort_error")
        or (stats.get("score_attempted", 0) > 0
            and stats.get("scored_ok", 0) == 0 and stats.get("profile_scored", 0) == 0
            and stats.get("scored_failed", 0) >= stats.get("score_attempted", 0))
    )
    push_results = stats.get("push_results") or {}
    push_failed = any(not bool(v) for v in push_results.values())
    partial = bool(not hard_failure and (
        stats.get("db_errors") or stats.get("scored_failed") or stats.get("profile_failed")
        or stats.get("analyzed_failed") or stats.get("source_failed")
        or push_failed or stats.get("digest_overall_status") == "partial"
    ))
    status = "failed" if hard_failure else "partial" if partial else "success"
    error_msg = ""
    if status != "success":
        reasons = []
        if stats.get("profile_failed"):
            reasons.append(f"主题评分失败 {stats['profile_failed']} 项")
        if stats.get("score_abort_error"):
            reasons.append(str(stats["score_abort_error"]))
        if stats.get("score_errors"):
            summaries = []
            for kind, detail in stats["score_errors"].items():
                count = detail.get("count", 0) if isinstance(detail, dict) else detail
                samples = detail.get("samples", []) if isinstance(detail, dict) else []
                sample_text = f"（如：{'；'.join(samples)}）" if samples else ""
                summaries.append(f"{kind}×{count}{sample_text}")
            reasons.append("；".join(summaries))
        if stats.get("source_failed"):
            failed_sources = [s for s in stats.get("sources", []) if not s.get("success")]
            names = [s.get("name") or f"来源#{s.get('source_id')}" for s in failed_sources][:3]
            reasons.append(f"来源抓取失败×{stats['source_failed']}（如：{'；'.join(names)}）")
        if stats.get("source_incomplete"):
            incomplete = [s for s in stats.get("sources", [])
                          if s.get("success") and not s.get("complete")]
            names = [s.get("name") or f"来源#{s.get('source_id')}" for s in incomplete][:3]
            reasons.append(
                f"来源未抓全×{stats['source_incomplete']}"
                f"（如：{'；'.join(names)}，窗口内条目可能超过单源上限，下轮自动续采）")
        if stats.get("db_errors"):
            reasons.append(f"数据库写入失败×{stats['db_errors']}")
        if stats.get("analyzed_failed"):
            reasons.append(f"解读失败×{stats['analyzed_failed']}")
        if stats.get("scored_failed") and not stats.get("score_errors"):
            reasons.append(f"评分失败×{stats['scored_failed']}")
        if push_failed:
            reasons.append("部分渠道投递失败")
        reasons.extend(str(e.get("message", "日报失败"))
                       for e in stats.get("digest_errors", []))
        error_msg = "；".join(str(r) for r in reasons if r) or "任务部分步骤失败"
    return status, error_msg

def admission_decision(article, run_date, config=None):
    cfg=config or {}; tz=_tz(cfg); target=date.fromisoformat(str(run_date)) if not isinstance(run_date,date) else run_date
    days=int(cfg.get("fetcher",{}).get("date_filter_days",cfg.get("scheduler",{}).get("days",3)))
    if days<1: raise ValueError("days must be >= 1")
    start=target-timedelta(days=days-1); end=target
    source=article.get("date_source") or article.get("pub_date_source") or "unknown"
    raw=article.get("pub_date") or article.get("published_at") or article.get("date")
    pub=_publication(raw,tz)
    base={"date_source":source,"window_start":start.isoformat(),"window_end":end.isoformat()}
    if raw is None or str(raw).strip()=="" or pub=="partial": return {**base,"decision":"needs_date","reason":"missing_or_partial_date","publication_date":None}
    if pub=="invalid": return {**base,"decision":"invalid_date","reason":"invalid_date","publication_date":None}
    base["publication_date"]=pub.isoformat()
    if pub>end: return {**base,"decision":"invalid_date","reason":"future_date"}
    if pub<start: return {**base,"decision":"outside_window","reason":"outside_window"}
    return {**base,"decision":"eligible","reason":"within_window"}

def validate_budget(config=None, trial=False):
    p=(config or {}).get("processing",{})
    key="trial_max_score_articles" if trial else "max_score_articles_per_run"
    default=30 if trial else 100; value=p.get(key,default)
    if isinstance(value, bool) or isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{key} must be a positive integer")
    try: value=int(value)
    except (TypeError,ValueError): raise ValueError(f"{key} must be a positive integer")
    if value<1: raise ValueError(f"{key} must be a positive integer")
    return value

ABSTRACT_RESCORE_ERROR = "abstract_rescore_failed: "


def is_manual_score(article):
    return (article.get("score_model") == "manual" or article.get("score_basis") == "manual"
            or article.get("discovered_via") == "manual")


def needs_abstract_rescore(article):
    return (not is_manual_score(article)
            and article.get("score_status") in ("ok", "success")
            and article.get("score_basis") == "title"
            and bool(str(article.get("abstract") or "").strip()))


def is_score_retry(article):
    return (article.get("score_status") == "failed"
            or str(article.get("score_error") or "").startswith(ABSTRACT_RESCORE_ERROR))


def scoring_candidates(articles, run_date, config=None):
    eligible = []
    for article in articles:
        if is_manual_score(article):
            continue
        if article.get("processing_status") not in (None, "", "unreviewed", "eligible"):
            continue
        rescore = needs_abstract_rescore(article)
        if not rescore and (article.get("score_status") in ("ok", "success") or article.get("processed")):
            continue
        row = dict(article)
        # Already-admitted unscored backlog may drain after its original date window;
        # a successful title score only reopens while the paper is still current.
        if rescore or row.get("processing_status") != "eligible":
            decision = admission_decision(row, run_date, config)
            if decision["decision"] != "eligible":
                continue
            row.update(processing_reason=decision["reason"], date_source=decision["date_source"])
        row["processing_status"] = "eligible"
        eligible.append(row)
    return eligible


def discovered_metadata_updates(existing, discovery):
    """Fill missing source metadata after an exact identity match; keep user fields intact."""
    if is_manual_score(existing):
        return {}
    updates = {}
    abstract = str(discovery.get("abstract") or "").strip()
    if not str(existing.get("abstract") or "").strip() and abstract:
        updates["abstract"] = abstract
    decision = discovery.get("_admission") or {}
    old_date = str(existing.get("pub_date") or "").strip()
    if (existing.get("processing_status") == "needs_date" and (not old_date or len(old_date) in (4, 7))
            and decision.get("decision") == "eligible" and decision.get("publication_date")
            and decision.get("date_source") not in (None, "", "unknown", "missing")):
        updates.update(pub_date=decision["publication_date"], date_source=decision["date_source"],
                       processing_status="eligible", processing_reason="source_date_completed")
    return updates


def _is_new_queue_row(row, run_date=None, new_ids=None):
    """Newly enqueued rows go before the old backlog.

    Callers that know the ids inserted in this run pass them explicitly so
    old backlog rows whose queued_at was just stamped are not misclassified.
    Tests and callers may also mark them with a queued_at date equal to the
    run date or leave queued_at blank.
    """
    aid = row.get("id")
    if new_ids is not None:
        return aid in new_ids
    queued = str(row.get("queued_at") or "").strip()
    if not queued:
        return True
    if run_date and queued[:10] == str(run_date)[:10]:
        return True
    return False


def validate_score_result(result, article=None, *, default_model="", default_prompt_version=""):
    """Normalize and strictly validate one direction's score payload.

    Missing or malformed fields raise ValueError instead of falling back to
    another direction's score.
    """
    if not isinstance(result, dict):
        raise ValueError("评分结果格式无效")
    if "score" not in result:
        raise ValueError("评分结果缺少 score")
    raw_score = result.get("score")
    if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
        raise ValueError(f"score 不是数值: {raw_score!r}")
    score = float(raw_score)
    if score != score or score in (float("inf"), float("-inf")):
        raise ValueError(f"score 非有限数值: {raw_score!r}")
    if not 0 <= score <= 10:
        raise ValueError(f"score 越界 (0-10): {score}")
    reason = result.get("reason", "")
    if reason is None:
        reason = ""
    if not isinstance(reason, str):
        raise ValueError("reason 不是字符串")
    matched = result.get("matched_topics", [])
    if matched is None:
        matched = []
    if not isinstance(matched, list):
        raise ValueError("matched_topics 不是列表")
    basis = result.get("basis")
    if basis not in ("abstract", "title"):
        has_abstract = bool(str((article or {}).get("abstract") or "").strip())
        basis = "abstract" if has_abstract else "title"
    model = result.get("model") or default_model or ""
    prompt_version = result.get("prompt_version") or default_prompt_version or None
    return {
        "score": round(score, 1),
        "reason": reason.strip()[:500],
        "matched_topics": [str(t) for t in matched if str(t).strip()][:10],
        "model": str(model),
        "basis": basis,
        "prompt_version": prompt_version,
    }


def _queue_bucket(articles, budget, state):
    groups = defaultdict(list)
    seen = set()
    rows = sorted(articles, key=lambda x: (x.get("queued_at") or x.get("created_at") or "", x.get("id", 0)))
    for row in rows:
        aid = row.get("id")
        if aid in seen:
            continue
        if row.get("processing_status") not in {"eligible", "queued", "processing", "failed"}:
            continue
        seen.add(aid)
        source = str(row.get("journal") or row.get("journal_id") or row.get("source_id")
                     or row.get("discovered_via") or "unknown")
        groups[source].append(row)
    out = []
    while groups and len(out) < budget:
        for source in sorted(list(groups)):
            if not groups[source]:
                del groups[source]
                continue
            row = groups[source].pop(0)
            retry = is_score_retry(row)
            if retry and state["failures"] >= state["failure_budget"]:
                continue
            if retry:
                state["failures"] += 1
            out.append(row)
            if len(out) >= budget:
                break
    return out


def _queue_row_key(row, scores, run_date, new_ids):
    aid = row.get("id")
    return (
        -float(scores.get(aid, 0.0)),
        0 if _is_new_queue_row(row, run_date, new_ids) else 1,
        str(row.get("queued_at") or row.get("created_at") or ""),
        str(aid),
    )


def build_queue(articles, config=None, budget=None, *, run_date=None, new_ids=None,
                research_topics=None, topics_by_id=None, use_vectors=False):
    budget = validate_budget(config, False) if budget is None else int(budget)
    if budget <= 0:
        return []
    rows = list({r["id"]: r for r in articles if r.get("processing_status") in _QUEUE_STATUSES}.values())
    if topics_by_id is not None:
        topic_map = topics_by_id
    elif research_topics is not None:
        topic_map = {row.get("id"): research_topics for row in rows}
    else:
        topics = (config or {}).get("research_topics") or []
        topic_map = {row.get("id"): topics for row in rows} if topics else {}
    semantic = semantic_matches(rows, topic_map) if use_vectors and topic_map else {}
    scores = rank_candidates(rows, topic_map, semantic_scores=semantic) if topic_map else {
        row.get("id"): 0.0 for row in rows}
    state = {"failures": 0, "failure_budget": max(1, budget // 4)}
    out = []
    selected_ids = set()
    priority_quota = max(1, (budget * 4) // 5)
    strong = [
        row for row in rows
        if row.get("processing_status") in _QUEUE_STATUSES
        and scores.get(row.get("id"), 0.0) >= _LOCAL_PRIORITY_MIN
    ]
    for row in sorted(strong, key=lambda r: _queue_row_key(r, scores, run_date, new_ids)):
        if len(out) >= priority_quota or len(out) >= budget:
            break
        aid = row.get("id")
        retry = is_score_retry(row)
        if retry and state["failures"] >= state["failure_budget"]:
            continue
        if retry:
            state["failures"] += 1
        out.append(row)
        selected_ids.add(aid)

    prioritized = set(selected_ids)
    remaining = [row for row in rows if row.get("id") not in selected_ids]
    ordinary = [row for row in remaining if scores.get(row.get("id"), 0.0) < _LOCAL_PRIORITY_MIN]
    extra = [row for row in remaining if scores.get(row.get("id"), 0.0) >= _LOCAL_PRIORITY_MIN]

    def _fill(candidates):
        if len(out) >= budget or not candidates:
            return
        new_candidates = [r for r in candidates if _is_new_queue_row(r, run_date, new_ids)]
        old_candidates = [r for r in candidates if not _is_new_queue_row(r, run_date, new_ids)]
        for bucket in (new_candidates, old_candidates):
            if len(out) < budget:
                out.extend(_queue_bucket(bucket, budget - len(out), state))

    _fill(ordinary)
    _fill(extra)
    for row in out:
        row["_local_priority"] = float(scores.get(row["id"], 0.0))
        row["_priority_slot"] = row["id"] in prioritized
        row["_vector_match"] = row["id"] in semantic
    return out


def _default_direction(article, config=None):
    cfg = config or {}
    return {
        "key": "default",
        "kind": "default",
        "profile_id": 0,
        "revision": 0,
        "name": "默认方向",
        "topics": list(cfg.get("research_topics") or []),
        "threshold": cfg.get("relevance_threshold", 5),
        "rescore": needs_abstract_rescore(article),
    }


def _profile_direction(profile, row):
    return {
        "key": f"profile:{profile['id']}",
        "kind": "profile",
        "profile_id": profile["id"],
        "revision": profile["revision"],
        "name": profile.get("name") or "",
        "topics": list(profile.get("topics") or []),
        "threshold": profile.get("threshold", 5),
        "rescore": bool(row.get("profile_rescore", row.get("score") is not None)),
    }


def build_score_plan(default_rows, profile_queues, *, budget, config, run_date, new_ids, use_vectors=True):
    """Select unique papers once, preserving each direction's eligibility and revision."""
    articles = {row["id"]: row for row in default_rows}
    directions = defaultdict(list)
    for row in default_rows:
        directions[row["id"]].append(_default_direction(row, config))
    for profile, pending in profile_queues:
        for row in pending:
            aid = row["id"]
            articles.setdefault(aid, row)
            directions[aid].append(_profile_direction(profile, row))
    topics_by_id = {
        aid: [direction.get("topics") or [] for direction in items]
        for aid, items in directions.items()
    }
    selected = build_queue(articles.values(), config, budget, run_date=run_date,
                           new_ids=new_ids, topics_by_id=topics_by_id, use_vectors=use_vectors)
    return [{"article": row, "directions": directions[row["id"]]} for row in selected], len(articles)
