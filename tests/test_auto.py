import json
from datetime import date, timedelta
from unittest.mock import Mock

import pytest

from app.agent import orchestrator
from app.agent.llm_client import Completion, ToolCall


@pytest.fixture
def model(monkeypatch):
    fake = Mock()
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: fake)
    return fake


def body(text):
    return {"agent_mode": "auto", "message": text, "paper_id": 1}


def proposal(*tasks):
    return Completion(tool_calls=(ToolCall("p", "propose_plan", json.dumps({"tasks": tasks})),))


def verdict(*checks, query=""):
    return Completion(tool_calls=(ToolCall("v", "review_plan", json.dumps(
        {"checks": checks, "query": query})),), usage={"total_tokens": 11})


def task(name, day=1, refs=()):
    return dict(title=name, deliverable="提交可复现表格", priority=3, day=day, evidence=list(refs))


@pytest.mark.parametrize("text,route", [("帮我找交通预测论文", "literature"), ("对比所选论文", "review")])
def test_external_or_review_requires_choice(client, model, text, route):
    assert client.post("/agent/plan", json=body(text)).json()["route"] == route
    assert client.post("/agent/chat/stream", json=body(text)).status_code == 409
    model.complete.assert_not_called()


def test_route_and_evidence_gate(client, model):
    request = body("结合审稿意见和 R9999 制定下周复核计划")
    assert client.post("/agent/plan", json=request).json()["may_propose"]
    response = client.post("/agent/chat", json=request).json()
    assert "R9999" in response["answer"] and not response["pending_actions"]
    model.complete.assert_not_called()
    request["paper_id"] = None
    assert client.post("/agent/chat", json=request).status_code == 422


def test_plan_approval_and_rejection(client, model):
    request = body("根据审稿意见和 R61 制定下周计划")
    before = client.get("/tasks").json()
    def respond(messages, definitions):
        if definitions[0]["function"]["name"] == "review_plan":
            assert json.loads(messages[1]["content"])["候选"]["tasks"][0]["title"] == "核对南向复现"
            return verdict("pass", "pass")
        assert [d["function"]["name"] for d in definitions] == ["propose_plan"]
        evidence = json.loads(messages[1]["content"])["证据"]
        experiment = next(k for k in evidence if k.startswith("E"))
        return proposal(task("制作对比表", 5, [experiment]), task("核对南向复现", 1, ["D1"]))
    model.complete.side_effect = respond
    stream = client.post("/agent/chat/stream", json=request).text
    result = json.loads(stream.split("event: done\ndata: ")[1])
    assert result["status"] == "awaiting_confirmation"
    a, b = result["pending_actions"]
    assert "#" in a["arguments"]["source_ref"]
    assert a["arguments"]["due_date"] == (date.today()+timedelta(days=7-date.today().weekday())).isoformat()
    assert b["arguments"]["experiment_id"] and "验收" in b["arguments"]["content"]
    assert client.get("/tasks").json() == before
    for action, decision in [(a, False), (b, True)]:
        assert client.post(f"/agent/actions/{action['id']}/confirm", json={"approved": decision}).status_code == 200
    assert client.get("/tasks").json()["total"] == before["total"] + 1


def test_replan_once(client, model):
    model.complete.side_effect = [proposal(task("重复"), task(" 重复 ")), proposal(task("复核表格")), verdict("pass")]
    result = client.post("/agent/chat", json=body("制定下周计划")).json()
    assert result["usage"]["steps_used"] == 3
    assert len(result["pending_actions"]) == 1


@pytest.mark.parametrize("item", [task("虚假引用", refs=["E999"]), task("逾期", 8)])
def test_invalid_proposal_fails_closed(client, model, item):
    model.complete.return_value = proposal(item)
    result = client.post("/agent/chat", json=body("制定下周计划")).json()
    assert not result["pending_actions"] and model.complete.call_count == 2


