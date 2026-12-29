"""核验不通过时提供本轮能核对的资料，不展示或保存可疑的模型草稿。"""
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.agent import orchestrator
from app.agent.llm_client import Completion, LLMUnavailableError, ToolCall
from app.core import config


@pytest.fixture
def model(monkeypatch):
    client = Mock()
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: client)
    return client


def body(text, **kw):
    return {"message": text, "paper_id": 1, "agent_mode": "auto", "conversation_id": str(uuid4()), **kw}


def stream(client, request):
    response = client.post("/agent/chat/stream", json=request)
    assert response.status_code == 200
    events = [item.split("\ndata: ", 1) for item in response.text.strip().split("\n\n")]
    frames = [(event, json.loads(data)) for event, data in events]
    event, run = frames[-1]
    assert run["answer"].strip() and "已隐藏" not in run["answer"]
    if event == "event: done":
        assert "".join(d["delta"] for e, d in frames if e == "event: answer_chunk") == run["answer"]
    else:
        assert event == "event: error" and run["status"] == "failed"
    saved = client.get(f"/agent/runs/{run['run_id']}").json()
    assert saved["final_answer"] == run["answer"] and not saved["pending_actions"]
    assert saved["context_meta"]["fallback"] == run["context_meta"]["fallback"]
    return run, response.text, saved


@pytest.mark.parametrize(("draft", "reason"), [
    ("不可信判断《不存在》· 某节（片段 #77）", "reference"),
    ("不可信判断，R61 南向提升为98.2%《VISION-DEMO 审稿意见（示例）》· 审稿意见 1：R61 南向显著性（片段 #1）。", "numbers"),
    ("不可信判断，差异达到统计显著《VISION-DEMO 审稿意见（示例）》· 审稿意见 1：R61 南向显著性（片段 #1）。", "conflict"),
])
def test_keep_experiment_and_review_not_draft_or_approval(client, model, draft, reason):
    request = body("结合审稿意见分析 R61 南向结果，核对现有任务，并创建一条复核任务", agent_mode="multi")
    before = client.get("/tasks").json()

    def respond(messages, definitions):
        role = messages[0]["content"]
        if "制定计划专家" in role:
            return Completion(tool_calls=(ToolCall("w", "create_task", '{"title":"复核南向"}'),))
        return Completion(content=draft if "交叉核验专家" in role else "需要复核")

    model.complete.side_effect = respond
    run, text, saved = stream(client, request)
    assert "不可信判断" not in text + str(saved) and "98.2%" not in run["answer"]
    assert run["context_meta"]["fallback"]["reason"] == reason
    assert run["context_meta"]["citations"]["status"] == "blocked"
    assert "2.31% (ns)" in run["answer"] and "未达到统计显著" in run["answer"]
    assert "《VISION-DEMO 审稿意见（示例）》" in run["answer"] and "片段 #1" in run["answer"]
    assert "已有任务" in run["answer"] and "没有提交审批" in run["answer"]
    assert "来源备注为 R61" in run["answer"] and "缺测场景" not in run["answer"]
    assert not run["pending_actions"] and client.get("/tasks").json() == before
    assert model.complete.call_count == 5  # 本地重组不增加一次模型请求。


def test_uncited_answer_becomes_attributed_excerpt(client, model):
    model.complete.return_value = Completion(content="无出处的说法")
    run, text, _ = stream(client, body("审稿意见南向显著性"))
    assert "无出处的说法" not in text
    assert "请解释 R61" in run["answer"] and "片段 #1" in run["answer"]
    assert run["context_meta"]["fallback"]["sources"] == [[1, 1]]
    assert model.complete.call_count == 1


def test_no_weak_snippets_when_retrieval_blocked(client, model):
    run, _, _ = stream(client, body("审稿意见中“火星轨道”的显著性"))
    assert "火星轨道" in run["answer"] and "请解释 R61" not in run["answer"]
    assert not run["context_meta"]["fallback"]["sources"]
    model.complete.assert_not_called()


