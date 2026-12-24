"""Offline journal catalog search and subscription helpers.

The DOAJ and OpenAlex snapshot is parsed lazily and cached. Optional CAS/SCU files live
next to the configured database; tests can point CATALOG_PATH at a fixture.
"""
from __future__ import annotations

import csv
import gzip
import json
import math
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from utils import explore_ranks, presets

CATALOG_PATH = Path(__file__).resolve().parents[1] / "utils" / "journal_catalog.json.gz"

FIELDS = [
    "材料", "化学", "化工", "计算机", "物理", "数学", "生物", "医学",
    "药学", "农学", "环境", "能源", "工程", "地球科学", "社科",
    "经济管理", "教育", "法学", "心理学", "人文艺术", "信息管理", "综合",
]

_FIELD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "材料": ("材料", "材料科学", "materials", "material", "materials science"),
    "化学": ("化学", "chemistry", "chemical"),
    "化工": ("化工", "化学工程", "chemical engineering", "process engineering"),
    "计算机": ("计算机", "计算机科学", "computer", "computing", "computer science"),
    "物理": ("物理", "物理学", "physics"),
    "数学": ("数学", "mathematics", "math", "statistics"),
    "生物": ("生物", "生物学", "biology", "biological"),
    "医学": ("医学", "medicine", "medical", "health"),
    "药学": ("药学", "pharmacy", "pharmacology", "pharmaceutical"),
    "农学": ("农学", "农业", "agriculture", "agricultural", "agronomy"),
    "环境": ("环境", "环境科学", "environment", "environmental"),
    "能源": ("能源", "energy", "renewable energy"),
    "工程": ("工程", "engineering", "technology"),
    "地球科学": ("地球科学", "地学", "geoscience", "geology", "geography", "earth science"),
    "社科": ("社科", "社会科学", "social science", "social sciences"),
    "经济管理": ("经济管理", "经济", "管理", "economics", "business", "management"),
    "教育": ("教育", "教育学", "education", "educational"),
    "法学": ("法学", "法律", "law", "legal"),
    "心理学": ("心理学", "心理", "psychology", "psychological"),
    "人文艺术": ("人文艺术", "人文", "艺术", "humanities", "arts", "history", "philosophy", "literature"),
    "信息管理": ("信息管理", "图书情报", "library science", "information science"),
    "综合": ("综合", "general", "multidisciplinary"),
}

# Each field maps subject/keyword phrases to a Chinese discipline.  The broad
# top-level LCC names are included so DOAJ-only records still get a useful field.
_FIELD_TERMS: dict[str, tuple[str, ...]] = {
    "材料": (
        "materials science", "materials", "material", "metallurgy", "ceramics",
        "composite", "composites", "polymer", "polymers", "nanotechnology",
        "nanomaterials", "metal-organic", "metal organic", "mof", "mofs",
        "porous", "microporous", "mesoporous", "adsorption", "coating", "coatings",
        "biomaterials", "crystallography", "crystal growth", "thin films",
    ),
    "化学": (
        "chemistry", "chemical", "catalysis", "catalyst", "catalysts", "catalytic",
        "electrochemistry", "organic chemistry", "inorganic chemistry",
        "analytical chemistry", "physical chemistry", "theoretical chemistry",
        "spectroscopy", "chromatography", "molecular", "separation", "separations",
        "photochemistry", "polymer chemistry", "surface chemistry",
    ),
    "化工": (
        "chemical engineering", "chemical technology", "chemical industries",
        "chemical industry", "process engineering", "industrial chemistry",
        "chemical technology", "reaction engineering", "separation processes",
    ),
    "计算机": (
        "computer science", "computer", "computing", "informatics", "software",
        "artificial intelligence", "machine learning", "deep learning", "data science",
        "algorithm", "algorithms", "cybersecurity", "computer networks",
        "information technology", "electronic computers", "programming",
    ),
    "物理": (
        "physics", "astronomy", "astrophysics", "optics", "quantum", "condensed matter",
        "nuclear physics", "thermodynamics", "acoustics", "electromagnetism",
        "mathematical physics", "statistical physics", "photonic", "photonics",
    ),
    "数学": (
        "mathematics", "statistics", "probability", "numerical analysis", "algebra",
        "geometry", "topology", "applied mathematics", "mathematical logic",
    ),
    "生物": (
        "biology", "biological", "biochemistry", "molecular biology", "genetics",
        "ecology", "botany", "zoology", "microbiology", "biotechnology", "biophysics",
        "cell biology", "evolution", "physiology", "bioinformatics",
    ),
    "医学": (
        "medicine", "medical", "clinical", "public health", "nursing", "dentistry",
        "surgery", "oncology", "cardiology", "psychiatry", "epidemiology", "health",
        "immunology", "pathology", "pediatrics", "radiology", "obstetrics",
        "rehabilitation", "pharmacology", "drug", "drugs",
    ),
    "药学": (
        "pharmacology", "pharmacy", "pharmaceutical", "pharmaceutics", "drug",
        "drugs", "pharmacokinetics", "medicinal chemistry", "toxicology",
    ),
    "农学": (
        "agriculture", "agricultural", "agronomy", "crop", "crops", "soil",
        "horticulture", "animal culture", "veterinary", "forestry", "fisheries",
        "food science", "plant science", "plant breeding", "entomology",
    ),
    "环境": (
        "environment", "environmental", "pollution", "pollutant", "pollutants",
        "climate", "sustainability", "water treatment", "wastewater", "waste",
        "conservation", "biodiversity", "ecology", "environmental engineering",
    ),
    "能源": (
        "energy", "renewable", "solar", "battery", "batteries", "fuel", "fuels",
        "fuel cell", "fuel cells", "wind power", "nuclear energy", "energy storage",
        "power engineering", "supercapacitor", "supercapacitors",
    ),
    "工程": (
        "engineering", "mechanical", "civil engineering", "electrical engineering",
        "control engineering", "manufacturing", "robotics", "aerospace",
        "transportation", "mining", "industrial technology", "technology",
    ),
    "地球科学": (
        "geography", "geology", "geophysics", "earth science", "meteorology",
        "climatology", "oceanography", "cartography", "anthropogeography",
        "physical geography", "mineralogy", "paleontology",
    ),
    "社科": (
        "social sciences", "social science", "sociology", "political science",
        "politics", "international relations", "anthropology", "public administration",
        "demography", "gender", "cultural studies", "communication", "mass media",
        "religion", "philosophy", "history", "geography. anthropology. recreation",
    ),
    "经济管理": (
        "economics", "economic", "business", "management", "finance", "accounting",
        "marketing", "commerce", "trade", "entrepreneurship", "administration",
        "industrial management", "public finance",
    ),
    "教育": (
        "education", "educational", "teaching", "pedagogy", "curriculum",
        "higher education", "e-learning", "distance education", "special education",
    ),
    "法学": (
        "law", "legal", "jurisprudence", "criminology", "criminal", "constitution",
        "human rights", "legislation", "international law", "commercial law",
    ),
    "心理学": (
        "psychology", "psychological", "cognitive", "behavioral", "behavior",
        "psychotherapy", "developmental psychology", "social psychology",
    ),
    "人文艺术": (
        "philosophy", "religion", "history", "literature", "language", "linguistics",
        "philology", "arts", "fine arts", "music", "theatre", "drama", "architecture",
        "film", "poetry", "classics", "visual arts", "books on music",
    ),
    "信息管理": (
        "library science", "information resources", "bibliography", "information science",
        "archival", "archives", "museum", "documentation", "book science",
    ),
}