def test_read_only_and_multi(client, model):
    model.complete.return_value = Completion(content="已查询")
    result = client.post("/agent/chat", json=body("只看实验，查 R61，别检索文档")).json()
    assert [t["tool_name"] for t in result["tool_trace"]] == ["list_experiments"]
    result = client.post("/agent/chat", json=body("结合审稿意见分析 R61")).json()
    assert result["context_meta"]["team"]["actual"] == "multi"
    result = client.post("/agent/chat", json=body("什么是置信区间")).json()
    assert result["context_meta"]["mode"] == "direct"


def test_targeted_retry_and_plan_correction(client, model, monkeypatch):
    from app.services import document_service
    original = document_service.search_documents
    calls = []

    def miss_first(**filters):
        calls.append(filters)
        if len(calls) == 1:
            return [{"document_id": 99, "chunk_index": 1, "snippet": "误导文本：南向",
                     "section_title": "南向", "doc_type": "draft", "document_title": "草稿", "score": 99}]
        return original(**filters)

    monkeypatch.setattr(document_service, "search_documents", miss_first)

    def respond(messages, definitions):
        if definitions[0]["function"]["name"] == "review_plan":
            return verdict("pass")
        payload = json.loads(messages[1]["content"])
        assert "误导文本" not in str(payload)
        exp = next(k for k in payload["证据"] if k.startswith("E"))
        if len(messages) == 2:
            return proposal(task("检查日志", refs=[exp]))
        assert "南向" in messages[-1]["content"]
        return proposal(task("核查南向", refs=["D1", exp]))

    model.complete.side_effect = respond
    request = body("结合审稿意见和 R61 制定下周南向复核计划")
    stream = client.post("/agent/chat/stream", json=request).text
    run = json.loads(stream.split("event: done\ndata: ")[1])
    assert stream.count("event: evidence\n") == 2
    assert calls[1] == {"query": "南向", "doc_type": "review", "paper_id": 1, "top_k": 10}
    assert run["context_meta"]["verification"]["status"] == "recovered"
    assert run["usage"]["steps_used"] == 3
    assert len(run["pending_actions"]) == 1
    assert "R61" in run["pending_actions"][0]["arguments"]["source_ref"]
    assert "误导文本" not in str(run)


def test_weak_matches_never_create_tasks(client, model):
    request = body("结合审稿意见中“行星轨道”与 R61 制定下周计划")
    result = client.post("/agent/chat", json=request).json()
    check = result["context_meta"]["verification"]
    assert check["status"] == "blocked" and check["retries"] == 2
    assert "行星轨道" in result["answer"] and not result["pending_actions"]
    model.complete.assert_not_called()


def test_missing_experiment_stops_before_retry(client, model):
    run = client.post("/agent/chat", json=body("结合审稿意见和 R9999 制定下周计划")).json()
    assert run["context_meta"]["verification"]["retries"] == 0
    assert not run["pending_actions"]
    model.complete.assert_not_called()


def test_plan_must_cover_all_runs(client, model):
    client.post("/experiments", json={"paper_id": 1, "run_code": "R82", "setup_summary": "test"})
    def respond(messages, definitions):
        data = json.loads(messages[1]["content"])["证据"]
        ref = next(k for k, v in data.items() if v["run_code"] == "R61")
        return proposal(task("只检查一个", refs=[ref]))
    model.complete.side_effect = respond
    run = client.post("/agent/chat", json=body("根据 R61 和 R82 制定下周计划")).json()
    assert not run["pending_actions"] and model.complete.call_count == 2
    assert "R82" in run["context_meta"]["revision_reason"]


def test_filtered_search_not_shared_across_types(client):
    from app.services import document_service
    assert document_service.search_documents("南向", 1, doc_type="review")
    assert not document_service.search_documents("南向", 1, doc_type="draft")
    assert not document_service.search_documents("南向", 2, doc_type="review")


