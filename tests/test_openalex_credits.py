"""OpenAlex 额度查询接口与临时 Key 交互回归测试（全部使用 mock，不访问外网）。"""
import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import web_server  # noqa: E402


class FakeHandler(web_server.Handler):
    """只调用路由方法并收集 _json_response 结果，不监听端口、不写业务库。"""

    def __init__(self, ctx, method, path, body=None, headers=None):
        self.server = SimpleNamespace(context=ctx)
        self.path = path
        raw = b"" if body is None else json.dumps(body).encode("utf-8")
        request_headers = {"Content-Length": str(len(raw))}
        if body is not None:
            request_headers["Content-Type"] = "application/json"
        request_headers.update(headers or {})
        self.headers = request_headers
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        self.responses = []
        self._method = method

    def _json_response(self, payload, code=200):
        self.responses.append((code, payload))

    def run(self):
        if self._method == "GET":
            self.do_GET()
        else:
            self.do_POST()
        return self.responses[-1]


def make_response(status=200, payload=None, json_error=None):
    resp = Mock()
    resp.status_code = status
    if json_error is not None:
        resp.json.side_effect = json_error
    else:
        resp.json.return_value = payload
    return resp


def make_ctx(saved_key="saved-key", token="", readonly=False, protect_read=False):
    config = {
        "openalex": {"api_key": saved_key},
        "web": {"readonly": readonly, "protect_read": protect_read},
    }
    return SimpleNamespace(config=config, api_token=token)


