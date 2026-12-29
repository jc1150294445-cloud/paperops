import json
import secrets
from uuid import uuid4
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.agent import orchestrator
from app.agent.llm_client import Completion, ToolCall
from app.main import app
from app.mcp_server import authorized_read
from app.schemas.auth import NewAccount
from app.services import access, auth_service


def credentials(name):
    return {"username": name, "password": secrets.token_urlsafe(20)}


def login(client, body):
    response = client.post("/auth/login", json=body)
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def grant(client, name, role, paper=1):
    return client.put(f"/papers/{paper}/members", json={"username": name, "role": role})


@pytest.fixture
def alice(client):
    account = credentials("alice")
    result = client.post("/auth/users", json=account)
    assert result.status_code == 201 and "password" not in result.text
    return login(client, account)


def test_bootstrap_logout_and_redaction(reset_test_tables):
    with TestClient(app) as web:
        assert not web.get("/auth/status").json()["initialized"]
        for url in ["/papers", "/documents", "/experiments", "/tasks", "/agent/runs",
                    "/papers/1/graph", "/workflows?paper_id=1", "/health/cache", "/auth/me"]:
            res = web.get(url)
            assert res.status_code == 401 and res.headers["X-Request-ID"]
        assert web.post("/auth/users", json=credentials("user")).status_code == 401
        body = credentials("localowner")
        auth_service.create(NewAccount(**body), bootstrap=True)
        with pytest.raises(access.Conflict):
            auth_service.create(NewAccount(**body), bootstrap=True)
        bad = web.post("/auth/login", json={**body, "username": "?"})
        assert bad.status_code == 422 and body["password"] not in bad.text
        assert web.post("/auth/login", json=credentials("localowner")).status_code == 401
        headers = login(web, body)
        assert web.get("/auth/me", headers=headers).json()["admin"]
        assert web.get("/auth/me", headers={"Authorization": headers["Authorization"]+"x"}).status_code == 401
        assert web.post("/auth/logout", headers=headers).is_success
        assert web.get("/auth/me", headers=headers).status_code == 401


def test_account_lifecycle_and_self_change(client):
    body = credentials("bob")
    account = client.post("/auth/users", json=body).json()
    assert client.post("/auth/users", json=body).status_code == 409
    path = f"/auth/users/{account['id']}"
    headers = login(client, body)
    assert client.get("/auth/users", headers=headers).status_code == 403
    assert client.patch(path, headers=headers, json={"enabled": False}).status_code == 403
    assert client.patch(path, json={"enabled": False}).is_success
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.post("/auth/login", json=body).status_code == 401
    assert client.patch(path, json={"enabled": True}).is_success
    headers = login(client, body)
    new = credentials("bob")
    assert client.post("/auth/password", headers=headers, json={
        "current": body["password"], "password": new["password"]}).is_success
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.post("/auth/login", json=body).status_code == 401
    assert login(client, new)


def test_cross_project_and_cached_reads(client, alice, monkeypatch):
    assert client.get("/papers", headers=alice).json()["items"] == []
    assert client.get("/documents").json()["total"] == 2
    query = {"query": "EDGE-RUN-A"}
    assert client.post("/documents/search", json=query).json()["total"]
    assert grant(client, "alice", "viewer").is_success
    for path in ["/papers", "/tasks", "/experiments", "/documents"]:
        items = client.get(path, headers=alice).json()["items"]
        assert items and all(r.get("paper_id", r["id"]) == 1 for r in items)
    assert "EDGE-RUN-A" not in client.post("/documents/search", json=query, headers=alice).text
    for url in ["/papers/2", "/tasks/4", "/experiments/3", "/documents/2", "/documents/2/chunks",
                "/documents/2/outline", "/papers/2/memories", "/papers/2/weekly", "/papers/2/graph",
                "/papers/2/graph/extraction", "/workflows?paper_id=2", "/papers/2/members"]:
        assert client.get(url, headers=alice).status_code == 404, url
    for url in ["/tasks/1", "/documents/1", "/experiments/1"]:
        assert client.delete(url, headers=alice).status_code == 403
    assert client.patch("/tasks/1", json={"status": "done"}, headers=alice).status_code == 403
    assert client.post("/papers/1/graph/extraction", json={"approved": True}, headers=alice).status_code == 403
    assert client.post("/agent/chat/stream", json={"paper_id": 1, "message": "查看"}, headers=alice).status_code == 403
    assert client.get("/papers/2147483648", headers=alice).status_code == 404
    monkeypatch.setenv("PAPEROPS_MCP_TOKEN", alice["Authorization"].split()[1])
    assert authorized_read(1, "get_paper", {})["id"] == 1
    with pytest.raises(access.NotVisible):
        authorized_read(2, "get_paper", {})
    uid = client.get("/auth/me", headers=alice).json()["id"]
    assert client.delete(f"/papers/1/members/{uid}").is_success
    assert client.get("/documents", headers=alice).json()["items"] == []
    with pytest.raises(access.NotVisible):
        authorized_read(1, "get_paper", {})


