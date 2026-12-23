"""Evidence-limited reading cards and cross-paper synthesis for the explorer."""

from __future__ import annotations

import json
import re

from core import explore_ai

_FIELDS = (
    "title_zh",
    "topic",
    "summary",
    "problem",
    "method",
    "findings",
    "insight",
    "limits",
    "focus_answer",
)
_SECTIONS = ("研究方向", "技术路线", "关键进展", "潜在空白", "推荐精读")
_BATCH = 20
_INVALID = "模型返回的统读内容不符合格式，请重试。"

_CARD = """仅从英文标题和原文摘要制作简体中文速读卡。topic_request 和 focus 仅用于确定阅读视角，
不要把需求、常识或推测当作论文结论。禁止虚构数字、比较、软件、作者、开源状态或全文细节。
只输出 JSON 对象，恰好包含以下字符串字段，均须非空（focus 为空时 focus_answer 为空串）。
title_zh 学术译名，topic 单一研究方向短标签（2至12字），summary 一句话说清研究对象、做法与所得（80字内），
problem 研究问题，method 具体方法，findings 关键发现（保留原文数值、单位和限定条件，区分模拟与实验），
insight 对检索主题的启发（明确为推测或建议），limits 仅列从摘要无法确认、值得查全文之处，
focus_answer 逐项回应自定义关注点。各项尽量在100字内。信息缺失明确写“摘要未提及”。
不要输出 Markdown。"""

_OVERVIEW = """对本次提供的速读记录进行中文综合归纳。仅使用记录中可追溯的信息，不依赖外部知识。
研究方向、技术路线、关键进展、潜在空白、推荐精读这五类各写1至2条，缺乏依据时可省略对应类别。
结合 topic_request 和 focus 选择重点。区分研究结果、你的建议与推测。潜在空白仅限本批材料，
不得断言全领域无人研究。推荐精读须给出具体理由。不得添加新数字或将一篇的结论归给另一篇。
只输出 JSON 数组，每项严格为 {"section":"研究方向","text":"一条中文结论","ranks":[3,7]}。
section 必须使用上述五类之一，text 在120字以内，不含引用编号，ranks 必须列出支持本条的1至6个
原始整数编号，来自输入 rank 或 ranks，不可按数组位置重新编号。"""


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _ask(config, instruction, payload):
    raw = explore_ai._complete(config, instruction, payload, limit=8192)
    try:
        return json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, TypeError, RecursionError):
        raise ValueError(_INVALID) from None


def _text(value, max_len):
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        raise ValueError(_INVALID)
    return value.strip()


def card(config, paper, focus, topic):
    """Pass only original evidence and the explicit request to the configured model."""
    abstract = (paper.get("abstract") or "").strip()
    if not abstract or (paper.get("abstract_source") or "").startswith("OpenAIRE"):
        raise ValueError("统读需要原文摘要，不能仅根据标题或文献描述生成。")
    if len(abstract) > 24000:
        raise ValueError("原文摘要超过 24000 字符，无法完整统读。")
    result = _ask(
        config,
        _CARD,
        dict(
            title=paper.get("title") or "",
            abstract=abstract,
            focus=focus,
            topic_request=topic,
        ),
    )
    if not isinstance(result, dict) or set(result) != set(_FIELDS):
        raise ValueError(_INVALID)
    if not isinstance(result["focus_answer"], str):
        raise ValueError(_INVALID)
    if not focus:
        result["focus_answer"] = ""
    for key in _FIELDS:
        if key == "focus_answer" and not focus:
            continue
        result[key] = _text(result[key], 40 if key == "topic" else 1200)
    if not re.search(r"[\u3400-\u9fff]", result["summary"]):
        raise ValueError("模型未返回中文统读总结。")
    return result


def _synthesize(config, payload, allowed):
    points = _ask(config, _OVERVIEW, payload)
    if not isinstance(points, list) or not 1 <= len(points) <= 10:
        raise ValueError(_INVALID)
    for point in points:
        if not isinstance(point, dict) or set(point) != {"section", "text", "ranks"}:
            raise ValueError(_INVALID)
        if point["section"] not in _SECTIONS:
            raise ValueError(_INVALID)
        point["text"] = _text(point["text"], 500)
        if not re.search(r"[\u3400-\u9fff]", point["text"]):
            raise ValueError(_INVALID)
        refs = point["ranks"]
        if (
            not isinstance(refs, list)
            or not 1 <= len(refs) <= 6
            or any(type(r) is not int or r not in allowed for r in refs)
            or len(set(refs)) != len(refs)
            or re.search(r"[\[【]\s*\d", point["text"])
        ):
            raise ValueError("整体归纳的文献引用无法核对，请重试。")
    return sorted(points, key=lambda p: _SECTIONS.index(p["section"]))


def overview(config, cards, focus, topic):
    """Bound prompt size. A synthesis can cite only ranks in its immediate input."""
    if not 1 <= len(cards) <= 200:
        raise ValueError("请选择 1 至 200 篇已统读论文。")
    ranks = [c["rank"] for c in cards]
    if any(type(r) is not int or r < 1 for r in ranks) or len(set(ranks)) != len(ranks):
        raise ValueError("统读文献编号无效或重复。")
    context = dict(focus=focus, topic_request=topic)
    points = []
    for start in range(0, len(cards), _BATCH):
        batch = cards[start : start + _BATCH]
        evidence = [
            dict(
                rank=c["rank"],
                **{
                    k: c[k]
                    for k in ("topic", "summary", "method", "findings", "focus_answer")
                },
            )
            for c in batch
        ]
        points.extend(
            _synthesize(
                config, dict(context, papers=evidence), {c["rank"] for c in batch}
            )
        )
    if len(cards) <= _BATCH:
        return points
    return _synthesize(
        config,
        dict(context, group_points=points),
        {r for point in points for r in point["ranks"]},
    )
