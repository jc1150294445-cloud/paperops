import json
from unittest.mock import Mock

import httpx
from openai import InternalServerError

from app.agent import orchestrator
from app.agent.llm_client import Completion, LLMClient, ToolCall
from app.core import config
from evals.cases import CASES
from evals.run_eval import evaluate


def stream(client, monkeypatch, model):
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: model)
    response = client.post("/agent/chat/stream", json={"message": "核对实验"},
                           headers={"X-Request-ID": "sse-test", "Origin": config.CORS_ORIGINS[0]})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    assert response.headers["x-request-id"] == "sse-test"
    assert "X-Request-ID" in response.headers["access-control-expose-headers"]
    assert response.text.endswith("\n\n")
    frames = [part.split("\ndata: ") for part in response.text.strip().split("\n\n")]
    return [event for event, _ in frames], [json.loads(data) for _, data in frames]


def test_sse_order_content_and_audit(client, monkeypatch):
    model = Mock()
    answer = "南向结果未达显著。\n请核对置信区间。"
    model.complete.side_effect = [
        Completion(tool_calls=(ToolCall("exp", "list_experiments", '{"run_code":"R61"}'),)),
        Completion(content=answer, usage={"total_tokens": 12}),
    ]
    events, data = stream(client, monkeypatch, model)
    assert events[:4] == ["event: step", "event: tool_start", "event: tool_result", "event: step"]
    assert events[4:-1] == ["event: answer_chunk"] * 3
    assert events[-1] == "event: done"
    assert data[0]["step"] == 1 and data[3]["step"] == 2
    assert data[1] == {"tool_name": "list_experiments", "label": "正在核对实验记录"}
    assert data[2]["ok"] and data[2]["duration_ms"] >= 0
    assert data[2]["result_summary"]["sources"][0]["run_code"] == "R61"
    done = data[-1]
    saved = client.get(f"/agent/runs/{done['run_id']}").json()
    assert saved["request_id"] == "sse-test"
    assert done["answer"] == saved["final_answer"] == answer == "".join(p["delta"] for p in data[4:-1])
    assert done["tool_trace"] == saved["tool_trace"]
    assert done["usage"]["total_tokens"] == saved["total_tokens"] == 12
    assert done["pending_actions"] == saved["pending_actions"] == []


def test_stream_503_redacted_and_saved(client, monkeypatch):
    sdk = Mock()
    sdk.chat.completions.create.side_effect = InternalServerError(
        "private-marker", response=httpx.Response(503, request=httpx.Request("POST", "https://example.invalid")),
        body=None,
    )
    events, data = stream(client, monkeypatch, LLMClient(sdk, sleep=Mock()))
    assert events == ["event: step", "event: error"]
    error = data[-1]
    saved = client.get(f"/agent/runs/{error['run_id']}").json()
    assert saved["status"] == "failed"
    assert saved["error_message"] == error["detail"]
    assert error["request_id"] == saved["request_id"] == "sse-test"
    assert "private-marker" not in str((data, saved))


def test_blank_stream(client):
    assert client.post("/agent/chat/stream", json={"message": " \n "}).status_code == 422
    assert client.get("/agent/runs").json()["total"] == 0


def test_progress_is_lazy(client):
    model = Mock()
    model.complete.return_value = Completion(content="测试")
    events = orchestrator.run_agent_stream("测试", llm_client=model)
    assert next(events) == ("step", {"step": 1})
    model.complete.assert_not_called()
    assert list(events)[-1][0] == "done"


def test_offline_smoke_isolated(client):
    before = client.get("/tasks").json()
    report = evaluate([c for c in CASES if c.key in {"approve", "outline", "malformed", "stream"}])
    assert report["total"] == 4
    assert all(row["passed"] for row in report["cases"])
    assert client.get("/tasks").json() == before
    assert client.get("/agent/runs").json()["total"] == 0
