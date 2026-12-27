"""Turn a research question into a reusable English search and local screening rules."""

import json
import re
import unicodedata
from datetime import date

from core import explore_ai
from utils.explore_ranks import resolver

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


ADAPTIVE_PROMPT = """
在以上字段之外，自适应探索计划还必须输出（最终只返回单个完整 JSON 对象，不要输出解释或第二个候选对象）：
"criteria":[{"label":"中文判据","kind":"must|prefer|exclude","terms":["英文匹配词组"]}],
"hard_exclude":[],
"author_name":"","institution":"","role":"any"
- 主题型自适应计划必须给出非空且有意义的 criteria：至少一条包含明确的 label 或 terms，覆盖研究设计/方法、关键研究结果、作者角色或主要贡献，并明确区分主要贡献与附带提及；不得返回空 criteria 或占位判据。
- 判据优先使用正向、可核验的必须证据（如“主要贡献是计算筛选”“研究采用……设计”），避免双重否定（如“不是不包含……”）或含糊措辞。
- 只有明确的二选一、任选其一条件才给这些 must 同一个 any_of 字符串组名。跨论文综述的各独立方向作为 prefer，不能要求每篇同时满足全部方向。
- “优先近年”是排序偏好，不设起止年份。仅在用户明确限制年份时填入硬范围。
- must 仅用于用户明确要求必须具备的核心条件；prefer 用于倾向性/加分条件；exclude 用于用户明确排除的内容，由模型结合语境逐条核验，不能当作关键词黑名单。
- 如果用户说“只有 X 除外”而同时要求 Y，则必须把 Y 设为 must；X 只能作为需要语境核验的排除判据，不能把 X 当成字面关键词黑名单，也不要因此省略 Y 的 must 判据。
- 不要把可选方法、推测的子分支或宽泛问题的某一种路线写成 must；不要擅自限定期刊分区。
- 每条判据区分核心贡献与附带提及：只有方法名出现、缺少实际贡献证据时应留待核验。
- exclude 与 hard_exclude 必须是空数组 []，不要生成关键词排除列表；硬排除词只能由用户在预览界面手动填写。
author_name 仅在用户明确指定作者/课题组负责人时填写（保留常用英文名或拼音，不加机构），否则留空字符串。
institution 填写用户指定的作者机构（用于认人，不能自动变成每篇论文的署名限制），否则留空字符串。
role 仅取 any/first/corresponding，表示用户对作者署名身份的要求，未指定为 any。
如果用户只查询某位作者（没有主题要求），queries、concepts 和 criteria 可以为空数组，并填写 author_name；纯作者查询不受非空 criteria 限制。有主题时仍须给出检索式、概念与至少一条有效判据。"""


def _base_prompt(adaptive):
    """Keep ordinary plan instructions unchanged; drop exclude rules that conflict with adaptive plans."""
    if not adaptive:
        return PROMPT
    return PROMPT.replace("exclude 仅放明确排除的英文术语，最多 12 个。", "").replace(
        "不要综述时用 article 并将 review 放入 exclude。", ""
    )


def _is_adaptive_payload(raw):
    return isinstance(raw, dict) and any(
        key in raw for key in ("criteria", "hard_exclude", "author_name", "institution", "role")
    )


def plan(config, query, *, guidance="", adaptive=None, agent=False):
    strict_adaptive = adaptive is True or agent is True
    prompt_adaptive = strict_adaptive or (adaptive is None and bool(guidance))
    extra = ADAPTIVE_PROMPT if prompt_adaptive else ""
    text = explore_ai._complete(
        config,
        _base_prompt(prompt_adaptive) + extra + ("\n" + guidance if guidance else "")
        + "\n最终只返回示例结构的单个完整 JSON 对象，不要输出多个候选计划或解释。不同分支合并为最多 3 条 queries（第 1 条为 2–4 词高召回主干式，不混写并列子对象），"
          "concepts 精简为核心必选组且每组含基础词（最多 8 个 terms），可选子类、机理和方法不单独列为必选概念。"
          + ("自适应主题计划必须输出非空且有意义的 criteria（研究设计/方法、关键研究结果、作者角色与主要贡献，区分主要贡献与附带提及），优先正向 must 证据；"
             "用户说“只有 X 除外”且要求 Y 时必须把 Y 设为 must，X 不是关键词黑名单；exclude 和 hard_exclude 必须为空数组 []，不要生成关键词排除列表。"
             if prompt_adaptive else "")
          + "“高质量”本身不限定分区，未指定的条件不要填 null。",
        {"request": query, "today": date.today().isoformat()},
        limit=8192,
        search_plan=True,
    )
    mode = True if strict_adaptive else (None if adaptive is None else False)
    return _parse_plan(text, explore_ai.model_name(config), adaptive=mode)


