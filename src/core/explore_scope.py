"""Journal-scope validation, catalog resolution and strict local matching."""

import math
import re
import unicodedata

from core import journal_catalog
from utils.explore_ranks import clean_name, name_key

ALL_SOURCES = ("openalex", "crossref", "s2", "pubmed", "europepmc", "arxiv", "scopus")
LEGACY_SOURCES = ("openalex", "crossref", "s2")
EXTRA_SOURCES = ("pubmed", "europepmc", "arxiv", "scopus")
MAX_SCOPE_IDS = 50
MAX_PUSH_ISSNS = 50
_ISSN = re.compile(r"^\d{4}-\d{3}[\dX]$")
_ALLOWED = {"ids", "publisher", "cas", "jcr", "scu", "min_if"}
_CAS = {1, 2, 3, 4}
_JCR = {"Q1", "Q2", "Q3", "Q4"}
_SCU = {"A", "A-", "B", "C", "D", "E"}


def normalize_issn(value):
    text = str(value or "").strip().upper().replace(" ", "")
    if re.fullmatch(r"\d{7}[\dX]", text):
        text = text[:4] + "-" + text[4:]
    return text if _ISSN.match(text) else ""


def normalize_issns(values):
    if isinstance(values, str):
        values = re.split(r"[,;|\s]+", values)
    if not isinstance(values, (list, tuple, set)):
        return []
    out = []
    for value in values:
        issn = normalize_issn(value)
        if issn and issn not in out:
            out.append(issn)
    return out


def validate_journal_scope(scope):
    if scope is None:
        return None
    if not isinstance(scope, dict):
        raise ValueError("期刊范围必须是对象")
    unknown = set(scope) - _ALLOWED
    if unknown:
        raise ValueError("期刊范围包含不支持的字段：" + ", ".join(sorted(unknown)))
    out = {}
    if scope.get("ids") is not None:
        ids = scope.get("ids")
        if not isinstance(ids, list) or len(ids) > MAX_SCOPE_IDS:
            raise ValueError(f"期刊范围 ids 须为不超过 {MAX_SCOPE_IDS} 个 ISSN 的数组")
        cleaned = []
        for value in ids:
            if not isinstance(value, str):
                raise ValueError("期刊范围 ids 须为 ISSN 字符串数组")
            issn = normalize_issn(value)
            if not issn:
                raise ValueError(f"无效的期刊 ISSN：{value}")
            if issn not in cleaned:
                cleaned.append(issn)
        if cleaned:
            out["ids"] = cleaned
    if scope.get("publisher") is not None:
        publisher = scope.get("publisher")
        if not isinstance(publisher, str):
            raise ValueError("期刊范围 publisher 须为字符串")
        publisher = publisher.strip()
        if len(publisher) > 200:
            raise ValueError("期刊范围 publisher 过长")
        if publisher:
            if not _alnum(publisher):
                raise ValueError("请输入有效的出版社名称")
            out["publisher"] = publisher

    def values(key, allowed, label, cast):
        raw = scope.get(key)
        if raw is None:
            return
        if not isinstance(raw, list):
            raise ValueError(f"期刊范围 {key} 须为数组")
        cleaned = []
        for value in raw:
            if isinstance(value, bool):
                raise ValueError(f"期刊范围 {key} 含无效值")
            if key == "cas":
                try:
                    if isinstance(value, float) and not value.is_integer():
                        raise ValueError
                    item = int(value)
                except (TypeError, ValueError):
                    raise ValueError(f"期刊范围 {key} 含无效值") from None
            else:
                if not isinstance(value, str):
                    raise ValueError(f"期刊范围 {key} 含无效值")
                item = value.strip().upper()
            if item not in allowed:
                raise ValueError(f"期刊范围 {key} 含无效值：{value}")
            if item not in cleaned:
                cleaned.append(item)
        if cleaned:
            out[key] = sorted(cleaned) if key == "cas" else cleaned

    values("cas", _CAS, "cas", int)
    values("jcr", _JCR, "jcr", str)
    values("scu", _SCU, "scu", str)
    if scope.get("min_if") is not None:
        raw = scope.get("min_if")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError("期刊范围 min_if 须为数字或 null")
        number = float(raw)
        if not math.isfinite(number) or number < 0:
            raise ValueError("期刊范围 min_if 须为非负有限数字")
        out["min_if"] = number
    return out or None


