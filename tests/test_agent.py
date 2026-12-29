import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from openai import APITimeoutError, AuthenticationError, InternalServerError

from app.agent import llm_client, orchestrator
from app.agent.llm_client import Completion, LLMClient, LLMUnavailableError, ToolCall
from app.core import config


@pytest.fixture(autouse=True)
def prevent_real_llm(monkeypatch):
    monkeypatch.setattr(
        llm_client, "OpenAI", Mock(side_effect=AssertionError("Real LLM clients are forbidden")),
    )


def tool_call(name, arguments=None, call_id="call-1"):
    return ToolCall(call_id, name, json.dumps(arguments or {}))


def mock_completions(monkeypatch, *completions):
    model = Mock()
    model.complete.side_effect = completions
    monkeypatch.setattr(orchestrator, "LLMClient", Mock(return_value=model))
    return model


def propose(client, monkeypatch, name, arguments):
    mock_completions(monkeypatch, Completion(tool_calls=(tool_call(name, arguments),)))
    response = client.post("/agent/chat", json={"message": "请提议这项改动"})
    assert response.status_code == 200
    run = response.json()
    assert run["status"] == "awaiting_confirmation"
    action, = run["pending_actions"]
    assert action["status"] == "pending"
    assert action["summary"]
    return run, action


def decide(client, action_id, approved):
    return client.post(f"/agent/actions/{action_id}/confirm", json={"approved": approved})


def test_read_tool_round_trip_and_run_history(client, monkeypatch):
    calls = (tool_call("list_papers"), tool_call("list_experiments", {"run_code": "R61"}, "call-2"))
    model = mock_completions(
        monkeypatch,
        Completion(tool_calls=calls, usage={"prompt_tokens": 11, "completion_tokens": 2, "total_tokens": 13}),
        Completion(content="VISION-DEMO 已记录 R61。", usage={
            "prompt_tokens": 20, "completion_tokens": 4, "total_tokens": 24,
        }),
    )
    response = client.post(
        "/agent/chat", json={"message": "概括 R61"}, headers={"X-Request-ID": "agent-read"},
    )
    assert response.status_code == 200
    run = response.json()
    assert run["status"] == "completed"
    assert run["answer"] == "VISION-DEMO 已记录 R61。"
    assert run["pending_actions"] == []
    usage = run["usage"]
    assert usage == {
        "steps_used": 2, "prompt_tokens": 31, "completion_tokens": 6, "total_tokens": 37,
        "duration_ms": usage["duration_ms"],
    }
    assert usage["duration_ms"] >= 0
    assert [item["tool_name"] for item in run["tool_trace"]] == ["list_papers", "list_experiments"]
    messages, definitions = model.complete.call_args.args
    assert [item["tool_call_id"] for item in messages if item["role"] == "tool"] == ["call-1", "call-2"]
    assert "VISION-DEMO" in messages[-2]["content"] and "6.42%" in messages[-1]["content"]
    assert all("delete" not in tool["function"]["name"] for tool in definitions)

    detail = client.get(f"/agent/runs/{run['run_id']}").json()
    assert detail["request_id"] == "agent-read"
    assert detail["total_tokens"] == 37
    assert detail["tool_trace"] == run["tool_trace"]


def test_run_list_limit_and_order(client, monkeypatch):
    mock_completions(monkeypatch, Completion(content="第一条"), Completion(content="第二条"))
    first = client.post("/agent/chat", json={"message": "第一条"}).json()["run_id"]
    second = client.post("/agent/chat", json={"message": "第二条"}).json()["run_id"]
    runs = client.get("/agent/runs").json()
    assert [item["id"] for item in runs["items"]] == [second, first]
    assert client.get("/agent/runs", params={"limit": 1}).json()["items"][0]["id"] == second
    assert client.get("/agent/runs", params={"limit": 101}).status_code == 422


def test_approve_task_and_reject_duplicate_approval(client, monkeypatch):
    before = client.get("/tasks").json()
    run, action = propose(client, monkeypatch, "create_task", {"title": "确认后创建"})
    assert client.get("/tasks").json() == before
    response = decide(client, action["id"], True)
    assert response.status_code == 200
    executed = response.json()
    assert executed["status"] == "executed" and executed["decided_at"]
    assert executed["result"]["title"] == "确认后创建"
    assert client.get("/tasks").json()["total"] == before["total"] + 1
    assert decide(client, action["id"], True).status_code == 409
    assert client.get(f"/agent/runs/{run['run_id']}").json()["pending_actions"] == [executed]


