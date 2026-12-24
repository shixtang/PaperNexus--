"""Offline lexical and optional MiniLM preselection. Never replaces an AI score."""
from __future__ import annotations

import logging
from functools import lru_cache
from threading import Lock
import re
import unicodedata

_ABSTRACT_WEIGHT = 0.35

# Small, domain-generic alias groups.  These are only equivalent spellings of
# the same concept, never bonus points for unrelated words.
_ALIAS_GROUPS = (
    ("mof", (
        "mof", "mofs", "metal-organic framework", "metal-organic frameworks",
        "metal organic framework", "metal organic frameworks",
        "金属有机框架", "金属有机骨架",
    )),
    ("llm", (
        "llm", "llms", "large language model", "large language models",
        "大语言模型", "大型语言模型",
    )),
    ("ai_agent", (
        "ai agent", "ai agents", "agentic ai", "llm agent", "llm agents",
        "ai智能体", "ai 智能体", "智能体",
    )),
    ("gcmc", (
        "gcmc", "grand canonical monte carlo", "grand canonical monte-carlo",
        "巨正则蒙特卡洛", "巨正则系综蒙特卡洛",
    )),
    ("ethane", ("ethane", "c2h6", "乙烷")),
    ("ethylene", ("ethylene", "ethene", "c2h4", "乙烯")),
    ("force_field", ("force field", "force fields", "forcefield", "forcefields", "力场")),
    ("ml", ("machine learning", "machine learned", "机器学习")),
    ("simulation", ("simulation", "simulations", "simulating", "模拟")),
    ("adsorption", ("adsorption", "吸附")),
    ("separation", ("separation", "separations", "分离")),
)

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "based", "between", "by",
    "for", "from", "in", "into", "is", "of", "on", "or", "over", "the",
    "to", "under", "using", "via", "with", "without",
}


def _normalize(text):
    text = unicodedata.normalize("NFKC", str(text or "")).lower()
    text = text.replace("–", "-").replace("—", "-")
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", text)
    return " ".join(text.split())


def _has_cjk(text):
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _alias_pattern(alias):
    if _has_cjk(alias):
        return None
    return re.compile(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])")


_ALIASES = {}
for _concept, _surfaces in sorted(_ALIAS_GROUPS, key=lambda pair: pair[0] != "ai_agent"):
    _items = []
    for _surface in _surfaces:
        _norm = _normalize(_surface)
        if _norm and _norm not in {item[0] for item in _items}:
            _items.append((_norm, _alias_pattern(_norm)))
    _items.sort(key=lambda item: len(item[0]), reverse=True)
    _ALIASES[_concept] = tuple(_items)


