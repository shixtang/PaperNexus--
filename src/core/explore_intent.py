"""Turn a research question into a reusable English search and local screening rules."""

import json
import re
import unicodedata
from datetime import date

from core import explore_ai
from utils.explore_ranks import annotate, ranks, scu_ranks

PROMPT = """将中文科研文献需求转换为英文数据库检索计划。只输出紧凑的 json 对象，不回答问题，不提供论文。
用户明确消歧时按指定语义生成短语，不能单独使用多义词。例如智能体用 AI agent、agentic、LLM agent 等，不单用 agent。示例论文可作为一路检索式，勿将其特有方法或名称设为所有论文必须满足的条件。
字段示例（仅演示格式，勿照搬）：
{"queries":["metal organic framework carbon capture","MOF CO2 adsorption"],
"concepts":[{"label":"金属有机框架","terms":["metal organic framework","MOF","MOFs"]},
{"label":"二氧化碳","terms":["carbon dioxide","CO2"]}],"exclude":[],
"year_from":0,"year_to":0,"type":"","cas":[],"jcr":[],"scu":[],"top":false,"limit":0,"note":""}
queries 给出 2 到 3 条简短互补的英文检索式，仅英文专业术语、缩写和化学式，不用布尔语法、年份、期刊等级：
- 第 1 条必须是高召回「核心主干式」（2–4 个最通用核心词：研究对象最简核心词根 + 核心现象/问题词，去掉可替换的形态/载体后缀如 resin、material、composite、film、system 等，使写 network/polymer/nanocrystal 等不同变体的论文都能命中，必要时加 1 个通用方法词）；
- 第 2–3 条为互补分支式（每条 3–5 个核心词），每条均须保留核心研究对象词根，可搭配不同形态变体、机理、方法或典型子分支；
- 严禁把多个并列或互斥的具体物质/子场景写在同一条检索式里（搜索引擎默认按 AND 匹配，如勿在同一条写 moisture gas 或 CO2 CH4，应拆到不同检索式或交由第 1 条主干式泛化召回）；
- 勿把中文泛修饰词生硬直译为英文非惯用词（如“微观”勿单译为 micro，“高效/高质量”勿写入检索式）。
concepts 只放用户明确要求同时具备的核心概念（通常 1–2 组，最多 5 组），组间 AND，组内 OR；不要把可选方法、泛尺度修饰词或推测的子类拆成额外必选概念组，避免多组 AND 叠加误杀。每组用中文 label，terms 必须先给出最基础通用的英文核心词（除非明显多义需消歧，如单用 agent），再补充英文全称、常用缩写、同义词和常用短语（最多 8 个），避免只写长复合短语而漏掉基础词。exclude 仅放明确排除的英文术语，最多 12 个。
只对明确指定的条件取值。年份按给出的当前日期算，近三年含当年。type 限 article/review/空。不要综述时用 article 并将 review 放入 exclude。
cas 为中科院分区数字数组，jcr 为 Q1-Q4 数组，scu 为川大 A,A-,B,C,D,E 数组，以上或更好要展开所有符合的等级，top 为中科院 TOP 布尔值。limit 仅在指定篇数时填写 1-1000。
未要求的条件使用示例中的空值。无法用以上条件验证的要求写在中文 note 提醒人工核对。
需求较宽泛或未限定具体子对象时，不要自行窄化为单一分支，也不要把多个并列子分支堆进同一条检索式；用第 1 条主干式保召回，其余检索式分别探索互补方向，并在 note 中提示可按需细化。"""


def plan(config, query, *, guidance=""):
    text = explore_ai._complete(
        config,
        PROMPT + ("\n" + guidance if guidance else "")
        + "\n最终只返回示例结构的一个 JSON 对象。不同分支合并为最多 3 条 queries（第 1 条为 2–4 词高召回主干式，不混写并列子对象），"
          "concepts 精简为核心必选组且每组含基础词（最多 8 个 terms），可选子类、机理和方法不单独列为必选概念。"
          "“高质量”本身不限定分区，未指定的条件不要填 null。",
        {"request": query, "today": date.today().isoformat()},
        limit=8192,
        search_plan=True,
    )
    return _parse_plan(text, explore_ai.model_name(config))


