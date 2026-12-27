"""Versioned offline journal data. Optional downloads never block search or replace good data on failure."""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import math
import os
import re
import tempfile
import threading
import time
import zlib
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

import requests

BUNDLE = Path(__file__).with_name("cas2025.csv.gz")
CAS_REVISION = "b0b8759c0f6cc38536a2aafaec5c6924eeba3e91"
CAS_SHA256 = "8be6fb2e8888468e72a83ca0696fb03aa31649a15e5f7a5edbeb750f74e451c7"
FILES = {"cas": "cas2025.csv", "scu": "scu-ranks.json"}
SCU_URL = ("https://clients2.google.com/service/update2/crx?response=redirect&prodversion=140.0.0.0"
           "&acceptformat=crx3&x=id%3Daikhhfekpgfmdcoloneojoijaaoomnen%26uc")
LIMIT = 12 * 1024 * 1024


def stamp(path):
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size, st.st_ino
    except OSError:
        return None


def validate(kind, data):
    if not data or len(data) > LIMIT:
        raise ValueError("指标文件为空或超过 12 MB")
    if kind == "cas":
        rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline="")))
        if not rows or not {"name", "issn", "cas", "quartile", "if", "top"} <= rows[0].keys():
            raise ValueError("需要包含 name、issn、cas、quartile、if、top 的 CSV 表")
        for i, row in enumerate(rows, 2):
            value = row["if"] or "0"
            if (not (row["name"] or "").strip() or row["cas"] not in ("1","2","3","4")
                    or row["quartile"] not in ("", "Q1","Q2","Q3","Q4")
                    or row["top"] not in ("", "0", "1")
                    or not math.isfinite(float(value)) or float(value) < 0
                    or not all(re.fullmatch(r"\d{4}-?\d{3}[\dXx]", s.strip())
                               for s in (row["issn"] or "").split(";"))):
                raise ValueError(f"分区表第 {i} 行数据无效")
        return rows
    if kind != "scu":
        raise ValueError("请选择分区表或川大分级")
    obj = json.loads(data.decode("utf-8-sig"))
    if not isinstance(obj, dict) or not isinstance(obj.get("records"), list) or not obj["records"]:
        raise ValueError("川大分级 JSON 缺少 records")
    if not isinstance(obj.get("version"), str) or not obj["version"].strip():
        raise ValueError("请提供川大分级版本")
    for row in obj["records"]:
        rank = row.get("scu") if isinstance(row, dict) else None
        if (not isinstance(rank, dict) or not isinstance(row.get("name"), str) or not row["name"].strip()
                or rank.get("grade") not in ("A","A-","B","C","D","E")
                or not isinstance(rank.get("field"), str) or not str(rank.get("page","")).isdigit()
                or not all(isinstance(row.get(k), list) and all(isinstance(v, str) for v in row[k])
                           for k in ("abbrs","issns"))):
            raise ValueError("川大分级记录格式无效")
    return obj


@lru_cache(maxsize=5)
def read(kind, path, revision):
    try:
        if path == BUNDLE:
            data = gzip.decompress(path.read_bytes())
            if hashlib.sha256(data).hexdigest() != CAS_SHA256:
                return None
        else:
            with path.open("rb") as f:
                data = f.read(LIMIT + 1)
        return validate(kind, data)
    except (OSError, ValueError, csv.Error, EOFError, TypeError, RecursionError, zlib.error):
        return None


def source(db_path, kind):
    paths = [Path(db_path).with_name(FILES[kind])] if db_path and Path(db_path).name else []
    if kind == "cas":
        paths.append(BUNDLE)
    for path in paths:
        revision = stamp(path)
        if revision and read(kind, path, revision):
            return path, revision
    return None, None


def install(db_path, kind, data):
    validate(kind, data)
    dest = Path(db_path).with_name(FILES[kind])
    dest.parent.mkdir(exist_ok=True, parents=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, dest)
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def _get(url):
    for attempt in range(2):
        try:
            with requests.get(url, stream=True, timeout=(5, 20)) as resp:
                resp.raise_for_status()
                buf = bytearray()
                for chunk in resp.iter_content(65536):
                    buf.extend(chunk)
                    if len(buf) > 32 * 1024 * 1024:
                        raise ValueError("下载文件过大")
                return bytes(buf)
        except requests.RequestException:
            if attempt:
                raise
            time.sleep(0.5)


