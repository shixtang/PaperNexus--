"""Recover journal metadata by exact DOI without rewriting papers, scores, or versions."""
from __future__ import annotations

import json
import re
from core.paper_identity import citation_doi, doi_key
from utils.explore_ranks import serials


def save(db, paper, *, article_id=None, source="record"):
    ids = serials(paper)
    doi = doi_key(paper.get("doi"))
    if not ids or not (doi or article_id):
        return
    key = doi or f"article:{article_id}"
    db.execute("""INSERT INTO journal_links(key,journal,ids,source) VALUES(?,?,?,?)
        ON CONFLICT(key) DO UPDATE SET journal=excluded.journal, ids=excluded.ids,
        source=excluded.source, updated=CURRENT_TIMESTAMP""",
        (key, str(paper.get("journal") or "")[:500], json.dumps(ids), source))


def enrich(db, papers, *, library=False):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='journal_links'").fetchone():
        return
    keys = {}
    for p in papers:
        if p.get("journal_issns") and p.get("journal"):
            continue
        key = doi_key(p.get("doi"))
        if not key and library and p.get("id"):
            key = f"article:{p['id']}"
        if key:
            keys.setdefault(key, []).append(p)
    ordered = list(keys)
    for start in range(0, len(ordered), 400):
        batch = ordered[start:start+400]
        marks = ",".join("?" for _ in batch)
        for key, name, raw_ids, source in db.execute(
            f"SELECT key,journal,ids,source FROM journal_links WHERE key IN ({marks})", batch
        ):
            try:
                ids = json.loads(raw_ids)
            except (ValueError, TypeError):
                continue
            if not isinstance(ids, list):
                continue
            for paper in keys[key]:
                if not serials(paper):
                    paper["journal_issns"] = ids
                if not paper.get("journal") and name:
                    if library:
                        paper["resolved_journal"] = name
                    else:
                        paper["journal"] = name
                paper["journal_metadata_source"] = source


def supplement(explorer, eid, version, keys):
    from core import explore_search
    from integrations import openalex
    if explorer.readonly:
        raise ValueError("只读模式不能补全期刊信息")
    if eid <= 0 or version <= 0:
        raise ValueError("请指定探索及版本")
    if not isinstance(keys, list) or not keys or len(keys) > 500 or not all(isinstance(k, str) for k in keys):
        raise ValueError("请选择本版的 1 至 500 条记录")
    details = explorer.read(eid, version)
    by_key = {p["key"]: p for p in details["papers"]}
    if any(k not in by_key for k in keys):
        raise ValueError("论文不属于当前探索版本")
    pending = set()
    for key in keys:
        paper = by_key[key]
        doi = citation_doi(paper.get("doi"))
        if (paper.get("journal_match") in ("incomplete", "unlisted") and not serials(paper)
                and doi and not re.search(r"[|,:]", doi)):
            pending.add(doi)
    ordered = sorted(pending)
    recovered, failed = {}, 0
    for start in range(0, len(ordered), 40):
        batch = ordered[start:start+40]
        try:
            works, meta = openalex.search_works_raw("doi:"+"|".join(batch), per_page=50, page=1, timeout=12)
            if meta.get("complete") is False:
                failed += 1
            for raw in works:
                if not isinstance(raw, dict) or doi_key(raw.get("doi")) not in batch:
                    continue
                paper = explore_search._paper("openalex", raw)
                if serials(paper):
                    recovered[doi_key(paper["doi"])] = paper
        except Exception:
            failed += 1
    if recovered:
        with explorer.connection() as db:
            for p in recovered.values():
                save(db, p, source="openalex-doi")
    return dict(ok=True, checked=len(ordered), filled=len(recovered), failed_batches=failed)