def test_reject_task_proposal_without_business_changes(client, monkeypatch):
    before = client.get("/tasks").json()
    _, action = propose(client, monkeypatch, "create_task", {"title": "不批准"})
    response = decide(client, action["id"], False)
    assert response.status_code == 200
    rejected = response.json()
    assert rejected["status"] == "rejected" and rejected["decided_at"]
    assert client.get("/tasks").json() == before
    assert decide(client, action["id"], True).status_code == 409


def test_concurrent_approvals_write_once(client, monkeypatch):
    before = client.get("/tasks").json()["total"]
    _, action = propose(client, monkeypatch, "create_task", {"title": "只能写入一次"})
    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(lambda _: decide(client, action["id"], True), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    assert client.get("/tasks").json()["total"] == before + 1


def test_approved_update_and_experiment_reuse_business_services(client, monkeypatch):
    task = client.get("/tasks").json()["items"][0]
    task_url = f"/tasks/{task['id']}"
    new_status = "todo" if task["status"] == "done" else "done"
    _, action = propose(client, monkeypatch, "update_task", {"task_id": task["id"], "status": new_status})
    assert client.get(task_url).json() == task
    assert decide(client, action["id"], True).json()["status"] == "executed"
    assert client.get(task_url).json()["status"] == new_status

    paper_id = client.get("/papers").json()["items"][0]["id"]
    arguments = {"paper_id": paper_id, "run_code": "MOCK-RUN", "setup_summary": "验证审批",
                 "metrics": {"rmse": 1.25}}
    before = client.get("/experiments").json()["total"]
    _, action = propose(client, monkeypatch, "create_experiment", arguments)
    assert client.get("/experiments").json()["total"] == before
    response = decide(client, action["id"], True).json()
    assert response["status"] == "executed"
    assert response["result"]["metrics"] == arguments["metrics"]


def test_approval_business_error_persists_failed_action(client, monkeypatch):
    before = client.get("/tasks").json()
    _, action = propose(client, monkeypatch, "create_task", {"title": "无法关联", "paper_id": 99999})
    response = decide(client, action["id"], True)
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "failed" and result["decided_at"]
    assert result["result"] == {"error": "找不到关联论文"}
    assert client.get("/tasks").json() == before
    assert decide(client, action["id"], True).status_code == 409


def test_tool_validation_returns_safe_errors_to_model(client, monkeypatch):
    calls = (
        tool_call("create_task", {"title": ""}),
        tool_call("delete_task", {"task_id": 1}, "call-2"),
        tool_call("create_experiment", {"paper_id": 2**31, "run_code": "R", "setup_summary": "x"}, "call-3"),
        ToolCall("call-4", "list_tasks", "{bad"),
    )
    model = mock_completions(monkeypatch, Completion(tool_calls=calls), Completion(content="已修正"))
    response = client.post("/agent/chat", json={"message": "检查工具参数"})
    assert response.status_code == 200
    assert response.json()["pending_actions"] == []
    results = [json.loads(item["content"]) for item in model.complete.call_args.args[0] if item["role"] == "tool"]
    assert all(not result["ok"] for result in results)
    assert len(results) == 4
    assert "title" in results[0]["error"]
    assert results[1]["error"] == "未提供该工具"
    assert results[2]["error"] == "找不到关联论文"


def test_tool_loop_stops_at_max_steps(client, monkeypatch):
    monkeypatch.setattr(config, "AGENT_MAX_STEPS", 3)
    model = Mock()
    model.complete.return_value = Completion(tool_calls=(tool_call("list_papers"),))
    monkeypatch.setattr(orchestrator, "LLMClient", Mock(return_value=model))
    response = client.post("/agent/chat", json={"message": "检查步数上限"})
    assert response.status_code == 200
    run = response.json()
    assert run["status"] == "max_steps_exceeded"
    assert run["usage"]["steps_used"] == model.complete.call_count == len(run["tool_trace"]) == 3
    assert client.get(f"/agent/runs/{run['run_id']}").json()["status"] == "max_steps_exceeded"


def sdk_error(error_type, status):
    request = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    return error_type("sensitive mock error", response=httpx.Response(status, request=request), body=None)


def test_llm_retries_timeout_and_503_and_handles_missing_usage():
    sdk = Mock()
    sleep = Mock()
    create = sdk.chat.completions.create
    create.side_effect = [
        APITimeoutError(request=httpx.Request("POST", "https://example.invalid")),
        sdk_error(InternalServerError, 503),
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content="成功", tool_calls=None,
        ))], usage=None),
    ]
    completion = LLMClient(sdk, sleep=sleep).complete([], [])
    assert create.call_count == 3
    assert [call.args[0] for call in sleep.call_args_list] == [0.5, 1.0]
    assert completion.content == "成功"
    assert completion.usage == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def test_llm_does_not_retry_401():
    sdk = Mock()
    sleep = Mock()
    sdk.chat.completions.create.side_effect = sdk_error(AuthenticationError, 401)
    with pytest.raises(LLMUnavailableError) as caught:
        LLMClient(sdk, sleep=sleep).complete([], [])
    assert "sensitive mock error" not in str(caught.value)
    sdk.chat.completions.create.assert_called_once()
    sleep.assert_not_called()


