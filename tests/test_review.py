import json

import pytest

from app.agent import orchestrator
from app.agent.llm_client import Completion


@pytest.fixture
def review(client, monkeypatch):
    def add(title, content):
        return client.post("/documents", json={"title": title, "doc_type": "reference",
                           "content": content, "paper_id": 1}).json()["id"]

    ids = [add("Graph A", "## Approach\nGraph neural networks for rainfall."),
           add("Graph B", "## Approach\nSelf-supervised pretraining for precipitation.")]
    body = {"paper_id": 1, "agent_mode": "review", "document_ids": ids, "message": "比较降水研究方法"}
    calls = []
    options = {"answer": "降水预测 [S1][S2]"}

    class Mock:
        def complete(self, messages, tools):
            assert not tools
            role = messages[0]["content"]
            calls.append(role)
            if "方法对比" in role and options.get("fail"):
                raise RuntimeError("private info")
            return Completion(content=options["answer"], usage={"total_tokens": 9})

        def close(self):
            pass

    monkeypatch.setattr(orchestrator, "LLMClient", Mock)
    return body, calls, options


def test_bilingual_retrieval(client, review):
    ids = review[0]["document_ids"]
    for term, expected in [("图神经网络", ids[0]), ("降雨 自监督", ids[1]), ("降水 预训练", ids[1])]:
        response = client.post("/documents/search", json={"query": term, "paper_id": 1}).json()
        assert response["items"][0]["document_id"] == expected


def test_stream_review(client, review):
    body, calls, _ = review
    text = client.post("/agent/chat/stream", json=body).text
    assert text.count("event: agent_result") == 3 and len(calls) == 3
    result = json.loads(text.split("event: done\ndata: ")[1])
    assert "《Graph A》" in result["answer"] and "《Graph B》" in result["answer"]
    assert result["usage"]["total_tokens"] == 27 and result["usage"]["steps_used"] == 3
    assert not result["pending_actions"]
    assert "rainfall" not in json.dumps(result["tool_trace"])


@pytest.mark.parametrize("ids", [[1], [1, 1], [1, 2, 3, 4, 5, 6]])
def test_selection_validation(client, review, ids):
    body, calls, _ = review
    assert client.post("/agent/chat", json=dict(body, document_ids=ids)).status_code == 422
    assert not calls


def test_review_scope(client, review):
    body, calls, _ = review
    for changes in [{"paper_id": 2}, {"document_ids": [1, 2]}, {"document_ids": [3, 2**33]}]:
        response = client.post("/agent/chat", json={**body, **changes})
        assert "重新选择" in response.json()["answer"]
    assert not calls


def test_invalid_citation(client, review):
    body, _, options = review
    options["answer"] = "虚构内容 [S900]"
    answer = client.post("/agent/chat", json=body).json()["answer"]
    assert "引用编号校验" in answer and "虚构内容" not in answer


def test_partial_report(client, review):
    body, _, options = review
    options.update(fail=True, answer="仅有 [S1]")
    result = client.post("/agent/chat", json=body).json()
    assert "1/2" in result["answer"] and "专家未完成" in result["answer"]
    assert "private info" not in str(result)


def test_feedback_repairs_unknown_reference(client, review, monkeypatch):
    body, calls, options = review
    options["answer"] = "无法验证 [S999]"
    original = orchestrator.LLMClient.complete

    def respond(self, messages, tools):
        if "修订引用" in messages[0]["content"]:
            data = json.loads(messages[1]["content"])["资料"]
            assert data["未知引用"] == ["S999"] and len(data["证据"]) == 2
            return Completion(content="两种方法 [S1][S2]", usage={"total_tokens": 7})
        return original(self, messages, tools)

    monkeypatch.setattr(orchestrator.LLMClient, "complete", respond)
    result = client.post("/agent/chat", json=body).json()
    assert "S999" not in result["answer"] and "《Graph B》" in result["answer"]
    assert result["usage"]["steps_used"] == 4 and result["usage"]["total_tokens"] == 34
    assert result["context_meta"]["team"]["agents"][-1]["accepted"]


def test_no_repair_over_budget(client, review, monkeypatch):
    body, calls, options = review
    monkeypatch.setattr(orchestrator.config, "AGENT_MAX_STEPS", 3)
    options["answer"] = "仅有 [S1]"
    result = client.post("/agent/chat", json=body).json()
    assert len(calls) == 3 and "1/2" in result["answer"]


def test_review_rejects_fabricated_value(client, review):
    body, calls, options = review
    options["answer"] = "提升 98.2% [S1][S2]。"
    run = client.post("/agent/chat", json=body).json()
    assert len(calls) == 4 and "98.2" not in run["answer"]
    assert run["context_meta"]["citations"]["unsupported_numbers"] == 1
    assert run["context_meta"]["citations"]["status"] == "blocked"


def test_nli_review_repair(client, review, monkeypatch):
    from app.core import config, semantic
    monkeypatch.setattr(config, "NLI_ENABLED", True)
    monkeypatch.setattr(semantic, "installed", lambda name: name == "nli")
    outputs = iter([[[.01, .01, .98], [.9, .05, .05]], [[.9, .08, .02], [.91, .05, .04]]])
    monkeypatch.setattr(semantic, "infer_nli", lambda pairs: next(outputs))
    body, calls, options = review
    options["answer"] = "降水预测 [S1]。预训练 [S2]。"
    run = client.post("/agent/chat", json=body).json()
    assert run["context_meta"]["team"]["agents"][-1]["accepted"]
    assert run["context_meta"]["citations"]["nli"]["supported"] == 2
    assert len(calls) == 4
