"""Elsevier 摘要 API 与截断/补全链修复的离线回归（全部 mock，不联网、不用真 Key）。"""

import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import requests

import fetchers.oa_fetcher as oa
from core import abstract_sources, explore_abstracts
from integrations import elsevier

DOI = "10.1016/j.molliq.2020.123456"
COMPLETE = (
    "A complete abstract describing the adsorption and separation of ethane "
    "and ethylene over metal-organic frameworks with high selectivity."
)
BODY = (
    "We investigate the adsorption of ethane over metal-organic frameworks "
    "with high selectivity and stability across a range of temperatures and "
    "pressures in this work."
)
SECRET = "SECRET_ELS_KEY_999"


class _Resp:
    def __init__(self, status_code=200, json_data=None, headers=None):
        self.status_code = status_code
        self._json = json_data
        self.headers = headers if headers is not None else {}

    def json(self):
        if self._json is None:
            raise ValueError("no json body")
        return self._json

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


SD_JSON = {
    "full-text-retrieval-response": {
        "coredata": {"dc:description": COMPLETE}
    }
}
SCOPUS_JSON = {
    "abstracts-retrieval-response": {
        "coredata": {"dc:description": COMPLETE}
    }
}


class ElsevierCleanTests(unittest.TestCase):
    def test_clean_strips_prefix_and_copyright(self):
        self.assertEqual(
            elsevier._clean("Abstract: " + BODY + " © 2026 Elsevier B.V. All rights reserved."),
            BODY,
        )
        self.assertEqual(elsevier._clean("ABSTRACT " + BODY), BODY)
        self.assertEqual(elsevier._clean(BODY + " Copyright © 2026 Elsevier Ltd."), BODY)

    def test_clean_short_and_non_string(self):
        self.assertEqual(elsevier._clean("Too short."), "")
        self.assertEqual(elsevier._clean({"a": 1}), "")
        self.assertEqual(elsevier._clean(["x"]), "")
        self.assertEqual(elsevier._clean(None), "")

    def test_is_elsevier_doi(self):
        self.assertTrue(elsevier.is_elsevier_doi("10.1016/j.example"))
        self.assertTrue(elsevier.is_elsevier_doi("https://doi.org/10.1006/j.example"))
        self.assertTrue(elsevier.is_elsevier_doi("doi: 10.1053/j.example"))
        self.assertFalse(elsevier.is_elsevier_doi("10.1234/j.example"))
        self.assertFalse(elsevier.is_elsevier_doi(""))

    def test_api_key_and_inst_token_resolution(self):
        with patch.dict(os.environ, {
            "ELSEVIER_API_KEY": "env-key",
            "ELSEVIER_INST_TOKEN": "env-inst",
        }):
            # 环境变量回退
            self.assertEqual(elsevier.api_key({}), "env-key")
            self.assertEqual(elsevier.api_key(None), "env-key")
            self.assertEqual(elsevier.inst_token({}), "env-inst")
            # config 优先
            self.assertEqual(elsevier.api_key({"elsevier": {"api_key": "cfg-key"}}), "cfg-key")
            self.assertEqual(elsevier.inst_token({"elsevier": {"inst_token": "cfg-inst"}}), "cfg-inst")
            # 占位符视为空
            self.assertEqual(elsevier.api_key({"elsevier": {"api_key": "填入你的key"}}), "")
            self.assertEqual(elsevier.api_key({"elsevier": {"api_key": "YOUR_KEY_123"}}), "")
            self.assertEqual(elsevier.api_key({"elsevier": {"api_key": "example-key"}}), "")
            self.assertEqual(elsevier.inst_token({"elsevier": {"inst_token": "placeholder"}}), "")
            # elsevier 非 dict
            self.assertEqual(elsevier.api_key({"elsevier": "not-a-dict"}), "env-key")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(elsevier.api_key(None), "")
            self.assertEqual(elsevier.inst_token(None), "")