_FIELD_TERM_LISTS: dict[str, tuple[str, ...]] = {
    field: tuple(term.lower() for term in terms)
    for field, terms in _FIELD_TERMS.items()
}

# Topic concepts used for local research_topic matching and Chinese/English
# query expansion.  Aliases include common Chinese phrasings.
_CONCEPTS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("mof", "多孔材料", (
        "mof", "mofs", "metal-organic framework", "metal organic framework",
        "metal-organic frameworks", "metal organic frameworks", "porous",
        "porous material", "porous materials", "porous framework", "porous frameworks",
        "microporous", "mesoporous", "多孔材料", "多孔骨架", "金属有机框架", "金属有机骨架",
    )),
    ("adsorption", "吸附", (
        "adsorption", "adsorb", "adsorbent", "adsorbents", "desorption",
        "吸附", "脱附",
    )),
    ("separation", "分离", (
        "separation", "separations", "separate", "purification", "分离", "提纯",
    )),
    ("catalysis", "催化", (
        "catalysis", "catalyst", "catalysts", "catalytic", "photocatalysis",
        "electrocatalysis", "催化", "光催化", "电催化",
    )),
    ("ml", "机器学习", (
        "machine learning", "deep learning", "neural network", "neural networks",
        "artificial intelligence", "机器学习", "深度学习", "神经网络", "人工智能",
    )),
    ("energy", "能源", (
        "energy", "battery", "batteries", "supercapacitor", "supercapacitors",
        "fuel cell", "fuel cells", "能源", "电池", "储能", "超级电容器",
    )),
    ("environment", "环境", (
        "environment", "environmental", "pollution", "pollutant", "pollutants",
        "water treatment", "wastewater", "环境", "污染", "水处理", "废水",
    )),
    ("biomed", "生物医学", (
        "biomedical", "biomedicine", "drug delivery", "cancer", "oncology",
        "biomaterial", "biomaterials", "生物医学", "药物递送", "癌症", "生物材料",
    )),
    ("chemistry", "化学", (
        "chemistry", "chemical", "synthesis", "electrochemistry", "化学", "合成", "电化学",
    )),
    ("materials", "材料", (
        "materials science", "material", "materials", "nanomaterials", "nanotechnology",
        "polymer", "polymers", "composite", "composites", "材料", "纳米材料", "高分子", "复合材料",
    )),
    ("physics", "物理", (
        "physics", "quantum", "condensed matter", "optics", "物理", "量子", "光学",
    )),
    ("computer", "计算机", (
        "computer science", "computing", "computer", "software", "algorithm", "algorithms",
        "data science", "information technology", "计算机", "软件", "算法", "数据科学",
    )),
    ("agriculture", "农学", (
        "agriculture", "agricultural", "agronomy", "crop", "crops", "soil", "horticulture",
        "veterinary", "农业", "农学", "作物", "土壤", "园艺", "兽医",
    )),
    ("social", "社科", (
        "social science", "social sciences", "sociology", "political science", "politics",
        "anthropology", "社会科学", "社科", "社会学", "政治学", "人类学",
    )),
    ("economics", "经济管理", (
        "economics", "economic", "business", "management", "finance", "accounting",
        "marketing", "经济", "管理", "商业", "金融", "会计", "营销",
    )),
    ("education", "教育", (
        "education", "educational", "teaching", "pedagogy", "curriculum", "教育", "教学", "课程",
    )),
    ("law", "法学", (
        "law", "legal", "jurisprudence", "criminology", "法学", "法律", "司法",
    )),
    ("psychology", "心理学", (
        "psychology", "psychological", "cognitive", "behavioral", "心理", "心理学", "认知",
    )),
    ("humanities", "人文艺术", (
        "philosophy", "religion", "history", "literature", "linguistics", "language",
        "arts", "fine arts", "music", "人文", "哲学", "宗教", "历史", "文学", "语言学", "艺术", "音乐",
    )),
    ("math", "数学", (
        "mathematics", "statistics", "probability", "numerical analysis", "数学", "统计", "概率",
    )),
    ("biology", "生物", (
        "biology", "biological", "biochemistry", "genetics", "ecology", "microbiology",
        "botany", "zoology", "biotechnology", "生物", "生物化学", "遗传", "生态", "微生物",
    )),
    ("medicine", "医学", (
        "medicine", "medical", "clinical", "public health", "nursing", "dentistry",
        "surgery", "psychiatry", "epidemiology", "医学", "临床", "公共卫生", "护理", "口腔", "外科", "精神",
    )),
    ("pharmacy", "药学", (
        "pharmacology", "pharmacy", "pharmaceutical", "drug", "drugs",
        "药理学", "药学", "药物",
    )),
)

