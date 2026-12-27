"""Author discovery core for PaperNexus.

Public API (called by ``core.explorer``):
- ``parse_intent(query)`` -> inner intent dict (local only, no network/model)
- ``discover(data, config)`` -> {"authors": [...], "warnings": [...]}

The discovery pipeline is deliberately evidence-bound: an affiliation or email
from one authorship is never assigned to another author on the same paper, and
weak clues (same name, same school, a coauthor, a research topic) never become
"high" confidence without independent evidence (ORCID / author ID / DOI).
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from datetime import date
from urllib.parse import urlsplit

from core import author_intent, author_metadata
from core.author_intent import (
    department_aliases as _intent_department_aliases,
    institution_aliases as _intent_institution_aliases,
    normalize_orcid,
    parse_intent,
)
from integrations import openalex

try:  # pypinyin is a runtime dependency, but keep the module importable without it.
    from pypinyin import Style as _PinyinStyle, lazy_pinyin as _lazy_pinyin
    _PINYIN_AVAILABLE = True
except Exception:  # pragma: no cover - exercised via monkeypatch in tests
    _PinyinStyle = None
    _lazy_pinyin = None
    _PINYIN_AVAILABLE = False

__all__ = ["parse_intent", "discover", "name_variants"]

# ---------------------------------------------------------------------------
# Bounded network limits
# ---------------------------------------------------------------------------

MAX_AUTHOR_PAGES = 5                 # up to 500 author candidates per search path
MAX_GLOBAL_PAGES_WITH_INSTITUTION = 1
MAX_REVERSE_WORK_PAGES = 2
MAX_DOI_LOOKUPS = 4
ENRICH_LIMIT = 30
ENRICH_BATCH_SIZE = 10
ENRICH_PER_PAGE = 50
MAX_PROFILE_FETCHES = 6
DEFAULT_RESULT_LIMIT = 50
MAX_RESULT_LIMIT = 100

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s<>\"'，。；;、)\]}]+", re.I)
_ORCID_RE = re.compile(
    r"(?:https?://(?:www\.)?orcid\.org/|orcid\s*[:：]?\s*)?"
    r"(\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{3}[\dXx])",
    re.I,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_AUTHOR_ID_RE = re.compile(r"(?:https?://(?:www\.)?openalex\.org/)?(?<![A-Za-z0-9])(A\d{3,})(?![A-Za-z0-9])")


# ---------------------------------------------------------------------------
# Pinyin name variants and tolerant name matching
# ---------------------------------------------------------------------------

_COMPOUND_SURNAMES = {
    "欧阳": "Ouyang", "司马": "Sima", "上官": "Shangguan", "诸葛": "Zhuge",
    "东方": "Dongfang", "皇甫": "Huangfu", "尉迟": "Yuchi", "公孙": "Gongsun",
    "慕容": "Murong", "令狐": "Linghu", "宇文": "Yuwen", "长孙": "Zhangsun",
    "司徒": "Situ", "司空": "Sikong", "夏侯": "Xiahou", "轩辕": "Xuanyuan",
    "钟离": "Zhongli", "闾丘": "Lvqiu", "端木": "Duanmu", "百里": "Baili",
    "呼延": "Huyan", "东郭": "Dongguo", "南门": "Nanmen", "西门": "Ximen",
    "南宫": "Nangong", "独孤": "Dugu", "万俟": "Moqi", "闻人": "Wenren",
    "赫连": "Helian", "澹台": "Tantai", "公羊": "Gongyang", "公冶": "Gongye",
    "宗政": "Zongzheng", "濮阳": "Puyang", "淳于": "Chunyu", "单于": "Chanyu",
    "太叔": "Taishu", "申屠": "Shentu", "公仪": "Gongyi", "拓跋": "Tuoba",
    "夹谷": "Jiagu", "段干": "Duangan", "东野": "Dongye", "羊舌": "Yangshe",
    "微生": "Weisheng", "梁丘": "Liangqiu", "左丘": "Zuoqiu", "东门": "Dongmen",
    "第五": "Diwu", "綦毋": "Qiwu", "毌丘": "Guanqiu", "鲜于": "Xianyu",
    "句龙": "Goulong", "拓跋": "Tuoba",
}

_POLYPHONIC_SURNAMES = {
    "单": "Shan", "解": "Xie", "仇": "Qiu", "区": "Ou", "查": "Zha",
    "朴": "Piao", "尉": "Yu", "盖": "Ge", "乐": "Yue", "曾": "Zeng",
    "覃": "Qin", "翟": "Zhai", "任": "Ren", "折": "She", "缪": "Miao",
    "秘": "Bi", "员": "Yun", "能": "Nai", "阚": "Kan", "都": "Du",
    "种": "Chong", "繁": "Po", "过": "Guo", "纪": "Ji", "沈": "Shen",
    "华": "Hua", "燕": "Yan", "召": "Shao", "佴": "Nai", "訾": "Zi",
    "乜": "Nie", "句": "Gou", "眭": "Sui", "隋": "Sui", "卞": "Bian",
    "冼": "Xian", "邝": "Kuang", "恽": "Yun", "竺": "Zhu", "长": "Chang",
    "重": "Chong", "相": "Xiang", "藏": "Zang", "万": "Wan", "俟": "Qi",
    "石": "Shi", "召": "Shao", "祭": "Zhai", "员": "Yun",
}


def _cap_pinyin(syllable: str) -> str:
    syllable = (syllable or "").strip().lower()
    if not syllable:
        return ""
    if syllable == "lv":
        syllable = "lyu"
    return syllable[0].upper() + syllable[1:]


def _pinyin_of_chars(chars: str) -> list[str]:
    if not _PINYIN_AVAILABLE or not _lazy_pinyin:
        return []
    if not chars:
        return []
    try:
        if _PinyinStyle is not None:
            raw = _lazy_pinyin(chars, style=_PinyinStyle.NORMAL)
        else:
            raw = _lazy_pinyin(chars)
    except Exception:
        return []
    out: list[str] = []
    for item in raw:
        item = str(item or "").strip()
        if not item:
            continue
        # pypinyin may return multi-syllable chunks for phrases; split only on
        # whitespace if present.
        for piece in item.split():
            out.append(piece.lower())
    return out


def _cn_name_pinyin_parts(name: str) -> tuple[str, list[str], str, str]:
    text = "".join(ch for ch in name if _CJK_RE.match(ch) or ch == "·")
    text = text.replace("·", "")
    if not text:
        return "", [], "", ""
    surname_cn = ""
    surname_py = ""
    if len(text) >= 2 and text[:2] in _COMPOUND_SURNAMES:
        surname_cn = text[:2]
        surname_py = _COMPOUND_SURNAMES[surname_cn]
        given_cn = text[2:]
    else:
        surname_cn = text[0]
        given_cn = text[1:]
        if surname_cn in _POLYPHONIC_SURNAMES:
            surname_py = _POLYPHONIC_SURNAMES[surname_cn]
        else:
            py = _pinyin_of_chars(surname_cn)
            surname_py = _cap_pinyin(py[0]) if py else ""
    given_py = _pinyin_of_chars(given_cn) if given_cn else []
    return surname_py, given_py, surname_cn, given_cn


def name_variants(name: str) -> list[str]:
    """Return ordered search/match variants for a Chinese or English name.

    Chinese names get surname-first / surname-last / joined / split pinyin
    forms (compound and polyphonic surnames included).  Without pypinyin the
    original name is still returned so callers stay functional.
    """
    raw = " ".join(str(name or "").split()).strip()
    if not raw:
        return []
    variants: list[str] = []

    def add(value: str) -> None:
        value = " ".join(str(value or "").split()).strip(" ,;")
        if value and value.casefold() not in {v.casefold() for v in variants}:
            variants.append(value)

    if _CJK_RE.search(raw):
        surname_py, given_py, _, _ = _cn_name_pinyin_parts(raw)
        if surname_py and given_py:
            given_cap = [_cap_pinyin(x) for x in given_py]
            given_joined = "".join(x.lower() for x in given_py)
            given_joined = given_joined[:1].upper() + given_joined[1:]
            given_split = " ".join(given_cap)
            given_hyphen = "-".join(given_cap)
            add(f"{given_joined} {surname_py}")
            add(f"{surname_py} {given_joined}")
            add(f"{surname_py}, {given_joined}")
            if len(given_py) > 1:
                add(f"{given_split} {surname_py}")
                add(f"{surname_py} {given_split}")
                add(f"{given_hyphen} {surname_py}")
        add(raw)
        # Mixed names such as "Xu <中文名>" also expose ASCII tokens.
        ascii_part = " ".join(re.findall(r"[A-Za-z][A-Za-z.'-]*", raw))
        if ascii_part:
            add(ascii_part)
        return variants

    add(raw)
    cleaned = raw.strip(" ,;")
    if "," in cleaned:
        left, right = [p.strip() for p in cleaned.split(",", 1)]
        if left and right:
            add(f"{right} {left}")
            add(f"{left} {right}")
    else:
        tokens = [t for t in re.split(r"\s+", cleaned) if t]
        if len(tokens) >= 2:
            add(" ".join(reversed(tokens)))
            if len(tokens) == 2:
                add(f"{tokens[1]}, {tokens[0]}")
            elif len(tokens) >= 3:
                add(f"{tokens[-1]}, {' '.join(tokens[:-1])}")
    return variants


def _normalize_name_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(
        ch for ch in unicodedata.normalize("NFD", text)
        if unicodedata.category(ch) != "Mn"
    )
    text = text.casefold()
    text = re.sub(r"\([^)]*\)|（[^）]*）", " ", text)
    text = text.replace("’", "'")
    text = re.sub(r"[^\w\u3400-\u4dbf\u4e00-\u9fff]+", " ", text)
    return " ".join(text.split())


def _ascii_name_variants(name: str) -> list[str]:
    out: list[str] = []
    for value in name_variants(name):
        if _CJK_RE.search(value):
            continue
        normalized = _normalize_name_text(value)
        if normalized and normalized not in out:
            out.append(normalized)
    return out


def _ascii_name_matches(candidate_name: str, variant: str) -> bool:
    cand = _normalize_name_text(candidate_name)
    var = _normalize_name_text(variant)
    c_tokens = cand.split()
    v_tokens = var.split()
    if not c_tokens or not v_tokens:
        return False
    if "".join(c_tokens) == "".join(v_tokens):
        return True
    if len(c_tokens) == len(v_tokens) and sorted(c_tokens) == sorted(v_tokens):
        return True
    # Try surname at either edge; concatenate given tokens to tolerate spaces,
    # hyphens and middle initials.
    def order_ok(c_surname_idx, v_surname_idx):
        c_surname = c_tokens[c_surname_idx]
        v_surname = v_tokens[v_surname_idx]
        if c_surname != v_surname:
            return False
        c_given = "".join(t for i, t in enumerate(c_tokens) if i != c_surname_idx)
        v_given = "".join(t for i, t in enumerate(v_tokens) if i != v_surname_idx)
        if not c_given or not v_given:
            return False
        if c_given == v_given:
            return True
        # An additional token may be a middle initial. A longer spelling
        # inside a single token is a different given name (Xin vs Xing).
        if (len(c_tokens) > len(v_tokens) and v_given in c_tokens
                and c_given.startswith(v_given) and len(c_given) == len(v_given) + 1):
            return True
        if len(v_given) == 1 and c_given.startswith(v_given):
            return True
        return False

    c_indices = {0, len(c_tokens) - 1}
    v_indices = {0, len(v_tokens) - 1}
    for ci in c_indices:
        for vi in v_indices:
            if order_ok(ci, vi):
                return True
    return False


def _name_matches_single(candidate_name: str, variant: str) -> bool:
    cand = _normalize_name_text(candidate_name)
    var = _normalize_name_text(variant)
    if not cand or not var:
        return False
    if _CJK_RE.search(cand) or _CJK_RE.search(var):
        cj_c = "".join(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]+", cand))
        cj_v = "".join(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]+", var))
        if cj_c and cj_v:
            return cj_c == cj_v
        # One side is Chinese, the other pinyin: generate ASCII variants of
        # the Chinese side once and compare with the ASCII side.
        if cj_c:
            return any(_ascii_name_matches(v, var) for v in _ascii_name_variants(cj_c))
        if cj_v:
            return any(_ascii_name_matches(cand, v) for v in _ascii_name_variants(cj_v))
        return False
    return _ascii_name_matches(cand, var)


def _matches_any_variant(candidate_name: str, variants: list[str]) -> bool:
    if not candidate_name or not variants:
        return False
    return any(_name_matches_single(candidate_name, v) for v in variants)


def _person_names_match(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if _name_matches_single(a, b):
        return True
    return any(_name_matches_single(a, v) for v in name_variants(b))


def _matches_profile_name(profile: dict, variants: list[str]) -> bool:
    names = [profile.get("name") or ""]
    names.extend(profile.get("display_name_alternatives") or [])
    for name in names:
        if _matches_any_variant(str(name or ""), variants):
            return True
    return False


# ---------------------------------------------------------------------------
# Affiliation / institution / department matching
# ---------------------------------------------------------------------------

def _normalize_affiliation_text(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = re.sub(r"\s+&\s+", " and ", text)
    text = text.replace("’", "'")
    text = re.sub(r"\buniv\b\.?", "university", text)
    text = re.sub(r"\binst\b\.?", "institute", text)
    text = re.sub(r"\bcoll\b\.?", "college", text)
    text = re.sub(r"\bacad\b\.?", "academy", text)
    text = re.sub(r"\bdept\b\.?", "department", text)
    text = text.replace("'", "")
    text = re.sub(r"[^0-9a-z\u3400-\u4dbf\u4e00-\u9fff]+", " ", text)
    return " ".join(text.split())


def _alias_matches_text(alias: str, text: str) -> bool:
    a = _normalize_affiliation_text(alias)
    t = _normalize_affiliation_text(text)
    if not a or not t:
        return False
    if _CJK_RE.search(a):
        return a.replace(" ", "") in t.replace(" ", "")
    # A longer school name such as "X University of Technology" is not
    # evidence for "X University", even when the city and department match.
    suffix = r"(?!\s+of\b)" if a.endswith(" university") else ""
    return bool(re.search(rf"(?<![a-z]){re.escape(a)}(?![a-z]){suffix}", t))


def _any_alias_matches(aliases: list[str], text: str) -> str:
    for alias in aliases or []:
        if alias and _alias_matches_text(alias, text):
            return alias
    return ""


def _clean_text(value) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split()).strip()


def _short_author_id(raw) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"^https?://(?:www\.)?openalex\.org/", "", text, flags=re.I)
    text = text.strip().upper()
    return text if re.fullmatch(r"A\d+", text) else ""


def _short_institution_id(raw) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"^https?://(?:www\.)?openalex\.org/", "", text, flags=re.I)
    text = text.strip().upper()
    return text if re.fullmatch(r"I\d+", text) else ""


def _safe_error(exc: Exception) -> str:
    text = str(exc)
    redact = getattr(openalex, "_redact", None)
    if callable(redact):
        try:
            text = redact(text)
        except Exception:
            pass
    return " ".join(text.split())[:240]


def _validate_homepage(raw, warn) -> str:
    text = _clean_text(raw)
    if not text:
        return ""
    try:
        parts = urlsplit(text)
    except Exception:
        warn("主页链接格式无效，已忽略")
        return ""
    if parts.scheme.lower() != "https" or not parts.netloc:
        warn("主页链接须为 https URL，已忽略该链接")
        return ""
    if len(text) > 500:
        warn("主页链接过长，已忽略")
        return ""
    return text


# ---------------------------------------------------------------------------
# Profile text parsing (pasted public bio / representative works text)
# ---------------------------------------------------------------------------

def _parse_profile_text(text: str, variants: list[str]) -> dict:
    raw = str(text or "")
    facts = {
        "raw": raw,
        "dois": [],
        "orcids": [],
        "emails": [],
        "primary_email": "",
        "coauthors": [],
        "topics": [],
        "name_mentioned": False,
    }
    if not raw.strip():
        return facts
    for match in _DOI_RE.finditer(raw):
        doi = openalex.normalize_doi(match.group(0))
        if doi and doi not in facts["dois"]:
            facts["dois"].append(doi)
    for match in _ORCID_RE.finditer(raw):
        orcid = normalize_orcid(match.group(1))
        if orcid and orcid not in facts["orcids"]:
            facts["orcids"].append(orcid)
    for match in _EMAIL_RE.finditer(raw):
        email = match.group(0).strip().rstrip(".,;:")
        if email and email not in facts["emails"]:
            facts["emails"].append(email)
    labeled_email = re.search(
        r"(?:邮箱|电子邮件|e-?mail|contact)\s*[:：]\s*([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})",
        raw,
        re.I,
    )
    if labeled_email:
        facts["primary_email"] = labeled_email.group(1)
    elif facts["emails"]:
        facts["primary_email"] = facts["emails"][0]

    # Labeled coauthors.
    for pattern in (
        r"(?:合作者|共同作者|合作作者|Co-?authors?|Collaborators?)\s*(?:包括|有|为|是|[:：])\s*([^\n。；;]{1,300})",
        r"(?:与|with)\s+([^\n。；;]{2,120}?)\s*(?:合作|co-?authored|collaborat)",
    ):
        for match in re.finditer(pattern, raw, re.I):
            chunk = match.group(1)
            for piece in re.split(r"[,，、;；/]|\band\b|与|和", chunk, flags=re.I):
                name = piece.strip(" \t.。")
                name = re.sub(r"^(?:Prof\.?|Professor|Dr\.?|教授|博士|老师)\s*", "", name, flags=re.I).strip()
                if not name or len(name) > 80:
                    continue
                is_cn = bool(re.fullmatch(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,4}", name))
                is_en = bool(re.fullmatch(r"[A-Za-z][A-Za-z.'-]*(?:\s+[A-Za-z][A-Za-z.'-]*){1,3}", name))
                if (is_cn or is_en) and name not in facts["coauthors"]:
                    facts["coauthors"].append(name)

    # Research interests / topics (optional section).
    topic_match = re.search(
        r"(?:研究方向|研究兴趣|研究领域|Research\s+interests?|Research\s+areas?)\s*[:：]\s*([^\n]{1,240})",
        raw,
        re.I,
    )
    if topic_match:
        for piece in re.split(r"[,，、;；/]|\band\b", topic_match.group(1), flags=re.I):
            topic = piece.strip(" \t.。")
            if topic and len(topic) <= 60 and topic not in facts["topics"]:
                facts["topics"].append(topic)

    lowered = raw.casefold()
    for variant in variants or []:
        v = variant.casefold().strip()
        if not v:
            continue
        if _CJK_RE.search(variant):
            if v in lowered:
                facts["name_mentioned"] = True
                break
        elif re.search(rf"(?<![a-z]){re.escape(v)}(?![a-z])", lowered):
            facts["name_mentioned"] = True
            break
    return facts


# ---------------------------------------------------------------------------
# Raw work / authorship helpers (evidence stays bound to one authorship)
# ---------------------------------------------------------------------------

def _work_doi(work: dict) -> str:
    return openalex.normalize_doi(work.get("doi") or "")


def _work_title(work: dict) -> str:
    return _clean_text(work.get("title") or work.get("display_name") or "")


def _work_year(work: dict) -> int:
    value = work.get("publication_year")
    if value is None:
        date_text = str(work.get("publication_date") or "")
        if len(date_text) >= 4 and date_text[:4].isdigit():
            value = date_text[:4]
    try:
        year = int(value or 0)
    except (TypeError, ValueError):
        year = 0
    return year if 1000 <= year <= 2100 else 0


def _authorship_parts(auth: dict) -> tuple[dict, str, str, str]:
    author = auth.get("author") if isinstance(auth.get("author"), dict) else {}
    aid = _short_author_id(author.get("id") or auth.get("author_id"))
    name = _clean_text(author.get("display_name") or auth.get("raw_author_name") or "")
    orcid = normalize_orcid(author.get("orcid") or auth.get("orcid"))
    return author, aid, name, orcid


def _authorship_affiliations(auth: dict) -> tuple[list[dict], list[str]]:
    """Institution entries and raw strings belonging to THIS authorship only."""
    insts: list[dict] = []
    seen_inst: set[str] = set()
    for inst in auth.get("institutions") or []:
        if not isinstance(inst, dict):
            continue
        name = _clean_text(inst.get("display_name") or inst.get("name"))
        iid = _short_institution_id(inst.get("id") or inst.get("openalex_id"))
        ror = _clean_text(inst.get("ror")).lower()
        ror = re.sub(r"^https?://ror\.org/", "", ror).strip("/")
        if not (name or iid):
            continue
        key = iid or name.casefold()
        if key in seen_inst:
            continue
        seen_inst.add(key)
        insts.append({"name": name, "openalex_id": iid, "ror": ror})
    raw_values: list[str] = []
    raw = auth.get("raw_affiliation_strings")
    if raw is None:
        raw = auth.get("raw_affiliation_string")
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, (list, tuple)):
        for value in raw:
            text = _clean_text(value)
            if text and text not in raw_values:
                raw_values.append(text)
    return insts, raw_values[:20]


def _work_topics(work: dict) -> list[str]:
    topics: list[str] = []

    def add(value) -> None:
        text = _clean_text(value)
        if text and text not in topics:
            topics.append(text)

    primary = work.get("primary_topic")
    if isinstance(primary, dict):
        add(primary.get("display_name"))
    for entry in work.get("topics") or []:
        if isinstance(entry, dict):
            add(entry.get("display_name"))
        if len(topics) >= 8:
            break
    for entry in work.get("concepts") or []:
        if isinstance(entry, dict):
            add(entry.get("display_name"))
        if len(topics) >= 8:
            break
    return topics[:8]


# ---------------------------------------------------------------------------
# Records, merging and ORCID grouping
# ---------------------------------------------------------------------------

def _minimal_profile_from_authorship(auth: dict, aid: str) -> dict:
    author, _, name, orcid = _authorship_parts(auth)
    insts, raws = _authorship_affiliations(auth)
    aff_names = [i["name"] for i in insts if i.get("name")]
    if not aff_names and raws:
        aff_names = [raws[0]]
    return {
        "openalex_id": aid,
        "id": aid,
        "name": name,
        "orcid": orcid,
        "affiliation": aff_names[0] if aff_names else "",
        "affiliations": aff_names,
        "works_count": 0,
        "cited_by_count": 0,
        "topics": [],
        "concepts": [],
        "display_name_alternatives": [],
        "institution_entries": insts,
        "institution_ids": [i["openalex_id"] for i in insts if i.get("openalex_id")],
    }


def _merge_unique(dst: list, values) -> None:
    seen = {str(x).casefold() for x in dst if str(x or "").strip()}
    for value in values or []:
        text = _clean_text(value) if isinstance(value, str) else value
        if isinstance(text, str):
            if not text or text.casefold() in seen:
                continue
            seen.add(text.casefold())
            dst.append(text)


def _merge_profile_into(dst: dict, src: dict) -> None:
    for key in ("name", "orcid", "affiliation"):
        if not dst.get(key) and src.get(key):
            dst[key] = src.get(key)
        elif key == "name" and src.get(key) and len(str(src.get(key))) > len(str(dst.get(key) or "")):
            # Prefer the more complete display name for the same profile.
            if _person_names_match(dst.get(key) or "", src.get(key) or ""):
                dst[key] = src.get(key)
    dst["works_count"] = max(int(dst.get("works_count") or 0), int(src.get("works_count") or 0))
    dst["cited_by_count"] = max(int(dst.get("cited_by_count") or 0), int(src.get("cited_by_count") or 0))
    for key in ("affiliations", "display_name_alternatives", "topics", "concepts"):
        current = list(dst.get(key) or [])
        _merge_unique(current, src.get(key) or [])
        dst[key] = current
    ids = list(dst.get("institution_ids") or [])
    for iid in src.get("institution_ids") or []:
        if iid and iid not in ids:
            ids.append(iid)
    dst["institution_ids"] = ids
    for key in ("last_known_institution_ids",):
        current = list(dst.get(key) or [])
        for iid in src.get(key) or []:
            if iid and iid not in current:
                current.append(iid)
        dst[key] = current
    entries = list(dst.get("institution_entries") or [])
    seen = {(e.get("openalex_id") or e.get("name", "").casefold()) for e in entries if isinstance(e, dict)}
    for entry in src.get("institution_entries") or []:
        if not isinstance(entry, dict):
            continue
        key = entry.get("openalex_id") or (entry.get("name") or "").casefold()
        if key and key not in seen:
            seen.add(key)
            entries.append(dict(entry))
    dst["institution_entries"] = entries
    current_entries = list(dst.get("last_known_institution_entries") or [])
    current_seen = {
        (e.get("openalex_id") or e.get("name", "").casefold())
        for e in current_entries if isinstance(e, dict)
    }
    for entry in src.get("last_known_institution_entries") or []:
        if not isinstance(entry, dict):
            continue
        key = entry.get("openalex_id") or (entry.get("name") or "").casefold()
        if key and key not in current_seen:
            current_seen.add(key)
            current_entries.append(dict(entry))
    dst["last_known_institution_entries"] = current_entries


def _new_record(aid: str, profile: dict, order: int) -> dict:
    return {
        "aid": aid,
        "profile": dict(profile),
        "order": order,
        "sources": [],
        "evidence": [],
        "conflicts": [],
        "raw_affiliations": [],
        "raw_institution_ids": [],
        "raw_institution_names": [],
        "affiliation_observations": [],
        "papers": [],
        "paper_keys": set(),
        "coauthors": Counter(),
        "topics": [],
        "doi_bound": False,
        "doi_ids": set(),
        "doi_orcids": set(),
        "coauthor_bound": False,
        "institution_search": False,
        "profile_doi": False,
        "profile_orcid": False,
        "profile_coauthor": False,
    }


def _clone_record(rec: dict) -> dict:
    clone = dict(rec)
    clone["profile"] = dict(rec.get("profile") or {})
    for key in ("affiliations", "display_name_alternatives", "topics", "concepts"):
        clone["profile"][key] = list(rec.get("profile", {}).get(key) or [])
    clone["sources"] = list(rec.get("sources") or [])
    clone["evidence"] = list(rec.get("evidence") or [])
    clone["conflicts"] = list(rec.get("conflicts") or [])
    clone["raw_affiliations"] = list(rec.get("raw_affiliations") or [])
    clone["raw_institution_ids"] = list(rec.get("raw_institution_ids") or [])
    clone["raw_institution_names"] = list(rec.get("raw_institution_names") or [])
    clone["affiliation_observations"] = [
        {
            **obs,
            "institution_entries": [dict(e) for e in obs.get("institution_entries") or []],
            "raw_strings": list(obs.get("raw_strings") or []),
        }
        for obs in rec.get("affiliation_observations") or []
    ]
    clone["papers"] = [dict(p) for p in rec.get("papers") or []]
    clone["paper_keys"] = set(rec.get("paper_keys") or set())
    clone["coauthors"] = Counter(rec.get("coauthors") or {})
    clone["topics"] = list(rec.get("topics") or [])
    clone["doi_ids"] = set(rec.get("doi_ids") or set())
    clone["doi_orcids"] = set(rec.get("doi_orcids") or set())
    return clone


def _merge_record_into(dst: dict, src: dict) -> None:
    dst["order"] = min(dst.get("order", src.get("order", 0)), src.get("order", 0))
    _merge_unique(dst["sources"], src.get("sources") or [])
    _merge_unique(dst["evidence"], src.get("evidence") or [])
    _merge_unique(dst["conflicts"], src.get("conflicts") or [])
    _merge_unique(dst["raw_affiliations"], src.get("raw_affiliations") or [])
    _merge_unique(dst["raw_institution_names"], src.get("raw_institution_names") or [])
    for iid in src.get("raw_institution_ids") or []:
        if iid and iid not in dst["raw_institution_ids"]:
            dst["raw_institution_ids"].append(iid)
    _merge_unique(dst["topics"], src.get("topics") or [])
    obs_seen = {obs.get("key") for obs in dst.get("affiliation_observations") or [] if obs.get("key")}
    for obs in src.get("affiliation_observations") or []:
        key = obs.get("key")
        if key and key in obs_seen:
            continue
        if key:
            obs_seen.add(key)
        dst.setdefault("affiliation_observations", []).append({
            **obs,
            "institution_entries": [dict(e) for e in obs.get("institution_entries") or []],
            "raw_strings": list(obs.get("raw_strings") or []),
        })
    for name, count in (src.get("coauthors") or Counter()).items():
        dst["coauthors"][name] += count
    for paper in src.get("papers") or []:
        key = paper.get("doi") or paper.get("title") or ""
        if key and key not in dst["paper_keys"]:
            dst["paper_keys"].add(key)
            dst["papers"].append(dict(paper))
    dst["doi_bound"] = bool(dst.get("doi_bound") or src.get("doi_bound"))
    dst["doi_ids"].update(src.get("doi_ids") or set())
    dst["doi_orcids"].update(src.get("doi_orcids") or set())
    dst["coauthor_bound"] = bool(dst.get("coauthor_bound") or src.get("coauthor_bound"))
    dst["institution_search"] = bool(dst.get("institution_search") or src.get("institution_search"))
    dst["profile_doi"] = bool(dst.get("profile_doi") or src.get("profile_doi"))
    dst["profile_orcid"] = bool(dst.get("profile_orcid") or src.get("profile_orcid"))
    dst["profile_coauthor"] = bool(dst.get("profile_coauthor") or src.get("profile_coauthor"))


def _add_evidence(rec: dict, text: str) -> None:
    text = _clean_text(text)
    if text and text not in rec["evidence"]:
        rec["evidence"].append(text)


def _add_conflict(rec: dict, text: str) -> None:
    text = _clean_text(text)
    if text and text not in rec["conflicts"]:
        rec["conflicts"].append(text)


def _record_affiliations(rec: dict, insts: list[dict], raws: list[str]) -> None:
    for inst in insts or []:
        name = inst.get("name") or ""
        iid = inst.get("openalex_id") or ""
        if name and name not in rec["raw_institution_names"]:
            rec["raw_institution_names"].append(name)
        if iid and iid not in rec["raw_institution_ids"]:
            rec["raw_institution_ids"].append(iid)
    for value in raws or []:
        if value and value not in rec["raw_affiliations"]:
            rec["raw_affiliations"].append(value)


def _add_topics(rec: dict, topics: list[str]) -> None:
    _merge_unique(rec["topics"], topics or [])


def _record_affiliation_observation(
    rec: dict,
    insts: list[dict],
    raws: list[str],
    *,
    year: int = 0,
    doi: str = "",
    source: str = "",
    bound: bool = False,
    work_title: str = "",
) -> None:
    """Keep affiliation evidence bound to one target-authored work/authorship.

    Institution and department matches are evaluated per observation so a
    department from another school's paper can never be attached to the target.
    """
    clean_insts = []
    for inst in insts or []:
        if not isinstance(inst, dict):
            continue
        clean_insts.append({
            "name": _clean_text(inst.get("name")),
            "openalex_id": _short_institution_id(inst.get("openalex_id") or inst.get("id")),
            "ror": _clean_text(inst.get("ror")),
        })
    clean_raws = []
    for value in raws or []:
        text = _clean_text(value)
        if text and text not in clean_raws:
            clean_raws.append(text)
    key = doi or (work_title.casefold() if work_title else "") or "|".join(clean_raws)
    if not key:
        key = "|".join(
            sorted(f"{e.get('openalex_id') or e.get('name')}" for e in clean_insts)
        )
    if not key:
        return
    if not any(obs.get("key") == key for obs in rec.get("affiliation_observations") or []):
        rec.setdefault("affiliation_observations", []).append({
            "key": key,
            "institution_entries": clean_insts,
            "raw_strings": clean_raws,
            "year": int(year or 0),
            "doi": doi or "",
            "source": source or "",
            "bound": bool(bound),
            "work_title": work_title or "",
        })


def _add_paper(rec: dict, paper: dict, *, bound: bool = False, cited: int = 0) -> None:
    title = _clean_text(paper.get("title"))
    doi = openalex.normalize_doi(paper.get("doi") or "")
    year = int(paper.get("year") or 0)
    if not title and not doi:
        return
    key = doi or title.casefold()
    for existing in rec["papers"]:
        if (doi and existing.get("doi") == doi) or (not doi and existing.get("title", "").casefold() == title.casefold()):
            existing["_bound"] = bool(existing.get("_bound") or bound)
            existing["_cited"] = max(int(existing.get("_cited") or 0), int(cited or 0))
            return
    if key in rec["paper_keys"]:
        return
    rec["paper_keys"].add(key)
    rec["papers"].append({
        "title": title,
        "doi": doi,
        "year": year if 1000 <= year <= 2100 else 0,
        "_bound": bool(bound),
        "_cited": int(cited or 0),
    })


def _group_records(records: dict, variants: list[str]) -> list[dict]:
    groups: list[dict] = []
    by_orcid: dict[str, dict] = {}
    for aid, rec in sorted(records.items(), key=lambda kv: (kv[1]["order"], kv[0])):
        orcid = normalize_orcid(rec["profile"].get("orcid"))
        if orcid and orcid in by_orcid:
            grp = by_orcid[orcid]
            _merge_record_into(grp["record"], rec)
            _merge_profile_into(grp["profile"], rec["profile"])
            if aid not in grp["author_ids"]:
                grp["author_ids"].append(aid)
            grp["order"] = min(grp["order"], rec["order"])
            continue
        grp = {
            "author_ids": [aid],
            "profile": dict(rec["profile"]),
            "record": _clone_record(rec),
            "orcid": orcid,
            "order": rec["order"],
            "conflicts": [],
        }
        groups.append(grp)
        if orcid:
            by_orcid[orcid] = grp

    for grp in groups:
        ids = list(grp["author_ids"])
        if ids:
            primary = max(
                ids,
                key=lambda a: (int(records[a]["profile"].get("works_count") or 0), -int(records[a]["order"])),
            )
            grp["author_ids"] = [primary] + [a for a in ids if a != primary]
        grp["primary_id"] = grp["author_ids"][0] if grp["author_ids"] else ""
        grp["orcid"] = normalize_orcid(grp["profile"].get("orcid"))
        grp["profile"]["openalex_id"] = grp["primary_id"]
        grp["profile"]["id"] = grp["primary_id"]
        # Preserve conflicts already attached to any record.
        conflicts: list[str] = []
        for aid in grp["author_ids"]:
            _merge_unique(conflicts, records[aid].get("conflicts") or [])
        grp["conflicts"] = conflicts
        # Same ORCID but materially different display names are kept together
        # as one ORCID group, with the conflict explicitly surfaced.
        names: list[str] = []
        for aid in grp["author_ids"]:
            nm = _clean_text(records[aid]["profile"].get("name"))
            if nm and nm.casefold() not in {x.casefold() for x in names}:
                names.append(nm)
        if len(names) > 1:
            for i in range(len(names)):
                for j in range(i + 1, len(names)):
                    if not _person_names_match(names[i], names[j]):
                        grp["conflicts"].append(
                            f"同一 ORCID {grp['orcid']} 下存在不同显示名：{names[i]} / {names[j]}"
                        )
                        grp["same_orcid_name_conflict"] = True
                        break
                if grp.get("same_orcid_name_conflict"):
                    break
        if names and variants and not _matches_any_variant(grp["profile"].get("name") or "", variants):
            matching = [nm for nm in names if _matches_any_variant(nm, variants)]
            if matching:
                grp["profile"]["name"] = matching[0]
        if len(grp["author_ids"]) > 1:
            _add_evidence(
                grp["record"],
                f"同一 ORCID {grp['orcid']} 合并 {len(grp['author_ids'])} 个 OpenAlex 档案："
                f"{'、'.join(grp['author_ids'])}",
            )
        grp["conflicts"] = list(dict.fromkeys(grp["conflicts"]))
    return groups


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def _filter_value(value: str) -> str:
    return re.sub(r"[,|]+", " ", " ".join(str(value or "").split())).strip()


def _resolve_institution(institution_input: str, warnings: list[str], warn) -> dict | None:
    if not institution_input:
        return None
    local_aliases = _intent_institution_aliases(institution_input)
    # Prefer English aliases for OpenAlex's institution search index, while
    # keeping the original/Chinese forms as fallbacks.
    search_aliases = sorted(
        local_aliases,
        key=lambda value: (bool(_CJK_RE.search(value)), len(value)),
    )
    tried: list[str] = []
    for alias in search_aliases[:4]:
        if alias.casefold() in {x.casefold() for x in tried}:
            continue
        tried.append(alias)
        try:
            results = openalex.search_institutions_rich(alias, limit=5)
        except Exception as exc:
            warn(f"机构「{institution_input}」解析请求失败：{_safe_error(exc)}")
            break
        if not results:
            continue
        best = None
        best_score = -1
        for inst in results:
            if not isinstance(inst, dict):
                continue
            iid = _short_institution_id(inst.get("openalex_id") or inst.get("id"))
            if not iid:
                continue
            names = [inst.get("name") or ""]
            names.extend(inst.get("display_name_alternatives") or [])
            names.extend(inst.get("aliases") or [])
            score = 0
            for cand_alias in local_aliases + [institution_input]:
                for name in names:
                    if not name:
                        continue
                    if _normalize_affiliation_text(name) == _normalize_affiliation_text(cand_alias):
                        score = max(score, 100)
                    elif _alias_matches_text(cand_alias, name) or _alias_matches_text(name, cand_alias):
                        score = max(score, 75)
                    else:
                        n_tokens = set(_normalize_affiliation_text(name).split())
                        a_tokens = set(_normalize_affiliation_text(cand_alias).split())
                        if n_tokens and a_tokens and a_tokens <= n_tokens:
                            score = max(score, 50)
            if score > best_score:
                best_score = score
                best = inst
        if best is not None:
            iid = _short_institution_id(best.get("openalex_id") or best.get("id"))
            resolved_aliases: list[str] = []
            for value in [
                best.get("name"),
                *(best.get("display_name_alternatives") or []),
                *(best.get("aliases") or []),
                *local_aliases,
                institution_input,
            ]:
                text = _clean_text(value)
                if text and text.casefold() not in {a.casefold() for a in resolved_aliases}:
                    resolved_aliases.append(text)
            return {
                "openalex_id": iid,
                "name": _clean_text(best.get("name")) or institution_input,
                "aliases": resolved_aliases,
                "ror": best.get("ror") or "",
                "score": best_score,
            }
    warn(f"未能解析机构「{institution_input}」，将扩大为按姓名检索，机构匹配信息可能不完整")
    return None


def _select_search_terms(variants: list[str]) -> list[str]:
    terms: list[str] = []
    for value in variants:
        text = _clean_text(value)
        if text and text.casefold() not in {t.casefold() for t in terms}:
            terms.append(text)
    return terms[:3]


def _discover_internal(data: dict, config: dict) -> dict:
    data = data if isinstance(data, dict) else {}
    openalex.configure(config or {})
    warnings: list[str] = []

    def warn(message: str) -> None:
        text = _clean_text(message)
        if text and text not in warnings:
            warnings.append(text)

    query_raw = _clean_text(data.get("query"))
    if not query_raw:
        warn("请输入作者姓名、ORCID 或 OpenAlex 作者 ID")
        return {"authors": [], "warnings": warnings}
    if len(query_raw) > 300:
        warn("作者查询内容过长（最多 300 字）")
        return {"authors": [], "warnings": warnings}
    institution_input = _clean_text(data.get("institution"))
    department_input = _clean_text(data.get("department"))
    homepage = _validate_homepage(data.get("homepage"), warn)
    profile_text = str(data.get("profile_text") or "")

    # ---- Query identity -------------------------------------------------
    query_orcid = ""
    orcid_match = _ORCID_RE.search(query_raw)
    if orcid_match:
        query_orcid = normalize_orcid(orcid_match.group(1))
    query_aid = ""
    aid_match = _AUTHOR_ID_RE.search(query_raw)
    if aid_match and not query_orcid:
        query_aid = aid_match.group(1).upper()
    name_text = query_raw
    if query_orcid or query_aid:
        # A query that is only an ORCID/ID has no name text; if it also carries
        # a name, keep the name for matching while still resolving by ID.
        stripped = query_raw
        stripped = _ORCID_RE.sub(" ", stripped)
        stripped = _AUTHOR_ID_RE.sub(" ", stripped)
        stripped = re.sub(r"(?i)\borcid\b|作者|id|查找|找|的论文|论文", " ", stripped)
        stripped = re.sub(r"[,;:：\s]+", " ", stripped).strip()
        name_text = stripped if len(stripped) >= 2 else ""
    variants = name_variants(name_text) if name_text else []
    if name_text and _CJK_RE.search(name_text) and not _PINYIN_AVAILABLE:
        warn("未安装 pypinyin，中文姓名仅按原文检索，可能漏掉拼音档案")

    # ---- Profile text facts --------------------------------------------
    profile_facts = _parse_profile_text(profile_text, variants)
    if homepage and not profile_text:
        warn("已保留用户提供的主页链接，未自动访问外部网页；如需核验请粘贴主页公开文本")
    elif homepage and profile_text:
        warn("主页链接已保留供人工核对，系统不会自动访问外部网页")

    # ---- DOI list -------------------------------------------------------
    dois: list[str] = []
    raw_doi = openalex.normalize_doi(data.get("doi") or "")
    if data.get("doi") and not raw_doi:
        warn("提供的代表作 DOI 格式无效，已忽略")
    if raw_doi:
        dois.append(raw_doi)
    for doi in profile_facts["dois"]:
        if doi not in dois and len(dois) < MAX_DOI_LOOKUPS:
            dois.append(doi)
    if len(dois) > MAX_DOI_LOOKUPS:
        dois = dois[:MAX_DOI_LOOKUPS]
    if len(profile_facts["dois"]) > MAX_DOI_LOOKUPS:
        warn(f"公开简介包含较多 DOI，仅核验前 {MAX_DOI_LOOKUPS} 个")

    explicit_coauthors: list[str] = []
    for piece in re.split(r"[,，、;；/]|\band\b|与|和", str(data.get("coauthor") or ""), flags=re.I):
        name = _clean_text(piece)
        if name and name.casefold() not in {c.casefold() for c in explicit_coauthors}:
            explicit_coauthors.append(name)
    explicit_coauthors = explicit_coauthors[:2]
    profile_coauthors = [c for c in profile_facts["coauthors"] if c.casefold() not in {x.casefold() for x in explicit_coauthors}][:3]

    # ---- State ----------------------------------------------------------
    records: dict[str, dict] = {}
    state = {"next_order": 0}
    doi_bound_ids: set[str] = set()
    doi_bound_dois: dict[str, list[str]] = {}
    doi_bound_orcids: set[str] = set()

    def ensure_record(profile: dict) -> dict | None:
        if not isinstance(profile, dict):
            return None
        aid = _short_author_id(profile.get("openalex_id") or profile.get("id"))
        if not aid:
            return None
        if aid in records:
            rec = records[aid]
            _merge_profile_into(rec["profile"], profile)
            return rec
        profile = dict(profile)
        profile["openalex_id"] = aid
        profile["id"] = aid
        rec = _new_record(aid, profile, state["next_order"])
        state["next_order"] += 1
        records[aid] = rec
        return rec

    profile_fetches = {"count": 0}

    def fetch_profile(aid: str, auth: dict | None = None, *, warn_failure: bool = True) -> dict | None:
        profile = None
        if auth is not None and profile_fetches["count"] >= MAX_PROFILE_FETCHES:
            warn(
                f"作者档案补取达到本次上限（{MAX_PROFILE_FETCHES}），"
                "其余候选仅使用署名与检索信息"
            )
            return _minimal_profile_from_authorship(auth, aid)
        if auth is not None:
            profile_fetches["count"] += 1
        try:
            profile = author_metadata.request("author", aid, lambda: openalex.get_author_profile(aid))
        except Exception as exc:
            if warn_failure:
                warn(f"作者档案 {aid} 补取失败：{_safe_error(exc)}")
        if profile is None:
            if auth is not None:
                profile = _minimal_profile_from_authorship(auth, aid)
            elif aid not in records:
                warn(f"未找到 OpenAlex 作者档案 {aid}")
                return None
        return profile

    def add_search_profile(profile: dict, source: str) -> None:
        rec = ensure_record(profile)
        if rec is None:
            return
        if source not in rec["sources"]:
            rec["sources"].append(source)
        if source == "institution_search":
            rec["institution_search"] = True

    # ---- Path 1: exact ORCID / OpenAlex author id ----------------------
    if query_orcid:
        try:
            profiles = openalex.get_authors_by_orcid(query_orcid)
        except Exception as exc:
            profiles = []
            warn(f"按 ORCID {query_orcid} 查询作者失败：{_safe_error(exc)}")
        if not profiles:
            warn(f"未找到 ORCID 为 {query_orcid} 的 OpenAlex 作者档案")
        for profile in profiles:
            rec = ensure_record(profile)
            if rec:
                rec["sources"].append("orcid")
                _add_evidence(rec, f"按 ORCID {query_orcid} 精确查询命中 OpenAlex 档案")
    if query_aid:
        try:
            profile = author_metadata.request("author", query_aid, lambda: openalex.get_author_profile(query_aid))
        except Exception as exc:
            profile = None
            warn(f"按 OpenAlex 作者 ID {query_aid} 查询失败：{_safe_error(exc)}")
        if profile is None:
            if not records:
                warn(f"未找到 OpenAlex 作者档案 {query_aid}")
        else:
            rec = ensure_record(profile)
            if rec:
                rec["sources"].append("author_id")
                _add_evidence(rec, f"按 OpenAlex 作者 ID {query_aid} 精确查询命中")

    # Profile text ORCIDs (independent hint from user-pasted text).
    profile_text_target_orcids: list[str] = []
    if profile_facts["orcids"]:
        # Use the first ORCID as the primary target ORCID; all are kept for
        # evidence display but conflict checks rely on the primary one.
        profile_text_target_orcids = [profile_facts["orcids"][0]]
        for orcid in profile_facts["orcids"][:2]:
            if orcid == query_orcid:
                continue
            try:
                profiles = openalex.get_authors_by_orcid(orcid)
            except Exception as exc:
                profiles = []
                warn(f"按简介 ORCID {orcid} 查询作者失败：{_safe_error(exc)}")
            for profile in profiles:
                rec = ensure_record(profile)
                if rec:
                    rec["sources"].append("profile_orcid")
                    rec["profile_orcid"] = True
                    _add_evidence(rec, f"公开简介提供 ORCID {orcid}，与候选档案一致")

    target_orcids: list[str] = []
    if query_orcid:
        target_orcids.append(query_orcid)
    for orcid in profile_text_target_orcids:
        if orcid not in target_orcids:
            target_orcids.append(orcid)

    # ---- Path 2: representative DOI metadata reverse lookup -------------
    def match_authorships_for_doi(authorships: list) -> list[tuple[dict, str, str, str]]:
        matched: list[tuple[dict, str, str, str]] = []
        for auth in authorships:
            if not isinstance(auth, dict):
                continue
            author, aid, aname, aorcid = _authorship_parts(auth)
            ok = False
            if query_aid and aid == query_aid:
                ok = True
            if query_orcid and aorcid and aorcid == query_orcid:
                ok = True
            if aorcid and aorcid in target_orcids:
                ok = True
            if not ok and variants:
                names = [aname, _clean_text(auth.get("raw_author_name"))]
                if any(nm and _matches_any_variant(nm, variants) for nm in names):
                    ok = True
            if ok:
                matched.append((auth, aid, aname, aorcid))
        return matched

    def process_doi(doi: str, origin: str) -> None:
        try:
            raw = author_metadata.request("doi", doi, lambda: openalex.get_work_raw_by_doi(doi))
        except Exception as exc:
            warn(f"代表作 DOI {doi} 查询失败：{_safe_error(exc)}")
            return
        if not isinstance(raw, dict):
            warn(f"代表作 DOI {doi} 未在 OpenAlex 找到")
            return
        authorships = raw.get("authorships") if isinstance(raw.get("authorships"), list) else []
        matched = match_authorships_for_doi(authorships)
        if not matched:
            warn(f"代表作 DOI {doi} 的作者列表中未找到与目标作者匹配的署名")
            return
        paper_title = _work_title(raw)
        paper_doi = _work_doi(raw) or doi
        paper_year = _work_year(raw)
        work_topics = _work_topics(raw)
        for auth, aid, aname, aorcid in matched:
            if not aid:
                warn(f"代表作 DOI {doi} 中目标作者缺少 OpenAlex 作者 ID，无法建立候选")
                continue
            profile = None
            if aid not in records or not records[aid]["profile"].get("works_count"):
                profile = fetch_profile(aid, auth, warn_failure=True)
            rec = ensure_record(profile or _minimal_profile_from_authorship(auth, aid))
            if rec is None:
                continue
            rec["sources"].append("doi")
            rec["doi_bound"] = True
            rec["doi_ids"].add(aid)
            doi_bound_ids.add(aid)
            doi_bound_dois.setdefault(aid, [])
            if paper_doi not in doi_bound_dois[aid]:
                doi_bound_dois[aid].append(paper_doi)
            _add_evidence(rec, f"代表作 DOI {paper_doi} 的作者署名匹配（OpenAlex 作者 ID {aid}）")
            if origin == "profile_text":
                rec["profile_doi"] = True
                _add_evidence(rec, f"公开简介所列 DOI {paper_doi} 的作者署名匹配")
            if aorcid:
                rec["doi_orcids"].add(aorcid)
                doi_bound_orcids.add(aorcid)
                if aorcid not in target_orcids:
                    target_orcids.append(aorcid)
                if query_orcid and aorcid == query_orcid:
                    _add_evidence(rec, f"代表作 DOI {paper_doi} 的作者 ORCID 与查询一致")
            # Bind only this authorship's own affiliations/raw strings.
            insts, raws = _authorship_affiliations(auth)
            _record_affiliations(rec, insts, raws)
            _record_affiliation_observation(
                rec,
                insts,
                raws,
                year=paper_year,
                doi=paper_doi,
                source="doi",
                bound=True,
                work_title=paper_title,
            )
            # Coauthors are names only, never their institutions/emails.
            for other in authorships:
                if not isinstance(other, dict) or other is auth:
                    continue
                _, _, other_name, _ = _authorship_parts(other)
                if other_name and other_name.casefold() != (aname or "").casefold():
                    rec["coauthors"][other_name] += 1
            _add_topics(rec, work_topics)
            _add_paper(
                rec,
                {"title": paper_title, "doi": paper_doi, "year": paper_year},
                bound=True,
                cited=int(raw.get("cited_by_count") or 0),
            )

    for doi in dois:
        origin = "profile_text" if doi in profile_facts["dois"] and doi != raw_doi else "input"
        process_doi(doi, origin)

    # ---- Path 3: author search + reverse lookups ------------------------
    exact_identity_query = bool(query_orcid or query_aid) and bool(records)
    doi_identity_resolved = bool(doi_bound_ids)
    skip_institution_lookup = exact_identity_query or doi_identity_resolved
    if institution_input and not skip_institution_lookup:
        institution = _resolve_institution(institution_input, warnings, warn)
    else:
        institution = None
    institution_id = institution["openalex_id"] if institution else ""
    if not institution_id and institution_input and skip_institution_lookup:
        explicit_iid = re.search(r"(?:openalex\.org/)?\b(I\d{3,})\b", institution_input, re.I)
        if explicit_iid:
            institution_id = explicit_iid.group(1).upper()
    if institution:
        institution_aliases = list(institution.get("aliases") or [])
    elif institution_input:
        institution_aliases = _intent_institution_aliases(institution_input)
    else:
        institution_aliases = []
    dept_aliases = _intent_department_aliases(department_input) if department_input else []

    # Profile-text institution/department mention clues.
    profile_institution_mentioned = bool(
        profile_text and institution_aliases and _any_alias_matches(institution_aliases, profile_text)
    )
    profile_dept_mentioned = bool(
        profile_text and dept_aliases and _any_alias_matches(dept_aliases, profile_text)
    )

    def collect_author_search(
        search_term: str,
        *,
        institution_filter: str,
        max_pages: int,
        source: str,
        truncation_label: str,
    ) -> bool:
        found = False
        page = 1
        while page <= max_pages:
            try:
                authors, meta = openalex.search_authors_page(
                    search_term,
                    institution_id=institution_filter,
                    page=page,
                    per_page=100,
                )
            except Exception as exc:
                warn(f"{truncation_label}第 {page} 页请求失败：{_safe_error(exc)}")
                break
            for profile in authors or []:
                if not _matches_profile_name(profile, variants):
                    continue
                add_search_profile(profile, source)
                found = True
            if not meta.get("has_more") or not meta.get("next_page"):
                break
            if page >= max_pages:
                warn(f"{truncation_label}达到分页上限（{max_pages} 页），结果可能不完整")
                break
            page += 1
        return found

    def fetch_works_pages(filter_expr: str, *, max_pages: int, label: str) -> list[dict]:
        works: list[dict] = []
        for page in range(1, max_pages + 1):
            try:
                rows, meta = openalex.search_works_raw(
                    filter_expr,
                    sort="publication_date:desc",
                    per_page=100,
                    page=page,
                )
            except Exception as exc:
                warn(f"{label}第 {page} 页请求失败：{_safe_error(exc)}")
                break
            works.extend(rows or [])
            if not meta.get("has_more") or not meta.get("next_page"):
                break
            if page >= max_pages:
                warn(f"{label}达到分页上限（{max_pages} 页），结果可能不完整")
                break
        return works

    def own_affiliation_match(insts: list[dict], raws: list[str]) -> tuple[bool, bool]:
        """Return (matched_institution, has_any_affiliation_info)."""
        has_info = bool(insts or raws)
        if not institution_input and not institution_id and not institution_aliases:
            return False, has_info
        for inst in insts or []:
            if institution_id and inst.get("openalex_id") == institution_id:
                return True, has_info
            if inst.get("name") and _any_alias_matches(institution_aliases, inst.get("name") or ""):
                return True, has_info
        for raw in raws or []:
            if _any_alias_matches(institution_aliases, raw):
                return True, has_info
        return False, has_info

    def institution_match_detail(insts: list[dict], raws: list[str]) -> tuple[bool, str, str]:
        """Return (matched, detail, kind) for one bound observation.

        kind is ``id``, ``name`` or ``raw`` so the UI can show exactly why an
        affiliation was matched without attributing another author's unit.
        """
        if not institution_input and not institution_id and not institution_aliases:
            return False, "", ""
        for inst in insts or []:
            if not isinstance(inst, dict):
                continue
            if institution_id and inst.get("openalex_id") == institution_id:
                name = _clean_text(inst.get("name"))
                return True, f"机构 ID {institution_id}" + (f"（{name}）" if name else ""), "id"
            if inst.get("name") and _any_alias_matches(institution_aliases, inst.get("name") or ""):
                return True, _clean_text(inst.get("name"))[:160], "name"
        for raw in raws or []:
            if _any_alias_matches(institution_aliases, raw):
                return True, _clean_text(raw)[:160], "raw"
        return False, "", ""

    def department_match_detail(texts: list[str]) -> tuple[bool, str]:
        if not dept_aliases:
            return False, ""
        for text in texts or []:
            if _any_alias_matches(dept_aliases, text):
                return True, _clean_text(text)[:160]
        return False, ""

    def bind_works(
        works: list[dict],
        *,
        source: str,
        require_inst: bool,
        coauthor_name: str = "",
        coauthor_ids: list[str] | None = None,
    ) -> None:
        coauthor_variants = name_variants(coauthor_name) if coauthor_name else []
        coauthor_ids = coauthor_ids or []
        for work in works or []:
            if not isinstance(work, dict):
                continue
            authorships = work.get("authorships") if isinstance(work.get("authorships"), list) else []
            for auth in authorships:
                if not isinstance(auth, dict):
                    continue
                _, aid, aname, aorcid = _authorship_parts(auth)
                matched = False
                if query_aid and aid == query_aid:
                    matched = True
                if query_orcid and aorcid and aorcid == query_orcid:
                    matched = True
                if aorcid and aorcid in target_orcids:
                    matched = True
                if not matched and variants:
                    names = [aname, _clean_text(auth.get("raw_author_name"))]
                    if any(nm and _matches_any_variant(nm, variants) for nm in names):
                        matched = True
                if not matched:
                    continue
                insts, raws = _authorship_affiliations(auth)
                inst_matched, has_info = own_affiliation_match(insts, raws)
                if require_inst and not inst_matched:
                    # Institution may belong to another author on the paper;
                    # never attribute it to the target.
                    continue
                if source == "coauthor" and institution_input and has_info and not inst_matched:
                    # Known coauthor + same name at another institution is not
                    # a positive match for the requested identity.
                    continue
                if not aid:
                    warn(f"论文《{_work_title(work) or '未命名'}》中的目标作者缺少 OpenAlex 作者 ID")
                    continue
                if aid not in records:
                    # Avoid one /authors/{id} request per same-name author found
                    # in reverse lookups; the bound authorship already carries
                    # the institution/ORCID/name needed for evidence.
                    rec = ensure_record(_minimal_profile_from_authorship(auth, aid))
                else:
                    rec = records[aid]
                if rec is None:
                    continue
                if source not in rec["sources"]:
                    rec["sources"].append(source)
                _record_affiliations(rec, insts, raws)
                _record_affiliation_observation(
                    rec,
                    insts,
                    raws,
                    year=_work_year(work),
                    doi=_work_doi(work),
                    source=source,
                    bound=False,
                    work_title=_work_title(work),
                )
                for other in authorships:
                    if not isinstance(other, dict) or other is auth:
                        continue
                    _, other_aid, other_name, _ = _authorship_parts(other)
                    if not other_name or other_name.casefold() == (aname or "").casefold():
                        continue
                    rec["coauthors"][other_name] += 1
                _add_topics(rec, _work_topics(work))
                _add_paper(
                    rec,
                    {"title": _work_title(work), "doi": _work_doi(work), "year": _work_year(work)},
                    bound=False,
                    cited=int(work.get("cited_by_count") or 0),
                )
                if source == "coauthor":
                    coauthor_in_work = False
                    for other in authorships:
                        if not isinstance(other, dict) or other is auth:
                            continue
                        _, other_aid, other_name, _ = _authorship_parts(other)
                        if (other_aid and other_aid in coauthor_ids) or (
                            other_name and coauthor_variants and _matches_any_variant(other_name, coauthor_variants)
                        ):
                            coauthor_in_work = True
                            break
                    rec["coauthor_bound"] = True
                    if coauthor_name and coauthor_in_work:
                        _add_evidence(rec, f"与已知合作者「{coauthor_name}」共同署名论文")
                    elif coauthor_name:
                        _add_evidence(rec, f"合作者论文检索命中目标作者署名（合作者：{coauthor_name}）")
                else:
                    _add_evidence(rec, f"按原始署名与机构反查论文命中目标作者署名")

    def link_doi_author_profiles() -> bool:
        # A representative work usually lists only one of a person's profiles.
        # Only expand an unambiguous ORCID corroborated by the author record.
        if len(doi_bound_orcids) != 1 or len(target_orcids) != 1:
            return False
        bound_orcid = next(iter(doi_bound_orcids))
        if any(normalize_orcid(records[aid]["profile"].get("orcid")) != bound_orcid
               for aid in doi_bound_ids):
            return False
        if any("profile_orcid" in records[aid]["sources"] for aid in doi_bound_ids):
            return True
        try:
            profiles = openalex.get_authors_by_orcid(bound_orcid)
        except Exception as exc:
            warn(f"按代表作作者 ORCID 补查档案失败：{_safe_error(exc)}")
            return False
        found = False
        for profile in profiles:
            if (normalize_orcid(profile.get("orcid")) == bound_orcid
                    and _matches_profile_name(profile, variants)):
                add_search_profile(profile, "doi_orcid")
                found = True
        return found

    if name_text and variants and not exact_identity_query:
        search_terms = _select_search_terms(variants)
        if doi_identity_resolved:
            if search_terms and not link_doi_author_profiles():
                collect_author_search(
                    search_terms[0],
                    institution_filter="",
                    max_pages=1,
                    source="name_search",
                    truncation_label="姓名作者检索",
                )
        else:
            # Institution-filtered author search first (all pages before ranking).
            if institution_id:
                for term in search_terms[:2]:
                    found = collect_author_search(
                        term,
                        institution_filter=institution_id,
                        max_pages=MAX_AUTHOR_PAGES,
                        source="institution_search",
                        truncation_label="机构限定作者检索",
                    )
                    if found:
                        break

            # Name-only search: full pagination when no institution; bounded
            # page when institution search already succeeded (to include
            # same-name authors elsewhere for comparison/low-confidence display).
            if institution_id:
                for term in search_terms[:2]:
                    found = collect_author_search(
                        term,
                        institution_filter="",
                        max_pages=MAX_GLOBAL_PAGES_WITH_INSTITUTION,
                        source="name_search",
                        truncation_label="姓名作者检索",
                    )
                    if found:
                        break
            else:
                for term in search_terms[:2]:
                    found = collect_author_search(
                        term,
                        institution_filter="",
                        max_pages=MAX_AUTHOR_PAGES,
                        source="name_search",
                        truncation_label="姓名作者检索",
                    )
                    if found:
                        break

            # Raw author-name + institution works reverse lookup.
            if institution_id:
                primary = _filter_value(search_terms[0])
                if primary:
                    filt = (
                        f"raw_author_name.search:{primary},"
                        f"authorships.institutions.lineage:{institution_id}"
                    )
                    works = fetch_works_pages(
                        filt,
                        max_pages=MAX_REVERSE_WORK_PAGES,
                        label="机构与原始署名论文反查",
                    )
                    bind_works(works, source="raw_works_inst", require_inst=True)

            # Known-coauthor works reverse lookup.
            coauthor_to_search = explicit_coauthors[:1]
            if not coauthor_to_search and not records and profile_coauthors:
                coauthor_to_search = profile_coauthors[:1]
            for coauthor_name in coauthor_to_search:
                coauthor_variants = name_variants(coauthor_name)
                coauthor_ids: list[str] = []
                coauthor_terms = []
                for term in [coauthor_name, *coauthor_variants]:
                    if term and term.casefold() not in {t.casefold() for t in coauthor_terms}:
                        coauthor_terms.append(term)
                last_exc = None
                for term in coauthor_terms[:3]:
                    try:
                        coauthors, _ = openalex.search_authors_page(
                            term, institution_id="", page=1, per_page=10
                        )
                    except Exception as exc:
                        coauthors = []
                        last_exc = exc
                    for profile in coauthors or []:
                        if not _matches_profile_name(profile, coauthor_variants):
                            continue
                        aid = _short_author_id(profile.get("openalex_id") or profile.get("id"))
                        if aid and aid not in coauthor_ids:
                            coauthor_ids.append(aid)
                        if len(coauthor_ids) >= 5:
                            break
                    if coauthor_ids:
                        break
                if last_exc is not None and not coauthor_ids:
                    warn(f"已知合作者「{coauthor_name}」解析失败：{_safe_error(last_exc)}")
                if not coauthor_ids:
                    warn(f"未能解析已知合作者「{coauthor_name}」的 OpenAlex 档案，已跳过合作者论文反查")
                    continue
                primary = _filter_value(search_terms[0])
                filt = f"author.id:{'|'.join(coauthor_ids)}"
                if primary:
                    filt += f",raw_author_name.search:{primary}"
                works = fetch_works_pages(
                    filt,
                    max_pages=MAX_REVERSE_WORK_PAGES,
                    label="已知合作者论文反查",
                )
                bind_works(
                    works,
                    source="coauthor",
                    require_inst=False,
                    coauthor_name=coauthor_name,
                    coauthor_ids=coauthor_ids,
                )

    # ---- Grouping by verifiable ORCID -----------------------------------
    groups = _group_records(records, variants)
    if not groups:
        warn("未找到匹配的作者候选，请补充机构、院系、ORCID、代表作 DOI 或主页简介文本")
        return {"authors": [], "warnings": warnings}

    # ---- Context and scoring --------------------------------------------
    ctx = {
        "query_orcid": query_orcid,
        "query_aid": query_aid,
        "query_raw": query_raw,
        "name_text": name_text,
        "variants": variants,
        "alias": name_text or query_raw,
        "institution_input": institution_input,
        "department_input": department_input,
        "institution": institution,
        "institution_id": institution_id,
        "institution_aliases": institution_aliases,
        "department_aliases": dept_aliases,
        "profile_text": profile_text,
        "profile_facts": profile_facts,
        "profile_target_orcids": profile_text_target_orcids,
        "profile_coauthors": profile_coauthors,
        "explicit_coauthors": explicit_coauthors,
        "target_orcids": target_orcids,
        "profile_institution_mentioned": profile_institution_mentioned,
        "profile_dept_mentioned": profile_dept_mentioned,
        "homepage": homepage,
    }
    explicit_coauthor_variants = {name: name_variants(name) for name in explicit_coauthors}
    profile_coauthor_variants = {name: name_variants(name) for name in profile_coauthors}

    def group_affiliation_texts(grp: dict) -> tuple[list[str], list[str]]:
        profile = grp["profile"]
        rec = grp["record"]
        names: list[str] = []
        _merge_unique(names, profile.get("affiliations") or [])
        if profile.get("affiliation"):
            _merge_unique(names, [profile.get("affiliation")])
        for entry in profile.get("institution_entries") or []:
            if isinstance(entry, dict) and entry.get("name"):
                _merge_unique(names, [entry.get("name")])
        _merge_unique(names, rec.get("raw_institution_names") or [])
        raw_strings = list(rec.get("raw_affiliations") or [])
        return names, raw_strings

    def group_institution_ids(grp: dict) -> set[str]:
        ids = set(grp["profile"].get("institution_ids") or [])
        ids.update(grp["record"].get("raw_institution_ids") or [])
        return {x for x in ids if x}

    def evaluate(grp: dict, *, enriched: bool) -> dict:
        profile = grp["profile"]
        rec = grp["record"]
        evidence: list[str] = list(rec.get("evidence") or [])
        conflicts: list[str] = list(grp.get("conflicts") or []) + list(rec.get("conflicts") or [])

        def add_evidence(text: str) -> None:
            text = _clean_text(text)
            if text and text not in evidence:
                evidence.append(text)

        def add_conflict(text: str) -> None:
            text = _clean_text(text)
            if text and text not in conflicts:
                conflicts.append(text)

        aff_names, raw_strings = group_affiliation_texts(grp)
        all_aff_texts = aff_names + raw_strings
        inst_ids = group_institution_ids(grp)
        has_aff_info = bool(all_aff_texts or inst_ids)
        current_year = date.today().year

        current_entries = profile.get("last_known_institution_entries") or []
        if not current_entries:
            for entry in profile.get("last_known_institutions") or []:
                if isinstance(entry, dict):
                    current_entries.append({
                        "name": _clean_text(entry.get("display_name") or entry.get("name")),
                        "openalex_id": _short_institution_id(entry.get("id") or entry.get("openalex_id")),
                    })
        current_match, current_detail, _ = institution_match_detail(current_entries, [])

        inst_match = False
        inst_detail = ""
        if ctx["institution_id"] and ctx["institution_id"] in inst_ids:
            inst_match = True
            inst_detail = f"OpenAlex 机构 ID {ctx['institution_id']}"
        if not inst_match and ctx["institution_aliases"]:
            for text in all_aff_texts:
                if _any_alias_matches(ctx["institution_aliases"], text):
                    inst_match = True
                    inst_detail = _clean_text(text)[:160]
                    break
        if not inst_match and rec.get("institution_search") and not has_aff_info and ctx["institution_id"]:
            # The profile came from an institution-filtered author search and
            # exposes no affiliation history; count that as weak support only.
            inst_match = True
            inst_detail = f"机构限定作者检索（{ctx['institution_input'] or ctx['institution_id']}）"
        if inst_match:
            add_evidence(f"机构匹配：{inst_detail}")
        if current_match:
            add_evidence(f"当前单位匹配：{current_detail}")

        # Evaluate institution + department jointly inside each bound
        # authorship observation (never across different schools/records).
        observations = list(rec.get("affiliation_observations") or [])
        has_inst_target = bool(ctx["institution_input"] or ctx["institution_id"] or ctx["institution_aliases"])
        joint_match = False
        joint_detail = ""
        isolated_dept_match = False
        isolated_dept_detail = ""
        other_school_dept_detail = ""
        obs_recent_match = False
        obs_recent_joint = False
        consistent_dois: list[str] = []
        for obs in observations:
            if not isinstance(obs, dict):
                continue
            o_insts = obs.get("institution_entries") or []
            o_raws = obs.get("raw_strings") or []
            o_inst, o_inst_detail, _ = institution_match_detail(o_insts, o_raws)
            o_dept, o_dept_detail = department_match_detail(o_raws)
            year = int(obs.get("year") or 0)
            doi = openalex.normalize_doi(obs.get("doi") or "")
            if o_dept:
                if has_inst_target:
                    if o_inst:
                        joint_match = True
                        if not joint_detail:
                            joint_detail = o_dept_detail or o_inst_detail
                    elif not other_school_dept_detail:
                        other_school_dept_detail = o_dept_detail
                else:
                    isolated_dept_match = True
                    if not isolated_dept_detail:
                        isolated_dept_detail = o_dept_detail
            if o_inst:
                if year and year >= current_year - 4:
                    obs_recent_match = True
                    if o_dept:
                        obs_recent_joint = True
                if doi and (not ctx["department_aliases"] or o_dept):
                    if doi not in consistent_dois:
                        consistent_dois.append(doi)

        dept_match = False
        dept_detail = ""
        if ctx["department_aliases"]:
            if has_inst_target:
                dept_match = joint_match
                dept_detail = joint_detail
                if joint_match:
                    add_evidence(f"机构与院系同条署名匹配：{joint_detail}")
                elif other_school_dept_detail:
                    add_conflict(
                        f"院系「{ctx['department_input']}」仅出现在未匹配指定机构的署名中，"
                        f"不能算作目标作者院系：{other_school_dept_detail}"
                    )
            else:
                dept_match = isolated_dept_match
                dept_detail = isolated_dept_detail
        if dept_match:
            add_evidence(f"院系匹配：{dept_detail}")

        dept_explicit_mismatch = False
        if ctx["department_input"] and not dept_match:
            source_texts = [
                text for obs in observations if isinstance(obs, dict)
                for text in (obs.get("raw_strings") or [])
            ] or raw_strings
            if any(
                re.search(r"(?i)college of|school of|department of|faculty of|学院|系|学部", s)
                for s in source_texts
            ):
                dept_explicit_mismatch = True
                sample = _clean_text(source_texts[0])[:140]
                add_conflict(f"代表论文署名院系未匹配「{ctx['department_input']}」：{sample}")

        if obs_recent_match and inst_match:
            add_evidence("近期署名仍与指定机构一致（近五年）")
        if len(consistent_dois) >= 2:
            add_evidence(
                f"多次独立 DOI 署名与指定机构/院系一致（{len(consistent_dois)} 篇）："
                f"{'、'.join(consistent_dois[:3])}"
            )

        current_mismatch = bool(current_entries) and not current_match and bool(ctx["institution_input"])
        if current_mismatch:
            shown = "、".join(
                _clean_text(e.get("name")) for e in current_entries if isinstance(e, dict) and e.get("name")
            )[:180]
            add_conflict(f"档案当前单位未匹配指定机构「{ctx['institution_input']}」：{shown}")

        orcid = grp["orcid"]
        orcid_verified = bool(orcid and orcid in ctx["target_orcids"])
        if orcid_verified:
            if orcid == ctx["query_orcid"]:
                add_evidence(f"ORCID {orcid} 与查询一致")
            elif orcid in ctx["profile_target_orcids"]:
                add_evidence(f"ORCID {orcid} 与公开简介提供的 ORCID 一致")
            else:
                add_evidence(f"ORCID {orcid} 与代表作 DOI 作者 ORCID 一致")

        orcid_conflict = False
        if orcid and ctx["target_orcids"] and orcid not in ctx["target_orcids"]:
            orcid_conflict = True
            add_conflict(
                f"候选 ORCID {orcid} 与查询/简介/代表作提供的 ORCID "
                f"{'、'.join(ctx['target_orcids'])} 不一致"
            )
        elif not orcid and ctx["target_orcids"] and not (query_aid and query_aid in grp["author_ids"]):
            # Missing ORCID is only a weak clue, not a contradiction.
            pass

        if ctx["query_aid"] and ctx["query_aid"] in grp["author_ids"]:
            add_evidence(f"OpenAlex 作者 ID {ctx['query_aid']} 精确匹配查询")

        if len(grp["author_ids"]) > 1:
            add_evidence(
                f"同一 ORCID {orcid} 合并 {len(grp['author_ids'])} 个 OpenAlex 档案："
                f"{'、'.join(grp['author_ids'])}"
            )

        # DOI binding / conflict.
        bound_here = [a for a in grp["author_ids"] if a in doi_bound_ids]
        doi_bound = bool(bound_here)
        if doi_bound:
            bound_dois: list[str] = []
            for aid in bound_here:
                for doi in doi_bound_dois.get(aid) or []:
                    if doi not in bound_dois:
                        bound_dois.append(doi)
            if bound_dois:
                add_evidence(f"代表作 DOI {'、'.join(bound_dois[:2])} 的作者署名与候选一致")
        doi_conflict = False
        if doi_bound_ids and not bound_here:
            other_ids = sorted(doi_bound_ids)[:3]
            doi_conflict = True
            other_dois = []
            for aid in other_ids:
                for doi in doi_bound_dois.get(aid) or []:
                    if doi not in other_dois:
                        other_dois.append(doi)
            add_conflict(
                f"代表作 DOI {'、'.join(other_dois[:2]) or ''} 对应的作者 OpenAlex ID 为 "
                f"{'、'.join(other_ids)}，与当前候选 {'、'.join(grp['author_ids'])} 不一致"
            )

        identity_tied = bool(
            orcid_verified or doi_bound
            or (ctx["query_aid"] and ctx["query_aid"] in grp["author_ids"])
            or rec.get("profile_orcid") or rec.get("profile_doi")
        )

        # Coauthor matches (explicit data.coauthor or profile text coauthors).
        coauthors_found = rec.get("coauthors") or Counter()
        coauthor_matches: list[str] = []
        for name, c_variants in explicit_coauthor_variants.items():
            if any(_matches_any_variant(other, c_variants) for other in coauthors_found):
                coauthor_matches.append(name)
        if coauthor_matches:
            add_evidence(f"与已知合作者「{'、'.join(coauthor_matches[:2])}」共同署名")
        profile_coauthor_matches: list[str] = []
        for name, c_variants in profile_coauthor_variants.items():
            if any(_matches_any_variant(other, c_variants) for other in coauthors_found):
                profile_coauthor_matches.append(name)
        if profile_coauthor_matches:
            add_evidence(f"公开简介所列合作者与候选论文合作者一致：{'、'.join(profile_coauthor_matches[:2])}")

        # Profile text clues.
        if ctx["profile_facts"]["name_mentioned"]:
            add_evidence("公开简介文本提及输入姓名")
        if ctx["profile_institution_mentioned"] and inst_match:
            add_evidence("公开简介文本提及指定机构")
        if ctx["profile_dept_mentioned"] and dept_match:
            add_evidence("公开简介文本提及指定院系")

        # Institution / department mismatch clues.
        institution_mismatch = False
        if ctx["institution_input"] and not inst_match:
            if has_aff_info:
                institution_mismatch = True
                shown = "；".join(all_aff_texts[:2])[:180]
                add_conflict(f"候选机构信息未匹配指定机构「{ctx['institution_input']}」：{shown}")
            else:
                add_conflict(f"档案缺少机构信息，无法核对指定机构「{ctx['institution_input']}」")

        # Name matching evidence (all groups passed name filtering except ID/ORCID paths).
        profile_name = _clean_text(profile.get("name"))
        if profile_name and ctx["alias"]:
            add_evidence(f"姓名匹配：{profile_name}（输入：{ctx['alias']}）")

        topics = list(rec.get("topics") or [])
        _merge_unique(topics, profile.get("topics") or [])
        if identity_tied:
            _merge_unique(topics, ctx["profile_facts"].get("topics") or [])
        if topics:
            add_evidence(f"研究主题：{'、'.join(topics[:5])}")

        papers = rec.get("papers") or []
        if papers:
            ordered_papers = sorted(
                papers,
                key=lambda p: (
                    0 if p.get("_bound") else 1,
                    -int(p.get("_cited") or 0),
                    -int(p.get("year") or 0),
                ),
            )
            top_paper = ordered_papers[0]
            if top_paper.get("title"):
                year = int(top_paper.get("year") or 0)
                cited = int(top_paper.get("_cited") or 0)
                suffix = []
                if year:
                    suffix.append(str(year))
                if cited:
                    suffix.append(f"被引 {cited}")
                detail = f"（{'，'.join(suffix)}）" if suffix else ""
                add_evidence(f"代表论文：{top_paper['title'][:120]}{detail}")
        if coauthors_found:
            frequent = [
                (name, count) for name, count in coauthors_found.most_common(6)
                if name and count > 0 and not any(
                    _person_names_match(name, own)
                    for own in [profile.get("name") or "", ctx["alias"]]
                )
            ][:3]
            if frequent:
                add_evidence(
                    "署名合作者频率：" + "、".join(f"{name}（{count} 篇）" for name, count in frequent)
                )

        # ---- Score (works_count never dominates identity signals) -------
        score = 0.0
        if ctx["query_aid"] and ctx["query_aid"] in grp["author_ids"]:
            score += 100
        if ctx["query_orcid"] and orcid == ctx["query_orcid"]:
            score += 100
        if inst_match:
            score += 55
        elif ctx["institution_input"]:
            score -= 40
        if current_match:
            score += 20
        elif current_mismatch:
            score -= 12
        if joint_match:
            score += 35
        if dept_match:
            score += 30
        elif dept_explicit_mismatch:
            score -= 15
        if obs_recent_match and inst_match:
            score += 10
        if obs_recent_joint:
            score += 6
        if len(consistent_dois) >= 2:
            score += min(24, 8 * (len(consistent_dois) - 1))
        elif len(consistent_dois) == 1 and not doi_bound:
            score += 3
        if orcid_verified:
            score += 50
        if orcid_conflict:
            score -= 90
        if doi_bound:
            score += 70
        if doi_conflict:
            score -= 80
        if coauthor_matches:
            score += 18
        if rec.get("coauthor_bound"):
            score += 12
        if profile_coauthor_matches and identity_tied:
            score += 10
        if ctx["profile_institution_mentioned"] and inst_match:
            score += 8
        if ctx["profile_dept_mentioned"] and dept_match:
            score += 8
        if ctx["profile_facts"]["name_mentioned"]:
            score += 3
        if grp.get("same_orcid_name_conflict"):
            score -= 60
        # Merged ORCID profile count is informational only, never a ranking
        # bonus: many merged profiles must not hide the actual person.
        if profile.get("display_name_alternatives") and variants:
            if any(_matches_any_variant(alt, variants) for alt in profile.get("display_name_alternatives") or []):
                score += 2

        # ---- Confidence --------------------------------------------------
        if grp.get("same_orcid_name_conflict") or orcid_conflict or doi_conflict:
            confidence = "conflict"
        elif orcid_verified or doi_bound or (ctx["query_aid"] and ctx["query_aid"] in grp["author_ids"]):
            if ctx["institution_input"] and not inst_match and has_aff_info:
                confidence = "conflict"
                institution_mismatch = True
            elif ctx["department_input"] and dept_explicit_mismatch:
                confidence = "medium"
            else:
                confidence = "high"
                if ctx["institution_input"] and not inst_match and not has_aff_info:
                    add_evidence("档案缺少机构信息，无法核对指定机构")
        elif inst_match and not dept_explicit_mismatch:
            confidence = "medium"
        elif coauthor_matches and inst_match:
            confidence = "medium"
        else:
            confidence = "low"

        if confidence == "high":
            add_evidence("存在独立身份证据（ORCID / 作者 ID / 代表作 DOI），仍请核对作者卡后选择")
        elif confidence == "medium":
            add_evidence("同名且机构匹配，但缺少独立 ORCID、作者 ID 或代表作交叉证据，需人工确认")
        elif confidence == "low":
            add_evidence("证据不足或机构未匹配，需人工核验")
        else:
            add_evidence("存在冲突线索，请人工核验，系统未静默合并冲突身份")

        # Personal profile clues (email/homepage/coauthors/topics) are only
        # attached when this candidate is tied by independent identity
        # evidence (ORCID / author ID / representative DOI), never to an
        # unrelated same-name candidate.
        if identity_tied:
            if ctx["profile_facts"].get("primary_email"):
                add_evidence(f"公开简介提供邮箱：{ctx['profile_facts']['primary_email']}")
            if ctx["profile_facts"].get("coauthors"):
                add_evidence(
                    f"公开简介列出合作者：{'、'.join(ctx['profile_facts']['coauthors'][:4])}"
                )
            if ctx["profile_facts"].get("topics"):
                add_evidence(
                    f"公开简介研究方向：{'、'.join(ctx['profile_facts']['topics'][:4])}"
                )
            if ctx["homepage"]:
                add_evidence(f"用户提供主页链接（未自动抓取）：{ctx['homepage']}")

        # Dedupe
        evidence = list(dict.fromkeys(x for x in evidence if x))
        conflicts = list(dict.fromkeys(x for x in conflicts if x))
        return {
            "score": score,
            "confidence": confidence,
            "evidence": evidence,
            "conflicts": conflicts,
            "inst_match": inst_match,
            "dept_match": dept_match,
            "orcid": orcid,
            "topics": topics,
            "papers": papers,
            "coauthors": coauthors_found,
            "institution_mismatch": institution_mismatch,
            "profile_identity_tied": identity_tied,
            "joint_match": joint_match,
            "recent_match": obs_recent_match,
            "consistent_doi_count": len(consistent_dois),
        }

    # Preliminary ranking chooses bounded enrichment candidates.  Raw search
    # order is the tie-break (works_count never jumps ahead of identity order).
    prelim = [(evaluate(grp, enriched=False)["score"], grp["order"], grp) for grp in groups]
    prelim.sort(key=lambda item: (-item[0], item[1], -int(item[2]["profile"].get("works_count") or 0)))
    ordered_groups = [item[2] for item in prelim]

    # ---- Bounded batch enrichment of top candidates ---------------------
    selected = ordered_groups[:ENRICH_LIMIT]
    if len(ordered_groups) > ENRICH_LIMIT:
        warn(
            f"候选较多，仅对证据靠前的 {ENRICH_LIMIT} 个候选补取代表论文以控制请求量，"
            "其余候选保留检索与机构信息"
        )
    aid_to_group: dict[str, dict] = {}
    for grp in selected:
        for aid in grp["author_ids"]:
            aid_to_group[aid] = grp
    all_ids = list(aid_to_group)
    for start in range(0, len(all_ids), ENRICH_BATCH_SIZE):
        batch = all_ids[start:start + ENRICH_BATCH_SIZE]
        try:
            works, meta = openalex.get_works_raw_by_author_ids(
                batch, per_page=ENRICH_PER_PAGE, page=1, sort="cited_by_count:desc"
            )
        except Exception as exc:
            warn(f"候选代表论文批量补取失败：{_safe_error(exc)}")
            continue
        if meta.get("has_more"):
            warn(
                f"候选代表论文每批仅补取前 {ENRICH_PER_PAGE} 篇，部分候选的代表论文可能不完整"
            )
        for work in works or []:
            if not isinstance(work, dict):
                continue
            authorships = work.get("authorships") if isinstance(work.get("authorships"), list) else []
            for auth in authorships:
                if not isinstance(auth, dict):
                    continue
                _, aid, aname, _ = _authorship_parts(auth)
                grp = aid_to_group.get(aid or "")
                if grp is None:
                    continue
                rec = grp["record"]
                insts, raws = _authorship_affiliations(auth)
                _record_affiliations(rec, insts, raws)
                _record_affiliation_observation(
                    rec,
                    insts,
                    raws,
                    year=_work_year(work),
                    doi=_work_doi(work),
                    source="enrichment",
                    bound=False,
                    work_title=_work_title(work),
                )
                for other in authorships:
                    if not isinstance(other, dict) or other is auth:
                        continue
                    _, _, other_name, _ = _authorship_parts(other)
                    if other_name and other_name.casefold() != (aname or "").casefold():
                        rec["coauthors"][other_name] += 1
                _add_topics(rec, _work_topics(work))
                _add_paper(
                    rec,
                    {"title": _work_title(work), "doi": _work_doi(work), "year": _work_year(work)},
                    bound=False,
                    cited=int(work.get("cited_by_count") or 0),
                )

    # ---- Final evaluation, sort and truncate ----------------------------
    evaluations: dict[int, dict] = {}
    final_rows: list[tuple[float, int, int, dict]] = []
    for grp in ordered_groups:
        evaluation = evaluate(grp, enriched=True)
        evaluations[id(grp)] = evaluation
        final_rows.append((
            -evaluation["score"],
            grp["order"],
            -int(grp["profile"].get("works_count") or 0),
            grp,
        ))
    final_rows.sort(key=lambda row: (row[0], row[1], row[2]))

    try:
        limit = int(data.get("limit") or DEFAULT_RESULT_LIMIT)
    except (TypeError, ValueError):
        limit = DEFAULT_RESULT_LIMIT
    limit = max(1, min(limit, MAX_RESULT_LIMIT))

    if len(final_rows) > limit:
        warn(
            f"共匹配 {len(final_rows)} 个候选，按证据排序后仅显示前 {limit} 个；"
            "可补充机构、院系、ORCID 或代表作 DOI 缩小范围"
        )

    if ctx["institution_input"] and institution is None:
        # Already warned during resolution; keep existing warning only.
        pass

    authors_out: list[dict] = []
    for _, _, _, grp in final_rows[:limit]:
        ev = evaluations[id(grp)]
        profile = grp["profile"]
        rec = grp["record"]
        primary = grp["primary_id"]
        # Affiliations: historical institutions + raw institution names.
        affiliations: list[str] = []
        _merge_unique(affiliations, profile.get("affiliations") or [])
        if profile.get("affiliation"):
            _merge_unique(affiliations, [profile.get("affiliation")])
        for entry in profile.get("institution_entries") or []:
            if isinstance(entry, dict) and entry.get("name"):
                _merge_unique(affiliations, [entry.get("name")])
        _merge_unique(affiliations, rec.get("raw_institution_names") or [])
        _merge_unique(affiliations, rec.get("raw_affiliations") or [])
        affiliation = _clean_text(profile.get("affiliation")) or (affiliations[0] if affiliations else "")

        # Representative papers: bound DOI papers first, then most cited.
        papers_sorted = sorted(
            ev["papers"],
            key=lambda p: (
                0 if p.get("_bound") else 1,
                -int(p.get("_cited") or 0),
                -int(p.get("year") or 0),
            ),
        )
        papers_out: list[dict] = []
        seen_paper: set[str] = set()
        for paper in papers_sorted:
            key = paper.get("doi") or (paper.get("title") or "").casefold()
            if not key or key in seen_paper:
                continue
            seen_paper.add(key)
            papers_out.append({
                "title": paper.get("title") or "",
                "doi": paper.get("doi") or "",
                "year": int(paper.get("year") or 0),
            })
            if len(papers_out) >= 5:
                break

        # Coauthors: work coauthors by frequency, plus user-provided clues.
        coauthor_names: list[str] = []
        for name, _count in ev["coauthors"].most_common(20):
            name = _clean_text(name)
            if not name or any(_person_names_match(name, own) for own in [profile.get("name") or "", ctx["alias"]]):
                continue
            if name not in coauthor_names:
                coauthor_names.append(name)
        for name in (
            ctx["profile_coauthors"] if ev.get("profile_identity_tied") else []
        ) + ctx["explicit_coauthors"]:
            if name and name not in coauthor_names:
                coauthor_names.append(name)
        coauthor_names = coauthor_names[:15]

        topics = list(ev["topics"])[:10]
        # Candidate's own institution/department when they can be determined;
        # for a matched target, prefer the user-facing query wording.
        own_institution = ""
        for entry in profile.get("institution_entries") or []:
            if not isinstance(entry, dict):
                continue
            entry_name = _clean_text(entry.get("name"))
            entry_id = entry.get("openalex_id") or ""
            if not entry_name:
                continue
            if ctx["institution_id"] and entry_id == ctx["institution_id"]:
                own_institution = entry_name
                break
            if ctx["institution_aliases"] and _any_alias_matches(ctx["institution_aliases"], entry_name):
                own_institution = entry_name
                break
            if not own_institution:
                own_institution = entry_name
        if ev["inst_match"]:
            candidate_institution = (
                ctx["institution_input"]
                or (institution["name"] if institution else "")
                or own_institution
            )
        else:
            candidate_institution = own_institution or ""
        candidate_department = ctx["department_input"] if ev["dept_match"] else ""
        candidate = {
            "id": primary,
            "name": _clean_text(profile.get("name")),
            "author_ids": list(grp["author_ids"]),
            "orcid": ev["orcid"] or "",
            "affiliation": affiliation,
            "affiliations": affiliations[:100],
            "works_count": int(profile.get("works_count") or 0),
            "confidence": ev["confidence"],
            "evidence": ev["evidence"][:24],
            "conflicts": ev["conflicts"][:12],
            "papers": papers_out,
            "coauthors": coauthor_names,
            "alias": ctx["alias"],
            "institution": candidate_institution,
            "department": candidate_department,
            "homepage": homepage if ev.get("profile_identity_tied") else "",
            "raw_affiliations": list(rec.get("raw_affiliations") or [])[:20],
            "topics": topics,
        }
        authors_out.append(candidate)

    if len(final_rows) == 0 and not authors_out:
        warn("未找到匹配的作者候选，请补充机构、院系、ORCID、代表作 DOI 或主页简介文本")
    if (
        not institution_input
        and len(authors_out) > 1
        and not any(c["confidence"] == "high" for c in authors_out)
    ):
        warn("未提供机构或独立身份证据，存在多个同名候选；请补充机构、院系、ORCID、代表作 DOI 或主页简介文本后人工确认")

    return {"authors": authors_out, "warnings": warnings}


def discover(data: dict, config: dict) -> dict:
    """Discover OpenAlex author candidates with evidence and warnings."""
    return _discover_internal(data, config)