class ElsevierFetchTests(unittest.TestCase):
    def setUp(self):
        elsevier._reset_state()
        self.limiter = MagicMock()
        self.limiter.acquire.return_value = True
        limiter = patch(
            "integrations.elsevier.get_domain_limiter", return_value=self.limiter
        )
        limiter.start()
        self.addCleanup(limiter.stop)

    def test_sciencedirect_success(self):
        with patch(
            "integrations.elsevier.requests.get", return_value=_Resp(200, SD_JSON)
        ) as get:
            result = elsevier.fetch_abstract(DOI, SECRET)
        self.assertEqual(result["abstract"], COMPLETE)
        self.assertEqual(result["abstract_source"], "Elsevier ScienceDirect API")
        self.assertEqual(result["abstract_url"], "https://doi.org/" + DOI)
        self.assertEqual(result["error"], "")
        get.assert_called_once()

    def test_sciencedirect_404_falls_back_to_scopus(self):
        with patch(
            "integrations.elsevier.requests.get",
            side_effect=[_Resp(404), _Resp(200, SCOPUS_JSON)],
        ) as get:
            result = elsevier.fetch_abstract(DOI, SECRET)
        self.assertEqual(result["abstract"], COMPLETE)
        self.assertEqual(result["abstract_source"], "Elsevier Scopus API")
        self.assertEqual(get.call_count, 2)

    def test_both_404_empty(self):
        with patch(
            "integrations.elsevier.requests.get",
            side_effect=[_Resp(404), _Resp(404)],
        ) as get:
            result = elsevier.fetch_abstract(DOI, SECRET)
        self.assertEqual(result["abstract"], "")
        self.assertEqual(result["error"], "")
        self.assertEqual(get.call_count, 2)

    def test_auth_failure_breaks_circuit(self):
        with patch(
            "integrations.elsevier.requests.get", return_value=_Resp(401)
        ) as get:
            result = elsevier.fetch_abstract(DOI, SECRET)
        self.assertEqual(result["error"], "Elsevier API Key 无效或无权限")
        self.assertEqual(get.call_count, 1)  # 不再尝试第二个端点
        # 熔断后不再发网络请求
        with patch("integrations.elsevier.requests.get") as get2:
            result2 = elsevier.fetch_abstract(DOI, SECRET)
            self.assertIn("暂停使用", result2["error"])
            get2.assert_not_called()

    def test_429_notifies_and_breaks_circuit(self):
        with patch(
            "integrations.elsevier.requests.get",
            return_value=_Resp(429, headers={"Retry-After": "30"}),
        ) as get:
            result = elsevier.fetch_abstract(DOI, SECRET)
        self.assertEqual(result["error"], "Elsevier API 限流")
        self.limiter.notify_throttled.assert_called_once()
        self.assertEqual(get.call_count, 1)
        with patch("integrations.elsevier.requests.get") as get2:
            self.assertIn("暂停使用", elsevier.fetch_abstract(DOI, SECRET)["error"])
            get2.assert_not_called()

    def test_rate_limit_remaining_zero_returns_abstract_and_pauses(self):
        headers = {
            "X-RateLimit-Remaining": "0",
            "X-RateLimit-Reset": str(int(time.time()) + 120),
        }
        with patch(
            "integrations.elsevier.requests.get",
            return_value=_Resp(200, SD_JSON, headers=headers),
        ) as get:
            result = elsevier.fetch_abstract(DOI, SECRET)
        self.assertEqual(result["abstract"], COMPLETE)
        self.assertEqual(get.call_count, 1)
        with patch("integrations.elsevier.requests.get") as get2:
            self.assertIn("暂停使用", elsevier.fetch_abstract(DOI, SECRET)["error"])
            get2.assert_not_called()

    def test_rate_limit_zero_with_empty_body_skips_scopus(self):
        headers = {
            "X-RateLimit-Remaining": "0",
            "X-RateLimit-Reset": str(int(time.time()) + 120),
        }
        empty_sd = {"full-text-retrieval-response": {"coredata": {"dc:description": ""}}}
        with patch(
            "integrations.elsevier.requests.get",
            return_value=_Resp(200, empty_sd, headers=headers),
        ) as get:
            result = elsevier.fetch_abstract(DOI, SECRET)
        self.assertEqual(get.call_count, 1)
        self.assertIn("暂停使用", result["error"])

    def test_connection_error_no_raise(self):
        with patch(
            "integrations.elsevier.requests.get",
            side_effect=requests.ConnectionError("boom"),
        ):
            result = elsevier.fetch_abstract(DOI, SECRET)
        self.assertEqual(result["error"], "Elsevier 请求失败")

    def test_no_secret_leak(self):
        with patch(
            "integrations.elsevier.requests.get", return_value=_Resp(401)
        ):
            result = elsevier.fetch_abstract(DOI, SECRET)
        self.assertNotIn(SECRET, str(result))
        self.assertNotIn(SECRET, result["error"])
        self.assertNotIn(SECRET, result["abstract"])
        self.assertNotIn(SECRET, result["abstract_source"])
        self.assertNotIn(SECRET, result["abstract_url"])


