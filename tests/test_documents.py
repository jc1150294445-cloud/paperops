import json
from contextlib import closing
from unittest.mock import Mock

import pytest

from app.agent import orchestrator, tools
from app.agent.llm_client import Completion, ToolCall
from app.core import db
from app.services import document_service


@pytest.fixture
def paper_ids(client):
    return {paper["code"]: paper["id"] for paper in client.get("/papers").json()["items"]}


def chunks(doc_id):
    with closing(db.connect_db()) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT current_database() AS name")
        assert cursor.fetchone()["name"] == "paperops_test"
        cursor.execute("""
            SELECT chunk_index, content FROM document_chunks
            WHERE document_id = %s ORDER BY chunk_index
        """, (doc_id,))
        return cursor.fetchall()


def test_document_lifecycle_and_overlap(client, paper_ids):
    paragraph = "甲" * 400 + "乙" * 80 + "丙" * 100
    payload = {
        "paper_id": paper_ids["VISION-DEMO"], "title": "复审记录", "doc_type": "review",
        "content": "第一段\r\n\r\n" + paragraph,
    }
    response = client.post("/documents", json=payload)
    assert response.status_code == 201
    doc = response.json()
    assert doc["chunk_count"] == 3
    assert chunks(doc["id"]) == [
        {"chunk_index": 1, "content": "第一段"},
        {"chunk_index": 2, "content": paragraph[:480]},
        {"chunk_index": 3, "content": paragraph[400:]},
    ]
    path = f"/documents/{doc['id']}"
    assert client.get(path).json() == doc
    listing = client.get("/documents", params={"paper_id": payload["paper_id"], "doc_type": "review"}).json()
    assert listing["total"] == 2
    assert all(item["doc_type"] == "review" and "content" not in item for item in listing["items"])
    assert client.delete(path).json()["deleted_id"] == doc["id"]
    assert chunks(doc["id"]) == []
    assert client.get(path).status_code == 404
    assert client.delete(path).status_code == 404


def test_document_and_partial_chunks_roll_back(client, paper_ids, monkeypatch):
    original = document_service.execute_values
    inserted = []

    def fail_after_insert(cursor, statement, rows):
        original(cursor, statement, rows[:1])
        inserted.append(rows[0][0])
        raise RuntimeError("simulated chunk failure")

    before = client.get("/documents").json()
    monkeypatch.setattr(document_service, "execute_values", fail_after_insert)
    with pytest.raises(RuntimeError, match="simulated chunk failure"):
        client.post("/documents", json={
            "title": "事务回滚", "paper_id": paper_ids["VISION-DEMO"], "content": "段一\n段二",
        })
    assert len(inserted) == 1
    assert client.get("/documents").json() == before
    assert chunks(inserted[0]) == []


def test_search_scope_citations_and_stable_ranking(client, paper_ids):
    vision = paper_ids["VISION-DEMO"]
    other = paper_ids["EDGE-DEMO"]
    assert client.get("/documents").json()["total"] == 2
    payload = {"query": "南向 r61 RMSE", "paper_id": vision, "top_k": 1}
    result = client.post("/documents/search", json=payload).json()
    assert result["total"] == 1
    hit, = result["items"]
    assert hit["score"] > 0 and hit["paper_id"] == vision
    assert hit["doc_type"] == "review" and hit["chunk_index"] == 1
    assert hit["document_title"] == client.get(f"/documents/{hit['document_id']}").json()["title"]
    assert hit["snippet"] == chunks(hit["document_id"])[0]["content"]
    assert "南向" in hit["snippet"]
    assert client.post("/documents/search", json=payload).json() == result
    assert client.post("/documents/search", json={**payload, "paper_id": other}).json()["items"] == []
    matches = client.post("/documents/search", json={"query": "sim_cpu"}).json()["items"]
    assert matches and all(row["paper_id"] == other for row in matches)