def test_extra_search_failure_is_safe(client, model, monkeypatch):
    import psycopg2
    from app.services import document_service
    monkeypatch.setattr(document_service, "search_documents",
                        Mock(side_effect=[[], psycopg2.Error("private-marker")]))
    response = client.post("/agent/chat", json=body("根据审稿意见制定计划"))
    assert "补查失败" in response.json()["answer"] and "private-marker" not in response.text
    model.complete.assert_not_called()


def test_schedule_words_are_not_evidence_requirements():
    from app.agent.evidence import requirements
    assert requirements("结合审稿意见和 R61 的实验结果，制定下周复核计划，列出验收条件") == (["review"], [])
    assert requirements("根据审稿意见中火星探测制定计划") == (["review"], ["火星探测"])


def test_schedule_with_unrelated_draft_stops(client, model):
    client.post("/documents", json={"title": "草稿", "paper_id": 1, "doc_type": "draft", "content": "火星探测"})
    result = client.post("/agent/chat", json=body("根据审稿意见中火星探测制定计划")).json()
    assert not result["pending_actions"] and "火星探测" in result["answer"]
    model.complete.assert_not_called()


def test_critic_revises_and_checks_again(client, model):
    before = client.get("/tasks").json()
    model.complete.side_effect = [proposal(task("直接宣称指标提升")), verdict("conflict"),
                                  proposal(task("验证指标是否提升")), verdict("pass")]
    stream = client.post("/agent/chat/stream", json=body("制定下周计划")).text
    run = json.loads(stream.split("event: done\ndata: ")[1])
    calls = model.complete.call_args_list
    assert [c.args[1][0]["function"]["name"] for c in calls] == ["propose_plan", "review_plan"] * 2
    assert len(calls[3].args[0]) == 2 and "直接宣称" not in str(calls[3].args[0])
    assert "与实验数据矛盾" in calls[2].args[0][-1]["content"]
    assert run["usage"]["steps_used"] == 4 and run["usage"]["total_tokens"] == 22
    assert stream.count("event: critic") == 3
    assert [a["arguments"]["title"] for a in run["pending_actions"]] == ["验证指标是否提升"]
    assert client.get("/tasks").json() == before
    audit = client.get(f"/agent/runs/{run['run_id']}").json()
    assert [r["status"] for r in audit["context_meta"]["critic"]] == ["rejected", "passed"]


@pytest.mark.parametrize("bad", [verdict("pass", "pass"), verdict("pass", query="不应检索"),
                                 verdict("unknown"), Completion(content="pass"), proposal(task("越权"))])
def test_critic_invalid_response(client, model, bad):
    model.complete.side_effect = [proposal(task("复核")), bad]
    run = client.post("/agent/chat", json=body("制定下周计划")).json()
    assert not run["pending_actions"] and run["context_meta"]["critic"][0]["status"] == "invalid"


def test_critic_budget_and_second_rejection(client, model, monkeypatch):
    from app.core import config
    for budget, count in [(1, 0), (3, 2), (4, 4)]:
        monkeypatch.setattr(config, "AGENT_MAX_STEPS", budget)
        model.complete.reset_mock()
        model.complete.side_effect = [proposal(task("复核")), verdict("vague"),
                                      proposal(task("再次复核")), verdict("infeasible")]
        run = client.post("/agent/chat", json=body("制定下周计划")).json()
        assert not run["pending_actions"] and model.complete.call_count == count
        assert not any(t["tool_name"] == "create_task" for t in run["tool_trace"])


