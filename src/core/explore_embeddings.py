"""Local inference in a short-lived worker. Only explicit actions fetch weights."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing

MODEL = "Qwen3-Embedding-0.6B"
MINI = "all-MiniLM-L6-v2"
MODELS = (MODEL, MINI)
PROMPT = "Instruct: Given a research question, retrieve relevant scientific papers\nQuery: "
MAX_LENGTH = 512
TIMEOUT = 180
_lock = threading.Lock()


def _paths(model=MODEL):
    from utils.paths import resolve_against_root
    if model not in MODELS:
        raise ValueError("未知本地模型")
    return (Path(resolve_against_root("data/models/" + model)),
            Path(resolve_against_root("data/cache/explore_embeddings.db")))


def status(model=MODEL):
    folder, _ = _paths(model)
    from core import explore_downloads, explore_runtime
    files_present, verified = explore_downloads.inspect_files(model, folder)
    # Older installations can use a different ONNX export or local snapshot.
    # Only label files checked against our pinned manifest as verified.
    local = not verified and not (folder / explore_downloads.MARKER).exists() and (
        all((folder / f).is_file() and (folder / f).stat().st_size > 0
            for f in ("model.onnx", "tokenizer.json")) if model == MINI else
        all((folder / f).is_file() for f in ("config.json", "tokenizer_config.json", "tokenizer.json"))
        and any(folder.glob("*.safetensors")))
    files_ready = verified or local
    runtime = explore_runtime.active(folder) if files_ready else None
    dependencies_ready = bool(runtime) or explore_downloads.dependencies_ready(model)
    download = explore_downloads.download_status(model, ready=verified)
    if not files_ready:
        if files_present:
            error = ("本地 MiniLM 模型文件校验失败" if model == MINI
                     else "本地模型文件校验失败")
        else:
            error = "未找到本地 MiniLM 模型" if model == MINI else "未找到本地模型权重"
    elif not dependencies_ready:
        error = "未安装可选 priority 依赖" if model == MINI else "未安装可选 embedding 依赖"
    else:
        error = ""
    return dict(
        available=not error,
        reason=error,
        model=model,
        device=runtime["device"] if runtime else ("CPU" if model == MINI else "运行时检测"),
        runtime_verified=bool(runtime),
        preference=runtime["preference"] if runtime else "auto",
        gpu_name=explore_runtime.gpu_name(),
        files_ready=files_ready,
        files_verified=verified,
        dependencies_ready=dependencies_ready,
        install_command=explore_downloads.install_command(model),
        directory=explore_downloads.directory(model),
        source_url=explore_downloads.source_url(model),
        total_bytes=explore_downloads.total_bytes(model),
        download=download,
    )


def start_download(model=MODEL, *, device="auto"):
    if model not in MODELS:
        raise ValueError("未知本地模型")
    from core import explore_downloads, explore_runtime
    explore_runtime.target(device)
    current = status(model)
    explore_downloads.start(model, device=device, reuse_files=current["files_ready"])
    return status(model)


def cancel_download(model=MODEL):
    if model not in MODELS:
        raise ValueError("未知本地模型")
    from core import explore_downloads
    explore_downloads.cancel(model)
    return status(model)


def reason(exc):
    if isinstance(exc, TimeoutError):
        return "本地编码超时"
    if isinstance(exc, InterruptedError):
        return "用户已停止"
    if isinstance(exc, FileNotFoundError):
        return "缺少本地模型或可选依赖"
    if isinstance(exc, MemoryError):
        return "设备内存不足，减小批次后仍失败"
    return "本地编码不可用或向量不完整"


def clear_cache():
    if not _lock.acquire(blocking=False):
        raise ValueError("本地模型正在运行，请稍后再清理")
    try:
        _, cache = _paths()
        if cache.is_file():
            with closing(sqlite3.connect(cache)) as db:
                db.execute("DROP TABLE IF EXISTS vectors")
                db.execute("VACUUM")
    finally:
        _lock.release()


def similarities(query, papers, cancel=None, *, model=MODEL):
    from core import explore_runtime
    if not status(model)["available"]:
        raise FileNotFoundError()
    folder, cache = _paths(model)
    texts = [query if model == MINI else PROMPT + query] + [p["title"] + "\n" + (p.get("abstract") or "") for p in papers]
    runtime = explore_runtime.active(folder) or {}
    return run_encoder(runtime.get("python", sys.executable), folder, cache, texts, cancel,
                       device=runtime.get("device", "auto"))


def run_encoder(python, folder, cache, texts, cancel=None, *, device="auto"):
    end = time.monotonic() + TIMEOUT

    def check():
        if cancel and cancel.is_set():
            raise InterruptedError()
        if time.monotonic() >= end:
            raise TimeoutError()

    while not _lock.acquire(timeout=.2):
        check()
    try:
        check()
        env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                   HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false")
        with subprocess.Popen(
            [str(python), "-I", "-B", str(Path(__file__).resolve()), str(folder), str(cache), device],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        ) as proc:
            payload = json.dumps(texts, ensure_ascii=False).encode()
            try:
                while True:
                    check()
                    try:
                        output, _ = proc.communicate(payload, timeout=.25)
                        break
                    except subprocess.TimeoutExpired:
                        payload = None
                check()
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
            if proc.returncode == 21:
                raise MemoryError()
            if proc.returncode:
                raise RuntimeError("encoder failed")
        result = json.loads(output)
        return result["scores"], dict(model=folder.name, device=result["device"], cache_hits=result["hits"])
    finally:
        _lock.release()


def _encode(folder, cache, texts, load_model, device, np, *, name=MODEL):
    dimensions, length = (384, 192) if name == MINI else (1024, MAX_LENGTH)
    # The fingerprint covers the tokenizer, model revision and pooling configuration.
    files = sorted((p.relative_to(folder).as_posix(), p.stat().st_size, p.stat().st_mtime_ns)
                   for p in folder.rglob("*") if p.is_file() and ".cache" not in p.parts)
    prefix = repr((name, files, length, PROMPT, "normalized-v1"))
    keys = [hashlib.sha256((prefix + ("passage" if i else "query") + text).encode()).hexdigest()
            for i, text in enumerate(texts)]
    cache.parent.mkdir(exist_ok=True, parents=True)
    vectors = {}

    def validated(vector):
        v = np.asarray(vector, dtype="<f4")
        if v.shape != (dimensions,) or not np.isfinite(v).all() or not math.isclose(float(np.linalg.norm(v)), 1, abs_tol=.01):
            raise ValueError("invalid embedding")
        return v

    with closing(sqlite3.connect(cache)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS vectors (k TEXT PRIMARY KEY, v BLOB NOT NULL)")
        for key in set(keys):
            row = db.execute("SELECT v FROM vectors WHERE k=?", (key,)).fetchone()
            if row:
                try:
                    vectors[key] = validated(np.frombuffer(row[0], dtype="<f4"))
                except ValueError:
                    pass
        hits = sum(k in vectors for k in keys[1:])
        missing = list({k: text for k, text in zip(keys, texts) if k not in vectors}.items())
        if missing:
            model = load_model()
            model.max_seq_length = length
            batch = 16 if device == "cuda" or name == MINI else 4
            start, retried = 0, False
            while start < len(missing):
                chunk = missing[start:start + batch]
                try:
                    encoded = model.encode([value for _, value in chunk], batch_size=batch,
                                           normalize_embeddings=True, show_progress_bar=False)
                except (MemoryError, RuntimeError) as exc:
                    if not isinstance(exc, MemoryError) and "out of memory" not in str(exc).lower():
                        raise
                    if retried:
                        raise MemoryError() from None
                    batch //= 2
                    retried = True
                    continue
                if len(encoded) != len(chunk):
                    raise ValueError("incomplete batch")
                for (key, _), vec in zip(chunk, encoded):
                    vectors[key] = validated(vec)
                start += len(chunk)
            db.executemany("INSERT OR REPLACE INTO vectors VALUES(?,?)",
                           ((key, vectors[key].tobytes()) for key, _ in missing))
            db.commit()
    return dict(scores=[float(vectors[keys[0]] @ vectors[k]) for k in keys[1:]],
                hits=hits, device=device)


def encode_minilm(session, tokenizer, texts, np, *, dimensions=384):
    """Support pooled local exports and the upstream BERT token-level ONNX."""
    batch = tokenizer.encode_batch(texts)
    ids = np.asarray([x.ids for x in batch], dtype=np.int64)
    mask = np.asarray([x.attention_mask for x in batch], dtype=np.int64)
    feeds = {"input_ids": ids, "attention_mask": mask}
    if any(item.name == "token_type_ids" for item in session.get_inputs()):
        feeds["token_type_ids"] = np.zeros_like(ids)
    vectors = np.asarray(session.run(None, feeds)[0], dtype=np.float32)
    if vectors.ndim == 3:
        if vectors.shape != (*mask.shape, dimensions):
            raise ValueError("invalid token embeddings")
        weights = mask.astype(np.float32)[:, :, None]
        vectors = (vectors * weights).sum(axis=1) / np.maximum(weights.sum(axis=1), 1)
    if vectors.shape != (len(batch), dimensions) or not np.isfinite(vectors).all():
        raise ValueError("invalid embeddings")
    return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)


class _MiniEncoder:
    """Match both bundled pooled and upstream BERT token-level ONNX contracts."""
    def __init__(self, folder, device="cpu"):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=192)
        self.tokenizer.enable_padding()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 3
        provider = "CUDAExecutionProvider" if device == "cuda" else "CPUExecutionProvider"
        if device == "cuda":
            ort.preload_dlls(directory="")
        self.session = ort.InferenceSession(str(folder / "model.onnx"), opts, providers=[provider])
        if provider not in self.session.get_providers():
            raise RuntimeError("requested ONNX provider unavailable")

    def encode(self, texts, **_):
        import numpy as np
        return encode_minilm(self.session, self.tokenizer, texts, np, dimensions=384)


if __name__ == "__main__":
    texts = json.loads(sys.stdin.buffer.read())
    import numpy as np
    folder, cache = map(Path, sys.argv[1:3])
    requested = sys.argv[3] if len(sys.argv) > 3 else "auto"
    if folder.name == MINI:
        device = "cuda" if requested == "cuda" else "cpu"

        def load_model():
            return _MiniEncoder(folder, device)
    else:
        import torch
        from sentence_transformers import SentenceTransformer
        device = ("cuda" if torch.cuda.is_available() else "cpu") if requested == "auto" else requested
        if device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA unavailable")

        def load_model():
            return SentenceTransformer(str(folder), device=device, local_files_only=True,
                                       trust_remote_code=False, model_kwargs={
                                           "torch_dtype": torch.float16 if device == "cuda" else torch.float32,
                                           "use_safetensors": True})

    try:
        result = _encode(folder, cache, texts, load_model, device, np, name=folder.name)
    except MemoryError:
        sys.exit(21)
    print(json.dumps(result, allow_nan=False))
