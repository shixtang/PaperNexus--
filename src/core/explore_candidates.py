"""Version-scoped candidate snapshots, independent of saved hits and articles."""
from __future__ import annotations

import json

SCHEMA = """
CREATE TABLE IF NOT EXISTS explore_candidates(
 eid INTEGER, version INTEGER, key TEXT, round INTEGER, rank INTEGER, selected INTEGER, paper TEXT NOT NULL,
 PRIMARY KEY(eid,version,key),
 FOREIGN KEY(eid,version) REFERENCES explore_versions(eid,version) ON DELETE CASCADE);
CREATE INDEX IF NOT EXISTS explore_candidate_order ON explore_candidates(eid,version,round,rank,key);
CREATE TABLE IF NOT EXISTS explore_recall_state(
 eid INTEGER, version INTEGER, resume TEXT NOT NULL, PRIMARY KEY(eid,version),
 FOREIGN KEY(eid,version) REFERENCES explore_versions(eid,version) ON DELETE CASCADE);
"""


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def summary(snapshot):
    return {k: snapshot[k] for k in (
        "fetched_unique", "eligible", "selected", "outside_queue", "paths", "rounds",
        "requests", "has_more", "added_candidates", "warnings") if k in snapshot}


def save(db, eid, version, snapshot):
    db.execute("INSERT INTO explore_recall_state VALUES(?,?,?)",
               (eid, version, _dump(snapshot["resume"])))
    db.executemany("INSERT INTO explore_candidates VALUES(?,?,?,?,?,?,?)", (
        (eid, version, p["candidate_key"], p["round"], p["prescreen_rank"],
         int(p["selected"]), _dump(p)) for p in snapshot["candidates"]
    ))


def restore(db, eid, version, info):
    row = db.execute("SELECT resume FROM explore_recall_state WHERE eid=? AND version=?",
                     (eid, version)).fetchone()
    if not row:
        raise ValueError("此版本没有初筛快照")
    rows = db.execute("SELECT paper FROM explore_candidates WHERE eid=? AND version=?", (eid, version))
    return dict(info["prescreen"], resume=json.loads(row[0]), candidates=[json.loads(r[0]) for r in rows])


def page(db, eid, version, *, source="", branch="", selection="", page=1, search=""):
    if not db.execute("SELECT 1 FROM explore_recall_state WHERE eid=? AND version=?",
                      (eid, version)).fetchone():
        raise ValueError("此版本没有初筛快照")
    if selection not in ("", "selected", "outside") or not 1 <= page <= 1000000:
        raise ValueError("无效的候选筛选参数")
    clauses, values = ["eid=?", "version=?"], [eid, version]
    if selection:
        clauses.append("selected=?")
        values.append(int(selection == "selected"))
    if source or branch:
        filters = []
        for field, value in (("source", source), ("branch", branch)):
            if value:
                filters.append(f"json_extract(o.value,'$.{field}')=?")
                values.append(value)
        clauses.append("EXISTS (SELECT 1 FROM json_each(paper,'$.origins') o WHERE " +
                       " AND ".join(filters) + ")")
    if search.strip():
        clauses.append("(instr(lower(json_extract(paper,'$.title')),lower(?)) OR instr(lower(key),lower(?)))")
        values.extend([search.strip()[:300]] * 2)
    base = " FROM explore_candidates WHERE " + " AND ".join(clauses)
    count = db.execute("SELECT count(*)" + base, values).fetchone()[0]
    size = 25
    page = min(page, max(1, (count + size - 1) // size))
    continued = db.execute("SELECT json_extract(info,'$.prescreen.added_candidates') FROM explore_versions "
                           "WHERE eid=? AND version=?", (eid, version)).fetchone()[0] is not None
    order = "rank,key" if continued else "round,rank,key"
    rows = db.execute("SELECT paper" + base + f" ORDER BY {order} LIMIT ? OFFSET ?",
                      [*values, size, (page - 1) * size])
    return dict(page=page, page_size=size, total=count, candidates=[json.loads(r[0]) for r in rows])
