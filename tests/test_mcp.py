import asyncio
import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.agent import orchestrator
from app.agent.llm_client import Completion
from app.core.config import DB_CONFIG
from app.mcp_server import build_server


def test_stdio(client):
    assert DB_CONFIG["dbname"] == "paperops_test"
    env = {"PAPEROPS_MCP_TOKEN": client.headers["Authorization"].split()[1],
           "PYTHON_DOTENV_DISABLED": "1", "LLM_BASE_URL": "", "LLM_API_KEY": "",
           "PAPEROPS_REDIS": "0", "PYTHONIOENCODING": "utf-8",
           "DB_NAME": "paperops_test", "DB_PASSWORD": DB_CONFIG["password"],
           "DB_HOST": DB_CONFIG["host"], "DB_PORT": str(DB_CONFIG["port"]), "DB_USER": DB_CONFIG["user"]}
    params = StdioServerParameters(command=sys.executable, args=["-B", "-m", "app.mcp_server", "--paper-id", "1"],
                                  cwd=str(Path(__file__).resolve().parents[1]), env=env)

    async def check():
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            assert len(tools) == 7 and all(t.annotations.readOnlyHint for t in tools)
            assert not any("paper_id" in t.inputSchema["properties"] for t in tools)

            async def read(name, **args):
                result = await session.call_tool(name, args)
                assert not result.isError
                return json.loads(result.content[0].text)

            assert (await read("get_paper"))["id"] == 1
            docs = await read("list_paper_docs")
            doc = docs["items"][0]
            assert (await read("read_document_section", document_id=doc["id"]))["total"]
            assert (await read("search_paper_docs", query="南向"))["total"]
            assert (await read("list_experiments", run_code="R61"))["total"] == 1
            assert "items" in await read("list_tasks")
            data = await read("research_evidence", question="结合审稿意见分析 R61 南向")
            assert {row["tool"] for row in data["evidence"]} == {"list_experiments", "search_paper_docs"}
            other = client.get("/documents?paper_id=2").json()["items"][0]["id"]
            for name, args in [("delete_task", {}), ("create_task", {}), ("list_tasks", {"paper_id": 2}),
                               ("read_document_section", {"document_id": other}),
                               ("list_tasks", {"experiment_id": 2**32}), ("list_tasks", {"extra": "private"}),
                               ("research_evidence", {"question": "创建任务"})]:
                failed = await session.call_tool(name, args)
                assert failed.isError and "private" not in failed.content[0].text
    asyncio.run(asyncio.wait_for(check(), timeout=40))


def test_scope_range():
    with pytest.raises(ValueError):
        build_server(2**31)


@pytest.mark.parametrize("question, mode, tools", [
    ("什么是过拟合", "direct", []),
    ("为什么 R61 指标下降？只看实验", "sql", ["list_experiments"]),
    ("列出高优先级待办", "sql", ["list_tasks"]),
    ("审稿人要求补充什么", "rag", ["search_paper_docs"]),
    ("结合原文对比 R61 和 R64", "hybrid", ["list_experiments", "list_experiments", "search_paper_docs"]),
])
def test_preview_matches_execution(client, monkeypatch, question, mode, tools):
    body = {"message": question, "paper_id": 1, "conversation_id": str(uuid4())}
    before = client.get("/agent/runs").json()
    plan = client.post("/agent/plan", json=body).json()
    assert plan["mode"] == mode and not plan["may_propose"]
    assert client.get("/agent/runs").json() == before

    class Model:
        def complete(self, messages, definitions):
            names = [d["function"]["name"] for d in definitions]
            assert "create_task" not in names
            if mode == "sql":
                assert "search_paper_docs" not in names
            return Completion(content="回答")

        def close(self):
            pass

    monkeypatch.setattr(orchestrator, "LLMClient", Model)
    result = client.post("/agent/chat", json=body).json()
    assert result["context_meta"]["plan"]["steps"] == plan["steps"]
    assert [s["tool_name"] for s in result["tool_trace"]] == tools
    if "待办" in question:
        assert result["tool_trace"][0]["arguments"] == {"status": "todo", "priority": 3, "paper_id": 1}


def test_multi_keeps_both_experiments(client, monkeypatch):
    created = client.post("/experiments", json={"paper_id": 1, "run_code": "R77",
                          "setup_summary": "second", "metrics": {"mae": 77}, "conclusion": "new"})
    assert created.status_code == 201
    inputs = []

    class Model:
        def complete(self, messages, definitions):
            inputs.append(messages[1]["content"])
            return Completion(content="对比结果")

        def close(self):
            pass

    monkeypatch.setattr(orchestrator, "LLMClient", Model)
    result = client.post("/agent/chat", json={"paper_id": 1, "agent_mode": "multi",
                         "message": "比较 R61 和 R77 指标"}).json()
    assert len(inputs) == 2 and "4.73%" in inputs[0] and "second" in inputs[0]
    assert not result["context_meta"].get("facts")
    assert [t["arguments"]["run_code"] for t in result["tool_trace"]] == ["R61", "R77"]
