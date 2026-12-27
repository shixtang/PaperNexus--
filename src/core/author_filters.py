"""Validation, local topic translation and hard filtering for author searches."""
from __future__ import annotations

import re
import time

from core import explore_prescreen, explore_scope
from core.explore_search import _STOP, _stem, _tokens
from utils.explore_ranks import Resolver, resolver

MAX_TOPIC = 500
MAX_AUTHOR_IDS = 20
_ALLOWED_CAS = {1, 2, 3, 4}
_ALLOWED_JCR = {"Q1", "Q2", "Q3", "Q4"}
_CJK = re.compile(r"[\u3400-\u9fff]")

# Deterministic local glossary: common Chinese research terms to English.
_ZH_EN = {
    "金属有机框架": "metal organic framework",
    "金属有机骨架": "metal organic framework",
    "金属-有机框架": "metal organic framework",
    "金属有机配合物": "metal organic complex",
    "共价有机框架": "covalent organic framework",
    "共价有机骨架": "covalent organic framework",
    "沸石咪唑酯骨架": "zeolitic imidazolate framework",
    "沸石咪唑骨架": "zeolitic imidazolate framework",
    "氢键有机框架": "hydrogen bonded organic framework",
    "多孔有机聚合物": "porous organic polymer",
    "乙烷乙烯分离": "ethane ethylene separation",
    "乙烷乙烯": "ethane ethylene",
    "乙烷": "ethane",
    "乙烯": "ethylene",
    "丙烷": "propane",
    "丙烯": "propylene",
    "甲烷": "methane",
    "乙炔": "acetylene",
    "二氧化碳还原": "CO2 reduction",
    "二氧化碳捕获": "carbon capture",
    "二氧化碳": "CO2",
    "一氧化碳": "carbon monoxide",
    "碳捕集": "carbon capture",
    "碳捕获": "carbon capture",
    "固碳": "carbon fixation",
    "氮还原": "nitrogen reduction",
    "固氮": "nitrogen fixation",
    "气体分离": "gas separation",
    "膜分离": "membrane separation",
    "吸附分离": "adsorption separation",
    "水处理": "water treatment",
    "污水处理": "wastewater treatment",
    "海水淡化": "desalination",
    "空气净化": "air purification",
    "环境修复": "environmental remediation",
    "分离": "separation",
    "吸附": "adsorption",
    "脱附": "desorption",
    "多相催化": "heterogeneous catalysis",
    "均相催化": "homogeneous catalysis",
    "有机催化": "organocatalysis",
    "光催化": "photocatalysis",
    "电催化": "electrocatalysis",
    "催化材料": "catalytic materials",
    "催化剂": "catalyst",
    "催化": "catalysis",
    "储能": "energy storage",
    "锂离子电池": "lithium ion battery",
    "钠离子电池": "sodium ion battery",
    "燃料电池": "fuel cell",
    "太阳能电池": "solar cell",
    "超级电容器": "supercapacitor",
    "电池": "battery",
    "钙钛矿": "perovskite",
    "光伏": "photovoltaic",
    "光电器件": "optoelectronic device",
    "半导体": "semiconductor",
    "纳米材料": "nanomaterials",
    "纳米颗粒": "nanoparticles",
    "多孔材料": "porous materials",
    "复合材料": "composite materials",
    "高分子": "polymer",
    "聚合物": "polymer",
    "水凝胶": "hydrogel",
    "薄膜": "thin film",
    "涂层": "coating",
    "传感器": "sensor",
    "传感": "sensing",
    "荧光": "fluorescence",
    "发光": "luminescence",
    "抗菌": "antibacterial",
    "药物递送": "drug delivery",
    "生物成像": "bioimaging",
    "癌症": "cancer",
    "肿瘤": "tumor",
    "免疫": "immunity",
    "机器学习": "machine learning",
    "深度学习": "deep learning",
    "人工智能": "artificial intelligence",
    "神经网络": "neural network",
    "图神经网络": "graph neural network",
    "大语言模型": "large language model",
    "生成模型": "generative model",
    "扩散模型": "diffusion model",
    "强化学习": "reinforcement learning",
    "迁移学习": "transfer learning",
    "预训练": "pretraining",
    "自监督": "self-supervised",
    "蛋白质设计": "protein design",
    "蛋白质工程": "protein engineering",
    "蛋白质相互作用": "protein interaction",
    "蛋白质结构预测": "protein structure prediction",
    "蛋白质结构": "protein structure",
    "蛋白质折叠": "protein folding",
    "结构预测": "structure prediction",
    "结构生物学": "structural biology",
    "同源建模": "homology modeling",
    "分子性质预测": "molecular property prediction",
    "性质预测": "property prediction",
    "预测模型": "prediction model",
    "蛋白": "protein",
    "折叠": "folding",
    "构象": "conformation",
    "序列": "sequence",
    "基因组": "genome",
    "单细胞": "single cell",
    "蛋白质": "protein",
    "氨基酸": "amino acid",
    "多肽": "peptide",
    "核酸": "nucleic acid",
    "葡萄糖": "glucose",
    "尿素": "urea",
    "氨": "ammonia",
    "酶": "enzyme",
    "基因": "gene",
    "细胞": "cell",
    "组织": "tissue",
    "炎症": "inflammation",
    "糖尿病": "diabetes",
    "心血管": "cardiovascular",
    "神经": "neural",
    "机器学习": "machine learning",
    "深度学习": "deep learning",
    "人工智能": "artificial intelligence",
    "密度泛函理论": "density functional theory",
    "分子动力学模拟": "molecular dynamics simulation",
    "分子动力学": "molecular dynamics",
    "分子对接": "molecular docking",
    "分子模拟": "molecular simulation",
    "量子化学": "quantum chemistry",
    "结合自由能": "binding free energy",
    "自由能": "free energy",
    "粗粒化": "coarse grained",
    "增强采样": "enhanced sampling",
    "机器学习势": "machine learning potential",
    "势函数": "potential function",
    "虚拟筛选": "virtual screening",
    "计算化学": "computational chemistry",
    "高通量筛选": "high throughput screening",
    "理论计算": "theoretical calculation",
    "第一性原理": "first principles",
    "合成": "synthesis",
    "制备": "preparation",
    "表征": "characterization",
    "性能": "performance",
    "机理": "mechanism",
    "机制": "mechanism",
    "稳定性": "stability",
    "选择性": "selectivity",
    "电化学": "electrochemistry",
    "氧化": "oxidation",
    "还原": "reduction",
    "析氢": "hydrogen evolution",
    "析氧": "oxygen evolution",
    "氧还原": "oxygen reduction",
    "光解水": "water splitting",
    "全解水": "water splitting",
    "氢能": "hydrogen energy",
    "氢气": "hydrogen",
    "氧气": "oxygen",
    "氮气": "nitrogen",
    "甲醇": "methanol",
    "乙醇": "ethanol",
    "有机合成": "organic synthesis",
    "天然产物": "natural products",
    "绿色": "green",
    "可持续": "sustainable",
    "降解": "degradation",
    "去除": "removal",
    "检测": "detection",
    "分析": "analysis",
    "转化": "conversion",
    "反应": "reaction",
    "设计": "design",
    "筛选": "screening",
    "模拟": "simulation",
    "计算": "computational",
    "实验": "experiment",
    "测试": "testing",
    "应用": "application",
    "研究": "research",
    "材料": "materials",
    "化学": "chemistry",
    "物理": "physics",
    "生物": "biology",
    "医学": "medicine",
    "配体": "ligand",
    "金属": "metal",
    "有机": "organic",
    "无机": "inorganic",
    "晶体": "crystal",
    "非晶": "amorphous",
    "缺陷": "defect",
    "界面": "interface",
    "表面": "surface",
    "孔结构": "pore structure",
    "孔径": "pore size",
    "比表面积": "surface area",
    "气体吸附与分离": "gas adsorption separation",
    "气体吸附分离": "gas adsorption separation",
    "吸附与分离": "adsorption separation",
    "气体吸附": "gas adsorption",
    "吸附分离": "adsorption separation",
    "预测": "prediction",
    "水稳定": "water stability",
    "热稳定": "thermal stability",
    "循环": "cycling",
    "回收": "recovery",
    "再生": "regeneration",
    "温室气体": "greenhouse gas",
    "手性": "chiral",
    "不对称": "asymmetric",
    "环境": "environment",
    "能源": "energy",
    "水": "water",
    "空气": "air",
    "的": " ",
    "和": " ",
    "与": " ",
    "及": " ",
    "在": " ",
    "中": " ",
    "对": " ",
    "用于": " for ",
    "基于": " based on ",
    "通过": " via ",
    "进展": " progress",
    "综述": " review",
    "环氧树脂": "epoxy resin",
    "环氧": "epoxy",
    "树脂": "resin",
    "扩散": "diffusion",
    "水分子": "water molecule",
    "微观": "microscopic",
    "宏观": "macroscopic",
    "多孔": "porous",
    "框架": "framework",
    "框架材料": "framework materials",
    "配位聚合物": "coordination polymer",
    "金属有机": "metal organic",
    "有机框架": "organic framework",
    "捕获": "capture",
    "纯化": "purification",
    "分离纯化": "separation purification",
    "催化反应": "catalytic reaction",
    "反应机理": "reaction mechanism",
    "电子结构": "electronic structure",
    "能带": "band structure",
    "带隙": "bandgap",
    "结构": "structure",
    "性质": "property",
    "功能": "function",
    "光学": "optical",
    "电学": "electrical",
    "力学": "mechanical",
    "热力学": "thermodynamics",
    "动力学": "kinetics",
    "吸附剂": "adsorbent",
    "多孔碳": "porous carbon",
    "活性炭": "activated carbon",
    "石墨烯": "graphene",
    "碳纳米管": "carbon nanotube",
    "二维材料": "two-dimensional materials",
    "电解水": "water electrolysis",
    "析氢反应": "hydrogen evolution reaction",
    "析氧反应": "oxygen evolution reaction",
    "氧还原反应": "oxygen reduction reaction",
    "二氧化碳还原反应": "CO2 reduction reaction",
    "氮气还原": "nitrogen reduction",
    "合成氨": "ammonia synthesis",
    "药物递送系统": "drug delivery system",
    "药物": "drug",
    "递送": "delivery",
    "纳米粒子": "nanoparticle",
    "纳米": "nano",
    "荧光探针": "fluorescent probe",
    "生物传感器": "biosensor",
    "重金属": "heavy metal",
    "污染物": "pollutant",
    "抗肿瘤": "antitumor",
    "免疫治疗": "immunotherapy",
    "基因治疗": "gene therapy",
    "组织工程": "tissue engineering",
    "再生医学": "regenerative medicine",
    "酶催化": "enzymatic catalysis",
    "代谢": "metabolism",
    "食品": "food",
    "农业": "agriculture",
    "植物": "plant",
    "土壤": "soil",
    "大气": "atmosphere",
    "气候": "climate",
    "碳中和": "carbon neutrality",
    "碳达峰": "carbon peak",
    "清洁能源": "clean energy",
    "可再生能源": "renewable energy",
    "核能": "nuclear energy",
    "风能": "wind energy",
    "太阳能": "solar energy",
    "光电": "optoelectronic",
    "光热": "photothermal",
    "磁性": "magnetic",
    "超导": "superconductivity",
    "拓扑": "topological",
    "量子": "quantum",
    "聚合反应": "polymerization",
    "聚合": "polymerization",
    "不对称合成": "asymmetric synthesis",
    "全合成": "total synthesis",
    "药物化学": "medicinal chemistry",
    "化学生物学": "chemical biology",
    "分析化学": "analytical chemistry",
    "物理化学": "physical chemistry",
    "无机化学": "inorganic chemistry",
    "有机化学": "organic chemistry",
    "材料科学": "materials science",
    "化学工程": "chemical engineering",
    "环境科学": "environmental science",
    "能源材料": "energy materials",
}