class OpenAlexCreditsBackendTests(unittest.TestCase):
    def setUp(self):
        self.saved_key = "saved-key"
        self.ctx = make_ctx(saved_key=self.saved_key)

    def request(self, method, body=None, headers=None, ctx=None):
        handler = FakeHandler(ctx or self.ctx, method, "/api/openalex/credits",
                              body=body, headers=headers)
        return handler.run()

    @patch("web_server.requests.get")
    def test_get_uses_saved_key_and_fixed_url_without_redirects(self, get):
        get.return_value = make_response(200, {
            "rate_limit": {
                "credits_limit": 1000,
                "credits_used": 25,
                "credits_remaining": 975,
                "resets_in_seconds": 7200,
            }
        })
        code, payload = self.request("GET")
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["credits_remaining"], 975)
        self.assertEqual(payload["credits_limit"], 1000)
        self.assertEqual(payload["credits_used"], 25)
        self.assertEqual(payload["resets_in_seconds"], 7200)
        get.assert_called_once()
        args, kwargs = get.call_args
        self.assertEqual(args[0], "https://api.openalex.org/rate-limit")
        self.assertEqual(kwargs["params"], {"api_key": "saved-key"})
        self.assertIs(kwargs["allow_redirects"], False)
        self.assertEqual(kwargs["timeout"], 15)

    @patch("web_server.requests.get")
    def test_post_uses_temporary_key_and_does_not_save_it(self, get):
        get.return_value = make_response(200, {
            "rate_limit": {"credits_remaining": 42, "credits_limit": 100}
        })
        code, payload = self.request("POST", {"api_key": "  temp-key-123  "})
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["credits_remaining"], 42)
        self.assertEqual(get.call_args.kwargs["params"], {"api_key": "temp-key-123"})
        self.assertEqual(self.ctx.config["openalex"]["api_key"], "saved-key")

    @patch("web_server.requests.get")
    def test_post_blank_key_falls_back_to_saved_key(self, get):
        get.return_value = make_response(200, {
            "rate_limit": {"credits_remaining": 7}
        })
        code, payload = self.request("POST", {"api_key": "   "})
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(get.call_args.kwargs["params"], {"api_key": "saved-key"})

    @patch("web_server.requests.get")
    def test_missing_key_returns_chinese_error_without_request(self, get):
        ctx = make_ctx(saved_key="")
        code, payload = self.request("GET", ctx=ctx)
        self.assertEqual(code, 400)
        self.assertFalse(payload["ok"])
        self.assertIn("未配置", payload["error"])
        get.assert_not_called()

    @patch("web_server.requests.get")
    def test_post_requires_token_and_write_permission(self, get):
        get.return_value = make_response(200, {"rate_limit": {"credits_remaining": 1}})
        ctx = make_ctx(token="secret-token")
        code, payload = self.request("POST", {"api_key": "temp"}, ctx=ctx)
        self.assertEqual(code, 401)
        get.assert_not_called()

        code, payload = self.request(
            "POST", {"api_key": "temp"}, headers={"X-API-Token": "secret-token"}, ctx=ctx)
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])

        readonly_ctx = make_ctx(readonly=True, token="secret-token")
        code, payload = self.request(
            "POST", {"api_key": "temp"},
            headers={"X-API-Token": "secret-token"}, ctx=readonly_ctx)
        self.assertEqual(code, 403)
        self.assertEqual(get.call_count, 1)

    @patch("web_server.requests.get")
    def test_post_rejects_non_string_key(self, get):
        code, payload = self.request("POST", {"api_key": 123})
        self.assertEqual(code, 400)
        self.assertIn("api_key", payload["error"])
        get.assert_not_called()

    @patch("web_server.requests.get")
    def test_redirect_is_not_followed(self, get):
        get.return_value = make_response(302, {})
        code, payload = self.request("POST", {"api_key": "temp-secret-key"})
        self.assertEqual(code, 502)
        self.assertFalse(payload["ok"])
        self.assertIn("重定向", payload["error"])
        self.assertNotIn("temp-secret-key", json.dumps(payload, ensure_ascii=False))
        self.assertIs(get.call_args.kwargs["allow_redirects"], False)

    @patch("web_server.requests.get")
    def test_exception_and_logs_never_leak_key(self, get):
        get.side_effect = RuntimeError(
            "failed https://api.openalex.org/rate-limit?api_key=temp-secret-key")
        with patch.object(web_server.logger, "warning") as warning:
            code, payload = self.request("POST", {"api_key": "temp-secret-key"})
        self.assertEqual(code, 502)
        self.assertFalse(payload["ok"])
        self.assertIn("查询", payload["error"])
        self.assertNotIn("temp-secret-key", json.dumps(payload, ensure_ascii=False))
        logged = " ".join(str(call) for call in warning.call_args_list)
        self.assertNotIn("temp-secret-key", logged)

    @patch("web_server.requests.get")
    def test_non_200_error_does_not_leak_key(self, get):
        get.return_value = make_response(401, {})
        code, payload = self.request("POST", {"api_key": "temp-secret-key"})
        self.assertEqual(code, 502)
        self.assertIn("401", payload["error"])
        self.assertNotIn("temp-secret-key", json.dumps(payload, ensure_ascii=False))

    @patch("web_server.requests.get")
    def test_balance_usd_response_is_supported(self, get):
        get.return_value = make_response(200, {"balance_usd": 12.5})
        code, payload = self.request("GET")
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["balance_usd"], 12.5)
        self.assertIsNone(payload["credits_remaining"])

    @patch("web_server.requests.get")
    def test_zero_remaining_credits_is_valid(self, get):
        get.return_value = make_response(200, {
            "rate_limit": {"credits_remaining": 0, "credits_limit": 10}
        })
        code, payload = self.request("GET")
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["credits_remaining"], 0)

    @patch("web_server.requests.get")
    def test_malformed_responses_return_chinese_error(self, get):
        for response in (
            make_response(200, {}),
            make_response(200, {"rate_limit": []}),
            make_response(200, {"rate_limit": {"credits_remaining": "bad"}}),
            make_response(200, json_error=ValueError("bad json")),
            make_response(200, []),
        ):
            get.return_value = response
            code, payload = self.request("GET")
            self.assertEqual(code, 502)
            self.assertFalse(payload["ok"])
            self.assertIn("OpenAlex 返回格式异常", payload["error"])


if __name__ == "__main__":
    unittest.main()