def download(kind):
    if kind == "cas":
        from concurrent.futures import ThreadPoolExecutor
        base = f"https://raw.githubusercontent.com/yeahzelin/journal-rank-data/{CAS_REVISION}/"
        def get_file(name):
            try:
                return _get(base + name)
            except requests.RequestException:
                return _get(f"https://cdn.jsdelivr.net/gh/yeahzelin/journal-rank-data@{CAS_REVISION}/" + name)
        manifest = json.loads(get_file("manifest.json"))
        edition = next(e for e in manifest["editions"] if e["id"] == "cas2025")
        buf = io.StringIO(newline="")
        writer = csv.DictWriter(buf, fieldnames=edition["columns"])
        writer.writeheader()
        with ThreadPoolExecutor(4) as pool:
            for content in pool.map(get_file, [g["file"] for g in edition["groups"]]):
                writer.writerows(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
        data = buf.getvalue().encode("utf8")
        if hashlib.sha256(data).hexdigest() != CAS_SHA256:
            raise ValueError("分区数据校验失败")
        return data
    if kind != "scu":
        raise ValueError("未知指标来源")
    with ZipFile(io.BytesIO(_get(SCU_URL))) as archive:
        def entry(name):
            if archive.getinfo(name).file_size > 32 * 1024 * 1024:
                raise ValueError("来源文件过大")
            return json.loads(archive.read(name))
        version = entry("manifest.json")["version"]
        data = entry("data/journals.json")
    if data["schemaVersion"] != 1:
        raise ValueError("川大数据格式已变化")
    records = [{k:r[k] for k in ("name","abbrs","issns","scu")} for r in data["records"] if r.get("scu")]
    if not records or (version == "1.2.0" and len(records) != 9144):
        raise ValueError("川大分级数据不完整")
    return json.dumps(dict(version=version, records=records), ensure_ascii=False).encode("utf8")


@lru_cache(maxsize=6)
def _summary(kind, path, revision):
    data = read(kind, path, revision) if path else None
    if kind == "scu":
        return dict(count=len(data["records"]), version=data["version"]) if data else dict(count=0, version="")
    return dict(count=len(data or []), jcr=sum(bool(r["quartile"]) for r in data or []),
                impact=sum(bool(r["if"]) for r in data or []), version="2025")


class Manager:
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.lock = threading.Lock()
        self.running = self.error = self.message = ""
        self.worker = None

    def status(self):
        with self.lock:
            state = dict(running=self.running, error=self.error, message=self.message)
        for kind, filename in FILES.items():
            path, revision = source(self.db_path, kind)
            state[kind] = dict(_summary(kind, path, revision),
                               origin="built-in" if path == BUNDLE else "local" if path else "missing",
                               invalid=self.db_path.with_name(filename).exists() and path != self.db_path.with_name(filename))
        return state

    def start(self, kind, content=None, *, automatic=False):
        if kind not in FILES and kind != "check":
            raise ValueError("未知指标类型")
        with self.lock:
            if self.running:
                raise ValueError("已有指标任务正在进行")
            self.running, self.error, self.message = kind, "", ""
            self.worker = threading.Thread(target=self._run, args=(kind, content, automatic),
                                           name="journal-data", daemon=True)
            self.worker.start()

    def _run(self, kind, content, automatic):
        message = error = ""
        try:
            if kind == "check":
                manifest = json.loads(_get("https://raw.githubusercontent.com/yeahzelin/journal-rank-data/main/manifest.json"))
                latest = next(e for e in manifest["editions"] if e["id"] == "cas2025")
                message = f"上游 CAS 2025 共 {latest['total']} 条，清单更新于 {manifest.get('updated', '未知')}"
                current = source(self.db_path, "scu")
                old = _summary("scu", *current)["version"]
                new = validate("scu", download("scu"))["version"]
                message += f"。川大分级本机 {old or '未安装'}，来源 {new}。"
            else:
                data = content if content is not None else download(kind)
                if not automatic or not self.db_path.with_name(FILES[kind]).exists():
                    install(self.db_path, kind, data)
                    message = "指标已更新，重新打开结果即可查看。"
        except Exception as exc:
            error = ("导入文件格式或内容无效" if content is not None else "获取或校验失败") + "，原有数据保留，可重试。"
            if isinstance(exc, ValueError) and content is not None:
                error += " 请检查表头、版本和字段取值。"
        finally:
            with self.lock:
                self.running, self.error, self.message = "", error, message


def cache_cli(kind):
    """Rebuild only the chosen data file, using the same checks as the web app."""
    import argparse
    from utils.paths import resolve_against_root, resolve_config_file

    parser = argparse.ArgumentParser(description="下载并校验 " + FILES[kind])
    config = parser.add_mutually_exclusive_group()
    config.add_argument("--config", help="使用此配置内的数据库目录")
    config.add_argument("--db", help="以此数据库文件所在位置为目标目录")
    args = parser.parse_args()
    if args.db:
        db_path = Path(args.db).expanduser().resolve()
    elif args.config or resolve_config_file().is_file():
        from main import load_config
        cfg = load_config(args.config or "config/config.yaml")
        if (cfg.get("web") or {}).get("readonly"):
            parser.error("只读配置不允许更新指标文件")
        db_path = Path(cfg["database"]["path"])
    else:
        db_path = resolve_against_root("data/db/chem_daily.db")
    install(db_path, kind, download(kind))
    info = _summary(kind, *source(db_path, kind))
    print(info["version"], info["count"], db_path.with_name(FILES[kind]))