class ElsevierLookupTests(unittest.TestCase):
    def _run(self, papers, openalex_results, crossref_message, s2_result, els_hit):
        """Run lookup with mocked _get/_s2 and a mocked Elsevier fetch."""
        def get_side(service, path, params, key):
            if service == "openalex":
                return {"results": openalex_results}
            if service == "crossref":
                return {"message": crossref_message}
            raise AssertionError(service)

        with patch("core.abstract_sources._get", side_effect=get_side), \
                patch("core.abstract_sources._s2", return_value=s2_result), \
                patch("integrations.elsevier.api_key", return_value="els-key"), \
                patch("integrations.elsevier.inst_token", return_value=""), \
                patch("integrations.elsevier.fetch_abstract", return_value=els_hit) as fetch:
            return abstract_sources.lookup(papers, {"elsevier": {"api_key": "els-key"}}), fetch

    def test_elsevier_fills_missing(self):
        hit = {
            "abstract": COMPLETE,
            "abstract_source": "Elsevier ScienceDirect API",
            "abstract_url": "https://doi.org/" + DOI,
            "error": "",
        }
        result, fetch = self._run(
            [{"doi": DOI}], [], {"DOI": DOI, "abstract": ""}, [], hit
        )
        self.assertEqual(result[DOI]["abstract"], COMPLETE)
        self.assertEqual(result[DOI]["abstract_source"], "Elsevier ScienceDirect API")
        fetch.assert_called_once()

    def test_openalex_complete_skips_elsevier(self):
        inv = {"a": [0], "complete": [1], "abstract.": [2]}
        result, fetch = self._run(
            [{"doi": DOI}],
            [{"doi": "https://doi.org/" + DOI, "abstract_inverted_index": inv}],
            {"DOI": DOI, "abstract": ""},
            [],
            {"abstract": COMPLETE, "abstract_source": "", "abstract_url": "", "error": ""},
        )
        self.assertTrue(result[DOI]["abstract"])
        fetch.assert_not_called()

    def test_truncated_openalex_covered_by_crossref(self):
        inv = {"we": [0], "report": [1], "partial": [2], "results...": [3]}
        result, fetch = self._run(
            [{"doi": DOI}],
            [{"doi": "https://doi.org/" + DOI, "abstract_inverted_index": inv}],
            {"DOI": DOI, "abstract": "<jats:p>Complete abstract from Crossref with a full stop.</jats:p>"},
            [],
            {"abstract": COMPLETE, "abstract_source": "", "abstract_url": "", "error": ""},
        )
        self.assertEqual(
            result[DOI]["abstract"],
            "Complete abstract from Crossref with a full stop.",
        )
        # 完整摘要后不再走 Elsevier
        fetch.assert_not_called()

    def test_truncated_openalex_covered_by_elsevier(self):
        inv = {"we": [0], "report": [1], "partial": [2], "results...": [3]}
        hit = {
            "abstract": COMPLETE,
            "abstract_source": "Elsevier Scopus API",
            "abstract_url": "https://doi.org/" + DOI,
            "error": "",
        }
        result, fetch = self._run(
            [{"doi": DOI}],
            [{"doi": "https://doi.org/" + DOI, "abstract_inverted_index": inv}],
            {"DOI": DOI, "abstract": ""},
            [],
            hit,
        )
        self.assertEqual(result[DOI]["abstract"], COMPLETE)
        fetch.assert_called_once()

    def test_retracted_skips_elsevier(self):
        result, fetch = self._run(
            [{"doi": DOI}],
            [{"doi": "https://doi.org/" + DOI, "is_retracted": True}],
            {"DOI": DOI, "abstract": ""},
            [],
            {"abstract": COMPLETE, "abstract_source": "", "abstract_url": "", "error": ""},
        )
        self.assertEqual(result[DOI]["errors"], ["OpenAlex 已撤稿"])
        fetch.assert_not_called()

    def test_non_elsevier_doi_skips(self):
        result, fetch = self._run(
            [{"doi": "10.1234/not-elsevier"}],
            [],
            {"DOI": "10.1234/not-elsevier", "abstract": ""},
            [],
            {"abstract": COMPLETE, "abstract_source": "", "abstract_url": "", "error": ""},
        )
        self.assertEqual(result["10.1234/not-elsevier"]["abstract"], "")
        fetch.assert_not_called()

    def test_no_key_skips_elsevier(self):
        with patch("core.abstract_sources._get", return_value={"results": []}), \
                patch("core.abstract_sources._s2", return_value=[]), \
                patch("integrations.elsevier.api_key", return_value=""), \
                patch("integrations.elsevier.fetch_abstract") as fetch:
            abstract_sources.lookup([{"doi": DOI}], {})
        fetch.assert_not_called()