def _parse_plan(text, model):
    """Accept harmless formatting differences without relaxing explicit filters."""
    def invalid(field, reason):
        raise ValueError(f"英文检索计划无效，{field} {reason}。请点击「更新检索」重新生成。")

    # Only accept a single complete object. Never combine competing plans.
    body = text.strip().lstrip("\ufeff").strip()
    if not body.startswith(("{", "[")):
        start, end = body.find("{"), body.rfind("}")
        if start >= 0 and end > start and "[" not in body[:start]:
            body = body[start:end + 1]
    elif body.startswith("{"):
        body = body[:body.rfind("}") + 1]
    try:
        raw = json.loads(body)
    except (ValueError, RecursionError):
        invalid("JSON", "不是完整的单个对象")
    if not isinstance(raw, dict):
        invalid("JSON", "应为一个对象")

    notices = []

    def terms(values, field, cap, *, trim=False):
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            invalid(field, "应为英文短语列表")
        clean = []
        for word in values:
            if not isinstance(word, str):
                invalid(field, "包含非文本值")
            word = word.strip()
            if not word:
                continue
            if (len(word) > 180 or not re.search("[a-zA-Z]", word)
                    or re.search(r"[\u3400-\u9fff\x00-\x1f]|://", word)):
                invalid(field, "须为 180 字符以内的单行英文短语，不能包含网址或中文")
            if word not in clean:
                clean.append(word)
        if len(clean) > cap:
            if not trim:
                invalid(field, f"超过 {cap} 个，无法保留全部排除条件")
            notices.append(f"{field} 已去重并保留前 {cap} 项。")
        return clean[:cap]

    queries = terms(raw.get("queries"), "queries", 3, trim=True)
    if not queries:
        invalid("queries", "缺少有效的英文检索式")
    groups = raw.get("concepts")
    if not isinstance(groups, list) or not 1 <= len(groups) <= 5:
        invalid("concepts", "应包含 1 至 5 组必选概念")
    result = dict(queries=queries, concepts=[], model=model)
    for index, group in enumerate(groups, 1):
        field = f"concepts 第 {index} 组"
        if not isinstance(group, dict):
            invalid(field, "应包含 label 和 terms")
        words = terms(group.get("terms"), field + " terms", 8, trim=True)
        if not words:
            invalid(field + " terms", "缺少英文术语")
        label = group.get("label") or words[0]
        if not isinstance(label, str):
            invalid(field + " label", "应为文本")
        result["concepts"].append(dict(label=label.strip()[:50] or words[0], terms=words))
    exclude = raw.get("exclude")
    result["exclude"] = terms([] if exclude is None else exclude, "exclude", 12)
    for key, allowed in (("cas", {"1", "2", "3", "4"}),
                         ("jcr", {"Q1", "Q2", "Q3", "Q4"}),
                         ("scu", {"A", "A-", "B", "C", "D", "E"})):
        values = raw.get(key)
        if values is None or values == "":
            values = []
        if not isinstance(values, list):
            values = [values]
        values = [str(v).strip().upper() for v in values]
        if not set(values) <= allowed:
            invalid(key, "包含无法识别的分区或等级")
        result[key] = list(dict.fromkeys(values))
    kind = str(raw.get("type") or "").strip().lower()
    if kind not in ("", "review", "article"):
        invalid("type", "应为 article、review 或空值")
    result["type"] = kind
    top = raw.get("top")
    if isinstance(top, str) and top.strip().lower() in ("true", "false", ""):
        top = top.strip().lower() == "true"
    if top is not None and type(top) is not bool:
        invalid("top", "应为布尔值")
    result["top"] = bool(top)
    for key in ("year_from", "year_to", "limit"):
        value = raw.get(key)
        if value is None or value == "":
            value = 0
        if not re.fullmatch(r"[0-9]{1,5}", str(value).strip()):
            invalid(key, "应为整数")
        number = int(value)
        if number and not (1 <= number <= 100000 if key == "limit" else 1000 <= number <= 2100):
            invalid(key, "超出允许范围")
        result[key] = number
    result["note"] = ("".join(notices) + str(raw.get("note") or ""))[:300]
    return result