def _stem(word):
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("sses", "shes", "ches", "xes", "zes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _alias_in_text(alias, pattern, text):
    if pattern is None:
        return alias in text
    return bool(pattern.search(text))


def _remove_alias(text, alias, pattern):
    if pattern is None:
        return text.replace(alias, " ")
    return pattern.sub(" ", text)


def _parse_topic(topic, cache):
    key = str(topic or "")
    if key in cache:
        return cache[key]
    text = _normalize(key)
    if not text:
        cache[key] = ()
        return ()
    residual = text
    terms = set()
    for concept, aliases in _ALIASES.items():
        for alias, pattern in aliases:
            if _alias_in_text(alias, pattern, residual):
                terms.add("@concept:" + concept)
                residual = _remove_alias(residual, alias, pattern)
    token_concepts = {}
    for concept, aliases in _ALIASES.items():
        for alias, pattern in aliases:
            if pattern is not None and " " not in alias:
                token_concepts[_stem(alias)] = concept
    for word in re.findall(r"[a-z0-9]+", residual):
        if word in _STOPWORDS:
            continue
        stem = _stem(word)
        if len(stem) < 2:
            continue
        concept = token_concepts.get(stem)
        terms.add("@concept:" + concept if concept else "en:" + stem)
    for segment in re.findall(r"[\u4e00-\u9fff]+", residual):
        if len(segment) < 2:
            continue
        for index in range(len(segment) - 1):
            terms.add("zh:" + segment[index:index + 2])
    result = tuple(sorted(terms))
    cache[key] = result
    return result


def _article_profile(row):
    title_parts = [row.get("title") or ""]
    if row.get("title_zh"):
        title_parts.append(row.get("title_zh") or "")
    title_norm = _normalize(" ".join(str(part) for part in title_parts))
    abstract_norm = _normalize(row.get("abstract") or "")
    return {
        "title_norm": title_norm,
        "abstract_norm": abstract_norm,
        "title_tokens": {_stem(w) for w in re.findall(r"[a-z0-9]+", title_norm)},
        "abstract_tokens": {_stem(w) for w in re.findall(r"[a-z0-9]+", abstract_norm)},
    }


def _term_weight(term, article):
    if term.startswith("@concept:"):
        concept = term.split(":", 1)[1]
        aliases = _ALIASES.get(concept, ())
        for field, weight in (("title_norm", 1.0), ("abstract_norm", _ABSTRACT_WEIGHT)):
            if any(_alias_in_text(alias, pattern, article[field]) for alias, pattern in aliases):
                return weight
        return 0.0
    if term.startswith("en:"):
        token = term[3:]
        if token in article["title_tokens"]:
            return 1.0
        if token in article["abstract_tokens"]:
            return _ABSTRACT_WEIGHT
        return 0.0
    if term.startswith("zh:"):
        token = term[3:]
        if token in article["title_norm"]:
            return 1.0
        if token in article["abstract_norm"]:
            return _ABSTRACT_WEIGHT
    return 0.0


def _topics_for(topics_by_id, aid):
    if not topics_by_id:
        return []
    value = topics_by_id.get(aid)
    if value is None:
        value = topics_by_id.get(str(aid))
    if isinstance(value, str):
        return [value]
    result = []
    if isinstance(value, (list, tuple, set)):
        for item in value:
            if isinstance(item, str):
                result.append(item)
            elif isinstance(item, (list, tuple, set)):
                result.extend(sub for sub in item if isinstance(sub, str))
    return result


def _clamp(value):
    return max(0.0, min(1.0, float(value)))


def rank_candidates(rows, topics_by_id, *, semantic_scores=None):
    """Return ``{article_id: priority}`` with priorities clamped to 0..1.

    Each article takes its best matching topic across all supplied topics.
    Title matches weigh more than abstract matches.  ``semantic_scores`` is an
    optional cosine similarity per paper for the eligible research topics.
    """
    rows = list(rows)
    topic_cache = {}
    scores = {}
    for row in rows:
        aid = row.get("id")
        if aid in scores:
            continue
        article = _article_profile(row)
        best = 0.0
        for topic in _topics_for(topics_by_id, aid):
            terms = _parse_topic(topic, topic_cache)
            if not terms:
                continue
            matched = sum(_term_weight(term, article) for term in terms)
            best = max(best, min(1.0, matched / len(terms)))
        score = _clamp(best)
        if semantic_scores:
            semantic = semantic_scores.get(aid)
            if semantic is None:
                semantic = semantic_scores.get(str(aid))
            if semantic is not None:
                try:
                    score = _clamp(0.65 * score + 0.35 * _clamp((float(semantic) - 0.15) / 0.60))
                except (TypeError, ValueError):
                    pass
        scores[aid] = score
    return scores


_vector_lock = Lock()


@lru_cache(maxsize=1)
def _encoder(folder):
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=192)
    tokenizer.enable_padding()
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 3
    session = ort.InferenceSession(str(folder / "model.onnx"), opts,
                                   providers=["CPUExecutionProvider"])
    return tokenizer, session


def semantic_matches(rows, topics_by_id):
    """Use only local files. Missing optional packages or model never block collection."""
    from utils.paths import resolve_against_root

    folder = resolve_against_root("data/models/all-MiniLM-L6-v2")
    if not (folder / "model.onnx").is_file() or not (folder / "tokenizer.json").is_file():
        return {}
    eligible = {r["id"]: _topics_for(topics_by_id, r["id"]) for r in rows}
    topics = list(dict.fromkeys(t for group in eligible.values() for t in group if t.strip()))
    if not topics:
        return {}
    try:
        import numpy as np

        with _vector_lock:
            tokenizer, session = _encoder(folder)

            def encode(texts):
                batch = tokenizer.encode_batch(texts)
                inputs = {"input_ids": np.asarray([x.ids for x in batch], dtype=np.int64),
                          "attention_mask": np.asarray([x.attention_mask for x in batch], dtype=np.int64)}
                vectors = session.run(None, inputs)[0]
                if vectors.ndim != 2 or vectors.shape != (len(batch), 384) or not np.isfinite(vectors).all():
                    raise ValueError("invalid pooled embeddings")
                return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)

            index = {topic: i for i, topic in enumerate(topics)}
            matrix = np.vstack([encode(topics[i:i+24]) for i in range(0, len(topics), 24)])
            scores = {}
            for i in range(0, len(rows), 16):
                group = rows[i:i+16]
                texts = [((r.get("title") or "") + ". " + (r.get("abstract") or ""))[:2500]
                         for r in group]
                similarities = encode(texts) @ matrix.T
                for r, sims in zip(group, similarities):
                    aid = r["id"]
                    valid = [index[t] for t in eligible[aid] if t in index]
                    if valid:
                        scores[aid] = float(sims[valid].max())
            return scores
    except Exception as exc:
        logging.getLogger(__name__).warning("向量预选不可用，回退本地关键词匹配 (%s)", type(exc).__name__)
        return {}