def test_missing_source_has_helpful_reply_without_a_fake_reference(client, model):
    model.complete.return_value = Completion(content="不可信判断《秘密文档》片段 #91")
    run, text, _ = stream(client, body("帮我检查论点", agent_mode="single"))
    assert "请贴出" in run["answer"] and "秘密文档" not in text
    assert not run["pending_actions"]


@pytest.mark.parametrize("content", ["", " \n ", "\0"])
def test_empty_completion_keeps_verified_data(client, model, content):
    model.complete.return_value = Completion(content=content)
    run, _, _ = stream(client, body("分析 R61 的南向结果", agent_mode="single"))
    assert "2.31% (ns)" in run["answer"] and "没有生成完整" in run["answer"]


def test_budget_exhaustion_keeps_data(client, model, monkeypatch):
    monkeypatch.setattr(config, "AGENT_MAX_STEPS", 1)
    model.complete.return_value = Completion(tool_calls=(ToolCall("r", "list_experiments", '{"run_code":"R61"}'),))
    run, _, _ = stream(client, body("分析 R61 的南向结果", agent_mode="single"))
    assert "2.31% (ns)" in run["answer"] and run["status"] == "max_steps_exceeded"
    assert run["context_meta"]["fallback"]["reason"] == "limit"


def test_upstream_outage_preserves_error_contract_and_partial_answer(client, model):
    model.complete.side_effect = LLMUnavailableError("模型暂不可用")
    request = body("分析 R61 的南向结果", agent_mode="single")
    run, _, saved = stream(client, request)
    assert saved["status"] == "failed" and "2.31% (ns)" in run["answer"]
    response = client.post("/agent/chat", json=request)
    assert response.status_code == 503 and response.json()["detail"] == "模型暂不可用"
    assert response.json()["answer"] == run["answer"]
    assert not run["pending_actions"]


def test_review_fallback_keeps_one_original_per_selected_paper(client, model):
    ids = [client.post("/documents", json={"paper_id": 1, "doc_type": "reference", "title": title,
                                           "content": "## 结果\n" + title + "原文。"}).json()["id"]
           for title in ("研究甲", "研究乙", "不应出现")]
    model.complete.return_value = Completion(content="伪造结果 [S999]")
    request = body("比较这两篇", agent_mode="review", document_ids=ids[:2])
    run, text, saved = stream(client, request)
    assert "伪造结果" not in text + str(saved) and "不应出现" not in text
    assert all(title + "原文" in run["answer"] for title in ("研究甲", "研究乙"))
    assert [doc for doc, _ in run["context_meta"]["fallback"]["sources"]] == ids[:2]
    assert model.complete.call_count == 4
    model.complete.side_effect = LLMUnavailableError("private-exception")
    failed, error_text, _ = stream(client, request)
    assert failed["status"] == "failed" and "研究甲原文" in failed["answer"]
    assert "private-exception" not in error_text


def test_unavailable_checker_does_not_release_an_unverified_proposal(client, model, monkeypatch):
    monkeypatch.setattr(orchestrator.citations, "chat", Mock(side_effect=RuntimeError("private-error")))
    model.complete.return_value = Completion(content="错误草稿", tool_calls=(
        ToolCall("w", "create_task", '{"title":"复核南向"}'),))
    run, text, saved = stream(client, body("分析 R61 南向结果并创建复核任务", agent_mode="single"))
    assert "错误草稿" not in text + str(saved) and "private-error" not in text
    assert run["context_meta"]["fallback"]["reason"] == "verification"
    assert "没有提交审批" in run["answer"] and not run["pending_actions"]


def test_good_answer_unmodified(client, model):
    model.complete.return_value = Completion(content="你提供的原文可以更简洁。")
    result = client.post("/agent/chat", json=body("请润色：这句话表达得不够简洁。")).json()
    assert result["answer"] == "你提供的原文可以更简洁。"
    assert "fallback" not in result["context_meta"]
