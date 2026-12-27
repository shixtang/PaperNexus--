"""Verified, cancellable local embedding model downloads.

The manifest is pinned to exact Hugging Face repositories, revisions, byte
lengths and SHA256 digests.  Nothing is downloaded or installed implicitly.
"""
from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import tempfile
import threading

import requests

MODEL = "Qwen3-Embedding-0.6B"
MINI = "all-MiniLM-L6-v2"
MODELS = (MODEL, MINI)

DOWNLOAD_TIMEOUT = (10, 30)
CHUNK_SIZE = 1024 * 1024

MANIFEST = {
    MINI: {
        "repo": "sentence-transformers/all-MiniLM-L6-v2",
        "revision": "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
        "source_url": "https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2",
        "files": [
            {
                "path": "onnx/model.onnx",
                "target": "model.onnx",
                "size": 90405214,
                "sha256": "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452",
            },
            {
                "path": "tokenizer.json",
                "target": "tokenizer.json",
                "size": 466247,
                "sha256": "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037",
            },
        ],
    },
    MODEL: {
        "repo": "Qwen/Qwen3-Embedding-0.6B",
        "revision": "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3",
        "source_url": "https://huggingface.co/Qwen/Qwen3-Embedding-0.6B",
        "files": [
            {
                "path": "1_Pooling/config.json",
                "target": "1_Pooling/config.json",
                "size": 313,
                "sha256": "37bf193fa101f19101bfad9c31d3eb0f786e247b7b1e5cb7f007d730eed1ddbd",
            },
            {
                "path": "config.json",
                "target": "config.json",
                "size": 727,
                "sha256": "b5bf1f51fc45be473a54718cef92448d90a1be001bf9b9a44b8c7f10a19feaa9",
            },
            {
                "path": "config_sentence_transformers.json",
                "target": "config_sentence_transformers.json",
                "size": 215,
                "sha256": "10667c72ddb772627bf1780cb7f86af8e2ae0032b8c243c731172064105c6961",
            },
            {
                "path": "generation_config.json",
                "target": "generation_config.json",
                "size": 117,
                "sha256": "28396d421a2108acce96383f6a7de78008f7f1b17f807958f3c14c51dbfb65fb",
            },
            {
                "path": "merges.txt",
                "target": "merges.txt",
                "size": 1671853,
                "sha256": "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5",
            },
            {
                "path": "model.safetensors",
                "target": "model.safetensors",
                "size": 1191586416,
                "sha256": "0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd",
            },
            {
                "path": "modules.json",
                "target": "modules.json",
                "size": 349,
                "sha256": "84e40c8e006c9b1d6c122e02cba9b02458120b5fb0c87b746c41e0207cf642cf",
            },
            {
                "path": "tokenizer.json",
                "target": "tokenizer.json",
                "size": 11423705,
                "sha256": "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a",
            },
            {
                "path": "tokenizer_config.json",
                "target": "tokenizer_config.json",
                "size": 9706,
                "sha256": "253153d0738ceb4c668d2eff957714dd2bea0b56de772a9fdccd96cbf517e6a0",
            },
            {
                "path": "vocab.json",
                "target": "vocab.json",
                "size": 2776833,
                "sha256": "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
            },
        ],
    },
}
MARKER = ".papernexus-revision"

DEPENDENCIES = {
    MINI: ("numpy", "onnxruntime", "tokenizers"),
    MODEL: ("torch", "sentence_transformers", "transformers"),
}
INSTALL_COMMANDS = {
    MINI: 'python -m pip install "numpy>=1.24" "onnxruntime>=1.17" "tokenizers>=0.20"',
    MODEL: 'python -m pip install "torch>=2.2" "sentence-transformers>=4.1" "transformers>=4.51"',
}

_lock = threading.Lock()
_states = {}
_threads = {}
_verify_cache = {}


class _DownloadError(Exception):
    pass


class _LocalConflict(_DownloadError):
    pass


class _IntegrityError(_DownloadError):
    pass


class _Cancelled(Exception):
    pass


def _validate(model):
    if not isinstance(model, str) or model not in MANIFEST:
        raise ValueError("未知本地模型")
    return model


def _manifest(model):
    return MANIFEST[_validate(model)]


def manifest(model):
    """Return a shallow copy of the pinned manifest for one model."""
    entry = _manifest(model)
    return dict(entry, files=[dict(item) for item in entry.get("files", [])])


def _model_dir(model):
    from core import explore_embeddings
    return explore_embeddings._paths(model)[0]


def directory(model):
    _validate(model)
    return "data/models/" + model


def source_url(model):
    return str(_manifest(model).get("source_url") or "")


def total_bytes(model):
    return int(sum(int(item.get("size") or 0) for item in _manifest(model).get("files", [])))


def download_url(model, item):
    entry = _manifest(model)
    return "https://huggingface.co/{repo}/resolve/{revision}/{path}".format(
        repo=entry["repo"], revision=entry["revision"], path=item["path"]
    )


