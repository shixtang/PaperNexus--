"""Bounded, process-local author metadata. Never cache an identity decision."""
import copy
import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, TimeoutError
from contextvars import ContextVar
from contextlib import contextmanager

DAY = 86400
TTL = {"homepage": DAY, "title": 90 * DAY, "title_batch": 90 * DAY, "doi": 30 * DAY,
       "author": 7 * DAY, "ai": DAY, "page": 120}
_current = ContextVar("author_metadata", default=None)


class Cancelled(Exception):
    pass


def current():
    return _current.get()


@contextmanager
def use(session):
    token = _current.set(session)
    try:
        yield
    finally:
        _current.reset(token)


class MetadataStore:
    """Share completed records and in-flight requests only within one Explorer."""
    def __init__(self, budget=48 * 1024 * 1024):
        self.lock = threading.Lock()
        self.data = OrderedDict()
        self.pending = {}
        self.budget = budget
        self.size = 0

    def session(self, cancel=None, refresh=False):
        return Session(self, cancel, refresh)

    def get(self, key):
        # Caller holds lock. Returned values are immutable inside the cache.
        item = self.data.get(key)
        if not item:
            return None
        if item[0] <= time.monotonic():
            self.size -= self.data.pop(key)[1]
            return None
        self.data.move_to_end(key)
        return item[2]

    def put(self, key, value):
        size = len(json.dumps(value, ensure_ascii=False).encode())
        if size > self.budget // 2:
            return
        with self.lock:
            old = self.data.pop(key, None)
            self.size -= old[1] if old else 0
            self.data[key] = (time.monotonic() + TTL[key[0]], size, copy.deepcopy(value))
            self.size += size
            while self.size > self.budget or len(self.data) > 2048:
                self.size -= self.data.popitem(last=False)[1][1]


class Session:
    def __init__(self, store, cancel=None, refresh=False):
        self.store, self.cancel, self.refresh = store, cancel, refresh
        self.started = time.monotonic()
        self.stats = {}
        self.seen = set()

    def check(self):
        if self.cancel is not None and self.cancel.is_set():
            raise Cancelled()

    def count(self, key, amount=1):
        with self.store.lock:
            self.stats[key] = self.stats.get(key, 0) + amount

    def metrics(self):
        with self.store.lock:
            return dict(self.stats, elapsed_ms=round((time.monotonic()-self.started)*1000))

    @staticmethod
    def key(kind, identity):
        return kind, hashlib.sha256(str(identity).encode()).digest()

    def find(self, kind, identity):
        self.check()
        key = self.key(kind, identity)
        with self.store.lock:
            if self.refresh and key not in self.seen:
                return None
            value = self.store.get(key)
        if value is not None:
            self.count(kind + "_hits")
        return copy.deepcopy(value)

    def remember(self, kind, identity, value):
        key = self.key(kind, identity)
        self.store.put(key, value)
        with self.store.lock:
            self.seen.add(key)

    def request(self, kind, identity, loader):
        self.check()
        key = self.key(kind, identity)
        with self.store.lock:
            value = None if self.refresh and key not in self.seen else self.store.get(key)
            flight = self.store.pending.get(key)
            owner = value is None and flight is None
            if owner:
                flight = self.store.pending[key] = Future()
        if value is not None:
            self.count(kind + "_hits")
            return copy.deepcopy(value)
        if not owner:
            self.count(kind + "_shared")
            while not flight.done():
                self.check()
                try:
                    flight.result(timeout=0.2)
                except TimeoutError:
                    continue
            return copy.deepcopy(flight.result())
        start = time.monotonic()
        self.count(kind + "_loads")
        try:
            value = loader()
            if value:
                self.remember(kind, identity, value)
            flight.set_result(copy.deepcopy(value))
            return value
        except Exception as exc:
            flight.set_exception(exc)
            raise
        finally:
            self.count(kind + "_ms", round((time.monotonic() - start) * 1000))
            with self.store.lock:
                self.store.pending.pop(key, None)


def request(kind, identity, loader):
    session = current()
    return session.request(kind, identity, loader) if session else loader()


def author_page(aid, *, prefetch=False, **options):
    from integrations import openalex
    key = (aid, json.dumps(options, sort_keys=True), bool(openalex._API_KEY))
    load = lambda: openalex.get_author_works_page(aid, **options)
    session = current()
    if not session:
        return load()
    if prefetch:
        return session.request("page", key, load)
    # Consume only a prefetched first page. Subsequent "update" requests must
    # contact the source and get a fresh pagination cursor.
    with session.store.lock:
        item = session.store.data.pop(session.key("page", key), None)
        if item:
            session.store.size -= item[1]
    if item and item[0] > time.monotonic():
        session.count("page_hits")
        return item[2]
    return load()


def title_phrases(items, *, alternate=False):
    """Return conservative, bounded phrases, never operators from the page."""
    batch = []
    for item in items:
        if item.get("doi") or item.get("ai_nomination"):
            continue
        words = re.findall(r"[^\W_]+", str(item.get("title") or "").lower())
        phrases = (" ".join(words[i:i + 8]) for i in range(max(1, len(words) - 7)))
        phrase = (" ".join(words[:5]) if alternate else
                  max(phrases, key=lambda s: sum(c.isalpha() for c in s)))
        if len(phrase) < 18 or len(phrase) > 160:
            continue
        term = '"' + phrase + '"'
        if len(batch) >= 18 or len(" OR ".join(batch + [term]).encode()) > 1200:
            yield batch
            batch = []
        if term not in batch:
            batch.append(term)
    if batch:
        yield batch


def batch_titles(items, fields, *, alternate=False):
    """Phrase search is candidate generation only. The caller rechecks every record."""
    from integrations import openalex
    session = current()
    for terms in title_phrases(items, alternate=alternate):
        if len(terms) < 2:
            continue
        expr = "title.search:" + " OR ".join(terms)
        if alternate:
            years = sorted({str(item["year"]) for item in items if item.get("year")})
            if years:
                expr = "publication_year:" + "|".join(years) + "," + expr
        def load():
            data = openalex._get("/works", {
                "filter": expr, "per-page": 80, "select": fields,
            }, timeout=10)
            return [w for w in (data or {}).get("results", []) if isinstance(w, dict)]
        try:
            yield from session.request("title_batch", (expr, fields), load)
        except Cancelled:
            raise
        except Exception:
            session.count("title_batch_errors")
            # Other routes remain available for every citation.
            return
