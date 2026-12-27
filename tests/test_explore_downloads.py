"""Offline fixtures for verified local model downloads and encoder formats."""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import requests

from core import explore_downloads, explore_embeddings, explore_runtime
from core.db import Database
from core.explorer import Explorer
from local_priority import semantic_matches
import local_priority
from web_server import Handler


def _hash(data):
    return hashlib.sha256(data).hexdigest()


class _Response:
    def __init__(self, chunks, status_code=200):
        self.chunks = list(chunks)
        self.status_code = status_code
        self.closed = False

    def iter_content(self, chunk_size=1):
        yield from self.chunks

    def close(self):
        self.closed = True


class _BlockingResponse:
    def __init__(self):
        self.started = Event()
        self.release = Event()

    def iter_content(self, chunk_size=1):
        self.started.set()
        if not self.release.wait(5):
            raise TimeoutError("fixture release timeout")
        yield b"blocked"

    def close(self):
        pass


def _reset():
    with explore_downloads._lock:
        explore_downloads._states.clear()
        explore_downloads._threads.clear()
        explore_downloads._verify_cache.clear()


def _fixture_manifest(files, *, repo="fixture/repo", revision="fixture-rev"):
    return {
        "repo": repo,
        "revision": revision,
        "source_url": f"https://huggingface.co/{repo}",
        "files": [
            {
                "path": source,
                "target": target,
                "size": len(data),
                "sha256": _hash(data),
            }
            for source, target, data in files
        ],
    }


