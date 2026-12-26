"""Import selected, saved exploration results into a Zotero user library."""
from collections import Counter
from html import escape
import re
import time

from integrations.zotero_client import (
    ZOTERO_KEY_RE,
    ZOTERO_LOCAL_API_BASE,
    ZoteroClient,
    ZoteroError,
    ZoteroLocalClient,
    ZoteroLocalUnavailable,
    file_existing_item,
    resolve_user_id_from_config,
)


def _client(config):
    return ZoteroClient({**config, "zotero": {**(config.get("zotero") or {}), "collection": ""}})


def _rows(zot):
    return [dict(key=d["key"],name=d["name"],parent=d.get("parentCollection") or "")
            for item in zot.everything(zot.collections()) for d in [item["data"]]]


def _collection_path(row, by_key):
    """Build a full human-readable path without mutating collection rows."""
    names = []
    seen = set()
    current = row
    while current and current.get("key") not in seen:
        names.insert(0, str(current.get("name") or ""))
        seen.add(current.get("key"))
        current = by_key.get(current.get("parent"))
    return " / ".join(part for part in names if part)


def _default_target(config, rows):
    """Read-only resolution of the configured default collection; never creates."""
    cfg = (config or {}).get("zotero") or {}
    raw = str(cfg.get("collection") or "").strip()
    base = dict(
        collection_key="",
        collection_name="",
        collection_parent="",
        path="",
        configured=raw,
        kind="library",
        status="ok",
        message="",
    )
    if not raw:
        base["message"] = "未配置默认分类。新条目进入未分类条目，已有条目保留原分类。"
        return base
    by_key = {row["key"]: row for row in rows}
    if ZOTERO_KEY_RE.fullmatch(raw):
        row = by_key.get(raw)
        if not row:
            return {
                **base,
                "collection_key": raw,
                "kind": "configured",
                "status": "missing",
                "message": "配置的默认分类已不存在，请重新选择目标分类。",
            }
        return {
            **base,
            "collection_key": row["key"],
            "collection_name": row["name"],
            "collection_parent": row["parent"],
            "path": _collection_path(row, by_key),
            "kind": "configured",
        }
    matches = [row for row in rows if row["name"] == raw]
    if len(matches) > 1:
        return {
            **base,
            "collection_name": raw,
            "kind": "configured",
            "status": "ambiguous",
            "message": "配置的默认分类名称对应多个同名分类，请选择具体分类。",
        }
    if matches:
        row = matches[0]
        return {
            **base,
            "collection_key": row["key"],
            "collection_name": row["name"],
            "collection_parent": row["parent"],
            "path": _collection_path(row, by_key),
            "kind": "configured",
        }
    return {
        **base,
        "collection_name": raw,
        "kind": "configured",
        "status": "missing",
        "message": "配置的默认分类不存在，请重新选择目标分类。",
    }


def _local_url(config, override=""):
    if override:
        return override
    cfg = (config or {}).get("zotero") or {}
    return str(cfg.get("local_api_url") or "").strip() or ZOTERO_LOCAL_API_BASE


def _desktop_hint(status, reason=""):
    if status == "synced":
        return ""
    if status == "pending":
        return "Zotero 本地 API 暂不支持外部直接触发同步；若长时间未出现，请在 Zotero 桌面端右上角点击同步按钮（无需重启），再点击「重新检测」。"
    if status == "timeout":
        return "Zotero 本地 API 暂不支持外部直接触发同步，请在 Zotero 桌面端右上角点击同步按钮（无需重启），再点击「重新检测」。正常同步延迟无需重复导入。若刚在桌面端删除，请先完成同步，再重新导入。"
    if reason == "account_mismatch":
        return "请检查 Zotero 桌面端登录账号是否与 DailyPaper 设置中的云端账号一致。云端记录已安全保存。"
    if reason == "disabled":
        return "请在 Zotero「设置 → 高级」开启「允许此计算机上的其他应用程序与 Zotero 通信」，然后点击「重新检测」。云端记录已安全保存。"
    return "未检测到本机运行中的 Zotero 桌面端（127.0.0.1:23119）。打开 Zotero 并完成同步后可点击「重新检测」；云端记录已安全保存。"


