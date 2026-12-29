from datetime import date
from time import perf_counter

from pydantic import ValidationError

from app.schemas.agent import LiteratureQuery
from app.services import literature_service


def discover(client, question, usage, trace):
    # 单次授权，只给模型当前问题与一个只读工具，不注入会话、文稿、实验或其他工具。
    tool = {"type": "function", "function": {
        "name": "search_literature", "description": "按英文主题关键词检索 Crossref 题录",
        "parameters": LiteratureQuery.model_json_schema(),
    }}
    completion = client.complete([
        {"role": "system", "content": f"当前年份 {date.today().year}。仅调用一次 search_literature，"
         "将研究方向提炼成简短英文关键词，按用户要求设置起始年份与篇数（最多10）。"
         "禁止把个人信息、密钥、原文或网址放入关键词。无明确主题时不要调用。"},
        {"role": "user", "content": question},
    ], [tool])
    for key in usage:
        usage[key] += completion.usage.get(key, 0)
    calls = completion.tool_calls
    if len(calls) != 1 or calls[0].name != "search_literature":
        return "未发起检索。请说明研究方向，或选择直接搜关键词。"
    try:
        args = LiteratureQuery.model_validate_json(calls[0].arguments).model_dump()
    except ValidationError:
        return "检索参数无效，未联网。请简化问题或直接搜关键词。"
    progress = {"tool_name": "search_literature", "label": "正在查询 Crossref 公开题录"}
    yield "tool_start", progress
    start = perf_counter()
    try:
        items = literature_service.search_literature(**args)
        summary = {"count": len(items), "sources": items}
        answer = (f"「{args['query']}」找到 {len(items)} 条候选文献。勾选后可下载开放全文并加入当前论文知识库。"
                  if items else f"「{args['query']}」未找到可核验的题录，请换用更宽泛的关键词。")
    except literature_service.LiteratureUnavailable:
        summary = {"ok": False, "error": "Crossref 暂时不可用，请稍后重试。"}
        answer = summary["error"]
    elapsed = round((perf_counter() - start) * 1000, 2)
    trace.append({"tool_name": progress["tool_name"], "arguments": args,
                  "result_summary": summary, "duration_ms": elapsed})
    yield "tool_result", {**progress, "ok": summary.get("ok", True),
                          "result_summary": summary, "duration_ms": elapsed}
    return answer
