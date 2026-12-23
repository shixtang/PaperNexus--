"""Candidate decisions and topic runs on the shared local article store."""
import sqlite3
from contextlib import closing

from core import track_profiles as tp
from core.library_membership import promote
from core.tracking_dashboard import pool_sql, tracking_id


def decide(conn, data):
    pid = tracking_id(data.get("profile_id", 0))
    action = data.get("action")
    ids = data.get("ids", [])
    if action not in ("save", "ignore", "restore", "archive"):
        raise ValueError("未知候选操作")
    if action != "archive" and (not isinstance(ids, list) or not 1 <= len(ids) <= 500 or
                                any(type(i) is not int or not 0 < i < 2**63 for i in ids)):
        raise ValueError("请选择 1 到 500 篇候选文献")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        pool, args = pool_sql(conn, pid)
        if action == "archive":
            return conn.execute(f"""INSERT OR IGNORE INTO candidate_decisions(profile_id,article_id,state)
                SELECT :pid,id,'archived' FROM {pool} WHERE NOT ignored AND in_library=0
                AND date(created_at,'localtime') < date('now','localtime','-90 days')""", args).rowcount
        ids = list(dict.fromkeys(ids))
        args.update({f"a{i}": v for i, v in enumerate(ids)})
        marks = ",".join(f":a{i}" for i in range(len(ids)))
        found = conn.execute(f"SELECT count(*) FROM {pool} WHERE id IN ({marks})", args).fetchone()[0]
        if found != len(ids):
            raise ValueError("候选范围已变化，请刷新页面后重试")
        if action == "ignore":
            return conn.execute(f"""INSERT OR IGNORE INTO candidate_decisions(profile_id,article_id,state)
                SELECT :pid,id,'ignored' FROM {pool} WHERE id IN ({marks})""", args).rowcount
        cleared = conn.execute(f"""DELETE FROM candidate_decisions WHERE profile_id=:pid
            AND article_id IN ({marks})""", args).rowcount
        return promote(conn, ids) if action == "save" else cleared


def open_profiles(config):
    conn = sqlite3.connect(config["database"]["path"], timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def archive_due(config, day):
    """Opt-in housekeeping, once per week and topic. Never delete paper records."""
    with closing(open_profiles(config)) as conn:
        due = conn.execute("""SELECT profile_id FROM candidate_archive_rules
            WHERE last_run IS NULL OR julianday(?) - julianday(last_run) >= 7""", (day,)).fetchall()
        for row in due:
            decide(conn, {"profile_id": row[0], "action": "archive"})
            with conn:
                conn.execute("UPDATE candidate_archive_rules SET last_run=? WHERE profile_id=?", (day, row[0]))


def scheduled_profiles(config):
    with closing(open_profiles(config)) as conn:
        return [p for p in tp.list_profiles(conn) if p["enabled"]]


def run_profiles(config, profiles, day, period, remaining=0):
    """Share the daily scoring budget. Weekly snapshots never start model calls."""
    results = []
    if not profiles:
        return results
    with closing(open_profiles(config)) as conn:
        for i, p in enumerate(profiles):
            row = dict(profile_id=p["id"], name=p["name"], period=period)
            results.append(row)
            try:
                current = tp.get_profile(conn, p["id"])
                if not current["enabled"] or current["revision"] != p["revision"]:
                    row["skipped"] = True
                    continue
                if remaining and period == "daily" and (current["pending"] or current["has_new_abstract"]):
                    allowance = (remaining + len(profiles)-i-1) // (len(profiles)-i)
                    row.update(tp.score_profile(conn, config, p["id"], allowance))
                    remaining -= row["attempted"]
                report = tp.make_report(conn, p["id"], period, day)
                row.update(report_id=report["id"], selected=len(report["items"]))
            except (ValueError, sqlite3.Error):
                row["error"] = "主题运行未完成，请检查配置和任务状态"
                remaining = 0
    return results
