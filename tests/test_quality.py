import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.agent import citations, orchestrator
from app.agent.llm_client import Completion, ToolCall
from app.services import document_service, quality
from evals import holdout, retrieval


def test_optional_strict_scope(client):
    payload = {"query": "R61 南向显著性", "paper_id": 1}
    basic = client.post("/documents/search", json=payload).json()
    assert set(basic) == {"total", "items"} and basic["items"]
    payload["verify_evidence"] = True
    found = client.post("/documents/search", json=payload).json()
    assert found["verification"]["status"] == "ready"
    assert all(row["paper_id"] == 1 for row in found["items"])
    for changes in ({"query": "R999 南向显著性"}, {"query": "“小行星”南向显著性"},
                    {"paper_id": 2}, {"paper_id": 2**31}):
        result = client.post("/documents/search", json={**payload, **changes}).json()
        assert result["items"] == [] and result["verification"]["status"] == "blocked"
    assert client.post("/documents/search", json=dict(payload, top_k=11)).status_code == 422


def test_rewrite_and_limit(monkeypatch):
    row = {"snippet": "A sample size of 120.", "section_title": "Methods"}
    calls = []

    def retrieve(query, *args):
        calls.append((query, args))
        return [row, row] if "sample size" in query else []

    monkeypatch.setattr(document_service, "search_documents", retrieve)
    result, trace = document_service.verified_search("请问样本量是多少", 7, 1, "draft", "keyword")
    assert result == [row] and trace["status"] == "recovered"
    assert len(calls) == 2 and all(args == (7, 10, "draft", "keyword") for _, args in calls)
    assert "sample size" not in str(trace)
    assert quality.verify("R91 样本量", 1, lambda q: [row])[0] == []


def test_agent_no_weak_evidence(client, monkeypatch):
    model = Mock()
    monkeypatch.setattr(orchestrator, "LLMClient", model)
    request = {"agent_mode": "auto", "message": "审稿意见中火星轨道的显著性", "paper_id": 1}
    run = client.post("/agent/chat", json=request).json()
    assert run["context_meta"]["verification"]["status"] == "blocked"
    assert not run["pending_actions"] and "证据仍不足" in run["answer"]
    model.assert_not_called()


def test_unverified_approval_never_streamed_or_stored(client, monkeypatch):
    model = Mock()
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: model)
    model.complete.side_effect = [
        Completion(tool_calls=(ToolCall("d", "search_paper_docs", '{"query":"南向"}'),)),
        Completion(content="伪造论断《并不存在》· 实验（片段 #1）",
                   tool_calls=(ToolCall("a", "create_task", '{"title":"不应创建"}'),)),
    ]
    stream = client.post("/agent/chat/stream", json={"message": "检查原文并创建一条任务"}).text
    assert "伪造论断" not in stream
    run = json.loads(stream.split("event: done\ndata: ")[1])
    assert not run["pending_actions"] and run["status"] == "completed"
    saved = client.get("/agent/runs/" + str(run["run_id"])).json()
    assert saved["context_meta"]["citations"]["invalid"] == 1
    assert saved["final_answer"] == run["answer"] and not saved["pending_actions"]


def test_auto_missing_citation(client, monkeypatch):
    model = Mock()
    model.complete.return_value = Completion(content="无出处回答")
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: model)
    run = client.post("/agent/chat", json={"agent_mode": "auto", "message": "审稿意见南向显著性", "paper_id": 1}).json()
    assert "无出处回答" not in run["answer"]
    assert run["context_meta"]["citations"]["status"] == "uncited"


@pytest.mark.parametrize("claim,expected", [
    ("误差 3.50%《报告》· 测试（片段 #2）", "matched"),
    ("误差 3.5%《报告》· 测试（片段 #1）", "blocked"),
    ("误差 3.5%《报告》· 方法（片段 #2）", "blocked"),
    ("误差 35%《报告》· 测试（片段 #2）", "blocked"),
    ("误差 3.5秒《报告》· 测试（片段 #2）", "blocked"),
    ("误差 3.5%。《报告》· 测试（片段 #2）", "blocked"),
    ("R90 南向提升 8%《报告》片段 #2", "matched"),
    ("R90 南向提升 12%《报告》片段 #2", "blocked"),
])
def test_citations(claim, expected):
    source = dict(document_id=3, chunk_index=2, section_title="测试", document_title="报告", content="误差为3.5%。")
    exp = {"run_code": "R90", "metrics": {"south": "8%", "north": "12%"}}
    messages = [{"role": "tool", "content": json.dumps({"data": [source, exp]})}]
    audit = citations.chat(claim, messages)
    assert audit["status"] == expected
    assert "content" not in str(audit)


def test_snapshot_holdout_disjoint_and_recomputable():
    snapshot = json.loads((Path(__file__).parents[1] / "frontend/holdout.json").read_text(encoding="utf8"))
    training = retrieval.run(1)
    cases = snapshot["cases"]
    assert snapshot["corpus"] == holdout.dataset()["corpus"]
    assert len(cases) == len({c["query"] for c in cases}) == 36
    assert not {c["query"] for c in cases} & {c["query"] for c in training["cases"]}
    assert not {r["snippet"] for r in snapshot["corpus"]} & {r["snippet"] for r in training["corpus"]}
    for case, expected in zip(cases, holdout.dataset()["cases"], strict=True):
        assert all(case[k] == v for k, v in expected.items())
        for method in ("rerank", "verified"):
            ids = case[method]["ids"]
            assert case[method]["rank"] == (ids.index(case["target"])+1 if case["target"] in ids else 0)
    for method in ("rerank", "verified"):
        expected = retrieval.metrics(cases, method)
        expected["false_reject"] = sum(not c[method]["ids"] for c in cases if c["target"]) / 24
        assert snapshot["metrics"][method] == expected


@pytest.mark.parametrize("text,issue", [
    ("差异没有达到显著 [S1]", 0),
    ("差异达到统计显著 [S1]", 1),
    ("精确率为 92% [S1]", 1),
    ("accuracy=92% [S1]", 0),
])
def test_explicit_conflicts(text, issue):
    source = {"S1": {"snippet": "准确率为92%，差异不具有统计显著性。"}}
    assert citations.review_issues(text, source) == (0, issue)


def test_citation_probe_replay():
    from evals.citation_eval import measure
    snapshot = json.loads((Path(__file__).parents[1] / "frontend/holdout.json").read_text(encoding="utf8"))
    report = measure()
    assert snapshot["citations"] == report
    assert report["true_positive"] == report["supported"]
    assert sum(not c["accepted"] and not c["supported"] for c in report["cases"]) >= 10