# English alias groups used for both concept matching and expansion.
# Each group is one concept: any listed alias (abbreviation, singular/plural,
# hyphenated or spaced spelling) satisfies that concept in a paper.
_ALIAS_GROUPS = [
    ("metal organic framework", [
        "metal organic framework", "metal-organic framework",
        "metal organic frameworks", "metal-organic frameworks", "MOF", "MOFs",
    ]),
    ("covalent organic framework", [
        "covalent organic framework", "covalent-organic framework",
        "covalent organic frameworks", "covalent-organic frameworks", "COF", "COFs",
    ]),
    ("zeolitic imidazolate framework", [
        "zeolitic imidazolate framework", "zeolitic imidazolate frameworks",
        "ZIF", "ZIFs",
    ]),
    ("hydrogen bonded organic framework", [
        "hydrogen bonded organic framework", "hydrogen-bonded organic framework",
        "HOF", "HOFs",
    ]),
    ("carbon capture", ["carbon capture", "CO2 capture", "carbon dioxide capture"]),
    ("gas adsorption separation", [
        "gas adsorption separation", "gas adsorption", "gas separation",
        "gas separations", "gases separation", "gases adsorption",
        "adsorption separation", "adsorptive separation",
        "adsorption-based separation", "gas mixture separation",
        "gas capture", "CO2 capture", "CO2 adsorption",
        "carbon capture", "carbon dioxide capture",
        "carbon dioxide adsorption", "CO2 separation",
        "carbon dioxide separation", "gas purification",
        "separation purification", "capture separation",
        "hydrocarbon separation", "hydrocarbon separations",
        "light hydrocarbon separation", "olefin paraffin separation",
        "hydrogen purification", "natural gas purification",
        "flue gas capture", "direct air capture",
    ]),
    ("CO2 reduction", ["CO2 reduction", "carbon dioxide reduction"]),
    ("water splitting", ["water splitting", "water electrolysis"]),
    ("density functional theory", ["density functional theory", "DFT"]),
    ("machine learning", ["machine learning", "ML"]),
    ("molecular dynamics simulation", [
        "molecular dynamics simulation", "molecular dynamics simulations",
        "molecular dynamics", "molecular dynamic simulation",
        "molecular dynamic", "MD simulation", "MD simulations", "MD",
    ]),
    ("protein structure prediction", [
        "protein structure prediction", "protein structure predictions",
        "protein structure modeling", "protein structure modelling",
        "protein folding prediction", "AlphaFold", "AlphaFold2", "AlphaFold3",
    ]),
    ("structure prediction", [
        "structure prediction", "structure predictions",
        "3D structure prediction",
    ]),
    ("molecular docking", [
        "molecular docking", "molecular dockings", "docking simulation",
        "docking simulations", "docking study", "docking studies",
    ]),
    ("molecular simulation", [
        "molecular simulation", "molecular simulations",
        "molecular modeling", "molecular modelling",
    ]),
    ("binding free energy", [
        "binding free energy", "binding free energies",
        "binding affinity", "binding affinities",
    ]),
    ("machine learning potential", [
        "machine learning potential", "machine learning potentials",
        "ML potential", "ML potentials",
    ]),
    ("coarse grained", [
        "coarse grained", "coarse-grained", "coarse graining",
        "coarse-graining",
    ]),
    ("enhanced sampling", ["enhanced sampling"]),
    ("high throughput screening", [
        "high throughput screening", "high-throughput screening",
    ]),
    ("virtual screening", ["virtual screening"]),
    ("drug delivery", ["drug delivery"]),
    ("energy storage", ["energy storage"]),
    ("hydrogen evolution", ["hydrogen evolution", "HER"]),
    ("oxygen evolution", ["oxygen evolution", "OER"]),
    ("oxygen reduction", ["oxygen reduction", "ORR"]),
    ("gas separation", ["gas separation"]),
    ("membrane separation", ["membrane separation"]),
    ("adsorption separation", ["adsorption separation"]),
    ("water treatment", ["water treatment", "wastewater treatment"]),
    ("carbon dioxide", ["carbon dioxide", "CO2"]),
    ("carbon monoxide", ["carbon monoxide", "CO"]),
    ("ethane", ["ethane", "C2H6"]),
    ("ethylene", ["ethylene", "ethene", "C2H4"]),
    ("propane", ["propane", "C3H8"]),
    ("propylene", ["propylene", "propene", "C3H6"]),
    ("methane", ["methane", "CH4"]),
    ("acetylene", ["acetylene", "C2H2"]),
    ("hydrogen", ["hydrogen", "H2"]),
    ("oxygen", ["oxygen", "O2"]),
    ("nitrogen", ["nitrogen", "N2"]),
    ("catalysis", ["catalysis", "catalytic", "catalyst", "catalysts", "catalyzed"]),
    ("photocatalysis", ["photocatalysis", "photocatalytic"]),
    ("electrocatalysis", ["electrocatalysis", "electrocatalytic"]),
    ("adsorption", ["adsorption", "adsorbent", "adsorbents", "adsorptive"]),
    ("separation", ["separation", "separations", "separating", "separate"]),
    ("synthesis", ["synthesis", "synthesize", "synthesized", "synthetic"]),
    ("battery", ["battery", "batteries"]),
    ("perovskite", ["perovskite", "perovskites"]),
    ("porous", ["porous"]),
    ("membrane", ["membrane", "membranes"]),
    ("sensing", ["sensing", "sensor", "sensors"]),
    ("supercapacitor", ["supercapacitor", "supercapacitors"]),
    ("luminescence", ["luminescence", "fluorescent", "fluorescence"]),
]