_CONCEPT_TERMS: dict[str, tuple[str, ...]] = {
    key: terms for key, _label, terms in _CONCEPTS
}
_CONCEPT_LABEL: dict[str, str] = {key: label for key, label, _terms in _CONCEPTS}
_ASCII_TERM_RE = re.compile(r"^[a-z0-9 .\-]+$")

# Explicit, transparent strong-chemistry signals used by the "化学高匹配"
# shortcut.  Deliberately excludes broad words such as "molecular", "material"
# or bare "chemical" so molecular biology / chemical engineering journals are
# not swept in unless they carry a clear chemistry subject or title signal.
_CHEMISTRY_SUBJECT_TERMS: tuple[str, ...] = (
    "chemistry", "chemical science", "chemical sciences", "chemie", "chimie",
    "electrochemistry", "photochemistry", "electrochem", "photochem",
    "catalysis", "catalyst", "catalysts", "catalytic",
)
_CHEMISTRY_TITLE_TERMS: tuple[str, ...] = (
    "chemistry", "chemical science", "chemical sciences", "chemical society",
    "chemie", "chimie", "electrochemistry", "photochemistry", "catalysis",
    "catalysts", "chem.",
    "chemcatchem", "chemphyschem", "chembiochem", "chemsuschem", "chemmedchem",
    "chemnanomat", "chemelectrochem", "chemistryselect", "chemistryopen",
)


def _chemistry_term_hits(text: str, terms: tuple[str, ...]) -> list[str]:
    hits: list[str] = []
    for term in terms:
        term_norm = _norm(term)
        if _term_in_text(term_norm, text) and term not in hits:
            hits.append(term)
    if "化学" in text and "化学工程" not in text and "化学工业" not in text:
        hits.append("化学")
    return hits


def _chemistry_match(item: dict[str, Any]) -> tuple[str, int]:
    subject_text = _norm(
        (item.get("_subjects") or "") + " " + (item.get("_keywords") or "")
    )
    title_text = _norm(item.get("name") or "")
    subject_hits = _chemistry_term_hits(subject_text, _CHEMISTRY_SUBJECT_TERMS)
    title_hits = _chemistry_term_hits(title_text, _CHEMISTRY_TITLE_TERMS)
    if not subject_hits and not title_hits:
        return "", 0
    parts: list[str] = []
    if subject_hits:
        parts.append("学科/关键词：" + "、".join(subject_hits[:4]))
    if title_hits:
        parts.append("刊名：" + "、".join(title_hits[:3]))
    score = len(subject_hits) + len(title_hits) * 2
    return "化学高匹配（" + "；".join(parts) + "）", score


@lru_cache(maxsize=2048)
def _term_pattern(term: str) -> Optional[re.Pattern[str]]:
    if _ASCII_TERM_RE.match(term):
        return re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])")
    return None


