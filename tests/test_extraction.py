import json
from unittest.mock import Mock

import pytest

from app.agent import extraction
from app.agent.llm_client import Completion, ToolCall, LLMUnavailableError
from app.services import extraction_service as jobs, graph_service, write_transaction


BASE = "/papers/1/graph"
API = BASE + "/extraction"
TEXT = "青禾网络使用山谷数据集进行测试，采用河流误差作为指标。"
ROW = dict(subject="青禾网络", subject_kind="method", predicate="使用数据集",
           object_name="山谷数据集", object_kind="dataset", quote=TEXT)


def response(*rows):
    return Completion(tool_calls=(ToolCall("one", "extract_relations", json.dumps({"relations": rows})),))


@pytest.fixture
def model(monkeypatch):
    fake = Mock()
    fake.complete.return_value = response(ROW)
    monkeypatch.setattr(extraction, "LLMClient", lambda: fake)
    monkeypatch.setattr(jobs, "available", lambda: True)
    return fake


def document(client, text=TEXT):
    return client.post("/documents", json={"paper_id": 1, "doc_type": "draft", "title": "实验摘录",
                                           "content": "## 评测\n" + text}).json()["id"]


def begin(client, doc=None, **kw):
    return client.post(API, json=dict(approved=True, document_id=doc, **kw))


def test_extraction_graph_review_and_deletion(client, model):
    doc = document(client)
    model.complete.return_value = response(ROW, ROW, dict(ROW, object_name="伪造"))
    assert begin(client, doc).json()["remaining"] == 1
    assert begin(client, doc).status_code == 409
    assert extraction.dispatch() and not extraction.dispatch()
    model.complete.assert_called_once()
    messages, tools = model.complete.call_args.args
    assert json.loads(messages[1]["content"]) == {"text": TEXT}
    assert [t["function"]["name"] for t in tools] == ["extract_relations"]
    model.close.assert_called_once()
    assert begin(client, doc).status_code == 409
    state = client.get(API).json()
    assert state["documents"][0]["rejected"] == 2 and state["total"] == 1
    edge = next(e for e in client.get(BASE).json()["edges"] if e["relation"] == "使用数据集")
    assert edge["source"] == "method:青禾网络" and edge["target"] == "dataset:山谷数据集"
    assert edge["inferred"] and edge["quote"] == TEXT and edge["section_title"] == "评测"
    assert edge["document_id"] == doc and edge["review"] == "pending"
    path = BASE + "/relations/" + str(edge["relation_id"])
    assert client.patch(path.replace("papers/1", "papers/2"), json={"review": "confirmed"}).status_code == 404
    assert client.patch(path, json={"review": "confirmed"}).is_success
    row = next(r for r in graph_service.neighbors(1, "青禾网络") if r["relation"] == "使用数据集")
    assert row["review"] == "confirmed" and row["origin"] == "model" and row["document_id"] == doc
    assert graph_service.neighbors(2, "青禾网络") == []
    assert client.patch(path, json={"review": "dismissed"}).is_success
    assert graph_service.neighbors(1, "青禾网络") == []
    assert client.patch(path, json={"review": "pending"}).is_success
    assert graph_service.neighbors(1, "青禾网络")
    assert client.delete(f"/documents/{doc}").is_success
    assert not client.get(API).json()["items"] and not graph_service.neighbors(1, "青禾网络")


def test_authorization_and_boundaries(client, model, monkeypatch):
    assert client.post(API, json={}).status_code == 403
    assert client.post(API, json={"approved": "true"}).status_code == 422
    assert begin(client, 2).status_code == 404
    assert begin(client, 1, watch=True).status_code == 422
    for value in [0, 31, True]:
        assert begin(client, budget=value).status_code == 422
    assert begin(client, 2**31).status_code == 404
    assert client.get(API.replace("papers/1", "papers/2147483648")).status_code == 404
    assert client.get(API + "?offset=2147483648").status_code == 404
    assert client.patch(BASE + "/relations/2147483648", json={"review": "confirmed"}).status_code == 404
    monkeypatch.setattr(jobs, "available", lambda: False)
    assert begin(client).status_code == 503
    assert not extraction.dispatch()
    model.complete.assert_not_called()