def test_unconfigured_llm_keeps_existing_endpoints_available(client, monkeypatch):
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.setattr(config, "LLM_BASE_URL", "")
    response = client.post("/agent/chat", json={"message": "尚未配置"})
    assert response.status_code == 503 and "LLM_API_KEY" in response.json()["detail"]
    assert client.get("/health").status_code == 200
    assert client.get("/papers").status_code == 200
    assert client.get("/agent/runs").json()["items"][0]["status"] == "failed"


def test_upstream_error_returns_safe_503_and_is_recorded(client, monkeypatch):
    sdk = Mock()
    sdk.chat.completions.create.side_effect = sdk_error(AuthenticationError, 401)
    monkeypatch.setattr(orchestrator, "LLMClient", Mock(return_value=LLMClient(sdk)))
    response = client.post("/agent/chat", json={"message": "模拟上游错误"})
    assert response.status_code == 503
    assert "sensitive mock error" not in response.text
    run = client.get("/agent/runs").json()["items"][0]
    assert run["status"] == "failed"
    assert run["error_message"] == response.json()["detail"]


@pytest.mark.parametrize("value", [999999999999, -(2**31) - 1])
def test_agent_id_boundaries(client, value):
    assert client.get(f"/agent/runs/{value}").status_code == 404
    assert decide(client, value, True).status_code == 404


def test_chat_rejects_blank_message(client):
    assert client.post("/agent/chat", json={"message": "   "}).status_code == 422

def test_batch_approval_rolls_back_and_records_failure(client, monkeypatch):
    from app.services import PaperNotFoundError, task_service
    paper_id = client.get("/papers").json()["items"][0]["id"]
    arguments = {"experiment": {"paper_id": paper_id, "run_code": "ROLLBACK-BATCH", "setup_summary": "test"}, "tasks": [{"title": "first"}, {"title": "second"}]}
    before_experiments = client.get("/experiments").json()["total"]
    before_tasks = client.get("/tasks").json()["total"]
    _, action = propose(client, monkeypatch, "record_experiment_with_tasks", arguments)
    original = task_service.create_task
    calls = []
    def fail_second(task, *, connection=None):
        calls.append(task.title)
        if len(calls) == 2:
            raise PaperNotFoundError
        return original(task, connection=connection)
    monkeypatch.setattr(task_service, "create_task", fail_second)
    response = decide(client, action["id"], True)
    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert calls == ["first", "second"]
    assert client.get("/experiments").json()["total"] == before_experiments
    assert client.get("/tasks").json()["total"] == before_tasks
    assert decide(client, action["id"], True).status_code == 409

