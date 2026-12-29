import pytest


def test_seed_papers(client):
    result = client.get("/papers")
    assert result.status_code == 200
    data = result.json()
    assert data["total"] == 2
    assert {paper["code"] for paper in data["items"]} == {
        "VISION-DEMO", "EDGE-DEMO",
    }


def test_create_paper_and_reject_duplicate(client):
    payload = {"code": "TEST-PAPER", "title": "测试论文"}
    created = client.post("/papers", json=payload)
    assert created.status_code == 201
    assert created.json()["title"] == payload["title"]
    assert client.get(f"/papers/{created.json()['id']}").json() == created.json()
    assert client.post("/papers", json=payload).status_code == 409


def test_patch_paper_and_reject_duplicate_code(client):
    first, second = client.get("/papers").json()["items"]
    url = f"/papers/{first['id']}"
    updated = client.patch(url, json={"notes": "新备注", "title": None})
    assert updated.status_code == 200
    assert updated.json() == {**first, "notes": "新备注"}
    assert client.patch(url, json={"code": second["code"]}).status_code == 409
    assert client.get(url).json() == updated.json()


@pytest.mark.parametrize("paper_id", [99999, 999999999999, -(2**31) - 1])
def test_missing_or_out_of_range_paper(client, paper_id):
    url = f"/papers/{paper_id}"
    assert client.get(url).status_code == 404
    assert client.patch(url, json={"title": "无法保存"}).status_code == 404


@pytest.mark.parametrize("payload", [{}, {"code": "", "title": "测试"}, {"code": "TEST", "title": ""}])
def test_paper_requires_nonempty_fields(client, payload):
    assert client.post("/papers", json=payload).status_code == 422
