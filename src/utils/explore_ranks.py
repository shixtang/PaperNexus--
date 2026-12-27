"""One offline journal identity and badge resolver for catalog, search, and library."""
from __future__ import annotations

import gzip
import html
import json
import re
import sqlite3
import unicodedata
from functools import lru_cache
from pathlib import Path

from utils import journal_data
from utils.journal_metrics import SEED_METRICS


@lru_cache(maxsize=32768)
def clean_name(text):
    return " ".join(html.unescape(text or "").split())


@lru_cache(maxsize=65536)
def name_key(text):
    text = unicodedata.normalize("NFKC", clean_name(text)).casefold()
    return " ".join(re.sub(r"[\s:–—-]+", " ", text.replace("&", " and ")).split())


@lru_cache(maxsize=65536)
def alias_key(text):
    return " ".join(re.findall(r"[^\W_]+", name_key(text).removeprefix("the ")))


@lru_cache(maxsize=65536)
def _serial(raw):
    value = raw.strip().replace(" ", "").upper()
    if re.fullmatch(r"\d{4}-?\d{3}[\dX]", value):
        return value[:4] + "-" + value[-4:]
    return ""


def normalize_issn(raw):
    return _serial(str(raw or ""))


def normalize_issns(raw):
    if isinstance(raw, str):
        raw = re.split(r"[,;|\s]+", raw)
    if not isinstance(raw, (list, tuple, set)):
        return []
    return list(dict.fromkeys(s for v in raw if (s := normalize_issn(v))))


@lru_cache(maxsize=32768)
def _serial_tuple(values):
    return tuple(sorted(set(normalize_issns(values))))


def serials(paper):
    common = paper.get("journal_issns")
    if (not paper.get("issns") and not paper.get("issn") and not paper.get("ISSN")
            and not paper.get("issn_l") and not paper.get("journal_issn_l")):
        if not common:
            return ()
        if isinstance(common, (tuple, list)) and all(isinstance(v, str) for v in common):
            return _serial_tuple(tuple(common))
    values = []
    for field in ("journal_issns", "issns", "issn", "ISSN", "issn_l", "journal_issn_l"):
        if paper.get(field):
            values.extend(normalize_issns(paper[field]))
    return tuple(sorted(set(values)))


def reference_serials(record):
    """Keep only normalized publication identifiers when a verified reference is serialized."""
    primary = record.get("primary_location")
    source = primary.get("source") if isinstance(primary, dict) else None
    ids = serials(source if isinstance(source, dict) else record)
    return {"journal_issns": list(ids[:16])} if ids else {}


def merge_journal(target, incoming):
    ids = set(serials(target)) | set(serials(incoming))
    if ids:
        target["journal_issns"] = sorted(ids)
    for key in ("journal", "journal_issn_l", "journal_source_id", "journal_publisher"):
        if not target.get(key) and incoming.get(key):
            target[key] = incoming[key]


def _put(table, key, value):
    if key and (key not in table or table[key] is not value):
        table[key] = value if key not in table else None


class RankIndex(dict):
    def __init__(self):
        super().__init__()
        self.aliases = {}
        self.entries = []


@lru_cache(maxsize=1)
def _directory():
    """The public directory is independent of subscriptions and ranking editions."""
    path = Path(__file__).with_name("journal_catalog.json.gz")
    names = {}
    try:
        with gzip.open(path, "rt", encoding="utf8") as f:
            for row in json.load(f):
                k = name_key(row[0])
                ids = set(normalize_issns(row[1]))
                if not k or not ids:
                    continue
                if k not in names:
                    names[k] = ids
                elif not names[k].isdisjoint(ids):
                    names[k].update(ids)
                else:
                    names[k] = set()
    except (OSError, ValueError, EOFError, TypeError, IndexError):
        return {}
    return names


@lru_cache(maxsize=4)
def _load(path, revision):
    index = RankIndex()
    origin = "bundle" if path == journal_data.BUNDLE else "local_csv"
    for row in journal_data.read("cas", path, revision) or ():
        ids = normalize_issns(row["issn"])
        entry = dict(cas_zone=int(row["cas"]), jcr=row["quartile"] or None,
                     impact_factor=float(row["if"]) if row["if"] else None,
                     cas_top=row["top"] == "1", metric_source="cas2025",
                     metric_origin=origin, _serials=ids)
        index.entries.append((row["name"], entry))
        _put(index, name_key(row["name"]), entry)
        _put(index.aliases, alias_key(row["name"]), entry)
        for num in ids:
            _put(index, num, entry)
    for seed in SEED_METRICS:
        entry = index.get(normalize_issn(seed.get("issn")))
        if entry:
            for name in (seed.get("name"), seed.get("full_name")):
                _put(index.aliases, alias_key(name), entry)
    return index


