from unittest.mock import Mock

import pytest
from psycopg2.extras import Json

from app.agent import orchestrator, tools
from app.agent.llm_client import Completion
from app.services import graph_service, write_transaction


def graph(client, pid=1):
    response = client.get(f"/papers/{pid}/graph")
    assert response.status_code == 200
    result = response.json()
    ids = {n["id"] for n in result["nodes"]}
    assert len(ids) == len(result["nodes"])
    assert all({e["source"], e["target"]} <= ids for e in result["edges"])
    return result


def test_project_isolation_and_provenance(client):
    result = graph(client)
    assert result["root"] == "paper:1" and not result["truncated"]
    assert "EDGE-RUN-A" not in str(result) and "R61" not in str(graph(client, 2))
    edges = result["edges"]
    mention = next(e for e in edges if e["relation"] == "提及实验")
    assert mention["document_id"] == 1 and mention["target"] == "experiment:1"
    assert mention["section_title"] and "R61" in mention["quote"] and mention["inferred"]
    assert any(e.get("value") == "2.31% (ns)" and not e["inferred"] for e in edges)
    assert any(e["relation"] == "来源备注" and e["inferred"] for e in edges)
    for pid in [999, 2**31, -(2**31)-1]:
        assert client.get(f"/papers/{pid}/graph").status_code == 404
        assert graph_service.neighbors(pid, "R61") is None


def test_graph_entities_and_live_changes(client):
    row = client.post("/experiments", json={
        "paper_id": 1, "run_code": "R610", "setup_summary": "Transformer",
        "metrics": {"method": "Transformer", "dataset": "CIFAR-10", "RMSE": 0},
    }).json()
    doc = client.post("/documents", json={
        "paper_id": 1, "doc_type": "draft", "title": "记录",
        "content": "## 实验\nR610 使用 transformer，数据集：CIFAR-10；方法：新方法。",
    }).json()
    task = client.post("/tasks", json={"title": "检查结果", "experiment_id": row["id"], "paper_id": 1}).json()
    result = graph(client)
    names = [n["id"] for n in result["nodes"]]
    for name in ("dataset:cifar-10", "method:transformer", "method:新方法", "metric:rmse"):
        assert names.count(name) == 1
    edges = result["edges"]
    assert [e["target"] for e in edges if e.get("document_id") == doc["id"]
            and e["relation"] == "提及实验"] == [f"experiment:{row['id']}"]
    assert any(e["relation"] == "绑定任务" and not e["inferred"] for e in edges)
    assert any(e.get("value") == "0" for e in edges)
    assert client.patch(f"/tasks/{task['id']}", json={"experiment_id": None}).is_success
    assert client.delete(f"/documents/{doc['id']}").is_success
    updated = graph(client)
    assert "绑定任务" not in str(updated) and "method:新方法" not in str(updated)


def test_ambiguous_codes_and_limits(client, monkeypatch):
    assert client.post("/experiments", json={
        "paper_id": 1, "run_code": "r61", "setup_summary": "重跑",
    }).is_success
    monkeypatch.setattr(graph_service, "RECORDS", 1)
    result = graph(client)
    assert "experiments" in result["truncated"]
    assert not any(e["relation"] == "提及实验" for e in result["edges"])
    monkeypatch.setattr(graph_service, "RECORDS", 200)
    assert not any(e["relation"] == "来源备注" and e["quote"] == "R61" for e in graph(client)["edges"])


def test_workflow_links_only_visible_records(client):
    data = {"document_ids": [1, 2], "task_ids": [1, 4], "gap": {"question": "问题", "refs": ["S1", "S2"]},
            "sources": {"S1": {"document_id": 1, "chunk_index": 1, "section_title": "意见", "quote": "摘录"},
                        "S2": {"document_id": 2, "chunk_index": 1, "section_title": "其他", "quote": "不可见"}}}
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO research_flows(paper_id,topic,source,stage,status,data)
                       VALUES (%s,%s,%s,%s,%s,%s)""", (1, "对比研究", "local", "done", "done", Json(data)))
    result = graph(client)
    assert "不可见" not in str(result)
    assert any(e.get("quote") == "摘录" and not e["inferred"] for e in result["edges"])
    assert [e["target"] for e in result["edges"] if e["relation"] == "审批创建"] == ["task:1"]


@pytest.mark.parametrize("term", ["R61", "“RMSE”"])
def test_agent_graph_read_only(client, monkeypatch, term):
    model = Mock()
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: model)
    model.complete.return_value = Completion(content="找到了相关记录，请核对来源备注。")
    result = client.post("/agent/chat", json={
        "agent_mode": "auto", "paper_id": 1, "message": f"用知识图谱查看 {term} 的关联记录",
    }).json()
    assert result["context_meta"]["mode"] == "graph"
    trace = result["tool_trace"][0]
    assert trace["tool_name"] == "graph_neighbors" and trace["result_summary"]["count"] > 0
    assert trace["result_summary"]["sources"] and "quote" not in str(trace)
    assert not result["pending_actions"]
    assert graph_service.neighbors(1, "不存在的实体") == []
    assert graph_service.neighbors(1, "R6") == []
    with pytest.raises(tools.ToolInputError):
        tools.validate_arguments("graph_neighbors", {"query": "R61", "paper_id": 1, "delete": True})


def test_graph_routing_keeps_literature_topic_and_project_scope(client):
    from app.agent.context import Context
    from app.agent.planning import route

    assert route("帮我找知识图谱方向的论文") == "literature"
    question = "从知识图谱查找 R61 的论文原文"
    assert route(question) == "local"
    context = Context(question, None, 1)
    assert context.meta["mode"] == "graph"
    with pytest.raises(tools.ToolInputError):
        context.scope("graph_neighbors", '{"query":"R61","paper_id":2}')
    with pytest.raises(tools.ToolInputError):
        context.scope("create_task", '{"title":"未授权"}')


def test_empty_project_and_graph_limits(client, monkeypatch):
    pid = client.post("/papers", json={"code": "NEW", "title": "空白项目"}).json()["id"]
    empty = graph(client, pid)
    assert len(empty["nodes"]) == 1 and not empty["edges"]
    assert graph_service.neighbors(pid, "R61") == []
    monkeypatch.setattr(graph_service, "MAX_ENTITIES", 2)
    monkeypatch.setattr(graph_service, "CHUNKS", 1)
    limited = graph(client)
    assert set(limited["truncated"]) == {"entities", "chunks"}
    monkeypatch.setattr(graph_service, "MAX_LINKS", 3)
    capped = graph(client)
    assert len(capped["edges"]) == 3 and "edges" in capped["truncated"]
