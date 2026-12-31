"""在临时测试空间模拟 A 持续写入、A/B 和跨项目搜索交替读取。"""
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(DB_NAME="paperops_test", LLM_API_KEY="", LLM_BASE_URL="")

from app.core import cache, config
from app.schemas.document import DocumentCreate
from app.services import document_service as docs
from evals.run_eval import sandbox


def measure(rounds=20):
    if (config.DB_CONFIG["dbname"] != "paperops_test"
            or config.DB_CONFIG["host"] not in ("localhost", "127.0.0.1", "::1")):
        raise RuntimeError("只允许本机 paperops_test")
    local = cache.DocumentCache(ttl=300)
    with sandbox(), patch.object(cache, "documents", local):
        projects = {p["paper_id"] for p in docs.list_documents()}
        if projects != {1, 2}:
            raise RuntimeError("需要全新示例项目")
        scopes = {"a": 1, "b": 2, "both": None}
        hits = dict.fromkeys(scopes, 0)

        def search(pid):
            return docs.search_documents("缓存验证", pid, strategy="keyword")

        for pid in (1, 2):
            docs.create_document(DocumentCreate(paper_id=pid, title="对照", content="缓存验证"))
        for pid in scopes.values():
            if not search(pid):
                raise RuntimeError("预热失败")
        for i in range(rounds):
            record = docs.create_document(DocumentCreate(
                paper_id=1, title=f"导入 {i}", content="缓存验证"))
            for name, pid in scopes.items():
                before = local.snapshot()["local_hits"]
                result = search(pid)
                hits[name] += local.snapshot()["local_hits"] - before
                if pid == 2 and any(row["paper_id"] != 2 for row in result):
                    raise RuntimeError("跨项目异常")
            if not any(row["id"] == record["id"] for row in docs.list_documents(1)):
                raise RuntimeError("列表没有反映新文档")
        return {"rounds": rounds, "search_hits": hits,
                "search_misses": {name: rounds - count for name, count in hits.items()}}


if __name__ == "__main__":
    print(json.dumps(measure()))
