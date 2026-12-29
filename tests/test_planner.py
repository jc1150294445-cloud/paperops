from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from app.agent import orchestrator
from app.agent.llm_client import Completion, ToolCall


def test_reschedule_and_clear(client):
    assert client.post("/tasks", json={"title": "检查", "due_date": "2027-02-29"}).status_code == 422
    task = client.post("/tasks", json={"title": "初稿", "due_date": "2028-02-29"}).json()
    url = f"/tasks/{task['id']}"
    assert task["version"] == 1 and task["due_date"] == "2028-02-29"
    assert client.patch(url, json={"title": "二稿"}).json()["due_date"] == "2028-02-29"
    assert client.patch(url, json={"due_date": None}).json()["due_date"] is None
    assert client.patch(url, params={"expected_version": 2**31}, json={"status": "done"}).status_code == 422


def test_concurrent_edit_only_one_wins(client):
    task = client.post("/tasks", json={"title": "并发排期"}).json()
    url = f"/tasks/{task['id']}"

    def change(day):
        return client.patch(url, params={"expected_version": task["version"]}, json={"due_date": day})

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(change, ["2027-01-01", "2027-01-02"]))
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r.json() for r in responses if r.status_code == 200)
    assert winner["version"] == 2
    assert client.get(url).json() == winner


def test_agent_date_requires_approval(client, monkeypatch):
    model = Mock()
    model.complete.return_value = Completion(tool_calls=(ToolCall(
        "due", "create_task", '{"title":"复核指标","due_date":"2027-04-20"}',
    ),))
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: model)
    before = client.get("/tasks").json()
    run = client.post("/agent/chat", json={"message": "创建复核任务"}).json()
    action, = run["pending_actions"]
    assert action["arguments"]["due_date"] == "2027-04-20"
    assert client.get("/tasks").json() == before
    result = client.post(f"/agent/actions/{action['id']}/confirm", json={"approved": True}).json()
    assert result["result"]["due_date"] == "2027-04-20"
    assert client.get("/tasks").json()["items"][-1] == result["result"]
