"""Candidate abstract fetch/translation tests use an in-memory DB and offline mocks."""
import sqlite3
import unittest
from unittest.mock import patch

from core import candidate_read as cr, explore_ai, track_profiles as profiles
from core.db import Database


class CandidateAbstractTests(unittest.TestCase):
    def setUp(self):
        db = Database(":memory:")
        self.addCleanup(db.close)
        self.conn = db._memory_conn
        self.conn.row_factory = sqlite3.Row
        profiles.init_schema(self.conn)
        cr.init_schema(self.conn)
        self.pid = profiles.save_profile(self.conn, dict(
            name="Adsorption", topics=["gas adsorption"], sources=["rss"]))["id"]
        self.config = {
            "llm": {"provider": "custom", "custom": {"model": "my-model"}},
            "research_topics": ["global topic"],
        }
        with self.conn:
            self.conn.execute("""INSERT INTO articles
                (id,title,abstract,doi,discovered_via,note,in_library) VALUES
                (1,'Overview',NULL,'10.1234/Mixed','rss','private',0),
                (2,'Auto fetch',NULL,'10.1234/auto','rss','private',0),
                (3,'Existing','Known abstract','10.1234/known','rss','private',0),
                (4,'No DOI',NULL,NULL,'rss','private',0),
                (5,'Outside','Other paper','10.1234/out','openalex_query','private',1)""")

    def action(self, aid, action="fetch", pid=None):
        return cr.abstract_action(
            self.conn, self.config, self.pid if pid is None else pid, aid, action)

    def test_fetch_persists_article_and_cache_without_overwrite(self):
        with patch("core.abstract_sources.lookup") as lookup:
            lookup.return_value = {
                "10.1234/mixed": {
                    "abstract": "Fetched abstract",
                    "abstract_source": "Crossref",
                    "abstract_url": "https://example.test/work",
                }
            }
            result = self.action(1)
            self.assertEqual(result, {
                "abstract": "Fetched abstract",
                "abstract_source": "Crossref",
                "abstract_zh": "",
                "abstract_model": "",
            })
            self.assertTrue(all(isinstance(v, str) for v in result.values()))
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual(lookup.call_args.args[0][0]["doi"], "10.1234/Mixed")
            row = self.conn.execute("SELECT abstract FROM articles WHERE id=1").fetchone()
            self.assertEqual(row[0], "Fetched abstract")
            cached = self.conn.execute(
                "SELECT original,source FROM explore_abstracts WHERE key='10.1234/mixed'"
            ).fetchone()
            self.assertEqual(tuple(cached), ("Fetched abstract", "Crossref"))
            # Second fetch reuses the article/cache without network.
            self.assertEqual(self.action(1), result)
            self.assertEqual(lookup.call_count, 1)
            # Existing article abstract is reused, never overwritten.
            existing = self.action(3)
            self.assertEqual(existing["abstract"], "Known abstract")
            self.assertEqual(existing["abstract_source"], "")
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual(self.conn.execute(
                "SELECT abstract FROM articles WHERE id=3").fetchone()[0], "Known abstract")

    def test_translate_auto_fetch_reuse_and_source_invalidation(self):
        with patch("core.abstract_sources.lookup") as lookup, \
                patch("core.explore_ai._complete") as complete:
            lookup.return_value = {
                "10.1234/auto": {
                    "abstract": "Auto abstract",
                    "abstract_source": "OpenAlex",
                }
            }
            complete.side_effect = ["第一版中文译文", "更新中文译文"]
            first = self.action(2, "translate")
            self.assertEqual(first, {
                "abstract": "Auto abstract",
                "abstract_source": "OpenAlex",
                "abstract_zh": "第一版中文译文",
                "abstract_model": "my-model",
            })
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual(complete.call_count, 1)
            # Same original abstract reuses cached translation.
            self.assertEqual(self.action(2, "translate"), first)
            self.assertEqual(self.action(2, "fetch"), first)
            self.assertEqual(complete.call_count, 1)
            # Dashboard attachment reads caches only.
            page = [dict(id=2, title="Auto fetch", abstract="Auto abstract",
                         doi="10.1234/auto")]
            cr.attach_abstracts(self.conn, page)
            self.assertEqual(page[0]["abstract_zh"], "第一版中文译文")
            self.assertEqual(page[0]["abstract_model"], "my-model")
            self.assertEqual(page[0]["abstract_source"], "OpenAlex")
            # Source change invalidates old translation everywhere.
            with self.conn:
                self.conn.execute(
                    "UPDATE articles SET abstract='Changed abstract' WHERE id=2")
            stale = dict(id=2, title="Auto fetch", abstract="Changed abstract",
                         doi="10.1234/auto")
            cr.attach_abstracts(self.conn, [stale])
            self.assertEqual(stale["abstract_zh"], "")
            self.assertEqual(stale["abstract_model"], "")
            self.assertEqual(self.action(2, "fetch")["abstract_zh"], "")
            updated = self.action(2, "translate")
            self.assertEqual(updated["abstract"], "Changed abstract")
            self.assertEqual(updated["abstract_zh"], "更新中文译文")
            self.assertEqual(complete.call_count, 2)
            self.assertEqual(self.conn.execute(
                "SELECT count(*) FROM explore_abstract_translations").fetchone()[0], 2)
            self.assertEqual(self.action(2, "translate")["abstract_zh"], "更新中文译文")
            self.assertEqual(complete.call_count, 2)

    def test_cache_attachment_and_missing_schema_are_safe(self):
        with self.conn:
            self.conn.execute(
                """INSERT INTO explore_abstracts VALUES(?,?,?,?,?,?)""",
                ("10.1234/known", "Cached abstract", "Crossref", "", "now", "[]"))
            self.conn.execute(
                """INSERT INTO explore_abstract_translations VALUES(?,?,?,?,?)""",
                ("10.1234/known", cr.explore_abstracts.digest("Cached abstract"),
                 "缓存译文", "cached-model", "now"))
        item = dict(id=3, title="Existing", abstract="", doi="10.1234/known")
        cr.attach_abstracts(self.conn, [item])
        self.assertEqual(item["abstract"], "Cached abstract")
        self.assertEqual(item["abstract_source"], "Crossref")
        self.assertEqual(item["abstract_zh"], "缓存译文")
        self.assertEqual(item["abstract_model"], "cached-model")
        # GET attachment also works on a read-only connection without cache tables.
        with self.conn:
            self.conn.execute("DROP TABLE explore_abstracts")
            self.conn.execute("DROP TABLE explore_abstract_translations")
        bare = dict(id=3, title="Existing", abstract="Known abstract", doi="10.1234/known")
        cr.attach_abstracts(self.conn, [bare])
        self.assertEqual(bare["abstract_zh"], "")
        self.assertEqual(bare["abstract_source"], "")
        # POST re-ensures explorer cache schemas before use.
        result = self.action(3)
        self.assertEqual(result["abstract"], "Known abstract")
        names = {r[0] for r in self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"explore_abstracts", "explore_abstract_translations"} <= names)

    @patch("core.explore_abstracts.europe_pmc", return_value={})
    @patch("core.explore_abstracts.openaire", return_value={})
    def test_validation_and_unavailable_errors_are_safe(self, openaire, europe_pmc):
        with patch("core.abstract_sources.lookup") as lookup, \
                patch("core.explore_ai._complete") as complete:
            for aid in [True, "1", 0, -1, 99, 5]:
                for action in ("fetch", "translate"):
                    with self.assertRaises(ValueError):
                        self.action(aid, action)
            with self.assertRaises(ValueError):
                self.action(1, "unknown")
            with self.assertRaises(ValueError):
                self.action(4)
            with self.assertRaises(ValueError):
                self.action(4, "translate")
            lookup.assert_not_called()
            complete.assert_not_called()
            # No DOI-derived abstract means no fake summary and no article write.
            lookup.return_value = {"10.1234/mixed": {"abstract": "", "errors": ["none"]}}
            with self.assertRaises(ValueError):
                self.action(1)
            self.assertIsNone(self.conn.execute(
                "SELECT abstract FROM articles WHERE id=1").fetchone()[0])
            self.assertEqual(self.conn.execute(
                "SELECT count(*) FROM explore_abstracts").fetchone()[0], 0)
            lookup.side_effect = RuntimeError("network down")
            with self.assertRaises(ValueError):
                self.action(1)
            lookup.side_effect = None
            lookup.return_value = {}
            complete.side_effect = RuntimeError("model down")
            with self.assertRaises(ValueError):
                self.action(3, "translate")
            self.assertEqual(self.conn.execute(
                "SELECT count(*) FROM explore_abstract_translations").fetchone()[0], 0)
            self.assertEqual(self.conn.execute(
                "SELECT abstract FROM articles WHERE id=3").fetchone()[0], "Known abstract")


if __name__ == "__main__":
    unittest.main()
