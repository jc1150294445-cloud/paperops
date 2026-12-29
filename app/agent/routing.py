"""自动模式按问题范围分流，取得证据后再校验是否适合单项规划。"""
import json
import re
from unicodedata import normalize

from app.agent import facts
from app.agent.context import RUN


MISSING = "未找到唯一可核对的方向百分数，请检查实验记录和指标单位。"
COMPLEX = re.compile("分析|解释|为何|为什么|原因|归因|建议|风险|依赖|显著|推断|证明|结论|审稿|原文|文献|草稿|预测|拆解|分解|排期|多项|阶段|独立审查|批量|删除|因果|推理|多步|推导|多个|分配|写入|论证|评估|证明|置信|是否可靠")


def choose(context, question):
    mode = context.meta["mode"]
    codes = set(RUN.findall(question.upper()))
    directions = [k for k in facts.DIRECTIONS if k in question]
    simple = context.paper_id is not None and not COMPLEX.search(question)
    if mode == "planning":
        if (simple and context.meta["contract"].get("max") == 1 and len(codes) == len(directions) == 1
                and re.search("核对|复核|核验", question)
                and re.search("百分|提升率|改善率", question)
                and not re.search("对比|比较|跨|修改|新增实验|目标值|阈值|提升到", question)
                and all(c.name in ("list_tasks", "list_experiments") for c in context.calls)):
            return {"path": "focused", "direction": directions[0], "label": "单项指标复核",
                    "reason": "单个实验、单个方向，核对原值与引用。遇到冲突时升级审查。"}
        return {"path": "reviewed", "label": "完整计划审查", "reason": "保留独立审查和人工确认。"}
    if (simple and (context.calls or context.facts) and not context.write_requested and mode in ("sql", "reuse") and 1 <= len(codes) <= 5
            and all(c.name == "list_experiments" for c in context.calls)
            and re.search("指标|数值|提升|结果|对比|比较|多少|实验数据", question)
            and not re.search("排名|最大|最小|最好|最差|差值|相差|平均|计算|总结|趋势|哪个|是否|优劣|任务|基线|翻译|设置|配置", question)):
        return {"path": "lookup", "label": "实验原值查询", "directions": directions,
                "reason": "按实验编号并列展示已记录的指标，不调用模型。"}
    return None


def lookup(context, messages):
    calls = {c.id for c in context.calls}
    rows = [context.facts] if context.facts and not calls else []
    for msg in messages:
        if msg.get("tool_call_id") in calls:
            data = json.loads(msg["content"])["data"]
            if len(data) != 1:
                return "实验记录不唯一，请明确实验编号后重试。"
            rows.extend(data)
    labels = {v: k for k, v in facts.DIRECTIONS.items()}
    directions = context.meta["routing"]["directions"]
    lines = []
    for row in rows:
        metrics = row["metrics"]
        if directions:
            metrics = {d: metrics.get(facts.DIRECTIONS[d], metrics.get(d, "暂无记录")) for d in directions}
        values = "，".join(f"{labels.get(k, k)} {v}" for k, v in metrics.items())
        lines.append(row["run_code"] + "：" + (values or "暂无指标"))
    return "\n".join(lines) or "未找到实验记录。"


def focus(context, sources):
    route = context.meta.get("routing", {})
    if route.get("path") != "focused":
        return None
    if len(sources) != 1:
        return {}
    key, row = next(iter(sources.items()))
    field = facts.DIRECTIONS[route["direction"]]
    raw = row.get("metrics", {}).get(field)
    if not isinstance(raw, str) or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?\s*%(?:\s*\(ns\))?", normalize("NFKC", raw.strip()), re.I):
        return {}
    return {key: {"run_code": row["run_code"], "metrics": {field: raw}}}


def check_target(task, direction, focused):
    text = normalize("NFKC", task["deliverable"])
    numbers = [m for m in facts.NUMBER.finditer(text) if m[2] == "%"]
    expected = next(iter(facts.metrics(next(iter(focused.values()))["metrics"])))[1]
    combined = task["title"] + text
    return (len(numbers) == 1 and facts.value(numbers[0]) == expected
            and direction in combined and not any(k in combined for k in facts.DIRECTIONS if k != direction)
            and bool(re.search("提交|交付|输出|生成|附上|提供|完成|核验表|报告", text)))
