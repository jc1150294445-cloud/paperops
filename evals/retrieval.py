"""固定语料上的配对检索实验。无数据库、模型及网络调用。"""
import argparse
import json
import math
import os
import sys
from pathlib import Path
from statistics import median
from time import perf_counter_ns

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DB_NAME="paperops_test", LLM_API_KEY="", LLM_BASE_URL="")

from app.services.document_service import rank_chunks
from evals.retrieval_cases import SAMPLES, NEGATIVE, DISTRACTORS


def metrics(cases, method):
    ranks = [case[method]["rank"] for case in cases if case["target"] is not None]
    negatives = [case for case in cases if case["target"] is None]
    times = sorted(case[method]["ms"] for case in cases)
    return {
        "hit1": sum(rank == 1 for rank in ranks) / len(ranks),
        "hit3": sum(0 < rank <= 3 for rank in ranks) / len(ranks),
        "mrr10": sum(1 / rank for rank in ranks if rank) / len(ranks),
        "false_positive": sum(bool(row[method]["ids"]) for row in negatives) / len(negatives),
        "p95_ms": times[math.ceil(.95 * len(times)) - 1],
    }


def run(repeats=5):
    rows = [{"document_id": i, "chunk_index": 1, "section_title": title, "snippet": text}
            for i, (title, text, *_) in enumerate([*SAMPLES, *DISTRACTORS], 1)]
    cases = [{"query": sample[col], "group": group, "target": i}
             for col, group in [(2, "同语种"), (3, "跨语种")] for i, sample in enumerate(SAMPLES, 1)]
    cases.extend({"query": q, "group": "无答案", "target": None} for q in NEGATIVE)
    methods = ["bm25", "hybrid"]
    for index, case in enumerate(cases):
        for method in (methods if index % 2 else methods[::-1]):
            times = []
            for _ in range(repeats):
                start = perf_counter_ns()
                hits = rank_chunks(rows, case["query"], 10, lexical_only=method == "bm25")
                times.append((perf_counter_ns() - start) / 1e6)
            ids = [h["document_id"] for h in hits]
            target = case["target"]
            case[method] = {"ids": ids, "rank": ids.index(target) + 1 if target in ids else 0,
                            "ms": round(median(times), 4)}
    return {"version": 1, "repeats": repeats, "corpus": rows, "cases": cases,
            "metrics": {m: metrics(cases, m) for m in methods}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = run()
    print(json.dumps(report["metrics"], indent=2))
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
