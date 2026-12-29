"""Frozen synthetic holdout v1. Keep cases out of model configuration and threshold selection."""
SAMPLES = [
    ("河道监测", "R301 使用声学传感器监测河道流速，采样间隔为 15 秒。", "R301 河道流速采样间隔", "R301 river velocity sampling interval"),
    ("模型压缩", "剪枝后的轻量网络采用八位整数，降低了推理延迟。", "剪枝后的推理延迟", "inference latency after pruning"),
    ("计量实验", "在玻璃基板上测量薄膜厚度，使用椭偏仪校准。", "薄膜厚度的校准仪器", "thin film thickness calibration"),
    ("语音识别", "R305 用方言测试集报告字错误率与置信区间。", "R305 字错误率的置信区间", "R305 dialect confidence interval"),
    ("海洋观测", "漂流浮标缺测时，仅对盐度序列进行分段插值。", "浮标盐度缺测插值", "missing data in buoy salinity"),
    ("机器人导航", "视觉里程计的累计漂移采用回环检测修正。", "视觉里程计累计漂移", "visual odometry drift"),
    ("Trial design", "The pilot sample size was selected for a paired hearing study.", "hearing study sample size", "听力配对试验样本量"),
    ("Outdoor evaluation", "Solar panels showed a precision drop during dust detection at dusk.", "dust detection precision", "灰尘检测精确率"),
    ("Storage", "The cold storage controller reduces overnight energy consumption.", "cold storage energy consumption", "冷库夜间能耗"),
    ("Optimization", "A cosine schedule adjusts the learning rate in the speech encoder.", "speech encoder learning rate", "语音编码器学习率"),
    ("Urban planning", "Bicycle counts on bridges are aggregated into weekly summaries.", "weekly bicycle counts", "桥梁自行车每周统计"),
    ("Document parsing", "Table extraction recall was evaluated on scanned invoices.", "invoice table extraction recall", "发票表格抽取召回率"),
]
DISTRACTORS = [
    ("降噪", "语音编码器使用八位整数，但未讨论优化参数。"),
    ("传感器漂移", "在室内静置传感器以估算温度漂移。"),
    ("Image processing", "Precision of invoice classification depends on scan resolution."),
    ("Controller", "The controller uses a weekly schedule to balance heating costs."),
    ("盐度分析", "R308 分析海洋盐度与河道流速的关系。"),
    ("Speech latency", "The microphone array introduces a fixed recording delay."),
]
NEGATIVE = [
    "R302 河道流速采样间隔", "R305 盐度插值", "“卫星遥测”置信区间",
    "海洋浮标的电池寿命", "火山灰沉积厚度", "薄膜折射率与光谱反射率",
    "方言识别模型的碳排放", "中微子振荡概率", "blood pressure sample size",
    "bicycle tyre pressure", "solar panel recycling cost", "satellite image compression recall",
]


def dataset():
    corpus = [{"document_id": i, "chunk_index": 1, "section_title": title, "snippet": content}
              for i, (title, content, *_) in enumerate([*SAMPLES, *DISTRACTORS], 1)]
    cases = [{"query": row[j], "group": label, "target": i}
             for j, label in [(2, "同语种"), (3, "跨语种")] for i, row in enumerate(SAMPLES, 1)]
    cases.extend({"query": q, "group": "无答案", "target": None} for q in NEGATIVE)
    return {"corpus": corpus, "cases": cases}