def _alnum(text):
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text or "").casefold()))


def _name_keys(text):
    text = clean_name(text)
    keys = set()
    if not text:
        return keys
    key = name_key(text)
    if key:
        keys.add(key)
    alnum = _alnum(text)
    if alnum:
        keys.add(alnum)
    return keys


def resolve_scope(scope, db_path=None):
    scope = validate_journal_scope(scope)
    if not scope:
        return None
    catalog = journal_catalog.load_catalog(db_path)
    if not catalog:
        raise ValueError("期刊目录未加载，无法按期刊范围检索")
    ids = set(scope.get("ids") or ())
    publisher = _alnum(scope.get("publisher") or "")
    cas = set(scope.get("cas") or ())
    jcr = set(scope.get("jcr") or ())
    scu = set(scope.get("scu") or ())
    min_if = scope.get("min_if")
    labels = {"cas": "中科院分区", "jcr": "JCR 分区", "scu": "川大分级", "min_if": "影响因子"}
    missing = {key: 0 for key in labels}

    matched = []
    for item in catalog:
        if ids and normalize_issn(item.get("id")) not in ids and ids.isdisjoint(item.get("issns") or ()):
            continue
        if publisher and publisher not in _alnum(item.get("publisher") or ""):
            continue
        if cas:
            zone = item.get("cas_zone")
            if zone is None:
                missing["cas"] += 1
                continue
            try:
                zone = int(zone)
            except (TypeError, ValueError):
                missing["cas"] += 1
                continue
            if zone not in cas:
                continue
        if jcr:
            value = str(item.get("jcr") or "").strip().upper()
            if not value:
                missing["jcr"] += 1
                continue
            if value not in jcr:
                continue
        if scu:
            value = str(item.get("scu_grade") or "").strip().upper()
            if not value:
                missing["scu"] += 1
                continue
            if value not in scu:
                continue
        if min_if is not None:
            value = item.get("impact_factor")
            if value is None:
                missing["min_if"] += 1
                continue
            try:
                value = float(value)
            except (TypeError, ValueError):
                missing["min_if"] += 1
                continue
            if not math.isfinite(value) or value < min_if:
                continue
        matched.append(item)
    if not matched:
        detail = "、".join(f"{labels[k]}缺失 {v} 种" for k, v in missing.items() if v)
        raise ValueError(
            "期刊范围未匹配到任何期刊，请检查条件"
            + (f"（已严格排除缺少指标的期刊：{detail}，不会自动放宽）" if detail else "")
        )

    matched_ids = {item.get("id") for item in matched}
    variants = {}
    for item in catalog:
        item_id = item.get("id")
        for key in _name_keys(item.get("name")):
            variants.setdefault(key, set()).add(item_id)
    names, ambiguous = set(), False
    for item in matched:
        for key in _name_keys(item.get("name")):
            owners = variants.get(key) or set()
            if owners == {item.get("id")}:
                names.add(key)
            elif len(owners) > 1:
                ambiguous = True
    issns = set()
    for item in matched:
        for value in [item.get("id"), *(item.get("issns") or ())]:
            issn = normalize_issn(value)
            if issn:
                issns.add(issn)
    warnings = []
    detail = "、".join(f"{labels[k]} {v} 种" for k, v in missing.items() if v)
    if detail:
        warnings.append(f"期刊范围已严格排除缺少指标的期刊（{detail}），未放宽条件。")
    if ambiguous:
        warnings.append("部分匹配期刊的刊名存在歧义，本地校验仅使用 ISSN 或唯一刊名。")
    return {
        "issns": sorted(issns),
        "issn_set": issns,
        "names": names,
        "warnings": warnings,
        "count": len(matched),
        "ids": matched_ids,
    }


def _paper_issns(paper):
    values = []
    for key in ("journal_issns", "issns", "issn", "ISSN"):
        raw = paper.get(key)
        if raw:
            values.extend(normalize_issns(raw))
    return set(values)


def matches_paper(paper, resolved):
    if not resolved:
        return True
    values = _paper_issns(paper)
    if values:
        return not values.isdisjoint(resolved.get("issn_set") or resolved["issns"])
    for key in ("journal", "venue", "container_title"):
        if any(k in resolved.get("names", ()) for k in _name_keys(paper.get(key))):
            return True
    return False