class DownloadTests(unittest.TestCase):
    def setUp(self):
        _reset()
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.model_dir = self.root / "models" / explore_downloads.MINI
        patcher = patch.object(
            explore_downloads, "_model_dir", side_effect=lambda model: self.root / "models" / model
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        paths = patch.object(
            explore_embeddings, "_paths",
            side_effect=lambda model: (self.root / "models" / model, self.root / "cache.db"),
        )
        paths.start()
        self.addCleanup(paths.stop)

    def test_pinned_manifest_urls_and_metadata(self):
        mini = explore_downloads.manifest(explore_downloads.MINI)
        self.assertEqual(mini["repo"], "sentence-transformers/all-MiniLM-L6-v2")
        self.assertEqual(mini["revision"], "1110a243fdf4706b3f48f1d95db1a4f5529b4d41")
        self.assertEqual(mini["source_url"], "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2")
        self.assertEqual(
            [(f["path"], f["target"], f["size"], f["sha256"]) for f in mini["files"]],
            [
                ("onnx/model.onnx", "model.onnx", 90405214,
                 "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452"),
                ("tokenizer.json", "tokenizer.json", 466247,
                 "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037"),
            ],
        )
        self.assertEqual(
            explore_downloads.download_url(explore_downloads.MINI, mini["files"][0]),
            "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/"
            "1110a243fdf4706b3f48f1d95db1a4f5529b4d41/onnx/model.onnx",
        )
        self.assertEqual(explore_downloads.total_bytes(explore_downloads.MINI), 90871461)
        qwen = explore_downloads.manifest(explore_downloads.MODEL)
        self.assertEqual(qwen["repo"], "Qwen/Qwen3-Embedding-0.6B")
        self.assertEqual(qwen["revision"], "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3")
        self.assertEqual(len(qwen["files"]), 10)
        self.assertEqual(explore_downloads.total_bytes(explore_downloads.MODEL), 1207470234)
        self.assertEqual(explore_downloads.directory(explore_downloads.MINI),
                         "data/models/all-MiniLM-L6-v2")
        self.assertIn("pip install", explore_downloads.install_command(explore_downloads.MINI))
        self.assertIn("onnxruntime", explore_downloads.install_command(explore_downloads.MINI))
        self.assertIn("sentence-transformers", explore_downloads.install_command(explore_downloads.MODEL))
        with self.assertRaises(ValueError):
            explore_downloads.manifest("../escape")

    def test_missing_model_status_contract_and_separate_dependencies(self):
        with patch.object(explore_downloads, "_module_available", return_value=False):
            state = explore_embeddings.status(explore_downloads.MINI)
        self.assertFalse(state["available"])
        self.assertIn("未找到", state["reason"])
        self.assertFalse(state["files_ready"])
        self.assertFalse(state["dependencies_ready"])
        self.assertIn("pip install", state["install_command"])
        self.assertEqual(state["directory"], "data/models/all-MiniLM-L6-v2")
        self.assertTrue(state["source_url"].startswith("https://huggingface.co/"))
        self.assertEqual(state["total_bytes"], 90871461)
        self.assertEqual(state["download"],
                         {"status": "idle", "downloaded_bytes": 0, "error": "", "file": ""})
        with patch.object(explore_downloads, "_module_available", return_value=True):
            state = explore_embeddings.status(explore_downloads.MINI)
        self.assertFalse(state["files_ready"])
        self.assertTrue(state["dependencies_ready"])
        self.assertFalse(state["available"])
        self.assertIn("未找到", state["reason"])

    def test_manual_minilm_remains_available_and_is_never_overwritten(self):
        self.model_dir.mkdir(parents=True)
        (self.model_dir / "model.onnx").write_bytes(b"alternate ONNX export")
        (self.model_dir / "tokenizer.json").write_bytes(b"{}")
        with patch.object(explore_downloads, "_module_available", return_value=True), \
             patch.object(explore_downloads.requests, "get") as request, \
             patch.object(explore_runtime, "prepare") as setup:
            state = explore_embeddings.start_download(explore_downloads.MINI)
            explore_downloads.wait(explore_downloads.MINI)
        self.assertTrue(state["available"])
        self.assertFalse(state["files_verified"])
        request.assert_not_called()
        self.assertEqual(setup.call_args.args[:2], (self.model_dir, "auto"))

    def test_auto_gpu_and_cpu_selection_probe_then_activate(self):
        self.model_dir.mkdir(parents=True)
        (self.model_dir / "model.onnx").write_bytes(b"local")
        (self.model_dir / "tokenizer.json").write_bytes(b"{}")
        def build(folder, device, cancel, update):
            env = explore_runtime._env_dir(folder, device)
            py = explore_runtime._python(env)
            py.parent.mkdir(parents=True, exist_ok=True)
            py.touch()
            (env / "pyvenv.cfg").touch()
            return py
        with patch.object(explore_runtime, "gpu_name", return_value="NVIDIA GPU"), \
             patch.object(explore_runtime, "_install", side_effect=build), \
             patch.object(explore_embeddings, "run_encoder", return_value=([.2], {"device":"cuda"})) as run:
            prepare = lambda pref: explore_runtime.prepare(self.model_dir, pref, Event(), lambda x: None)
            prepare("auto")
            state = explore_embeddings.status(explore_downloads.MINI)
            self.assertTrue(state["runtime_verified"])
            self.assertEqual(state["device"], "cuda")
            explore_embeddings.similarities("test", [{"title":"paper"}], model=explore_downloads.MINI)
            self.assertEqual(run.call_args.kwargs["device"], "cuda")
            self.assertEqual(run.call_args.args[0], explore_runtime.active(self.model_dir)["python"])
            with self.assertRaises(explore_runtime.SetupError):
                prepare("cpu")
            self.assertEqual(explore_runtime.active(self.model_dir)["device"], "cuda")
            run.return_value = ([.3], {"device":"cpu"})
            prepare("cpu")
            self.assertEqual(explore_runtime.active(self.model_dir)["device"], "cpu")
            (self.model_dir / "model.onnx").write_bytes(b"changed")
            self.assertIsNone(explore_runtime.active(self.model_dir))

    def test_failed_install_is_visible_with_verified_files_and_retry_skips_download(self):
        model = explore_downloads.MINI
        manifest = _fixture_manifest([("file", "model.onnx", b"valid")])
        with patch.object(explore_downloads, "MANIFEST", {model:manifest}), \
             patch.object(explore_downloads.requests, "get", return_value=_Response([b"valid"])) as get, \
             patch.object(explore_runtime, "prepare", side_effect=[explore_runtime.SetupError("安装失败"), None]) as setup:
            explore_embeddings.start_download(model, device="cpu")
            self.assertEqual(explore_downloads.wait(model)["status"], "failed")
            state = explore_embeddings.status(model)
            self.assertTrue(state["files_ready"])
            self.assertEqual(state["download"]["error"], "安装失败")
            explore_embeddings.start_download(model, device="cpu")
            self.assertEqual(explore_downloads.wait(model)["status"], "completed")
            self.assertEqual(setup.call_count, 2)
            get.assert_called_once()

    def test_device_and_recipe_are_not_client_controlled_commands(self):
        with patch.object(explore_runtime, "gpu_name", return_value=""), \
             patch.object(explore_runtime, "_run") as run:
            self.assertEqual(explore_runtime.target("auto"), "cpu")
            with self.assertRaises(ValueError):
                explore_embeddings.start_download(explore_downloads.MINI, device="../anything")
            with self.assertRaises(explore_runtime.SetupError):
                explore_runtime.prepare(self.model_dir, "cuda", Event(), lambda msg: None)
            run.assert_not_called()
            explore_runtime._install(self.model_dir, "cpu", Event(), lambda msg: None)
            cmd = run.call_args.args[0]
            self.assertIn("--only-binary=:all:", cmd)
            self.assertIn("onnxruntime>=1.20,<2", cmd)

    def test_low_disk_fails_before_network_and_cleans_staging(self):
        with patch.object(explore_downloads.shutil, "disk_usage", return_value=SimpleNamespace(free=0)), \
             patch.object(explore_downloads.requests, "get") as request:
            explore_downloads.start(explore_downloads.MINI)
            result = explore_downloads.wait(explore_downloads.MINI)
        self.assertIn("磁盘空间不足", result["error"])
        request.assert_not_called()
        self.assertFalse(list(self.model_dir.parent.iterdir()))

    def test_managed_download_validates_actual_files_after_install(self):
        files = [("onnx/model.onnx", "model.onnx", b"valid"), ("tokenizer.json", "tokenizer.json", b"{}")]
        with patch.object(explore_downloads, "MANIFEST", {explore_downloads.MINI: _fixture_manifest(files)}), \
             patch.object(explore_downloads.requests, "get", side_effect=[_Response([b"valid"]), _Response([b"{}"])]):
            explore_downloads.start(explore_downloads.MINI)
            self.assertEqual(explore_downloads.wait(explore_downloads.MINI)["status"], "completed")
            self.assertTrue(explore_embeddings.status(explore_downloads.MINI)["files_verified"])
            (self.model_dir / "model.onnx").write_bytes(b"corrupt")
            state = explore_embeddings.status(explore_downloads.MINI)
            self.assertFalse(state["files_ready"])
            self.assertIn("校验失败", state["reason"])

    def test_download_completes_verified_files_and_is_idempotent(self):
        files = [
            ("onnx/model.onnx", "model.onnx", b"model-bytes" * 100),
            ("tokenizer.json", "tokenizer.json", b"tokenizer" * 50),
        ]
        manifest = _fixture_manifest(files)
        calls = []

        def fake_get(url, **kwargs):
            calls.append((url, kwargs))
            source = next(f[0] for f in files if url.endswith(f[0]))
            data = next(f[2] for f in files if f[0] == source)
            return _Response([data[:100], data[100:]])

        with patch.object(explore_downloads, "MANIFEST", {explore_downloads.MINI: manifest}), \
             patch.object(explore_downloads.requests, "get", side_effect=fake_get), \
             patch.object(explore_downloads, "_module_available", return_value=False):
            started = explore_downloads.start(explore_downloads.MINI)
            self.assertEqual(started["status"], "running")
            final = explore_downloads.wait(explore_downloads.MINI, 5)
            self.assertEqual(final["status"], "completed")
            self.assertEqual(final["downloaded_bytes"], manifest["files"][0]["size"] + manifest["files"][1]["size"])
            state = explore_embeddings.status(explore_downloads.MINI)
        self.assertTrue(state["files_ready"])
        self.assertFalse(state["dependencies_ready"])
        self.assertFalse(state["available"])
        self.assertEqual(state["download"]["status"], "completed")
        self.assertEqual(state["download"]["downloaded_bytes"], state["total_bytes"])
        self.assertEqual((self.model_dir / "model.onnx").read_bytes(), files[0][2])
        self.assertEqual((self.model_dir / "tokenizer.json").read_bytes(), files[1][2])
        self.assertEqual(len(calls), 2)
        for url, kwargs in calls:
            self.assertTrue(url.startswith("https://huggingface.co/fixture/repo/resolve/fixture-rev/"))
            self.assertIs(kwargs.get("stream"), True)
            timeout = kwargs.get("timeout")
            self.assertTrue(isinstance(timeout, tuple) and all(0 < float(x) < 120 for x in timeout))
        leftovers = [p for p in self.model_dir.parent.iterdir() if p.name.startswith(".")]
        self.assertEqual(leftovers, [])

    def test_integrity_failure_then_retry_and_no_overwrite(self):
        files = [("onnx/model.onnx", "model.onnx", b"good-model-data")]
        manifest = _fixture_manifest(files)
        responses = [_Response([b"bad-model-data!"]), _Response([b"good-model-data"])]
        with patch.object(explore_downloads, "MANIFEST", {explore_downloads.MINI: manifest}), \
             patch.object(explore_downloads.requests, "get", side_effect=lambda *a, **k: responses.pop(0)):
            explore_downloads.start(explore_downloads.MINI)
            failed = explore_downloads.wait(explore_downloads.MINI, 5)
            self.assertEqual(failed["status"], "failed")
            self.assertIn("校验", failed["error"])
            self.assertNotIn("http", failed["error"].lower())
            self.assertFalse((self.model_dir / "model.onnx").exists())
            self.assertEqual([p for p in self.model_dir.parent.iterdir() if p.name.startswith(".")], [])
            explore_downloads.start(explore_downloads.MINI)
            done = explore_downloads.wait(explore_downloads.MINI, 5)
            self.assertEqual(done["status"], "completed")
            self.assertEqual((self.model_dir / "model.onnx").read_bytes(), b"good-model-data")
        # A mismatching existing file must never be overwritten.
        _reset()
        other = TemporaryDirectory()
        self.addCleanup(other.cleanup)
        model_dir = Path(other.name) / "models" / explore_downloads.MINI
        model_dir.mkdir(parents=True)
        (model_dir / "model.onnx").write_bytes(b"user-file")
        with patch.object(explore_downloads, "MANIFEST", {explore_downloads.MINI: manifest}), \
             patch.object(explore_downloads, "_model_dir", return_value=model_dir), \
             patch.object(explore_downloads.requests, "get",
                          side_effect=AssertionError("must not download over existing file")):
            explore_downloads.start(explore_downloads.MINI)
            failed = explore_downloads.wait(explore_downloads.MINI, 5)
            self.assertEqual((model_dir / "model.onnx").read_bytes(), b"user-file")
            (model_dir / "model.onnx").rename(model_dir / "model.onnx.saved")
            self.assertEqual(explore_downloads.download_status(explore_downloads.MINI)["status"], "idle")
        self.assertEqual(failed["status"], "failed")
        self.assertIn("未覆盖", failed["error"])
        self.assertFalse(failed["retryable"])
        self.assertIn("model.onnx", failed["error"])
        self.assertEqual((model_dir / "model.onnx.saved").read_bytes(), b"user-file")

    def test_length_integrity_failure(self):
        files = [("onnx/model.onnx", "model.onnx", b"expected")]
        manifest = _fixture_manifest(files)
        with patch.object(explore_downloads, "MANIFEST", {explore_downloads.MINI: manifest}), \
             patch.object(explore_downloads.requests, "get",
                          side_effect=lambda *a, **k: _Response([b"too-long-data"])):
            explore_downloads.start(explore_downloads.MINI)
            failed = explore_downloads.wait(explore_downloads.MINI, 5)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("大小", failed["error"])
        self.assertFalse((self.model_dir / "model.onnx").exists())

    def test_no_partial_publish_and_verified_existing_files_reused(self):
        files = [
            ("a/model.onnx", "model.onnx", b"first-file"),
            ("b/tokenizer.json", "tokenizer.json", b"second-file"),
        ]
        manifest = _fixture_manifest(files)
        responses = [_Response([b"first-file"]), _Response([b"corrupt"])]
        with patch.object(explore_downloads, "MANIFEST", {explore_downloads.MINI: manifest}), \
             patch.object(explore_downloads.requests, "get", side_effect=lambda *a, **k: responses.pop(0)):
            explore_downloads.start(explore_downloads.MINI)
            failed = explore_downloads.wait(explore_downloads.MINI, 5)
        self.assertEqual(failed["status"], "failed")
        self.assertFalse((self.model_dir / "model.onnx").exists())
        self.assertFalse((self.model_dir / "tokenizer.json").exists())
        self.assertEqual([p for p in self.model_dir.parent.iterdir() if p.name.startswith(".")], [])

        self.model_dir.mkdir(parents=True)
        (self.model_dir / "model.onnx").write_bytes(b"first-file")
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            return _Response([b"second-file"])

        with patch.object(explore_downloads, "MANIFEST", {explore_downloads.MINI: manifest}), \
             patch.object(explore_downloads.requests, "get", side_effect=fake_get):
            explore_downloads.start(explore_downloads.MINI)
            done = explore_downloads.wait(explore_downloads.MINI, 5)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].endswith("/b/tokenizer.json"))
        self.assertEqual((self.model_dir / "tokenizer.json").read_bytes(), b"second-file")
        self.assertEqual((self.model_dir / "model.onnx").read_bytes(), b"first-file")

    def test_concurrent_duplicate_rejected_and_cancel_cleans_staging(self):
        files = [("onnx/model.onnx", "model.onnx", b"blocked")]
        manifest = _fixture_manifest(files)
        blocking = _BlockingResponse()
        with patch.object(explore_downloads, "MANIFEST", {explore_downloads.MINI: manifest}), \
             patch.object(explore_downloads.requests, "get", return_value=blocking):
            explore_downloads.start(explore_downloads.MINI)
            self.assertTrue(blocking.started.wait(5))
            with self.assertRaises(ValueError):
                explore_downloads.start(explore_downloads.MINI)
            cancelling = explore_downloads.cancel(explore_downloads.MINI)
            self.assertEqual(cancelling["status"], "cancelling")
            blocking.release.set()
            final = explore_downloads.wait(explore_downloads.MINI, 5)
        self.assertEqual(final["status"], "cancelled")
        self.assertEqual(final["downloaded_bytes"], 0)
        self.assertEqual(final["error"], "")
        self.assertFalse((self.model_dir / "model.onnx").exists())
        self.assertEqual([p for p in self.model_dir.parent.iterdir() if p.name.startswith(".")], [])

    def test_auth_scope_http_get_and_post(self):
        files = [("onnx/model.onnx", "model.onnx", b"http-model")]
        manifest = _fixture_manifest(files)
        with ExitStack() as stack:
            folder = Path(stack.enter_context(TemporaryDirectory()))
            path = folder / "sandbox.db"
            ctx = SimpleNamespace(
                db_path=path,
                db=Database(str(path)),
                api_token="fixture-token",
                config={"web": {"protect_read": True, "readonly": True},
                        "llm": {"provider": "mock", "mock": {"model": "fixture"}}},
            )
            stack.callback(ctx.db.close)
            # A read-only service requires an already initialized exploration schema.
            ctx.config["web"]["readonly"] = False
            Explorer(ctx)
            ctx.config["web"]["readonly"] = True
            ctx.explorer = Explorer(ctx)
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.context = ctx
            stack.callback(server.server_close)
            Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            root = f"http://127.0.0.1:{server.server_port}"
            stack.enter_context(patch.object(explore_downloads, "MANIFEST",
                                             {explore_downloads.MINI: manifest}))
            stack.enter_context(patch.object(explore_downloads, "_model_dir",
                                             return_value=folder / "models" / explore_downloads.MINI))
            stack.enter_context(patch.object(
                explore_embeddings, "_paths",
                return_value=(folder / "models" / explore_downloads.MINI, folder / "cache.db"),
            ))
            stack.enter_context(patch.object(explore_downloads, "_module_available", return_value=False))
            setup = stack.enter_context(patch.object(explore_runtime, "prepare"))
            stack.enter_context(patch.object(explore_downloads.requests, "get",
                                             side_effect=lambda *a, **k: _Response([b"http-model"])))
            client = requests.Session()
            status_url = root + "/api/explore?embedding_status=1&model=" + explore_downloads.MINI
            self.assertEqual(client.get(status_url, timeout=5).status_code, 401)
            authed = client.get(status_url, headers={"X-API-Token": "fixture-token"}, timeout=5)
            self.assertEqual(authed.status_code, 200)
            payload = authed.json()
            self.assertIn("files_ready", payload)
            self.assertIn("download", payload)
            self.assertEqual(payload["download"]["status"], "idle")
            self.assertEqual(client.post(root + "/api/explore",
                                         json={"action": "downloadEmbedding", "model": explore_downloads.MINI},
                                         headers={"X-API-Token": "fixture-token"}, timeout=5).status_code, 403)
            ctx.config["web"] = {"protect_read": False, "readonly": False}
            self.assertEqual(client.post(root + "/api/explore",
                                         json={"action": "downloadEmbedding", "model": explore_downloads.MINI},
                                         timeout=5).status_code, 401)
            self.assertEqual(client.post(root + "/api/explore",
                                         json={"action": "cancelEmbedding", "model": explore_downloads.MINI},
                                         timeout=5).status_code, 401)
            for invalid in (None, "../escape", "unknown"):
                payload = {"action": "downloadEmbedding"}
                if invalid is not None:
                    payload["model"] = invalid
                response = client.post(root + "/api/explore", json=payload,
                                       headers={"X-API-Token": "fixture-token"}, timeout=5)
                self.assertEqual(response.status_code, 400)
            started = client.post(root + "/api/explore",
                                  json={"action": "downloadEmbedding", "model": explore_downloads.MINI},
                                  headers={"X-API-Token": "fixture-token"}, timeout=5)
            self.assertEqual(started.status_code, 200)
            self.assertIn("download", started.json())
            final = explore_downloads.wait(explore_downloads.MINI, 5)
            self.assertEqual(final["status"], "completed")
            self.assertEqual(setup.call_args.args[1], "auto")
            cancelled = client.post(root + "/api/explore",
                                    json={"action": "cancelEmbedding", "model": explore_downloads.MINI},
                                    headers={"X-API-Token": "fixture-token"}, timeout=5)
            self.assertEqual(cancelled.status_code, 200)
            self.assertEqual(cancelled.json()["download"]["status"], "completed")
            bad = client.get(root + "/api/explore?embedding_status=1&model=../escape",
                             headers={"X-API-Token": "fixture-token"}, timeout=5)
            self.assertEqual(bad.status_code, 400)