def ranks(db_path):
    path, rev = journal_data.source(db_path, "cas")
    return _load(path, rev) if path else {}


@lru_cache(maxsize=3)
def _scu(path, revision):
    data = journal_data.read("scu", path, revision)
    names, aliases, ids = {}, {}, {}
    for row in (data or {}).get("records", ()):
        rank = row["scu"]
        info = dict(scu_grade=rank["grade"], scu_field=rank["field"],
                    scu_page=int(rank["page"]), scu_version=data["version"])
        for table, keys in ((names, [row["name"]]), (aliases, row["abbrs"]),
                            (ids, normalize_issns(row["issns"]))):
            for value in keys:
                key = name_key(value)
                if key:
                    table[key] = None if key in table and table[key] != info else info
    return {**aliases, **names, **ids}


def scu_ranks(db_path):
    path, rev = journal_data.source(db_path, "scu")
    return _scu(path, rev) if path else {}


_REFERENCE = {m["name"]: m for m in SEED_METRICS}
_METRIC_FIELDS = ("name", "full_name", "issn", "cas_zone", "if_value", "updated_at")


def _metric_rows(conn):
    cursor = conn.execute("SELECT * FROM journal_metrics ORDER BY name")
    columns = [c[0] for c in cursor.description]
    return tuple(tuple(m.get(k) for k in _METRIC_FIELDS) for m in
                 (dict(zip(columns, row)) for row in cursor))


@lru_cache(maxsize=4)
def index_metrics(rows):
    out, custom = {}, {}
    for row in rows:
        m = dict(zip(_METRIC_FIELDS, row))
        seed = _REFERENCE.get(m["name"])
        m["_overrides"] = tuple(field for field in ("cas_zone", "if_value")
                                if (m[field] != seed.get(field) if seed else m[field] is not None))
        for k in (m["name"], m["full_name"], normalize_issn(m["issn"])):
            if k:
                _put(custom if m["_overrides"] else out, name_key(k), m)
    return {**out, **custom}


def local_metrics(conn):
    return index_metrics(_metric_rows(conn))


def metric_snapshot(db_path):
    if not db_path or not Path(db_path).is_file():
        return ()
    try:
        conn = sqlite3.connect(Path(db_path).absolute().as_uri()+"?mode=ro", uri=True, timeout=1)
        try:
            return _metric_rows(conn)
        finally:
            conn.close()
    except sqlite3.Error:
        return ()


def database_metrics(db_path):
    return index_metrics(metric_snapshot(db_path))


def _one(index, keys):
    result = None
    for k in keys:
        if k not in index:
            continue
        hit = index[k]
        if hit is None or (result is not None and hit is not result):
            return None, True
        result = hit
    return result, False


def _match(key, ids, index):
    hit, conflict = _one(index, ids)
    named = index.get(key)
    if ids and not named and key and key not in index:
        named = getattr(index, "aliases", {}).get(alias_key(key))
    if conflict or (hit and named and hit is not named):
        return None, "conflict"
    if hit:
        return hit, "issn"
    if key in index:
        if not named or (ids and named.get("_serials") and set(ids).isdisjoint(named["_serials"])):
            return None, "conflict"
        return named, "name"
    if named and ids:
        return None, "conflict"
    if not key or ids:
        return None, "missing"
    aliases = getattr(index, "aliases", {})
    alias = alias_key(key)
    if alias in aliases and aliases[alias] is None:
        return None, "conflict"
    entry = aliases.get(alias)
    if entry:
        return entry, "alias"
    if isinstance(index, RankIndex):
        directory = _directory()
        known = directory.get(key)
        if known is not None:
            linked, ambiguous = _one(index, known)
            if ambiguous or not known:
                return None, "conflict"
            if linked:
                return linked, "catalog"
    return None, "missing"


@lru_cache(maxsize=8192)
def _preprint(key):
    return bool(re.match(r"^(arxiv|biorxiv|medrxiv|chemrxiv|research square)(?:\b|:)", key))


