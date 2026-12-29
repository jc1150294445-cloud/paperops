"""本地 stdio MCP，启动时绑定一个项目。仅在已初始化的数据库上读取。"""
import argparse
import asyncio
import json
import logging
import os
import re

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from pydantic import Field, ValidationError

from app.agent import tools
from app.agent.context import Context
from app.schemas.agent import ToolArguments
from app.schemas.document import NonBlankText
from app.services import access, auth_service, is_int32


class EvidenceRequest(ToolArguments):
    question: NonBlankText = Field(max_length=500)


READERS = ("get_paper", "list_paper_docs", "search_paper_docs", "read_document_section",
           "list_experiments", "list_tasks")


def definitions():
    hints = types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    for name in READERS:
        tool = tools.READ_TOOLS[name]
        schema = tool.schema.model_json_schema()
        schema["properties"].pop("paper_id", None)
        if "required" in schema:
            schema["required"] = [key for key in schema["required"] if key != "paper_id"]
        yield types.Tool(name=name, description=tool.description + "（仅当前项目）",
                         inputSchema=schema, annotations=hints)
    yield types.Tool(name="research_evidence", description="按问题提取原文和实验或任务证据；不调用模型，不写入。",
                     inputSchema=EvidenceRequest.model_json_schema(), annotations=hints)


def read(context, name, args):
    if name not in READERS or "paper_id" in args:
        raise tools.ToolInputError("不支持该操作或范围")
    _, normalized = context.scope(name, json.dumps(args, allow_nan=False))
    for value in normalized.values():
        if type(value) is int and not is_int32(value):
            raise tools.ToolInputError("参数越界")
    rows = tools.execute_read(name, normalized)
    if rows is None:
        raise tools.ToolInputError("未找到记录")
    if isinstance(rows, list):
        if any(row.get("paper_id") != context.paper_id for row in rows):
            raise tools.ToolInputError("范围不符")
        return {"items": rows[:50], "total": len(rows)}
    return rows


def execute(paper_id, name, args):
    if name != "research_evidence":
        context = Context.read_scope(paper_id, READERS)
        return read(context, name, args)
    question = EvidenceRequest.model_validate(args).question
    context = Context(question, None, paper_id)
    if context.write_requested:
        raise tools.ToolInputError("写入需要工作台审批")
    if not context.calls and context.meta["mode"] == "sql" and re.search("实验记录|全部实验|有哪些实验", question):
        context.prefetch("list_experiments", {})
    results = []
    for call in context.calls:
        params = json.loads(call.arguments)
        params.pop("paper_id", None)
        results.append({"tool": call.name, "filters": params, **read(context, call.name, params)})
    return {"plan": context.plan(), "evidence": results}


def authorized_read(paper_id, name, arguments):
    user = auth_service.authenticate(os.environ.get("PAPEROPS_MCP_TOKEN"))
    if user is None:
        raise tools.ToolInputError("请登录")
    token = access.current.set(user)
    try:
        access.require(paper_id)
        return execute(paper_id, name, arguments)
    finally:
        access.current.reset(token)


def build_server(paper_id):
    if not is_int32(paper_id) or paper_id < 1:
        raise ValueError("无效项目编号")
    server = Server("paperops")

    @server.list_tools()
    async def list_tools():
        return list(definitions())

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        try:
            data = await asyncio.to_thread(authorized_read, paper_id, name, arguments)
            text = json.dumps(data, ensure_ascii=False, allow_nan=False)
            if len(text) > 60000:
                raise tools.ToolInputError("范围过大")
            return [types.TextContent(type="text", text=text)]
        except (ValidationError, ValueError, tools.ToolInputError):
            error = "请核对查询范围和参数。仅支持当前项目只读查询，写入请到工作台审批。"
        except Exception:
            error = "读取失败，请检查本地服务与数据库。"
        return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=error)])

    return server


async def serve(paper_id):
    server = build_server(paper_id)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--paper-id", required=True, type=int)
    logging.disable(logging.CRITICAL)
    asyncio.run(serve(parser.parse_args().paper_id))
