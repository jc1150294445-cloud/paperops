"""Local indexing, scoped pgvector cosine retrieval and bounded cross-encoder ranking."""
import json
import logging
import math
from threading import Event, Thread
from time import monotonic

from app.core import config, db, db_pool, semantic
from app.services import hybrid, is_int32, write_transaction


MIN_DENSE_LOGIT = -2.5
DEPTH = 16
BATCH = 8
RETRY_SECONDS = 30
cooldown = {"embed": 0.0, "rerank": 0.0}


def cache_version(strategy):
    return (semantic.MODEL, semantic.RANKER, MIN_DENSE_LOGIT, strategy, *cooldown.values())


def _failed(stage):
    cooldown[stage] = monotonic() + RETRY_SECONDS
    logging.warning("retrieval_stage_unavailable stage=%s", stage)


def active(stage):
    return cooldown[stage] <= monotonic() and semantic.installed(stage)


def mode(requested="auto"):
    if requested == "keyword" or not db.vector_ready or not active("embed"):
        return "keyword"
    if requested in ("vector", "hybrid"):
        return requested
    return "rerank" if config.RERANK_ENABLED and active("rerank") else "hybrid"


def status(paper_id=None):
    from app.services.access import projects
    if paper_id is not None and not is_int32(paper_id):
        return None
    current = mode()
    info = {"mode": current, "indexed": 0, "total": 0, "ready": db.vector_ready,
            "embedding": semantic.MODEL, "reranker": semantic.RANKER if current == "rerank" else None}
    if db.vector_ready:
        with db_pool.connection() as conn, conn.cursor() as cursor:
            cursor.execute("""
                SELECT count(*) AS total,
                       count(*) FILTER (WHERE embedding IS NOT NULL AND embedding_model=%s) AS indexed
                FROM document_chunks WHERE (%s::integer IS NULL OR paper_id=%s)
                AND (%s::integer[] IS NULL OR paper_id=ANY(%s))
            """, (semantic.MODEL, paper_id, paper_id, projects(), projects()))
            info.update(cursor.fetchone())
    return info


def _literal(values):
    if len(values) != semantic.DIM or not all(math.isfinite(v) for v in values) or not any(values):
        raise ValueError("invalid embedding")
    return json.dumps(values, allow_nan=False)


def _text(row):
    return row["section_title"] + "\n" + row["snippet"]


def backfill():
    """Do not hold a transaction while running the model. Reject stale rows on write."""
    if not db.vector_ready or not active("embed"):
        return 0
    with db_pool.connection() as conn, conn.cursor() as cursor:
        cursor.execute("""
            SELECT id, xmin::text AS revision, section_title, content AS snippet
            FROM document_chunks WHERE embedding IS NULL OR embedding_model IS DISTINCT FROM %s
            ORDER BY id LIMIT %s
        """, (semantic.MODEL, BATCH))
        rows = cursor.fetchall()
    if not rows:
        return 0
    try:
        values = semantic.embed([_text(row) for row in rows])
        params = [(_literal(v), semantic.MODEL, row["id"], row["revision"])
                  for row, v in zip(rows, values, strict=True)]
    except Exception:
        _failed("embed")
        return 0
    with write_transaction() as conn, conn.cursor() as cursor:
        cursor.executemany("""
            UPDATE document_chunks SET embedding=%s::vector, embedding_model=%s
            WHERE id=%s AND xmin::text=%s
        """, params)
        return cursor.rowcount


def start():
    if not db.vector_ready:
        return lambda: None
    stop = Event()

    def work():
        while not stop.is_set():
            try:
                count = backfill()
            except Exception:
                logging.warning("vector_index_write_failed")
                count = 0
            stop.wait(0.1 if count else 5)

    thread = Thread(target=work, name="paperops-embedding", daemon=True)
    thread.start()

    def shutdown():
        stop.set()
        thread.join(timeout=5)

    return shutdown