def desktop_status(config, *, user_id="", local_url="", timeout=1.5):
    """Best-effort read-only check of Zotero desktop local API reachability."""
    try:
        uid = str(user_id or "").strip() or resolve_user_id_from_config(config)
        info = ZoteroLocalClient(base_url=_local_url(config, local_url), timeout=timeout).probe_user(uid)
        return dict(
            reachable=True,
            status="ready",
            can_trigger_sync=False,
            server_id=info.get("server_id", ""),
            message="本机 Zotero 桌面端本地 API 已连接（导入后将自动核验同步状态）",
        )
    except ZoteroLocalUnavailable as exc:
        return dict(
            reachable=False,
            status="unavailable",
            reason=exc.reason,
            can_trigger_sync=False,
            message=str(exc),
            hint=_desktop_hint("unavailable", exc.reason),
        )
    except Exception:
        return dict(
            reachable=False,
            status="unavailable",
            reason="error",
            can_trigger_sync=False,
            message="暂无法核验本机 Zotero 桌面端状态，导入仍会保存至 Zotero 云端。",
            hint=_desktop_hint("unavailable", "error"),
        )


def list_collections(config):
    try:
        client = _client(config)
        rows = _rows(client.zot)
    except Exception:
        raise ValueError("无法读取分类，请检查 Zotero 连接与读取权限。") from None
    return dict(
        collections=rows,
        desktop=desktop_status(config, user_id=client.user_id),
        user_id=str(client.user_id),
        default_target=_default_target(config, rows),
    )


class CollectionError(ValueError):
    pass


def _target_info(zot, data, *, create=True, rows=None):
    key = str(data.get("collection_key") or "").strip()
    name = str(data.get("new_collection") or "").strip()
    if rows is None:
        rows = _rows(zot)
    by_key = {row["key"]: row for row in rows}
    if key and not ZOTERO_KEY_RE.fullmatch(key):
        raise CollectionError("无效的 Zotero 分类标识。")
    if key and key not in by_key:
        raise CollectionError("所选分类已不存在，请重新打开导入窗口。")
    if not name:
        if not key:
            raise CollectionError("请选择分类或输入新分类名称。")
        row = by_key[key]
        return dict(key=row["key"], name=row["name"], parent=row["parent"], created=False,
                    path=_collection_path(row, by_key))
    if len(name) > 180:
        raise CollectionError("分类名称过长。")
    matches = [r for r in rows if r["parent"] == key and r["name"] == name]
    if len(matches) > 1:
        raise CollectionError("同级存在多个同名分类，请直接选择目标分类。")
    if matches:
        row = matches[0]
        return dict(key=row["key"], name=row["name"], parent=row["parent"], created=False,
                    path=_collection_path(row, by_key))
    if not create:
        raise CollectionError("目标分类不存在。")
    entry = {"name": name}
    if key:
        entry["parentCollection"] = key
    parent_row = by_key.get(key)
    parent_path = _collection_path(parent_row, by_key) if parent_row else ""
    path = (parent_path + " / " + name) if parent_path else name
    return dict(key=_create(zot, entry), name=name, parent=key, created=True, path=path)


