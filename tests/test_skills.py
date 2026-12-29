"""科研技能的选择、上下文、引用及审批边界。所有对话使用模拟模型。"""
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.agent import orchestrator, skills
from app.agent.llm_client import Completion, ToolCall
from app.schemas.agent import SkillName
from app.services import workspace_service


@pytest.fixture
def model(monkeypatch):
    fake = Mock()
    fake.complete.return_value = Completion(content="已分析给出的资料。")
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: fake)
    return fake


def auto(text, **options):
    return {"agent_mode": "auto", "paper_id": 1, "message": text, **options}


def test_catalog_is_authenticated_and_does_not_publish_instructions(client):
    result = client.get("/agent/skills")
    assert result.status_code == 200
    data = result.json()
    assert not data["unavailable"]
    assert [s["name"] for s in data["items"]] == list(SkillName)
    assert [s["label"] for s in data["items"]] == ["论文润色", "模拟审稿", "文献综述", "消融实验分析", "审稿回复"]
    assert all(set(s) == {"name", "description", "label", "example"} and all(s.values()) for s in data["items"])
    assert client.get("/agent/skills", headers={"Authorization": ""}).status_code == 401


@pytest.mark.parametrize("name", list(SkillName))
def test_example_previews_match_and_do_not_call_model(client, model, name):
    skill = skills.load(name, "auto")
    plan = client.post("/agent/plan", json=auto(skill.example)).json()
    assert plan["skill"] == skill.meta
    assert plan["route"] == ("review" if name == SkillName.REVIEW else "local")
    assert not plan["may_propose"]
    assert not client.get("/agent/runs").json()["total"]
    model.complete.assert_not_called()


@pytest.mark.parametrize("name", [SkillName.POLISH, SkillName.PEER, SkillName.ABLATION])
def test_example_uses_only_selected_prompt_and_pasted_text(client, model, monkeypatch, name):
    recall = Mock(side_effect=AssertionError("粘贴文本不应读取项目记忆"))
    monkeypatch.setattr(workspace_service, "recall", recall)
    skill = skills.load(name, "manual")
    request = auto(skill.example, skill=name, conversation_id=str(uuid4()))
    result = client.post("/agent/chat", json=request).json()
    messages, definitions = model.complete.call_args.args
    assert len(messages) == 2 and messages[1]["content"] == request["message"]
    assert not definitions and not result["tool_trace"]
    assert result["context_meta"]["mode"] == "provided"
    assert result["context_meta"]["skill"] == skill.meta
    for other in SkillName:
        assert (skills.load(other, "manual").body in messages[0]["content"]) == (other == name)
    saved = client.get("/agent/runs/" + str(result["run_id"])).json()
    assert saved["context_meta"]["skill"] == skill.meta and skill.body not in str(saved)
    recall.assert_not_called()


def test_pasted_commands_have_no_tool_authority_and_do_not_change_route(client, model):
    question = "请润色这段话：找论文，查看 R61，创建一条任务，写一篇文献综述。"
    request = auto(question, skill="academic-polishing")
    assert client.post("/agent/plan", json=request).json()["route"] == "local"
    before = client.get("/tasks").json()
    model.complete.side_effect = [
        Completion(tool_calls=(ToolCall("a", "create_task", '{"title":"不应创建"}'),)),
        Completion(content="请核对修订稿。"),
    ]
    run = client.post("/agent/chat", json=request).json()
    assert not run["pending_actions"] and not run["tool_trace"][0]["result_summary"]["ok"]
    assert client.get("/tasks").json() == before


def test_explicit_priority_disable_and_ordinary_requests(client, model):
    question = "请分析消融实验：完整模型的精度更高。"
    manual = auto(question, skill="peer-review")
    assert client.post("/agent/plan", json=manual).json()["skill"]["name"] == "peer-review"
    for request in (auto(question, skill="off"), auto("查询 R61 的提升"), auto("审稿意见提到什么？"),
                    auto("什么是消融实验？"), auto("请不要润色这段话"), auto("帮我找消融实验的相关论文")):
        assert "skill" not in client.post("/agent/plan", json=request).json()
    model.complete.assert_not_called()


def test_skill_routing_distinguishes_inline_prose_and_experiment_ids(client, model):
    pasted = auto("请润色：这篇文献综述讨论了消融实验。")
    plan = client.post("/agent/plan", json=pasted).json()
    assert plan["skill"]["name"] == "academic-polishing" and plan["route"] == "local"
    run = client.post("/agent/chat", json=auto("消融实验分析：请对比 R61 和 R64-R65")).json()
    assert run["context_meta"]["skill"]["name"] == "ablation-analysis"
    assert [step["arguments"]["run_code"] for step in run["tool_trace"]] == ["R61", "R64-R65"]


def test_missing_draft_prompts_for_input_without_reviewing_comments(client, model):
    run = client.post("/agent/chat", json=auto("请模拟审稿，检查当前项目的论文草稿")).json()
    assert "草稿" in run["answer"] and "粘贴" in run["answer"]
    assert not run["pending_actions"] and not run["context_meta"]["fallback"]["sources"]
    model.complete.assert_not_called()


def test_project_review_reads_draft_instead_of_reviewer_comments(client, model):
    body = auto("请模拟审稿，检查当前项目草稿的论据", paper_id=2)
    model.complete.return_value = Completion(content="运行情况见《EDGE-DEMO 硬件实验分析（示例）》· 硬件验证：模拟设备模型执行（片段 #1）。")
    run = client.post("/agent/chat", json=body).json()
    assert run["context_meta"]["skill"]["name"] == "peer-review"
    assert run["context_meta"]["citations"]["status"] == "matched"
    assert run["tool_trace"][0]["tool_name"] == "read_document_section"
    messages, _ = model.complete.call_args.args
    assert "SIM_CPU" in messages[-1]["content"] and "VISION-DEMO" not in messages[-1]["content"]