def _concept_backbone(concepts):
    """Build a minimal cross-domain backbone query from the primary base term of each
    concept group (2-3 groups), preserving multi-word disambiguated terms like 'AI agent'
    when no standalone single-word term exists in that group."""
    if not isinstance(concepts, list) or not (2 <= len(concepts) <= 3):
        return ""
    picked, seen = [], set()
    for group in concepts:
        terms = [str(t or "").strip() for t in (group.get("terms") or []) if str(t or "").strip()]
        if not terms:
            continue
        singles = [t for t in terms if len(t.split()) == 1 and len(t) >= 2]
        choice = singles[0] if singles else min(terms, key=lambda t: (len(t.split()), len(t)))
        low = choice.lower()
        if low not in seen:
            seen.add(low)
            picked.append(choice)
    if len(picked) < 2:
        return ""
    backbone = " ".join(picked)
    return backbone if len(backbone.split()) <= 5 else ""


def _relax_query_by_concepts(query, concepts):
    """Replace the primary subject concept's longer multi-word variant (e.g. 'epoxy resin',
    'perovskite solar cell') with its explicit standalone base word (e.g. 'epoxy', 'perovskite'),
    preserving phenomenon/mechanism modifiers like 'defect passivation' or 'molecular dynamics'.
    Disambiguated groups without a single-word base term (e.g. 'AI agent') are never altered."""
    relaxed = str(query or "").strip()
    if not relaxed or not isinstance(concepts, list) or not concepts:
        return relaxed
    group = concepts[0]
    terms = [str(t or "").strip() for t in (group.get("terms") or []) if str(t or "").strip()]
    singles = [t for t in terms if len(t.split()) == 1 and len(t) >= 3]
    if not singles:
        return relaxed
    base = singles[0]
    base_low = base.lower()
    phrases = sorted(
        (t for t in terms if len(t.split()) >= 2 and base_low in norm(t).split()),
        key=len,
        reverse=True,
    )
    for phrase in phrases:
        relaxed = re.sub(
            r"\b" + re.escape(phrase) + r"s?\b",
            base,
            relaxed,
            flags=re.I,
        )
    return " ".join(relaxed.split())


def prepare(params, rule):
    for k in ("year_from", "year_to", "type", "limit"):
        if rule[k] and (not params[k] or k == "limit" and params[k] in (0, 50)):
            params[k] = rule[k]
        rule[k] = params[k]
    if params["year_to"] and params["year_from"] > params["year_to"]:
        raise ValueError("起始年份晚于截止年份，请调整条件。")
    search_limit = int(params.get("limit") or 0)
    if search_limit > 0:
        # 保留充足候选供概念筛选（不截断在旧的 200/1000 硬上限）
        cap = 1000 if params.get("deep") is True else max(200, search_limit * 2)
    else:
        cap = 0
    concepts = rule.get("concepts") or []
    base_queries = list(rule["queries"])
    expanded = []
    seen_norm = set()

    def _add_query(q):
        q = " ".join(str(q or "").split()).strip()
        key = norm(q)
        if q and key and key not in seen_norm:
            seen_norm.add(key)
            expanded.append(q)

    # Ensure a minimal suffix-free backbone query derived strictly from concepts exists
    # so papers using alternative material/form nouns (network/polymer/film) are not missed.
    backbone = _concept_backbone(concepts)
    if backbone:
        bb_toks = set(norm(backbone).split())
        if not any(set(norm(q).split()) <= bb_toks for q in base_queries):
            _add_query(backbone)
    for q in base_queries:
        _add_query(_relax_query_by_concepts(q, concepts))
    for q in base_queries:
        _add_query(q)
    # Keep at most 4 queries (1 minimal backbone + up to 3 branches) to bound latency.
    final_queries = expanded[:4] if expanded else base_queries
    params.update(
        mode="keyword",
        keywords=final_queries[0],
        extra_queries=final_queries[1:],
        limit=cap,
    )


def norm(text):
    return re.sub(
        r"[\W_]+", " ", unicodedata.normalize("NFKC", text or "").casefold()
    ).strip()


def _token_regex(word):
    if len(word) > 2 and word.endswith("y") and word[-2] not in "aeiou":
        return re.escape(word[:-1]) + r"(?:y|ies)"
    if len(word) > 2 and word[-1].isalpha():
        return re.escape(word) + r"s?"
    return re.escape(word)


def match(text, term):
    word = norm(term)
    if not word:
        return False
    parts = word.split()
    pattern = r"\b" + r"\s+".join(_token_regex(p) for p in parts) + r"\b"
    return bool(re.search(pattern, text))


