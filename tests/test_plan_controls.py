import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from openai import APITimeoutError

from app.agent import orchestrator, plan_budget
from app.agent.llm_client import Completion, LLMClient, ToolCall
from app.agent.plan_contract import constraints
from app.core import config


@pytest.fixture
def model(monkeypatch):
    stub = Mock()
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: stub)
    return stub


def post(client, question, stream=False):
    return client.post("/agent/chat" + ("/stream" if stream else ""),
                       json={"message": question, "paper_id": 1, "agent_mode": "auto"})


def call(name, payload):
    return Completion(tool_calls=(ToolCall("test", name, json.dumps(payload)),))


def task(title, text="提交表格", refs=()):
    return dict(title=title, deliverable=text, day=2, priority=3, evidence=list(refs))


def plan(*items):
    return call("propose_plan", {"tasks": items})


def approve(count=1):
    return call("review_plan", {"checks": ["pass"]*count, "query": ""})


@pytest.mark.parametrize("text,lo,hi", [
    ("制定一项南向样本量复核计划", 1, 1), ("制定一项计划，拆成三条任务", 3, 3),
    ("拆分为2至4项任务", 2, 4), ("最多两项任务", 1, 2), ("至少 3 条任务", 3, 5),
    ("列出三个实验的比较计划", 1, 5),
])
def test_count_rules(text, lo, hi):
    spec = constraints(text)
    assert (spec["min"], spec["max"]) == (lo, hi)


def test_invalid_count_does_not_consume_calls(client, model):
    result = post(client, "根据 R61 制定六项任务").json()
    assert not result["pending_actions"] and "超出范围" in result["answer"]
    assert not result["tool_trace"]
    model.complete.assert_not_called()


def test_repair_task_count_without_truncation(client, model):
    model.complete.side_effect = [plan(task("甲"), task("乙")), plan(task("联合复核")), approve()]
    result = post(client, "制定一项复核计划").json()
    calls = model.complete.call_args_list
    spec = calls[0].args[1][0]["function"]["parameters"]["properties"]["tasks"]
    assert spec["maxItems"] == spec["minItems"] == 1
    assert "收到 2 项" in calls[1].args[0][-1]["content"]
    assert calls[2].args[1][0]["function"]["parameters"]["properties"]["checks"]["maxItems"] == 1
    assert [a["arguments"]["title"] for a in result["pending_actions"]] == ["联合复核"]
    assert [s["tool_name"] for s in result["tool_trace"]].count("list_tasks") == 1


QUESTION = "根据 R61 制定一项南向复核计划，写明一个百分数并提交表格"


def test_duplicate_value_local_fix(client, model):
    def respond(messages, tools):
        ref = next(iter(json.loads(messages[1]["content"])["证据"]))
        field = tools[0]["function"]["parameters"]["$defs"]["PlannedTask"]["properties"]["evidence"]
        assert field["items"]["enum"] == [ref]
        return plan(task("复核南向", "提交南向提升2.31%（2.31%）对照表", [ref]))
    model.complete.side_effect = respond
    stream = post(client, QUESTION, True).text
    result = json.loads(stream.split("event: done\ndata: ")[1])
    assert "event: recovery" in stream and model.complete.call_count == 1
    assert result["pending_actions"][0]["arguments"]["content"].count("2.31%") == 1
    assert result["context_meta"]["budget"]["max_calls"] == 3


@pytest.mark.parametrize("extra", [False, True])
def test_repair_only_deliverable(client, model, extra):
    def respond(messages, tools):
        fn = tools[0]["function"]
        if fn["name"] == "review_plan":
            return approve()
        if fn["name"] == "propose_plan":
            ref = next(iter(json.loads(messages[1]["content"])["证据"]))
            return plan(task("复核南向", "提交南向提升2.31%及6.42%核验表", [ref]))
        assert fn["name"] == "repair_deliverables"
        assert fn["parameters"]["required"] == ["task_1"]
        patch = {"task_1": "提交南向提升2.31%核验表"}
        if extra:
            patch["priority"] = 1
        return call("repair_deliverables", patch)

    model.complete.side_effect = respond
    result = post(client, QUESTION).json()
    assert [t["tool_name"] for t in result["tool_trace"]].count("list_experiments") == 1
    if extra:
        assert not result["pending_actions"] and model.complete.call_count == 2
    else:
        args = result["pending_actions"][0]["arguments"]
        assert args["title"] == "复核南向" and args["priority"] == 3 and args["source_ref"] == "R61"
        assert result["context_meta"]["critic"][0]["status"] == "passed"


