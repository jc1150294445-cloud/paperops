"""按可见论文版本复用 BM25 倒排表。索引只存词、位置、频次和概念，不缓存整段原文。"""
import math
import sys
from array import array
from collections import Counter
from functools import lru_cache
from heapq import nsmallest
from threading import Lock

from cachetools import TTLCache

from app.core import config
from app.services import hybrid


MIN_ROWS = 256
MAX_BYTES = config.SEARCH_INDEX_MIB * 1024**2
_indexes = TTLCache(maxsize=MAX_BYTES, ttl=600, getsizeof=lambda index: index.cost)
# 无法放进预算的同一版本短期内不要反复试建。
_oversized = TTLCache(maxsize=64, ttl=600)
_guard = Lock()
_building = [Lock() for _ in range(16)]


def get_or_build(scope, load, tokenize):
    """同一范围只建一次。小语料和超预算的范围走原始精确排序。"""
    with _building[hash(scope) % len(_building)]:
        with _guard:
            index = _indexes.get(scope)
            oversized = scope in _oversized
        if index is not None:
            return index, None
        rows = load()
        if oversized or len(rows) < MIN_ROWS:
            return None, rows
        index = build(rows, tokenize)
        if index is None:
            with _guard:
                _oversized[scope] = True
            return None, rows
        with _guard:
            _indexes[scope] = index
        return index, None


class Index:
    def __init__(self):
        self.keys = []
        self.lengths = array("I")
        self.postings = {}
        self.vectors = {}
        self.average = 1
        self.cost = 0

    def search(self, query, terms, limit, fetch):
        size = len(self.keys)
        scores = {}
        k1, b = 1.5, 0.75
        for term in terms:
            posting = self.postings.get(term)
            if posting is None:
                continue
            df = len(posting) // 2
            idf = math.log1p((size - df + 0.5) / (df + 0.5))
            weight = 0.25 if term.startswith("~") else 1.0
            for i in range(0, len(posting), 2):
                pos, encoded = posting[i], posting[i + 1]
                frequency = encoded >> 1
                factor = k1 * (1 - b + b * self.lengths[pos] / self.average)
                score = scores.get(pos, 0.0)
                score += weight * idf * frequency * (k1 + 1) / (frequency + factor)
                if encoded & 1:
                    score += 2 * weight * idf
                scores[pos] = score
        # 先按原规则四舍五入并按文档和片段编号打破平局，再截取融合需要的深度。
        depth = max(30, limit * 4)
        best = nsmallest(depth, ((-round(v, 6), self.keys[i]) for i, v in scores.items()))
        lexical = [{"document_id": d, "chunk_index": c, "score": -s} for s, (d, c) in best]
        return hybrid.fuse(None, query, lexical, limit, indexed=(size, self.vectors, fetch))


def build(rows, tokenize):
    index = Index()
    size = len(rows)

    # 构建期只在本次调用中复用重复段落的分词结果，退出后释放。
    @lru_cache(maxsize=512)
    def features(title, text):
        counts = Counter(tokenize(text, set()))
        titles = set(tokenize(title, set()))
        concepts = frozenset(hybrid.concepts(hybrid.normalized(title + " " + text)))
        terms = [(term, (freq << 1) | (term in titles)) for term, freq in counts.items()]
        terms.extend((term, 1) for term in titles - counts.keys())
        return counts.total(), terms, concepts

    # 保守估计词典、行号、概念集合和动态数组开销。达到上限立即停止构建。
    cost = size * 160
    if cost > MAX_BYTES:
        return None
    for pos, row in enumerate(rows):
        length, terms, concepts = features(row["section_title"], row["snippet"])
        key = hybrid.key(row)
        index.keys.append(key)
        index.lengths.append(length)
        if concepts:
            index.vectors[key] = concepts
            cost += sys.getsizeof(concepts) + 64
        for term, encoded in terms:
            posting = index.postings.get(term)
            if posting is None:
                posting = index.postings[term] = array("I")
                cost += sys.getsizeof(term) + 192
            posting.append(pos)
            posting.append(encoded)
        cost += 10 * len(terms)
        if cost > MAX_BYTES:
            return None
    index.average = sum(index.lengths) / size or 1
    index.cost = cost
    return index