@pytest.mark.parametrize("followup", ["pass", "empty", "ignored"])
def test_critic_scoped_retrieval(client, model, monkeypatch, followup):
    from app.services import document_service
    row = dict(document_id=5, chunk_index=1, section_title="南向", snippet="南向复核",
               doc_type="review", document_title="南向审稿", score=1)
    new = dict(row, chunk_index=2, snippet="南向分组对照")
    search = Mock(side_effect=[[row], [row] if followup == "empty" else [row, new]])
    monkeypatch.setattr(document_service, "search_documents", search)
    model.complete.side_effect = [proposal(task("复核南向", refs=["D1"])),
                                  verdict("retrieve", query="分组对照"),
                                  proposal(task("复核分组对照", refs=["D1" if followup == "ignored" else "D2"])),
                                  verdict("pass")]
    run = client.post("/agent/chat", json=body("根据审稿意见制定南向计划")).json()
    assert search.call_args.kwargs == dict(query="分组对照", paper_id=1, top_k=10, doc_type="review")
    assert bool(run["pending_actions"]) == (followup == "pass")
    if followup == "pass":
        assert "#2" in run["pending_actions"][0]["arguments"]["source_ref"]
        assert run["context_meta"]["critic"][0]["added"] == 1


def test_mistyped_metric_stops_before_critic(client, model):
    def typo(messages, definitions):
        assert definitions[0]["function"]["name"] == "propose_plan"
        sources = json.loads(messages[1]["content"])["证据"]
        ref = next(k for k in sources if k.startswith("E"))
        return proposal(task("南向提升6.42%", refs=[ref]))
    model.complete.side_effect = typo
    stream = client.post("/agent/chat/stream", json=body("结合 R61 制定南向计划")).text
    run = json.loads(stream.split("event: done\ndata: ")[1])
    assert not run["pending_actions"] and not run["context_meta"]["critic"]
    assert stream.count("event: fact_check") == 2
    assert all(row["issues"] for row in run["context_meta"]["fact_checks"])


@pytest.mark.parametrize("text,expected", [
    ("查询 R61 的南向提升是多少", ["2.31%"]),
    ("对比 R61 和 R64-R65 的指标", ["2.31%", "7/10"]),
    ("查询 R971 的指标", ["找不到指定实验"]),
])
def test_lookup_no_model(client, model, text, expected):
    request = body(text)
    preview = client.post("/agent/plan", json=request).json()
    response = client.post("/agent/chat", json=request).json()
    assert preview["label"] == "实验原值查询"
    assert all(v in response["answer"] for v in expected)
    assert response["usage"]["steps_used"] == 0
    assert not response["pending_actions"]
    model.complete.assert_not_called()


def test_focused_approval(client, model):
    def generate(messages, tools):
        sources = json.loads(messages[1]["content"])["证据"]
        key, row = next(iter(sources.items()))
        assert set(row["metrics"]) == {"south"}
        return proposal(dict(task("复核南向", refs=[key]), deliverable="提交南向核验表，提升2.31%"))

    before = client.get("/tasks").json()
    model.complete.side_effect = generate
    request = body("根据 R61 制定一项南向复核计划，写明提升百分比")
    preview = client.post("/agent/plan", json=request).json()
    run = client.post("/agent/chat", json=request).json()
    assert run["context_meta"]["routing"]["path"] == "focused"
    assert preview["steps"] == run["context_meta"]["plan"]["steps"]
    assert len(run["pending_actions"]) == model.complete.call_count == 1
    assert run["status"] == "awaiting_confirmation" and client.get("/tasks").json() == before


@pytest.mark.parametrize("question", [
    "根据 R61 制定一项南向复核计划，写明提升百分比并分析原因",
    "结合审稿意见和 R61 制定一项南向复核计划，写明提升百分比",
    "根据 R61 和 R64-R65 制定一项南向复核计划，写明提升百分比",
])
def test_high_risk_keeps_review(client, model, question):
    assert client.post("/agent/plan", json=body(question)).json()["label"] == "完整计划审查"
    model.complete.assert_not_called()


def test_unavailable_percentage_blocks(client, model):
    response = client.post("/agent/chat", json=body("依据 R64-R65 制定一项南向复核计划，写明百分数")).json()
    assert not response["pending_actions"] and response["context_meta"]["routing"]["blocked"]
    model.complete.assert_not_called()
