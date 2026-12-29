import json
from threading import Barrier
from unittest.mock import Mock

import pytest

from app.agent import orchestrator, tools
from app.agent.llm_client import Completion, LLMUnavailableError, ToolCall
from app.core import config


@pytest.fixture
def chat(client, monkeypatch):
    factory = Mock()
    monkeypatch.setattr(orchestrator, "LLMClient", factory)
    paper = client.get("/papers").json()["items"][0]
    return factory, {"message": "结合审稿意见分析 R61 南向指标", "paper_id": paper["id"], "agent_mode": "multi"}


def test_parallel_roles_and_usage(client, chat):
    factory, body = chat
    barrier = Barrier(2, timeout=4)

    def respond(messages, definitions):
        assert not definitions
        role = messages[0]["content"]
        data = messages[1]["content"]
        if "文献分析专家" in role:
            assert "显著性" in data and "2.31%" not in data
            barrier.wait()
        elif "实验分析专家" in role:
            assert "2.31%" in data and "补充实验与验证建议" not in data
            barrier.wait()
        else:
            assert "交叉核验专家" in role and "专家意见" in data and "2.31%" in data
        return Completion(content="R61 南向未达显著", usage={"total_tokens": 9, "prompt_tokens": 7, "completion_tokens": 2})

    factory.return_value.complete.side_effect = respond
    response = client.post("/agent/chat/stream", json=body)
    assert response.text.count("event: agent_start\n") == response.text.count("event: agent_result\n") == 3
    done = json.loads(response.text.split("event: done\ndata: ")[1])
    assert done["status"] == "completed"
    factory.assert_called_once_with()
    assert done["usage"]["steps_used"] == 3
    assert done["usage"]["total_tokens"] == 27
    saved = client.get(f"/agent/runs/{done['run_id']}").json()
    team = saved["context_meta"]["team"]
    assert team["actual"] == "multi" and team["roles"] == ["experiment", "literature", "reviewer"]
    assert sum(a["total_tokens"] for a in team["agents"]) == saved["total_tokens"]
    assert all(a["ok"] and a["duration_ms"] >= 0 for a in team["agents"])


def test_planner_permissions_and_approval(client, chat):
    factory, body = chat
    body["message"] += "并创建一条复核任务"

    def respond(messages, definitions):
        if "制定计划专家" in messages[0]["content"]:
            assert {d["function"]["name"] for d in definitions} == set(tools.WRITE_TOOLS)
            return Completion(tool_calls=(ToolCall("1", "create_task", '{"title":"核对置信区间"}'),))
        assert not definitions
        return Completion(content="需要复核。")

    factory.return_value.complete.side_effect = respond
    before = client.get("/tasks").json()
    run = client.post("/agent/chat", json=body).json()
    assert run["status"] == "awaiting_confirmation"
    assert run["usage"]["steps_used"] == 5
    action, = run["pending_actions"]
    assert action["arguments"]["paper_id"] == body["paper_id"]
    assert client.get("/tasks").json() == before
    url = f"/agent/actions/{action['id']}/confirm"
    assert client.post(url, json={"approved": True}).json()["status"] == "executed"
    assert client.post(url, json={"approved": True}).status_code == 409
    assert client.get("/tasks").json()["total"] == before["total"] + 1


def test_partial_failure_disables_planning(client, chat):
    factory, body = chat
    body["message"] += "并创建任务"

    def respond(messages, definitions):
        if "文献分析专家" in messages[0]["content"]:
            raise LLMUnavailableError("private-marker")
        return Completion(content="现有证据有限")

    factory.return_value.complete.side_effect = respond
    response = client.post("/agent/chat", json=body)
    assert "private-marker" not in response.text
    run = response.json()
    assert not run["pending_actions"] and "未生成审批" in run["answer"]
    assert run["usage"]["steps_used"] == 4


def test_reviewer_cannot_execute_tools(client, chat):
    factory, body = chat

    def respond(messages, definitions):
        if "交叉核验专家" in messages[0]["content"]:
            return Completion(tool_calls=(ToolCall("1", "delete_task", '{"task_id":1}'),))
        return Completion(content="核对完毕")

    factory.return_value.complete.side_effect = respond
    before = client.get("/tasks").json()
    assert client.post("/agent/chat", json=body).status_code == 503
    assert client.get("/tasks").json() == before
    assert client.get("/agent/runs").json()["items"][0]["status"] == "failed"


def test_budget_and_simple_question_fallback(client, chat, monkeypatch):
    factory, body = chat
    factory.return_value.complete.return_value = Completion(content="收到")
    monkeypatch.setattr(config, "AGENT_MAX_STEPS", 2)
    for question in (body["message"], "你好"):
        run = client.post("/agent/chat", json={**body, "message": question}).json()
        assert run["context_meta"]["team"]["actual"] == "single"
        assert run["usage"]["steps_used"] == 1
    assert client.post("/agent/chat", json={**body, "agent_mode": "bad"}).status_code == 422


def test_failed_retrieval_skips_planner(client, chat, monkeypatch):
    import psycopg2
    from app.services import document_service

    factory, body = chat
    body["message"] += "并创建任务"
    monkeypatch.setattr(document_service, "search_documents", Mock(side_effect=psycopg2.Error("private")))
    factory.return_value.complete.return_value = Completion(content="仅核对实验")
    result = client.post("/agent/chat", json=body).json()
    assert "未生成审批" in result["answer"] and not result["pending_actions"]
    assert "private" not in str(result)
    assert {s["role"] for s in result["context_meta"]["team"]["agents"]} == {"experiment", "tasks", "reviewer"}