def test_no_match_and_invalid_searches(client):
    for query in ("斑马望远镜", "…！"):
        assert client.post("/documents/search", json={"query": query}).json() == {"total": 0, "items": []}
    for body in ({"query": "  "}, {"query": "x", "top_k": 0}, {"query": "x", "top_k": 11}):
        assert client.post("/documents/search", json=body).status_code == 422
    assert client.post("/documents", json={"title": "稿件", "paper_id": 1, "content": "  "}).status_code == 422


@pytest.mark.parametrize("value", [2**31, -(2**31) - 1, 999999999999])
def test_document_boundaries(client, value):
    assert client.post("/documents", json={"paper_id": value, "title": "稿件", "content": "测试"}).status_code == 404
    assert client.get(f"/documents/{value}").status_code == 404
    assert client.delete(f"/documents/{value}").status_code == 404
    assert client.get("/documents", params={"paper_id": value}).json()["items"] == []
    arguments = {"query": "南向", "paper_id": value}
    assert client.post("/documents/search", json=arguments).json()["items"] == []
    assert tools.execute_read("search_paper_docs", arguments) == []


def test_read_only_search_tool_rejects_extra_fields():
    assert "search_paper_docs" in tools.READ_TOOLS
    assert not any("delete" in name for name in tools.TOOLS)
    with pytest.raises(tools.ToolInputError):
        tools.validate_arguments("search_paper_docs", {"query": "R61", "extra": 1})


def test_agent_combines_document_and_experiment(client, monkeypatch, paper_ids):
    paper_id = paper_ids["VISION-DEMO"]

    def complete(messages, definitions):
        assert any(tool["function"]["name"] == "search_paper_docs" for tool in definitions)
        if len(messages) == 2:
            return Completion(tool_calls=(
                ToolCall("docs", "search_paper_docs", json.dumps({"paper_id": paper_id, "query": "南向 R61"})),
                ToolCall("exp", "list_experiments", json.dumps({"paper_id": paper_id, "run_code": "R61"})),
            ))
        docs, experiments = [json.loads(item["content"])["data"] for item in messages[-2:]]
        hit = docs[0]
        assert "南向" in hit["snippet"] and hit["paper_id"] == paper_id
        south = experiments[0]["metrics"]["south"]
        return Completion(content=f"南向 {south}，见《{hit['document_title']}》片段 #{hit['chunk_index']}。")

    model = Mock()
    model.complete.side_effect = complete
    monkeypatch.setattr(orchestrator, "LLMClient", Mock(return_value=model))
    response = client.post("/agent/chat", json={"message": "结合审稿意见和 R61 说明南向问题"})
    assert response.status_code == 200
    run = response.json()
    assert run["status"] == "completed" and model.complete.call_count == 2
    assert "2.31% (ns)" in run["answer"]
    assert "《VISION-DEMO 审稿意见（示例）》片段 #1" in run["answer"]
    assert [item["tool_name"] for item in run["tool_trace"]] == ["search_paper_docs", "list_experiments"]
    source = run["tool_trace"][0]["result_summary"]["sources"][0]
    assert source["chunk_index"] == 1 and "snippet" not in source
    assert source["section_title"] == "审稿意见 1：R61 南向显著性"
    assert run["pending_actions"] == []


def test_plain_headings_preserve_metrics_and_line_breaks():
    content = "第一章 实验结果\n2.31% (ns)\n南向样本有限。\n\nReviewer #2\n请补充置信区间。"
    assert list(document_service.split_document(content)) == [
        ("第一章 实验结果", "2.31% (ns)\n南向样本有限。"),
        ("Reviewer #2", "请补充置信区间。"),
    ]


