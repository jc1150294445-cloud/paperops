"""检索规模脚本自测。只用临时表，CI 不要求下载模型。"""
from contextlib import closing

import pytest

from app.core import cache, db, semantic
from app.services import document_service as docs
from scripts import bench_retrieval_scale as scale


@pytest.mark.parametrize("host, name", [
    ("example.invalid", "paperops_test"), ("127.0.0.1", "production"), ("localhost", None)
])
def test_reject_other_databases_before_connect(monkeypatch, host, name):
    monkeypatch.setattr(scale.config, "DB_CONFIG", {"host": host, "dbname": name})
    monkeypatch.setattr(db, "connect_db", lambda: pytest.fail("不应连接"))
    with pytest.raises(RuntimeError, match="paperops_test"):
        scale.run_size(1000, False)


def test_keyword_measurement_isolated_and_repeatable(monkeypatch):
    def no_model(*args, **kw):
        pytest.fail("关键词模式不能加载模型")

    monkeypatch.setattr(semantic, "embed", no_model)
    monkeypatch.setattr(semantic, "rerank", no_model)
    previous = cache.documents
    with closing(db.connect_db()) as conn:
        scale.prepare(conn, 1000, False)
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) AS n FROM pg_temp.document_chunks")
            assert cur.fetchone()["n"] == 1000
        conn.rollback()
        a = scale.measure(conn, scale.QUERIES[0], "keyword")
        b = scale.measure(conn, scale.QUERIES[0], "keyword")
        assert a["top5"] == b["top5"] and len(a["top5"]) == 5
        assert a["fetched_rows"] == 1005 and b["fetched_rows"] == 5
        assert a["build_ms"] > 0 and "build_ms" not in b
        assert b["search_ms"] > 0 and len(a["local_hits_ms"]) == scale.REPEATS
        original = scale.measure(conn, scale.QUERIES[0], "keyword", previous=True)
        assert original["fetched_rows"] == 1000 and original["top5"] == b["top5"]
    assert cache.documents is previous


def test_unavailable_strategy_does_not_record_fallback(monkeypatch):
    monkeypatch.setattr(db, "vector_ready", False)
    with closing(db.connect_db()) as conn, pytest.raises(RuntimeError, match="降级"):
        scale.measure(conn, scale.QUERIES[0], "vector")


def test_cache_mismatch_rejected(monkeypatch):
    real = docs.search_documents
    calls = []

    def changed(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs) if len(calls) == 1 else []

    monkeypatch.setattr(docs, "search_documents", changed)
    with closing(db.connect_db()) as conn, pytest.raises(RuntimeError, match="不同"):
        scale.prepare(conn, 1000, False)
        scale.measure(conn, scale.QUERIES[0], "keyword")


def test_separate_hit_and_miss_medians():
    samples = [
        dict(strategy="keyword", miss_ms=v, local_hits_ms=[1, 2, 3]) for v in (80, 5, 20)
    ] + [dict(strategy="vector", miss_ms=3, local_hits_ms=[0.5], nearest_ms=1)]
    summary = scale.summarize(samples)
    assert summary["keyword"] == {"miss_ms": 20, "local_hit_ms": 2}
    assert summary["vector"] == {"miss_ms": 3, "local_hit_ms": 0.5, "nearest_ms": 1}
