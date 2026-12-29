import pytest


def test_create_task_and_filter(client):
    paper_id = client.get("/papers").json()["items"][0]["id"]
    payload = {
        "title": "检查任务过滤",
        "priority": 1,
        "paper_id": paper_id,
        "task_type": "review",
    }
    created = client.post("/tasks", json=payload)
    assert created.status_code == 201
    task = created.json()
    assert task["status"] == "todo"
    filters = {**{key: payload[key] for key in ("priority", "paper_id", "task_type")}, "status": "todo"}
    response = client.get("/tasks", params=filters)
    assert response.status_code == 200
    assert response.json() == {"total": 1, "items": [task]}
    for key, other in {"status": "done", "priority": 3, "paper_id": 99999, "task_type": "other"}.items():
        response = client.get("/tasks", params={**filters, key: other})
        assert response.status_code == 200
        assert response.json() == {"total": 0, "items": []}


def test_patch_task_status_and_reject_invalid_status(client):
    task = client.post("/tasks", json={"title": "修改任务"}).json()
    url = f"/tasks/{task['id']}"
    response = client.patch(url, json={"status": "done", "content": None})
    assert response.status_code == 200
    assert response.json() == {**task, "status": "done", "version": 2}
    assert client.patch(url, json={"status": "invalid"}).status_code == 422
    assert client.get(url).json() == response.json()


@pytest.mark.parametrize("paper_id", [99999, 999999999999])
def test_task_rejects_missing_paper(client, paper_id):
    response = client.post("/tasks", json={"title": "无效关联", "paper_id": paper_id})
    assert response.status_code == 404
    task_id = client.get("/tasks").json()["items"][0]["id"]
    response = client.patch(f"/tasks/{task_id}", json={"paper_id": paper_id})
    assert response.status_code == 404


def test_delete_task(client):
    created = client.post("/tasks", json={"title": "待删除"})
    assert created.status_code == 201
    task_id = created.json()["id"]
    url = f"/tasks/{task_id}"
    response = client.delete(url)
    assert response.status_code == 200
    assert response.json()["deleted_id"] == task_id
    assert client.get(url).status_code == 404
    assert client.delete(url).status_code == 404


@pytest.mark.parametrize("value", [999999999999, -(2**31) - 1])
def test_out_of_range_task_ids_and_filters(client, value):
    url = f"/tasks/{value}"
    assert client.get(url).status_code == 404
    assert client.patch(url, json={"status": "done"}).status_code == 404
    assert client.delete(url).status_code == 404
    response = client.get("/tasks", params={"paper_id": value})
    assert response.status_code == 200
    assert response.json() == {"total": 0, "items": []}
    response = client.get("/tasks", params={"experiment_id": value})
    assert response.status_code == 200
    assert response.json() == {"total": 0, "items": []}


@pytest.mark.parametrize("experiment_id", [99999, 999999999999, -(2**31) - 1])
def test_task_rejects_missing_or_out_of_range_experiment(client, experiment_id):
    assert client.post("/tasks", json={"title": "无效实验关联", "experiment_id": experiment_id}).status_code == 404
    task_id = client.get("/tasks").json()["items"][0]["id"]
    assert client.patch(f"/tasks/{task_id}", json={"experiment_id": experiment_id}).status_code == 404