def test_structured_sections_and_overlapping_windows(client, paper_ids):
    long_paragraph = "甲" * 400 + "乙" * 80 + "丙" * 101
    content = (
        "前言的内容。\n# 引言\n第一段。\n\n第二段。\n## 数据说明\n"
        + long_paragraph + "\n### 细节\n一条细节\n审稿意见 2：置信区间\n补充说明"
    )
    response = client.post("/documents", json={
        "paper_id": paper_ids["VISION-DEMO"], "title": "测试章节", "content": content,
    })
    assert response.status_code == 201
    doc = response.json()
    path = f"/documents/{doc['id']}"
    assert client.get(path).json()["content"] == content
    listed = client.get("/documents").json()["items"][-1]
    assert listed["sections"] == ["正文", "引言", "数据说明", "细节", "审稿意见 2：置信区间"]
    assert listed["chunk_count"] == 6
    outline = client.get(path + "/outline").json()
    assert outline["id"] == doc["id"] and outline["chunk_count"] == 6
    assert outline["sections"][2] == {
        "section_title": "数据说明", "start_chunk": 3, "end_chunk": 4,
        "chunk_count": 2, "preview": long_paragraph[:120],
    }
    read = client.get(path + "/chunks", params={"section_title": "数据说明"})
    assert read.status_code == 200
    first, second = read.json()["items"]
    assert first["section_title"] == second["section_title"] == "数据说明"
    assert first["content"][-80:] == second["content"][:80] == "乙" * 80
    assert second["content"] == long_paragraph[400:]
    bounded = client.get(path + "/chunks", params={"start_chunk": 2, "end_chunk": 3}).json()
    assert [item["chunk_index"] for item in bounded["items"]] == [2, 3]
    assert bounded["items"][0]["content"] == "第一段。\n\n第二段。"


def test_heading_weight_repeated_titles_and_page_limit(client, paper_ids):
    content = "# 对照组\n极地校准\n## 极地校准\n" + "样" * 4900 + "\n# 对照组\n结束"
    doc = client.post("/documents", json={
        "paper_id": paper_ids["VISION-DEMO"], "title": "长文", "content": content,
    }).json()
    path = f"/documents/{doc['id']}"
    assert client.get("/documents").json()["items"][-1]["sections"] == ["对照组", "极地校准"]
    sections = client.get(path + "/outline").json()["sections"]
    assert [section["section_title"] for section in sections] == ["对照组", "极地校准", "对照组"]
    assert sections[1]["chunk_count"] > 10
    filters = {"section_title": "极地校准"}
    page = client.get(path + "/chunks", params=filters).json()
    assert page["total"] == len(page["items"]) == 10
    filters["start_chunk"] = page["items"][-1]["chunk_index"] + 1
    tail = client.get(path + "/chunks", params=filters).json()
    assert tail["total"] + 10 == sections[1]["chunk_count"]
    hit = client.post("/documents/search", json={"query": "极地校准", "top_k": 1}).json()["items"][0]
    assert hit["section_title"] == "极地校准" and "极地校准" not in hit["snippet"]


@pytest.mark.parametrize("value", [99999, 2**31, -(2**31) - 1])
def test_section_id_boundaries(client, value):
    for endpoint in ("outline", "chunks"):
        assert client.get(f"/documents/{value}/{endpoint}").status_code == 404
    assert tools.execute_read("read_document_section", {"document_id": value}) is None
    assert tools.execute_read("list_paper_docs", {"paper_id": value}) == []


def test_section_filters_and_legacy_backfill(client):
    doc = client.get("/documents").json()["items"][0]
    path = f"/documents/{doc['id']}/chunks"
    assert client.get(path, params={"section_title": "不存在"}).status_code == 404
    assert client.get(path, params={"start_chunk": 0}).status_code == 422
    assert client.get(path, params={"start_chunk": 3, "end_chunk": 2}).status_code == 422
    for name in ("start_chunk", "end_chunk"):
        assert client.get(path, params={name: 2**31}).status_code == 404
    before = chunks(doc["id"])
    with closing(db.connect_db()) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT current_database() AS name")
        assert cursor.fetchone()["name"] == "paperops_test"
        cursor.execute("UPDATE document_chunks SET section_title = %s WHERE document_id = %s", ("", doc["id"]))
        conn.commit()
    db.init_db()
    assert chunks(doc["id"]) == before
    assert client.get("/documents").json()["items"][0]["sections"] == doc["sections"]
