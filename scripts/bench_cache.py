"""Service-level benchmark on disposable Compose infrastructure only."""
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from math import ceil
from statistics import mean
from time import perf_counter
from unittest.mock import patch

from app.core import cache, config, db
from app.schemas.document import DocumentCreate
from app.schemas.paper import PaperCreate
from app.services import document_service as docs, paper_service

QUERIES = [f"R{100+i} 流速 采样误差" for i in range(8)]
REQUESTS = 128
CONCURRENCY = 4


class Bypass:
    @staticmethod
    def read(revision, operation, arguments, load):
        return load()


def prepare():
    if (config.DB_CONFIG["dbname"] != "paperops_test" or config.DB_CONFIG["host"] != "testdb"
            or config.REDIS_HOST != "testcache" or config.LLM_API_KEY or config.LLM_BASE_URL):
        raise RuntimeError("Only the isolated benchmark stack is supported")
    with closing(db.connect_db()) as conn, conn.cursor() as cur:
        cur.execute("SELECT current_database() AS name, to_regclass('papers') AS existing")
        row = cur.fetchone()
        if row["name"] != "paperops_test" or row["existing"] is not None:
            raise RuntimeError("A fresh paperops_test is required")
    db.init_db()
    pid = paper_service.create_paper(PaperCreate(code="BENCH", title="流速监测"))["id"]
    for i in range(40):
        content = "\n".join(
            f"## 测点 {j}\nR{100+i} 河道流速，采样误差 {j}%，记录传感器校准过程和气象条件。"
            for j in range(5)
        )
        docs.create_document(DocumentCreate(paper_id=pid, title=f"监测 {i}", content=content))
    return pid


def measure(pid, name, backend, reference):
    def search(q):
        return docs.search_documents(q, pid, top_k=5, strategy="keyword")

    def measured(index):
        query = QUERIES[index % len(QUERIES)]
        start = perf_counter()
        rows = search(query)
        elapsed = perf_counter() - start
        if rows != reference[query]:
            raise RuntimeError("Cache changed search results")
        return elapsed * 1000

    with patch.object(cache, "documents", backend):
        for query in QUERIES:
            rows = search(query)
            if not rows or rows != reference.setdefault(query, rows):
                raise RuntimeError("Invalid baseline or warm-up")
        with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
            start = perf_counter()
            times = sorted(pool.map(measured, range(REQUESTS)))
            total = perf_counter() - start
        if name != "bypass":
            stats = backend.snapshot()
            if stats[name + "_hits"] != REQUESTS or stats["redis_errors"]:
                raise RuntimeError("Cache misses or Redis fallback during measurement")
        print(json.dumps(dict(mode=name, requests=REQUESTS, concurrency=CONCURRENCY,
                              avg_ms=round(mean(times), 2), p95_ms=round(times[ceil(.95*REQUESTS)-1], 2),
                              qps=round(REQUESTS/total, 1))))


if __name__ == "__main__":
    paper = prepare()
    baseline = {}
    remote = cache.redis_client()
    remote.ping()
    measure(paper, "bypass", Bypass(), baseline)
    measure(paper, "local", cache.DocumentCache(), baseline)
    measure(paper, "redis", cache.DocumentCache(remote), baseline)
    with patch.object(cache, "documents", cache.DocumentCache(cache.redis_client())):
        if docs.search_documents(QUERIES[0], paper, strategy="keyword") != baseline[QUERIES[0]]:
            raise RuntimeError("Read from second cache client failed")
        if cache.documents.snapshot()["redis_hits"] != 1:
            raise RuntimeError("No shared cache hit")
    print("Result equality and shared cache hit verified")