def _module_available(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def dependencies_ready(model):
    return all(_module_available(name) for name in DEPENDENCIES[_validate(model)])


def install_command(model):
    _validate(model)
    return INSTALL_COMMANDS[model]


def _verify_file(path, item):
    try:
        stat = path.stat()
    except OSError:
        return False
    if not path.is_file() or stat.st_size != int(item.get("size") or 0):
        return False
    expected = str(item.get("sha256") or "").lower()
    key = (str(path), stat.st_size, stat.st_mtime_ns, expected)
    if _verify_cache.get(key):
        return True
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
                digest.update(chunk)
    except OSError:
        return False
    if digest.hexdigest().lower() != expected:
        return False
    _verify_cache[key] = True
    return True


def inspect_files(model, folder=None):
    """Return ``(all_present, all_verified)`` for the pinned artifact set."""
    _validate(model)
    folder = Path(folder) if folder is not None else _model_dir(model)
    verified = True
    for item in _manifest(model).get("files", []):
        path = folder / item["target"]
        if not path.is_file():
            return False, False
        if not _verify_file(path, item):
            verified = False
    return True, verified


def files_ready(model, folder=None):
    return inspect_files(model, folder)[1]


def _public(state):
    return {
        **{k: state[k] for k in ("stage", "device") if k in state},
        **({"retryable": False} if state.get("retryable") is False else {}),
        "status": str(state.get("status") or "idle"),
        "downloaded_bytes": int(state.get("downloaded_bytes") or 0),
        "error": str(state.get("error") or ""),
        "file": str(state.get("file") or ""),
    }


def download_status(model, *, ready=None):
    _validate(model)
    if ready is None:
        ready = files_ready(model)
    with _lock:
        state = _states.get(model)
        if state and (state["status"] in ("running", "cancelling") or
                      ("device" in state and state["status"] in ("failed", "cancelled")
                       and state.get("retryable") is not False)):
            return _public(state)
        if ready:
            return {
                "status": "completed",
                "downloaded_bytes": total_bytes(model),
                "error": "",
                "file": "",
            }
        if not state or state["status"] not in ("failed", "cancelled"):
            return _public({})
        snapshot = _public(state)
    # Verification can involve large files. Do not block progress on other models.
    if snapshot.get("retryable") is False:
        folder = _model_dir(model)
        if not any((folder / item["target"]).exists() and not _verify_file(folder / item["target"], item)
                   for item in _manifest(model)["files"]):
            with _lock:
                if _states.get(model) is state:
                    _states.pop(model, None)
                return _public(_states.get(model) or {})
    return snapshot


def _set_progress(model, cancel, **values):
    with _lock:
        state = _states.get(model)
        if state and state.get("cancel") is cancel:
            state.update(values)


def _download_one(model, item, destination, cancel, base_bytes):
    url = download_url(model, item)
    expected_size = int(item["size"])
    expected_hash = str(item["sha256"]).lower()
    digest = hashlib.sha256()
    written = 0
    if cancel.is_set():
        raise _Cancelled()
    try:
        response = requests.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT)
    except requests.RequestException:
        raise _DownloadError("模型下载失败，请检查网络连接后重试") from None
    try:
        status_code = int(getattr(response, "status_code", 200) or 200)
        if status_code != 200:
            raise _DownloadError(f"模型文件下载失败（HTTP {status_code}）")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                if cancel.is_set():
                    raise _Cancelled()
                if not chunk:
                    continue
                written += len(chunk)
                if written > expected_size:
                    raise _IntegrityError("模型文件大小校验失败")
                digest.update(chunk)
                handle.write(chunk)
                _set_progress(
                    model, cancel,
                    downloaded_bytes=base_bytes + written,
                    file=str(item["target"]),
                )
    except requests.RequestException:
        if cancel.is_set():
            raise _Cancelled() from None
        raise _DownloadError("模型下载失败，请检查网络连接后重试") from None
    except TimeoutError:
        raise _DownloadError("模型下载超时，请重试") from None
    except OSError:
        raise _DownloadError("模型文件写入失败，请检查磁盘空间和权限") from None
    finally:
        close = getattr(response, "close", None)
        if close:
            try:
                close()
            except Exception:
                pass
    if cancel.is_set():
        raise _Cancelled()
    if written != expected_size:
        raise _IntegrityError("模型文件大小校验失败")
    if digest.hexdigest().lower() != expected_hash:
        raise _IntegrityError("模型文件 SHA256 校验失败")
    return written


def _publish(folder, staging, items, existing, revision):
    """Publish a new model in one rename, never replace user-provided files."""
    (staging / MARKER).write_text(revision, encoding="ascii")
    if not folder.exists():
        staging.rename(folder)
        return
    # Complete a partial installation using create-if-absent links on the same volume.
    created = []
    try:
        for item in items:
            dest = folder / item["target"]
            if item["target"] in existing:
                if not _verify_file(dest, item):
                    raise _DownloadError("下载期间文件已更改，未覆盖本地文件")
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.parent.resolve() != folder.resolve() / Path(item["target"]).parent:
                raise _DownloadError("模型子目录指向其他位置，已停止写入")
            os.link(staging / item["target"], dest)
            created.append(dest)
        if not (folder / MARKER).exists():
            os.link(staging / MARKER, folder / MARKER)
    except Exception:
        for dest in reversed(created):
            if dest.exists() and dest.samefile(staging / dest.relative_to(folder)):
                dest.unlink()
        raise


