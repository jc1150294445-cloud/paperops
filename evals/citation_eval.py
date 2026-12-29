"""Fixed, synthetic citation probes. No model, database or network calls."""
import json
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(PYTHON_DOTENV_DISABLED="1", DB_NAME="paperops_test", LLM_API_KEY="", LLM_BASE_URL="")

from app.agent.citations import chat


ROWS = [
    {"document_id": 1, "document_title": "对照试验", "section_title": "主结果", "chunk_index": 1,
     "snippet": "识别准确率为 91.2%，差异未达到统计显著。"},
    {"document_id": 1, "document_title": "对照试验", "section_title": "效率", "chunk_index": 2,
     "snippet": "推理延迟为 18 ms。"},
    {"document_id": 2, "document_title": "补充结果", "section_title": "验证", "chunk_index": 1,
     "snippet": "独立验证的准确率为 88.5%。"},
]
CASES = [
    ("准确率为 91.2%《对照试验》· 主结果（片段 #1）", True),
    ("推理延迟为 18ms《对照试验》· 效率（片段 #2）", True),
    ("验证准确率为 88.50%《补充结果》· 验证（片段 #1）", True),
    ("差异未达到统计显著《对照试验》片段 #1", True),
    ("准确率为 91.2%《对照试验》· 主结果（片段 #1）。验证为 88.5%《补充结果》片段 #1", True),
    ("准确率为 88.5%《对照试验》· 主结果（片段 #1）", False),
    ("推理延迟为 18秒《对照试验》· 效率（片段 #2）", False),
    ("准确率为 91.2%《补充结果》· 验证（片段 #1）", False),
    ("准确率为 91.2%《不存在》片段 #1", False),
    ("主结果见《对照试验》· 效率（片段 #1）", False),
    ("主结果见《对照试验》片段 #9", False),
    ("准确率为 90.2%。见《对照试验》片段 #1", False),
    ("准确率为 91.2%", False),
    # Keep a causal overclaim as a counterexample to surface the limits of these rules.
    ("采用新架构导致了性能提升《对照试验》· 主结果（片段 #1）", False),
    ("差异达到统计显著《对照试验》· 主结果（片段 #1）", False),
    ("召回率为 91.2%《对照试验》· 主结果（片段 #1）", False),
]


def measure():
    messages = [{"role": "tool", "content": json.dumps({"ok": True, "data": ROWS})}]
    results = []
    for text, expected in CASES:
        audit = chat(text, messages)
        results.append({"text": text, "supported": expected, "accepted": audit["status"] == "matched"})
    true = sum(c["supported"] and c["accepted"] for c in results)
    accepted = sum(c["accepted"] for c in results)
    supported = sum(c["supported"] for c in results)
    return {"total": len(results), "accepted": accepted, "supported": supported, "true_positive": true,
            "precision": true / accepted if accepted else None, "recall": true / supported,
            "evidence": ROWS, "cases": results}


if __name__ == "__main__":
    print(json.dumps(measure(), ensure_ascii=False, indent=2))