def _match_concept_term(raw_text, norm_text, term):
    """Match a concept term strictly first, then fall back to close same-sentence
    co-occurrence (<=8 words) for multi-word descriptive phrases (>=4-char tokens)
    so phrasing like 'Mechanism Study of Water Diffusion' still matches
    'diffusion mechanism' without loosening short-acronym disambiguation like 'AI agent'."""
    if match(norm_text, term):
        return True
    parts = norm(term).split()
    if not (2 <= len(parts) <= 4) or any(len(p) < 4 for p in parts):
        return False
    compiled = [re.compile(r"^" + _token_regex(p) + r"$") for p in parts]
    for sentence in re.split(r"[.!?;。！？；\n]+", raw_text or ""):
        tokens = norm(sentence).split()
        if len(tokens) < len(parts):
            continue
        positions = []
        ok = True
        for rx in compiled:
            idxs = [i for i, tok in enumerate(tokens) if rx.match(tok)]
            if not idxs:
                ok = False
                break
            positions.append(idxs)
        if not ok:
            continue
        # Check if there is a choice of one occurrence per token within an 8-word window.
        for start in positions[0]:
            lo, hi = start, start
            possible = True
            for idxs in positions[1:]:
                nearest = min(idxs, key=lambda i: abs(i - start))
                lo, hi = min(lo, nearest), max(hi, nearest)
                if hi - lo >= 8:
                    possible = False
                    break
            if possible:
                return True
    return False


def metadata_filter(papers, rule, path):
    """Enforce explicit journal-rank and exclusion metadata without concept screening."""
    path = path or "."
    index, scu = ranks(path), scu_ranks(path)
    if (
        rule.get("scu")
        and not scu
        or (rule.get("cas") or rule.get("jcr") or rule.get("top"))
        and not index
    ):
        raise ValueError("所需期刊分级目录未加载，请检查本地缓存。")
    kept = []
    for p in papers:
        journal = {"journal": p.get("journal")}
        annotate(journal, index, {}, scu)
        if (
            any(
                rule.get(k)
                and str(journal.get(field)) not in {str(v) for v in rule[k]}
                for k, field in (
                    ("cas", "cas_zone"),
                    ("jcr", "jcr"),
                    ("scu", "scu_grade"),
                )
            )
            or rule.get("top")
            and not journal.get("cas_top")
        ):
            continue
        title, abstract = norm(p.get("title")), norm(p.get("abstract"))
        if any(match(title, t) or match(abstract, t) for t in rule.get("exclude", [])):
            continue
        kept.append(p)
    return kept


def screen(result, rule, path):
    index, scu = ranks(path), scu_ranks(path)
    warnings = result.setdefault("warnings", [])
    if rule["note"]:
        warnings.append(rule["note"])
    if (
        rule["scu"]
        and not scu
        or (rule["cas"] or rule["jcr"] or rule["top"])
        and not index
    ):
        raise ValueError("所需期刊分级目录未加载，请检查本地缓存。")
    kept = []
    incomplete = 0
    for p in result["papers"]:
        journal = {"journal": p.get("journal")}
        annotate(journal, index, {}, scu)
        if (
            any(
                rule[k] and str(journal.get(field)) not in rule[k]
                for k, field in (
                    ("cas", "cas_zone"),
                    ("jcr", "jcr"),
                    ("scu", "scu_grade"),
                )
            )
            or rule["top"]
            and not journal.get("cas_top")
        ):
            continue
        raw_title, raw_abstract = p.get("title") or "", p.get("abstract") or ""
        title, abstract = norm(raw_title), norm(raw_abstract)
        if any(match(title, t) or match(abstract, t) for t in rule["exclude"]):
            continue
        hits = []
        for group in rule["concepts"]:
            found = next(
                (
                    f"{group['label']}（{where} · {t}）"
                    for where, raw_txt, norm_txt in (
                        ("标题", raw_title, title),
                        ("摘要", raw_abstract, abstract),
                    )
                    for t in group["terms"]
                    if _match_concept_term(raw_txt, norm_txt, t)
                ),
                None,
            )
            if found:
                hits.append(found)
        if len(hits) == len(rule["concepts"]):
            p["reason"] = "、".join(hits)
            kept.append(p)
        elif not abstract:
            incomplete += 1
    if incomplete:
        warnings.append(
            f"{incomplete} 篇候选缺少摘要且标题未命中全部概念，未纳入结果。"
        )
    out_limit = int(rule.get("limit") or 0)
    result.update(papers=kept[:out_limit] if out_limit > 0 else kept, intent=rule, matched=len(kept))
