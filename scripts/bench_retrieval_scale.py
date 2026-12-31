"""Local retrieval scaling benchmark. One test DB session and fresh process per size."""
import argparse
import json
import os
import platform
import subprocess
import sys
from contextlib import closing, contextmanager, ExitStack
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(DB_NAME="paperops_test", LLM_BASE_URL="", LLM_API_KEY="", PAPEROPS_REDIS="0")

from psycopg2.extras import RealDictCursor, execute_values

from app.core import cache, config, db, db_pool, semantic
from app.services import document_service as docs, hybrid, lexical_index, vector_service as vectors

SIZES = (1000, 10000, 50000, 100000)
METHODS = ("keyword", "vector", "hybrid", "rerank")
QUERIES = ("R731 南向观测", "上游测站 设备漂移", "雷达回波 遮挡", "降雨预报 误差", "河道水位 缺测")
REPEATS = 5


def peak_mib():
    """OS high-water mark, including the interpreter and models, excluding the DB."""
    if os.name == "nt":
        import ctypes as ct
        from ctypes import wintypes as w

        class Counters(ct.Structure):
            _fields_ = [("cb", w.DWORD), ("faults", w.DWORD), ("peak", ct.c_size_t),
                        ("remaining", ct.c_size_t * 7)]

        data = Counters()
        data.cb = ct.sizeof(data)
        current = ct.windll.kernel32.GetCurrentProcess
        current.restype = w.HANDLE
        info = ct.windll.psapi.GetProcessMemoryInfo
        info.argtypes = [w.HANDLE, ct.POINTER(Counters), w.DWORD]
        if not info(current(), ct.byref(data), data.cb):
            raise ct.WinError()
        value = data.peak
    else:
        import resource
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    return round(value / 2**20, 1)


def require_local(settings):
    if settings.get("dbname") != "paperops_test" or settings.get("host") not in ("127.0.0.1", "::1", "localhost"):
        raise RuntimeError("仅允许使用本机 paperops_test")


def corpus():
    for i in range(128):
        topic = QUERIES[i % len(QUERIES)]
        yield {"section_title": f"区域{i % 8} 观测记录",
               "snippet": f"站点 S{i:03d} 记录{topic}。按小时核对仪器读数，剔除缺失时段后对比相邻测站，"
                          f"采用第{i % 12 + 1}月留出样本复核，偏差为{i % 17 + 1}毫米。"}