def _worker(model, cancel, device=None, reuse_files=False):
    from core import explore_runtime
    staging = None
    try:
        folder = _model_dir(model)
        if folder.resolve() != folder.parent.resolve() / folder.name:
            raise _DownloadError("模型目录指向其他位置，已停止写入")
        def finish():
            if device is not None:
                def update(stage):
                    _set_progress(model, cancel, stage=stage, downloaded_bytes=total_bytes(model), file="")
                explore_runtime.prepare(folder, device, cancel, update)
            _set_progress(model, cancel, status="completed", downloaded_bytes=total_bytes(model),
                          error="", file="", stage="")

        if reuse_files:
            finish()
            return
        items = _manifest(model)["files"]
        existing = {}
        for item in items:
            target = folder / item["target"]
            if target.exists():
                if not (target.is_file() and _verify_file(target, item)):
                    raise _LocalConflict(f"{directory(model)}/{item['target']} 与下载清单不符，未覆盖。"
                                         "请先备份并移走冲突文件，再检查本地模型。")
                existing[item["target"]] = True
        if len(existing) == len(items):
            finish()
            return
        if cancel.is_set():
            raise _Cancelled()
        parent = folder.parent
        parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{model}-", dir=str(parent)))
        downloaded = sum(int(item["size"]) for item in items if item["target"] in existing)
        if shutil.disk_usage(parent).free < total_bytes(model) - downloaded:
            raise _DownloadError("可用磁盘空间不足，请释放空间后重试")
        _set_progress(model, cancel, downloaded_bytes=downloaded, file="")
        for item in items:
            if item["target"] in existing:
                continue
            if cancel.is_set():
                raise _Cancelled()
            _set_progress(model, cancel, file=str(item["target"]))
            staged = staging / item["target"]
            written = _download_one(model, item, staged, cancel, downloaded)
            downloaded += written
            _set_progress(model, cancel, downloaded_bytes=downloaded)
        if cancel.is_set():
            raise _Cancelled()
        _publish(folder, staging, items, existing, _manifest(model)["revision"])
        for item in items:
            path = folder / item["target"]
            stat = path.stat()
            _verify_cache[(str(path), stat.st_size, stat.st_mtime_ns, item["sha256"])] = True
        finish()
    except (_Cancelled, InterruptedError):
        _set_progress(model, cancel, status="cancelled",
                      downloaded_bytes=0, error="", file="")
    except (_DownloadError, explore_runtime.SetupError) as exc:
        _set_progress(model, cancel, status="failed",
                      downloaded_bytes=0, error=str(exc), file="", retryable=not isinstance(exc, _LocalConflict))
    except OSError:
        _set_progress(model, cancel, status="failed",
                      downloaded_bytes=0,
                      error="模型文件写入失败，请检查磁盘空间和权限", file="")
    except Exception:
        _set_progress(model, cancel, status="failed",
                      downloaded_bytes=0,
                      error="模型下载失败，请稍后重试", file="")
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)


def start(model, *, device=None, reuse_files=False):
    """Start a background download worker or reject a concurrent duplicate."""
    _validate(model)
    if device is not None:
        from core import explore_runtime
        explore_runtime.target(device)
    with _lock:
        state = _states.get(model)
        if state and state["status"] in ("running", "cancelling"):
            raise ValueError("该模型正在下载，请等待完成或取消后重试")
        cancel = threading.Event()
        state = {
            "status": "running",
            "downloaded_bytes": 0,
            "error": "",
            "file": "",
            "cancel": cancel,
        }
        if device is not None:
            state.update(device=device, stage="正在准备运行环境" if reuse_files else "")
        _states[model] = state
        thread = threading.Thread(
            target=_worker,
            args=(model, cancel, device, reuse_files),
            daemon=True,
            name=f"embedding-download-{model}",
        )
        _threads[model] = thread
        try:
            thread.start()
        except RuntimeError:
            _threads.pop(model, None)
            _states.pop(model, None)
            raise ValueError("无法启动下载，请稍后重试") from None
        return _public(state)


def cancel(model):
    """Request cancellation.  Returns the current public download state."""
    _validate(model)
    with _lock:
        state = _states.get(model)
        if state and state["status"] == "running":
            state["status"] = "cancelling"
            state["cancel"].set()
        snapshot = _public(state) if state else None
        if snapshot and snapshot["status"] in ("running", "cancelling", "failed", "cancelled"):
            return snapshot
    return download_status(model)


def wait(model, timeout=5):
    """Wait for an active worker (used by tests and graceful shutdown paths)."""
    _validate(model)
    with _lock:
        thread = _threads.get(model)
    if thread and thread.is_alive():
        thread.join(timeout)
    return download_status(model)
