"""由用户目标形成规划工具的 JSON Schema，并在服务端重复校验。"""
import json
import re
from dataclasses import replace
from unicodedata import normalize

from app.agent.llm_client import ToolCall
from app.schemas.agent import ResearchPlan


NUMBERS = dict(zip("零一二三四五六七八九十", range(11)), 两=2)
COUNT = r"(最多|至多|不超过|至少|不少于)?\s*(\d+|[零一二两三四五六七八九十]+)\s*(?:项|条|个)"
PERCENT = re.compile(r"(?<![\d.])[+-]?\d+(?:\.\d+)?\s*%")
REPEATED = re.compile(r"(?<![\d.])([+-]?\d+(?:\.\d+)?[%％])(?:\s*[（(]\s*\1\s*[）)]|(?:\s*[,，、]\s*|\s+)\1(?!\d))")


def constraints(question):
    text = normalize("NFKC", question)
    lo, hi = 1, 5
    # “一项计划，拆成三条任务”按更具体的任务数执行。
    numbers = re.findall(COUNT + r"\s*(?:子|复核|排查|实验|科研)?任务", text)
    if not numbers:
        numbers = re.findall(COUNT + r"(?:[东西南北]向)?(?:显著性|样本量)?(?:复核|验证|实验|工作|科研)?计划", text)
    span = re.search(r"(\d+|[一二两三四五六七八九十])\s*[至到~–-]\s*(\d+|[一二两三四五六七八九十])\s*[项条个](?:子)?任务", text)
    if span:
        numbers = [("至少", span[1]), ("最多", span[2])]
    for qualifier, numeral in numbers:
        if numeral.isdecimal():
            n = int(numeral) if len(numeral) <= 4 else 6
        else:
            n = NUMBERS.get(numeral, 6)
        if qualifier not in ("最多", "至多", "不超过"):
            lo = max(lo, n)
        if qualifier not in ("至少", "不少于"):
            hi = min(hi, n)
    if "单项任务" in text or "单项复核计划" in text:
        hi = min(hi, 1)
    if lo > hi:
        return {"error": "任务数要求冲突或超出范围，请明确每次 1 至 5 项任务。"}
    unit = ""
    if re.search("百分数|百分比|提升率|改善率", text) and (
            re.search("只写一个百分|一个百分|唯一百分|仅写一个百分", text) or hi == 1):
        unit = "%"
    elif "分数" in text and "次数" in text:
        unit = "ratio"
    elif "小时" in text and "时长" in text:
        unit = "h"
    return {"min": lo, "max": hi, "unit": unit}


def instruction(spec):
    if "error" in spec:
        return spec["error"]
    lo, hi = spec["min"], spec["max"]
    quantity = f"恰好 {lo} 项" if lo == hi else f"{lo} 至 {hi} 项"
    unit = {"%": "验收条件只写一个百分数，不重复、不列其他方向。",
            "ratio": "验收条件仅用一个分数表示次数比。", "h": "验收条件用一个小时数表示时长。", "": ""}
    return f"任务数组必须包含{quantity}任务。" + unit[spec["unit"]]


def tool(spec, sources):
    schema = ResearchPlan.model_json_schema()
    schema["properties"]["tasks"].update(minItems=spec["min"], maxItems=spec["max"])
    task = schema["$defs"]["PlannedTask"]["properties"]
    refs = task["evidence"]
    refs.pop("default", None)
    if sources:
        refs.update(minItems=1, uniqueItems=True)
        refs["items"]["enum"] = list(sources)
        schema["$defs"]["PlannedTask"]["required"].append("evidence")
    else:
        refs["maxItems"] = 0
    task["deliverable"]["description"] = instruction(spec)
    if spec["unit"] == "%":
        task["deliverable"]["pattern"] = r"^[^%％]*[0-9０-９]\s*[%％][^%％]*$"
    return {"type": "function", "function": {"name": "propose_plan",
            "description": "提出有序、可验收的任务清单", "parameters": schema}}


def validate_count(spec, tasks):
    if not spec["min"] <= len(tasks) <= spec["max"]:
        raise FormatError(f"收到 {len(tasks)} 项。{instruction(spec)}合并或拆分相关工作，保留全部证据与交付要求。")


class FormatError(ValueError):
    pass


def normalize_result(result, spec):
    if len(result.tool_calls) != 1 or result.tool_calls[0].name != "propose_plan":
        raise FormatError("请只提交一次完整的任务数组。")
    call = result.tool_calls[0]
    raw = call.arguments.strip()
    raw = re.sub(r"^```(?:json)?\s*(.*?)\s*```$", r"\1", raw, flags=re.S | re.I)
    model = ResearchPlan.model_validate_json(raw)
    validate_count(spec, model.tasks)
    changes = []
    if spec["unit"] == "%":
        for task in model.tasks:
            # 仅消除连续、逐字相同的重复值，不猜测应保留哪个指标。
            clean = REPEATED.sub(r"\1", task.deliverable)
            if clean != task.deliverable:
                task.deliverable = clean
                changes.append("已合并相邻重复百分数")
    if raw != call.arguments.strip():
        changes.append("已移除格式围栏")
    return replace(result, tool_calls=(replace(call, arguments=model.model_dump_json()),)), changes


def invalid_fields(spec, tasks):
    pattern = {"%": PERCENT, "h": re.compile(r"\d+(?:\.\d+)?\s*(?:小时|h\b)", re.I),
               "ratio": re.compile(r"\d+\s*/\s*\d+")}.get(spec["unit"])
    return [i for i, task in enumerate(tasks)
            if pattern and len(pattern.findall(normalize("NFKC", task["deliverable"]))) != 1]


def patch_tool(indices):
    fields = {f"task_{i+1}": {"type": "string", "minLength": 1, "maxLength": 500} for i in indices}
    return {"type": "function", "function": {"name": "repair_deliverables",
            "description": "只返回指定序号的完整验收条件，按已排序草案编号",
            "parameters": {"type": "object", "properties": fields, "required": list(fields),
                           "additionalProperties": False}}}


def apply_patch(result, draft, indices):
    if len(result.tool_calls) != 1 or result.tool_calls[0].name != "repair_deliverables":
        raise FormatError("验收条件修复响应无效。")
    data = json.loads(result.tool_calls[0].arguments)
    if not isinstance(data, dict) or set(data) != {f"task_{i+1}" for i in indices}:
        raise FormatError("修复超出指定字段范围。")
    plan = ResearchPlan.model_validate(draft)
    for i in indices:
        value = data[f"task_{i+1}"]
        if not isinstance(value, str):
            raise FormatError("验收条件须为文本。")
        plan.tasks[i].deliverable = value
    call = ToolCall("repaired", "propose_plan", plan.model_dump_json())
    return replace(result, tool_calls=(call,))
