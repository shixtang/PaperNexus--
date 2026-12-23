"""Local library membership is independent of harvesting, scoring and deduplication."""

import sqlite3
from collections.abc import Iterable


def promote(conn: sqlite3.Connection, ids: Iterable[int]) -> int:
    """Save or restore existing records in the caller's transaction, without copying rows."""
    unique = list(dict.fromkeys(ids))
    if not unique:
        return 0
    if any(type(i) is not int or not 0 < i < 2**63 for i in unique):
        raise ValueError("无效文献编号")
    changed = 0
    for start in range(0, len(unique), 500):
        page = unique[start:start + 500]
        params = ",".join("?" for _ in page)
        changed += conn.execute(
            f"UPDATE articles SET in_library=1, library_removed_at=NULL WHERE id IN ({params}) "
            "AND (in_library=0 OR library_removed_at IS NOT NULL)", page,
        ).rowcount
    return changed


def migrate_membership(conn: sqlite3.Connection, *, had_source: bool) -> None:
    """Backfill only once. Unknown provenance and traces of user activity stay private."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if any(r[1] == "in_library" for r in conn.execute("PRAGMA table_info(articles)")):
            return
        conn.execute("ALTER TABLE articles ADD COLUMN in_library INTEGER NOT NULL DEFAULT 1")
        if not had_source:
            # Old schemas acquired an artificial default of rss during column migration.
            return
        conn.execute("""
            UPDATE articles SET in_library=0
            WHERE discovered_via IN ('rss','openalex_query','citation_watch','author_watch','crossref_journal')
              AND COALESCE(score_model, '') != 'manual'
              AND COALESCE(score_basis, '') != 'manual'
              AND library_removed_at IS NULL AND COALESCE(starred, 0)=0
              AND trim(COALESCE(note,''))='' AND trim(COALESCE(tags,''))=''
              AND trim(COALESCE(read_status,''))='' AND trim(COALESCE(relevance_feedback,''))=''
              AND trim(COALESCE(zotero_key,''))=''
              AND id NOT IN (SELECT article_id FROM topic_papers)
              AND id NOT IN (SELECT article_id FROM chat_messages)
              AND id NOT IN (SELECT article_id FROM highlights)
              AND id NOT IN (SELECT article_id FROM watched_seeds)
              AND id NOT IN (
                  SELECT CAST(j.value AS INTEGER)
                  FROM compare_results r, json_each(CASE WHEN json_valid(r.article_ids)
                                                      THEN r.article_ids ELSE '[]' END) j
                  WHERE j.type IN ('integer', 'text')
              )
        """)