class ModelFormatTests(unittest.TestCase):
    @staticmethod
    def _np():
        try:
            import numpy as np
        except ImportError:
            raise unittest.SkipTest("optional numpy")
        return np

    class _Encoding:
        def __init__(self, ids, mask):
            self.ids = ids
            self.attention_mask = mask

    def _tokenizer(self):
        outer = self

        class FakeTokenizer:
            def encode_batch(self, texts):
                return [
                    outer._Encoding([1, 2, 3, 4] if i == 0 else [1, 2, 0, 0],
                                    [1, 1, 1, 1] if i == 0 else [1, 1, 0, 0])
                    for i in range(len(texts))
                ]

        return FakeTokenizer()

    class _Input:
        def __init__(self, name):
            self.name = name

    def test_three_input_token_level_masked_mean_pooling(self):
        np = self._np()
        dimensions = 4
        hidden = np.arange(2 * 4 * dimensions, dtype=np.float32).reshape(2, 4, dimensions) + 1

        class Session:
            def get_inputs(self):
                return [self._input("input_ids"), self._input("attention_mask"),
                        self._input("token_type_ids")]

            def _input(self, name):
                return ModelFormatTests._Input(name)

            def run(self, _, feeds):
                self.feeds = feeds
                self.asserted = True
                assert set(feeds) == {"input_ids", "attention_mask", "token_type_ids"}
                assert not feeds["token_type_ids"].any()
                return [hidden]

        session = Session()
        tokenizer = self._tokenizer()
        from core.explore_embeddings import encode_minilm
        vectors = encode_minilm(session, tokenizer, ["a", "b"], np, dimensions=dimensions)
        expected_first = hidden[0].mean(axis=0)
        expected_second = hidden[1, :2].mean(axis=0)
        expected = np.vstack([expected_first, expected_second])
        expected = expected / np.maximum(np.linalg.norm(expected, axis=1, keepdims=True), 1e-9)
        self.assertTrue(np.allclose(vectors, expected, atol=1e-6))
        self.assertTrue(np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-6))
        local_vectors = local_priority._encode_minilm(session, tokenizer, ["a", "b"], np, dimensions)
        self.assertTrue(np.allclose(local_vectors, expected, atol=1e-6))

    def test_two_input_pooled_format_and_minilm_wiring(self):
        np = self._np()
        dimensions = 4
        pooled = np.asarray([[3.0, 0.0, 0.0, 0.0], [0.0, 4.0, 0.0, 0.0]], dtype=np.float32)

        class Session:
            def get_inputs(self):
                return [ModelFormatTests._Input("input_ids"),
                        ModelFormatTests._Input("attention_mask")]

            def run(self, _, feeds):
                assert set(feeds) == {"input_ids", "attention_mask"}
                return [pooled]

        session = Session()
        tokenizer = self._tokenizer()
        from core.explore_embeddings import encode_minilm
        vectors = encode_minilm(session, tokenizer, ["a", "b"], np, dimensions=dimensions)
        self.assertTrue(np.allclose(vectors, [[1, 0, 0, 0], [0, 1, 0, 0]]))

        # Exercise local_priority.semantic_matches with an offline fake encoder.
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "model.onnx").write_bytes(b"x")
        (root / "tokenizer.json").write_bytes(b"{}")

        class ThreeInputSession:
            def get_inputs(self):
                return [ModelFormatTests._Input("input_ids"),
                        ModelFormatTests._Input("attention_mask"),
                        ModelFormatTests._Input("token_type_ids")]

            def run(self, _, feeds):
                assert set(feeds) == {"input_ids", "attention_mask", "token_type_ids"}
                assert not feeds["token_type_ids"].any()
                return [hidden]

        hidden = np.ones((2, 4, 384), dtype=np.float32)
        with patch("utils.paths.resolve_against_root", return_value=root), \
             patch.object(local_priority, "_encoder", return_value=(tokenizer, ThreeInputSession())):
            scores = semantic_matches(
                [{"id": 1, "title": "topic one", "abstract": ""},
                 {"id": 2, "title": "topic two", "abstract": ""}],
                {1: ["topic one"], 2: ["topic two"]},
            )
        self.assertEqual(set(scores), {1, 2})
        self.assertTrue(all(0.99 <= value <= 1.01 for value in scores.values()))


if __name__ == "__main__":
    unittest.main()
