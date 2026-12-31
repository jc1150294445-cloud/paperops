from contextlib import closing
from unittest.mock import Mock

import pytest

from app.agent import tools
from app.core import config, db, semantic
from app.services import document_service as docs, vector_service as vectors


def unit(i):
    return [float(k == i) for k in range(semantic.DIM)]


def test_default_fallback_and_api_contract(client):
    assert client.get("/documents/retrieval/status").json()["mode"] == "keyword"
    assert client.get("/documents/retrieval/status?paper_id=999999999999").status_code == 404
    for strategy in ("keyword", "auto", "hybrid", "rerank"):
        result = client.post("/documents/search", json={"query": "南向", "strategy": strategy})
        assert result.status_code == 200 and result.json()["items"]
    assert client.post("/documents/search", json={"query": "test", "strategy": "invalid"}).status_code == 422
    assert docs.search_documents("abc", 2**31) == []
    assert vectors.nearest(None, [], 2**31, None) == []
    assert vectors.nearest(None, [], 1, None, -(2**31)-1) == []
    assert "strategy" not in tools.READ_TOOLS["search_paper_docs"].schema.model_fields


@pytest.mark.parametrize("value", [[0.0]*384, unit(0)[:-1], [float("nan")]*384, [float("inf")]*384])
def test_vector_validation(value):
    with pytest.raises(ValueError):
        vectors._literal(value)


@pytest.fixture
def indexed(monkeypatch, reset_test_tables):
    with closing(db.connect_db()) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT current_database() AS db")
        assert cursor.fetchone()["db"] == "paperops_test"
        cursor.execute("SELECT 1 FROM pg_available_extensions WHERE name='vector'")
        if not cursor.fetchone():
            pytest.skip("pgvector integration requires server extension")
    monkeypatch.setattr(config, "VECTOR_ENABLED", True)
    monkeypatch.setattr(config, "RERANK_ENABLED", True)
    monkeypatch.setattr(db, "vector_ready", False)
    monkeypatch.setattr(semantic, "installed", lambda name: True)
    monkeypatch.setattr(vectors, "cooldown", {"embed": 0.0, "rerank": 0.0})
    monkeypatch.setattr(semantic, "embed", lambda texts, query=False: [
        unit(0 if query or "样本量" in t else 1) for t in texts
    ])
    monkeypatch.setattr(semantic, "rerank", lambda q, texts: [3 if "显著性" in t else -9 for t in texts])
    db.init_db()
    assert db.vector_ready
    assert vectors.status()["indexed"] == 0
    assert vectors.backfill() == 4
    assert vectors.backfill() == 0


def test_vector_recall_scope_and_rerank(indexed):
    dense = docs.search_documents("confidence", 1, 1, strategy="vector")
    assert dense[0]["chunk_index"] == 2 and dense[0]["score"] == 1
    assert not docs.search_documents("confidence", 1, 1, strategy="keyword")
    assert not docs.search_documents("confidence", 1, 1, doc_type="draft")
    assert vectors.status(2)["indexed"] == 2
    assert all(r["paper_id"] == 2 for r in docs.search_documents("confidence", 2, strategy="vector"))
    hits = tools.execute_read("search_paper_docs", {"query":"confidence", "paper_id":1})
    assert len(hits) == 1 and hits[0]["retrieval"] == "rerank"
    assert hits[0]["chunk_index"] == 1 and "显著性" in hits[0]["section_title"]
    assert not any("embedding" in hit for hit in hits)


def test_invalidation_and_scoped_review(indexed):
    from app.schemas.document import DocumentCreate
    ids = [docs.create_document(DocumentCreate(paper_id=1, title=title, doc_type="reference",
            content="## 阅读\n补充样本量。\n## 显著性\n补充证据。"))["id"] for title in ("甲", "乙")]
    assert docs.search_documents("confidence", 1, doc_type="reference") == []
    assert vectors.backfill() == 4
    hits = docs.search_documents("confidence", 1, doc_type="reference")
    assert {r["document_id"] for r in hits} == set(ids)
    review = docs.review_sources(1, ids, "confidence")
    assert [(r["document_id"], r["chunk_index"]) for r in review] == [(i, 2) for i in ids]
    assert docs.review_sources(2, ids, "confidence") == []
    docs.delete_document(ids[0])
    assert vectors.status(1)["indexed"] == 4
    assert len(docs.search_documents("confidence", 1, doc_type="reference")) == 1


def test_stale_embedding_is_not_written(indexed, monkeypatch):
    def change():
        with closing(db.connect_db()) as conn, conn, conn.cursor() as cursor:
            cursor.execute("UPDATE document_chunks SET content=content || 'x' WHERE id=1")
    change()
    assert vectors.status()["indexed"] == 3

    def concurrent_edit(texts):
        change()
        return [unit(0)]

    monkeypatch.setattr(semantic, "embed", concurrent_edit)
    assert vectors.backfill() == 0
    assert vectors.status()["indexed"] == 3


def test_retry_and_redaction(indexed, monkeypatch, caplog):
    for stage, query in [("rerank", "南向"), ("embed", "样本量")]:
        with monkeypatch.context() as patch:
            patch.setattr(semantic, stage, Mock(side_effect=RuntimeError("private-marker")))
            result = docs.search_documents(query, 1)
            assert result
            assert vectors.mode() == ("hybrid" if stage == "rerank" else "keyword")
            assert "private-marker" not in caplog.text
        vectors.cooldown[stage] = 0.1
        assert docs.search_documents(query, 1)[0]["retrieval"] == "rerank"


def test_bad_bge_output_falls_back(indexed, monkeypatch):
    monkeypatch.setattr(semantic, "rerank", lambda q, texts: [float("nan")] * len(texts))
    assert docs.search_documents("样本量", 1)[0]["retrieval"] == "hybrid"
    assert vectors.mode() == "hybrid"


def test_vector_only_materializes_requested_hits(indexed, monkeypatch):
    from app.services import access

    read = Mock(wraps=docs._read_chunks)
    monkeypatch.setattr(docs, "_read_chunks", read)
    token = access.current.set(access.Principal(8, "reader", False, {2: "viewer"}, "test"))
    try:
        result = docs.search_documents("confidence", None, 1, "draft", "vector")
        assert len(result) == 1 and result[0]["paper_id"] == 2
        assert len(read.call_args.args[3]) == 1
        assert not docs.search_documents("confidence", 1, 5, None, "vector")
        assert not docs.search_documents("confidence", 2, 5, "review", "vector")
        assert read.call_count == 1
    finally:
        access.current.reset(token)


@pytest.mark.parametrize("strategy", ["keyword", "vector", "hybrid", "rerank"])
def test_indexed_search_parity_including_semantic_only_hits(indexed, monkeypatch, strategy):
    from app.services import lexical_index
    from scripts.bench_retrieval_scale import baseline

    monkeypatch.setattr(lexical_index, "MIN_ROWS", 1)
    for query in ("confidence", "南向", "样本量", "降雨"):
        with closing(db.connect_db()) as conn, conn.cursor() as cur:
            old = baseline(cur, query, None, 5, None, strategy)
        assert docs.search_documents(query, None, 5, None, strategy) == old


def test_indexed_ranker_failure_preserves_fallback(indexed, monkeypatch):
    from app.services import lexical_index
    monkeypatch.setattr(lexical_index, "MIN_ROWS", 1)
    monkeypatch.setattr(semantic, "embed", Mock(side_effect=RuntimeError("model unavailable")))
    result = docs.search_documents("南向", 1, strategy="hybrid")
    assert result and result == docs.search_documents("南向", 1, strategy="keyword")