def _parse_plan(text, model, *, adaptive=False):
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
    if adaptive is True or (adaptive is None and _is_adaptive_payload(raw)):
        return _parse_adaptive_raw(raw, model)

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


def _adaptive_terms(values, field, cap, *, strict=False, notices=None):
    if values is None:
        values = []
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        if strict:
            raise ValueError(f"自适应计划无效，{field} 应为英文短语列表。")
        return []
    clean = []
    for word in values:
        if not isinstance(word, str):
            if strict:
                raise ValueError(f"自适应计划无效，{field} 包含非文本值。")
            continue
        word = word.strip()
        if not word:
            continue
        if (len(word) > 180 or not re.search("[a-zA-Z]", word)
                or re.search(r"[\u3400-\u9fff\x00-\x1f]|://", word)):
            if strict:
                raise ValueError(f"自适应计划无效，{field} 须为 180 字符以内的单行英文短语，不能包含网址或中文。")
            continue
        if word not in clean:
            clean.append(word)
    if len(clean) > cap:
        if notices is not None:
            notices.append(f"{field} 已去重并保留前 {cap} 项。")
        clean = clean[:cap]
    return clean


def _sanitize_adaptive_rule(raw, *, strict=False, model="", generated=False):
    """Validate/normalize an adaptive plan (model output or user-edited object)."""
    if not isinstance(raw, dict):
        if strict:
            raise ValueError("自适应计划无效，应为一个对象。")
        raise ValueError("自适应检索计划应为一个 JSON 对象。")
    notices = []

    def invalid(field, reason):
        raise ValueError(f"自适应计划无效，{field} {reason}。")

    queries = _adaptive_terms(raw.get("queries"), "queries", 3, strict=strict, notices=notices)
    raw_concepts = raw.get("concepts")
    if raw_concepts is None:
        raw_concepts = []
    if not isinstance(raw_concepts, list):
        if strict:
            invalid("concepts", "应为列表")
        raw_concepts = []
    concepts = []
    for index, group in enumerate(raw_concepts[:5], 1):
        if not isinstance(group, dict):
            if strict:
                invalid(f"concepts 第 {index} 组", "应包含 label 和 terms")
            continue
        words = _adaptive_terms(group.get("terms"), f"concepts 第 {index} 组 terms", 8,
                                strict=strict, notices=notices)
        label = group.get("label")
        if not isinstance(label, str):
            if strict and label is not None:
                invalid(f"concepts 第 {index} 组 label", "应为文本")
            label = ""
        label = label.strip()[:50] or (words[0] if words else "")
        if not label and not words:
            if strict:
                invalid(f"concepts 第 {index} 组", "缺少 label 或 terms")
            continue
        concepts.append({"label": label or f"概念{index}", "terms": words})
    exclude = [] if generated else _adaptive_terms(raw.get("exclude"), "exclude", 12, strict=strict, notices=notices)
    hard_exclude = [] if generated else _adaptive_terms(
        raw.get("hard_exclude"), "hard_exclude", 12, strict=strict, notices=notices
    )

    raw_criteria = raw.get("criteria")
    if raw_criteria is None:
        raw_criteria = []
    if not isinstance(raw_criteria, list):
        if strict:
            invalid("criteria", "应为列表")
        raw_criteria = []
    criteria = []
    meaningful_criteria = False
    for index, item in enumerate(raw_criteria, 1):
        if len(criteria) >= 12:
            notices.append("criteria 已保留前 12 项。")
            break
        if not isinstance(item, dict):
            if strict:
                invalid(f"criteria 第 {index} 项", "应包含 label、kind 和 terms")
            continue
        kind = str(item.get("kind") or "prefer").strip().lower()
        if kind not in ("must", "prefer", "exclude"):
            if strict:
                invalid(f"criteria 第 {index} 项 kind", "应为 must、prefer 或 exclude")
            continue
        terms = _adaptive_terms(item.get("terms"), f"criteria 第 {index} 项 terms", 12,
                                strict=strict, notices=notices)
        label = item.get("label")
        if not isinstance(label, str):
            if strict and label is not None:
                invalid(f"criteria 第 {index} 项 label", "应为文本")
            label = ""
        raw_label = label.strip()
        if not raw_label and not terms:
            if strict:
                label = f"条件{index}"
                criteria.append({"label": label, "kind": kind, "terms": terms})
            continue
        meaningful_criteria = True
        label = raw_label[:80] or terms[0]
        criterion = {"label": label, "kind": kind, "terms": terms}
        group = str(item.get("any_of") or "").strip()[:32]
        if group and kind == "must":
            criterion["any_of"] = group
        criteria.append(criterion)

    author_name = raw.get("author_name")
    author_name = author_name.strip()[:120] if isinstance(author_name, str) else ""
    institution = raw.get("institution")
    institution = institution.strip()[:160] if isinstance(institution, str) else ""
    role = str(raw.get("role") or "any").strip().lower()
    if role not in ("any", "first", "corresponding"):
        if strict:
            invalid("role", "应为 any、first 或 corresponding")
        role = "any"

    pure_author = bool(author_name) and not queries and not concepts
    if strict:
        if not queries and not concepts and not author_name:
            invalid("queries", "缺少有效的英文检索式")
        if not concepts and not author_name:
            invalid("concepts", "应包含 1 至 5 组必选概念")
        if not pure_author and not meaningful_criteria:
            invalid(
                "criteria",
                "缺少有效的研究判据（需覆盖研究设计、关键结果或主要贡献等，至少一条有名称或匹配词）；"
                "请调整需求后点击「重新生成计划」手动重试，系统不会自动重复调用模型",
            )

    result = dict(queries=queries, concepts=concepts, model=model)
    result["exclude"] = exclude
    result["hard_exclude"] = hard_exclude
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
            if strict:
                invalid(key, "包含无法识别的分区或等级")
            values = [v for v in values if v in allowed]
        result[key] = list(dict.fromkeys(values))
    kind = str(raw.get("type") or "").strip().lower()
    if kind not in ("", "review", "article"):
        if strict:
            invalid("type", "应为 article、review 或空值")
        kind = ""
    result["type"] = kind
    top = raw.get("top")
    if isinstance(top, str) and top.strip().lower() in ("true", "false", ""):
        top = top.strip().lower() == "true"
    if top is not None and type(top) is not bool:
        if strict:
            invalid("top", "应为布尔值")
        top = False
    result["top"] = bool(top)
    for key in ("year_from", "year_to", "limit"):
        value = raw.get(key)
        if value is None or value == "":
            value = 0
        if not re.fullmatch(r"[0-9]{1,5}", str(value).strip()):
            if strict:
                invalid(key, "应为整数")
            value = 0
        number = int(value)
        if number and not (1 <= number <= 100000 if key == "limit" else 1000 <= number <= 2100):
            if strict:
                invalid(key, "超出允许范围")
            number = 0
        result[key] = number
    result["note"] = ("".join(notices) + str(raw.get("note") or ""))[:300]
    result.update(criteria=criteria, author_name=author_name, institution=institution, role=role)
    return result


