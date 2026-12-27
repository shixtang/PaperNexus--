"""Install only the bundled embedding recipes. Never run a client-supplied command."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys
import tempfile
import time

from core import explore_downloads as downloads

DEVICES = ("auto", "cpu", "cuda")
_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_gpu_cache = (0, "")


class SetupError(Exception):
    """Message safe for the web client."""


def gpu_name():
    global _gpu_cache
    if time.monotonic() < _gpu_cache[0]:
        return _gpu_cache[1]
    name = ""
    if sys.platform in ("win32", "linux") and platform.machine().lower() in ("amd64", "x86_64"):
        try:
            probe = subprocess.run(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                capture_output=True, text=True, errors="replace", timeout=3, creationflags=_FLAGS)
            if not probe.returncode and probe.stdout.strip():
                name = probe.stdout.splitlines()[0].strip()[:120]
        except (OSError, subprocess.TimeoutExpired):
            pass
    _gpu_cache = (time.monotonic() + 60, name)
    return name


def target(preference):
    if preference not in DEVICES:
        raise ValueError("运行设备仅支持 auto、cpu 或 cuda")
    return ("cuda" if gpu_name() else "cpu") if preference == "auto" else preference


def _root(folder):
    return folder.parent.parent / "embedding-runtimes" / folder.name


def _env_dir(folder, device):
    if folder.name not in downloads.MODELS or device not in ("cuda", "cpu"):
        raise ValueError("无效的运行环境")
    return _root(folder) / f"{device}-v1-py{sys.version_info.major}{sys.version_info.minor}"


def _python(directory):
    return directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _signature(folder):
    return sorted([p.relative_to(folder).as_posix(), p.stat().st_size, p.stat().st_mtime_ns]
                  for p in folder.rglob("*") if p.is_file() and ".cache" not in p.parts)


def active(folder):
    """A verified selection is local to the model, data root and Python ABI."""
    try:
        record = json.loads((_root(folder) / "active.json").read_text("utf-8"))
        device = record["device"]
        directory = _env_dir(folder, device)
        if (directory.resolve() == folder.parent.parent.resolve() / "embedding-runtimes" / folder.name / directory.name
                and directory.name == record["environment"] and _python(directory).is_file()
                and (directory / "pyvenv.cfg").is_file() and record["files"] == _signature(folder)
                and record["preference"] in DEVICES):
            return dict(device=device, preference=record["preference"], python=str(_python(directory)))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _stop_installer(proc):
    # pip --python and Windows venv launchers can both spawn child interpreters.
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"),
                            "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=_FLAGS, timeout=10)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def _run(command, cancel, timeout, failure):
    # Do not inherit package indexes, pip targets, PYTHONPATH or application credentials.
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR", "HOME",
               "USERPROFILE", "LOCALAPPDATA", "APPDATA", "LANG", "HTTPS_PROXY", "HTTP_PROXY",
               "NO_PROXY", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "PROGRAMFILES", "PATHEXT"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    env["PIP_CONFIG_FILE"] = os.devnull
    if cancel.is_set():
        raise InterruptedError()
    end = time.monotonic() + timeout
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, env=env, creationflags=_FLAGS,
                          start_new_session=os.name != "nt") as proc:
        while proc.poll() is None:
            if cancel.wait(.25) or time.monotonic() >= end:
                _stop_installer(proc)
                if cancel.is_set():
                    raise InterruptedError()
                raise SetupError(failure + "（超时）")
        if proc.returncode:
            raise SetupError(failure)


def _install(folder, device, cancel, update):
    directory = _env_dir(folder, device)
    base = folder.parent.parent.resolve()
    if directory.resolve() != base / "embedding-runtimes" / folder.name / directory.name:
        raise SetupError("运行环境目录指向其他位置，已停止安装")
    update("正在创建独立 Python 环境")
    directory.parent.mkdir(parents=True, exist_ok=True)
    py = _python(directory)
    from importlib import metadata
    try:
        external_pip = tuple(map(int, metadata.version("pip").split(".")[:2])) >= (22, 3)
    except (metadata.PackageNotFoundError, ValueError):
        external_pip = False
    _run([sys.executable, "-I", "-m", "venv", *(["--without-pip"] if external_pip else []),
          str(directory)], cancel, 90, "创建独立环境失败，请检查 Python venv 和目录权限")
    pip = [sys.executable if external_pip else str(py), "-I", "-m", "pip", "--isolated",
           "--disable-pip-version-check", *(["--python", str(py)] if external_pip else []),
           "install", "--only-binary=:all:", "--timeout", "90", "--retries", "2"]
    packages = ["numpy>=1.24,<3"]
    if folder.name == downloads.MODEL:
        if sys.platform in ("win32", "linux") and platform.machine().lower() in ("amd64", "x86_64"):
            channel = "cu128" if device == "cuda" else "cpu"
            update("正在安装 PyTorch " + ("CUDA 12.8（数 GB）" if device == "cuda" else "CPU"))
            _run([*pip, "--no-deps", "--index-url", "https://download.pytorch.org/whl/" + channel,
                  "torch==2.9.1+" + channel], cancel, 3600,
                 "PyTorch 安装失败，请检查网络、磁盘空间及 pip 版本，或改用 CPU")
        packages += ["torch==2.9.1", "sentence-transformers==5.1.2", "transformers==4.57.3"]
    else:
        packages += ["tokenizers>=0.20,<0.23", "onnxruntime-gpu[cuda,cudnn]==1.23.2"
                     if device == "cuda" else "onnxruntime>=1.20,<2"]
    update("正在安装模型运行依赖" + ("及 CUDA 库" if device == "cuda" else ""))
    _run([*pip, "--index-url", "https://pypi.org/simple", *packages], cancel, 3600,
         "依赖安装失败，请检查 PyPI 网络、磁盘空间及 Python 和 pip 版本后重试")
    return py


def prepare(folder, preference, cancel, update):
    from core import explore_embeddings
    device = target(preference)
    if device == "cuda" and not gpu_name():
        raise SetupError("未检测到可用的 NVIDIA 显卡，请检查驱动或选择 CPU")
    old = active(folder)
    if old and old["device"] == device:
        py = Path(old["python"])
    else:
        py = _install(folder, device, cancel, update)
    update("正在验证 " + ("GPU / CUDA" if device == "cuda" else "CPU") + " 实际推理")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            scores, meta = explore_embeddings.run_encoder(
                py, folder, Path(tmp) / "probe.db", ["local check", "local inference"],
                cancel, device=device)
        if meta["device"] != device or len(scores) != 1 or not -1.01 <= scores[0] <= 1.01:
            raise ValueError("invalid inference")
    except InterruptedError:
        raise
    except Exception:
        raise SetupError("GPU 推理未通过，请检查驱动和显存，或选择 CPU 重试" if device == "cuda"
                         else "CPU 推理未通过，请检查模型文件与可用内存后重试") from None
    if cancel.is_set():
        raise InterruptedError()
    record = dict(device=device, preference=preference, environment=_env_dir(folder, device).name,
                  files=_signature(folder))
    handle = tempfile.NamedTemporaryFile(mode="w", dir=_root(folder), delete=False, encoding="utf-8")
    try:
        with handle:
            json.dump(record, handle)
        os.replace(handle.name, _root(folder) / "active.json")
    finally:
        Path(handle.name).unlink(missing_ok=True)