class DedupAbstractElsevierTests(unittest.TestCase):
    def test_elsevier_fills_when_openalex_crossref_missing(self):
        hit = {
            "abstract": COMPLETE,
            "abstract_source": "Elsevier ScienceDirect API",
            "abstract_url": "https://doi.org/" + DOI,
            "error": "",
        }
        with patch.object(oa, "get_openalex_abstract", return_value=""), \
                patch.object(oa, "get_crossref_abstract", return_value=""), \
                patch("integrations.elsevier.api_key", return_value="key"), \
                patch("integrations.elsevier.inst_token", return_value=""), \
                patch("integrations.elsevier.is_elsevier_doi", return_value=True), \
                patch("integrations.elsevier.fetch_abstract", return_value=hit), \
                patch("core.explore_abstracts.europe_pmc") as epmc:
            result = oa.get_dedup_abstract(DOI, email="a@b.c", config={})
        self.assertEqual(result, COMPLETE)
        epmc.assert_not_called()

    def test_europe_pmc_fills_when_elsevier_missing(self):
        with patch.object(oa, "get_openalex_abstract", return_value=""), \
                patch.object(oa, "get_crossref_abstract", return_value=""), \
                patch("integrations.elsevier.api_key", return_value="key"), \
                patch("integrations.elsevier.inst_token", return_value=""), \
                patch("integrations.elsevier.is_elsevier_doi", return_value=True), \
                patch("integrations.elsevier.fetch_abstract",
                      return_value={"abstract": "", "abstract_source": "", "abstract_url": "", "error": ""}), \
                patch("core.explore_abstracts.europe_pmc",
                      return_value={DOI: {"abstract": COMPLETE, "abstract_source": "Europe PMC", "abstract_url": ""}}):
            result = oa.get_dedup_abstract(DOI, email="a@b.c", config={})
        self.assertEqual(result, COMPLETE)