def resolve_target_info(zot, target, *, expected_user="", create=True):
    """Validate and resolve an explicit batch target; create at most once per caller."""
    if not isinstance(target, dict):
        raise CollectionError("Zotero 目标格式无效。")
    uid = str(target.get("user_id") or "").strip()
    expected = str(expected_user or "").strip()
    if uid and expected and uid != expected:
        raise CollectionError("Zotero 用户库已变更，请重新选择目标分类。")
    if not ("collection_key" in target or "new_collection" in target):
        raise CollectionError("缺少 Zotero 目标分类字段。")
    key = str(target.get("collection_key") or "").strip()
    name = str(target.get("new_collection") or "").strip()
    if key and not ZOTERO_KEY_RE.fullmatch(key):
        raise CollectionError("无效的 Zotero 分类标识。")
    if len(name) > 180:
        raise CollectionError("分类名称过长。")
    if not key and not name:
        return dict(key="", name="", parent="", created=False, path="", explicit=True)
    rows = _rows(zot)
    info = _target_info(zot, {"collection_key": key, "new_collection": name}, create=create, rows=rows)
    info["explicit"] = True
    return info


def _target(zot, data):
    return _target_info(zot, data)["key"]


def _collection_info(zot, name, use_default):
    if not name:
        return None
    if use_default and re.fullmatch(r"[A-Z0-9]{8}", name):
        try:
            row = (zot.collection(name) or {}).get("data") or {}
            raw_parent = row.get("parentCollection")
            parent = raw_parent if isinstance(raw_parent, str) else ""
            return dict(
                key=name,
                name=str(row.get("name") or ""),
                parent=parent if row else None,
                created=False,
            )
        except Exception:
            return dict(key=name, name="", parent=None, created=False)
    found = [r for r in _rows(zot) if r["name"] == name]
    if len(found) > 1:
        raise ZoteroError("多个同名分类，请指定唯一名称。")
    if found:
        row = found[0]
        return dict(key=row["key"], name=row["name"], parent=row["parent"], created=False)
    return dict(key=_create(zot, {"name": name}), name=name, parent="", created=True)


def _collection(zot, name, use_default):
    info = _collection_info(zot, name, use_default)
    return info["key"] if info else ""


def _create(zot, entry):
    response = zot.create_collections([entry])
    key = (response.get("success") or {}).get("0")
    if not key:
        raise ZoteroError("无法创建分类。")
    return key


def _file_existing(zot, key, collection, tag, data=None):
    return file_existing_item(zot, key, collection, tag, data)


def _note_html(paper):
    fields = (("AI 概括", "summary_zh"), ("AI 推荐理由", "ai_reason"),
              ("研究差异", "difference"), ("模型", "model"), ("评估时间", "evaluated_at"))
    text = "".join(f"<p><b>{label}</b> {escape(str(paper[k]))}</p>"
                   for label, k in fields if paper.get(k))
    return text


def _add_note(zot, key, paper):
    text = _note_html(paper)
    if not text:
        return False
    note = zot.item_template("note")
    note.update(parentItem=key, note=text, tags=[{"tag": "papernexus-exploration-note"}])
    return bool((zot.create_items([note]).get("success") or {}).get("0"))


def _normalize_target(target):
    if not isinstance(target, dict):
        raise ValueError("缺少待核验的 Zotero 同步目标")
    coll_key = str(target.get("collection_key") or "").strip()
    if coll_key and not ZOTERO_KEY_RE.fullmatch(coll_key):
        raise ValueError("无效的 Zotero 分类标识")
    raw_parent = target.get("collection_parent")
    if raw_parent is None:
        coll_parent = None
    else:
        coll_parent = str(raw_parent or "").strip()
        if coll_parent and not ZOTERO_KEY_RE.fullmatch(coll_parent):
            raise ValueError("无效的 Zotero 父级分类标识")
    coll_name = str(target.get("collection_name") or "").strip()[:180]
    raw_items = target.get("item_keys") or []
    if not isinstance(raw_items, list) or len(raw_items) > 50:
        raise ValueError("待核验条目列表无效")
    item_keys = []
    for k in raw_items:
        ks = str(k or "").strip()
        if not ZOTERO_KEY_RE.fullmatch(ks):
            raise ValueError("无效的 Zotero 条目标识")
        if ks not in item_keys:
            item_keys.append(ks)
    raw_filed = target.get("filed_item_keys")
    if raw_filed is None:
        filed_keys = list(item_keys)
    else:
        if not isinstance(raw_filed, list) or len(raw_filed) > 50:
            raise ValueError("待核验分类条目列表无效")
        filed_keys = []
        for k in raw_filed:
            ks = str(k or "").strip()
            if not ZOTERO_KEY_RE.fullmatch(ks):
                raise ValueError("无效的 Zotero 分类条目标识")
            if ks not in filed_keys:
                filed_keys.append(ks)
    if not coll_key and not item_keys:
        raise ValueError("缺少待核验的分类或条目")
    return dict(
        collection_key=coll_key,
        collection_name=coll_name,
        collection_parent=coll_parent,
        collection_created=bool(target.get("collection_created")),
        item_keys=item_keys,
        filed_item_keys=filed_keys,
    )


