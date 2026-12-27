"""Local, deterministic Chinese/English author-intent parsing.

No model calls and no network requests are made here.  The parser is
deliberately conservative: ordinary topic queries stay ordinary topic queries
and unknown identity text is never turned into a topic filter.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date

# ---------------------------------------------------------------------------
# Generic institution / department alias tables (language-neutral matching)
# ---------------------------------------------------------------------------

_UNIVERSITY_GROUPS = [
    ("四川大学", "Sichuan University", ["SCU", "川大"]),
    ("河北科技师范学院", "Hebei Normal University of Science and Technology",
     ["Hebei Normal University of Science & Technology", "河北科师"]),
    ("清华大学", "Tsinghua University", ["清华"]),
    ("北京大学", "Peking University", ["北大"]),
    ("浙江大学", "Zhejiang University", ["浙大"]),
    ("复旦大学", "Fudan University", ["复旦"]),
    ("上海交通大学", "Shanghai Jiao Tong University", ["上海交大", "上交"]),
    ("南京大学", "Nanjing University", ["南大"]),
    ("中国科学技术大学", "University of Science and Technology of China", ["中科大", "中国科大"]),
    ("武汉大学", "Wuhan University", ["武大"]),
    ("中山大学", "Sun Yat-sen University", ["中大"]),
    ("华中科技大学", "Huazhong University of Science and Technology", ["华科", "华中科大"]),
    ("吉林大学", "Jilin University", ["吉大"]),
    ("南开大学", "Nankai University", ["南开"]),
    ("天津大学", "Tianjin University", ["天大"]),
    ("西安交通大学", "Xi'an Jiaotong University", ["西安交大", "西交"]),
    ("哈尔滨工业大学", "Harbin Institute of Technology", ["哈工大"]),
    ("同济大学", "Tongji University", ["同济"]),
    ("北京师范大学", "Beijing Normal University", ["北师大"]),
    ("华东师范大学", "East China Normal University", ["华东师大"]),
    ("厦门大学", "Xiamen University", ["厦大"]),
    ("山东大学", "Shandong University", ["山大"]),
    ("东南大学", "Southeast University", ["东南"]),
    ("华南理工大学", "South China University of Technology", ["华南理工"]),
    ("大连理工大学", "Dalian University of Technology", ["大工"]),
    ("北京航空航天大学", "Beihang University", ["北航"]),
    ("电子科技大学", "University of Electronic Science and Technology of China", ["电子科大", "成电"]),
    ("重庆大学", "Chongqing University", ["重大"]),
    ("兰州大学", "Lanzhou University", ["兰大"]),
    ("郑州大学", "Zhengzhou University", ["郑大"]),
    ("苏州大学", "Soochow University", ["苏大"]),
    ("上海大学", "Shanghai University", ["上大"]),
    ("华东理工大学", "East China University of Science and Technology", ["华东理工", "华理"]),
    ("北京化工大学", "Beijing University of Chemical Technology", ["北化"]),
    ("南京工业大学", "Nanjing Tech University", ["南工大"]),
    ("中国石油大学", "China University of Petroleum", ["中石大"]),
    ("中国地质大学", "China University of Geosciences", ["地大"]),
    ("中国农业大学", "China Agricultural University", ["中国农大"]),
    ("中国人民大学", "Renmin University of China", ["人大"]),
    ("北京理工大学", "Beijing Institute of Technology", ["北理工"]),
    ("西北工业大学", "Northwestern Polytechnical University", ["西工大"]),
    ("西安电子科技大学", "Xidian University", ["西电"]),
    ("中南大学", "Central South University", ["中南"]),
    ("湖南大学", "Hunan University", ["湖大"]),
    ("东北大学", "Northeastern University", ["东大"]),
    ("云南大学", "Yunnan University", ["云大"]),
    ("广西大学", "Guangxi University", ["西大"]),
    ("福州大学", "Fuzhou University", ["福大"]),
    ("暨南大学", "Jinan University", ["暨大"]),
    ("深圳大学", "Shenzhen University", ["深大"]),
    ("南方科技大学", "Southern University of Science and Technology", ["南科大"]),
    ("上海科技大学", "ShanghaiTech University", ["上科大"]),
    ("西湖大学", "Westlake University", ["西湖"]),
    ("中国科学院", "Chinese Academy of Sciences", ["中科院"]),
    ("中国科学院大学", "University of Chinese Academy of Sciences", ["国科大"]),
    ("中国工程院", "Chinese Academy of Engineering", []),
    ("中国医学科学院", "Chinese Academy of Medical Sciences", ["医科院"]),
    ("中国农业科学院", "Chinese Academy of Agricultural Sciences", ["农科院"]),
    ("北京协和医学院", "Peking Union Medical College", ["协和医学院"]),
    ("香港大学", "The University of Hong Kong", ["港大"]),
    ("香港中文大学", "The Chinese University of Hong Kong", ["港中文"]),
    ("香港科技大学", "The Hong Kong University of Science and Technology", ["港科大"]),
    ("澳门大学", "University of Macau", ["澳大"]),
    ("台湾大学", "National Taiwan University", ["台大"]),
    ("哈尔滨工程大学", "Harbin Engineering University", ["哈工程"]),
    ("北京科技大学", "University of Science and Technology Beijing", ["北科大"]),
    ("北京工业大学", "Beijing University of Technology", ["北工大"]),
    ("北京交通大学", "Beijing Jiaotong University", ["北交大"]),
    ("北京邮电大学", "Beijing University of Posts and Telecommunications", ["北邮"]),
    ("华北电力大学", "North China Electric Power University", ["华电"]),
    ("中国传媒大学", "Communication University of China", ["中传"]),
    ("中央财经大学", "Central University of Finance and Economics", ["央财"]),
    ("对外经济贸易大学", "University of International Business and Economics", ["对外经贸", "贸大"]),
    ("上海财经大学", "Shanghai University of Finance and Economics", ["上财"]),
    ("上海外国语大学", "Shanghai International Studies University", ["上外"]),
    ("东华大学", "Donghua University", ["东华"]),
    ("南京航空航天大学", "Nanjing University of Aeronautics and Astronautics", ["南航"]),
    ("南京理工大学", "Nanjing University of Science and Technology", ["南理工"]),
    ("河海大学", "Hohai University", ["河海"]),
    ("江南大学", "Jiangnan University", ["江南"]),
    ("中国矿业大学", "China University of Mining and Technology", ["矿大"]),
    ("中国海洋大学", "Ocean University of China", ["中国海大", "海大"]),
    ("中国政法大学", "China University of Political Science and Law", ["法大"]),
    ("中央民族大学", "Minzu University of China", ["民大"]),
    ("东北师范大学", "Northeast Normal University", ["东北师大"]),
    ("华中师范大学", "Central China Normal University", ["华中师大"]),
    ("陕西师范大学", "Shaanxi Normal University", ["陕师大"]),
    ("西南大学", "Southwest University", ["西南"]),
    ("南京师范大学", "Nanjing Normal University", ["南师大"]),
    ("湖南师范大学", "Hunan Normal University", ["湖南师大"]),
    ("华南师范大学", "South China Normal University", ["华南师大"]),
    ("首都师范大学", "Capital Normal University", ["首师大"]),
    ("浙江工业大学", "Zhejiang University of Technology", ["浙工大"]),
    ("广东工业大学", "Guangdong University of Technology", ["广工"]),
    ("宁波大学", "Ningbo University", ["宁大"]),
    ("江苏大学", "Jiangsu University", ["江大"]),
    ("扬州大学", "Yangzhou University", ["扬大"]),
    ("湘潭大学", "Xiangtan University", ["湘大"]),
    ("武汉理工大学", "Wuhan University of Technology", ["武理工"]),
    ("太原理工大学", "Taiyuan University of Technology", ["太原理工"]),
    ("燕山大学", "Yanshan University", ["燕大"]),
    ("河南大学", "Henan University", ["河大"]),
    ("安徽大学", "Anhui University", ["安大"]),
    ("西南交通大学", "Southwest Jiaotong University", ["西南交大"]),
    ("西南石油大学", "Southwest Petroleum University", ["西南石油"]),
    ("四川农业大学", "Sichuan Agricultural University", ["川农"]),
    ("四川师范大学", "Sichuan Normal University", ["川师"]),
    ("西南财经大学", "Southwestern University of Finance and Economics", ["西财"]),
    ("成都理工大学", "Chengdu University of Technology", ["成理"]),
    ("重庆医科大学", "Chongqing Medical University", ["重医"]),
    ("南方医科大学", "Southern Medical University", ["南医大"]),
    ("广州医科大学", "Guangzhou Medical University", ["广医"]),
    ("广州中医药大学", "Guangzhou University of Chinese Medicine", ["广中医"]),
    ("华南农业大学", "South China Agricultural University", ["华农"]),
    ("南京农业大学", "Nanjing Agricultural University", ["南农"]),
    ("华中农业大学", "Huazhong Agricultural University", ["华中农大"]),
    ("西北农林科技大学", "Northwest A&F University", ["西农"]),
    ("西安建筑科技大学", "Xi'an University of Architecture and Technology", ["西建大"]),
    ("陕西科技大学", "Shaanxi University of Science and Technology", ["陕科大"]),
    ("西安理工大学", "Xi'an University of Technology", ["西理工"]),
    ("长安大学", "Chang'an University", ["长大"]),
    ("西北大学", "Northwest University", ["西北"]),
    ("宁波诺丁汉大学", "University of Nottingham Ningbo China", []),
    ("昆山杜克大学", "Duke Kunshan University", []),
    ("上海纽约大学", "New York University Shanghai", []),
]

# Chinese place / discipline chunks used to compose an English alias for
# universities not explicitly listed above.
_CN_CHUNKS = {
    "中国": "China", "中华": "China", "华东": "East China", "华南": "South China",
    "华北": "North China", "华中": "Central China", "西北": "Northwest",
    "东北": "Northeast", "西南": "Southwest", "中南": "Central South",
    "北京": "Beijing", "上海": "Shanghai", "天津": "Tianjin", "重庆": "Chongqing",
    "南京": "Nanjing", "杭州": "Hangzhou", "苏州": "Suzhou", "武汉": "Wuhan",
    "西安": "Xi'an", "成都": "Chengdu", "广州": "Guangzhou", "深圳": "Shenzhen",
    "厦门": "Xiamen", "青岛": "Qingdao", "大连": "Dalian", "哈尔滨": "Harbin",
    "长春": "Changchun", "沈阳": "Shenyang", "济南": "Jinan", "郑州": "Zhengzhou",
    "长沙": "Changsha", "合肥": "Hefei", "福州": "Fuzhou", "昆明": "Kunming",
    "兰州": "Lanzhou", "太原": "Taiyuan", "石家庄": "Shijiazhuang", "南昌": "Nanchang",
    "贵阳": "Guiyang", "南宁": "Nanning", "海口": "Haikou", "乌鲁木齐": "Urumqi",
    "拉萨": "Lhasa", "银川": "Yinchuan", "西宁": "Xining", "呼和浩特": "Hohhot",
    "四川": "Sichuan", "江苏": "Jiangsu", "浙江": "Zhejiang", "山东": "Shandong",
    "湖北": "Hubei", "湖南": "Hunan", "广东": "Guangdong", "广西": "Guangxi",
    "福建": "Fujian", "河南": "Henan", "河北": "Hebei", "山西": "Shanxi",
    "陕西": "Shaanxi", "辽宁": "Liaoning", "吉林": "Jilin", "黑龙江": "Heilongjiang",
    "云南": "Yunnan", "贵州": "Guizhou", "甘肃": "Gansu", "青海": "Qinghai",
    "宁夏": "Ningxia", "新疆": "Xinjiang", "西藏": "Tibet", "海南": "Hainan",
    "安徽": "Anhui", "江西": "Jiangxi", "香港": "Hong Kong", "澳门": "Macau",
    "台湾": "Taiwan", "师范": "Normal", "科技": "Science and Technology",
    "理工": "Technology", "工业": "Technology", "农业": "Agricultural",
    "林业": "Forestry", "医科": "Medical", "医药": "Medical", "中医药": "Chinese Medicine",
    "财经": "Finance and Economics", "政法": "Political Science and Law",
    "外国语": "Foreign Languages", "民族": "Minzu", "交通": "Jiaotong",
    "石油": "Petroleum", "地质": "Geosciences", "矿业": "Mining and Technology",
    "海洋": "Ocean", "航空航天": "Aeronautics and Astronautics",
    "电子科技": "Electronic Science and Technology", "邮电": "Posts and Telecommunications",
    "水利": "Water Resources and Electric Power", "电力": "Electric Power",
    "化工": "Chemical Technology", "建筑": "Architecture", "艺术": "Arts",
    "体育": "Sport", "音乐": "Music", "美术": "Fine Arts", "传媒": "Communication",
    "警察": "Police", "公安": "Public Security", "军事": "Military", "国防": "Defense",
    "信息": "Information", "工程": "Engineering", "技术": "Technology",
    "职业": "Vocational", "应用": "Applied", "开放": "Open", "城市": "City",
    "大学": "University", "学院": "College", "研究院": "Research Institute",
    "研究所": "Institute", "科学院": "Academy of Sciences", "学校": "School",
}

_CN_ALIAS_TO_CANON: dict[str, tuple[str, str]] = {}
_EN_ALIAS_TO_CANON: dict[str, tuple[str, str]] = {}
for _cn, _en, _extras in _UNIVERSITY_GROUPS:
    _CN_ALIAS_TO_CANON[_cn] = (_cn, _en)
    _EN_ALIAS_TO_CANON[_en.casefold()] = (_cn, _en)
    for _extra in _extras:
        if re.search(r"[\u4e00-\u9fff]", _extra):
            _CN_ALIAS_TO_CANON[_extra] = (_cn, _en)
        else:
            _EN_ALIAS_TO_CANON[_extra.casefold()] = (_cn, _en)

_CN_INSTITUTION_ALIASES = sorted(_CN_ALIAS_TO_CANON, key=len, reverse=True)
_EN_INSTITUTION_ALIASES = sorted(_EN_ALIAS_TO_CANON, key=len, reverse=True)

_DEPARTMENT_SUBJECTS = {
    "化学": ["Chemistry"], "化学工程": ["Chemical Engineering"],
    "化学工程与技术": ["Chemical Engineering and Technology"], "化工": ["Chemical Engineering"],
    "材料": ["Materials Science", "Materials"], "材料科学与工程": ["Materials Science and Engineering"],
    "材料科学": ["Materials Science"], "材料物理": ["Materials Physics"],
    "材料化学": ["Materials Chemistry"], "高分子材料": ["Polymer Materials"],
    "高分子": ["Polymer Science"], "物理": ["Physics"], "数学": ["Mathematics"],
    "生物": ["Biology"], "生命科学": ["Life Sciences"], "生命": ["Life Sciences"],
    "医学": ["Medicine", "Medical"], "基础医学": ["Basic Medical Sciences"],
    "临床医学": ["Clinical Medicine"], "药学": ["Pharmacy", "Pharmaceutical Sciences"],
    "制药": ["Pharmaceutical Engineering"], "中药": ["Chinese Materia Medica"],
    "计算机": ["Computer Science"], "计算机科学与技术": ["Computer Science and Technology"],
    "软件": ["Software Engineering"], "软件工程": ["Software Engineering"],
    "电子": ["Electronic Science and Engineering", "Electronics"],
    "电子信息": ["Electronic Information"], "信息": ["Information Science", "Information"],
    "电气": ["Electrical Engineering"], "机械": ["Mechanical Engineering"],
    "能源": ["Energy"], "能源化学": ["Energy Chemistry"],
    "环境": ["Environmental Science", "Environment"],
    "环境科学与工程": ["Environmental Science and Engineering"],
    "环境科学": ["Environmental Science"], "环境工程": ["Environmental Engineering"],
    "资源": ["Resources"], "资源与环境": ["Resources and Environment"],
    "地球": ["Earth Sciences"], "地球科学": ["Earth Sciences"],
    "地理": ["Geography"], "地理科学": ["Geographical Science"],
    "经济": ["Economics"], "管理": ["Management"],
    "工商管理": ["Business Administration"], "公共管理": ["Public Administration"],
    "法学": ["Law"], "法律": ["Law"], "文学": ["Literature"], "历史": ["History"],
    "哲学": ["Philosophy"], "外国语": ["Foreign Languages"], "外语": ["Foreign Languages"],
    "教育": ["Education"], "心理": ["Psychology"], "新闻": ["Journalism"],
    "传播": ["Communication"], "艺术": ["Arts"], "设计": ["Design"],
    "建筑": ["Architecture"], "土木": ["Civil Engineering"], "水利": ["Hydraulic Engineering"],
    "航空": ["Aeronautics"], "航天": ["Astronautics"], "自动化": ["Automation"],
    "仪器": ["Instrumentation"], "光电": ["Optoelectronics"], "微电子": ["Microelectronics"],
    "集成电路": ["Integrated Circuits"], "人工智能": ["Artificial Intelligence"],
    "大数据": ["Big Data"], "统计": ["Statistics"], "公共卫生": ["Public Health"],
    "护理": ["Nursing"], "口腔": ["Stomatology", "Dentistry"], "食品": ["Food Science"],
    "农业": ["Agriculture"], "动物": ["Animal Science"], "植物": ["Plant Science"],
    "海洋": ["Oceanography", "Marine Science"], "大气": ["Atmospheric Science"],
    "地质": ["Geology"], "力学": ["Mechanics"], "核": ["Nuclear Science"],
    "冶金": ["Metallurgy"], "矿业": ["Mining"], "石油": ["Petroleum"],
    "纺织": ["Textile"], "轻工": ["Light Industry"], "交通": ["Transportation"],
    "船舶": ["Naval Architecture"], "生物医学": ["Biomedical Engineering"],
    "生物医学工程": ["Biomedical Engineering"], "生物工程": ["Bioengineering"],
    "生物化工": ["Biochemical Engineering"], "马克思主义": ["Marxism"],
    "体育": ["Physical Education", "Sport"], "音乐": ["Music"], "美术": ["Fine Arts"],
    "戏剧": ["Drama"], "影视": ["Film and Television"], "国际关系": ["International Relations"],
    "政治": ["Political Science"], "社会学": ["Sociology"], "民族": ["Ethnic Studies"],
    "档案": ["Archives"], "图书": ["Library Science"], "情报": ["Information Science"],
    "旅游": ["Tourism"], "物流": ["Logistics"], "会计": ["Accounting"],
    "金融": ["Finance"], "财政": ["Public Finance"], "税务": ["Taxation"],
    "审计": ["Auditing"], "保险": ["Insurance"], "国际贸易": ["International Trade"],
    "工程管理": ["Engineering Management"], "项目管理": ["Project Management"],
    "工业工程": ["Industrial Engineering"], "安全": ["Safety Engineering"],
    "消防": ["Fire Protection"], "应急": ["Emergency Management"],
    "标准化": ["Standardization"], "知识产权": ["Intellectual Property"],
    "电子商务": ["E-commerce"], "市场营销": ["Marketing"], "人力资源": ["Human Resources"],
    "财务管理": ["Financial Management"], "网络空间安全": ["Cyberspace Security"],
    "密码": ["Cryptography"], "通信": ["Communication Engineering"],
    "控制": ["Control Science and Engineering"], "遥感": ["Remote Sensing"],
    "测绘": ["Surveying and Mapping"], "城乡规划": ["Urban and Rural Planning"],
    "风景园林": ["Landscape Architecture"], "林学": ["Forestry"], "园艺": ["Horticulture"],
    "植物保护": ["Plant Protection"], "畜牧": ["Animal Husbandry"],
    "兽医": ["Veterinary Medicine"], "水产": ["Aquaculture"], "生态": ["Ecology"],
    "地球物理": ["Geophysics"], "地球化学": ["Geochemistry"],
    "海洋科学": ["Marine Science"], "大气科学": ["Atmospheric Science"],
    "天文": ["Astronomy"], "空间": ["Space Science"], "核科学": ["Nuclear Science"],
    "无机": ["Inorganic Chemistry"], "分析化学": ["Analytical Chemistry"],
    "有机化学": ["Organic Chemistry"], "物理化学": ["Physical Chemistry"],
    "应用化学": ["Applied Chemistry"], "化学工艺": ["Chemical Technology"],
    "工业催化": ["Industrial Catalysis"], "催化": ["Catalysis"], "分子": ["Molecular Science"],
    "化学与化工": ["Chemistry and Chemical Engineering"], "电化学": ["Electrochemistry"],
    "量子化学": ["Quantum Chemistry"], "计算化学": ["Computational Chemistry"],
    "食品科学": ["Food Science"], "食品科学与工程": ["Food Science and Engineering"],
}

_CN_DEPT_SUFFIXES = ("学院", "系", "学部", "教研室", "研究中心", "研究所", "中心", "实验室")
_CN_DISCIPLINE_HINTS = tuple(sorted(_DEPARTMENT_SUBJECTS, key=len, reverse=True))

# ---------------------------------------------------------------------------
# Topic words used to keep ordinary topic queries from looking like names.
# ---------------------------------------------------------------------------

_TOPIC_WORDS_CN = (
    "催化", "树脂", "环氧", "材料", "化学", "化工", "物理", "数学", "生物", "医学",
    "药物", "电池", "吸附", "分离", "扩散", "机理", "性能", "制备", "表征", "应用",
    "研究", "进展", "综述", "模拟", "计算", "合成", "结构", "性质", "反应", "聚合物",
    "框架", "纳米", "器件", "传感", "能源", "环境", "水处理", "光催化", "电催化",
    "有机", "无机", "分析", "工艺", "工程", "设计", "优化", "模型", "算法", "网络",
    "数据", "学习", "系统", "控制", "信号", "图像", "通信", "电力", "机械", "制造",
    "经济", "管理", "法律", "教育", "金属", "晶体", "多孔", "储能", "光伏", "半导体",
    "超导", "磁性", "光学", "电子", "力学", "热学", "声学", "流体", "颗粒", "涂层",
    "薄膜", "纤维", "复合材料", "合金", "陶瓷", "玻璃", "水泥", "混凝土", "塑料",
    "橡胶", "染料", "颜料", "农药", "肥料", "食品", "药品", "基因", "蛋白", "细胞",
    "免疫", "肿瘤", "疾病", "诊断", "治疗", "深度学习", "机器学习", "人工智能", "大数据",
    "安全", "隐私", "区块链", "量子", "气候", "生态", "农业", "土壤", "水资源", "污染",
    "修复", "反应器", "传递", "热力学", "动力学", "微观", "宏观", "介观", "分子", "原子",
    "光谱", "质谱", "核磁", "色谱", "电化学", "光电", "磁电", "热电", "压电", "铁电",
    "拓扑", "超分子", "配位", "金属有机", "共价有机", "钙钛矿", "二维材料", "石墨烯",
    "碳纳米管", "生物质", "聚合", "降解", "氧化", "还原", "加氢", "脱氢", "重整",
    "裂化", "异构化", "水合", "水解", "酯化", "酰胺化", "卤化", "硝化", "磺化",
    "烷基化", "酰基化", "偶联", "环化", "开环", "交联", "固化", "改性", "掺杂",
    "复合", "组装", "自组装", "界面", "表面", "缺陷", "晶界", "相变", "传质", "传热",
    "流体力学", "反应工程", "分离工程", "过程", "系统工程", "仿真", "建模", "预测",
    "筛选", "高通量", "数据库", "数据挖掘", "神经网络", "图神经网络", "语言模型",
    "大模型", "智能体", "密度泛函", "分子动力学", "蒙特卡洛", "有限元", "计算流体力学",
    "材料基因组", "材料信息学", "化学信息学", "生物信息学", "扩散机理", "微观扩散",
)

_TOPIC_WORDS_EN = {
    "epoxy", "resin", "resins", "diffusion", "mechanism", "mechanisms", "mof", "mofs",
    "metal", "organic", "framework", "frameworks", "adsorption", "separation", "catalysis",
    "catalyst", "catalysts", "catalytic", "reaction", "reactions", "synthesis", "material",
    "materials", "polymer", "polymers", "battery", "batteries", "energy", "solar",
    "perovskite", "perovskites", "nanoparticle", "nanoparticles", "nanomaterial",
    "nanomaterials", "graphene", "membrane", "membranes", "protein", "proteins", "gene",
    "genes", "cell", "cells", "cancer", "drug", "drugs", "machine", "learning", "deep",
    "neural", "network", "networks", "algorithm", "algorithms", "model", "models",
    "simulation", "simulations", "computation", "computational", "density", "functional",
    "theory", "molecular", "dynamics", "kinetics", "thermodynamics", "electrochemistry",
    "photocatalysis", "electrocatalysis", "oxidation", "reduction", "polymerization",
    "characterization", "spectroscopy", "microscopy", "properties", "property",
    "performance", "application", "applications", "review", "reviews", "study", "studies",
    "research", "papers", "paper", "publications", "publication", "works", "work",
    "articles", "article", "science", "sciences", "engineering", "chemistry", "physics",
    "biology", "medicine", "environment", "environmental", "water", "treatment",
    "pollution", "climate", "ecology", "agriculture", "soil", "sensor", "sensors",
    "device", "devices", "semiconductor", "semiconductors", "alloy", "alloys", "ceramic",
    "ceramics", "glass", "cement", "concrete", "plastic", "rubber", "coating", "coatings",
    "film", "films", "fiber", "fibers", "composite", "composites", "nanocrystal",
    "nanocrystals", "zeolite", "zeolites", "covalent", "coordination", "supramolecular",
    "biomass", "degradation", "hydrogen", "oxygen", "nitrogen", "carbon", "dioxide",
    "capture", "storage", "conversion", "transport", "transfer", "interface", "surface",
    "defect", "defects", "phase", "crystal", "crystals", "structure", "structures",
    "screening", "database", "databases", "informatics", "cheminformatics",
    "bioinformatics", "genomics", "proteomics", "diagnosis", "therapy", "disease",
    "diseases", "immune", "immunity", "antibody", "antibodies", "vaccine", "vaccines",
    "clinical", "trial", "trials", "patient", "patients", "population", "epidemiology",
    "production", "evolution", "graph", "attention", "ion", "ions", "lithium", "sodium",
    "traffic", "flow", "glacier", "glaciers", "melting", "climate", "weather", "temperature",
    "pressure", "concentration", "kinetic", "dynamic", "optical", "electronic", "magnetic",
    "thermal", "mechanical", "chemical", "biological", "medical", "clinical", "industrial",
    "sustainable", "renewable", "green", "clean", "water", "air", "soil", "carbon", "nitrogen",
    "hydrogen", "oxygen", "ammonia", "methane", "ethylene", "ethane", "propylene", "benzene",
    "epoxy", "resin", "polymer", "composite", "coating", "membrane", "catalyst", "battery",
    "solar", "photovoltaic", "wind", "nuclear", "fusion", "fission", "plasma", "laser",
    "sensor", "imaging", "diagnosis", "treatment", "therapy", "vaccine", "drug", "protein",
    "enzyme", "antibody", "cell", "tissue", "organ", "brain", "heart", "cancer", "tumor",
    "infection", "inflammation", "metabolism", "genetics", "genomics", "proteomics",
    "ecology", "evolution", "biodiversity", "ecosystem", "agriculture", "crop", "yield",
    "nanotechnology", "nanoscience", "nanomedicine", "biomaterials", "electronics", "photonics",
    "spintronics", "superconductivity", "semiconductor", "microelectronics", "optoelectronics",
    "telecommunication", "communication", "information", "intelligence", "learning", "vision",
    "language", "speech", "robotics", "automation", "control", "optimization", "simulation",
    "modeling", "computation", "analysis", "synthesis", "fabrication", "characterization",
    "spectroscopy", "microscopy", "chromatography", "electrochemistry", "photocatalysis",
    "electrocatalysis", "catalysis", "adsorption", "separation", "diffusion", "transport",
    "thermodynamics", "kinetics", "dynamics", "mechanics", "optics", "acoustics",
}

# ---------------------------------------------------------------------------
# Regexes / helpers
# ---------------------------------------------------------------------------

_CJK = r"\u3400-\u4dbf\u4e00-\u9fff"
_ORCID_ANY_RE = re.compile(
    r"(?:https?://(?:www\.)?orcid\.org/|orcid\s*[:：]?\s*)?"
    r"(\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{3}[\dXx])",
    re.I,
)
_AUTHOR_ID_RE = re.compile(r"(?:https?://(?:www\.)?openalex\.org/)?(?<![A-Za-z0-9])(A\d{3,})(?![A-Za-z0-9])")
_TITLE_RE = re.compile(
    r"(?:副教授|教授|副研究员|研究员|助理教授|特聘教授|讲席教授|讲师|院士|博士|老师|"
    r"课题组负责人|"
    r"(?<![A-Za-z])(?:Professor|Prof\.?|Dr\.?|Lecturer|Researcher|Scientist|PI)(?![A-Za-z]))",
    re.I,
)
_AUTHOR_WORD_RE = re.compile(
    r"(?:作者|教授|老师|博士|研究员|"
    r"(?<![A-Za-z])(?:authors?|researchers?|scholars?|PI)(?![A-Za-z]))",
    re.I,
)
_PUBLISH_VERB_RE = re.compile(
    r"(?:发表|撰写|合著|合作发表|共同发表|"
    r"(?<![A-Za-z])(?:published|wrote)(?![A-Za-z]))",
    re.I,
)
_POSSESSIVE_RE = re.compile(r"(?:'s|’s)\s*(?:papers?|publications?|works?|articles?|research|studies)", re.I)
_BY_AUTHOR_RE = re.compile(r"\b(?:by|author|authors?)\s*[:：]?\s+[A-Za-z]", re.I)

_EMPTY = {
    "is_author": False,
    "authors": [],
    "role": "any",
    "year_from": 0,
    "year_to": 0,
    "topic": "",
    "cas": [],
    "jcr": [],
    "type": "",
}


def _empty_intent() -> dict:
    return {
        "is_author": False,
        "authors": [],
        "role": "any",
        "year_from": 0,
        "year_to": 0,
        "topic": "",
        "cas": [],
        "jcr": [],
        "type": "",
    }


def _clean_text(value) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(text.split()).strip()


def normalize_orcid(raw) -> str:
    text = str(raw or "").strip()
    text = re.sub(r"^https?://(?:www\.)?orcid\.org/", "", text, flags=re.I)
    text = re.sub(r"^orcid\s*[:：]?\s*", "", text, flags=re.I)
    text = re.sub(r"[\s-]+", "", text).upper()
    if len(text) != 16 or not text[:-1].isdigit() or text[-1] not in "0123456789X":
        return ""
    normalized = "-".join([text[0:4], text[4:8], text[8:12], text[12:16]])
    return normalized if re.fullmatch(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", normalized) else ""


def _cut(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    merged = []
    for start, end in sorted(spans):
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    pieces = []
    cursor = 0
    for start, end in merged:
        pieces.append(text[cursor:start])
        pieces.append(" | ")
        cursor = max(cursor, end)
    pieces.append(text[cursor:])
    return "".join(pieces)


def _contains_cjk(text: str) -> bool:
    return bool(re.search(rf"[{_CJK}]", text or ""))


def _translate_cn_institution(name: str) -> str:
    """Compose a conservative English alias from known Chinese chunks."""
    text = name.strip()
    if not _contains_cjk(text):
        return ""
    suffix = ""
    for cn_suffix, en_suffix in (
        ("科学院大学", "Academy of Sciences"),
        ("科学院", "Academy of Sciences"),
        ("工程院", "Academy of Engineering"),
        ("研究院", "Research Institute"),
        ("研究所", "Institute"),
        ("大学", "University"),
        ("学院", "College"),
        ("学校", "School"),
    ):
        if text.endswith(cn_suffix):
            suffix = en_suffix
            text = text[: -len(cn_suffix)]
            break
    if not suffix:
        return ""
    # Split remaining prefix greedily into known Chinese chunks.
    chunks = []
    i = 0
    while i < len(text):
        matched = ""
        for key in sorted(_CN_CHUNKS, key=len, reverse=True):
            if key == "大学" or key == "学院" or key == "研究院" or key == "研究所" or key == "科学院" or key == "学校":
                continue
            if text.startswith(key, i):
                matched = key
                break
        if not matched:
            return ""
        chunks.append(_CN_CHUNKS[matched])
        i += len(matched)
    if not chunks:
        return ""
    return " ".join(chunks + [suffix]).strip()


def institution_aliases(name: str) -> list[str]:
    """Return normalized local alias candidates for an institution name."""
    text = _clean_text(name)
    if not text:
        return []
    out: list[str] = []

    def add(value: str) -> None:
        value = _clean_text(value)
        if value and value.casefold() not in {x.casefold() for x in out}:
            out.append(value)

    add(text)
    if text in _CN_ALIAS_TO_CANON:
        cn, en = _CN_ALIAS_TO_CANON[text]
        add(cn)
        add(en)
    if text.casefold() in _EN_ALIAS_TO_CANON:
        cn, en = _EN_ALIAS_TO_CANON[text.casefold()]
        add(cn)
        add(en)
    if _contains_cjk(text) and text not in _CN_ALIAS_TO_CANON:
        translated = _translate_cn_institution(text)
        if translated:
            add(translated)
        # Also try dropping a leading/trailing university word for known alias.
        for alias in _CN_INSTITUTION_ALIASES:
            if alias in text and alias != text and len(alias) >= 3:
                cn, en = _CN_ALIAS_TO_CANON[alias]
                add(cn)
                add(en)
                break
    return out


def department_aliases(name: str) -> list[str]:
    text = _clean_text(name)
    if not text:
        return []
    out: list[str] = []

    def add(value: str) -> None:
        value = _clean_text(value)
        if value and value.casefold() not in {x.casefold() for x in out}:
            out.append(value)

    add(text)
    if _contains_cjk(text):
        subject = text
        for suffix in _CN_DEPT_SUFFIXES:
            if subject.endswith(suffix):
                subject = subject[: -len(suffix)]
                break
        subject = subject.strip()
        if subject in _DEPARTMENT_SUBJECTS:
            for en in _DEPARTMENT_SUBJECTS[subject]:
                for prefix in ("College of", "School of", "Department of", "Faculty of", "Division of"):
                    add(f"{prefix} {en}")
                add(en)
        else:
            # Try the longest known subject contained in the department name.
            for key in _CN_DISCIPLINE_HINTS:
                if key in text and len(key) >= 2:
                    for en in _DEPARTMENT_SUBJECTS[key]:
                        for prefix in ("College of", "School of", "Department of"):
                            add(f"{prefix} {en}")
                        add(en)
                    break
    else:
        match = re.match(r"(?:college|school|department|faculty|division)\s+of\s+(.+)", text, re.I)
        if match:
            subject = match.group(1).strip()
            add(subject)
            for prefix in ("College of", "School of", "Department of", "Faculty of", "Division of"):
                add(f"{prefix} {subject}")
    return out


# ---------------------------------------------------------------------------
# Extraction stages
# ---------------------------------------------------------------------------

def _extract_identity_tokens(text: str) -> tuple[str, str, str, list[tuple[int, int]]]:
    """Extract ORCID/OpenAlex author id and return working text without them."""
    orcid = ""
    author_id = ""
    spans: list[tuple[int, int]] = []
    for match in _ORCID_ANY_RE.finditer(text):
        normalized = normalize_orcid(match.group(1))
        if normalized:
            if not orcid:
                orcid = normalized
            spans.append(match.span())
            break
    for match in _AUTHOR_ID_RE.finditer(text):
        aid = match.group(1).upper()
        # Avoid matching short alphanumeric fragments such as "A4纸".
        if len(aid) < 4:
            continue
        if not author_id:
            author_id = aid
        spans.append(match.span())
        break
    working = _cut(text, spans)
    return orcid, author_id, working, spans


def _clean_topic(value: str) -> str:
    text = _clean_text(value)
    text = re.sub(r"^[\s:：,，。；;、\-]+|[\s:：,，。；;、\-]+$", "", text)
    text = re.sub(r"(?:的)?(?:论文|文献|文章|研究|研究成果|成果|期刊|出版物|著作|工作)$", "", text).strip()
    text = re.sub(r"^(?:关于|有关|涉及|针对|围绕|对于)\s*", "", text).strip()
    text = re.sub(r"[\(（][\s|,，;；\-–—]*[\)）]", " ", text)
    text = re.sub(r"\s*\|\s*", " ", text)
    while re.search(r"(?:的|和|与|及)\s*$", text):
        text = re.sub(r"\s*(?:的|和|与|及)\s*$", "", text).strip()
    text = re.sub(r"[\s\(（\[\-–—|]+$", "", text)
    text = " ".join(text.split()).strip(" ,，;；:：、-|")
    if len(text) > 120:
        text = text[:120].strip()
    if not text or text in _TOPIC_WORDS_CN and len(text) <= 1:
        return ""
    return text


def _extract_topic(text: str) -> tuple[str, str]:
    """Extract an explicit topic phrase and remove it from working text."""
    cn_patterns = [
        re.compile(r"(?:关于|有关|涉及|针对|围绕|对于)\s*(.+?)\s*的?\s*(?:论文|文献|文章|研究|研究成果|成果|期刊|出版物|著作|工作|综述)", re.S),
        re.compile(r"(?<!副)研究(?!员|生|所|院)\s*(.+?)\s*的\s*(?:论文|文献|文章|研究|成果|工作|综述)", re.S),
        re.compile(r"(?:在|于)\s*(.+?)\s*(?:方面|领域|方向)\s*的?\s*(?:论文|文献|文章|研究|成果|工作|综述)?", re.S),
        re.compile(r"(?:关于|有关|涉及|针对|围绕|对于)\s*([^，,。；;|]{1,80})$", re.S),
    ]
    en_pattern = re.compile(
        r"(?:^|[\s,;])(?:on|about|regarding|related\s+to|in\s+the\s+(?:field|area|topic)\s+of|"
        r"on\s+the\s+topic\s+of)\s+(.+?)(?=\s+(?:by|from|at)\s+[A-Za-z]|\s+(?:19|20)\d{2}\b|"
        r"\s+(?:corresponding|first)\b|[,;|]|$)",
        re.I | re.S,
    )
    topic = ""
    spans: list[tuple[int, int]] = []
    for pattern in cn_patterns:
        match = pattern.search(text)
        if match:
            candidate = _clean_topic(match.group(1))
            if candidate:
                topic = candidate
                spans.append(match.span())
                break
    if not topic:
        match = en_pattern.search(text)
        if match:
            candidate = _clean_topic(match.group(1))
            if candidate:
                topic = candidate
                spans.append(match.span())
    return topic, _cut(text, spans)


_CN_NUM = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
    "七": 7, "八": 8, "九": 9, "十": 10,
}
_EN_NUM = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}


def _parse_number(value: str) -> int:
    value = value.strip().lower()
    if value.isdigit():
        return int(value)
    if value in _CN_NUM:
        return _CN_NUM[value]
    if value in _EN_NUM:
        return _EN_NUM[value]
    if value.startswith("十") and len(value) == 2 and value[1] in _CN_NUM:
        return 10 + _CN_NUM[value[1]]
    return 0


def _valid_year(value: int) -> bool:
    return 1900 <= value <= 2100


def _extract_years(text: str) -> tuple[int, int, str]:
    year_from = 0
    year_to = 0
    current = date.today().year
    working = text

    # Explicit ranges first.
    range_re = re.compile(
        r"(?<!\d)((?:19|20)\d{2})\s*(?:年)?\s*(?:[-–—~～至到]|\bto\b)\s*((?:19|20)\d{2})\s*(?:年)?(?!\d)",
        re.I,
    )

    def range_repl(match):
        nonlocal year_from, year_to
        y1, y2 = int(match.group(1)), int(match.group(2))
        if _valid_year(y1) and _valid_year(y2):
            if y1 > y2:
                y1, y2 = y2, y1
            year_from, year_to = y1, y2
            return " | "
        return match.group(0)

    working = range_re.sub(range_repl, working)

    def replace(pattern, repl, flags=re.I):
        nonlocal working
        def inner(match):
            result = repl(match)
            return " | " if result else match.group(0)
        working = re.sub(pattern, inner, working, flags=flags)

    # Relative "last N years" / "近 N 年".
    def rel_cn(match):
        nonlocal year_from, year_to
        n = _parse_number(match.group(1))
        if 1 <= n <= 100:
            year_from, year_to = current - n + 1, current
            return True
        return False

    replace(r"(?:近|最近|过去)\s*([一二两三四五六七八九十\d]+)\s*年", rel_cn)

    def rel_en(match):
        nonlocal year_from, year_to
        n = _parse_number(match.group(1))
        if 1 <= n <= 100:
            year_from, year_to = current - n + 1, current
            return True
        return False

    replace(
        r"\b(?:last|past|recent)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+years?\b",
        rel_en,
    )

    def named_year(match, year):
        nonlocal year_from, year_to
        if not year_from and not year_to:
            year_from = year_to = year
        return True

    replace(r"今年|\bthis\s+year\b", lambda m: named_year(m, current))
    replace(r"去年|\blast\s+year\b", lambda m: named_year(m, current - 1))
    replace(r"前年", lambda m: named_year(m, current - 2))

    # Since patterns (inclusive lower bound, no upper requirement).
    def do_since(match):
        nonlocal year_from
        raw = match.group(1) or (match.group(2) if match.lastindex and match.lastindex >= 2 else "")
        try:
            y = int(raw)
        except (TypeError, ValueError):
            return match.group(0)
        if _valid_year(y):
            year_from = y
            return " | "
        return match.group(0)

    working = re.sub(
        r"((?:19|20)\d{2})\s*年?\s*(?:以来|至今|起|开始)|\b(?:since|from)\s+((?:19|20)\d{2})\b",
        do_since,
        working,
        flags=re.I,
    )

    def do_after(match):
        nonlocal year_from
        raw = match.group(1) or match.group(2)
        try:
            y = int(raw)
        except (TypeError, ValueError):
            return match.group(0)
        if _valid_year(y):
            year_from = y + 1 if re.search(r"以后|之后|after", match.group(0), re.I) else y
            return " | "
        return match.group(0)

    working = re.sub(
        r"((?:19|20)\d{2})\s*年?\s*(?:以后|之后|及以后)|\b(?:after|from)\s+((?:19|20)\d{2})\s*(?:onwards?)?\b",
        do_after,
        working,
        flags=re.I,
    )

    def do_before(match):
        nonlocal year_to
        raw = match.group(1) or match.group(2)
        try:
            y = int(raw)
        except (TypeError, ValueError):
            return match.group(0)
        if _valid_year(y):
            year_to = y - 1 if re.search(r"以前|之前|before|prior", match.group(0), re.I) else y
            return " | "
        return match.group(0)

    working = re.sub(
        r"((?:19|20)\d{2})\s*年?\s*(?:以前|之前|前)|\b(?:before|prior\s+to|until|up\s+to)\s+((?:19|20)\d{2})\b",
        do_before,
        working,
        flags=re.I,
    )

    def do_single(match):
        nonlocal year_from, year_to
        raw = match.group(1)
        try:
            y = int(raw)
        except (TypeError, ValueError):
            return match.group(0)
        if not _valid_year(y):
            return match.group(0)
        if not year_from and not year_to:
            year_from = year_to = y
            return " | "
        return match.group(0)

    working = re.sub(r"(?<!\d)((?:19|20)\d{2})\s*年?(?!\d)", do_single, working)
    working = re.sub(r"\b((?:19|20)\d{2})\b", do_single, working)

    if year_from and year_to and year_from > year_to:
        year_from, year_to = year_to, year_from
    return year_from, year_to, working


def _extract_role(text: str) -> tuple[str, str]:
    role = "any"
    spans: list[tuple[int, int]] = []
    corr = re.compile(
        r"(?:通讯作者|通信作者|通讯(?!录|地址)|corresponding\s*(?:author)?|corresponding-author)",
        re.I,
    )
    first = re.compile(r"(?:第一作者|一作|first\s*(?:author)?|first-author)", re.I)
    match = corr.search(text)
    if match:
        role = "corresponding"
        spans.append(match.span())
    else:
        match = first.search(text)
        if match:
            role = "first"
            spans.append(match.span())
    return role, _cut(text, spans)


def _extract_metrics(text: str) -> tuple[list[int], list[str], str]:
    cas: list[int] = []
    jcr: list[str] = []
    spans: list[tuple[int, int]] = []
    cn_num = {"一": 1, "二": 2, "三": 3, "四": 4, "1": 1, "2": 2, "3": 3, "4": 4}
    for match in re.finditer(r"中科院(?:分区)?(?:\s*[:：])?\s*([^，,。；;的]{0,40})", text):
        segment = match.group(1)
        zones = []
        for z in re.findall(r"([一二三四1-4])\s*区", segment):
            zones.append(cn_num[z])
        if not zones:
            for z in re.findall(r"(?<![A-Za-z0-9])([1-4])(?![0-9])", segment):
                zones.append(int(z))
        if zones:
            for zone in zones:
                if 1 <= zone <= 4 and zone not in cas:
                    cas.append(zone)
            spans.append(match.span())
    for match in re.finditer(r"JCR\s*(?:分区)?\s*[:：]?\s*([^，,。；;的]{0,40})", text, re.I):
        segment = match.group(1)
        qs = [int(x) for x in re.findall(r"Q\s*([1-4])", segment, re.I)]
        if not qs:
            qs = [cn_num[z] for z in re.findall(r"([一二三四1-4])\s*区", segment)]
        if not qs:
            qs = [int(z) for z in re.findall(r"(?<![A-Za-z0-9])([1-4])(?![0-9])", segment)]
        if qs:
            for q in qs:
                label = f"Q{q}"
                if label not in jcr:
                    jcr.append(label)
            spans.append(match.span())
    cas = sorted(cas)
    jcr = sorted(set(jcr))
    return cas, jcr, _cut(text, spans)


def _extract_type(text: str) -> tuple[str, str]:
    kind = ""
    spans: list[tuple[int, int]] = []
    negation = re.search(
        r"(?:不要|排除|不含|不包括|剔除|不是|并非|非)\s*(?:综述|review)|"
        r"(?<![A-Za-z])(?:excluding|exclude|not|non[-\s]?)\s*(?:reviews?|review\s+articles?)(?![A-Za-z])",
        text,
        re.I,
    )
    if negation:
        kind = "article"
        spans.append(negation.span())
    else:
        review = re.search(r"综述|(?<![A-Za-z])reviews?(?![A-Za-z])", text, re.I)
        if review:
            kind = "review"
            spans.append(review.span())
        else:
            article = re.search(
                r"研究性论文|研究论文|原创论文|论著|(?<![A-Za-z])research\s+articles?(?![A-Za-z])|(?<![A-Za-z])original\s+articles?(?![A-Za-z])|(?<![A-Za-z])articles?(?![A-Za-z])",
                text,
                re.I,
            )
            if article:
                kind = "article"
                spans.append(article.span())
    return kind, _cut(text, spans)


def _match_institution_department(text: str) -> tuple[str, str, str, bool, bool]:
    """Return (institution, department, working_text, had_inst, had_dept)."""
    working = text
    institution = ""
    department = ""
    spans: list[tuple[int, int]] = []

    # 1) Known Chinese aliases (longest first).
    for alias in _CN_INSTITUTION_ALIASES:
        pos = working.find(alias)
        if pos >= 0:
            cn, en = _CN_ALIAS_TO_CANON[alias]
            if not institution:
                institution = cn if _contains_cjk(alias) else en
            spans.append((pos, pos + len(alias)))
            break

    # 2) Known English aliases (case-insensitive, longest first).
    if not institution:
        lowered = working.casefold()
        for alias in _EN_INSTITUTION_ALIASES:
            pos = lowered.find(alias.casefold())
            if pos >= 0:
                # Avoid matching very short abbreviations inside ordinary words.
                if len(alias) <= 3 and not re.search(rf"(?<![A-Za-z]){re.escape(alias)}(?![A-Za-z])", working, re.I):
                    continue
                cn, en = _EN_ALIAS_TO_CANON[alias.casefold()]
                institution = en
                spans.append((pos, pos + len(alias)))
                break

    # 3) English department patterns (before generic institution matching).
    masked = working
    if spans:
        chars = list(masked)
        for start, end in spans:
            for idx in range(start, min(end, len(chars))):
                chars[idx] = " "
        masked = "".join(chars)

    if not department:
        dept_match = re.search(
            r"\b(?:Department|Dept\.?|School|College|Faculty|Division)\s+of\s+"
            r"[A-Za-z][A-Za-z& \-]{1,70}",
            masked,
            re.I,
        )
        if dept_match:
            raw = dept_match.group(0).strip()
            raw = re.split(r"\s+(?:at|from|by|in|on|for)\s+|\s*[,;]\s*", raw, maxsplit=1)[0].strip()
            if raw and raw.casefold() != institution.casefold():
                department = raw
                spans.append((dept_match.start(), dept_match.start() + len(raw)))

    # 4) Chinese department patterns after a known institution, or containing a
    #    discipline word.
    if not department:
        for match in re.finditer(rf"([{_CJK}]{{1,16}}?(?:学院|系|学部|教研室|研究中心))", masked):
            value = match.group(1)
            # Trim leading verbs/fillers from the capture.
            value = re.sub(
                r"^(?:找|查|搜|查询|搜索|查找|关于|有关|涉及|在|于|来自|的|和|与|及|是|为)+", "", value
            )
            if not value:
                continue
            if any(value == alias for alias in _CN_ALIAS_TO_CANON):
                continue
            has_discipline = any(hint in value for hint in _CN_DISCIPLINE_HINTS)
            starts_discipline = any(value.startswith(hint) for hint in _CN_DISCIPLINE_HINTS)
            follows_inst = bool(institution) and any(
                abs(match.start() - end) <= 3 for _, end in spans if institution
            )
            # A standalone "学院" whose leading word is not a discipline (e.g.
            # "呼和浩特民族学院") is an institution, not a department.
            if follows_inst or (has_discipline and starts_discipline):
                department = value
                spans.append((match.start(), match.end()))
                break

    # 5) Generic Chinese university / research institute.
    if not institution:
        generic = re.search(
            rf"([{_CJK}]{{2,14}}?(?:大学|科学院|工程院|研究院|研究所|重点实验室|实验室|研究中心))",
            working,
        )
        if generic:
            raw = re.sub(
                r"^(?:找|查|搜|查询|搜索|查找|关于|有关|涉及|在|于|来自|的|和|与|及|是|为|请|帮我)+",
                "",
                generic.group(1),
            )
            if raw and not any(raw == alias for alias in _CN_ALIAS_TO_CANON):
                institution = raw
                spans.append((generic.start(), generic.end()))
            elif raw in _CN_ALIAS_TO_CANON:
                institution = _CN_ALIAS_TO_CANON[raw][0]
                spans.append((generic.start(), generic.end()))

    # 6) Generic English institution (University / Institute / Academy / College).
    if not institution:
        generic_en = re.search(
            r"\b(?:[A-Z][A-Za-z&.'-]*\s+){0,6}(?:University|Institute|Academy|College)"
            r"(?:\s+of\s+(?:[A-Z][A-Za-z&.'-]*\s*){1,6})?",
            working,
        )
        if generic_en:
            raw = generic_en.group(0).strip()
            if not re.match(r"^(?:Department|School|College|Faculty|Division)\s+of\b", raw, re.I):
                institution = raw
                spans.append(generic_en.span())

    # A standalone Chinese college without a university: discipline word means
    # department; otherwise treat it as an institution.
    if not institution and not department:
        college = re.search(rf"([{_CJK}]{{2,14}}?(?:学院|学校))", working)
        if college:
            raw = re.sub(
                r"^(?:找|查|搜|查询|搜索|查找|关于|有关|涉及|在|于|来自|的|和|与|及|是|为|请|帮我)+",
                "",
                college.group(1),
            )
            if raw:
                starts_discipline = any(raw.startswith(hint) for hint in _CN_DISCIPLINE_HINTS)
                if starts_discipline and not raw.endswith("学校"):
                    department = raw
                else:
                    institution = raw
                spans.append(college.span())

    return institution, department, _cut(working, spans), bool(institution), bool(department)


# ---------------------------------------------------------------------------
# Name extraction
# ---------------------------------------------------------------------------

_CN_LEAD_FILLERS = sorted(
    [
        "找一下", "查一下", "搜索一下", "查找一下", "帮我找一下", "帮我查一下", "帮我搜索一下",
        "帮我找", "帮我查", "帮我搜索", "帮忙找一下", "帮忙查一下", "帮忙", "请帮我找一下",
        "请帮我", "麻烦帮我", "麻烦", "请", "我想找", "我想查", "想找", "想查", "想看", "我要找", "我要查",
        "查找", "查询", "搜索", "检索", "找", "查", "搜", "求", "看看", "列出", "获取", "下载",
        "谁是", "哪位", "有没有", "名叫", "叫做", "名字是", "姓名", "作者姓名", "作者名", "作者",
        "一个", "一位", "一名", "关于", "有关", "涉及", "针对", "围绕", "对于", "来自", "任职于",
        "就职于", "工作于", "毕业于", "现为", "现任", "作为", "的", "在", "于", "中", "上", "里",
        "所", "等", "所有", "全部", "以及", "和", "与", "及", "跟", "同", "是", "为", "系", "叫",
        "一个", "一下", "帮我", "帮忙", "请帮我", "麻烦",
    ],
    key=len,
    reverse=True,
)
_CN_TRAIL_FILLERS = sorted(
    [
        "的论文", "的文献", "的文章", "的研究成果", "的研究", "的成果", "的工作", "的出版物",
        "的著作", "的期刊论文", "的科研论文", "发表的论文", "发表论文", "发表的文献", "发表的文章",
        "发表的研究", "发表的成果", "发表的工作", "撰写论文", "撰写的论文", "合著的论文",
        "共同发表的论文", "合作发表的论文", "共同发表", "合作发表", "共同", "合作", "一起",
        "合著", "撰写", "发表过", "发表", "论文", "文献", "文章", "期刊论文", "科研论文",
        "研究成果", "成果", "出版物", "著作", "工作", "期刊", "方向", "领域", "方面", "内容",
        "主题", "题目", "课题组", "团队", "等人", "等", "的", "在", "于", "中", "上", "里",
        "所", "是", "为", "系", "老师", "教授", "副教授", "研究员", "副研究员", "讲师", "院士",
        "博士", "负责人", "最近", "近期", "最新", "近年", "目前", "现在", "当前", "以往",
    ],
    key=len,
    reverse=True,
)
_EN_LEAD_FILLERS = [
    "please", "find", "search for", "search", "look for", "lookup", "look up", "get", "list",
    "show", "give", "download", "who is", "papers by", "papers of", "papers from",
    "publications by", "publications of", "works by", "works of", "articles by", "articles of",
    "author", "authors", "researcher", "scholar", "professor", "prof.", "prof", "dr.", "dr",
    "lecturer", "the", "a", "an", "by", "of", "from", "at", "in", "on", "about", "for",
    "with", "and", "corresponding author", "corresponding", "first author", "first",
    "review", "reviews", "research article", "research", "article", "articles", "paper",
    "papers", "publication", "publications", "work", "works", "study", "studies",
]
_EN_TRAIL_FILLERS = [
    "'s papers", "’s papers", "'s publications", "’s publications", "'s works", "’s works",
    "'s articles", "’s articles", "'s research", "’s research", "'s", "’s", "et al.", "et al",
    "papers", "paper", "publications", "publication", "works", "work", "articles", "article",
    "research", "studies", "study", "literature", "professor", "prof.", "prof", "dr.", "dr",
    "corresponding author", "corresponding", "first author", "first", "author", "authors",
    "at", "from", "in", "of", "by", "on", "about", "for", "with", "the", "a", "an", "and",
    "or", "is", "are", "who", "that", "which", "review", "reviews", "article", "articles",
    "paper", "papers", "publication", "publications",
]
_EN_LEAD_FILLERS.sort(key=len, reverse=True)
_EN_TRAIL_FILLERS.sort(key=len, reverse=True)

_CN_TOPIC_WORD_CHECK = tuple(sorted(set(_TOPIC_WORDS_CN), key=len, reverse=True))


def _strip_cn_fillers(segment: str) -> str:
    text = segment.strip()
    changed = True
    while changed and text:
        changed = False
        for filler in _CN_LEAD_FILLERS:
            if text.startswith(filler):
                text = text[len(filler):].strip()
                changed = True
                break
    changed = True
    while changed and text:
        changed = False
        for filler in _CN_TRAIL_FILLERS:
            if text.endswith(filler):
                text = text[: -len(filler)].strip()
                changed = True
                break
        if text.endswith(("，", ",", "。", ".", "；", ";", "：", ":")):
            text = text[:-1].strip()
            changed = True
    return text.strip(" \t\r\n，,。.;；:：()（）[]【】")


def _strip_en_fillers(segment: str) -> str:
    text = segment.strip(" \t\r\n,.;:()[]")
    changed = True
    while changed and text:
        changed = False
        lowered = text.casefold()
        for filler in _EN_LEAD_FILLERS:
            if lowered == filler:
                text = ""
                changed = True
                break
            if lowered.startswith(filler) and (len(lowered) == len(filler) or not lowered[len(filler)].isalnum()):
                text = text[len(filler):].lstrip(" \t,.:;-")
                changed = True
                break
    changed = True
    while changed and text:
        changed = False
        lowered = text.casefold()
        for filler in _EN_TRAIL_FILLERS:
            if lowered.endswith(filler) and (
                filler.startswith(("'", "’")) or len(lowered) == len(filler)
                or not lowered[-len(filler) - 1].isalnum()
            ):
                text = text[: -len(filler)].rstrip(" \t,.:;-")
                changed = True
                break
        if text.endswith((",", ".", ";", ":")):
            text = text[:-1].strip()
            changed = True
    return text.strip(" \t\r\n,.;:()[]")


_NON_NAME_CN = {
    "石油", "石化", "石蜡", "石英", "石膏", "石墨", "石灰", "石灰石", "石棉",
    "发表", "撰写", "论文", "文献", "文章", "研究", "综述", "教授", "老师", "合作", "共同",
    "完成", "作者", "简介", "主页", "方向", "领域", "方面", "内容", "主题", "题目", "课题",
    "团队", "工作", "成果", "期刊", "出版", "科研", "学术", "最近", "近年", "以来", "目前",
    "现在", "主要", "从事", "专注", "聚焦", "关于", "有关", "涉及", "针对", "围绕", "对于",
    "所有", "全部", "以及", "帮忙", "一下", "我的", "我想", "需要", "查找", "查询", "搜索",
    "检索", "获取", "下载", "看看", "列出", "论文", "相关", "有关", "通讯", "第一", "分区",
    "中科院", "大学", "学院", "机构", "院系", "单位", "发表过", "合著", "代表", "代表作",
    "有哪些", "哪些", "名单", "列表", "教师", "导师", "人员", "博士后", "学生", "研究生",
    "成员", "联系方式", "邮箱", "电话", "地址", "主页", "简介", "方向", "课题组", "团队",
    "是谁", "什么", "哪些人", "教授们", "老师们", "学者", "专家",
    "高被引", "高影响", "高水平", "经典", "最新", "热点", "前沿", "核心", "顶级", "权威",
    "开放获取", "相关", "重要", "代表性", "论文列表", "文章列表",
}


_CN_COMPOUND_SURNAMES = {
    "欧阳", "司马", "上官", "诸葛", "东方", "皇甫", "尉迟", "公孙", "慕容", "令狐",
    "宇文", "长孙", "司徒", "司空", "夏侯", "轩辕", "钟离", "闾丘", "端木", "百里",
    "呼延", "东郭", "南门", "西门", "南宫", "独孤", "万俟", "闻人", "赫连", "澹台",
    "公羊", "公冶", "宗政", "濮阳", "淳于", "单于", "太叔", "申屠", "公仪", "拓跋",
    "夹谷", "段干", "东野", "羊舌", "微生", "梁丘", "左丘", "东门", "第五", "綦毋",
    "毌丘", "鲜于", "句龙",
}

_CN_SURNAMES = set(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏"
    "水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳酆鲍史唐费廉岑薛雷贺倪汤滕殷"
    "罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄和穆萧尹姚邵湛汪祁毛禹狄米贝明"
    "臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林刁"
    "钟徐邱骆高夏蔡田樊胡凌霍虞万支柯昝管卢莫经房裘缪干解应宗丁宣贲邓郁单杭洪包"
    "诸左石崔吉钮龚程嵇邢滑裴陆荣翁荀羊於惠甄曲家封芮羿储靳汲邴糜松井段富巫乌焦"
    "巴弓牧隗山谷车侯宓蓬全郗班仰秋仲伊宫宁仇栾暴甘钭厉戎祖武符刘景詹束龙叶幸司"
    "韶郜黎蓟薄印宿白怀蒲邰从鄂索咸籍赖卓蔺屠蒙池乔阴胥能苍双闻莘党翟谭贡劳逄姬"
    "申扶堵冉宰郦雍却璩桑桂濮牛寿通边扈燕冀郏浦尚农温别庄晏柴瞿阎充慕连茹习宦艾"
    "鱼容向古易慎戈廖庾终暨居衡步都耿满弘匡国文寇广禄阙欧殳沃利蔚越夔隆师巩厍聂"
    "晁勾敖融冷訾辛阚那简饶空曾毋沙乜养鞠须丰巢关蒯相查后荆红游竺权逯盖益桓公"
    "兰岳帅缑亢况后有琴归海晋楚闫法汝鄢涂钦岳帅缑亢况后"
)

_CN_NON_NAME_WORDS = {
    # Common scientific / everyday multi-character words that are not given
    # names.  Combined with the surname structure check, this keeps ordinary
    # topic phrases such as "高质量" or "热传导" from becoming author names.
    "质量", "影响", "影响力", "流量", "传导", "消融", "太阳", "太阳能", "冠心", "冠心病",
    "乙烯", "聚乙烯", "丙烯", "聚丙烯", "环氧", "树脂", "环氧树脂", "最近", "近期", "最新",
    "近年", "目前", "现在", "当前", "研究", "分析", "方法", "技术", "系统", "模型", "算法",
    "数据", "网络", "材料", "化学", "化工", "物理", "数学", "生物", "医学", "药物", "工程",
    "设计", "优化", "性能", "机理", "扩散", "吸附", "分离", "催化", "反应", "合成", "结构",
    "性质", "表征", "制备", "应用", "进展", "综述", "模拟", "计算", "实验", "理论", "机制",
    "效应", "行为", "过程", "变化", "趋势", "问题", "挑战", "前景", "展望", "领域", "方向",
    "主题", "内容", "结果", "讨论", "结论", "引言", "背景", "目标", "意义", "价值", "水平",
    "能力", "效率", "速度", "温度", "压力", "浓度", "强度", "密度", "长度", "高度", "宽度",
    "深度", "面积", "体积", "能量", "功率", "频率", "时间", "空间", "环境", "能源", "资源",
    "信息", "智能", "控制", "通信", "电子", "电气", "机械", "科学", "学科", "专业", "课程",
    "教育", "教学", "学生", "教师", "老师", "教授", "博士", "硕士", "大学", "学院", "学校",
    "机构", "部门", "单位", "团队", "课题", "项目", "基金", "期刊", "杂志", "出版", "论文",
    "文章", "文献", "著作", "专利", "会议", "报告", "图表", "附录", "参考", "致谢", "作者",
    "通讯", "第一", "核心", "顶级", "权威", "热点", "前沿", "经典", "重要", "代表", "相关",
    "开放", "获取", "全部", "所有", "以及", "关于", "有关", "涉及", "针对", "围绕", "对于",
    "通过", "基于", "利用", "采用", "进行", "开展", "完成", "实现", "提高", "改善", "增强",
    "降低", "减少", "增加", "作用", "关系", "联系", "比较", "对比", "评价", "评估", "检测",
    "测量", "测试", "验证", "证明", "表明", "显示", "发现", "揭示", "探讨", "总结", "归纳",
    "提出", "构建", "建立", "形成", "发展", "演化", "运动", "传输", "传递", "转换", "转化",
    "降解", "氧化", "还原", "聚合", "固化", "改性", "掺杂", "复合", "组装", "界面", "表面",
    "缺陷", "相变", "传质", "传热", "流体", "力学", "热学", "声学", "光学", "磁性", "超导",
    "半导体", "光伏", "储能", "电池", "渗透", "过滤", "蒸发", "冷凝", "干燥", "燃烧", "裂化",
    "重整", "加氢", "脱氢", "水解", "酯化", "偶联", "环化", "交联", "涂覆", "成膜", "纺丝",
    "成型", "加工", "制造", "生产", "提取", "纯化", "精制", "回收", "再生", "处置", "排放",
    "监测", "预警", "防治", "修复", "治理", "保护", "管理", "规划", "政策", "法律", "经济",
    "金融", "市场", "产业", "企业", "社会", "文化", "历史", "哲学", "艺术", "体育", "健康",
    "医疗", "临床", "诊断", "治疗", "预防", "护理", "康复", "疫苗", "免疫", "基因", "蛋白",
    "细胞", "组织", "器官", "疾病", "肿瘤", "感染", "炎症", "代谢", "神经", "心脏", "血管",
    "呼吸", "消化", "内分泌", "流行病", "统计", "调查", "试验", "病例", "患者", "人群",
    "样本", "指标", "参数", "变量", "因素", "条件", "范围", "尺度", "层次", "阶段", "时期",
    "周期", "速率", "精度", "准确", "可靠", "稳定", "安全", "风险", "成本", "收益", "效益",
    "价格", "需求", "供给", "竞争", "合作", "交流", "沟通", "协调", "整合", "创新", "创业",
    "改革", "包容", "可持续", "绿色", "低碳", "环保", "节能", "减排", "循环", "生态", "气候",
    "天气", "海洋", "陆地", "土壤", "大气", "冰川", "雪山", "沙漠", "森林", "草原", "湿地",
    "河流", "湖泊", "地下水", "污染", "废弃物", "垃圾", "噪声", "辐射", "光照", "湿度",
    "风速", "降水", "干旱", "洪水", "台风", "地震", "火山", "海啸", "滑坡", "泥石流",
    "高温", "高压", "高效", "高纯", "高熵", "高强", "高质", "高影响", "高被引", "高分子",
}
_CN_NON_NAME_WORD_CHECK = tuple(sorted(_CN_NON_NAME_WORDS, key=len, reverse=True))


def _valid_cn_name(value: str) -> bool:
    text = value.strip(" ·")
    if not text or not re.fullmatch(rf"[{_CJK}]+(?:·[{_CJK}]+)?", text):
        return False
    core = text.replace("·", "")
    if not 2 <= len(core) <= 4:
        return False
    if text in _NON_NAME_CN or core in _NON_NAME_CN:
        return False
    # Structural surname check: reject ordinary two-to-four character topic
    # phrases whose first character is not a known surname (热传导/交通流量/...).
    if core[:2] in _CN_COMPOUND_SURNAMES:
        surname = core[:2]
        given = core[2:]
        if not 1 <= len(given) <= 2:
            return False
    else:
        surname = core[0]
        given = core[1:]
        if surname not in _CN_SURNAMES:
            return False
        if not 1 <= len(given) <= 3:
            return False
    if any(word in text for word in _CN_TOPIC_WORD_CHECK):
        return False
    if any(word in text for word in _CN_NON_NAME_WORD_CHECK if len(word) >= 2):
        return False
    if given in _CN_NON_NAME_WORDS:
        return False
    if text.endswith(("的", "了", "和", "与", "及", "等", "在", "于")):
        return False
    return True


def _valid_en_name(value: str) -> bool:
    text = value.strip(" ,.;:()[]")
    if not text or _contains_cjk(text):
        return False
    tokens = re.findall(r"[A-Za-z][A-Za-z'.-]*", text)
    if not 2 <= len(tokens) <= 4:
        return False
    # Reject anything containing common/topic English words.  A pure word
    # phrase without author context (Graph Attention / Li Ion / Hydrogen
    # production) must stay a topic query.
    if any(tok.casefold().strip(".") in _TOPIC_WORDS_EN for tok in tokens):
        return False
    if any(tok.casefold().strip(".") in {
        "find", "search", "papers", "paper", "publications", "publication", "author",
        "authors", "professor", "prof", "dr", "the", "and", "or", "for", "with", "from",
        "at", "in", "on", "about", "by", "of", "review", "reviews", "article", "articles",
        "research", "studies", "study", "works", "work", "corresponding", "first",
        "graph", "attention", "ion", "ions", "evolution", "production", "traffic", "flow",
        "glacier", "melting", "climate", "change", "changes", "energy", "material",
        "materials", "system", "systems", "network", "networks", "model", "models",
        "learning", "deep", "machine", "neural", "data", "analysis", "method", "methods",
        "technology", "science", "engineering", "chemistry", "physics", "biology",
    } for tok in tokens):
        return False
    # Typical Latin-script personal names are capitalized and not all initials.
    if not all(tok[:1].isupper() for tok in tokens):
        return False
    if all(len(tok.strip(".")) <= 1 for tok in tokens):
        return False
    return True


def _split_cn_conjunctions(text: str) -> list[str]:
    parts = re.split(r"(?:以及|和|与|及|跟|、)", text)
    return [p.strip() for p in parts if p.strip()]


def _split_en_conjunctions(text: str) -> list[str]:
    parts = re.split(r"\s*(?:,|，|;|；|&|\band\b)\s*", text, flags=re.I)
    return [p.strip() for p in parts if p.strip()]


def _parse_segment_names(segment: str) -> list[str]:
    raw = segment.strip()
    if not raw:
        return []
    has_cjk = _contains_cjk(raw)
    if has_cjk:
        cleaned = _strip_cn_fillers(raw)
        if not cleaned:
            return []
        # Handle "做MOF吸附的徐定国" / "关于催化研究的李明": the author name
        # follows the last 的 when the prefix is a topic description.
        if "的" in cleaned:
            tail = cleaned.rsplit("的", 1)[-1].strip()
            tail = re.sub(r"^(?:做|从事|研究|专注|聚焦|搞|方向为|方向是)+", "", tail).strip()
            if _valid_cn_name(tail):
                return [tail]
        # Space-separated names: "王欣 徐定国 论文".
        if re.search(r"\s", cleaned):
            tokens = [t for t in cleaned.split() if t]
            if len(tokens) >= 2 and all(_valid_cn_name(t) for t in tokens):
                return tokens[:2]
        parts = _split_cn_conjunctions(cleaned)
        if len(parts) > 1:
            cleaned_parts = [_strip_cn_fillers(p) for p in parts]
            if all(_valid_cn_name(p) for p in cleaned_parts):
                return cleaned_parts
        if _valid_cn_name(cleaned):
            return [cleaned]
        has_ascii = bool(re.search(r"[A-Za-z]", cleaned))
        if not has_ascii:
            for match in reversed(list(re.finditer(rf"[{_CJK}·]{{2,6}}", cleaned))):
                candidate = _strip_cn_fillers(match.group(0))
                if _valid_cn_name(candidate):
                    return [candidate]
        # Mixed Chinese/English query such as "找 Wang Xin 的论文".
        if has_ascii:
            en_cleaned = _strip_en_fillers(cleaned)
            if _valid_en_name(en_cleaned):
                return [en_cleaned]
            match = re.search(
                r"([A-Z][A-Za-z'.-]*(?:\s+[A-Z][A-Za-z'.-]*){1,3})",
                cleaned,
            )
            if match and _valid_en_name(match.group(1)):
                return [match.group(1)]
        return []
    cleaned = _strip_en_fillers(raw)
    if not cleaned:
        return []
    parts = _split_en_conjunctions(cleaned)
    if len(parts) > 1:
        cleaned_parts = [_strip_en_fillers(p) for p in parts]
        if all(_valid_en_name(p) for p in cleaned_parts):
            return cleaned_parts
    if _valid_en_name(cleaned):
        return [cleaned]
    # Try trailing/leading capitalized name inside a mixed segment.
    match = re.search(
        r"([A-Z][A-Za-z'.-]*(?:\s+[A-Z][A-Za-z'.-]*){1,3})",
        cleaned,
    )
    if match and _valid_en_name(match.group(1)):
        return [match.group(1)]
    return []


def _extract_names(working: str, title_present: bool) -> tuple[list[str], str]:
    """Extract up to two author names from the remaining author segment."""
    # Remove title words first, keeping boundary markers.
    cleaned_working = _TITLE_RE.sub(" | ", working)
    segments = re.split(r"[|。；;！？!?\n]+", cleaned_working)
    names: list[str] = []
    for segment in segments:
        for name in _parse_segment_names(segment):
            if name and name not in names:
                names.append(name)
            if len(names) >= 2:
                break
        if len(names) >= 2:
            break
    # Try a final pass over the whole cleaned text if segment splitting missed
    # a conjunction or comma-separated pair.
    if not names:
        for name in _parse_segment_names(cleaned_working):
            if name and name not in names:
                names.append(name)
            if len(names) >= 2:
                break
    return names[:2], cleaned_working


_AUTHOR_CONJ_RE = re.compile(
    r"(?:以及|(?<!呼)和(?!浩特)|与|及|跟|、|,|，|;|；|&|(?<![A-Za-z])and(?![A-Za-z]))",
    re.I,
)


def _extract_author_entries(
    working: str,
    institution: str,
    department: str,
    global_names: list[str],
) -> list[dict]:
    """Associate institutions/departments with up to two coauthors.

    A single mentioned institution applies to every parsed author; when two
    authors carry different institutions ("四川大学王欣和清华大学李明"), each
    segment keeps its own affiliation.
    """
    entries: list[dict] = []
    seen: set[str] = set()
    for segment in _AUTHOR_CONJ_RE.split(working):
        segment = segment.strip()
        if not segment:
            continue
        s_inst, s_dept, s_rem, _, _ = _match_institution_department(segment)
        names, _ = _extract_names(s_rem, bool(_TITLE_RE.search(s_rem)))
        for nm in names:
            key = nm.casefold()
            if key in seen:
                continue
            seen.add(key)
            entries.append({"name": nm, "institution": s_inst, "department": s_dept})
            if len(entries) >= 2:
                break
        if len(entries) >= 2:
            break
    distinct = {e["institution"] for e in entries if e["institution"]}
    use_entries = bool(entries) and (
        not global_names
        or (len(entries) >= 2 and (len(global_names) < len(entries) or len(distinct) >= 2))
    )
    if use_entries:
        if len(distinct) == 1:
            only_inst = next(iter(distinct))
            only_dept = next((e["department"] for e in entries if e["department"]), "")
            for e in entries:
                if not e["institution"]:
                    e["institution"] = only_inst
                    if not e["department"]:
                        e["department"] = only_dept
        elif len(distinct) >= 2:
            last_inst = last_dept = ""
            for e in entries:
                if e["institution"]:
                    last_inst, last_dept = e["institution"], e["department"]
                elif last_inst:
                    e["institution"], e["department"] = last_inst, last_dept
        return entries[:2]
    return [
        {"name": nm, "institution": institution, "department": department}
        for nm in global_names[:2]
    ]


def parse_intent(query: str) -> dict:
    """Parse a Chinese or English author query locally.

    Returns the inner intent object described by the shared protocol.
    Ordinary topic queries return ``is_author: False`` with empty defaults.
    """
    original = _clean_text(query)
    if not original:
        return _empty_intent()

    orcid, author_id, working, _ = _extract_identity_tokens(original)
    role, working = _extract_role(working)
    year_from, year_to, working = _extract_years(working)
    cas, jcr, working = _extract_metrics(working)
    # Detect the publication type before topic extraction (so "综述" is
    # recognized), but let topic extraction consume the whole topic phrase
    # first; leftover type words are stripped afterwards.
    kind, _ = _extract_type(working)
    topic, working = _extract_topic(working)
    kind_after, working = _extract_type(working)
    if kind_after:
        kind = kind_after

    working_before_inst = working
    institution, department, working, had_inst, had_dept = _match_institution_department(working)
    title_present = bool(_TITLE_RE.search(working))
    has_author_word = bool(_AUTHOR_WORD_RE.search(working)) or title_present
    has_publish_verb = bool(_PUBLISH_VERB_RE.search(working))
    has_possessive = bool(_POSSESSIVE_RE.search(working))
    has_by_author = bool(_BY_AUTHOR_RE.search(working))
    names, _ = _extract_names(working, title_present)
    entries = _extract_author_entries(working_before_inst, institution, department, names)
    if not names and entries:
        names = [e["name"] for e in entries]

    identity = orcid or author_id
    if not names and identity:
        names = [identity]
        entries = [{"name": identity, "institution": institution, "department": department}]
    if not names:
        return _empty_intent()

    # Guard against ordinary topic fragments that happen to be 2-4 CJK chars.
    if len(names) == 1 and not identity:
        name = names[0]
        if _contains_cjk(name):
            if not (title_present or had_inst or had_dept or has_author_word or
                    has_publish_verb or has_possessive or has_by_author):
                # Bare short Chinese name is only accepted when it is not a topic term.
                if any(word in name for word in _CN_TOPIC_WORD_CHECK):
                    return _empty_intent()
        else:
            if any(tok.casefold() in _TOPIC_WORDS_EN for tok in re.findall(r"[A-Za-z]+", name)):
                return _empty_intent()

    authors = []
    for entry in entries:
        authors.append({
            "name": entry["name"],
            "institution": entry.get("institution") or "",
            "department": entry.get("department") or "",
        })
    return {
        "is_author": True,
        "authors": authors,
        "role": role,
        "year_from": year_from,
        "year_to": year_to,
        "topic": topic,
        "cas": cas,
        "jcr": jcr,
        "type": kind,
    }
