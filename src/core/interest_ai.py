"""Draft research interests for relevance scoring. No database or config writes."""
import json
import re

from core import explore_ai

PROMPT = """你为科研文献相关性评分拟定长期研究方向。理解中英文对话，按最新要求调整上一版建议。
current 是已有方向，仅供参考。previous 是上轮候选。history 是之前的对话（包括助手提出的澄清问题）。request 是最新要求。
若要求不明确，先用中文问一个具体问题，topics 返回空数组。否则返回完整的本轮候选集，
默认 3 到 6 条，最多 12 条。每条是一个独立、具体、便于判断英文论文相关性的英文短语，
包含研究对象与方法或任务，保留学术缩写，避免布尔检索式、期刊名、时间限制和重复方向。
每条还要给出简短中文分组名 group 和 2 至 6 个有区分度的英文关键词 keywords（同义词、缩写或短语）。
相近方向共用同一组名。标题或摘要命中任一关键词即归入首个匹配组，具体组排在前，不用 MOF、materials 等跨组泛词。
组名不得为“其他”，组名与关键词不含逗号、冒号、等号。不要强行保留无关方向。reply 用一两句中文说明建议和取舍。禁止声称已保存、检索或执行操作。
仅输出 JSON 对象 {"reply":"中文说明","topics":[{"zh":"中文短名","en":"English research interest","group":"中文分组","keywords":["keyword","synonym"]}]}。"""


def _line(value, limit):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
        raise ValueError("请检查输入内容和长度。")
    return " ".join(value.split())


def _lines(data, name, count, limit):
    values = data.get(name, [])
    if not isinstance(values, list) or len(values) > count:
        raise ValueError("方向或对话条数过多，请精简后再试。")
    return [_line(v, limit) for v in values]


def draft(config, data):
    if not isinstance(data, dict):
        raise ValueError("请求格式错误。")
    payload = dict(request=_line(data.get("request"), 1500),
                   current=_lines(data, "current", 100, 600),
                   history=_lines(data, "history", 6, 1510),
                   previous=_lines(data, "previous", 12, 240))
    if len(json.dumps(payload, ensure_ascii=False)) > 18000:
        raise ValueError("上下文过长，请精简已有方向或重新开始对话。")
    try:
        text = explore_ai._complete(config, PROMPT, payload, limit=4096, search_plan=True)
    except RuntimeError as exc:
        if "截断" in str(exc):
            raise RuntimeError("研究方向生成被截断，请减少方向数量或提高模型输出上限。") from None
        raise
    try:
        obj = json.loads(text)
        reply = _line(obj["reply"], 700)
        items = obj["topics"]
        if not isinstance(items, list) or len(items) > 12:
            raise ValueError
        topics, seen = [], set()
        for item in items:
            zh = _line(item["zh"], 100)
            en = _line(item["en"], 240)
            if (not re.search("[a-zA-Z]", en) or re.search(r"[\u3400-\u9fff<>]|://", en)
                    or not re.search(r"[\u3400-\u9fff]", zh)):
                raise ValueError
            group = _line(item["group"], 40)
            keywords = _lines(item, "keywords", 6, 100)
            if (group == "其他" or not re.search(r"[\u3400-\u9fff]", group)
                    or re.search(r"[,，:：=<>]", group) or not keywords
                    or any(not re.search("[a-zA-Z]", k) or re.search(r"[,，:：=<>]", k) for k in keywords)):
                raise ValueError
            if en.casefold() not in seen:
                topics.append({"zh": zh, "en": en, "group": group, "keywords": keywords})
                seen.add(en.casefold())
        return {"reply": reply, "topics": topics, "model": explore_ai.model_name(config)}
    except (KeyError, TypeError, ValueError):
        raise RuntimeError("模型返回的研究方向格式不完整，请重试或简化要求。") from None