def nearest(cursor, vector, paper_id, doc_type, document_id=None):
    from app.services.access import projects
    if any(x is not None and not is_int32(x) for x in (paper_id, document_id)):
        return []
    # 对已限定的项目和类型精确计算余弦距离，避免近似索引后过滤漏掉小项目。
    cursor.execute("""
        SELECT c.document_id, c.chunk_index, c.embedding <=> %s::vector AS distance
        FROM document_chunks c JOIN paper_documents d
          ON d.id=c.document_id AND d.paper_id=c.paper_id
        WHERE c.embedding_model=%s AND c.embedding IS NOT NULL
          AND (%s::integer IS NULL OR c.paper_id=%s)
          AND (%s::text IS NULL OR d.doc_type=%s)
          AND (%s::integer IS NULL OR d.id=%s)
          AND (%s::integer[] IS NULL OR c.paper_id=ANY(%s))
        ORDER BY distance, c.document_id, c.chunk_index LIMIT %s
    """, (_literal(vector), semantic.MODEL, paper_id, paper_id, doc_type, doc_type,
          document_id, document_id, projects(), projects(), DEPTH))
    return cursor.fetchall()


def combine(cursor, rows, sparse, query, limit, strategy, paper_id, doc_type, document_id=None, *, fetch=None):
    if strategy == "keyword" or (rows is not None and not rows):
        return sparse[:limit]
    try:
        vector = semantic.embed([query], query=True)[0]
        _literal(vector)
    except Exception:
        _failed("embed")
        return sparse[:limit]
    dense = nearest(cursor, vector, paper_id, doc_type, document_id)
    if not dense:
        return [] if strategy == "vector" else sparse[:limit]
    if rows is None:
        # 纯向量只取前 limit 段。混合检索只补取尚未包含在关键词候选中的正文。
        if strategy == "vector":
            dense = dense[:limit]
        lookup = {hybrid.key(row): row for row in sparse}
        missing = [hybrid.key(d) for d in dense if hybrid.key(d) not in lookup]
        if missing:
            lookup.update((hybrid.key(row), row) for row in fetch(missing))
    else:
        lookup = {hybrid.key(row): row for row in rows}
    similarity = {hybrid.key(d): 1 - d["distance"] for d in dense if hybrid.key(d) in lookup}
    if strategy == "vector":
        return [dict(lookup[k], score=round(sim, 6), retrieval="vector")
                for k, sim in list(similarity.items())[:limit]]

    # 两条通道分数尺度不同，只按名次倒数融合。相同片段只参与一次精排。
    lexical = {hybrid.key(r) for r in sparse}
    scores = {}
    for channel in ([hybrid.key(r) for r in sparse], list(similarity)):
        for i, key in enumerate(channel, 1):
            scores[key] = scores.get(key, 0) + 1 / (30 + i)
    ordered = sorted(scores, key=lambda k: (-scores[k], k))[:DEPTH]
    if strategy == "rerank":
        try:
            logits = semantic.rerank(query, [_text(lookup[k]) for k in ordered])
            if len(logits) != len(ordered) or not all(math.isfinite(v) for v in logits):
                raise ValueError("invalid ranking")
            # 只对纯向量候选设最低门槛，保留精确编号等原有关键词命中。
            ranked = [(k, v) for k, v in zip(ordered, logits) if k in lexical or v >= MIN_DENSE_LOGIT]
            ranked.sort(key=lambda pair: -pair[1])
            return [dict(lookup[k], score=round(1 / (1 + math.exp(-max(-50, v))), 8),
                         retrieval="rerank") for k, v in ranked[:limit]]
        except Exception:
            _failed("rerank")
    # 精排关闭或失败时使用更保守的语义准入条件。
    return [dict(lookup[k], score=round(scores[k], 8), retrieval="hybrid")
            for k in ordered if k in lexical or similarity.get(k, 0) >= 0.86][:limit]