def check_desktop_sync(config, target, *, user_id="", local_url="", timeout=2.0):
    """Single read-only check of whether cloud-saved collection & items are visible locally."""
    spec = _normalize_target(target)
    coll_key = spec["collection_key"]
    coll_parent = spec["collection_parent"]
    coll_name = spec["collection_name"]
    item_keys = spec["item_keys"]
    filed_set = set(spec["filed_item_keys"])
    base = dict(
        cloud_saved=True,
        can_trigger_sync=False,
        collection_key=coll_key,
        collection_name=coll_name,
        collection_parent=coll_parent,
        collection_created=spec["collection_created"],
        items_total=len(item_keys),
    )
    try:
        uid = str(user_id or "").strip() or resolve_user_id_from_config(config)
    except Exception:
        return dict(
            **base,
            status="unavailable",
            desktop_reachable=False,
            reason="config",
            collection_synced=False if coll_key else None,
            items_synced=0,
            missing_items=list(item_keys),
            message="无法解析 Zotero 用户库 ID，未能核验桌面端同步状态。",
            hint=_desktop_hint("unavailable", "error"),
        )
    try:
        local = ZoteroLocalClient(base_url=_local_url(config, local_url), timeout=timeout)
        collection_synced = None
        if coll_key:
            local_coll = local.get_collection(uid, coll_key)
            collection_synced = bool(
                local_coll
                and local_coll["key"] == coll_key
                and (coll_parent is None or local_coll["parent"] == coll_parent)
                and (not coll_name or local_coll["name"] == coll_name)
            )
        found_items = local.get_items(uid, item_keys) if item_keys else {}
    except ZoteroLocalUnavailable as exc:
        return dict(
            **base,
            status="unavailable",
            desktop_reachable=False,
            reason=exc.reason,
            collection_synced=False if coll_key else None,
            items_synced=0,
            missing_items=list(item_keys),
            message=str(exc),
            hint=_desktop_hint("unavailable", exc.reason),
        )
    except Exception:
        return dict(
            **base,
            status="unavailable",
            desktop_reachable=False,
            reason="error",
            collection_synced=False if coll_key else None,
            items_synced=0,
            missing_items=list(item_keys),
            message="核验 Zotero 桌面端同步状态失败，云端记录已保存。",
            hint=_desktop_hint("unavailable", "error"),
        )

    missing_items = []
    for k in item_keys:
        entry = found_items.get(k)
        if not entry:
            missing_items.append(k)
        elif coll_key and k in filed_set and coll_key not in entry["collections"]:
            missing_items.append(k)
    items_synced = len(item_keys) - len(missing_items)
    coll_ok = True if not coll_key else bool(collection_synced)
    items_ok = not missing_items
    if coll_ok and items_ok:
        return dict(
            **base,
            status="synced",
            desktop_reachable=True,
            reason="",
            collection_synced=collection_synced,
            items_synced=items_synced,
            missing_items=[],
            message="桌面端已同步，可直接在 Zotero 查看（无需重启）。",
            hint="",
        )
    if coll_key and not collection_synced:
        msg = "云端已保存，桌面端尚未看到目标分类，正在等待同步…"
    else:
        msg = f"云端已保存，桌面端已可见 {items_synced}/{len(item_keys)} 篇条目，正在等待同步…"
    return dict(
        **base,
        status="pending",
        desktop_reachable=True,
        reason="waiting",
        collection_synced=collection_synced,
        items_synced=items_synced,
        missing_items=missing_items,
        message=msg,
        hint=_desktop_hint("pending"),
    )


