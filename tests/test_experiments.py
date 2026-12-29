import pytest


def test_create_experiment_returns_jsonb_metrics(client):
    paper_id = client.get("/papers").json()["items"][0]["id"]
    metrics = {"rmse": 1.25, "details": {"directions": ["east", "west"], "passed": True}}
    response = client.post("/experiments", json={
        "paper_id": paper_id,
        "run_code": "TEST-JSONB",
        "setup_summary": "验证 JSONB",
        "metrics": metrics,
    })
    assert response.status_code == 201
    assert response.json()["metrics"] == metrics
    stored = client.get(f"/experiments/{response.json()['id']}")
    assert stored.status_code == 200
    assert stored.json()["metrics"] == metrics


def test_filter_experiments(client):
    paper_by_code = {paper["code"]: paper["id"] for paper in client.get("/papers").json()["items"]}
    paper_id = paper_by_code["VISION-DEMO"]
    response = client.get("/experiments", params={"paper_id": paper_id, "run_code": "R61"})
    assert response.status_code == 200
    assert response.json()["total"] == 1
    item, = response.json()["items"]
    assert item["paper_id"] == paper_id
    assert item["run_code"] == "R61"
    response = client.get("/experiments", params={
        "paper_id": paper_by_code["EDGE-DEMO"], "run_code": "R61",
    })
    assert response.status_code == 200
    assert response.json() == {"total": 0, "items": []}


@pytest.mark.parametrize("paper_id", [99999, 999999999999])
def test_experiment_rejects_missing_paper(client, paper_id):
    response = client.post("/experiments", json={
        "paper_id": paper_id,
        "run_code": "TEST-MISSING",
        "setup_summary": "无效关联",
    })
    assert response.status_code == 404


def test_delete_experiment(client):
    exp_id = client.get("/experiments").json()["items"][0]["id"]
    url = f"/experiments/{exp_id}"
    response = client.delete(url)
    assert response.status_code == 200
    assert response.json()["deleted_id"] == exp_id
    assert client.get(url).status_code == 404
    assert client.delete(url).status_code == 404


@pytest.mark.parametrize("value", [999999999999, -(2**31) - 1])
def test_out_of_range_experiment_ids_and_filters(client, value):
    url = f"/experiments/{value}"
    assert client.get(url).status_code == 404
    assert client.delete(url).status_code == 404
    response = client.get("/experiments", params={"paper_id": value})
    assert response.status_code == 200
    assert response.json() == {"total": 0, "items": []}


def test_create_experiment_with_tasks_rolls_back_on_partial_failure(client, monkeypatch):
    from app.services import PaperNotFoundError, task_service

    paper_id = client.get("/papers").json()["items"][0]["id"]
    before_experiments = client.get("/experiments").json()["total"]
    before_tasks = client.get("/tasks").json()["total"]
    original = task_service.create_task
    calls = []

    def fail_second(task, *, connection=None):
        calls.append(task.title)
        if len(calls) == 2:
            raise PaperNotFoundError
        return original(task, connection=connection)

    monkeypatch.setattr(task_service, "create_task", fail_second)
    response = client.post("/experiments/with-tasks", json={
        "experiment": {"paper_id": paper_id, "run_code": "HTTP-ROLLBACK", "setup_summary": "回滚验证"},
        "tasks": [{"title": "第一条成功"}, {"title": "第二条报错"}],
    })
    assert response.status_code == 404
    assert calls == ["第一条成功", "第二条报错"]
    assert client.get("/experiments").json()["total"] == before_experiments
    assert client.get("/tasks").json()["total"] == before_tasks


def test_create_experiment_with_tasks_validation_and_missing_paper(client):
    paper_id = client.get("/papers").json()["items"][0]["id"]
    assert client.post("/experiments/with-tasks", json={
        "experiment": {"paper_id": 99999, "run_code": "R-NO-PAPER", "setup_summary": "缺少论文"},
        "tasks": [{"title": "任务1"}],
    }).status_code == 404
    assert client.post("/experiments/with-tasks", json={
        "experiment": {"paper_id": paper_id, "run_code": "R-MISMATCH", "setup_summary": "论文冲突"},
        "tasks": [{"title": "任务1", "paper_id": paper_id + 1}],
    }).status_code == 422
