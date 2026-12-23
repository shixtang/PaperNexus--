"""On-demand reading cards for tracked candidates. No library or score writes."""
from __future__ import annotations

import hashlib
import json
import threading

from core import explore_abstracts, explore_ai, read_ai
from core.tracking_dashboard import pool_sql, tracking_id


# Avoid concurrent paid requests for the same article from multiple tabs.
_locks = [threading.Lock() for _ in range(32)]


def init_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS candidate_read_cards (
        profile_id INTEGER NOT NULL, article_id INTEGER NOT NULL,
        version TEXT NOT NULL, evidence TEXT NOT NULL, card TEXT NOT NULL,
        PRIMARY KEY (profile_id, article_id, version),
        FOREIGN KEY(article_id) REFERENCES articles(id) ON DELETE CASCADE
    )""")
    for statement in explore_abstracts.SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)


def _digest(*values):
    data = json.dumps(values, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _context(conn, config, pid):
    if pid:
        record = conn.execute("SELECT revision, topics FROM track_profiles WHERE id=?", (pid,)).fetchone()
        if not record:
            raise ValueError("追踪主题不存在。")
        revision, topics = record[0], json.loads(record[1])
    else:
        revision, topics = 0, (config or {}).get("research_topics") or []
    topic = "\n".join(topics)
    return _digest(revision, topic), topic


def _evidence(paper):
    return _digest(paper.get("title") or "", (paper.get("abstract") or "").strip())


def attach_cards(conn, pid, items, config=None):
    """One lookup per dashboard page. Changed abstracts or interests invalidate the card."""
    if not items:
        return
    version, _ = _context(conn, config, pid)
    by_id = {item["id"]: item for item in items}
    for item in items:
        item.pop("reading", None)
    marks = ",".join("?" for _ in by_id)
    for aid, evidence, raw in conn.execute(
        f"""SELECT article_id, evidence, card FROM candidate_read_cards
            WHERE profile_id=? AND version=? AND article_id IN ({marks})""",
        (pid, version, *by_id),
    ):
        if evidence == _evidence(by_id[aid]):
            by_id[aid]["reading"] = json.loads(raw)


def _key(paper):
    doi = str(paper.get("doi") or "").strip().lower()
    if doi:
        return doi
    from core.db import _compute_title_hash
    return "title:" + (_compute_title_hash(paper.get("title") or "") or "")


def _source(conn, key, abstract):
    if not abstract:
        return ""
    row = conn.execute(
        "SELECT source FROM explore_abstracts WHERE key=? AND original=?",
        (key, abstract),
    ).fetchone()
    return str(row[0] or "") if row else ""


def attach_abstracts(conn, items, config=None):
    """Attach cached abstracts and matching translations without network or writes."""
    if not items:
        return
    keys = {item.get("id"): _key(item) for item in items}
    present = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('explore_abstracts','explore_abstract_translations')"
        )
    }
    cached, translations = {}, {}
    unique = tuple(set(keys.values()))
    if unique and "explore_abstracts" in present:
        marks = ",".join("?" for _ in unique)
        for row in conn.execute(
            f"SELECT key, original, source FROM explore_abstracts WHERE key IN ({marks})",
            unique,
        ):
            cached[row[0]] = (str(row[1] or ""), str(row[2] or ""))
    if unique and "explore_abstract_translations" in present:
        marks = ",".join("?" for _ in unique)
        for row in conn.execute(
            f"""SELECT key, digest, translated, model
                FROM explore_abstract_translations WHERE key IN ({marks})""",
            unique,
        ):
            translations[(row[0], row[1])] = (str(row[2] or ""), str(row[3] or ""))
    for item in items:
        key = keys.get(item.get("id"))
        abstract = str(item.get("abstract") or "").strip()
        source = ""
        if not abstract:
            original, cached_source = cached.get(key, ("", ""))
            if original.strip():
                abstract, source = original.strip(), cached_source
        if abstract and cached.get(key, ("", ""))[0].strip() == abstract:
            source = cached[key][1]
        zh, model = "", ""
        if abstract:
            zh, model = translations.get((key, explore_abstracts.digest(abstract)), ("", ""))
        item["abstract"] = abstract
        item["abstract_source"] = str(source or "")
        item["abstract_zh"] = str(zh or "")
        item["abstract_model"] = str(model or "")


def _paper(conn, pid, aid):
    pool, params = pool_sql(conn, pid)
    found = conn.execute(f"SELECT title, abstract, doi FROM {pool} WHERE id=:aid",
                         dict(params, aid=aid)).fetchone()
    if not found:
        raise ValueError("文献不在此主题候选池中，请刷新。")
    return dict(id=aid, title=found[0], abstract=found[1], doi=found[2])


def _reading_paper(conn, pid, aid):
    paper = _paper(conn, pid, aid)
    if not (paper["abstract"] or "").strip():
        attach_abstracts(conn, [paper])
    return paper


def _validate_article_id(article_id):
    if type(article_id) is not int or not 0 < article_id < 2**63:
        raise ValueError("请选择有效的候选文献。")


def read_card(conn, config, pid, article_id):
    """Use the current topic and original title/abstract only. Do not hold SQL locks during inference."""
    pid = tracking_id(pid)
    _validate_article_id(article_id)
    with _locks[article_id % len(_locks)]:
        paper = _reading_paper(conn, pid, article_id)
        version, topic = _context(conn, config, pid)
        attach_cards(conn, pid, [paper], config)
        if "reading" in paper:
            return paper["reading"]
        evidence = _evidence(paper)
        result = read_ai.card(config, paper, "", topic)
        result["model"] = explore_ai.model_name(config)
        with conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            if (_context(conn, config, pid)[0] != version
                    or _evidence(_reading_paper(conn, pid, article_id)) != evidence):
                raise ValueError("研究方向或摘要已更新，请刷新后再试。")
            conn.execute("""INSERT OR REPLACE INTO candidate_read_cards
                (profile_id, article_id, version, evidence, card) VALUES (?,?,?,?,?)""",
                (pid, article_id, version, evidence, json.dumps(result, ensure_ascii=False)))
        return result


def _ensure_abstract(conn, config, paper):
    key = _key(paper)
    abstract = str(paper.get("abstract") or "").strip()
    if abstract:
        return abstract, _source(conn, key, abstract)
    cached = conn.execute(
        "SELECT original, source FROM explore_abstracts WHERE key=?", (key,)
    ).fetchone()
    if cached and str(cached[0] or "").strip():
        text, source = str(cached[0]).strip(), str(cached[1] or "")
        with conn:
            conn.execute(
                """UPDATE articles SET abstract=?
                    WHERE id=? AND trim(coalesce(abstract,''))=''""",
                (text, paper["id"]),
            )
        current = conn.execute("SELECT abstract FROM articles WHERE id=?",
                               (paper["id"],)).fetchone()
        value = str(current[0] or "").strip() if current else ""
        if value and value != text:
            return value, _source(conn, key, value)
        return text, source
    doi = str(paper.get("doi") or "").strip()
    if not doi:
        raise ValueError("缺少 DOI，无法补查原文摘要。")
    from core import abstract_sources
    try:
        records = abstract_sources.lookup(
            [dict(doi=doi, title=paper.get("title") or "", abstract="")], config
        )
    except Exception:
        raise ValueError("原文摘要查询暂不可用，请稍后重试。") from None
    if not isinstance(records, dict):
        raise ValueError("原文摘要查询暂不可用，请稍后重试。")
    entry = records.get(abstract_sources._doi(doi)) or records.get(doi.lower()) or {}
    canonical = abstract_sources._doi(doi)
    if not isinstance(entry, dict) or not canonical:
        raise ValueError("缺少有效 DOI，无法精确补查。")
    if "OpenAlex 已撤稿" in entry.get("errors", []):
        raise ValueError("该文献已有撤稿标记，未补查摘要。")
    if not entry.get("abstract"):
        for lookup in (explore_abstracts.europe_pmc, explore_abstracts.openaire):
            try:
                hit = lookup([canonical]).get(canonical)
            except (explore_abstracts.requests.RequestException, KeyError, ValueError, TypeError):
                continue
            if hit and hit.get("abstract"):
                entry = hit
                break
    text = str(entry.get("abstract") or "").strip()
    if not text:
        raise ValueError("未找到可核验的原文摘要。")
    source = str(entry.get("abstract_source") or "").strip()
    url = str(entry.get("abstract_url") or "").strip()
    errors = entry.get("errors") or []
    with conn:
        conn.execute(
            """INSERT INTO explore_abstracts(key,original,source,url,fetched,errors)
                VALUES(?,?,?,?,?,?)
                ON CONFLICT(key) DO UPDATE SET original=excluded.original,
                source=excluded.source,url=excluded.url,fetched=excluded.fetched,
                errors=excluded.errors WHERE explore_abstracts.original=''""",
            (key, text, source, url, explore_abstracts.now(),
             json.dumps(errors, ensure_ascii=False)),
        )
        conn.execute(
            """UPDATE articles SET abstract=?
                WHERE id=? AND trim(coalesce(abstract,''))=''""",
            (text, paper["id"]),
        )
    current = conn.execute("SELECT abstract FROM articles WHERE id=?",
                           (paper["id"],)).fetchone()
    value = str(current[0] or "").strip() if current else ""
    if value and value != text:
        return value, _source(conn, key, value)
    return text, source


def _translation(conn, key, abstract):
    if not abstract:
        return "", ""
    row = conn.execute(
        "SELECT translated, model FROM explore_abstract_translations WHERE key=? AND digest=?",
        (key, explore_abstracts.digest(abstract)),
    ).fetchone()
    return (str(row[0] or ""), str(row[1] or "")) if row else ("", "")


def _fetch(conn, config, pid, article_id):
    paper = _paper(conn, pid, article_id)
    abstract, source = _ensure_abstract(conn, config, paper)
    zh, model = _translation(conn, _key(paper), abstract)
    return dict(abstract=abstract, abstract_source=source,
                abstract_zh=zh, abstract_model=model)


def _translate(conn, config, pid, article_id):
    paper = _paper(conn, pid, article_id)
    abstract, source = _ensure_abstract(conn, config, paper)
    key = _key(paper)
    zh, model = _translation(conn, key, abstract)
    if zh:
        return dict(abstract=abstract, abstract_source=source,
                    abstract_zh=zh, abstract_model=model)
    try:
        zh = explore_ai.translate_abstract(
            config, dict(title=paper.get("title") or "", abstract=abstract)
        )
    except ValueError:
        raise
    except RuntimeError as exc:
        raise ValueError(str(exc) or "摘要翻译暂不可用，请稍后重试。") from None
    except Exception:
        raise ValueError("摘要翻译暂不可用，请稍后重试。") from None
    if not isinstance(zh, str) or not zh.strip():
        raise ValueError("模型未返回中文摘要译文。")
    zh = zh.strip()
    model = explore_ai.model_name(config)
    current = conn.execute("SELECT abstract FROM articles WHERE id=?",
                           (paper["id"],)).fetchone()
    if not current or str(current[0] or "").strip() != abstract:
        raise ValueError("原文摘要已更新，请刷新后再试。")
    with conn:
        conn.execute(
            """INSERT OR IGNORE INTO explore_abstract_translations
                (key,digest,translated,model,created) VALUES(?,?,?,?,?)""",
            (key, explore_abstracts.digest(abstract), zh, model,
             explore_abstracts.now()),
        )
    return dict(abstract=abstract, abstract_source=source,
                abstract_zh=zh, abstract_model=model)


def fetch_abstract(conn, config, pid, article_id):
    pid = tracking_id(pid)
    _validate_article_id(article_id)
    init_schema(conn)
    with _locks[article_id % len(_locks)]:
        return _fetch(conn, config, pid, article_id)


def translate_abstract(conn, config, pid, article_id):
    pid = tracking_id(pid)
    _validate_article_id(article_id)
    init_schema(conn)
    with _locks[article_id % len(_locks)]:
        return _translate(conn, config, pid, article_id)


def abstract_action(conn, config, pid, article_id, action):
    if action not in ("fetch", "translate"):
        raise ValueError("未知摘要操作。")
    if action == "fetch":
        return fetch_abstract(conn, config, pid, article_id)
    return translate_abstract(conn, config, pid, article_id)
