"""双语概念稀疏向量及排名融合。无需提交语料到外部嵌入服务。"""
import math
import re
import unicodedata
from collections import Counter

# 只合并明确的术语别名，避免将相近但不同的指标混在一起。
ALIASES = (
    "图神经网络|graph neural network|gnn", "图卷积网络|graph convolutional network|gcn",
    "深度学习|deep learning", "降水|降雨|precipitation|rainfall",
    "天气预报|气象预测|天气预测|weather forecasting|weather prediction",
    "时空|spatiotemporal|spatio temporal", "交通流|traffic flow",
    "时间序列|time series", "多尺度|multi scale|multiscale",
    "自监督|self supervised|self supervision", "对比学习|contrastive learning",
    "注意力机制|attention mechanism", "消融实验|消融分析|ablation|ablation study",
    "均方根误差|root mean squared error|rmse", "平均绝对误差|mean absolute error|mae",
    "均方误差|mean squared error|mse", "数据集|dataset|data set",
    "基线|baseline", "局限性|limitation", "实验结果|experimental results",
    "研究方法|methodology|methods", "评价指标|评估指标|evaluation metrics",
    "掩码语言模型|masked language model|mlm", "微调|fine tuning|finetuning",
    "预训练|pretraining|pre training", "迁移学习|transfer learning",
    "遥感|remote sensing", "异常检测|anomaly detection", "大语言模型|大模型|llm|large language model",
)
PATTERNS = [
    re.compile("|".join(r"(?<![a-z0-9])" + term + r"s?(?![a-z0-9])" if term.isascii()
                        else term for term in group.split("|")))
    for group in ALIASES
]


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().replace("-", " ").split())


TERMS = tuple(tuple(group.split("|")) for group in ALIASES)


def concepts(text):
    # 英文边界与复数仍由原正则校验。只对出现字面别名的组运行正则。
    return {i for i, terms in enumerate(TERMS)
            if any(term in text for term in terms) and PATTERNS[i].search(text)}


def key(row):
    return row["document_id"], row["chunk_index"]


def fuse(rows, query, lexical, limit, *, indexed=None):
    query = normalized(query)
    wanted = concepts(query)
    if indexed is not None:
        size, vectors, fetch = indexed
    else:
        size, vectors = len(rows), {}
        if wanted:
            for row in rows:
                vector = concepts(normalized(row["section_title"] + " " + row["snippet"]))
                if vector:
                    vectors[key(row)] = vector

    def lexical_results():
        best = lexical[:limit]
        if indexed is None or not best:
            return best
        matched = {key(r): r for r in fetch([key(r) for r in best])}
        return [dict(matched[key(hit)], score=hit["score"]) for hit in best if key(hit) in matched]

    if not wanted or not vectors:
        return lexical_results()
    df = Counter(i for vector in vectors.values() for i in vector)
    weights = {i: (1 + math.log((1 + size) / (1 + df[i]))) ** 2 for i in df.keys() | wanted}

    def norm(v):
        return math.sqrt(sum(weights[i] for i in sorted(v)))

    cosine = {k: norm(v & wanted)**2 / (norm(v) * norm(wanted))
              for k, v in vectors.items() if v & wanted}
    if not cosine:
        return lexical_results()
    # 双路 RRF，按原句、概念覆盖率与余弦相似度二次排序。
    depth = max(30, limit * 4)
    ranks = Counter()
    for order in ([key(row) for row in lexical[:depth]],
                  sorted(cosine, key=lambda k: (-cosine[k], k))[:depth]):
        for rank, k in enumerate(order, 1):
            ranks[k] += 1 / (30 + rank)
    if indexed is not None:
        rows = fetch(list(ranks))
    results = []
    for row in rows:
        k = key(row)
        if k not in ranks:
            continue
        phrase = query in normalized(row["section_title"] + " " + row["snippet"])
        coverage = len(vectors.get(k, set()) & wanted) / len(wanted)
        score = 31 * ranks[k] + .5 * cosine.get(k, 0) + .4 * coverage + .8 * phrase
        results.append({**row, "score": round(score, 6)})
    return sorted(results, key=lambda r: (-r["score"], key(r)))[:limit]