class CatalogError(ValueError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return " ".join(text.split())


_CONCEPT_TERMS_NORM: dict[str, tuple[str, ...]] = {
    key: tuple(_norm(term) for term in terms) for key, terms in _CONCEPT_TERMS.items()
}


def _normalize_issn(value: Any) -> str:
    raw = str(value or "").strip().upper()
    if not re.fullmatch(r"[0-9]{4}-?[0-9]{3}[0-9X]", raw):
        return ""
    digits = raw.replace("-", "")
    if len(digits) == 8:
        return digits[:4] + "-" + digits[4:]
    return ""


def _term_in_text(term: str, text: str) -> bool:
    if not term or term not in text:
        return False
    pattern = _term_pattern(term)
    if pattern is not None:
        return bool(pattern.search(text))
    return term in text


def _classify(subjects: str, keywords: str) -> tuple[str, ...]:
    text = _norm((subjects or "") + " " + (keywords or ""))
    scored: list[tuple[int, int, str]] = []
    for idx, field in enumerate(FIELDS):
        if field == "综合":
            continue
        hits = 0
        for term in _FIELD_TERM_LISTS[field]:
            if term in text:
                hits += text.count(term)
        if hits:
            scored.append((hits, -idx, field))
    if not scored:
        return ("综合",)
    scored.sort(reverse=True)
    # Keep all matched disciplines for field filters/packages, primary first.
    matched = [field for _hits, _neg_idx, field in scored]
    return tuple(matched)


def _field_synonyms_text(fields: tuple[str, ...]) -> str:
    parts = []
    for field in fields:
        parts.append(field)
        parts.extend(_FIELD_SYNONYMS.get(field, ()))
    return " ".join(parts)


def _rebuild_item(item: dict[str, Any]) -> None:
    fields = _classify(item.get("_subjects", ""), item["name"] + " " + item.get("_keywords", ""))
    if item["id"] in {"0028-0836", "0036-8075", "0027-8424", "2041-1723", "2045-2322", "1932-6203"}:
        fields = ("综合",)
    item["_fields"] = fields
    item["field"] = fields[0]
    item["_name_variants"] = _name_variants(item.get("name"))
    issn_text = " ".join(
        [*item.get("issns", ()), *(i.replace("-", "") for i in item.get("issns", ()))]
    )
    item["_evidence"] = _norm(" ".join((item["name"], item.get("_subjects", ""), item.get("_keywords", ""))))
    hay = " ".join((
        item.get("name", ""), issn_text, item.get("publisher", ""),
        item.get("_subjects", ""), item.get("_keywords", ""),
        _field_synonyms_text(fields),
    ))
    item["_hay"] = _norm(hay)


def _parse_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _parse_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def _merge_issn_maps(item: dict[str, Any], by_issn: dict[str, dict[str, Any]]) -> None:
    for issn in item.get("issns", ()):
        if issn:
            by_issn[issn] = item


@lru_cache(maxsize=4)
def _load_doaj_cached(path_str: str, mtime_ns: int) -> tuple[dict[str, Any], ...]:
    try:
        with gzip.open(path_str, "rt", encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError, UnicodeError):
        return ()
    if not isinstance(raw, list):
        return ()
    items: list[dict[str, Any]] = []
    by_issn: dict[str, dict[str, Any]] = {}
    for row in raw:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        name = str(row[0] or "").strip()
        issns_raw = row[1] if isinstance(row[1], (list, tuple)) else []
        issns: list[str] = []
        for value in issns_raw:
            issn = _normalize_issn(value)
            if issn and issn not in issns:
                issns.append(issn)
        if not name or not issns:
            continue
        publisher = str(row[2] or "").strip()
        subjects = str(row[3] or "").strip()
        keywords = str(row[4] or "").strip()
        existing = next((by_issn[i] for i in issns if i in by_issn), None)
        if existing is not None:
            for issn in issns:
                if issn not in existing["issns"]:
                    existing["issns"].append(issn)
            existing["_subjects"] = (existing["_subjects"] + " | " + subjects).strip(" |")
            existing["_keywords"] = (existing["_keywords"] + " | " + keywords).strip(" |")
            if not existing["publisher"] and publisher:
                existing["publisher"] = publisher
            _merge_issn_maps(existing, by_issn)
            continue
        item = {
            "id": issns[0], "name": name, "issns": issns, "publisher": publisher,
            "_subjects": subjects, "_keywords": keywords,
            "cas_zone": None, "jcr": "", "scu_grade": "", "impact_factor": None,
            "origin": row[5] if len(row) > 5 and row[5] in ("openalex", "doaj") else "doaj",
        }
        items.append(item)
        _merge_issn_maps(item, by_issn)
    return tuple(items)


@lru_cache(maxsize=2)
def _load_catalog_cached(
    doaj_path: str, doaj_mtime: int,
    cas_path: str, cas_mtime: int,
    scu_path: str, scu_mtime: int,
) -> tuple[dict[str, Any], ...]:
    base_items = _load_doaj_cached(doaj_path, doaj_mtime)
    items: list[dict[str, Any]] = []
    by_issn: dict[str, dict[str, Any]] = {}
    for base in base_items:
        item = dict(base)
        item["issns"] = list(base["issns"])
        items.append(item)
        _merge_issn_maps(item, by_issn)
    for item in items:
        _rebuild_item(item)

    # Optional CAS 2025 metrics / missing titles from the database directory.
    if cas_path and cas_mtime:
        try:
            with open(cas_path, "r", encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
        except (OSError, UnicodeError, csv.Error):
            rows = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "").strip()
            issns: list[str] = []
            raw_issns = row.get("issn") or row.get("ISSN") or ""
            for part in re.split(r"[;,/|]", str(raw_issns)):
                issn = _normalize_issn(part)
                if issn and issn not in issns:
                    issns.append(issn)
            if not name or not issns:
                continue
            cas_zone = _parse_int(row.get("cas"))
            jcr = str(row.get("quartile") or row.get("jcr") or "").strip().upper()
            impact_factor = _parse_float(row.get("if") or row.get("impact_factor"))
            existing = next((by_issn[i] for i in issns if i in by_issn), None)
            if existing is None:
                item = {
                    "id": issns[0], "name": name, "issns": list(issns),
                    "publisher": str(row.get("publisher") or "").strip(),
                    "_subjects": "", "_keywords": "",
                    "cas_zone": cas_zone, "jcr": jcr, "scu_grade": "",
                    "impact_factor": impact_factor, "origin": "cas2025",
                }
                items.append(item)
                _merge_issn_maps(item, by_issn)
                _rebuild_item(item)
                continue
            for issn in issns:
                if issn not in existing["issns"]:
                    existing["issns"].append(issn)
            _merge_issn_maps(existing, by_issn)
            if existing.get("cas_zone") is None and cas_zone is not None:
                existing["cas_zone"] = cas_zone
            if not existing.get("jcr") and jcr:
                existing["jcr"] = jcr
            if existing.get("impact_factor") is None and impact_factor is not None:
                existing["impact_factor"] = impact_factor
            _rebuild_item(existing)

    # Optional Sichuan University grade file, matched by name/alias/ISSN.
    if scu_path and scu_mtime:
        try:
            scu = explore_ranks.scu_ranks(scu_path)
        except Exception:  # noqa: BLE001 - optional local metadata must not break catalog
            scu = {}
        if scu:
            for item in items:
                keys = [explore_ranks.name_key(item["name"])]
                keys.extend(explore_ranks.name_key(i) for i in item["issns"])
                keys.extend(item["issns"])
                candidates = [scu[k] for k in keys if k in scu]
                if candidates and all(c is not None for c in candidates) and all(
                    c == candidates[0] for c in candidates
                ):
                    item["scu_grade"] = str(candidates[0].get("scu_grade") or "")
    return tuple(items)


def clear_cache() -> None:
    _load_doaj_cached.cache_clear()
    _load_catalog_cached.cache_clear()


def load_catalog(db_path: Optional[str | Path] = None) -> tuple[dict[str, Any], ...]:
    path = Path(CATALOG_PATH)
    try:
        doaj_mtime = path.stat().st_mtime_ns
    except OSError:
        return ()
    cas_path = ""
    cas_mtime = 0
    scu_path = ""
    scu_mtime = 0
    if db_path:
        base = Path(db_path)
        cas = base.with_name("cas2025.csv")
        if cas.is_file():
            cas_path = str(cas)
            cas_mtime = cas.stat().st_mtime_ns
        scu = base.with_name("scu-ranks.json")
        if scu.is_file():
            scu_path = str(scu)
            scu_mtime = scu.stat().st_mtime_ns
    return _load_catalog_cached(
        str(path), doaj_mtime, cas_path, cas_mtime, scu_path, scu_mtime
    )


def _name_variants(name: Any) -> set[str]:
    text = str(name or "").strip()
    if not text:
        return set()
    variants = {_norm(text), explore_ranks.name_key(text)}
    return {v for v in variants if v}


def _existing_index(journals: list[dict[str, Any]]) -> tuple[dict[str, bool], dict[str, bool]]:
    names: dict[str, bool] = {}
    issns: dict[str, bool] = {}

    def put(table: dict[str, bool], key: str, enabled: bool) -> None:
        table[key] = table.get(key, False) or enabled

    for journal in journals or []:
        if not isinstance(journal, dict):
            continue
        enabled = bool(journal.get("enabled"))
        for key in _name_variants(journal.get("name")):
            put(names, key, enabled)
        text = " ".join(
            str(journal.get(k) or "") for k in ("name", "rss", "query")
        )
        for match in re.finditer(r"(?<!\d)(\d{4}-?\d{3}[\dXx])(?!\d)", text):
            issn = _normalize_issn(match.group(1))
            if issn:
                put(issns, issn, enabled)
    return names, issns


def _item_subscription(
    item: dict[str, Any], names: dict[str, bool], issns: dict[str, bool]
) -> tuple[bool, bool]:
    if not names and not issns:
        return False, False
    states: list[bool] = []
    for key in item.get("_name_variants", ()):
        if key in names:
            states.append(names[key])
    for issn in item.get("issns", ()):
        if issn in issns:
            states.append(issns[issn])
    if not states:
        return False, False
    return True, any(states)


@lru_cache(maxsize=512)
def _query_concepts(text: str) -> tuple[str, ...]:
    normalized = _norm(text)
    found = []
    for key, _label, terms in _CONCEPTS:
        if any(_term_in_text(_norm(term), normalized) for term in terms):
            found.append(key)
    return tuple(found)


@lru_cache(maxsize=512)
def _expand_terms(text: str) -> tuple[str, ...]:
    terms: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        value = _norm(value)
        if value and value not in seen:
            seen.add(value)
            terms.append(value)

    add(text)
    for field, synonyms in _FIELD_SYNONYMS.items():
        if any(_term_in_text(_norm(s), _norm(text)) for s in synonyms):
            add(field)
            for s in synonyms:
                add(s)
    for key in _query_concepts(text):
        for term in _CONCEPT_TERMS_NORM[key]:
            add(term)
    return tuple(terms)


def _matches_search(item: dict[str, Any], q: str) -> bool:
    q_norm = _norm(q)
    if not q_norm:
        return True
    hay = item.get("_hay", "")
    if _term_in_text(q_norm, hay) or (len(q_norm) > 3 and q_norm in _norm(item["name"])):
        return True
    issn_digits = re.sub(r"[^0-9x]", "", q_norm)
    if len(issn_digits) == 8 and any(
        i.replace("-", "").lower() == issn_digits for i in item.get("issns", ())
    ):
        return True
    tokens = [t for t in re.split(r"\s+", q_norm) if t]
    if len(tokens) > 1 and all(t in hay for t in tokens):
        return True
    if len(tokens) > 1 or q_norm in ("nature", "science", "cell"):
        return False
    for term in _expand_terms(q):
        if _term_in_text(term, hay):
            return True
    return False


@lru_cache(maxsize=512)
def _resolve_field(value: str) -> Optional[str]:
    key = _norm(value)
    if not key:
        return None
    for field in FIELDS:
        if _norm(field) == key:
            return field
        if any(_norm(s) == key for s in _FIELD_SYNONYMS.get(field, ())):
            return field
    return None


def _recommend_reason(item: dict[str, Any], topics: list[str]) -> tuple[str, int]:
    if not topics:
        return "", 0
    hay = item["_evidence"]
    best_reason = ""
    best_score = 0
    for topic in topics:
        concepts = _query_concepts(topic)
        if not concepts:
            # Plain English topic: still match its normalized words directly.
            topic_norm = _norm(topic)
            if topic_norm and _term_in_text(topic_norm, hay):
                return f"匹配研究方向「{topic}」：{topic}", 1
            continue
        matched_labels: list[str] = []
        for key in concepts:
            matched_term = ""
            for term, term_norm in zip(
                _CONCEPT_TERMS.get(key, ()), _CONCEPT_TERMS_NORM.get(key, ())
            ):
                if _term_in_text(term_norm, hay):
                    matched_term = term
                    break
            if matched_term:
                label = _CONCEPT_LABEL.get(key, key)
                matched_labels.append(f"{label}({matched_term})")
        if not matched_labels:
            continue
        score = len(matched_labels)
        title = _norm(item["name"])
        if any(_term_in_text(term, title) for key in concepts for term in _CONCEPT_TERMS_NORM[key]):
            score += 1
        if score > best_score:
            best_score = score
            best_reason = (
                f"匹配研究方向「{topic}」："
                + "、".join(matched_labels[:6])
            )
    return best_reason, best_score


def _first(query: Any, key: str) -> str:
    if not isinstance(query, dict):
        return ""
    value = query.get(key)
    if isinstance(value, (list, tuple)):
        return str(value[0]) if value else ""
    return str(value) if value is not None else ""


def _parse_positive_int(raw: str, name: str, default: int, max_value: Optional[int] = None) -> int:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        raise CatalogError(f"{name} 必须是正整数") from None
    if value < 1 or (max_value is not None and value > max_value):
        if max_value is not None:
            raise CatalogError(f"{name} 必须在 1-{max_value} 之间")
        raise CatalogError(f"{name} 必须是正整数")
    return value


def _parse_bool_flag(raw: str) -> bool:
    return _norm(raw) in {"1", "true", "yes", "on"}


def query_catalog(ctx: Any, query: dict[str, Any]) -> dict[str, Any]:
    q = _first(query, "q").strip()
    field_raw = _first(query, "field").strip()
    publisher = _first(query, "publisher").strip()
    cas_raw = _first(query, "cas").strip()
    jcr_raw = _first(query, "jcr").strip()
    scu_raw = _first(query, "scu").strip()
    min_if_raw = _first(query, "min_if").strip()
    page = _parse_positive_int(_first(query, "page"), "page", 1)
    size = _parse_positive_int(_first(query, "size"), "size", 20, 100)
    recommended = _parse_bool_flag(_first(query, "recommended"))
    unsubscribed = _parse_bool_flag(_first(query, "unsubscribed"))
    preview = _parse_bool_flag(_first(query, "preview"))
    smart_raw = _first(query, "smart").strip().lower()
    if smart_raw and smart_raw != "chemistry":
        raise CatalogError("smart 参数无效")
    smart_chemistry = smart_raw == "chemistry"

    cas_filter: Optional[set[int]] = None
    if cas_raw:
        cas_filter = set()
        for part in cas_raw.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                zone = int(part)
            except ValueError:
                raise CatalogError("cas 参数格式无效") from None
            if zone < 1 or zone > 4:
                raise CatalogError("cas 参数格式无效")
            cas_filter.add(zone)

    jcr_filter: Optional[set[str]] = None
    if jcr_raw:
        jcr_filter = set()
        for part in jcr_raw.split(","):
            value = part.strip().upper()
            if not value:
                continue
            if not re.fullmatch(r"Q[1-4]", value):
                raise CatalogError("jcr 参数格式无效")
            jcr_filter.add(value)

    scu_filter: Optional[set[str]] = None
    if scu_raw == "none":
        scu_filter = {""}
    elif scu_raw:
        scu_filter = set()
        for part in scu_raw.split(","):
            value = part.strip().upper()
            if not value:
                continue
            if value not in {"A", "A-", "B", "C", "D", "E"}:
                raise CatalogError("scu 参数格式无效")
            scu_filter.add(value)

    min_if: Optional[float] = None
    if min_if_raw:
        try:
            min_if = float(min_if_raw)
        except ValueError:
            raise CatalogError("min_if 必须是数字") from None
        if not math.isfinite(min_if) or min_if < 0:
            raise CatalogError("min_if 必须是非负数字")

    catalog = load_catalog(getattr(ctx, "db_path", None))
    existing_names, existing_issns = _existing_index(ctx.db.list_journals())
    config = getattr(ctx, "config", {}) or {}
    raw_topics = config.get("research_topics") or []
    topics = [str(t).strip() for t in raw_topics if isinstance(t, str) and str(t).strip()]
    resolved_field = _resolve_field(field_raw) if field_raw else None
    publisher_norm = _norm(publisher)

    matched: list[tuple[int, dict[str, Any], str, int, bool, bool, str, int]] = []
    for idx, item in enumerate(catalog):
        subscribed, enabled = _item_subscription(item, existing_names, existing_issns)
        if q and not _matches_search(item, q):
            continue
        if field_raw:
            if resolved_field is None or resolved_field not in item.get("_fields", ()):
                continue
        if publisher_norm and publisher_norm not in _norm(item.get("publisher", "")):
            continue
        if cas_filter is not None and item.get("cas_zone") not in cas_filter:
            continue
        if jcr_filter is not None and str(item.get("jcr") or "").upper() not in jcr_filter:
            continue
        if scu_filter is not None and str(item.get("scu_grade") or "").upper() not in scu_filter:
            continue
        if min_if is not None and (
            item.get("impact_factor") is None or item["impact_factor"] < min_if
        ):
            continue
        if smart_chemistry:
            chem_reason, chem_score = _chemistry_match(item)
            if not chem_reason:
                continue
        else:
            chem_reason, chem_score = "", 0
        if unsubscribed and subscribed:
            continue
        reason, score = _recommend_reason(item, topics) if recommended else ("", 0)
        if recommended and not reason:
            continue
        matched.append((idx, item, reason, score, subscribed, enabled, chem_reason, chem_score))

    if smart_chemistry:
        def _sort_if(item: dict[str, Any]) -> float:
            value = item.get("impact_factor")
            if isinstance(value, (int, float)) and math.isfinite(float(value)):
                return float(value)
            return 0.0

        matched.sort(key=lambda row: (
            -row[7],
            -_sort_if(row[1]),
            row[1].get("name", "").casefold(),
            row[1].get("id", ""),
        ))
    elif recommended or q:
        matched.sort(key=lambda row: (
            -row[3] if recommended else 0,
            0 if q and (_norm(q) == _norm(row[1]["name"]) or _normalize_issn(q) in row[1]["issns"]) else
            1 if q and _norm(row[1]["name"]).startswith(_norm(q)) else
            2 if q and _norm(q) in _norm(row[1]["name"]) else 3,
            row[1].get("name", "").casefold(),
            row[1].get("id", ""),
        ))

    total = len(matched)
    if preview:
        # Preview returns the complete filtered result set in one response so
        # the client can count and batch-subscribe across pages without
        # silently truncating at the pagination boundary.
        page_rows = matched
        page = 1
        size = max(1, total)
    else:
        start = (page - 1) * size
        page_rows = matched[start:start + size]
    items = []
    for _idx, item, reason, _score, subscribed, enabled, chem_reason, _chem_score in page_rows:
        if not recommended:
            reason, _ = _recommend_reason(item, topics)
        items.append({
            "id": item["id"],
            "name": item["name"],
            "issns": list(item["issns"]),
            "publisher": item.get("publisher", ""),
            "field": item.get("field", ""),
            "cas_zone": item.get("cas_zone"),
            "jcr": item.get("jcr") or "",
            "scu_grade": item.get("scu_grade") or "",
            "impact_factor": item.get("impact_factor"),
            "reason": reason,
            "match_reason": chem_reason,
            "subscribed": bool(subscribed),
            "enabled": bool(enabled),
            "origin": item.get("origin", "doaj"),
        })
    result: dict[str, Any] = {
        "total": total,
        "catalog_count": len(catalog),
        "page": page,
        "size": size,
        "fields": list(FIELDS),
        "items": items,
        "preview": bool(preview),
        "readonly": bool((config.get("web") or {}).get("readonly", False)),
    }
    if preview:
        result["eligible"] = sum(
            1 for row in page_rows if not row[4] and row[1].get("id")
        )
        result["skipped"] = sum(1 for row in page_rows if row[4])
        result["skipped_disabled"] = sum(
            1 for row in page_rows if row[4] and not row[5]
        )
    return result


def _canonical(source_type: str, query: str) -> str:
    url = presets.canonical_url({"source_type": source_type, "query": query})
    if not url or not str(url).lower().startswith(("http://", "https://")):
        raise CatalogError("无法生成合法的来源地址")
    return str(url)


def _catalog_lookup(catalog: tuple[dict[str, Any], ...]) -> dict[str, dict[str, Any]]:
    lookup: dict[str, dict[str, Any]] = {}
    for item in catalog:
        for issn in item.get("issns", ()):
            lookup[issn] = item
        lookup[item["id"]] = item
    return lookup


def subscribe(ctx: Any, data: Any) -> tuple[dict[str, Any], int]:
    if not isinstance(data, dict):
        raise CatalogError("请求体必须是对象")
    channel_raw = data.get("channel")
    if not isinstance(channel_raw, str) or not channel_raw.strip():
        raise CatalogError("channel 必填")
    channel = channel_raw.strip().lower()
    ids_channels = {"crossref", "openalex"}
    europepmc_channels = {"europepmc", "pubmed", "biorxiv", "medrxiv"}
    keyword_channels = europepmc_channels | {"arxiv", "chemrxiv", "openalex_keyword"}
    if channel not in ids_channels | keyword_channels:
        raise CatalogError("不支持的 channel")

    journals = ctx.db.list_journals()
    existing_names, existing_issns = _existing_index(journals)
    existing_urls = {str(j.get("rss") or "").strip() for j in journals if isinstance(j, dict)}
    existing_queries = {
        (str(j.get("source_type") or "").strip().lower(), str(j.get("query") or "").strip())
        for j in journals if isinstance(j, dict)
    }
    existing_journal_names = {_norm(j.get("name")) for j in journals if isinstance(j, dict)}

    if channel in ids_channels:
        raw_ids = data.get("ids")
        if not isinstance(raw_ids, list) or not (1 <= len(raw_ids) <= 50):
            raise CatalogError("ids 必须是 1-50 个 ISSN 的数组")
        normalized_ids: list[str] = []
        for raw in raw_ids:
            if not isinstance(raw, str) or not raw.strip():
                raise CatalogError("ids 中包含无效 ISSN")
            issn = _normalize_issn(raw)
            if not issn:
                raise CatalogError("ids 中包含无效 ISSN")
            normalized_ids.append(issn)
        catalog = load_catalog(getattr(ctx, "db_path", None))
        lookup = _catalog_lookup(catalog)
        resolved: list[dict[str, Any]] = []
        for issn in normalized_ids:
            item = lookup.get(issn)
            if item is None:
                raise CatalogError(f"目录中不存在 ISSN：{issn}")
            resolved.append(item)

        planned: list[dict[str, Any]] = []
        skipped = 0
        seen_keys: set[str] = set()
        for item in resolved:
            subscribed, _enabled = _item_subscription(item, existing_names, existing_issns)
            if subscribed or item["id"] in seen_keys:
                skipped += 1
                continue
            if channel == "crossref":
                query = item["id"]
                source_type = "crossref"
            else:
                query = f"filter:locations.source.issn:{item['id']}"
                source_type = "openalex"
            url = _canonical(source_type, query)
            if url in existing_urls or (source_type, query) in existing_queries:
                skipped += 1
                continue
            if _norm(item["name"]) in existing_journal_names:
                skipped += 1
                continue
            seen_keys.add(item["id"])
            planned.append({
                "name": item["name"],
                "rss": url,
                "publisher": item.get("publisher") or "DEFAULT",
                "source_type": source_type,
                "query": query,
            })

        # Every entry has been validated before the first write.
        added = 0
        for plan in planned:
            jid = ctx.db.add_journal(
                name=plan["name"], rss=plan["rss"], publisher=plan["publisher"],
                max_articles=100, enabled=True, source="journal_catalog",
                source_type=plan["source_type"], query=plan["query"],
            )
            if jid is None:
                skipped += 1
            else:
                added += 1
        return {"ok": True, "added": added, "skipped": skipped}, 200

    keyword_raw = data.get("keyword")
    if not isinstance(keyword_raw, str) or not keyword_raw.strip():
        raise CatalogError("keyword 必填且必须是非空字符串")
    keyword = keyword_raw.strip()
    if len(keyword) > 500:
        raise CatalogError("keyword 过长")
    if channel in ("chemrxiv", "openalex_keyword"):
        if any(c in keyword for c in ',:|!\r\n'):
            raise CatalogError("请输入单个关键词或短语，不含筛选运算符")
        source_type = "openalex"
        query = f"filter:locations.source.id:S4393918830,title_and_abstract.search:{keyword}" if channel == "chemrxiv" else keyword
        publisher = "ChemRxiv" if channel == "chemrxiv" else "OpenAlex"
        name = f"{publisher} 检索：{keyword}"
    elif channel in europepmc_channels:
        source_type = "europepmc"
        query = f"{channel}:{keyword}"
        name = f"Europe PMC {channel} 检索：{keyword}"
        publisher = "Europe PMC"
    else:
        source_type = "arxiv"
        safe_keyword = keyword.replace("\\", " ").replace('"', " ")
        query = f'all:"{safe_keyword}"'
        name = f"arXiv 检索：{keyword}"
        publisher = "arXiv"
    url = _canonical(source_type, query)
    if (
        url in existing_urls
        or (source_type, query) in existing_queries
        or _norm(name) in existing_journal_names
    ):
        return {"ok": True, "added": 0, "skipped": 1}, 200
    jid = ctx.db.add_journal(
        name=name, rss=url, publisher=publisher, max_articles=100, enabled=True,
        source="journal_catalog", source_type=source_type, query=query,
    )
    if jid is None:
        return {"ok": True, "added": 0, "skipped": 1}, 200
    return {"ok": True, "added": 1, "skipped": 0}, 200
