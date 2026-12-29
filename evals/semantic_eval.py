"""Offline pairing on fixed synthetic data; never reads application tables."""
import argparse
import json
import os
import sys
from contextlib import closing
from pathlib import Path
from time import perf_counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DB_NAME="paperops_test", LLM_API_KEY="", LLM_BASE_URL="")

from app.core import db, semantic
from app.services import document_service, quality, vector_service
from evals.holdout import dataset
from evals import multilingual
from evals.citation_eval import measure
from evals.retrieval import metrics, run


def evaluate(holdout=False, multilingual_set=False):
    if db.DB_CONFIG["dbname"] != "paperops_test" or db.DB_CONFIG["host"] not in ("localhost", "127.0.0.1", "::1"):
        raise RuntimeError("Only local paperops_test is allowed")
    holdout = holdout or multilingual_set
    report = multilingual.dataset() if multilingual_set else dataset() if holdout else run(1)
    methods = ("rerank", "verified") if holdout else ("keyword", "vector", "hybrid", "rerank")
    if holdout:
        methods += ("adaptive",)
    with closing(db.connect_db()) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT current_database() AS name")
        if cursor.fetchone()["name"] != "paperops_test":
            raise RuntimeError("Test database required")
        cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cursor.execute("CREATE TEMP TABLE paper_documents(id int, paper_id int, title text, doc_type text)")
        cursor.execute("""CREATE TEMP TABLE document_chunks(
            document_id int, paper_id int, chunk_index int, section_title text, content text,
            embedding vector(384), embedding_model text)""")
        corpus = report["corpus"]
        for start in range(0, len(corpus), 8):
            rows = corpus[start:start+8]
            vectors = semantic.embed([vector_service._text(r) for r in rows])
            for row, v in zip(rows, vectors, strict=True):
                cursor.execute("INSERT INTO pg_temp.paper_documents VALUES (%s,1,%s,'reference')",
                               (row["document_id"], row["section_title"]))
                cursor.execute("INSERT INTO pg_temp.document_chunks VALUES (%s,1,1,%s,%s,%s::vector,%s)",
                               (row["document_id"], row["section_title"], row["snippet"],
                                vector_service._literal(v), semantic.MODEL))
        semantic.rerank("test", ["test"])
        cases = []
        for i, sample in enumerate(report["cases"]):
            case = {k: sample[k] for k in ("query", "group", "target")}
            for method in (methods if i % 2 else methods[::-1]):
                before = perf_counter()
                if method in ("verified", "adaptive"):
                    def retrieve(query):
                        return document_service._search_documents(cursor, query, 1, 10, "reference", "rerank")
                    field = "verification" if method == "verified" else "adaptive_check"
                    hits, case[field] = quality.verify(case["query"], 10, retrieve, adaptive=method == "adaptive")
                else:
                    hits = document_service._search_documents(cursor, case["query"], 1, 10, "reference", method)
                ms = round((perf_counter() - before) * 1000, 2)
                if any(vector_service.cooldown.values()):
                    raise RuntimeError("Model fallback during evaluation")
                ids = [row["document_id"] for row in hits]
                case[method] = {"ids": ids, "rank": ids.index(case["target"]) + 1 if case["target"] in ids else 0,
                                "ms": ms}
            cases.append(case)
    summary = {m: metrics(cases, m) for m in methods}
    if holdout:
        positives = [case for case in cases if case["target"] is not None]
        for method in methods:
            summary[method]["false_reject"] = sum(not c[method]["ids"] for c in positives) / len(positives)
    extra = {}
    if multilingual_set:
        extra.update(claims=multilingual.evaluate_claims(), nli=semantic.NLI)
    elif holdout:
        extra.update(citations=measure())
    return {"cases": cases, "metrics": summary, **extra,
            "models": [semantic.MODEL, semantic.RANKER], "corpus": report["corpus"], "repeats": 1}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--multilingual", action="store_true", help="additional cross-language and NLI probes")
    group.add_argument("--holdout", action="store_true", help="compare BGE and verified retrieval on holdout v1")
    args = parser.parse_args()
    try:
        result = evaluate(args.holdout, args.multilingual)
    except Exception as error:
        raise SystemExit("Check paperops_test, pgvector and local ONNX files: " + type(error).__name__) from None
    print(json.dumps(result["metrics"], indent=2))
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
