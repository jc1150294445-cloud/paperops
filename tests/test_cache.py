from concurrent.futures import ThreadPoolExecutor
from time import sleep

import fakeredis
import pytest
from redis import ConnectionError

from app.core import cache
from app.services import document_service as docs


@pytest.fixture
def remote(monkeypatch):
    fake = fakeredis.FakeRedis()
    monkeypatch.setattr(cache, "documents", cache.DocumentCache(fake))
    return fake


def test_search_hits_skip_rank_and_isolate_arguments(client, remote, monkeypatch):
    original = docs.rank_chunks
    calls = []

    def rank(*args):
        calls.append(1)
        return original(*args)

    monkeypatch.setattr(docs, "rank_chunks", rank)
    first = docs.search_documents("南向", 1, 2)
    assert first
    first[0]["snippet"] = "mutated"
    assert docs.search_documents("南向", 1, 2)[0]["snippet"] != "mutated"
    docs.search_documents("南向", 1, 1)
    docs.search_documents("南向", 2, 2)
    assert len(calls) == 3
    assert client.get("/health/cache").json()["redis_hits"] == 1
    assert all(0 < remote.ttl(k) <= 180 and "南向" not in k.decode() for k in remote.keys())


def test_commit_changes_version_even_for_cached_empty_result(client, remote):
    def search():
        return docs.search_documents("樱桃星球", 1)
    assert search() == search() == []
    before = docs.list_documents(1)
    doc = client.post("/documents", json={"paper_id": 1, "title": "测试", "content": "樱桃星球"}).json()
    assert len(docs.list_documents(1)) == len(before) + 1
    assert search()[0]["document_id"] == doc["id"]
    client.delete("/documents/" + str(doc["id"]))
    assert not search() and docs.list_documents(1) == before


def test_cache_recovery(client, remote, monkeypatch):
    def down(*args, **kwargs):
        raise ConnectionError("private error")

    with monkeypatch.context() as patch:
        patch.setattr(remote, "get", down)
        first = docs.list_documents()
        assert first == docs.list_documents()
        info = client.get("/health/cache").json()
        assert info["mode"] == "fallback" and info["local_hits"] == 1
        assert "private error" not in str(info)
    cache.documents.retry_after = 0
    assert docs.list_documents() == first == docs.list_documents()
    assert cache.documents.snapshot()["redis_hits"] == 1


def test_write_failure_and_bad_data(remote, monkeypatch):
    result = docs.list_documents()
    key, = remote.keys()
    remote.set(key, b"broken-json")

    def down(*args, **kwargs):
        raise ConnectionError()

    monkeypatch.setattr(remote, "set", down)
    assert docs.list_documents() == result == docs.list_documents()
    assert cache.documents.snapshot()["local_hits"] == 1


def test_review_cross_process_hits(client, remote, monkeypatch):
    ids = [client.post("/documents", json={"paper_id": 1, "doc_type": "reference",
           "title": title, "content": "降雨研究"}).json()["id"] for title in ("文献甲", "文献乙")]
    first = docs.review_sources(1, ids, "降雨")
    monkeypatch.setattr(cache, "documents", cache.DocumentCache(remote))
    assert first and first == docs.review_sources(1, ids, "降雨")
    assert cache.documents.snapshot()["redis_hits"] == 1
    assert docs.review_sources(2, ids, "降雨") == []


def test_concurrent_local_misses_load_once():
    local = cache.DocumentCache()
    calls = []

    def load():
        calls.append(1)
        sleep(.02)
        return [{"title": "same"}]

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: local.read("v", "list", [], load), range(8)))
    assert len(calls) == 1 and len(results) == 8
    assert local.snapshot()["local_hits"] == 7