def prepare(conn, size, dense):
    # Temporary relations shadow the app tables only in this connection.
    with conn.cursor() as cur:
        cur.execute("SELECT current_database() AS name")
        if cur.fetchone()["name"] != "paperops_test":
            raise RuntimeError("测试库校验失败")
        cur.execute("CREATE TEMP TABLE paper_document_revisions(paper_id int PRIMARY KEY, version uuid)")
        cur.execute("INSERT INTO pg_temp.paper_document_revisions VALUES (1,gen_random_uuid())")
        cur.execute("CREATE TEMP TABLE paper_documents(id int PRIMARY KEY, paper_id int, title text, doc_type text)")
        cur.execute("""INSERT INTO pg_temp.paper_documents
                       SELECT i,1,'模拟资料 '||i,'reference' FROM generate_series(1,%s) i""", ((size+99)//100,))
        if dense:
            cur.execute("SELECT extversion FROM pg_extension WHERE extname='vector'")
            extension = cur.fetchone()
            if not extension or not all(semantic.installed(k) for k in ("embed", "rerank")):
                raise RuntimeError("需要 pgvector 和本地 E5/BGE 模型。仅测关键词可加 --keyword-only")
            cur.execute("CREATE TEMP TABLE samples(id int PRIMARY KEY, heading text, body text, embedding vector(384))")
        else:
            cur.execute("CREATE TEMP TABLE samples(id int PRIMARY KEY, heading text, body text, embedding text)")
        rows = list(corpus())
        for start in range(0, len(rows), 8):
            batch = rows[start:start+8]
            embeddings = ([vectors._literal(v) for v in semantic.embed([vectors._text(r) for r in batch])]
                          if dense else [None] * len(batch))
            execute_values(cur, "INSERT INTO pg_temp.samples VALUES %s", [
                (start+i, r["section_title"], r["snippet"], v)
                for i, (r, v) in enumerate(zip(batch, embeddings, strict=True))])
        cur.execute("""CREATE TEMP TABLE document_chunks AS
                       SELECT (n/100)+1 AS document_id, 1 AS paper_id, mod(n,100)+1 AS chunk_index,
                              heading AS section_title, body AS content, embedding, %s::text AS embedding_model
                       FROM generate_series(0,%s) n JOIN pg_temp.samples s ON s.id=mod(n,%s)""",
                    (semantic.MODEL, size-1, len(rows)))
        cur.execute("CREATE INDEX ON pg_temp.document_chunks(paper_id)")
        cur.execute("CREATE UNIQUE INDEX ON pg_temp.document_chunks(document_id,chunk_index)")
        cur.execute("ANALYZE pg_temp.document_chunks")
        cur.execute("ANALYZE pg_temp.paper_documents")
        cur.execute("SELECT count(*) AS n,count(embedding) AS vectors FROM pg_temp.document_chunks")
        counts = cur.fetchone()
        if counts["n"] != size or counts["vectors"] != (size if dense else 0):
            raise RuntimeError("生成规模校验失败")
    conn.commit()
    return extension["extversion"] if dense else None


def elapsed(start):
    return round((perf_counter() - start) * 1000, 3)


def timed(fn, values, key):
    def call(*args, **kwargs):
        start = perf_counter()
        result = fn(*args, **kwargs)
        values[key] = elapsed(start)
        return result
    return call


def baseline(cursor, query, paper_id, top_k, doc_type, strategy, *, versions=None):
    """原路径读取全部片段，并在每次检索时重新分词。"""
    rows = docs._read_chunks(cursor, paper_id, doc_type)
    sparse = [] if strategy == "vector" else docs.rank_chunks(
        rows, query, top_k if strategy == "keyword" else vectors.DEPTH)
    return vectors.combine(cursor, rows, sparse, query, top_k, strategy, paper_id, doc_type)


def original_concepts(text):
    return {i for i, pattern in enumerate(hybrid.PATTERNS) if pattern.search(text)}


def measure(conn, query, strategy, *, previous=False, capture=None):
    stages = {"fetch_ms": 0, "fetched_rows": 0}
    backend = cache.DocumentCache(ttl=180)

    class ProfileCursor(RealDictCursor):
        def execute(self, sql, args=None):
            self.full_scan = "AS snippet" in sql and "FROM document_chunks" in sql
            self.start = perf_counter()
            return super().execute(sql, args)

        def fetchall(self):
            rows = super().fetchall()
            if self.full_scan:
                stages["fetch_ms"] += elapsed(self.start)
                stages["fetched_rows"] += len(rows)
            return rows

    @contextmanager
    def borrow():
        try:
            yield conn
        finally:
            conn.rollback()

    def search():
        start = perf_counter()
        rows = docs.search_documents(query, paper_id=1, top_k=5, doc_type="reference", strategy=strategy)
        return rows, elapsed(start)

    # Only the test session is substituted. Use the actual service, cache, ranking and model code.
    conn.cursor_factory = ProfileCursor
    with ExitStack() as stack:
        stack.enter_context(patch.object(db_pool, "connection", borrow))
        stack.enter_context(patch.object(cache, "documents", backend))
        if previous:
            stack.enter_context(patch.object(docs, "_search_documents", baseline))
            stack.enter_context(patch.object(hybrid, "concepts", original_concepts))
        for module, name in ((docs, "rank_chunks"), (vectors, "nearest"), (semantic, "embed"),
                             (semantic, "rerank"), (lexical_index, "build"), (lexical_index.Index, "search")):
            stack.enter_context(patch.object(module, name, timed(getattr(module, name), stages, name + "_ms")))
        if vectors.mode(strategy) != strategy:
            raise RuntimeError("策略不可用，拒绝记录降级成绩")
        first, miss = search()
        if len(first) != 5 or any(r["paper_id"] != 1 for r in first):
            raise RuntimeError("返回结果数量或范围异常")
        if strategy != "keyword" and any(row.get("retrieval") != strategy for row in first):
            raise RuntimeError("语义检索发生降级")
        hits = []
        for _ in range(REPEATS):
            result, ms = search()
            if result != first:
                raise RuntimeError("缓存结果与未命中结果不同")
            hits.append(ms)
        stats = backend.snapshot()
        if stats["local_hits"] != REPEATS or stats["misses"] != 1:
            raise RuntimeError("缓存命中次数异常")
    if capture is not None:
        capture.extend(first)
    return dict(strategy=strategy, query=query, miss_ms=miss, local_hits_ms=hits,
                top5=[[r["document_id"], r["chunk_index"]] for r in first], **stages)


def run_size(size, dense, paired=False, distinct=False):
    require_local(config.DB_CONFIG)
    methods = METHODS if dense else METHODS[:1]
    samples = []
    with closing(db.connect_db()) as conn, patch.object(db, "vector_ready", dense):
        version = prepare(conn, size, dense)
        if distinct:
            if dense:
                raise ValueError("不同正文实验只运行关键词检索")
            # 给每一行加入独立测站号和观测值，不能复用同一段文本的分词结果。
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE pg_temp.document_chunks
                    SET content = content || ' 测站编号 U' || ((document_id-1)*100+chunk_index)
                                  || ' 观测值 ' || mod(document_id*17+chunk_index, 997)
                """)
                cur.execute("ANALYZE pg_temp.document_chunks")
                cur.execute("SELECT count(DISTINCT content) AS n FROM pg_temp.document_chunks")
                if cur.fetchone()["n"] != size:
                    raise RuntimeError("片段正文去重检查失败")
            conn.commit()
        if dense:
            semantic.embed(["预热"], query=True)
            semantic.rerank("预热", ["预热"])
        warm_peak = peak_mib()
        # 第一个请求承担建索引的成本。后续每个问题都用全新的结果缓存。
        cold = measure(conn, QUERIES[0] if distinct else "建索引 观测", "keyword")
        if "build_ms" not in cold or "search_ms" not in cold:
            raise RuntimeError("索引未建成，检查测试规模或内存预算")
        previous = []
        for i, query in enumerate(QUERIES):
            for mode in methods[i % len(methods):] + methods[:i % len(methods)]:
                paths = (False, True) if paired else (False,)
                answers = {}
                for old in (paths[::-1] if i % 2 else paths):
                    answers[old] = []
                    row = measure(conn, query, mode, previous=old, capture=answers[old])
                    (previous if old else samples).append(row)
                if paired and answers[True] != answers[False]:
                    raise RuntimeError(f"新旧路径的前五条或分数不一致 {size} {mode} {query}")
                print(size, i+1, mode, samples[-1]["miss_ms"], file=sys.stderr, flush=True)
        result = dict(chunks=size, postgres=conn.server_version, pgvector=version,
                      setup_peak_mib=warm_peak, process_peak_mib=peak_mib(), samples=samples,
                      cold=cold, index_estimate_mib=round(lexical_index._indexes.currsize / 2**20, 2))
        if paired:
            result.update(baseline=previous, before=summarize(previous), equal_top5=len(samples))
        return result


def summarize(samples):
    output = {}
    for method in dict.fromkeys(row["strategy"] for row in samples):
        group = [r for r in samples if r["strategy"] == method]
        keys = ("miss_ms", "search_ms", "fetch_ms", "fetched_rows", "rank_chunks_ms", "embed_ms", "nearest_ms", "rerank_ms")
        metrics = {key: median(row[key] for row in group) for key in keys if key in group[0]}
        metrics["local_hit_ms"] = median(ms for r in group for ms in r["local_hits_ms"])
        output[method] = metrics
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", choices=SIZES, default=SIZES)
    parser.add_argument("--keyword-only", action="store_true")
    parser.add_argument("--paired", action="store_true", help="同时运行全量读取对照，逐条核对结果")
    parser.add_argument("--distinct-keywords", action="store_true", help="关键词模式，每行附加不同编号和数值")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--worker", type=int, choices=SIZES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.distinct_keywords:
        args.keyword_only = True
    if args.worker:
        print(json.dumps(run_size(args.worker, not args.keyword_only, args.paired, args.distinct_keywords)))
        return
    report = dict(platform=platform.system(), python=platform.python_version(), templates=len(list(corpus())),
                  distinct_keywords=args.distinct_keywords,
                  embed=None if args.keyword_only else semantic.MODEL,
                  ranker=None if args.keyword_only else semantic.RANKER, results=[])
    for n in dict.fromkeys(args.sizes):
        cmd = [sys.executable, str(Path(__file__).resolve()), "--worker", str(n)]
        if args.keyword_only:
            cmd.append("--keyword-only")
        if args.paired:
            cmd.append("--paired")
        if args.distinct_keywords:
            cmd.append("--distinct-keywords")
        result = json.loads(subprocess.run(cmd, stdout=subprocess.PIPE, check=True).stdout)
        result["medians"] = summarize(result["samples"])
        report["results"].append(result)
        print(n, json.dumps(result["medians"]), flush=True)
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            json.dump(report, out, indent=2, ensure_ascii=False)
            out.write("\n")


if __name__ == "__main__":
    main()
