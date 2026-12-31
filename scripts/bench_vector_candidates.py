"""Compare the full-read baseline and the current vector service on temporary data."""
import argparse
import json
import os
import sys
from contextlib import closing
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(DB_NAME="paperops_test", LLM_API_KEY="", LLM_BASE_URL="", PAPEROPS_REDIS="0")

from app.core import config, db, semantic
from app.services import document_service as docs, vector_service as vectors
from scripts.bench_retrieval_scale import SIZES, QUERIES, baseline, elapsed, prepare, require_local


def compare(size):
    require_local(config.DB_CONFIG)
    with closing(db.connect_db()) as conn, patch.object(db, "vector_ready", True):
        prepare(conn, size, True)
        with conn.cursor() as cur:
            semantic.embed(["预热"], query=True)
            measurements = []
            for i, q in enumerate(QUERIES):
                row = {"query": q}
                results = {}
                for path in (("baseline", "current") if i % 2 == 0 else ("current", "baseline")):
                    start = perf_counter()
                    results[path] = (docs._search_documents(cur, q, 1, 5, "reference", "vector")
                                     if path == "current" else baseline(cur, q, 1, 5, "reference", "vector"))
                    row[path + "_ms"] = elapsed(start)
                if len(results["current"]) != 5 or results["current"] != results["baseline"]:
                    raise RuntimeError("前五条记录、顺序或分数不一致")
                measurements.append(row)
    return dict(chunks=size, samples=measurements, equal_top5=len(measurements),
                medians={k: median(r[k] for r in measurements) for k in ("baseline_ms", "current_ms")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    results = []
    for n in SIZES:
        results.append(compare(n))
        print(n, results[-1]["medians"], flush=True)
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            json.dump(results, out, indent=2, ensure_ascii=False)
            out.write("\n")
