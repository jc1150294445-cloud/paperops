import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from app.agent import workflow
from app.agent.llm_client import Completion, ToolCall
from app.schemas.workflow import FlowAction
from app.services import (fulltext_service, literature_service, task_service,
                          workflow_service as flows, write_transaction)


DOIS = ["10.1234/alpha", "10.1234/beta"]
GAP = dict(question="遮挡条件是否影响跨场景迁移？", rationale="样本范围不同", refs=["S1", "S2"])
PLAN = dict(hypothesis="遮挡时性能下降", baseline="无扰动", variable="固定训练集，改变遮挡率", metric="RMSE",
            steps=[dict(title=title, deliverable="提交测试表", priority=2) for title in ["复现实验", "验证假设"]])


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    def generate(messages, tools):
        name = tools[0]["function"]["name"]
        payload = {"search_literature": {"query":"image recovery"}, "identify_gap":GAP,
                   "design_experiment": PLAN}[name]
        return Completion(tool_calls=(ToolCall("1", name, json.dumps(payload)),))
    llm = Mock()
    llm.complete.side_effect = generate
    monkeypatch.setattr(workflow, "LLMClient", lambda: llm)
    monkeypatch.setattr(literature_service, "search_literature", Mock(return_value=[
        dict(doi=d, title="Image recovery", type="journal-article") for d in DOIS]))
    monkeypatch.setattr(fulltext_service, "fetch_text", Mock(side_effect=lambda doi: (
        "Study " + doi, "https://arxiv.org/pdf/2401.00001", {"content":"## Methods\nTest method.", "skipped_pages":[]})))
    return llm


def start(client, source="library"):
    response = client.post("/workflows", json={"paper_id":1, "topic":"图像复原", "source":source, "approved":True})
    assert response.status_code == 201
    return response.json()


def get(client, row):
    return client.get(f"/workflows/{row['id']}?paper_id=1").json()


def act(client, row, action, code=200, **kwargs):
    response = client.post(f"/workflows/{row['id']}/actions?paper_id=1", json={
        "version":row["version"], "action":action, **kwargs})
    assert response.status_code == code
    return response.json()


def docs(client, paper=1):
    return [client.post("/documents", json={"title":title, "paper_id":paper, "doc_type":"reference",
                        "content":"## Methods\nTest method."}).json()["id"] for title in ("One", "Two")]


def tick(n=1):
    for _ in range(n):
        assert workflow.dispatch()


def waiting(client):
    row = start(client)
    act(client, row, "select", document_ids=docs(client), approved=True)
    tick(3)
    result = get(client,row)
    assert result["stage"] == "approval"
    return result


def test_online_pipeline(client, fake):
    row = start(client, "online")
    tick()
    row = get(client, row)
    assert row["stage"] == "select" and row["data"]["query"] == "image recovery"
    assert not workflow.dispatch()
    act(client, row, "select", 403, dois=DOIS)
    act(client, row, "select", 409, approved=True, dois=[DOIS[0],"10.9999/other"])
    fulltext_service.fetch_text.assert_not_called()
    act(client, row, "select", approved=True, dois=DOIS)
    tick(5)
    ready = get(client, row)
    assert len(ready["data"]["imported"]) == 2 and ready["data"]["gap"] == GAP
    assert ready["data"]["plan"] == PLAN and fake.complete.call_count == 3
    assert "token" not in ready and "lease" not in ready
    before = len(task_service.list_tasks())
    act(client, ready, "approve", 403)
    assert len(task_service.list_tasks()) == before
    done = act(client, ready, "approve", approved=True)
    assert done["status"] == "completed" and len(done["data"]["task_ids"]) == 2
    for i in done["data"]["task_ids"]:
        task = task_service.get_task(i)
        assert task["paper_id"] == 1 and "片段" in task["source_ref"]
    act(client, ready, "approve", 409, approved=True)
    assert len(task_service.list_tasks()) == before + 2


def test_scope_and_ids(client):
    row = start(client)
    assert client.get("/workflows?paper_id=2").json()["items"] == []
    for path in ["/workflows/999999999999?paper_id=1", "/workflows/1?paper_id=2"]:
        assert client.get(path).status_code == 404
    for ids in [docs(client,2), [1,2**45]]:
        act(client,row,"select",409,approved=True,document_ids=ids)
    act(client,row,"select",422,approved=True,document_ids=[1,1])
    for paper, approved, status in [(2**42,True,404), (1,False,403)]:
        assert client.post("/workflows", json={"topic":"测试","source":"online","paper_id":paper,
                                              "approved":approved}).status_code == status