def test_batch_concurrent_approval_writes_once_and_links(client, monkeypatch):
    paper_id = client.get("/papers").json()["items"][0]["id"]
    arguments = {"experiment": {"paper_id": paper_id, "run_code": "BATCH-ONCE", "setup_summary": "test"}, "tasks": [{"title": "one"}, {"title": "two"}]}
    before_experiments = client.get("/experiments").json()["total"]
    before_tasks = client.get("/tasks").json()["total"]
    _, action = propose(client, monkeypatch, "record_experiment_with_tasks", arguments)
    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(lambda _: decide(client, action["id"], True), range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409]
    result = next(response.json()["result"] for response in responses if response.status_code == 200)
    assert len(result["tasks"]) == 2
    assert all(task["experiment_id"] == result["experiment"]["id"] for task in result["tasks"])
    assert client.get("/experiments").json()["total"] == before_experiments + 1
    assert client.get("/tasks").json()["total"] == before_tasks + 2

def test_write_proposal_keeps_model_analysis(client, monkeypatch):
    mock_completions(monkeypatch, Completion(content="比较结果", tool_calls=(tool_call("create_task", {"title": "follow up"}),)))
    response = client.post("/agent/chat", json={"message": "analyze"})
    assert response.status_code == 200
    assert response.json()["status"] == "awaiting_confirmation"
    assert response.json()["answer"].startswith("比较结果")

def test_http_batch_and_task_unlink_filter(client):
    paper_id = client.get("/papers").json()["items"][0]["id"]
    payload = {"experiment": {"paper_id": paper_id, "run_code": "HTTP-BATCH", "setup_summary": "test"}, "tasks": [{"title": "linked"}]}
    response = client.post("/experiments/with-tasks", json=payload)
    assert response.status_code == 201
    batch = response.json()
    experiment_id = batch["experiment"]["id"]
    task = batch["tasks"][0]
    assert task["experiment_id"] == experiment_id
    assert client.get("/tasks", params={"experiment_id": experiment_id}).json()["total"] == 1
    response = client.patch(f"/tasks/{task['id']}", json={"experiment_id": None})
    assert response.status_code == 200
    assert response.json()["experiment_id"] is None
    assert client.get("/tasks", params={"experiment_id": experiment_id}).json()["total"] == 0

def test_deleted_experiment_sets_task_link_null(client):
    from contextlib import closing
    from app.core import db
    paper_id = client.get("/papers").json()["items"][0]["id"]
    payload = {"experiment": {"paper_id": paper_id, "run_code": "DELETE-LINK", "setup_summary": "test"}, "tasks": [{"title": "kept"}]}
    batch = client.post("/experiments/with-tasks", json=payload).json()
    with closing(db.connect_db()) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT current_database() AS name")
        if cursor.fetchone()["name"] != "paperops_test": pytest.fail("Wrong database")
        cursor.execute("DELETE FROM experiment_logs WHERE id = %s", (batch["experiment"]["id"],))
        conn.commit()
    task = client.get(f"/tasks/{batch['tasks'][0]['id']}").json()
    assert task["experiment_id"] is None

def test_agent_experiment_filter_and_unlink(client, monkeypatch):
    from app.agent import tools
    paper_id = client.get("/papers").json()["items"][0]["id"]
    payload = {"experiment": {"paper_id": paper_id, "run_code": "AGENT-UNLINK", "setup_summary": "test"}, "tasks": [{"title": "linked"}]}
    response = client.post("/experiments/with-tasks", json=payload)
    assert response.status_code == 201
    batch = response.json()
    experiment_id = batch["experiment"]["id"]
    task_id = batch["tasks"][0]["id"]
    _, args = tools.validate_arguments("list_tasks", {"experiment_id": experiment_id})
    assert len(tools.execute_read("list_tasks", args)) == 1
    _, action = propose(client, monkeypatch, "update_task", {"task_id": task_id, "experiment_id": None})
    assert "关联实验" in action["summary"]
    assert client.get(f"/tasks/{task_id}").json()["experiment_id"] == experiment_id
    assert decide(client, action["id"], True).status_code == 200
    assert client.get(f"/tasks/{task_id}").json()["experiment_id"] is None
    assert not tools.execute_read("list_tasks", args)


