import json
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.agent import orchestrator
from app.agent.llm_client import Completion, ToolCall


@pytest.fixture
def session(client, monkeypatch):
    model = Mock()
    model.complete.return_value = Completion(content="已核对指标。")
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: model)
    papers = client.get("/papers").json()["items"]
    return model, {"conversation_id": str(uuid4()), "paper_id": papers[0]["id"]}, papers[1]["id"]


def ask(client, scope, message):
    response = client.post("/agent/chat", json={**scope, "message": message})
    assert response.status_code == 200
    return response.json()


def test_progressive_followup_and_rewrite(client, session):
    model, scope, _ = session
    run = ask(client, scope, "查 R61 指标")
    assert [t["tool_name"] for t in run["tool_trace"]] == ["list_experiments"]
    assert run["context_meta"]["mode"] == "sql"
    follow = ask(client, scope, "那西向呢？")
    assert follow["context_meta"]["mode"] == "reuse"
    assert not follow["tool_trace"]
    messages, definitions = model.complete.call_args.args
    assert not definitions and "4.73%" in messages[-1]["content"]
    assert messages[-2]["content"] == run["answer"]
    hybrid = ask(client, scope, "结合审稿意见分析南向问题")
    assert hybrid["context_meta"]["mode"] == "hybrid" and hybrid["context_meta"]["reused"]
    assert [t["tool_name"] for t in hybrid["tool_trace"]] == ["search_paper_docs"]
    assert hybrid["tool_trace"][0]["result_summary"]["sources"][0]["section_title"]
    rewrite = ask(client, scope, "把刚才的分析翻译成英文")
    assert rewrite["context_meta"]["mode"] == "rewrite" and not rewrite["tool_trace"]
    history = client.get("/agent/conversations/" + scope["conversation_id"], params={"paper_id": scope["paper_id"]})
    assert [r["id"] for r in history.json()["items"]] == [r["run_id"] for r in (run, follow, hybrid, rewrite)]


def test_invalidation_and_changed_entity(client, session):
    model, scope, _ = session
    result = ask(client, scope, "R61")
    exp = result["context_meta"]["facts"]
    assert client.delete(f"/experiments/{exp['id']}").status_code == 200
    now = ask(client, scope, "那西向呢")
    assert now["context_meta"]["invalidated"] and not now["context_meta"]["reused"]
    assert now["tool_trace"][0]["result_summary"]["count"] == 0
    assert "4.73%" not in str(model.complete.call_args.args[0])
    other = ask(client, scope, "那 R64 呢")
    assert other["tool_trace"][0]["arguments"]["run_code"] == "R64"
    assert other["tool_trace"][0]["result_summary"]["count"] == 0


def test_paper_scoping_and_extra_tool_protection(client, session):
    model, scope, other = session
    ask(client, scope, "R61")
    path = "/agent/conversations/" + scope["conversation_id"]
    assert client.get(path, params={"paper_id": other}).json()["items"] == []
    model.complete.side_effect = [
        Completion(tool_calls=(ToolCall("1", "list_experiments", json.dumps({"paper_id": other})),)),
        Completion(content="无法查询"),
    ]
    run = ask(client, scope, "查询全部实验")
    assert run["tool_trace"][0]["result_summary"]["ok"] is False
    assert client.post("/agent/chat/stream", json={**scope, "message": "查", "paper_id": 2**31}).status_code == 404


def test_no_retrieval_and_new_thread(client, session):
    model, scope, _ = session
    ask(client, scope, "查 R61")
    new = {**scope, "conversation_id": str(uuid4())}
    run = ask(client, new, "你好")
    assert run["context_meta"]["mode"] == "direct"
    assert run["context_meta"]["history_turns"] == 0
    assert not model.complete.call_args.args[1]
    assert not run["tool_trace"]


def test_stream_route_and_doc_invalidation(client, session):
    model, scope, _ = session
    response = client.post("/agent/chat/stream", json={**scope, "message": "查看审稿意见"})
    assert response.text.startswith("event: context\n") and "event: done" in response.text
    done = json.loads(response.text.split("event: done\ndata: ")[1])
    assert done["context_meta"]["mode"] == "rag"
    doc = done["tool_trace"][0]["result_summary"]["sources"][0]["document_id"]
    assert client.delete(f"/documents/{doc}").status_code == 200
    run = ask(client, scope, "再检索审稿意见")
    assert run["context_meta"]["history_turns"] == 0
    assert run["tool_trace"][0]["result_summary"]["count"] == 0
