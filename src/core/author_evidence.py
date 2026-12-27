"""Evidence-based author identity checks for profile-driven author search.

This module performs no network or model calls.  It normalizes the whitelisted
author profile structure, collects target clues, matches verified homepage
references and classifies each candidate work into one of four levels:
``confirmed``, ``likely``, ``review`` or ``excluded``.  Evidence from other
authors is never transferred to the target author.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from core import author_discovery, author_intent, explore_authors, explore_intent, explore_prescreen
from core.paper_identity import doi_key
from utils.explore_ranks import reference_serials

REFERENCE_STATUSES = ("verified", "unresolved", "ambiguous", "conflict")
IDENTITY_STATUSES = ("confirmed", "likely", "review", "excluded")
_TOPIC_STOP = {
    "with", "from", "that", "this", "into", "using", "based", "study", "studies",
    "analysis", "research", "effect", "effects", "their", "other", "through",
}


def _clean(value, limit=300) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _clean_list(value, *, limit=200, count=100) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in value:
        if not isinstance(raw, str):
            continue
        text = _clean(raw, limit)
        key = text.casefold()
        if text and key not in seen:
            seen.add(key)
            out.append(text)
        if len(out) >= count:
            break
    return out


def normalize_profile(obj) -> dict:
    """Return a bounded, strictly whitelisted copy of an author profile."""
    raw = obj if isinstance(obj, dict) else {}
    refs = []
    raw_refs = raw.get("references") if isinstance(raw.get("references"), list) else []
    for item in raw_refs[:500]:
        if not isinstance(item, dict):
            continue
        year = item.get("year")
        if isinstance(year, bool):
            year = 0
        try:
            year = int(year or 0)
        except (TypeError, ValueError):
            year = 0
        if not 1000 <= year <= 9999:
            year = 0
        ids = []
        for aid in item.get("author_ids") if isinstance(item.get("author_ids"), list) else []:
            text = str(aid or "").strip().upper()
            if re.fullmatch(r"A\d+", text) and text not in ids:
                ids.append(text)
            if len(ids) >= 40:
                break
        status = str(item.get("status") or "unresolved").strip().lower()
        if status not in REFERENCE_STATUSES:
            status = "unresolved"
        ref = {
            "title": _clean(item.get("title"), 500),
            "doi": doi_key(item.get("doi"))[:300],
            "year": year,
            "journal": _clean(item.get("journal"), 300),
            **reference_serials(item),
            "author_ids": ids,
            "status": status,
            "reason": _clean(item.get("reason"), 500),
            "source": _clean(item.get("source"), 200),
            "authors": _clean_list(item.get("authors"), limit=200, count=80),
        }
        if ref["title"] or ref["doi"]:
            refs.append(ref)
    orcids = []
    for value in raw.get("orcids") if isinstance(raw.get("orcids"), list) else []:
        norm = explore_authors.normalize_orcid(value)
        if norm and norm not in orcids:
            orcids.append(norm)
    return {
        "name": _clean(raw.get("name"), 200),
        "institution": _clean(raw.get("institution"), 300),
        "department": _clean(raw.get("department"), 300),
        "homepage": _clean(raw.get("homepage"), 500),
        "emails": _clean_list(raw.get("emails"), limit=200, count=20),
        "orcids": orcids[:20],
        "aliases": _clean_list(raw.get("aliases"), limit=200, count=50),
        "coauthors": _clean_list(raw.get("coauthors"), limit=200, count=100),
        "topics": _clean_list(raw.get("topics"), limit=200, count=100),
        "history": _clean_list(raw.get("history"), limit=300, count=100),
        "grants": _clean_list(raw.get("grants"), limit=300, count=100),
        "references": refs,
        "warnings": _clean_list(raw.get("warnings"), limit=500, count=50),
        "checked_at": _clean(raw.get("checked_at"), 80),
    }


def _title_key(text) -> str:
    norm = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return " ".join(re.findall(r"[^\W_]+", norm))


def _title_similar(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) < 24:
        return False
    return SequenceMatcher(None, a, b).ratio() >= 0.92


def _names_match(candidate: str, variants: list[str]) -> bool:
    # The general bibliography filter accepts a partial name. That would
    # conflate e.g. Zi-Xin Wang and Xin Wang when inferring identity.
    return author_discovery._matches_any_variant(candidate, variants)


def _affiliation_match(affiliation: str, target: str) -> bool:
    if not affiliation or not target:
        return False
    return any(author_discovery._alias_matches_text(a, affiliation)
               for a in author_intent.institution_aliases(target) or [target])


def former_institution(entry: str, current: list[str]) -> str:
    match = re.search(r"[\u4e00-\u9fff]{2,14}大学|[A-Z][\w'-]*(?: [A-Z][\w'-]*)* University", entry)
    if not match:
        return ""
    name = re.sub(r"^(?:年|月)?(?:在|于|就读于|任职于|毕业于|加入|赴)?", "", match.group())
    if any(author_discovery._alias_matches_text(alias, name) for alias in current):
        return ""
    return name


def _param_ids(params) -> list[str]:
    ids: list[str] = []
    if not isinstance(params, dict):
        return ids
    plan = params.get("adaptive_plan") if isinstance(params.get("adaptive_plan"), dict) else {}
    raw_values = [
        params.get("author_id"),
        *(params.get("author_ids") if isinstance(params.get("author_ids"), list) else []),
        plan.get("author_id"),
        *(plan.get("author_ids") if isinstance(plan.get("author_ids"), list) else []),
    ]
    for raw in raw_values:
        aid = explore_authors.short_openalex_id(raw, "A").upper()
        if aid and aid not in ids:
            ids.append(aid)
    return ids


def build_context(profile, params=None) -> dict:
    """Collect all target clues once per search."""
    prof = normalize_profile(profile)
    names = []
    for value in [prof["name"], *prof["aliases"], (params or {}).get("author_name"),
                  *author_discovery.name_variants(prof["name"])]:
        text = " ".join(str(value or "").split())
        if text and text.casefold() not in {n.casefold() for n in names}:
            names.append(text)
    refs = prof["references"]
    verified_refs = [r for r in refs if r["status"] == "verified"]
    ref_ids: list[str] = []
    for ref in verified_refs:
        for aid in ref["author_ids"]:
            if aid not in ref_ids:
                ref_ids.append(aid)
    param_ids = _param_ids(params)
    target_ids = list(param_ids)
    for aid in ref_ids:
        if aid not in target_ids:
            target_ids.append(aid)
    enhanced = bool(
        prof["institution"] or prof["department"] or prof["history"]
        or prof["emails"] or prof["coauthors"] or prof["topics"]
        or prof["aliases"] or verified_refs
    )
    return {
        "profile": prof,
        "names": names,
        "orcids": list(prof["orcids"]),
        "param_ids": param_ids,
        "reference_ids": ref_ids,
        "target_ids": target_ids,
        "institutions": [x for x in [prof["institution"], *prof["history"]] if x],
        "emails": [e.casefold() for e in prof["emails"]],
        "coauthors": list(prof["coauthors"]),
        "topics": list(prof["topics"]),
        "references": refs,
        "verified_references": verified_refs,
        "enhanced": enhanced,
        "institutions_local": author_intent.institution_aliases(prof["institution"]),
        "departments_local": author_intent.department_aliases(prof["department"]),
    }


def find_reference(paper: dict, profile_or_ctx) -> dict | None:
    refs = (
        profile_or_ctx.get("references")
        if isinstance(profile_or_ctx, dict) and "references" in profile_or_ctx
        else normalize_profile(profile_or_ctx)["references"]
    )
    doi = doi_key((paper or {}).get("doi"))
    if doi:
        for ref in refs:
            if ref.get("doi") and doi == doi_key(ref["doi"]):
                return ref
    title = _title_key((paper or {}).get("title"))
    if title:
        for ref in refs:
            if doi and ref.get("doi"):
                continue
            publication_year = str(paper.get("year") or "")
            reference_year = str(ref.get("year") or "")
            if (re.fullmatch(r"\d{4}", publication_year) and re.fullmatch(r"\d{4}", reference_year)
                    and abs(int(publication_year) - int(reference_year)) > 1):
                continue
            if ref.get("title") and _title_similar(title, _title_key(ref["title"])):
                return ref
    return None


def _records(paper: dict, raw) -> list[dict]:
    records: list[dict] = []
    if isinstance(raw, dict) and isinstance(raw.get("authorships"), list):
        for auth in raw["authorships"]:
            if not isinstance(auth, dict):
                continue
            author = auth.get("author") if isinstance(auth.get("author"), dict) else {}
            name = " ".join(str(author.get("display_name") or auth.get("raw_author_name") or "").split())
            aid = explore_authors.short_openalex_id(author.get("id"), "A").upper()
            orcid = explore_authors.normalize_orcid(author.get("orcid"))
            affils: list[str] = []
            for inst in auth.get("institutions") or []:
                if isinstance(inst, dict) and inst.get("display_name"):
                    text = " ".join(str(inst["display_name"]).split())
                    if text and text not in affils:
                        affils.append(text)
            raws = auth.get("raw_affiliation_strings") or auth.get("raw_affiliation_string")
            if isinstance(raws, str):
                raws = [raws]
            if isinstance(raws, (list, tuple)):
                for value in raws:
                    text = " ".join(str(value or "").split())
                    if text and text not in affils:
                        affils.append(text)
            if not (name or aid or orcid):
                continue
            pos = str(auth.get("author_position") or "").strip().lower()
            if pos not in ("first", "middle", "last"):
                pos = ""
            corresponding = auth.get("is_corresponding")
            if corresponding is not None:
                corresponding = bool(corresponding)
            records.append({
                "name": name,
                "id": aid,
                "orcid": orcid,
                "affils": affils,
                "pos": pos,
                "corresponding": corresponding,
                "email": " ".join(
                    str(auth.get(k) or author.get(k) or "") for k in ("email",)
                ).strip(),
            })
    if not records:
        for item in (paper or {}).get("author_items") or []:
            if not isinstance(item, dict):
                continue
            name = " ".join(str(item.get("name") or "").split())
            aid = explore_authors.short_openalex_id(item.get("id"), "A").upper()
            orcid = explore_authors.normalize_orcid(item.get("orcid"))
            if not (name or aid or orcid):
                continue
            pos = str(item.get("pos") or "").strip().lower()
            if pos not in ("first", "middle", "last"):
                pos = ""
            corresponding = item.get("corresponding")
            if corresponding is not None:
                corresponding = bool(corresponding)
            affil = " ".join(str(item.get("affil") or "").split())
            records.append({
                "name": name,
                "id": aid,
                "orcid": orcid,
                "affils": [affil] if affil else [],
                "pos": pos,
                "corresponding": corresponding,
                "email": "",
            })
    return records


def _affiliation_signals(affils: list[str], ctx: dict, year=0) -> dict:
    year = int(year) if re.fullmatch(r"\d{4}", str(year)) else 0
    profile = ctx["profile"]
    institution = profile["institution"]
    department = profile["department"]
    history = profile["history"]
    out = {
        "inst": False, "dept": False, "history": False,
        "conflict": False, "dept_conflict": False,
    }
    if not affils:
        return out
    for affil in affils:
        school = any(author_discovery._alias_matches_text(a, affil)
                     for a in ctx["institutions_local"])
        dept = any(author_discovery._alias_matches_text(a, affil)
                   for a in ctx["departments_local"]
                   if not a.isascii() or " " in a or a == department)
        if institution and school:
            out["inst"] = True
        if department and dept and (school or not institution):
            out["dept"] = True
        for old in history:
            dates = [int(s) for s in re.findall(r"(?:19|20)\d{2}", old)]
            if year and len(dates) >= 2 and not dates[0] <= year <= dates[1]:
                continue
            former = former_institution(old, ctx["institutions_local"])
            if former and _affiliation_match(affil, former):
                out["history"] = True
        if department and not dept and (school or not institution) and re.search(
            r"\b(?:department|school|faculty|college) of\b|学院", affil, re.I
        ):
            out["dept_conflict"] = True
    if out["dept"]:
        out["dept_conflict"] = False
    if institution and not (out["inst"] or out["history"]) and any(
        re.search(r"大学|\buniversity\b|\buniversit[éä]|学院", a, re.I) for a in affils
    ):
        out["conflict"] = True
    if out["dept_conflict"] and not out["dept"]:
        out["conflict"] = True
    return out


def _email_match(rec: dict, ctx: dict) -> bool:
    if not ctx["emails"]:
        return False
    text = " ".join([rec.get("email") or "", *rec.get("affils", [])]).casefold()
    if not text:
        return False
    return bool(set(re.findall(r"[\w.%+\-]+@[\w.\-]+\.[a-z]{2,}", text)) & set(ctx["emails"]))


def _coauthor_match(rec: dict, records: list[dict], ctx: dict) -> bool:
    if not ctx["coauthors"]:
        return False
    for other in records:
        if other is rec:
            continue
        name = other.get("name") or ""
        if not name:
            continue
        if _names_match(name, ctx["coauthors"]):
            return True
    return False


def _topic_match(paper: dict, raw, ctx: dict) -> bool:
    topics = ctx["topics"]
    if not topics:
        return False
    text = " ".join([
        str((paper or {}).get("title") or ""),
        str((paper or {}).get("abstract") or ""),
    ]).casefold()
    if isinstance(raw, dict):
        for entry in raw.get("topics") or []:
            if isinstance(entry, dict) and entry.get("display_name"):
                text += " " + str(entry["display_name"]).casefold()
    if not text.strip():
        return False
    for topic in topics:
        tokens = [
            t for t in re.findall(r"[a-z0-9]+", topic.casefold())
            if len(t) >= 4 and t not in _TOPIC_STOP
        ]
        if tokens and all(t in text for t in tokens):
            return True
    return False


def _ref_has_target(ref: dict | None, ctx: dict) -> bool:
    if not ref:
        return False
    return any(_names_match(name, ctx["names"]) for name in ref.get("authors") or [])


def _decision(decisions, paper: dict) -> str:
    if not isinstance(decisions, dict) or not decisions:
        return ""
    lookup = {}
    for key, value in decisions.items():
        if isinstance(key, str):
            lookup[key.strip().casefold()] = str(value or "").strip().lower()
    candidates = []
    doi = doi_key((paper or {}).get("doi"))
    if doi:
        candidates.append(doi)
    title = explore_intent.norm((paper or {}).get("title") or "")
    if title:
        candidates.append("title:" + title)
    try:
        candidates.append(explore_prescreen.candidate_key(paper))
    except Exception:
        pass
    for key in candidates:
        if key and key.casefold() in lookup:
            value = lookup[key.casefold()]
            if value in ("confirmed", "excluded"):
                return value
            if value in ("", "reset", "auto"):
                return ""
    return ""


def _role_status(record: dict | None, role: str) -> tuple[str, str]:
    if role == "corresponding":
        if record is None:
            return "unknown", "未确认目标作者本人署名记录，无法判断通讯身份"
        if record.get("corresponding") is True:
            return "met", "目标作者本人记录标记为通讯作者"
        if record.get("corresponding") is False:
            return "unmet", "目标作者本人记录明确标记为非通讯作者（其他作者通讯或末位不计）"
        return "unknown", "来源未提供目标作者的通讯作者标记，留待核验"
    if role == "first":
        if record is None:
            return "unknown", "未确认目标作者本人署名记录，无法判断第一作者身份"
        pos = record.get("pos") or ""
        if pos == "first":
            return "met", "目标作者本人记录为第一作者"
        if pos in ("middle", "last"):
            return "unmet", f"目标作者本人记录为 {pos}，不是第一作者"
        return "unknown", "来源未提供目标作者署名位置，留待核验"
    return "met", "未限制作者角色"


def _build_checks(paper, ctx, identity, record, records, *, role, author_institution, coauthor_ids, coauthor_name) -> list[dict]:
    name = ctx["profile"]["name"] or (ctx["param_ids"][0] if ctx["param_ids"] else "目标作者")
    status = identity["status"]
    identity_check_status = {
        "confirmed": "met", "likely": "unknown", "review": "unknown", "excluded": "unmet",
    }.get(status, "unknown")
    evidence = "；".join([*identity["reasons"], *identity["conflicts"]]) or "无可用作者身份证据"
    checks = [{
        "label": f"作者身份：{name}",
        "kind": "must",
        "status": identity_check_status,
        "evidence": evidence[:600],
    }]
    role_status, role_evidence = _role_status(record, role)
    if role == "any":
        role_status = identity_check_status
        role_evidence = "未限制作者角色" if status == "confirmed" else (
            "作者身份尚未确认" if status != "excluded" else "作者身份已排除"
        )
    checks.append({
        "label": {"first": "第一作者", "corresponding": "通讯作者"}.get(role, "作者角色"),
        "kind": "must",
        "status": role_status,
        "evidence": role_evidence,
    })
    if author_institution:
        if record is None:
            inst_status, inst_evidence = "unknown", f"未确认目标作者署名记录，无法核对署名机构「{author_institution}」"
        else:
            affils = record.get("affils") or []
            if not affils:
                inst_status, inst_evidence = "unknown", f"来源缺少目标作者署名机构，无法核对「{author_institution}」"
            elif any(_affiliation_match(a, author_institution) for a in affils):
                inst_status, inst_evidence = "met", f"目标作者署名机构「{affils[0]}」匹配「{author_institution}」"
            else:
                inst_status, inst_evidence = "unmet", f"目标作者署名机构「{affils[0]}」不匹配「{author_institution}」"
        checks.append({
            "label": f"署名机构：{author_institution}",
            "kind": "must",
            "status": inst_status,
            "evidence": inst_evidence,
        })
    if coauthor_ids or coauthor_name:
        label_name = coauthor_name or "、".join(coauthor_ids or [])
        label = f"共同作者：{label_name}"
        if not records:
            checks.append({"label": label, "kind": "must", "status": "unknown",
                           "evidence": "来源缺少作者署名信息，无法确认共同作者身份"})
        else:
            co_ids = set(coauthor_ids or [])
            matched = False
            distinct = False
            for other in records:
                if other is record:
                    continue
                id_ok = bool(other.get("id") and other["id"] in co_ids)
                name_ok = bool(coauthor_name and _names_match(other.get("name") or "", [coauthor_name]))
                if id_ok or name_ok:
                    matched = True
                    distinct = True
                    break
            if matched and distinct:
                checks.append({"label": label, "kind": "must", "status": "met",
                               "evidence": f"共同作者「{label_name}」在独立署名记录中与目标作者同时出现"})
            else:
                checks.append({"label": label, "kind": "must", "status": "unmet",
                               "evidence": f"署名中未找到与目标作者不同的共同作者「{label_name}」"})
    return checks


def _evaluate_records(paper, raw, ctx, ref, records):
    reasons: list[str] = []
    conflicts: list[str] = []
    ref_verified = bool(ref and ref.get("status") == "verified")
    ref_matched = ref is not None
    if ref is not None and not ref_verified:
        reasons.append(f"匹配到代表作题录，但其核实状态为 {ref.get('status')}，不作为确认依据")
    if not records:
        if ref_verified:
            return "confirmed", ["官网/简介代表作题录已核实且题名/DOI 匹配"], [], None, ref
        return "review", ["来源缺少作者署名信息，无法确认目标作者身份"], [], None, ref

    evaluated = []
    for rec in records:
        name_ok = _names_match(rec.get("name") or "", ctx["names"])
        id_ok = bool(rec.get("id") and rec["id"] in ctx["target_ids"])
        orcid_ok = bool(rec.get("orcid") and rec["orcid"] in ctx["orcids"])
        email_ok = _email_match(rec, ctx)
        if not (name_ok or id_ok or orcid_ok or email_ok):
            continue
        aff = _affiliation_signals(rec.get("affils") or [], ctx, paper.get("year"))
        coauthor_ok = _coauthor_match(rec, records, ctx)
        topic_ok = _topic_match(paper, raw, ctx)
        name_conflict = bool(rec.get("name")) and bool(ctx["names"]) and not name_ok
        rec_conflicts = []
        if (id_ok or orcid_ok) and name_conflict:
            rec_conflicts.append(
                f"署名「{rec.get('name')}」与作者 ID/ORCID 指向的目标作者不一致"
            )
        if aff["conflict"] or aff["dept_conflict"]:
            rec_conflicts.append(
                f"目标署名机构/院系「{(rec.get('affils') or [''])[0]}」与档案机构「{ctx['profile']['institution'] or ctx['profile']['department']}」冲突"
            )
        evaluated.append({
            "record": rec, "name_ok": name_ok, "id_ok": id_ok,
            "orcid_ok": orcid_ok, "email_ok": email_ok, "aff": aff,
            "coauthor_ok": coauthor_ok, "topic_ok": topic_ok,
            "conflicts": rec_conflicts, "name_conflict": name_conflict,
        })
    if not evaluated:
        if ref_verified:
            doi_match = bool(
                doi_key(paper.get("doi")) and ref.get("doi")
                and doi_key(paper.get("doi")) == doi_key(ref.get("doi"))
            )
            if doi_match or _ref_has_target(ref, ctx) or not paper.get("authors"):
                return "confirmed", ["官网/简介代表作题录已核实（DOI/题名匹配）"], [], None, ref
            return "review", ["题名匹配已核实代表作，但来源署名中未发现目标作者"], [], None, ref
        if ctx["enhanced"]:
            return "excluded", ["来源署名作者均未匹配目标作者"], ["候选署名与档案线索不符，可能为同名或他人文献"], None, ref
        return "review", [
            "档案缺少增强资料，仅依据姓名/ID 的弱证据，请补充主页或代表作",
        ], [], None, ref

    def rank(entry):
        if entry["conflicts"]:
            return 0
        strong = (
            (ref_verified and (entry["name_ok"] or entry["id_ok"] or entry["orcid_ok"] or _ref_has_target(ref, ctx)))
            or (entry["email_ok"] and (entry["name_ok"] or entry["id_ok"] or entry["orcid_ok"]))
            or (entry["name_ok"] and (entry["aff"]["inst"] or entry["aff"]["dept"]))
        )
        if strong:
            return 4
        if entry["name_ok"] and (
            entry["id_ok"] or entry["orcid_ok"] or entry["coauthor_ok"]
            or (entry["aff"]["history"] and (entry["id_ok"] or entry["orcid_ok"]))
        ):
            return 3
        if entry["name_ok"] and (entry["aff"]["history"] or entry["coauthor_ok"]):
            return 2
        if entry["name_ok"] or entry["id_ok"] or entry["orcid_ok"] or entry["email_ok"]:
            return 1
        return 0

    best = max(evaluated, key=rank)
    if best["conflicts"]:
        return "excluded", [], best["conflicts"], best["record"], ref

    reasons = []
    status = "review"
    rec = best["record"]
    name_ok = best["name_ok"]
    if rec.get("orcid") and ctx["orcids"] and not best["orcid_ok"]:
        return "review", ["署名需要人工核对"], ["署名 ORCID 与档案中的 ORCID 不一致"], rec, ref
    if ref_verified and (name_ok or best["id_ok"] or best["orcid_ok"] or _ref_has_target(ref, ctx)):
        status = "confirmed"
        reasons.append("匹配官网/简介中已核实的代表作题录，且目标作者署名一致")
    if best["email_ok"] and (name_ok or best["id_ok"] or best["orcid_ok"]):
        status = "confirmed"
        reasons.append("目标作者本人署名含档案邮箱")
    if name_ok and best["aff"]["inst"] and best["aff"]["dept"] and (
        best["id_ok"] or best["orcid_ok"] or best["coauthor_ok"]
    ):
        status = "confirmed"
        reasons.append("本人署名同时匹配学校和院系，另有档案标识或合作者佐证")
    elif name_ok and best["aff"]["inst"] and status != "confirmed":
        # When an author is split across several profiles, a university
        # and one of those IDs alone cannot distinguish colleagues.
        split = len(ctx["reference_ids"]) > 1 and ctx["profile"]["department"]
        if ((best["id_ok"] and not split) or best["orcid_ok"]
                or best["coauthor_ok"] or best["aff"]["dept"]):
            status = "likely"
        reasons.append("本人署名与学校一致，仍需核对同名作者")
        if split and status == "review":
            reasons.append("代表作分属多个作者档案，缺少院系或合作者等独立佐证")
    if status != "confirmed":
        if name_ok and (best["id_ok"] or best["orcid_ok"]):
            reasons.append("姓名与作者 ID 或 ORCID 一致，仅作辅助依据")
        if name_ok and best["coauthor_ok"]:
            if best["id_ok"] or best["orcid_ok"] or best["aff"]["inst"] or best["aff"]["history"]:
                status = "likely"
            reasons.append("合作者姓名与档案吻合，需结合署名单位或作者标识核对")
        if name_ok and best["aff"]["history"]:
            if best["id_ok"] or best["orcid_ok"] or best["coauthor_ok"]:
                status = "likely"
            reasons.append("署名机构匹配历史机构")
        if name_ok and best["topic_ok"]:
            reasons.append("研究方向与档案主题相近（弱线索，不单独确认或排除）")
        if name_ok and not any(
            [best["id_ok"], best["orcid_ok"], best["email_ok"], best["aff"]["inst"],
             best["aff"]["dept"], best["aff"]["history"], best["coauthor_ok"], best["topic_ok"]]
        ):
            status = "review"
            reasons.append("仅姓名匹配，缺少单位、邮箱、合作者或代表作交叉证据")
        if not name_ok and (best["id_ok"] or best["orcid_ok"]) and not best["conflicts"]:
            status = "review"
            reasons.append("仅有作者 ID/ORCID 匹配且缺少姓名/单位交叉确认")
        if not name_ok and best["email_ok"]:
            status = "review"
            reasons.append("邮箱线索命中，但署名姓名未匹配档案")
    if not ctx["enhanced"] and status != "confirmed":
        status = "review"
        reasons.append("档案缺少增强资料，仅依据姓名/ID 的弱证据，请补充主页或代表作")
    if not reasons:
        reasons.append("证据不足，保留待人工核实")
    return status, reasons, [], rec, ref


def evaluate_work(paper: dict, raw, ctx: dict, *, ref=None, routes=None, decisions=None) -> dict:
    """Return identity, checks and matched evidence for one candidate paper."""
    if ref is None:
        ref = find_reference(paper, ctx)
    auto_status, reasons, conflicts, record, matched_ref = _evaluate_records(
        paper, raw, ctx, ref, _records(paper, raw)
    )
    routes_out = []
    for route in routes or []:
        if route and route not in routes_out:
            routes_out.append(str(route))
    identity = {
        "status": auto_status,
        "reasons": list(dict.fromkeys(r for r in reasons if r))[:12],
        "conflicts": list(dict.fromkeys(c for c in conflicts if c))[:12],
        "routes": routes_out,
        "manual": False,
        "automatic_status": auto_status,
    }
    decision = _decision(decisions, paper)
    if decision == "confirmed":
        identity["status"] = "confirmed"
        identity["manual"] = True
        identity["reasons"].append("已由用户手动确认")
    elif decision == "excluded":
        identity["status"] = "excluded"
        identity["manual"] = True
        identity["reasons"].append("已由用户手动排除")
    return {
        "identity": identity,
        "checks": _build_checks(
            paper, ctx, identity, record, _records(paper, raw),
            role="any", author_institution="", coauthor_ids=[], coauthor_name="",
        ),
        "record": record,
        "reference": matched_ref,
    }


def build_checks(paper, raw, ctx, identity, record, *, role="any", author_institution="", coauthor_ids=None, coauthor_name="") -> list[dict]:
    return _build_checks(
        paper, ctx, identity, record, _records(paper, raw),
        role=role, author_institution=author_institution,
        coauthor_ids=coauthor_ids or [], coauthor_name=coauthor_name,
    )


def classify_identity(
    paper: dict,
    raw,
    ctx: dict,
    *,
    ref=None,
    routes=None,
    decisions=None,
    role="any",
    author_institution="",
    coauthor_ids=None,
    coauthor_name="",
) -> dict:
    """Full evaluation including role/institution/coauthor checks."""
    result = evaluate_work(paper, raw, ctx, ref=ref, routes=routes, decisions=decisions)
    checks = build_checks(
        paper, raw, ctx, result["identity"], result["record"],
        role=role, author_institution=author_institution,
        coauthor_ids=coauthor_ids, coauthor_name=coauthor_name,
    )
    result["checks"] = checks
    return result
