// Standalone preview fixtures. Abstracts and findings are illustrative, not source quotations.
window.samplePapers = [
  {
    title: "SimMOF: AI agent for Automated MOF Simulations",
    zh: "SimMOF：用于金属有机框架自动化模拟的 AI 智能体",
    journal: "arXiv", year: 2026, rank: "", score: 9.8, topic: "智能体",
    summary: "SimMOF 将自然语言问题拆成模拟任务，协调多个智能体完成计算和结果分析。",
    abstract: "SimMOF translates natural language requests into dependency-aware plans for metal–organic framework simulations. Specialized agents prepare inputs, execute tasks and interpret outputs. Case studies illustrate how the workflow adapts to intermediate results.",
    method: "用大语言模型规划任务依赖关系，分别调度结构准备、计算与分析工具。",
    result: "案例展示了智能体如何依据中间结果调整后续模拟步骤。"
  },
  {
    title: "System of agentic AI for the discovery of metal–organic frameworks",
    zh: "用于发现金属有机框架的智能体 AI 系统",
    journal: "Nature Computational Science", year: 2026, rank: "Q1", score: 9.6, topic: "智能体",
    summary: "MOFGen 将结构设计与实验验证串联，研究者合成了四种候选材料。",
    abstract: "MOFGen coordinates agents to propose metal–organic frameworks and evaluate candidate structures. Experimental synthesis of four candidates illustrates a route from computational design to laboratory validation.",
    method: "由多个智能体提出候选结构并评估可行性，再由实验团队验证。",
    result: "四种候选材料得到实验合成验证。"
  },
  {
    title: "Benchmarking molecular simulation workflows for porous crystals",
    zh: "多孔晶体分子模拟工作流的基准评估",
    journal: "Journal of Chemical Theory and Computation", year: 2025, rank: "Q1", score: 9.3, topic: "模拟",
    summary: "同一批结构在不同模拟工具中的吸附预测差异，主要来自预处理与截断设置。",
    abstract: "We compare adsorption predictions across simulation packages using a common set of porous crystals. Harmonizing structure preparation and cutoff settings reduces discrepancies between codes.",
    method: "固定结构集和热力学条件，依次统一预处理与截断半径。",
    result: "统一设置后，不同模拟程序的预测更为一致。"
  },
  {
    title: "Selective ethane adsorption in nitrogen-rich metal–organic frameworks",
    zh: "富氮金属有机框架中的乙烷选择性吸附",
    journal: "Chemical Engineering Journal", year: 2026, rank: "Q1", score: 9.1, topic: "吸附",
    summary: "富氮孔道提供多个弱相互作用位点，使乙烷在混合气中优先吸附。",
    abstract: "We examine ethane and ethylene uptake in a series of nitrogen-rich frameworks. Breakthrough curves and binding geometries link ethane preference to cooperative contacts in narrow pores.",
    method: "结合混合气穿透实验与吸附构型分析定位关键位点。",
    result: "具有相邻弱作用位点的窄孔材料表现出乙烷偏好。"
  },
  {
    title: "Transferable force fields for gas adsorption in heterocyclic linkers",
    zh: "含杂环配体框架中气体吸附的可迁移力场",
    journal: "The Journal of Physical Chemistry C", year: 2025, rank: "Q2", score: 8.9, topic: "力场",
    summary: "按局部化学环境区分杂环碳原子，有助于减小气体吸附量预测偏差。",
    abstract: "We refine dispersion parameters for heterocyclic carbon sites using reference interaction energies. Tests on unseen frameworks reveal lower uptake errors for chemically distinct linker environments.",
    method: "拟合参考相互作用能，并在独立框架集合上检验吸附等温线。",
    result: "细分杂环碳原子类型后，测试集预测误差下降。"
  },
  {
    title: "Agent-guided inverse design of porous materials for gas separation",
    zh: "智能体引导的气体分离多孔材料逆向设计",
    journal: "Digital Discovery", year: 2026, rank: "Q1", score: 8.7, topic: "智能体",
    summary: "智能体根据模拟反馈更新配体选择，在有限计算预算下寻找高选择性材料。",
    abstract: "An agent iteratively proposes linkers under pore size and selectivity constraints. Feedback from molecular simulations guides candidate selection and reduces redundant evaluations.",
    method: "将配体生成、几何约束检查和选择性模拟组成迭代流程。",
    result: "反馈机制减少了重复评估的结构。"
  },
  {
    title: "Flexible framework simulations reveal pressure-dependent pore opening",
    zh: "柔性框架模拟揭示压力诱导的孔道开启",
    journal: "Chemistry of Materials", year: 2025, rank: "Q1", score: 8.5, topic: "模拟",
    summary: "允许骨架发生形变后，模拟可以解释刚性模型遗漏的阶梯状吸附现象。",
    abstract: "We couple molecular dynamics with adsorption sampling to resolve pressure-dependent structural changes. Pore opening coincides with a step in the calculated adsorption isotherm.",
    method: "交替执行分子动力学与吸附采样，对比刚性和柔性模型。",
    result: "柔性模型中的孔道开启对应等温线的跃升区间。"
  },
  {
    title: "Water competition in carbon capture by amine-functionalized MOFs",
    zh: "胺功能化 MOF 捕集二氧化碳过程中的水竞争吸附",
    journal: "Separation and Purification Technology", year: 2024, rank: "Q1", score: 8.2, topic: "吸附",
    summary: "湿度升高改变水与二氧化碳的位点竞争，材料在干湿条件下的排序随之变化。",
    abstract: "Mixed-gas measurements probe carbon dioxide adsorption under controlled humidity. Water occupancy at amine sites changes the relative performance of the tested materials.",
    method: "在不同相对湿度下测量混合气吸附量与循环工作容量。",
    result: "干气条件下的容量排序无法直接预测湿气表现。"
  },
  {
    title: "Uncertainty in partial charges for molecular adsorption predictions",
    zh: "部分电荷不确定性对分子吸附预测的影响",
    journal: "Molecular Simulation", year: 2024, rank: "Q2", score: 7.9, topic: "力场",
    summary: "极性气体在低压下的吸附预测对框架电荷分配方案更敏感。",
    abstract: "We compare charge assignment schemes for polar and nonpolar adsorbates in porous frameworks. Differences in predicted uptake are most pronounced for polar gases at low pressure.",
    method: "固定色散参数，仅替换部分电荷方案并比较压力响应。",
    result: "低压极性气体吸附量对电荷选择最为敏感。"
  },
  {
    title: "Accelerating grand canonical Monte Carlo sampling with learned proposals",
    zh: "基于学习型提议分布加速巨正则蒙特卡洛采样",
    journal: "Journal of Computational Chemistry", year: 2025, rank: "Q2", score: 7.6, topic: "模拟",
    summary: "从孔道几何学习分子插入位置，提高狭窄孔隙中的有效采样率。",
    abstract: "A learned proposal distribution identifies accessible insertion sites in confined pores. Corrected acceptance probabilities retain equilibrium statistics while increasing successful insertions.",
    method: "学习可达空间分布，并在接受概率中校正提议偏差。",
    result: "插入成功率提升，平衡吸附量与基准计算一致。"
  },
  {
    title: "Data-efficient calibration of host–guest dispersion interactions",
    zh: "少量参考数据下主客体色散相互作用的参数校准",
    journal: "Computational Materials Science", year: 2023, rank: "Q2", score: 7.3, topic: "力场",
    summary: "优先选取预测分歧较大的构型，可以用更少参考计算完成参数拟合。",
    abstract: "An ensemble model selects host–guest configurations with high predictive disagreement. Iterative fitting reaches comparable validation errors with fewer reference calculations than random selection.",
    method: "用模型集成估计不确定性，迭代补充参考构型。",
    result: "达到相近验证误差所需的参考构型少于随机抽样。"
  },
  {
    title: "Cyclic stability of porous adsorbents under variable humidity",
    zh: "变湿度条件下多孔吸附剂的循环稳定性",
    journal: "Adsorption", year: 2023, rank: "Q2", score: 6.8, topic: "吸附",
    summary: "", abstract: "", method: "", result: ""
  }
];
