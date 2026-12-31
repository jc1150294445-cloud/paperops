"""Compare GET /tasks/{id} with and without the API pool using an isolated test schema."""
import json
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from math import ceil
from pathlib import Path
from statistics import median
from threading import Lock
from time import perf_counter
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(DB_NAME="paperops_test", LLM_BASE_URL="", LLM_API_KEY="")

import psycopg2

from app.core import config, db, db_pool
from app.services import auth_service, write_transaction
from evals.run_eval import sandbox


def viewer():
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, paper_id FROM tasks WHERE paper_id IS NOT NULL ORDER BY id LIMIT 1")
        task = cur.fetchone()
        cur.execute("INSERT INTO account_users(username,password_hash) VALUES (%s,%s) RETURNING id",
                    ("pool_viewer", "disabled"))
        uid = cur.fetchone()["id"]
        cur.execute("INSERT INTO project_members VALUES (%s,%s,%s)", (task["paper_id"], uid, "viewer"))
        return task["id"], auth_service.issue(cur, uid)["access_token"]


def measure(web, task_id, workers, pooled, requests=100):
    opened = 0
    lock = Lock()
    connect = psycopg2.connect

    def counted(*args, **kwargs):
        nonlocal opened
        conn = connect(*args, **kwargs)
        with lock:
            opened += 1
        return conn

    def read(_):
        start = perf_counter()
        response = web.get(f"/tasks/{task_id}")
        elapsed = 1000 * (perf_counter() - start)
        ok = response.status_code == 200 and response.json().get("id") == task_id
        return elapsed, ok

    mode = db_pool.connection if pooled else lambda: closing(db.connect_db())
    with patch.object(db_pool, "connection", mode), ThreadPoolExecutor(max_workers=workers) as executor:
        if not read(0)[1]:
            raise RuntimeError("预热读取失败")
        with patch.object(psycopg2, "connect", counted):
            start = perf_counter()
            rows = list(executor.map(read, range(requests)))
            duration = perf_counter() - start
    latencies = sorted(ms for ms, ok in rows if ok)
    if not latencies:
        raise RuntimeError("无成功请求")
    return dict(mode="pool" if pooled else "direct", concurrency=workers, requests=requests,
                errors=requests-len(latencies), new_connections=opened,
                p50_ms=round(median(latencies), 2), p95_ms=round(latencies[ceil(.95*len(latencies))-1], 2),
                success_qps=round(len(latencies)/duration, 2))


def run():
    if config.DB_CONFIG["dbname"] != "paperops_test" or config.DB_CONFIG["host"] not in ("localhost", "127.0.0.1", "::1"):
        raise RuntimeError("仅允许本机 paperops_test")
    logging.disable(logging.INFO)
    print(json.dumps(dict(size=config.DB_POOL_SIZE, wait=config.DB_POOL_WAIT)), flush=True)
    with sandbox() as web:
        task_id, token = viewer()
        web.headers["Authorization"] = "Bearer " + token
        for i, workers in enumerate((1, 10, 30, 50, 100)):
            for pooled in ((False, True) if i % 2 == 0 else (True, False)):
                print(json.dumps(measure(web, task_id, workers, pooled)), flush=True)


if __name__ == "__main__":
    run()
