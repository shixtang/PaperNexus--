"""Locally saved scholar profiles and explicit watch integration.

This module never performs network requests or model calls.  Saved profiles are
stored in the exploration database using the same table-initialisation pattern
as the other exploration modules.  Only an explicit whitelist of display fields
is persisted; raw pages, credentials and network responses are never stored.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from urllib.parse import urlsplit

from core import explore_authors

SCHEMA = """
CREATE TABLE IF NOT EXISTS explore_scholars(
 id TEXT PRIMARY KEY,
 profile TEXT NOT NULL,
 created TEXT,
 updated TEXT
);
CREATE TABLE IF NOT EXISTS explore_scholar_watches(
 scholar_id TEXT NOT NULL,
 openalex_id TEXT NOT NULL,
 watch_id INTEGER,
 owned INTEGER NOT NULL DEFAULT 1,
 previous_enabled INTEGER,
 active INTEGER NOT NULL DEFAULT 1,
 created TEXT,
 PRIMARY KEY(scholar_id, openalex_id)
);
CREATE INDEX IF NOT EXISTS explore_scholar_watch_scholar
 ON explore_scholar_watches(scholar_id);
CREATE TABLE IF NOT EXISTS watch_authors (
 id          INTEGER PRIMARY KEY AUTOINCREMENT,
 name        TEXT NOT NULL,
 openalex_id TEXT,
 enabled     INTEGER NOT NULL DEFAULT 1,
 last_run    TEXT,
 created_at  TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS explore_author_decisions(
 identity TEXT NOT NULL,
 paper_key TEXT NOT NULL,
 decision TEXT NOT NULL,
 updated TEXT,
 PRIMARY KEY(identity,paper_key)
);
CREATE TABLE IF NOT EXISTS explore_author_baselines(
 eid INTEGER NOT NULL,
 version INTEGER NOT NULL,
 key TEXT NOT NULL,
 baseline TEXT,
 PRIMARY KEY(eid,version,key)
);
"""

MAX_AUTHOR_IDS = 20
MAX_PAPERS = 30
MAX_EVIDENCE = 30
MAX_AFFILIATIONS = 100
MAX_COAUTHORS = 50
MAX_TEXT = 200
MAX_LONG_TEXT = 500
_ALLOWED_CONFIDENCE = {"high", "medium", "low", "conflict"}
_CJK = re.compile(r"[\u3400-\u9fff]")


def _clean_text(value, limit=MAX_TEXT):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("学者档案字段须为文本")
    return " ".join(value.split())[:limit]


def _clean_string_list(value, *, limit=MAX_TEXT, count=MAX_EVIDENCE):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("学者档案列表字段须为数组")
    out: list[str] = []
    seen: set[str] = set()
    emitted: set[str] = set()
    for raw in value:
        if not isinstance(raw, str):
            raise ValueError("学者档案列表字段须为文本数组")
        normalized = " ".join(raw.split())
        if not normalized:
            continue
        # Deduplicate before truncating long entries: real OpenAlex
        # affiliations often share a long institutional prefix and only differ
        # near the end, so truncating first would collapse distinct entries.
        key = normalized.casefold()
        if key in seen:
            continue
        seen.add(key)
        text = normalized[:limit]
        if text.casefold() in emitted:
            # Keep distinct long entries distinguishable even after the display
            # limit is applied: preserve the distinguishing tail (and a stable
            # digest as a final tie-breaker) instead of storing duplicates.
            tail_len = max(12, min(80, limit // 4))
            tail = normalized[-tail_len:]
            head = normalized[: max(0, limit - len(tail) - 1)].rstrip()
            text = (head + "…" + tail)[-limit:] if head else tail[-limit:]
            if text.casefold() in emitted:
                digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:10]
                head = normalized[: max(0, limit - len(digest) - 1)].rstrip()
                text = head + "…" + digest
        emitted.add(text.casefold())
        out.append(text)
        if len(out) >= count:
            break
    return out


def normalize_author_id(raw) -> str:
    if not isinstance(raw, str):
        raise ValueError("请选择有效的 OpenAlex 作者 ID")
    text = raw.strip().upper()
    text = text.rsplit("/", 1)[-1] if text.startswith("HTTPS://OPENALEX.ORG/") else text
    if not re.fullmatch(r"A\d+", text) or len(text) > 40:
        raise ValueError("请选择有效的 OpenAlex 作者 ID")
    return text


def validate_homepage(raw) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if len(text) > 500 or any(ch in text for ch in ("\r", "\n", "\t")):
        raise ValueError("主页链接格式无效")
    try:
        parsed = urlsplit(text)
    except ValueError:
        raise ValueError("主页链接格式无效") from None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("主页链接仅支持 http 或 https 地址")
    if parsed.username or parsed.password:
        raise ValueError("主页链接不能包含凭据")
    return text


def _author_ids(primary: str, raw) -> list[str]:
    ids = [primary]
    if raw is None:
        return ids
    if not isinstance(raw, list):
        raise ValueError("author_ids 须为 OpenAlex 作者 ID 列表")
    for value in raw:
        aid = normalize_author_id(value)
        if aid not in ids:
            if len(ids) >= MAX_AUTHOR_IDS:
                raise ValueError(f"每位学者最多保存 {MAX_AUTHOR_IDS} 个不同的 OpenAlex 编号")
            ids.append(aid)
    return ids


def _clean_papers(raw) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("代表论文须为数组")
    out = []
    for item in raw[:MAX_PAPERS]:
        if not isinstance(item, dict):
            continue
        title = _clean_text(item.get("title"), MAX_LONG_TEXT)
        doi = _clean_text(item.get("doi"), MAX_TEXT)
        year_raw = item.get("year")
        if isinstance(year_raw, bool):
            year = 0
        else:
            try:
                year = int(year_raw or 0)
            except (TypeError, ValueError):
                year = 0
        if not 1000 <= year <= 9999:
            year = 0
        if title or doi or year:
            out.append({"title": title, "doi": doi, "year": year})
    return out


def sanitize_candidate(author) -> dict:
    """Whitelist and validate a scholar candidate before persistence."""
    if not isinstance(author, dict):
        raise ValueError("请选择要保存的学者")
    aid = normalize_author_id(author.get("id") or author.get("openalex_id"))
    name = _clean_text(author.get("name"), MAX_TEXT)
    if not name:
        raise ValueError("学者姓名不能为空")
    ids = _author_ids(aid, author.get("author_ids"))
    out: dict = {"id": aid, "name": name, "author_ids": ids}
    raw_orcid = author.get("orcid")
    orcid = ""
    if raw_orcid not in (None, ""):
        orcid = explore_authors.normalize_orcid(raw_orcid)
        if not orcid:
            raise ValueError("无效的 ORCID")
    out["orcid"] = orcid
    out["affiliation"] = (
        _clean_text(author.get("affiliation"), 300)
        if author.get("affiliation") is not None
        else ""
    )
    raw_affiliations = author.get("affiliations")
    out["affiliations"] = (
        _clean_string_list(
            raw_affiliations, limit=300, count=MAX_AFFILIATIONS
        )
        if raw_affiliations is not None
        else []
    )
    raw_count = author.get("works_count")
    if raw_count is None:
        works = 0
    else:
        if isinstance(raw_count, bool):
            raise ValueError("works_count 须为非负整数")
        try:
            works = int(raw_count)
        except (TypeError, ValueError):
            raise ValueError("works_count 须为非负整数") from None
        if works < 0 or works > 10**9:
            raise ValueError("works_count 须为非负整数")
    out["works_count"] = works
    if "confidence" in author and author.get("confidence") is not None:
        confidence = _clean_text(author.get("confidence"), 20).lower()
        if confidence:
            if confidence not in _ALLOWED_CONFIDENCE:
                raise ValueError("无效的置信度标记")
            out["confidence"] = confidence
    if "evidence" in author and author.get("evidence") is not None:
        out["evidence"] = _clean_string_list(
            author.get("evidence"), limit=MAX_LONG_TEXT
        )
    if "conflicts" in author and author.get("conflicts") is not None:
        out["conflicts"] = _clean_string_list(
            author.get("conflicts"), limit=MAX_LONG_TEXT
        )
    if "papers" in author and author.get("papers") is not None:
        out["papers"] = _clean_papers(author.get("papers"))
    if "coauthors" in author and author.get("coauthors") is not None:
        out["coauthors"] = _clean_string_list(
            author.get("coauthors"), limit=MAX_TEXT, count=MAX_COAUTHORS
        )
    for field, limit in (
        ("alias", MAX_TEXT),
        ("institution", MAX_TEXT),
        ("department", MAX_TEXT),
    ):
        if field in author and author.get(field) is not None:
            out[field] = _clean_text(author.get(field), limit)
    if "homepage" in author and author.get("homepage") is not None:
        out["homepage"] = validate_homepage(author.get("homepage"))
    return out


_DECISIONS = ("confirmed", "excluded")


def sanitize_profile(obj) -> dict:
    """Use the same field whitelist for incoming, saved and reused profiles."""
    from core.author_profile import sanitize_profile as normalize
    return normalize(obj)


def basic_profile(
    name,
    institution="",
    department="",
    coauthor="",
    *,
    aliases=None,
    orcids=None,
    homepage="",
    warnings=None,
) -> dict:
    from datetime import datetime, timezone

    return sanitize_profile(
        {
            "name": name,
            "institution": institution,
            "department": department,
            "homepage": homepage,
            "orcids": list(orcids or []),
            "aliases": list(aliases or []),
            "coauthors": [coauthor] if coauthor else [],
            "references": [],
            "warnings": list(warnings or []),
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    )


def _table_exists(db, name: str) -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    )


def _ensure_schema(db) -> None:
    if not (
        _table_exists(db, "explore_scholars")
        and _table_exists(db, "explore_scholar_watches")
        and _table_exists(db, "watch_authors")
    ):
        db.executescript(SCHEMA)


def _watching(db, scholar_id: str) -> bool:
    if not _table_exists(db, "explore_scholar_watches") or not _table_exists(
        db, "watch_authors"
    ):
        return False
    row = db.execute(
        """SELECT 1 FROM explore_scholar_watches m
           JOIN watch_authors w ON w.id=m.watch_id
           WHERE m.scholar_id=? AND m.active=1 AND w.enabled=1 LIMIT 1""",
        (scholar_id,),
    ).fetchone()
    return bool(row)


def _ensure_decision_tables(db) -> None:
    if not _table_exists(db, "explore_author_decisions"):
        db.execute(
            """CREATE TABLE IF NOT EXISTS explore_author_decisions(
               identity TEXT NOT NULL, paper_key TEXT NOT NULL, decision TEXT NOT NULL,
               updated TEXT, PRIMARY KEY(identity,paper_key))"""
        )
    if not _table_exists(db, "explore_author_baselines"):
        db.execute(
            """CREATE TABLE IF NOT EXISTS explore_author_baselines(
               eid INTEGER NOT NULL, version INTEGER NOT NULL, key TEXT NOT NULL,
               baseline TEXT, PRIMARY KEY(eid,version,key))"""
        )


def get_scholar(db, author_id) -> dict | None:
    aid = normalize_author_id(author_id)
    if not _table_exists(db, "explore_scholars"):
        return None
    row = db.execute(
        "SELECT profile FROM explore_scholars WHERE id=?", (aid,)
    ).fetchone()
    if not row:
        # Historical explorations may still point to a consolidated bookmark.
        return next((s for s in list_scholars(db)
                     if (s.get("author_profile") or {}).get("selected_ids_only")
                     and aid in _profile_ids(s)), None)
    try:
        profile = json.loads(row[0] or "{}")
    except ValueError:
        return None
    if not isinstance(profile, dict):
        return None
    profile = dict(profile)
    profile["watching"] = _watching(db, aid)
    return profile


def list_scholars(db) -> list[dict]:
    try:
        if not _table_exists(db, "explore_scholars"):
            return []
        rows = db.execute(
            "SELECT id,profile FROM explore_scholars ORDER BY updated DESC,id"
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise
    out = []
    for row in rows:
        try:
            profile = json.loads(row[1] or "{}")
        except ValueError:
            continue
        if not isinstance(profile, dict) or not profile.get("id"):
            continue
        profile = dict(profile)
        profile["watching"] = _watching(db, profile["id"])
        out.append(profile)
    return out


def _scholar_field_text(value) -> str:
    if isinstance(value, list):
        value = value[0] if value else ""
    if value is None:
        return ""
    return " ".join(str(value).split()).casefold()


def _scholar_profile_value(profile: dict, field: str) -> str:
    if not isinstance(profile, dict):
        return ""
    if field == "orcid":
        values = profile.get("orcids")
        return _scholar_field_text(values)
    if field == "alias":
        values = profile.get("aliases")
        return _scholar_field_text(values)
    if field == "affiliation":
        return _scholar_field_text(
            profile.get("institution") or profile.get("affiliation") or ""
        )
    return _scholar_field_text(profile.get(field))


def _manual_scholar_corrections(previous: dict, old_profile: dict) -> dict:
    """Detect display fields manually corrected relative to the stored profile."""
    protected = {}
    for field in ("name", "alias", "orcid", "institution", "department", "homepage", "affiliation"):
        old_value = previous.get(field)
        if _scholar_field_text(old_value) and (
            _scholar_field_text(old_value) != _scholar_profile_value(old_profile, field)
        ):
            protected[field] = old_value
    return protected


def save_scholar(
    db, author, stamp: str, author_profile=None, *,
    profile_scholar_id="", profile_eid="",
) -> dict:
    _ensure_schema(db)
    profile = sanitize_candidate(author)
    existing = db.execute(
        "SELECT profile FROM explore_scholars WHERE id=?", (profile["id"],)
    ).fetchone()
    if existing:
        try:
            previous = json.loads(existing[0] or "{}")
        except ValueError:
            previous = {}
        # Keep previously stored display fields that are omitted in an update,
        # and preserve manual corrections when a refreshed profile is attached.
        if isinstance(previous, dict):
            old_profile = (
                previous.get("author_profile")
                if isinstance(previous.get("author_profile"), dict)
                else {}
            )
            if old_profile.get("selected_ids_only") and set(_profile_ids(previous)) - set(profile["author_ids"]):
                raise ValueError("已有合并档案包含本次未选的编号，不能用单份档案覆盖。")
            protected = _manual_scholar_corrections(previous, old_profile)
            merged = dict(previous)
            merged.update(profile)
            for field, old_value in protected.items():
                incoming = profile.get(field)
                expected = _scholar_profile_value(old_profile, field)
                if not _scholar_field_text(incoming) or (
                    expected and _scholar_field_text(incoming) == expected
                ):
                    merged[field] = old_value
            profile = merged
    if author_profile is not None:
        profile["author_profile"] = sanitize_profile(author_profile)
    elif isinstance(profile.get("author_profile"), dict):
        profile["author_profile"] = sanitize_profile(profile["author_profile"])
    if profile_scholar_id:
        try:
            profile["profile_scholar_id"] = normalize_author_id(profile_scholar_id)
        except ValueError:
            pass
    elif author_profile is not None:
        profile.setdefault("profile_scholar_id", profile["id"])
    if profile_eid not in (None, ""):
        try:
            peid = int(profile_eid)
        except (TypeError, ValueError):
            peid = 0
        if peid > 0:
            profile["profile_eid"] = peid
    if existing:
        db.execute(
            "UPDATE explore_scholars SET profile=?,updated=? WHERE id=?",
            (json.dumps(profile, ensure_ascii=False), stamp, profile["id"]),
        )
    else:
        db.execute(
            "INSERT INTO explore_scholars(id,profile,created,updated) VALUES(?,?,?,?)",
            (
                profile["id"],
                json.dumps(profile, ensure_ascii=False),
                stamp,
                stamp,
            ),
        )
    return profile


def merge_bookmarks(db, candidate: dict) -> dict | None:
    """Consolidate explicitly selected bookmarks inside the caller's save transaction."""
    ids = candidate["author_ids"]
    chosen = set(ids)
    previous = []
    for saved in list_scholars(db):
        saved_ids = set(_profile_ids(saved))
        if not chosen.intersection(saved_ids):
            continue
        if not saved_ids.issubset(chosen):
            raise ValueError("已有学者包含本次未选的编号，请核对并勾选完整档案再合并。")
        previous.append(saved)
    if not previous:
        return None

    # Reuse an existing bookmark key even if the user checked cards in reverse order.
    anchor = next((s for s in previous if s["id"] == candidate["id"]), previous[0])
    key = anchor["id"]
    candidate["id"] = key
    candidate["author_ids"] = [key, *(oid for oid in ids if oid != key)]
    sources = [candidate, *previous]
    for field in ("affiliations", "coauthors", "evidence", "conflicts"):
        candidate[field] = list(dict.fromkeys(x for src in sources for x in src.get(field) or []))
    papers = {}
    for src in sources:
        for paper in src.get("papers") or []:
            token = (paper.get("doi") or paper.get("title") or "").strip().casefold()
            if token:
                papers.setdefault(token, paper)
    candidate["papers"] = list(papers.values())
    profiles = [s["author_profile"] for s in previous if isinstance(s.get("author_profile"), dict)]
    for saved in previous:
        if saved["id"] == key:
            continue
        # Transfer ownership, not subscription state. Never toggle a user's watches here.
        db.execute("""INSERT INTO explore_scholar_watches
                   (scholar_id,openalex_id,watch_id,owned,previous_enabled,active,created)
                   SELECT ?,openalex_id,watch_id,owned,previous_enabled,active,created
                   FROM explore_scholar_watches WHERE scholar_id=?
                   ON CONFLICT(scholar_id,openalex_id) DO UPDATE SET
                     watch_id=excluded.watch_id,owned=excluded.owned,
                     previous_enabled=excluded.previous_enabled,active=excluded.active
                   WHERE excluded.active > active OR (excluded.active=active AND excluded.owned>owned)""",
                   (key, saved["id"]))
        db.execute("DELETE FROM explore_scholar_watches WHERE scholar_id=?", (saved["id"],))
        remove_scholar(db, saved["id"])
    if not profiles:
        return None
    combined = dict(profiles[0])
    for field in ("aliases", "emails", "coauthors", "topics", "history", "grants", "references"):
        combined[field] = []
        for prof in profiles:
            for entry in prof.get(field) or []:
                if entry not in combined[field]:
                    combined[field].append(entry)
    return sanitize_profile(combined)


def remove_scholar(db, author_id) -> None:
    aid = normalize_author_id(author_id)
    _ensure_schema(db)
    # A bookmark and its subscriptions have independent lifetimes. Keep the
    # mapping so a later re-save can still manage the original watch rows.
    db.execute("DELETE FROM explore_scholars WHERE id=?", (aid,))


def _watch_ids(profile: dict) -> list[str]:
    ids = [normalize_author_id(profile.get("id"))]
    for raw in profile.get("author_ids") or []:
        aid = normalize_author_id(raw)
        if aid not in ids:
            ids.append(aid)
    return ids


def watch_scholar(db, author_id, enabled: bool, stamp: str) -> None:
    aid = normalize_author_id(author_id)
    _ensure_schema(db)
    row = db.execute(
        "SELECT profile FROM explore_scholars WHERE id=?", (aid,)
    ).fetchone()
    if not row:
        raise ValueError("找不到已保存的学者档案")
    try:
        profile = json.loads(row[0] or "{}")
    except ValueError:
        raise ValueError("已保存的学者档案无效") from None
    name = _clean_text(profile.get("name"), MAX_TEXT) or aid
    ids = _watch_ids(profile)
    if enabled:
        for oid in ids:
            mapping = db.execute(
                """SELECT watch_id,owned,previous_enabled,active
                   FROM explore_scholar_watches
                   WHERE scholar_id=? AND openalex_id=?""",
                (aid, oid),
            ).fetchone()
            watch = None
            if mapping and mapping["watch_id"]:
                watch = db.execute(
                    "SELECT id,enabled FROM watch_authors WHERE id=?",
                    (mapping["watch_id"],),
                ).fetchone()
            if watch is None:
                watch = db.execute(
                    """SELECT id,enabled FROM watch_authors
                       WHERE upper(coalesce(openalex_id,''))=? ORDER BY id LIMIT 1""",
                    (oid.upper(),),
                ).fetchone()
            if watch is not None:
                wid = watch["id"]
                current = 1 if int(watch["enabled"] or 0) else 0
                same_row = bool(mapping and mapping["watch_id"] == wid)
                if not same_row:
                    # Either no mapping yet or the originally mapped row was
                    # deleted and another (independent) row now owns this ID.
                    if not current:
                        db.execute(
                            "UPDATE watch_authors SET enabled=1 WHERE id=?",
                            (wid,),
                        )
                    if mapping is None:
                        db.execute(
                            """INSERT INTO explore_scholar_watches(
                                   scholar_id,openalex_id,watch_id,owned,
                                   previous_enabled,active,created)
                               VALUES(?,?,?,0,?,1,?)""",
                            (aid, oid, wid, current, stamp),
                        )
                    else:
                        db.execute(
                            """UPDATE explore_scholar_watches
                               SET watch_id=?,owned=0,previous_enabled=?,active=1
                               WHERE scholar_id=? AND openalex_id=?""",
                            (wid, current, aid, oid),
                        )
                elif int(mapping["owned"] or 0):
                    if not current:
                        db.execute(
                            "UPDATE watch_authors SET enabled=1 WHERE id=?",
                            (wid,),
                        )
                    db.execute(
                        """UPDATE explore_scholar_watches
                           SET watch_id=?,active=1 WHERE scholar_id=? AND openalex_id=?""",
                        (wid, aid, oid),
                    )
                elif int(mapping["active"] or 0):
                    # Already actively mapped; repeated enable is idempotent.
                    # Never override manual changes the user made to an
                    # independent watch_authors row.
                    db.execute(
                        """UPDATE explore_scholar_watches
                           SET watch_id=?,active=1
                           WHERE scholar_id=? AND openalex_id=?""",
                        (wid, aid, oid),
                    )
                else:
                    if not current:
                        db.execute(
                            "UPDATE watch_authors SET enabled=1 WHERE id=?",
                            (wid,),
                        )
                    db.execute(
                        """UPDATE explore_scholar_watches
                           SET watch_id=?,previous_enabled=?,active=1
                           WHERE scholar_id=? AND openalex_id=?""",
                        (wid, current, aid, oid),
                    )
            else:
                cursor = db.execute(
                    """INSERT INTO watch_authors(name,openalex_id,enabled)
                       VALUES(?,?,1)""",
                    (name, oid),
                )
                watch_id = cursor.lastrowid
                if mapping is None:
                    db.execute(
                        """INSERT INTO explore_scholar_watches(
                               scholar_id,openalex_id,watch_id,owned,
                               previous_enabled,active,created)
                           VALUES(?,?,?,1,1,1,?)""",
                        (aid, oid, watch_id, stamp),
                    )
                else:
                    db.execute(
                        """UPDATE explore_scholar_watches
                           SET watch_id=?,owned=1,previous_enabled=1,active=1
                           WHERE scholar_id=? AND openalex_id=?""",
                        (watch_id, aid, oid),
                    )
    else:
        rows = db.execute(
            """SELECT openalex_id,watch_id,owned,previous_enabled,active
               FROM explore_scholar_watches WHERE scholar_id=?""",
            (aid,),
        ).fetchall()
        for mapping in rows:
            watch_id = mapping["watch_id"]
            if watch_id and int(mapping["active"] or 0):
                if int(mapping["owned"] or 0):
                    db.execute(
                        "UPDATE watch_authors SET enabled=0 WHERE id=?",
                        (watch_id,),
                    )
                else:
                    restore = 1 if mapping["previous_enabled"] else 0
                    db.execute(
                        "UPDATE watch_authors SET enabled=? WHERE id=?",
                        (restore, watch_id),
                    )
            db.execute(
                """UPDATE explore_scholar_watches SET active=0
                   WHERE scholar_id=? AND openalex_id=?""",
                (aid, mapping["openalex_id"]),
            )


def _saved_names(profile: dict) -> list[str]:
    names = []
    for field in ("name", "alias"):
        value = " ".join(str(profile.get(field) or "").split())
        if value and value not in names:
            names.append(value)
    return names


def _profile_ids(profile: dict) -> list[str]:
    ids = []
    for raw in [profile.get("id"), *(profile.get("author_ids") or [])]:
        try:
            aid = normalize_author_id(raw)
        except ValueError:
            continue
        if aid not in ids:
            ids.append(aid)
    return ids


def _profile_matches(profile: dict, query: str) -> bool:
    text = str(query or "").strip()
    if not text:
        return False
    upper = text.upper()
    short = upper.rsplit("/", 1)[-1]
    if re.fullmatch(r"A\d+", short) and short in _profile_ids(profile):
        return True
    orcid = explore_authors.normalize_orcid(text)
    if orcid and orcid == profile.get("orcid"):
        return True
    for name in _saved_names(profile):
        if explore_authors.name_matches(name, text) or explore_authors.name_matches(
            text, name
        ):
            return True
        qnorm = explore_authors.normalize_name(text)
        nnorm = explore_authors.normalize_name(name)
        if qnorm and nnorm and (qnorm == nnorm or qnorm in nnorm or nnorm in qnorm):
            return True
    return False


def _profile_institution_match(profile: dict, institution: str) -> bool:
    hint = explore_authors.normalize_name(institution)
    if not hint:
        return False
    values = [
        profile.get("institution") or "",
        profile.get("affiliation") or "",
        *(profile.get("affiliations") or []),
    ]
    return explore_authors._affiliation_match(values, hint)


def _remote_ids(candidate: dict) -> list[str]:
    ids = []
    for raw in [candidate.get("id"), *(candidate.get("author_ids") or [])]:
        try:
            aid = normalize_author_id(raw)
        except ValueError:
            continue
        if aid not in ids:
            ids.append(aid)
    return ids


def _is_conflict_profile(item: dict) -> bool:
    if str(item.get("confidence") or "").strip().lower() == "conflict":
        return True
    return bool(item.get("conflicts"))


def _same_profile(remote: dict, saved: dict) -> bool:
    if set(_remote_ids(remote)) & set(_profile_ids(saved)):
        return True
    if (saved.get("author_profile") or {}).get("selected_ids_only"):
        return False
    # A conflict candidate may carry a shared/possibly wrong ORCID; without a
    # common OpenAlex id it must stay distinct from a saved scholar instead of
    # being auto-merged by ORCID alone.
    if _is_conflict_profile(remote) or _is_conflict_profile(saved):
        return False
    orcid = explore_authors.normalize_orcid(remote.get("orcid"))
    return bool(orcid and orcid == saved.get("orcid"))


def _mark_saved(candidate: dict, saved: dict) -> dict:
    out = dict(candidate)
    out["saved"] = True
    evidence = list(out.get("evidence") or [])
    marker = "来自保存的我的学者档案（本地记录）"
    if marker not in evidence:
        evidence.append(marker)
    out["evidence"] = evidence
    # A fresh individual result must not inherit other cards' IDs or papers.
    # Quick reuse from the saved scholar still carries the whole group.
    if _remote_ids(out) and (saved.get("author_profile") or {}).get("selected_ids_only"):
        return out
    for field in (
        "alias",
        "institution",
        "department",
        "homepage",
        "confidence",
        "conflicts",
        "papers",
        "coauthors",
        "orcid",
        "affiliation",
        "affiliations",
        "works_count",
    ):
        if field in saved and out.get(field) in (None, "", [], {}):
            out[field] = saved[field]
    remote_ids = _remote_ids(out)
    merged_ids = list(remote_ids)
    for aid in _profile_ids(saved):
        if aid not in merged_ids:
            merged_ids.append(aid)
    if len(merged_ids) > 1:
        out["author_ids"] = merged_ids[:MAX_AUTHOR_IDS]
    return out


def merge_discovered(
    result: dict,
    scholars: list[dict],
    *,
    query: str,
    institution: str = "",
) -> dict:
    """Combine locally saved scholars into discovery cards without confirmation."""
    base = dict(result) if isinstance(result, dict) else {}
    authors = []
    for item in base.get("authors") or []:
        if not isinstance(item, dict):
            continue
        candidate = dict(item)
        if candidate.get("homepage") not in (None, ""):
            try:
                candidate["homepage"] = validate_homepage(candidate.get("homepage"))
            except ValueError:
                candidate["homepage"] = ""
        authors.append(candidate)
    warnings = [str(w) for w in (base.get("warnings") or []) if str(w or "").strip()]
    saved_matches = [
        s for s in (scholars or []) if isinstance(s, dict) and _profile_matches(s, query)
    ]
    if not saved_matches:
        base["authors"] = authors
        base["warnings"] = warnings
        return base
    used: set[str] = set()
    merged_authors: list[dict] = []
    for candidate in authors:
        matched = next(
            (s for s in saved_matches if _same_profile(candidate, s)), None
        )
        if matched is not None:
            used.add(str(matched.get("id") or ""))
            merged_authors.append(_mark_saved(candidate, matched))
        else:
            merged_authors.append(candidate)
    local_cards: list[dict] = []
    for saved in saved_matches:
        sid = str(saved.get("id") or "")
        if sid in used:
            continue
        card = dict(saved)
        card.pop("watching", None)
        card = _mark_saved(card, saved)
        local_cards.append(card)
    combined = [*merged_authors, *local_cards]
    if combined:
        indexed = list(enumerate(combined))

        def order(entry):
            index, item = entry
            saved = bool(item.get("saved"))
            inst = _profile_institution_match(item, institution)
            return (
                0 if saved and inst else 1 if saved else 2,
                index,
            )

        combined = [item for _index, item in sorted(indexed, key=order)]
    marker = "已结合我的学者档案中的本地匹配记录，请核对身份后选择"
    if marker not in warnings:
        warnings.append(marker)
    base["authors"] = combined
    base["warnings"] = warnings
    return base


def decision_identity(author_id="", profile=None, author_name="", author_ids=None) -> str:
    """Stable scholar identity for manual decisions (isolates same-name authors)."""
    raw_ids = []
    if isinstance(author_ids, list):
        raw_ids.extend(author_ids)
    raw_ids.append(author_id)
    for raw in raw_ids:
        try:
            return normalize_author_id(raw)
        except ValueError:
            continue
    profile = profile if isinstance(profile, dict) else {}
    name = (
        explore_authors.normalize_name(author_name)
        or explore_authors.normalize_name(profile.get("name"))
    )
    institution = explore_authors.normalize_name(profile.get("institution"))
    if not name:
        return ""
    digest = hashlib.sha1(f"{name}|{institution}".encode("utf-8")).hexdigest()[:24]
    return "profile:" + digest


def load_decisions(db, identity: str) -> dict:
    if not identity or not _table_exists(db, "explore_author_decisions"):
        return {}
    try:
        rows = db.execute(
            "SELECT paper_key,decision FROM explore_author_decisions WHERE identity=?",
            (identity,),
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    out = {}
    for row in rows:
        key = str(row[0] or "").strip().lower()
        decision = str(row[1] or "").strip().lower()
        if key and decision in _DECISIONS:
            out[key] = decision
    return out


def save_decision(db, identity: str, paper_key: str, decision: str, stamp: str) -> None:
    if not identity:
        raise ValueError("缺少可识别的作者身份")
    key = str(paper_key or "").strip().lower()
    if not key or len(key) > 400:
        raise ValueError("无效的论文键")
    decision = str(decision or "").strip().lower()
    if decision not in ("confirmed", "excluded", "reset"):
        raise ValueError("作者判定须为 confirmed、excluded 或 reset")
    _ensure_decision_tables(db)
    if decision == "reset":
        db.execute(
            "DELETE FROM explore_author_decisions WHERE identity=? AND paper_key=?",
            (identity, key),
        )
        return
    db.execute(
        """INSERT INTO explore_author_decisions(identity,paper_key,decision,updated)
           VALUES(?,?,?,?)
           ON CONFLICT(identity,paper_key) DO UPDATE SET
             decision=excluded.decision,updated=excluded.updated""",
        (identity, key, decision, stamp),
    )


def load_baseline(db, eid: int, version: int, key: str):
    if not _table_exists(db, "explore_author_baselines"):
        return None
    try:
        row = db.execute(
            "SELECT baseline FROM explore_author_baselines WHERE eid=? AND version=? AND key=?",
            (int(eid), int(version), str(key)),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    try:
        return json.loads(row[0]) if row[0] else None
    except ValueError:
        return None


def save_baseline(db, eid: int, version: int, key: str, baseline) -> None:
    _ensure_decision_tables(db)
    db.execute(
        """INSERT OR IGNORE INTO explore_author_baselines(eid,version,key,baseline)
           VALUES(?,?,?,?)""",
        (
            int(eid),
            int(version),
            str(key),
            json.dumps(baseline, ensure_ascii=False) if baseline is not None else "",
        ),
    )
