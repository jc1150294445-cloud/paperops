"""Fixed additional scenarios for cross-language retrieval and claim verification."""
PAIRS = [
    ("生态调查", "自动相机在夜间记录林地中刺猬的活动。", "nighttime hedgehog activity in woodland"),
    ("电极老化", "对正极表面的裂纹进行显微成像以分析容量衰减。", "microscope imaging of cathode cracks"),
    ("气溶胶测量", "研究使用激光雷达测量大气中沙尘的垂直分布。", "lidar vertical distribution of airborne dust"),
    ("纸质档案", "使用红外扫描恢复褪色手稿中的文字。", "infrared recovery of faded manuscript text"),
    ("降温试验", "R408 对比两种屋顶涂层在夏季的隔热效果。", "R408 roof coating insulation during summer"),
    ("图书馆借阅", "周末借阅儿童读物的数量高于工作日。", "weekend borrowing of children's books"),
    ("Wastewater", "Activated carbon filters remove traces of antibiotics from wastewater.", "活性炭过滤废水中的抗生素"),
    ("Orchard survey", "Drone photographs were used to count apple trees in the orchard.", "无人机果园苹果树计数"),
    ("Sleep study", "Exposure to bright light before bedtime delayed sleep onset.", "睡前强光与入睡时间"),
    ("Maritime logistics", "R417 estimates vessel waiting times at container terminals.", "R417 集装箱码头船舶等待时间"),
    ("Neuroscience", "Eye tracking reveals the order in which readers scan mathematical formulas.", "眼动追踪数学公式阅读顺序"),
    ("Materials", "Repeated freezing caused visible damage to porous concrete.", "反复冷冻损伤多孔混凝土"),
]
NEGATIVES = [
    "R409 summer roof insulation", "R418 码头船舶等待时间", "“红外扫描”集装箱码头",
    "infrared emission from roof coatings", "刺猬的冬眠心率", "orchard soil bacteria",
    "laser treatment of antibiotic resistance", "睡眠时脑电波频率", "battery recycling costs",
    "船舶尾气排放量", "night vision in migrating birds", "reader comprehension test scores",
]
CLAIMS = [
    ("所有标本均在室温下保存。", "标本存放在室温环境。", "supported"),
    ("No participants withdrew from the trial.", "没有人退出试验。", "supported"),
    ("Two sensors measured air pressure.", "Air pressure was measured.", "supported"),
    ("该系统没有使用摄像头。", "The system did not use a camera.", "supported"),
    ("Only adults participated in the survey.", "Children participated in the survey.", "conflict"),
    ("果树没有受到霜冻损伤。", "果树受到了霜冻损伤。", "conflict"),
    ("The device requires wired power.", "该设备完全不需要电源。", "conflict"),
    ("所有样本均来自城市。", "No samples came from cities.", "conflict"),
    ("Researchers measured lake depth.", "The lake was polluted.", "uncertain"),
    ("对照组和实验组使用相同仪器。", "仪器购自德国。", "uncertain"),
    ("The report shows an increase in accuracy.", "更换优化器导致了精度提升。", "uncertain"),
    ("数据来自两家医院。", "Both hospitals were located in France.", "uncertain"),
]


def dataset():
    corpus = [{"document_id": i, "chunk_index": 1, "section_title": title, "snippet": text}
              for i, (title, text, _) in enumerate(PAIRS, 1)]
    cases = [{"query": q, "group": "跨语种", "target": i}
             for i, (_, _, q) in enumerate(PAIRS, 1)]
    cases.extend({"query": q, "group": "无答案", "target": None} for q in NEGATIVES)
    return {"corpus": corpus, "cases": cases}


def evaluate_claims():
    from app.agent.entailment import decision
    from app.core.semantic import infer_nli
    results = []
    for a, b, expected in CLAIMS:
        actual = decision(infer_nli([(a, b)])[0])
        results.append({"premise": a, "claim": b, "expected": expected, "actual": actual})
    return results