def test_project_owner_and_editor(client, alice):
    pid = client.post("/papers", json={"code": "A1", "title": "私人项目"}, headers=alice).json()["id"]
    assert client.get(f"/papers/{pid}/members", headers=alice).json()["items"][0]["role"] == "owner"
    client.post("/auth/users", json=credentials("guest"))
    assert client.put(f"/papers/{pid}/members", headers=alice, json={"username":"guest","role":"viewer"}).is_success
    assert client.put(f"/papers/{pid}/members", headers=alice, json={"username":"guest","role":"owner"}).status_code == 403
    grant(client, "alice", "editor")
    assert client.get("/papers/1/members", headers=alice).status_code == 403
    assert client.delete("/tasks/1", headers=alice).status_code == 403
    assert client.patch("/tasks/1", json={"status":"done"}, headers=alice).is_success
    assert client.patch("/tasks/1", json={"paper_id":pid}, headers=alice).status_code == 403
    assert client.post("/tasks", json={"title":"跨项目","paper_id":1,"experiment_id":3}, headers=alice).status_code == 404
    assert client.post("/tasks", json={"title":"无项目"}, headers=alice).status_code == 404
    assert client.post("/experiments/with-tasks", headers=alice, json={
        "experiment":{"paper_id":2,"run_code":"R9","setup_summary":"未授权"}, "tasks":[{"title":"测试"}]
    }).status_code == 404
    assert client.post("/documents", json={"title":"测试","paper_id":2,"content":"示例"}, headers=alice).status_code == 404
    assert client.get("/papers/1/graph", headers=alice).is_success


def test_agent_private_runs_stream_and_revocation(client, alice, monkeypatch):
    grant(client, "alice", "editor")
    model = Mock()
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: model)
    model.complete.return_value = Completion(tool_calls=(
        ToolCall("once", "create_task", json.dumps({"title": "核对证据"})),))
    body = {"paper_id":1, "message":"创建任务", "conversation_id":str(uuid4())}
    assert client.post("/agent/chat", json=dict(body,paper_id=2), headers=alice).status_code == 404
    model.complete.assert_not_called()
    run = client.post("/agent/chat", json=body, headers=alice).json()
    path = f"/agent/runs/{run['run_id']}"
    approval = f"/agent/actions/{run['pending_actions'][0]['id']}/confirm"
    assert client.get(path, headers=alice).is_success and client.get(path).status_code == 404
    history = "/agent/conversations/" + body["conversation_id"] + "?paper_id=1"
    assert client.get(history).json()["items"] == [] and client.get(history, headers=alice).json()["total"] == 1
    assert client.post(approval, json={"approved":True}).status_code == 404
    grant(client, "alice", "viewer")
    assert client.post(approval, json={"approved":True}, headers=alice).status_code == 403
    grant(client, "alice", "editor")
    assert client.post(approval, json={"approved":True}, headers=alice).json()["status"] == "executed"
    model.complete.return_value = Completion(content="完成")
    assert "event: done" in client.post("/agent/chat/stream", json=body, headers=alice).text
    assert client.get("/agent/runs", headers=alice).json()["total"] == 2
    assert client.get("/agent/runs").json()["total"] == 0
    uid = client.get("/auth/me", headers=alice).json()["id"]
    client.delete(f"/papers/1/members/{uid}")
    assert client.get("/agent/runs", headers=alice).json()["total"] == 0
    assert client.get(history, headers=alice).json()["items"] == []


def test_expiring_sessions_and_admin_reset(client):
    from app.services import write_transaction
    body = credentials("carol")
    uid = client.post("/auth/users", json=body).json()["id"]
    first = login(client, body)
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE account_sessions SET expires_at=now()-interval '1 second' WHERE user_id=%s", (uid,))
    assert client.get("/auth/me", headers=first).status_code == 401
    second = login(client, body)
    replacement = credentials("carol")
    assert client.patch(f"/auth/users/{uid}", json={"password": replacement["password"]}).is_success
    assert client.get("/auth/me", headers=second).status_code == 401
    assert client.post("/auth/login", json=body).status_code == 401
    assert login(client, replacement)


def test_project_scope_all_write_paths(client, alice):
    grant(client, "alice", "editor")
    for url, body in [
        ("/papers/2/memories", {"content":"private"}),
        ("/experiments/csv", {"paper_id":2, "text":"run_code,setup_summary\nR20,demo"}),
        ("/documents/literature/jobs", {"paper_id":2,"dois":["10.1234/abc"],"approved":True}),
        ("/workflows", {"paper_id":2, "topic":"测试流程","source":"library","approved":True}),
        ("/papers/2/graph/extraction", {"approved":True}),
        ("/agent/plan", {"message":"测试", "paper_id":2}),
    ]:
        assert client.post(url, headers=alice, json=body).status_code == 404, url
    assert client.post("/agent/chat", headers=alice, json={"message":"查询"}).status_code == 422
    assert client.get("/documents?paper_id=2", headers=alice).json()["items"] == []
    assert client.get("/tasks?paper_id=2", headers=alice).json()["items"] == []
    assert client.get("/experiments?paper_id=2", headers=alice).json()["items"] == []
    assert not client.post("/documents/search", headers=alice, json={
        "query":"硬件", "paper_id":2, "strategy":"keyword"}).json()["items"]
