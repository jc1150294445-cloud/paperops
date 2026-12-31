"""Exact ranking, access boundaries and index reuse on real PostgreSQL fixtures."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from app.core import db_pool
from app.schemas.document import DocumentCreate
from app.services import access, document_service as docs, hybrid, lexical_index, write_transaction
from scripts.bench_retrieval_scale import baseline, original_concepts


def populate(pid=1, kind="reference"):
    doc = docs.create_document(DocumentCreate(
        paper_id=pid, title=f"统计 {pid}", content="第一节", doc_type=kind))
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("""
            INSERT INTO document_chunks(document_id, paper_id, chunk_index, section_title, content, created_at)
            SELECT %s, %s, n, CASE WHEN mod(n,4)=0 THEN '降雨 观测' ELSE '现场记录' END,
                   'S' || n || ' ' || repeat('实验校准 ',mod(n,5)) ||
                   CASE mod(n,3) WHEN 0 THEN 'rainfall MAE 缺测' WHEN 1 THEN '降雨 RMSE'
                                 ELSE '风力 data sets' END, '2026-12-31'
            FROM generate_series(2,321) n
        """, (doc["id"], pid))
    return doc["id"]


def test_same_scores_unique_chunks_and_type_filters(client):
    populate()
    populate(2, "draft")
    for query in ("降雨", "观测", "S61", "rainfall", "RMSE MAE", "现场记录", "实验校准", "降", "不存在", "！？"):
        for pid, kind, limit in ((1, "reference", 1), (None, None, 10), (2, "draft", 5)):
            with db_pool.connection() as conn, conn.cursor() as cur:
                expected = baseline(cur, query, pid, limit, kind, "keyword")
            assert docs.search_documents(query, pid, limit, kind, "keyword") == expected
    reply = client.post("/documents/search", json={"paper_id": 1, "strategy": "keyword",
                         "query": "S308", "doc_type": "reference", "top_k": 1})
    assert reply.status_code == 200
    assert reply.json()["items"][0]["chunk_index"] == 308


def test_alias_boundaries():
    for group in hybrid.ALIASES:
        for term in group.split("|"):
            for text in (term, term+"s", "a"+term, term+"9", "北京 "+term+" 甲"):
                assert hybrid.concepts(text) == original_concepts(text)


def test_version_change_rebuilds_only_affected_index(client, monkeypatch):
    document = populate()
    spy = Mock(wraps=lexical_index.build)
    monkeypatch.setattr(lexical_index, "build", spy)
    assert docs.search_documents("S101", 1)
    populate(2)
    assert docs.search_documents("S102", 1)
    assert spy.call_count == 1
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE document_chunks SET content=%s WHERE document_id=%s AND chunk_index=101",
                    ("专门的新词苗圃", document))
    assert not docs.search_documents("S101", 1)
    assert docs.search_documents("苗圃", 1)[0]["chunk_index"] == 101
    assert spy.call_count == 2


def test_membership_filters_index_and_candidate_fetch(client):
    a, b = populate(), populate(2)
    assert {r["paper_id"] for r in docs.search_documents("S66")} == {1, 2}
    token = access.current.set(access.Principal(7, "viewer", False, {2: "viewer"}, "local"))
    try:
        assert {r["paper_id"] for r in docs.search_documents("S66")} == {2}
        assert docs.search_documents("S66", 1) == []
        with db_pool.connection() as conn, conn.cursor() as cur:
            assert [r["document_id"] for r in docs._read_chunks(cur, None, None, [(a, 66), (b, 66)])] == [b]
            assert not docs._read_chunks(cur, 2, "draft", [(b, 66)])
    finally:
        access.current.reset(token)


def test_memory_limit_falls_back_to_full_ranking(client, monkeypatch):
    populate()
    monkeypatch.setattr(lexical_index, "MAX_BYTES", 10)
    spy = Mock(wraps=lexical_index.build)
    monkeypatch.setattr(lexical_index, "build", spy)
    with db_pool.connection() as conn, conn.cursor() as cur:
        old = baseline(cur, "降雨", 1, 5, None, "keyword")
    assert old and docs.search_documents("降雨", 1) == old
    assert docs.search_documents("S117", 1)
    assert spy.call_count == 1


def test_different_questions_share_one_build(client, monkeypatch):
    populate()
    spy = Mock(wraps=lexical_index.build)
    monkeypatch.setattr(lexical_index, "build", spy)
    with ThreadPoolExecutor(max_workers=4) as executor:
        rows = list(executor.map(lambda n: docs.search_documents(f"S{n}", 1), range(110, 114)))
    assert [result[0]["chunk_index"] for result in rows] == list(range(110, 114))
    assert spy.call_count == 1