def test_tool_validation_rejects_extra_fields_batch_mismatch_and_experiment_overflow(client, monkeypatch):
    paper_id = client.get("/papers").json()["items"][0]["id"]
    base_exp = {"paper_id": paper_id, "run_code": "R27", "setup_summary": "南向消融"}
    calls = (
        tool_call("record_experiment_with_tasks", {"experiment": base_exp, "tasks": [{"title": "t1"}], "extra": 1}, "c1"),
        tool_call("record_experiment_with_tasks", {"experiment": {**base_exp, "unknown": 1}, "tasks": [{"title": "t1"}]}, "c2"),
        tool_call("record_experiment_with_tasks", {"experiment": base_exp, "tasks": [{"title": "t1", "paper_id": paper_id + 99}]}, "c3"),
        tool_call("record_experiment_with_tasks", {"experiment": base_exp, "tasks": [{"title": "t1", "experiment_id": 1}]}, "c4"),
        tool_call("create_task", {"title": "越界实验", "experiment_id": 2**31}, "c5"),
    )
    model = mock_completions(monkeypatch, Completion(tool_calls=calls), Completion(content="已修正"))
    response = client.post("/agent/chat", json={"message": "测试打包工具校验"})
    assert response.status_code == 200
    assert response.json()["pending_actions"] == []
    results = [json.loads(item["content"]) for item in model.complete.call_args.args[0] if item["role"] == "tool"]
    assert len(results) == 5
    assert all(not item["ok"] for item in results)
    assert "未定义" in results[0]["error"]
    assert "未定义" in results[1]["error"]
    assert "任务论文必须与实验一致" in results[2]["error"]
    assert "任务不能指定已有实验" in results[3]["error"]
    assert results[4]["error"] == "找不到关联实验"


def test_approval_missing_experiment_records_clear_error(client, monkeypatch):
    before = client.get("/tasks").json()
    _, action = propose(client, monkeypatch, "create_task", {"title": "关联不存在实验", "experiment_id": 99999})
    response = decide(client, action["id"], True)
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "failed" and result["decided_at"]
    assert result["result"] == {"error": "找不到关联实验"}
    assert client.get("/tasks").json() == before


def test_progressive_read_and_experiment_evidence(client, monkeypatch):
    from app.agent import tools

    paper_id = client.get("/papers").json()["items"][0]["id"]
    for name, arguments in [
        ("list_paper_docs", {}),
        ("read_document_section", {"document_id": 1}),
    ]:
        assert name in tools.READ_TOOLS
        with pytest.raises(tools.ToolInputError):
            tools.validate_arguments(name, {**arguments, "unknown": 1})

    def respond(messages, definitions):
        results = [json.loads(message["content"])["data"] for message in messages if message["role"] == "tool"]
        if not results:
            return Completion(tool_calls=(tool_call("list_paper_docs", {"paper_id": paper_id}),))
        if len(results) == 1:
            doc, = results[0]
            assert "content" not in doc
            assert doc["sections"][0] == "审稿意见 1：R61 南向显著性"
            return Completion(tool_calls=(
                tool_call("read_document_section", {
                    "document_id": doc["id"], "section_title": doc["sections"][0],
                }, "section"),
                tool_call("list_experiments", {"paper_id": paper_id, "run_code": "R61"}, "exp"),
            ))
        section, = results[1]
        experiment, = results[2]
        assert "图像重建 RMSE" in section["content"]
        return Completion(content=(
            f"R61 南向提升 {experiment['metrics']['south']}。"
            f"《{section['document_title']}》· {section['section_title']}（片段 #{section['chunk_index']}）"
        ))

    model = Mock()
    model.complete.side_effect = respond
    monkeypatch.setattr(orchestrator, "LLMClient", Mock(return_value=model))
    response = client.post("/agent/chat", json={"message": "结合审稿意见与 R61 核对南向结果"})
    assert response.status_code == 200
    run = response.json()
    assert run["status"] == "completed" and run["usage"]["steps_used"] == 3
    assert "2.31% (ns)" in run["answer"]
    assert "《VISION-DEMO 审稿意见（示例）》· 审稿意见 1：R61 南向显著性（片段 #1）" in run["answer"]
    trace = client.get(f"/agent/runs/{run['run_id']}").json()["tool_trace"]
    assert [entry["tool_name"] for entry in trace] == [
        "list_paper_docs", "read_document_section", "list_experiments",
    ]
    source, = trace[1]["result_summary"]["sources"]
    assert source["section_title"] == "审稿意见 1：R61 南向显著性"
    assert "content" not in source and "snippet" not in source
    assert trace[2]["result_summary"]["sources"][0]["run_code"] == "R61"