def _term_token_count(term: str) -> int:
    return len(_tokens(term))


_ALIAS_GROUPS.sort(
    key=lambda item: max((_term_token_count(term) for term in item[1]), default=0),
    reverse=True,
)


def parse_topic(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("作者主题须为文本")
    text = " ".join(value.replace("\x00", " ").split())
    if len(text) > MAX_TOPIC:
        raise ValueError(f"作者主题不能超过 {MAX_TOPIC} 个字符")
    return text


def parse_coauthor_ids(raw, primary_ids) -> list[str]:
    if raw is None or raw == "" or raw == []:
        return []
    if not isinstance(raw, list):
        raise ValueError("coauthor_ids 须为 OpenAlex 作者 ID 列表")
    if not raw or len(raw) > MAX_AUTHOR_IDS:
        raise ValueError(f"coauthor_ids 须包含 1 至 {MAX_AUTHOR_IDS} 个 OpenAlex 作者 ID")
    primary = {str(x).strip().upper() for x in (primary_ids or []) if str(x or "").strip()}
    ids: list[str] = []
    for value in raw:
        if not isinstance(value, str):
            raise ValueError("coauthor_ids 须为 OpenAlex 作者 ID 列表")
        aid = value.strip().upper()
        if not re.fullmatch(r"A\d+", aid):
            raise ValueError("coauthor_ids 包含无效的 OpenAlex 作者 ID")
        if aid in primary:
            raise ValueError("共同作者 ID 不能与主作者 ID 相同或混合")
        if aid in ids:
            raise ValueError("coauthor_ids 不能包含重复作者")
        ids.append(aid)
    return ids


def parse_coauthor_name(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("coauthor_name 须为文本")
    return " ".join(value.split())[:200]


def parse_cas(raw) -> list[int]:
    if raw is None or raw == "":
        return []
    if not isinstance(raw, list):
        raise ValueError("author_cas 须为中科院分区数组")
    out: list[int] = []
    for value in raw:
        if isinstance(value, bool):
            raise ValueError("author_cas 含无效值")
        if isinstance(value, float):
            if not value.is_integer():
                raise ValueError("author_cas 含无效值")
            value = int(value)
        if not isinstance(value, int) or value not in _ALLOWED_CAS:
            raise ValueError(f"author_cas 含无效值：{value}")
        if value not in out:
            out.append(value)
    return sorted(out)


def parse_jcr(raw) -> list[str]:
    if raw is None or raw == "":
        return []
    if not isinstance(raw, list):
        raise ValueError("author_jcr 须为 JCR 分区数组")
    out: list[str] = []
    for value in raw:
        if not isinstance(value, str):
            raise ValueError("author_jcr 含无效值")
        item = value.strip().upper()
        if item not in _ALLOWED_JCR:
            raise ValueError(f"author_jcr 含无效值：{value}")
        if item not in out:
            out.append(item)
    return out


def translate_topic(topic: str) -> dict:
    """Translate common Chinese terms locally and build concept groups."""
    original = parse_topic(topic)
    if not original:
        return {
            "original": "", "query": "", "translated": False,
            "concepts": [], "warnings": [],
        }
    if not _CJK.search(original):
        translated = original
    else:
        keys = sorted(_ZH_EN, key=len, reverse=True)
        parts: list[str] = []
        unknown: list[str] = []
        i = 0
        text = original
        while i < len(text):
            ch = text[i]
            if _CJK.match(ch):
                matched = next((k for k in keys if text.startswith(k, i)), None)
                if matched:
                    parts.append(" " + _ZH_EN[matched] + " ")
                    i += len(matched)
                    continue
                j = i
                while j < len(text) and _CJK.match(text[j]):
                    if j > i and any(text.startswith(k, j) for k in keys):
                        break
                    j += 1
                unknown.append(text[i:j])
                i = j
            else:
                if ch in "，。、；：（）【】“”‘’/":
                    parts.append(" ")
                else:
                    parts.append(ch)
                i += 1
        if unknown:
            term = "、".join(dict.fromkeys(unknown))[:80]
            raise ValueError(
                f"作者主题中的中文术语「{term}」无法本地转换，"
                "请改用英文填写主题（不会调用模型或网络翻译）"
            )
        translated = " ".join("".join(parts).split())
    translated = " ".join(translated.split())
    if not re.search(r"[a-zA-Z]", translated):
        raise ValueError("作者主题缺少可检索的英文关键词，请填写更具体的英文主题")
    raw_tokens = re.findall(r"[a-z0-9]+", translated.casefold())
    if not raw_tokens:
        raise ValueError("作者主题缺少可检索的英文关键词，请填写更具体的英文主题")
    # Compare alias phrases on the same normalized tokens used by the local
    # prescreen matcher (stopwords removed, simple plurals stemmed, hyphens
    # split), while keeping the original token indexes for uncovered concepts.
    indexed_tokens = [
        (idx, _stem(token))
        for idx, token in enumerate(raw_tokens)
        if token not in _STOP
    ]
    norm_tokens = [stem for _idx, stem in indexed_tokens]
    concepts: list[dict] = []
    covered = [False] * len(raw_tokens)
    for label, terms in _ALIAS_GROUPS:
        matched_terms = []
        for term in terms:
            term_tokens = _tokens(term)
            if not term_tokens or len(term_tokens) > len(norm_tokens):
                continue
            matched = False
            for start in range(len(norm_tokens) - len(term_tokens) + 1):
                if norm_tokens[start:start + len(term_tokens)] != term_tokens:
                    continue
                raw_indexes = [
                    indexed_tokens[pos][0]
                    for pos in range(start, start + len(term_tokens))
                ]
                if any(covered[idx] for idx in raw_indexes):
                    continue
                for idx in raw_indexes:
                    covered[idx] = True
                matched_terms.append(term)
                matched = True
                break
            if matched:
                break
        if matched_terms:
            terms_out = []
            for term in [*terms, *matched_terms]:
                if term not in terms_out:
                    terms_out.append(term)
            concepts.append({"label": label, "terms": terms_out[:48]})
    seen_tokens = set()
    for idx, token in enumerate(raw_tokens):
        if covered[idx] or token in _STOP:
            continue
        stem = _stem(token)
        if stem in seen_tokens:
            continue
        if len(token) <= 1 and not token.isdigit():
            continue
        seen_tokens.add(stem)
        variants = [token]
        if stem and stem != token and stem not in variants:
            variants.append(stem)
        concepts.append({"label": token, "terms": variants})
    if not concepts:
        raise ValueError("作者主题缺少可检索的英文关键词，请填写更具体的英文主题")
    warnings = []
    if translated.casefold() != original.casefold():
        warnings.append(f"作者主题已本地转换为英文：{translated}")
    return {
        "original": original,
        "query": translated,
        "translated": translated.casefold() != original.casefold(),
        "concepts": concepts,
        "warnings": warnings,
    }


def topic_rule(topic_spec: dict) -> dict:
    return {
        "queries": [topic_spec["query"]],
        "concepts": topic_spec["concepts"],
        "exclude": [],
        "criteria": [],
        "note": "",
    }


def apply_topic_filter(papers: list[dict], topic_spec: dict, params: dict, *, cancel=None):
    """Rank and hard-filter a candidate page by explicit title/abstract topic."""
    if not papers:
        return [], {
            "mode": "basic", "requested_local": False, "fallback_reason": "",
            "model": "", "device": "", "cache_hits": 0,
            "input": 0, "matched": 0, "concepts": len(topic_spec.get("concepts") or []),
            "query": topic_spec.get("query") or "",
        }
    rule = topic_rule(topic_spec)
    rank_params = dict(params or {})
    rank_params["query"] = topic_spec["query"]
    rank_params["keywords"] = topic_spec["query"]
    rank_params["extra_queries"] = []
    # Respect an explicit recent/latest/classic preference from the request;
    # only default to relevance when the caller did not choose one.
    sort_preference = str(rank_params.get("sort_preference") or "").strip().lower()
    if sort_preference not in ("latest", "recent", "relevance", "classic"):
        sort_preference = "recent" if rank_params.get("prefer_recent") else "relevance"
    rank_params["sort_preference"] = sort_preference
    rank_params["prefer_recent"] = bool(rank_params.get("prefer_recent")) or (
        sort_preference in ("latest", "recent")
    )
    rank_params.setdefault(
        "reference_year", int(time.gmtime().tm_year)
    )
    if not rank_params.get("local_embedding"):
        rank_params["local_embedding"] = False
    ranked, meta = explore_prescreen.rank_candidates(
        papers, rule, rank_params, cancel=cancel
    )
    groups = len(topic_spec.get("concepts") or [])
    kept = []
    for paper in ranked:
        signals = paper.get("prescreen_signals") or {}
        matched = signals.get("matched_terms") or []
        if groups:
            ok = len(matched) >= groups and float(signals.get("concept") or 0) > 0
        else:
            ok = float(signals.get("bm25") or 0) > 0
        if not ok:
            continue
        paper["author_topic_match"] = {
            "terms": list(matched),
            "score": paper.get("prescreen_score"),
            "bm25": signals.get("bm25"),
            "concept": signals.get("concept"),
            "embedding": signals.get("embedding"),
        }
        kept.append(paper)
    meta = dict(meta or {})
    meta.update(
        input=len(papers),
        matched=len(kept),
        concepts=groups,
        query=topic_spec.get("query") or "",
        translated=bool(topic_spec.get("translated")),
    )
    return kept, meta


def prepare_metadata_filters(params: dict) -> dict:
    """Resolve journal scope and rank indexes before any source request."""
    scope = explore_scope.validate_journal_scope(params.get("journal_scope"))
    resolved = None
    warnings: list[str] = []
    if scope:
        resolved = explore_scope.resolve_scope(
            scope, params.get("db_path") or params.get("_db_path")
        )
        warnings.extend(resolved.get("warnings") or [])
    cas = parse_cas(params.get("author_cas"))
    jcr = parse_jcr(params.get("author_jcr"))
    index = {}
    lookup = None
    if cas or jcr:
        db_path = params.get("db_path") or params.get("_db_path") or ""
        lookup = resolver(db_path)
        index = lookup.index
        if not index:
            raise ValueError("所需期刊分级目录未加载，请检查本地缓存。")
    return {
        "journal_scope": resolved,
        "author_cas": cas,
        "author_jcr": jcr,
        "rank_index": index,
        "rank_resolver": lookup,
        "warnings": warnings,
    }


def metadata_rejection(paper: dict, filters: dict) -> str:
    """Return the first failed metadata filter key, or empty when eligible."""
    resolved = filters.get("journal_scope")
    if resolved and not explore_scope.matches_paper(paper, resolved):
        return "journal_scope"
    cas = filters.get("author_cas") or []
    jcr = filters.get("author_jcr") or []
    if not cas and not jcr:
        return ""
    lookup = filters.get("rank_resolver") or Resolver(filters.get("rank_index") or {})
    journal = lookup.resolve(paper)
    if cas and str(journal.get("cas_zone")) not in {str(v) for v in cas}:
        return "author_cas"
    if jcr and str(journal.get("jcr")) not in {str(v) for v in jcr}:
        return "author_jcr"
    metrics = {key: journal[key] for key in (
        "cas_zone", "cas_top", "jcr", "impact_factor",
        "metric_source", "metric_date", "scu_grade",
    ) if journal.get(key) is not None}
    if metrics:
        paper["screen_metrics"] = metrics
    return ""
