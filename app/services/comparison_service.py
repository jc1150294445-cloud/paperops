"""Local, extractive reading matrix. Every populated cell points to an original chunk."""
import re
from contextlib import closing

from app.core.db import connect_db
from app.services import is_int32

_DIMENSIONS = {
    "method": r"研究方法|方法|模型架构|网络结构|算法|\b(?:methods?|methodology|approach|architecture|algorithm)\b",
    "dataset": r"数据集|数据来源|样本来源|基准数据|\b(?:data ?sets?|benchmarks?|data sources?)\b",
    "results": r"实验结果|评价指标|准确率|误差|提升了|\b(?:results?|metrics?|accuracy|rmse|mae|mse|f1|auc)\b",
    "contribution": r"创新|贡献|首次|我们提出|\b(?:contributions?|novel(?:ty)?|we propose|first to)\b",
    "limitations": r"局限|不足|限制|未来工作|尚未|\b(?:limitations?|drawbacks?|future work|remains? unclear)\b",
}
_PATTERNS = {key: re.compile(expr, re.I) for key, expr in _DIMENSIONS.items()}
_SENTENCES = re.compile(r"(?<=[。！？；])|(?<=[.!?;])\s+|\n+")
_BIBLIOGRAPHY = re.compile(r"^(?:\d+[.)、 ]+\s*)?(?:参考文献|references|bibliography)\s*$", re.I)


def _collect(row, cells, ranks):
    title = row["section_title"]
    if _BIBLIOGRAPHY.fullmatch(title):
        return
    sentences = [s.strip() for s in _SENTENCES.split(row["content"]) if s.strip()]
    for key, pattern in _PATTERNS.items():
        heading = bool(pattern.search(title))
        for sentence in sentences:
            if sentence == title or len(sentence) < 3:
                continue
            match = pattern.search(sentence)
            rank = 2 * int(heading) + int(bool(match))
            if rank <= ranks.get(key, 0):
                continue
            # 只摘录连续原文，长句围绕命中词截取，不把相隔的句子拼成结论。
            start = max(0, match.start() - 55) if match else 0
            cells[key] = {
                "quote": sentence[start:start + 160],
                "section_title": title or "正文",
                "chunk_index": row["chunk_index"],
            }
            ranks[key] = rank


def compare_references(paper_id: int, document_ids: list[int]):
    if (not is_int32(paper_id) or not 2 <= len(document_ids) <= 5
            or len(set(document_ids)) != len(document_ids)
            or not all(is_int32(i) for i in document_ids)):
        return None
    items, ranks = {}, {}
    # 同一快照内限定论文、文档类型和 ID，缺少任意一篇就拒绝整个对比。
    with closing(connect_db()) as conn, conn.cursor(name="reference_matrix") as cursor:
        cursor.execute("""
            SELECT d.id, d.title, d.source_doi, c.chunk_index, c.section_title, c.content
            FROM paper_documents d LEFT JOIN document_chunks c
                ON c.document_id = d.id AND c.paper_id = d.paper_id
            WHERE d.paper_id = %s AND d.doc_type = %s AND d.id = ANY(%s::integer[])
            ORDER BY d.id, c.chunk_index
        """, (paper_id, "reference", document_ids))
        for row in cursor:
            doc_id = row["id"]
            if doc_id not in items:
                items[doc_id] = {
                    "id": doc_id, "title": row["title"], "source_doi": row["source_doi"],
                    "cells": dict.fromkeys(_DIMENSIONS),
                }
                ranks[doc_id] = {}
            if row["chunk_index"] is not None:
                _collect(row, items[doc_id]["cells"], ranks[doc_id])
    if len(items) != len(document_ids):
        return None
    return [items[i] for i in document_ids]