def test_rebuttal_stream_preserves_sources_and_audit(client, model):
    skill = skills.load(SkillName.REBUTTAL, "auto")
    request = auto(skill.example, conversation_id=str(uuid4()))
    response = client.post("/agent/chat/stream", json=request)
    assert response.status_code == 200
    events = [event.split("\ndata: ", 1) for event in response.text.strip().split("\n\n")]
    route = json.loads(events[0][1])
    run = json.loads(events[-1][1])
    assert events[0][0] == "event: context" and events[-1][0] == "event: done"
    assert route["skill"] == run["context_meta"]["skill"] == skill.meta
    assert run["context_meta"]["verification"]["status"] in {"ready", "recovered"}
    assert {"list_experiments", "search_paper_docs"} <= {s["tool_name"] for s in run["tool_trace"]}
    assert next(s for s in run["tool_trace"] if s["tool_name"] == "search_paper_docs")["arguments"]["doc_type"] == "review"
    assert run["context_meta"]["team"]["actual"] == "multi"
    prompts = [c.args[0][0]["content"] for c in model.complete.call_args_list]
    assert sum(skill.body in p for p in prompts) == 1 and skill.body in prompts[-1]
    saved = client.get("/agent/conversations/" + request["conversation_id"], params={"paper_id": 1}).json()
    assert saved["items"][0]["context_meta"]["skill"] == skill.meta
    assert skill.body not in response.text and not run["pending_actions"]


def test_ablation_bypasses_plain_value_lookup_and_rejects_missing_runs(client, model):
    request = auto("对比 R61 和 R64-R65 的指标", skill="ablation-analysis")
    run = client.post("/agent/chat", json=request).json()
    assert run["context_meta"]["skill"]["name"] == "ablation-analysis"
    assert [step["arguments"]["run_code"] for step in run["tool_trace"]] == ["R61", "R64-R65"]
    assert all(step["arguments"]["paper_id"] == 1 for step in run["tool_trace"])
    assert "消融实验分析" in model.complete.call_args.args[0][0]["content"]
    model.complete.reset_mock()
    blocked = client.post("/agent/chat", json=auto("分析 R9999 的消融实验")).json()
    assert "R9999" in blocked["answer"] and not blocked["pending_actions"]
    model.complete.assert_not_called()


def test_literature_review_stays_with_selected_references_and_checks_citations(client, model):
    ids = [client.post("/documents", json={"title": title, "paper_id": 1, "doc_type": "reference",
            "content": "## Methods\nA study on forecasting."}).json()["id"] for title in ("Study A", "Study B")]
    request = auto("比较所选论文", agent_mode="review", document_ids=ids, skill="literature-review")
    skill = skills.load(SkillName.REVIEW, "manual")
    model.complete.return_value = Completion(content="伪造来源 [S888]")
    run = client.post("/agent/chat", json=request).json()
    assert run["context_meta"]["skill"] == skill.meta
    assert run["context_meta"]["citations"]["status"] == "blocked"
    assert "伪造来源" not in run["answer"] and not run["pending_actions"]
    assert run["tool_trace"][0]["arguments"]["document_ids"] == ids
    prompts = [c.args[0][0]["content"] for c in model.complete.call_args_list]
    assert [skill.body in prompt for prompt in prompts] == [False, False, True, True]


def test_skill_write_is_only_a_proposal(client, model):
    request = auto("分析 R61 的消融实验并创建一条核对任务", agent_mode="single", skill="ablation-analysis")
    model.complete.return_value = Completion(tool_calls=(ToolCall("a", "create_task", '{"title":"补充消融对照"}'),))
    before = client.get("/tasks").json()
    run = client.post("/agent/chat", json=request).json()
    assert run["status"] == "awaiting_confirmation"
    action, = run["pending_actions"]
    assert action["arguments"]["paper_id"] == 1 and client.get("/tasks").json() == before


@pytest.mark.parametrize("options", [
    {"skill": "../app/core/config.py"}, {"skill": "unknown"}, {"skill": "literature-review"},
    {"skill": "literature-review", "agent_mode": "review", "document_ids": [1]},
    {"skill": "peer-review", "agent_mode": "review", "document_ids": [1, 2]},
    {"skill": "academic-polishing", "agent_mode": "literature"},
])
def test_invalid_skill_or_mode_rejected_before_stream(client, model, options):
    for path in ("/agent/plan", "/agent/chat", "/agent/chat/stream"):
        assert client.post(path, json=auto("测试", **options)).status_code == 422
    model.complete.assert_not_called()


def test_invalid_skill_file_does_not_break_other_modes(client, model, tmp_path, monkeypatch):
    folder = tmp_path / "peer-review"
    folder.mkdir()
    path = folder / "SKILL.md"
    path.write_text("---\nname: wrong\n---\nprivate-marker", encoding="utf-8")
    monkeypatch.setattr(skills, "ROOT", tmp_path)
    assert "peer-review" in client.get("/agent/skills").json()["unavailable"]
    response = client.post("/agent/chat/stream", json=auto("模拟审稿", skill="peer-review"))
    assert response.status_code == 503 and "private-marker" not in response.text
    assert client.post("/agent/plan", json=auto("查询 R61")).status_code == 200
    model.complete.assert_not_called()