class ResolveAbstractsTruncatedTests(unittest.TestCase):
    def test_truncated_triggers_recheck_and_replaced(self):
        paper = {
            "doi": "10.1234/trunc",
            "title": "Truncated paper",
            "abstract": "We report partial results...",
            "sources": ["rss"],
        }
        recovered = "A complete recovered abstract with a proper ending."
        with patch("core.abstract_sources.lookup",
                   return_value={"10.1234/trunc": {"abstract": recovered,
                                                   "abstract_source": "Crossref",
                                                   "abstract_url": "https://example.test/trunc"}}), \
                patch("core.explore_abstracts.europe_pmc", return_value={}), \
                patch("core.explore_abstracts.openaire", return_value={}), \
                patch("core.abstract_web.lookup", return_value={}):
            results = {}
            explore_abstracts.resolve_abstracts(
                [paper], {}, on_result=lambda p, e: results.__setitem__(p["doi"], dict(e))
            )
        self.assertEqual(results["10.1234/trunc"]["abstract"], recovered)

    def test_truncated_preserved_when_no_better(self):
        paper = {
            "doi": "10.1234/trunc",
            "title": "Truncated paper",
            "abstract": "We report partial results...",
            "sources": ["rss"],
        }
        with patch("core.abstract_sources.lookup", return_value={}), \
                patch("core.explore_abstracts.europe_pmc", return_value={}), \
                patch("core.explore_abstracts.openaire", return_value={}), \
                patch("core.abstract_web.lookup", return_value={}):
            results = {}
            explore_abstracts.resolve_abstracts(
                [paper], {}, on_result=lambda p, e: results.__setitem__(p["doi"], dict(e))
            )
        self.assertEqual(results["10.1234/trunc"]["abstract"], "We report partial results...")

    def test_truncated_cache_triggers_recovery(self):
        paper = {"doi": "10.1234/cached-trunc", "title": "Paper", "abstract": ""}
        cache = {"10.1234/cached-trunc": {"abstract": "Cached snippet..."}}
        recovered = "Recovered full abstract from database with complete ending."
        with patch("core.abstract_sources.lookup",
                   return_value={"10.1234/cached-trunc": {"abstract": recovered,
                                                          "abstract_source": "Crossref",
                                                          "abstract_url": "https://doi.org/10.1234/cached-trunc"}}), \
                patch("core.explore_abstracts.europe_pmc", return_value={}), \
                patch("core.explore_abstracts.openaire", return_value={}), \
                patch("core.abstract_web.lookup", return_value={}):
            outcome = explore_abstracts.resolve_abstracts([paper], {}, cache=cache)
        self.assertEqual(outcome["results"]["10.1234/cached-trunc"]["abstract"], recovered)

    def test_cancelled_does_not_finalize_unqueried(self):
        cancel = threading.Event()
        cancel.set()
        paper = {"doi": "10.1234/cancelled", "title": "Paper", "abstract": ""}
        seen = []
        outcome = explore_abstracts.resolve_abstracts(
            [paper], {}, cancel=cancel, on_result=lambda p, e: seen.append(p["doi"])
        )
        self.assertTrue(outcome["cancelled"])
        self.assertEqual(seen, [])
        self.assertEqual(outcome["results"], {})


def _make_tmp_config(tmp, extra=""):
    cfg = os.path.join(tmp, "config.yaml")
    with open(cfg, "w", encoding="utf-8") as f:
        f.write(f"""
database:
  path: {os.path.join(tmp, 't.db')}
llm:
  provider: deepseek
  deepseek:
    api_key: sk-test
    base_url: https://api.deepseek.com
relevance_threshold: 4
{extra}
""")
    return cfg


class SettingsElsevierTests(unittest.TestCase):
    def test_mask_view_keep_replace_clear(self):
        import web_server
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        cfg = _make_tmp_config(tmp, "elsevier:\n  api_key: old-els-key\n  inst_token: old-inst")
        ctx = web_server.WebContext(config_path=cfg)

        view = web_server._settings_view(ctx)
        self.assertTrue(view["elsevier"]["api_key_set"])
        self.assertTrue(view["elsevier"]["inst_token_set"])
        self.assertNotIn("old-els-key", view["elsevier"]["api_key_masked"])
        self.assertNotIn("old-inst", view["elsevier"]["inst_token_masked"])

        # 留空 = 保持不变
        payload, code = web_server._save_settings(ctx, {"relevance_threshold": 5})
        self.assertEqual(code, 200)
        with open(cfg, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("old-els-key", text)
        self.assertIn("old-inst", text)

        # 替换
        payload, code = web_server._save_settings(ctx, {"elsevier.api_key": " new-els-key "})
        self.assertEqual(code, 200)
        with open(cfg, encoding="utf-8") as f:
            self.assertIn("new-els-key", f.read())
        self.assertEqual((ctx.config.get("elsevier") or {}).get("api_key"), "new-els-key")

        # 清除 inst_token
        payload, code = web_server._save_settings(ctx, {"elsevier.inst_token_clear": True})
        self.assertEqual(code, 200)
        self.assertEqual((ctx.config.get("elsevier") or {}).get("inst_token"), "")

        # 清除 api_key
        payload, code = web_server._save_settings(ctx, {"elsevier.api_key_clear": True})
        self.assertEqual(code, 200)
        self.assertEqual((ctx.config.get("elsevier") or {}).get("api_key"), "")

    def test_clear_requires_bool(self):
        import web_server
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        cfg = _make_tmp_config(tmp, "elsevier:\n  api_key: k\n  inst_token: t")
        ctx = web_server.WebContext(config_path=cfg)
        payload, code = web_server._save_settings(ctx, {"elsevier.api_key_clear": "yes"})
        self.assertEqual(code, 400)
        payload, code = web_server._save_settings(ctx, {"elsevier.inst_token_clear": "yes"})
        self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main()
