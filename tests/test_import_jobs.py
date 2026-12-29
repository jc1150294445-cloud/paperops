import time

import pytest
from celery.contrib.testing.worker import start_worker

from app import worker
from app.services import fulltext_service as source, import_service as jobs, write_transaction


PATH = "/documents/literature/jobs"
BODY = {"paper_id": 1, "approved": True, "dois": ["10.1234/ABC", "10.1234/abc"]}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    assert worker.TESTING and worker.broker == "memory://"
    monkeypatch.setattr(worker.config, "IMPORT_MODE", "local")
    monkeypatch.setattr(source, "fetch_text", lambda doi: (
        "Test", "https://arxiv.org/pdf/1810.04805", {"content": "## Test\nPaperOps", "skipped_pages": []}))


@pytest.mark.parametrize("change, status", [
    ({"approved": False}, 403), ({"paper_id": 2**35}, 404), ({"paper_id": -1}, 404),
    ({"dois": []}, 422), ({"dois": ["https://unsafe"]}, 422),
])
def test_invalid(client, change, status):
    assert client.post(PATH, json={**BODY, **change}).status_code == status
    assert not jobs.recent()


def test_duplicate_and_replay(client):
    response = client.post(PATH, json=BODY)
    assert response.status_code == 202 and len(response.json()["job_ids"]) == 1
    assert response.json() == client.post(PATH, json=BODY).json()
    assert not jobs.recent(2) and not jobs.recent(2**40)
    job = jobs.reserve()
    assert not jobs.reserve()
    for _ in range(2):
        jobs.process(job["id"], job["token"])
    row, = client.get(PATH).json()["items"]
    assert row["status"] == "created" and row["attempts"] == 1
    client.post(PATH, json=BODY)
    assert worker.dispatch() and jobs.recent()[0]["status"] == "existing"
    assert client.get("/documents?doc_type=reference").json()["total"] == 1


def expire():
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE import_jobs SET available_at=now()-interval '5 minutes'")


def test_expired_lease_and_retry_limit(client, monkeypatch):
    def fail(*args):
        raise source.TemporaryFailure("暂时失败")
    monkeypatch.setattr(source, "import_work", fail)
    client.post(PATH, json=BODY)
    old = jobs.reserve()
    expire()
    assert worker.dispatch()
    jobs.process(old["id"], old["token"])
    assert jobs.recent()[0]["attempts"] == 1 and not worker.dispatch()
    for _ in range(2):
        expire()
        assert worker.dispatch()
    assert jobs.recent()[0]["status"] == "failed"


def test_broker_failure_preserves_job(client, monkeypatch):
    def fail(**kwargs):
        raise RuntimeError("private")
    client.post(PATH, json=BODY)
    monkeypatch.setattr(worker.config, "IMPORT_MODE", "celery")
    monkeypatch.setattr(worker.import_one, "apply_async", fail)
    assert not worker.dispatch()
    row = jobs.recent()[0]
    assert row["status"] == "queued" and "private" not in row["detail"]


def test_celery_memory_worker(client, monkeypatch):
    monkeypatch.setattr(worker.config, "IMPORT_MODE", "celery")
    with start_worker(worker.celery_app, pool="solo", perform_ping_check=False):
        client.post(PATH, json=BODY)
        assert worker.dispatch()
        for _ in range(50):
            if jobs.recent()[0]["status"] == "created":
                break
            time.sleep(.1)
        assert jobs.recent()[0]["status"] == "created"