def _parse_adaptive_raw(raw, model):
    # Model output must never become a keyword blacklist: ignore any model-supplied
    # exclude/hard_exclude values. Only a user-edited preview plan may carry hard_exclude.
    clean = dict(raw)
    clean["exclude"] = []
    clean["hard_exclude"] = []
    return _sanitize_adaptive_rule(clean, strict=True, model=model, generated=True)


def validate_adaptive(raw):
    """Sanitize a user-edited adaptive plan without requiring model output."""
    rule = _sanitize_adaptive_rule(raw, strict=False, model=str(raw.get("model") or "") if isinstance(raw, dict) else "")
    return rule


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
    if ((params.get("year_from") and rule.get("year_to") and params["year_from"] > rule["year_to"])
            or (params.get("year_to") and rule.get("year_from") and params["year_to"] < rule["year_from"])):
        raise ValueError("网页年份与检索计划范围没有交集，请调整年份")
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
    base_queries = list(rule.get("queries") or [])
    expanded = []
    seen_norm = set()

    def _add_query(q):
        q = " ".join(str(q or "").split()).strip()
        key = norm(q)
        if q and key and key not in seen_norm:
            seen_norm.add(key)
            expanded.append(q)

    # Protect complete phrases before a relaxed expression consumes the query budget.
    if params.get("agent") or params.get("sort_preference"):
        for original in base_queries:
            _add_query(original)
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
    params["skipped_queries"] = [q for q in base_queries if q not in final_queries]
    params.update(
        mode="keyword",
        keywords=final_queries[0] if final_queries else "",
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


def _literal_excludes(rule):
    """Ordinary plans use exclude; adaptive plans only honor user-typed hard_exclude."""
    if not isinstance(rule, dict):
        return []
    if "hard_exclude" in rule or "criteria" in rule:
        return list(rule.get("hard_exclude") or [])
    return list(rule.get("exclude") or [])


SCREEN_METRIC_KEYS = ("cas_zone", "cas_top", "jcr", "impact_factor",
                      "metric_source", "metric_date", "scu_grade")


def _screen_metrics(journal):
    """Freeze only safe journal metrics actually available when hard filters ran."""
    return {key: journal[key] for key in SCREEN_METRIC_KEYS
            if journal.get(key) is not None}


def metadata_filter(papers, rule, path):
    """Enforce explicit journal-rank and exclusion metadata without concept screening."""
    path = path or "."
    lookup = resolver(path)
    if isinstance(papers, (list, tuple)):
        lookup.prime(papers)
    index, scu = lookup.index, lookup.scu
    if (
        rule.get("scu")
        and not scu
        or (rule.get("cas") or rule.get("jcr") or rule.get("top"))
        and not index
    ):
        raise ValueError("所需期刊分级目录未加载，请检查本地缓存。")
    literal = _literal_excludes(rule)
    kept = []
    for p in papers:
        journal = lookup.resolve(p)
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
        if any(match(title, t) or match(abstract, t) for t in literal):
            continue
        metrics = _screen_metrics(journal)
        kept.append(dict(p, screen_metrics=metrics) if metrics else p)
    return kept


def filter_eligible(result, rule, path):
    """Apply hard journal/exclusion/concept filters and keep the full eligible pool."""
    lookup = resolver(path).prime(result["papers"])
    index, scu = lookup.index, lookup.scu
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
        journal = lookup.resolve(p)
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
        if any(match(title, t) or match(abstract, t) for t in _literal_excludes(rule)):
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
            metrics = _screen_metrics(journal)
            if metrics:
                p = dict(p, screen_metrics=metrics)
            p["reason"] = "、".join(hits)
            kept.append(p)
        elif not abstract:
            incomplete += 1
    if incomplete:
        warnings.append(
            f"{incomplete} 篇候选缺少摘要且标题未命中全部概念，未纳入结果。"
        )
    result.update(papers=kept, intent=rule, matched=len(kept))
    return kept


def screen(result, rule, path):
    kept = filter_eligible(result, rule, path)
    out_limit = int(rule.get("limit") or 0)
    result.update(papers=kept[:out_limit] if out_limit > 0 else kept,
                  intent=rule, matched=len(kept))