def test_watch_budget_later_documents_and_stop(client, model):
    model.complete.return_value = response()
    assert begin(client, watch=True, budget=3).is_success
    assert extraction.dispatch() and extraction.dispatch() and not extraction.dispatch()
    assert client.get(API).json()["remaining"] == 1
    document(client)
    assert extraction.dispatch()
    document(client)
    assert not extraction.dispatch() and model.complete.call_count == 3
    assert begin(client, watch=True).is_success
    assert client.post(API + "/stop").is_success
    assert not extraction.dispatch()
    assert client.get(API).json()["status"] == "stopped"


@pytest.mark.parametrize("bad", [
    Completion(content="unsafe text"), response(dict(ROW, quote="编造的原文证据")),
    response(dict(ROW, object_kind="method")), response(dict(ROW, predicate="delete_task")),
    response(dict(ROW, subject="虚构")), response(dict(ROW, extra="extra")),
    LLMUnavailableError("do-not-disclose"),
])
def test_failed_validation_stops_and_retries_only_once_approved(client, model, bad):
    doc = document(client)
    model.complete.side_effect = [bad, response(ROW)]
    assert begin(client, watch=True).is_success
    assert extraction.dispatch() and not extraction.dispatch()
    result = client.get(API)
    assert "do-not-disclose" not in result.text and "unsafe text" not in result.text
    assert result.json()["status"] == "failed" and result.json()["total"] == 0
    assert begin(client, doc).is_success and extraction.dispatch()
    assert client.get(API).json()["total"] == 1


def test_interrupted_job_stale_token_and_source_invalidation(client, model):
    doc = document(client)
    assert begin(client, doc).is_success
    job = jobs.claim()
    assert not jobs.claim() and begin(client, doc).status_code == 409
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE graph_extractions SET started_at=now()-interval '6 minutes'")
    assert not jobs.claim() and client.get(API).json()["status"] == "failed"
    assert begin(client, doc).is_success
    new = jobs.claim()
    assert not jobs.finish(job) and new["token"] != job["token"]
    rows, _ = extraction.extract(TEXT)
    assert jobs.finish(new, rows)
    assert client.get(API).json()["total"] == 1
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE document_chunks SET content=%s WHERE document_id=%s", ("更新后的正文", doc))
    assert client.get(API).json()["total"] == 0
    assert begin(client, doc).is_success
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE document_chunks SET content=%s WHERE document_id=%s", ("再次修改", doc))
    assert not jobs.claim()


def test_destination_change_prevents_sending(client, model, monkeypatch):
    assert begin(client).is_success
    monkeypatch.setattr(jobs, "destination", lambda: "different")
    assert not extraction.dispatch()
    assert client.get(API).json()["status"] == "config_changed"
    model.complete.assert_not_called()


def test_multiple_predicates_and_original_text_boundaries(client, model):
    doc = document(client, TEXT + " 青禾网络基于CNN改进。")
    metric = dict(ROW, predicate="采用指标", object_name="河流误差", object_kind="metric")
    false_match = dict(ROW, predicate="基于方法", object_name="NN", object_kind="method",
                       quote="青禾网络基于CNN改进。")
    model.complete.return_value = response(ROW, metric, false_match)
    assert begin(client, doc).is_success
    assert extraction.dispatch()
    edges = client.get(BASE).json()["edges"]
    assert {e["relation"] for e in edges if e["source"] == "method:青禾网络"} == {"采用指标", "使用数据集"}
    state = client.get(API).json()
    assert state["total"] == 2 and state["documents"][0]["rejected"] == 1
    assert len([e for e in edges if e["target"] == "method:青禾网络"]) == 1


def test_stopping_during_model_call_and_late_completion(client, model):
    doc = document(client)
    assert begin(client, watch=True).is_success
    running = jobs.claim()
    assert client.post(API + "/stop").is_success
    assert client.delete(f"/documents/{doc}").is_success
    assert not jobs.finish(running, extraction.extract(TEXT)[0])
    assert not jobs.claim()
    assert client.get(API).json()["total"] == 0