def test_import_pause_and_resume(client):
    row = start(client, "online")
    tick()
    row = act(client, get(client,row), "select", dois=DOIS, approved=True)
    row = act(client,row,"pause")
    assert not workflow.dispatch()
    act(client,row,"resume")
    lease = flows.claim()
    act(client,get(client,row),"pause")
    stage, status = workflow.advance(lease)
    assert flows.finish(lease, stage, status, lease["data"])
    paused = get(client,row)
    assert paused["status"] == "paused" and len(paused["data"]["imported"]) == 1
    act(client,paused,"resume")
    tick()
    assert fulltext_service.fetch_text.call_count == 2 and get(client,row)["stage"] == "compare"


def test_expired_lease_fences_stale_result(client):
    row = start(client,"online")
    first = flows.claim()
    assert flows.claim() is None
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE research_flows SET available_at=now() WHERE id=%s", (row["id"],))
    second = flows.claim()
    assert not flows.finish(first,"select","waiting",{})
    assert flows.finish(second,"select","waiting",{"query":"current"})
    assert get(client,row)["data"]["query"] == "current"


def test_transient_retry_and_reselect(client):
    row = start(client,"online")
    tick()
    act(client, get(client,row), "select", approved=True, dois=DOIS)
    tick()
    fulltext_service.fetch_text.side_effect = fulltext_service.TemporaryFailure("private-marker")
    tick()
    retry = get(client,row)
    assert retry["status"] == "queued" and "private-marker" not in str(retry)
    assert not workflow.dispatch()
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE research_flows SET available_at=now() WHERE id=%s", (row["id"],))
    fulltext_service.fetch_text.side_effect = fulltext_service.ImportFailure("private-marker")
    tick()
    failed = get(client,row)
    assert failed["status"] == "failed" and "private-marker" not in str(failed)
    selected = act(client,failed,"reselect")
    act(client, selected,"select",approved=True, document_ids=docs(client))
    tick(3)
    assert get(client,row)["stage"] == "approval"


def test_reject_fake_citations_retry_and_cancel(client,fake):
    row = start(client)
    act(client,row,"select",approved=True,document_ids=docs(client))
    tick()
    original = fake.complete.side_effect
    fake.complete.side_effect = None
    fake.complete.return_value = Completion(tool_calls=(ToolCall("1","identify_gap",
                                            json.dumps(dict(GAP, refs=["S1","S99"]))),))
    tick()
    failed = get(client,row)
    assert failed["status"] == "failed" and "gap" not in failed["data"]
    fake.complete.side_effect = original
    act(client,failed,"retry")
    tick(2)
    ready = get(client,row)
    assert ready["stage"] == "approval"
    assert act(client,ready,"cancel")["status"] == "cancelled"
    act(client,ready,"approve",409,approved=True)
    literature_service.search_literature.assert_not_called()


def test_atomic_approval(client,monkeypatch):
    row = waiting(client)
    original = task_service.create_task
    before = len(task_service.list_tasks())

    def fail_second(task, connection):
        if task.title == "验证假设":
            raise RuntimeError
        return original(task,connection=connection)
    monkeypatch.setattr(task_service,"create_task",fail_second)
    with pytest.raises(RuntimeError):
        flows.command(row["id"],1,FlowAction(action="approve",approved=True,version=row["version"]))
    assert len(task_service.list_tasks()) == before
    assert get(client,row)["status"] == "waiting"


def test_parallel_approval(client):
    row = waiting(client)
    before = len(task_service.list_tasks())
    def approve(_):
        try:
            return flows.command(row["id"],1,FlowAction(action="approve",approved=True,
                                                       version=row["version"]))["status"]
        except flows.FlowConflict:
            return "conflict"
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(approve, range(2))) == ["completed","conflict"]
    assert len(task_service.list_tasks()) == before + 2


def test_removed_evidence_blocks_approval(client):
    row = waiting(client)
    client.delete(f"/documents/{row['data']['document_ids'][0]}")
    act(client,row,"approve",409,approved=True)
    assert get(client,row)["status"] == "waiting"