def poll_desktop_sync(
    config,
    target,
    *,
    user_id="",
    max_wait=12.0,
    interval=1.5,
    local_url="",
    timeout=2.0,
    sleep=time.sleep,
    monotonic=time.monotonic,
):
    """Bounded poll of Zotero local API until synced, unavailable, or deadline expires."""
    started = monotonic()
    attempts = 0
    wait_limit = max(0.0, float(max_wait))
    step = max(0.05, float(interval))
    while True:
        attempts += 1
        result = check_desktop_sync(
            config, target, user_id=user_id, local_url=local_url, timeout=timeout
        )
        elapsed = round(max(0.0, monotonic() - started), 2)
        if result["status"] in ("synced", "unavailable"):
            result.update(attempts=attempts, elapsed=elapsed)
            return result
        remaining = wait_limit - (monotonic() - started)
        if remaining <= 0:
            result.update(
                status="timeout",
                reason="timeout",
                attempts=attempts,
                elapsed=elapsed,
                message="云端已保存，但桌面端在限定时间内尚未同步完成。",
                hint=_desktop_hint("timeout"),
            )
            return result
        sleep(min(step, remaining))


def push_detailed(
    config,
    data,
    papers,
    db,
    *,
    check_sync=True,
    sync_wait=0.0,
    sync_interval=1.5,
    local_url="",
) -> dict:
    """Record parent IDs before optional attachments, then check local desktop sync visibility."""
    if not papers or any(not p.get("article_id") or not p.get("doi") for p in papers):
        raise ValueError("请选择已入库且有 DOI 的文献。")
    cfg = config.get("zotero") or {}
    name = str(data.get("collection") or "").strip()
    tag = str(data.get("tag") or "").strip()
    try:
        client = _client(config)
        if "collection_key" in data:
            coll_info = _target_info(client.zot, data)
        else:
            coll_info = _collection_info(client.zot, name or str(cfg.get("collection") or "").strip(), not name)
    except CollectionError:
        raise
    except Exception:
        raise ValueError("请检查 Zotero 配置、连接、写入权限与分类名称。") from None

    collection = coll_info["key"] if coll_info else ""
    new = existing = 0
    issues = Counter()
    attachments = Counter()
    item_keys = []
    filed_item_keys = []
    for paper in papers:
        try:
            key, verified = client.resolve_existing(paper)
            created = not key
            if created:
                article = dict(paper, pub_date=paper.get("pub_date") or paper.get("year"),
                               tags=tag, url=paper.get("url") or "https://doi.org/" + paper["doi"])
                key = client.create_article_item(article, collection)
                new += 1
            else:
                existing += 1
        except Exception:
            issues["查重或创建失败"] += 1
            continue
        if key and key not in item_keys:
            item_keys.append(key)
        if paper.get("zotero_key") != key and not db.update_article_fields(paper["article_id"], zotero_key=key):
            issues["本地同步标识保存失败"] += 1
        if not created:
            try:
                _file_existing(client.zot, key, collection, tag, verified)
                if collection and key not in filed_item_keys:
                    filed_item_keys.append(key)
            except Exception:
                issues["已有条目分类或标签更新失败"] += 1
        elif collection and key not in filed_item_keys:
            filed_item_keys.append(key)
        want_note, want_pdf = data.get("note") is True, data.get("pdf") is True
        children = []
        if not created and (want_note or want_pdf):
            try:
                found = client.zot.everything(client.zot.children(key))
                children = [c["data"] for c in found if not c["data"].get("deleted")]
            except Exception:
                issues["无法核验已有笔记或附件，已跳过，请重试"] += 1
                continue
        if want_note:
            if any(c.get("itemType") == "note" and (
                    c.get("note") == _note_html(paper) or
                    any(t.get("tag") == "papernexus-exploration-note" for t in c.get("tags", [])))
                   for c in children):
                attachments["note_present"] += 1
            else:
                try:
                    if _add_note(client.zot, key, paper):
                        attachments["note_created"] += 1
                    else:
                        issues["无 AI 笔记或笔记写入失败"] += 1
                except Exception:
                    issues["无 AI 笔记或笔记写入失败"] += 1
        if want_pdf:
            pdfs = [c for c in children if c.get("itemType") == "attachment"
                    and c.get("contentType") == "application/pdf"
                    and c.get("linkMode") == "imported_file"]
            if any(c.get("md5") for c in pdfs):
                attachments["pdf_present"] += 1
                continue
            pending = next((c for c in pdfs if c.get("title") == "OA PDF" and c.get("key")), None)
            try:
                url = client._resolve_pdf_url(paper)
                if url:
                    client._attach_pdf(key, url, pending)
                    attachments["pdf_created"] += 1
                else:
                    issues["未找到开放 PDF"] += 1
            except Exception:
                issues["PDF 附加失败"] += 1

    if not (new or existing):
        raise ValueError("Zotero 导入失败，请检查网络与写入权限。")
    report = f"Zotero 新增 {new} 篇，云端已存在 {existing} 篇"
    if existing and attachments:
        report += "。" + "，".join(f"{label} {attachments[k]} 篇" for k, label in (
            ("note_created", "已写入笔记"), ("note_present", "已有笔记"),
            ("pdf_created", "已附加 PDF"), ("pdf_present", "已有 PDF")) if attachments[k])
    if issues:
        report += "。部分未完成，" + "，".join(f"{label} {n} 篇" for label, n in issues.items())

    target = dict(
        collection_key=collection,
        collection_name=coll_info["name"] if coll_info else "",
        collection_parent=coll_info["parent"] if coll_info else "",
        collection_created=bool(coll_info["created"]) if coll_info else False,
        item_keys=item_keys,
        filed_item_keys=filed_item_keys,
    )
    sync = None
    if check_sync:
        try:
            if sync_wait > 0:
                sync = poll_desktop_sync(
                    config,
                    target,
                    user_id=client.user_id,
                    max_wait=sync_wait,
                    interval=sync_interval,
                    local_url=local_url,
                )
            else:
                sync = check_desktop_sync(
                    config,
                    target,
                    user_id=client.user_id,
                    local_url=local_url,
                )
        except Exception:
            sync = dict(
                status="unavailable",
                cloud_saved=True,
                desktop_reachable=False,
                reason="error",
                can_trigger_sync=False,
                collection_key=collection,
                collection_name=target["collection_name"],
                collection_parent=target["collection_parent"],
                collection_created=target["collection_created"],
                collection_synced=False if collection else None,
                items_synced=0,
                items_total=len(item_keys),
                missing_items=list(item_keys),
                message="核验 Zotero 桌面端同步状态失败，云端记录已保存。",
                hint=_desktop_hint("unavailable", "error"),
            )
    return dict(
        report=report,
        cloud_saved=True,
        new=new,
        existing=existing,
        attachments=dict(attachments), issues=dict(issues),
        target=target,
        sync=sync,
    )


def push(config, data, papers, db) -> str:
    """Backward-compatible entry point returning the cloud import summary string."""
    return push_detailed(config, data, papers, db, check_sync=False)["report"]