class Resolver:
    """A request captures one edition. Memoized results contain no article/user content."""
    def __init__(self, index, metrics=None, scu=None):
        self.index, self.metrics, self.scu = index, metrics or {}, scu or {}
        self.cache = {}
        self.source_ids = {}

    def prime(self, papers):
        """Resolve a source ID only from consistent ISSNs in this batch, independent of order."""
        known = {}
        for p in papers:
            source = p.get("journal_source_id")
            if not isinstance(source, str) or not source:
                continue
            ids = serials(p)
            if ids:
                known.setdefault(source, set()).add(ids)
        for source, groups in known.items():
            merged = set(next(iter(groups)))
            while groups:
                related = {g for g in groups if not merged.isdisjoint(g)}
                if not related:
                    break
                groups.difference_update(related)
                for group in related:
                    merged.update(group)
            self.source_ids[source] = () if groups else tuple(sorted(merged))
        return self

    def resolve(self, paper):
        title = paper.get("journal") or paper.get("resolved_journal") or paper.get("venue") or paper.get("container_title") or ""
        if not isinstance(title, str):
            title = ""
        key = name_key(title)
        ids = serials(paper)
        source = paper.get("journal_source_id")
        if not ids and source and isinstance(source, str):
            ids = self.source_ids.get(source, ())
        kind = str(paper.get("type") or "").casefold()
        if (kind in ("preprint", "posted-content", "dissertation", "dataset") or
                (not ids and _preprint(key))):
            return {"journal_match": "not_applicable"}
        token = (key, ids)
        if token not in self.cache:
            self.cache[token] = self._lookup(key, ids)
        return self.cache[token]

    def _lookup(self, key, ids):
        index, scu = self.index, self.scu
        entry, match = _match(key, ids, index)
        if match == "conflict":
            return {"journal_match": match}
        local = self.metrics.get(key)
        if isinstance(local, sqlite3.Row):
            local = dict(local)
        linked = (entry or {}).get("_serials", ())
        candidates = set(ids).union(linked)
        if candidates and self.metrics:
            by_id, ambiguous = _one(self.metrics, (name_key(s) for s in candidates))
            if by_id:
                local = dict(by_id) if isinstance(by_id, sqlite3.Row) else by_id
            elif ambiguous or (local and local.get("issn") and normalize_issn(local["issn"]) not in candidates):
                local = None
        if not entry and local:
            entry = index.get(normalize_issn(local.get("issn"))) or index.get(name_key(local.get("full_name")))
            if entry:
                candidates.update(entry.get("_serials", ()))
            match = "local"
        fields = {}
        if entry:
            fields.update({k:v for k,v in entry.items() if not k.startswith("_")})
        elif local:
            fields.update(impact_factor=local.get("if_value"), cas_zone=local.get("cas_zone"),
                          metric_date=local.get("updated_at"), metric_source="local")
        if entry and local and local.get("_overrides"):
            for field in local["_overrides"]:
                fields["impact_factor" if field == "if_value" else field] = local[field]
            fields.update(metric_override=list(local["_overrides"]), metric_date=local["updated_at"])
        if not entry and local and normalize_issn(local.get("issn")):
            candidates.add(normalize_issn(local["issn"]))
        if scu:
            keys = {name_key(s) for s in candidates}
            if key:
                keys.add(key)
            matches = [scu[k] for k in keys if k in scu]
            if matches and matches[0] and all(m == matches[0] for m in matches):
                fields.update(matches[0])
                if match == "missing":
                    match = "issn" if ids else "name"
            elif matches:
                fields["scu_conflict"] = True
        if match == "missing":
            match = ("incomplete" if not key and not ids else "unavailable" if not index
                     else "conflict" if fields.get("scu_conflict") else "unlisted")
        fields["journal_match"] = match
        if candidates:
            fields["matched_issns"] = sorted(candidates)
        return fields


def resolver(db_path, conn=None):
    metrics = local_metrics(conn) if conn is not None else database_metrics(db_path)
    return Resolver(ranks(db_path), metrics, scu_ranks(db_path))


def annotate(p, index, metrics, scu=None):
    p["journal"] = clean_name(p.get("journal"))
    p.update(Resolver(index, metrics, scu).resolve(p))


def annotate_articles(rows, db_path, conn):
    if rows:
        from core import journal_links
        journal_links.enrich(conn, rows, library=True)
        lookup = resolver(db_path, conn).prime(rows)
        for row in rows:
            row.update(lookup.resolve(row))