def test_budget_stop_before_request(client, model, monkeypatch):
    monkeypatch.setattr(config, "PLAN_OUTPUT_TOKENS", 100)
    stream = post(client, "制定下周计划", True).text
    assert "event: budget" in stream
    assert not json.loads(stream.split("event: done\ndata: ")[1])["pending_actions"]
    model.complete.assert_not_called()


def test_deadline_on_return_prevents_approval(client, model, monkeypatch):
    now = [0]
    monkeypatch.setattr(plan_budget, "monotonic", lambda: now[0])
    monkeypatch.setattr(config, "PLAN_TIMEOUT_SECONDS", 4)
    def respond(*args):
        now[0] += 3
        return plan(task("复核")) if now[0] == 3 else approve()
    model.complete.side_effect = respond
    result = post(client, "制定下周计划").json()
    assert "时间已用尽" in result["answer"] and not result["pending_actions"]
    assert model.complete.call_count == 2


def test_sdk_retry_with_shared_limits(client, monkeypatch):
    sdk = Mock()
    def response(completion):
        c = completion.tool_calls[0]
        message = SimpleNamespace(content=None, tool_calls=[SimpleNamespace(id=c.id, type="function", function=c)])
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)

    create = sdk.chat.completions.create
    create.side_effect = [APITimeoutError(request=httpx.Request("POST", "https://example.invalid")),
                          response(plan(task("核对"))), response(approve())]
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: LLMClient(sdk))
    result = post(client, "制定下周计划").json()
    budget = result["context_meta"]["budget"]
    assert [r["status"] for r in budget["calls"]] == ["transient", "returned", "returned"]
    assert result["pending_actions"] and result["usage"]["steps_used"] == create.call_count == 3
    assert sum(c.kwargs["max_tokens"] for c in create.call_args_list) <= budget["max_output"]
    assert all(0 < c.kwargs["timeout"] <= config.LLM_TIMEOUT_SECONDS for c in create.call_args_list)
    assert "example.invalid" not in str(result)


def test_repair_one_of_two_preserves_other_task(client, model):
    def respond(messages, tools):
        name = tools[0]["function"]["name"]
        if name == "review_plan":
            tasks = json.loads(messages[1]["content"])["候选"]["tasks"]
            assert [t["title"] for t in tasks] == ["甲", "乙"]
            assert tasks[0]["deliverable"] == "提交南向核验表2.31%"
            return approve(2)
        if name == "repair_deliverables":
            assert tools[0]["function"]["parameters"]["required"] == ["task_2"]
            return call(name, {"task_2": "提交东向核验表6.42%"})
        ref = next(iter(json.loads(messages[1]["content"])["证据"]))
        return plan(task("甲", "提交南向核验表2.31%", [ref]), task("乙", "提交东向核验表", [ref]))

    model.complete.side_effect = respond
    run = post(client, "根据 R61 制定两项任务，每项只写一个百分数").json()
    assert model.complete.call_count == 3 and len(run["pending_actions"]) == 2
    assert run["pending_actions"][1]["arguments"]["content"].endswith("6.42%")


def test_over_budget_usage_stops_before_review(client, model, monkeypatch):
    monkeypatch.setattr(config, "PLAN_OUTPUT_TOKENS", 500)
    model.complete.return_value = Completion(tool_calls=plan(task("核查")).tool_calls,
                                             usage={"completion_tokens": 300, "total_tokens": 350})
    run = post(client, "制定下周计划").json()
    assert run["context_meta"]["budget"]["stop"] == "模型输出超过单次上限"
    assert run["usage"]["total_tokens"] == 350
    assert model.complete.call_count == 1 and not run["pending_actions"]


def test_transient_retry_never_restarts_planning(client, model):
    from app.agent.llm_client import TransientModelError
    model.complete.side_effect = [plan(task("核查")), TransientModelError("private"), approve()]
    run = post(client, "制定下周计划").json()
    assert [c.args[1][0]["function"]["name"] for c in model.complete.call_args_list] == [
        "propose_plan", "review_plan", "review_plan"]
    assert len(run["pending_actions"]) == 1 and "private" not in str(run)


def test_transient_stops_and_redacts(client, model):
    from app.agent.llm_client import TransientModelError
    model.complete.side_effect = TransientModelError("private-marker")
    response = post(client, "制定下周计划")
    assert response.status_code == 503 and model.complete.call_count == 2
    assert "private-marker" not in response.text
