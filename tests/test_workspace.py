from datetime import date, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.agent import orchestrator
from app.agent.llm_client import Completion
from app.services import experiment_service, workspace_service

CSV = '\ufeff实验编号,实验设置,结论,RMSE,准确率\nCSV1,"一,二",很好,0,90%\nCSV2,"跨\n行",,-2.5,'


@pytest.fixture
def ids(client):
    return [item["id"] for item in client.get("/papers").json()["items"]]


def test_csv_preview_atomic_confirm_repeat_and_scope(client, ids):
    payload = {"paper_id": ids[0], "text": CSV}
    preview = client.post("/experiments/csv", json=payload).json()
    assert preview["imported"] == 0 and preview["total"] == 2
    assert preview["preview"][0]["metrics"] == {"RMSE": 0, "准确率": "90%"}
    assert preview["preview"][1]["metrics"] == {"RMSE": -2.5}
    assert client.get("/experiments?run_code=CSV1").json()["total"] == 0
    payload["confirm"] = True
    assert client.post("/experiments/csv", json=payload).json()["imported"] == 2
    assert client.post("/experiments/csv", json=payload).status_code == 409
    assert client.post("/experiments/csv", json={**payload, "paper_id": ids[1]}).status_code == 200
    assert client.get("/experiments?run_code=CSV1").json()["total"] == 2
    assert client.post("/experiments/csv", json={**payload, "paper_id": 2**31}).status_code == 404


@pytest.mark.parametrize("text", [
    "run_code,setup_summary\nX,1\nX,2", "run_code,setup_summary\nA",
    "run_code,setup_summary,paper_id\nX,A,1", "run_code,实验编号,实验设置\nX,X,a",
    "run_code,setup_summary\n", "run_code,setup_summary\nx,\"abc",
    "run_code,setup_summary,m\nx,abc,1e999",
])
def test_csv_reject_invalid(client, ids, text):
    assert client.post("/experiments/csv", json={"paper_id": ids[0], "text": text}).status_code == 422


def test_csv_rolls_back_partial_failure(client, ids, monkeypatch):
    original = experiment_service.create_experiment

    def fail_second(item, *, connection):
        if item.run_code == "CSV2":
            raise RuntimeError("failure")
        return original(item, connection=connection)

    monkeypatch.setattr(experiment_service, "create_experiment", fail_second)
    from app.schemas.workspace import CSVImport
    from app.services import csv_service

    with pytest.raises(RuntimeError):
        csv_service.import_rows(CSVImport(paper_id=ids[0], text=CSV, confirm=True))
    assert client.get("/experiments?run_code=CSV1").json()["items"] == []


def test_memory_opt_in_cross_chat_scope_and_forget(client, ids, monkeypatch):
    model = Mock()
    model.complete.return_value = Completion(content="已回答")
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: model)
    path = f"/papers/{ids[0]}/memories"
    note = {"content": "优先复核分布偏移", "category": "decision"}
    item = client.post(path, json=note).json()
    assert not item["enabled"]

    def ask(paper):
        result = client.post("/agent/chat", json={"message": "这个项目要怎么推进？", "paper_id": paper,
                                                  "conversation_id": str(uuid4())}).json()
        messages = model.complete.call_args.args[0]
        assert note["content"] not in messages[0]["content"]
        assert note["content"] not in str(result["context_meta"])
        return note["content"] in str(messages)

    assert not ask(ids[0])
    endpoint = f"{path}/{item['id']}"
    assert client.put(endpoint, json={**note, "enabled": True}).status_code == 200
    assert ask(ids[0]) and ask(ids[0]) and not ask(ids[1])
    assert client.delete(f"/papers/{ids[1]}/memories/{item['id']}").status_code == 404
    assert client.delete(endpoint).status_code == 200
    assert not ask(ids[0])
    assert client.post("/papers/99999999999/memories", json=note).status_code == 404
    assert client.delete(path + "/999999999999").status_code == 404


def test_memory_relevance_and_limit(client, ids):
    for i in range(8):
        client.post(f"/papers/{ids[0]}/memories", json={"content": f"model{i}", "enabled": True})
    matches = workspace_service.recall(ids[0], "check model0")
    assert len(matches) == 5 and matches[0]["content"] == "model0"


def test_weekly_report_scope_boundaries_and_reopening(client, ids):
    now = date.today()
    monday = now - timedelta(days=now.weekday())
    path = f"/papers/{ids[0]}/weekly"
    assert client.post("/experiments/csv", json={"paper_id": ids[0], "text": CSV, "confirm": True}).status_code == 200
    item = client.post("/tasks", json={"title": "复核数据", "paper_id": ids[0],
                                      "due_date": str(monday + timedelta(days=7))}).json()
    client.post("/tasks", json={"title": "其他项目", "paper_id": ids[1]})
    data = client.get(path).json()
    assert data["start"] == str(monday) and data["end"] == str(monday + timedelta(days=6))
    assert "复核数据" in data["markdown"].split("## 下周计划")[1].split("##")[0]
    assert "其他项目" not in data["markdown"] and "CSV1" in data["markdown"]
    assert "CSV1" not in client.get(path, params={"day": str(monday - timedelta(days=1))}).json()["markdown"]
    task = f"/tasks/{item['id']}"
    for status, count in [("done", 1), ("done", 1), ("todo", 0)]:
        assert client.patch(task, json={"status": status}).status_code == 200
        assert client.get(path).json()["counts"]["completed"] == count
    assert client.get("/papers/99999999999/weekly").status_code == 404
    assert client.get(path + "?day=invalid").status_code == 422
