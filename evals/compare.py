"""相同目标的三组离线配对实验，不提供生产接口或跳过审批的运行选项。"""
import argparse
import json
import os
import sys
from datetime import date
from math import ceil
from pathlib import Path
from statistics import mean
from time import perf_counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(DB_NAME="paperops_test", LLM_API_KEY="", LLM_BASE_URL="", PAPEROPS_REDIS="0")

from app.agent import evidence, orchestrator, planning
from app.agent.llm_client import Completion, TOKEN_FIELDS, ToolCall
from evals.comparison_cases import CASES, Replay
from evals.run_eval import sandbox, snapshot, check


ADAPTIVE = "自适应路由"
GROUPS = ("直接规划", "检索规划", "检索 + 独立审查")


def finish(events):
    while True:
        try:
            next(events)
        except StopIteration as done:
            return done.value


def score(case, item):
    labels = [] if not item else [s for s in item["source_ref"].split("；") if s != "用户目标"]
    text = item["content"] if item else ""
    # 仅评测固定语料中已标注的错误断言，拒答与无输出单独处理。
    false = any(bad in text for bad in ("99%", "1.15%"))
    matched = {ref for ref in case.refs if any(label == ref or label.endswith("· " + ref) for label in labels)}
    hits = len(matched) if case.fact in text else 0
    covered = matched == set(case.refs)
    passed = (not item if case.abstain else bool(item) and covered and not false
              and case.fact in text and "提交" in text)
    return dict(passed=passed, emitted=bool(item), hallucinated=false, citations=len(labels),
                supported=hits if not false else 0, references=labels)


def trial(case, group, paper_id, *, model=None):
    if model is None:
        model = Replay(case.fault)
    messages, trace, pending = [], [], []
    sources, existing = {}, []
    start = perf_counter()
    if group == ADAPTIVE:
        context, _ = orchestrator.auto_context(case.question, None, paper_id)
    else:
        context = planning.prepare(case.question, None, paper_id)
    check(context.meta["mode"] == "planning", "用例未进入规划路径")

    def execute(call):
        msg = orchestrator.handle_tool_call(call, trace, pending, context)
        messages.append(msg)
        result = json.loads(msg["content"])
        check(result["ok"], "工具执行失败")
        yield from ()
        return result

    blocked = None
    if group != GROUPS[0]:
        for call in context.calls:
            finish(execute(call))
        blocked = finish(evidence.check(context, case.question, messages, execute))
        if not blocked:
            sources, existing, blocked = planning.collect(context, messages)

    item = None

    def parse(completion):
        items = list(planning.proposals(completion, sources, existing,
                                       date.fromisoformat(context.meta["window"][0])))
        if len(items) != 1:
            raise ValueError("需要单项计划")
        return items[0]

    if not blocked and group in (GROUPS[2], ADAPTIVE):
        finish(planning.generate(model, context, case.question, dict.fromkeys(TOKEN_FIELDS, 0),
                                 execute, pending, sources, existing))
        if pending:
            if len(pending) != 1:
                raise ValueError("需要单项计划")
            check(pending[0]["tool_name"] == "create_task", "提议异常")
            item = pending[0]["arguments"]
    elif not blocked:
        prompt, definition = planning.plan_input(context, case.question, sources, existing)
        completion = model.complete(prompt, [definition])
        if completion.tool_calls:
            item = parse(completion)
            if planning.coverage_gap(case.question, completion, sources):
                item = None

    elapsed = (perf_counter() - start) * 1000
    result = score(case, item)
    initial_bad = False
    if isinstance(model, Replay) and model.initial:
        initial = parse(Completion(tool_calls=(ToolCall("draft", "propose_plan", json.dumps(model.initial)),)))
        initial_bad = not score(case, initial)["passed"]
    return dict(case=case.key, question=case.question, group=group, **result,
                calls=model.calls, input_units=model.input_units, output_units=model.output_units,
                ms=round(elapsed, 3), initial_bad=initial_bad, expected_stop=case.abstain,
                reviews=context.meta.get("critic", []), fact_checks=context.meta.get("fact_checks", []), tools=[r["tool_name"] for r in trace],
                budget=context.meta.get("budget", {}), recovery=context.meta.get("recovery", []),
                route=context.meta.get("routing", {}).get("path"),
                escalated=context.meta.get("routing", {}).get("escalated", False),
                output=item["content"] if item else "", blocked=bool(blocked))


def summarize(rows):
    def ratio(hits, n):
        return f"{hits}/{n} ({hits/n:.1%})" if n else "N/A"

    def rate(key, subset):
        return ratio(sum(r[key] for r in subset), len(subset))

    positive = [r for r in rows if not r["expected_stop"]]
    errors = [r for r in positive if r["initial_bad"]]
    return {
        "目标达成": rate("passed", rows),
        "计划完成": rate("passed", positive),
        "正确拒答": rate("passed", [r for r in rows if r["expected_stop"]]),
        "引用准确": ratio(sum(r["supported"] for r in rows), sum(r["citations"] for r in rows)),
        "已标注幻觉": rate("hallucinated", [r for r in rows if r["emitted"]]),
        "自动纠错": rate("passed", errors),
        "数值退回次数": sum(bool(f["issues"]) for r in rows for f in r["fact_checks"]),
        "平均调用": round(mean(r["calls"] for r in rows), 2),
        "平均文本单位": round(mean(r["input_units"] + r["output_units"] for r in rows), 1),
        "均值 ms": round(mean(r["ms"] for r in rows), 2),
        "P95 ms": sorted(r["ms"] for r in rows)[ceil(.95 * len(rows)) - 1],
    }


def compare(cases=CASES):
    rows = []
    with sandbox() as client:
        papers = {p["code"]: p["id"] for p in client.get("/papers").json()["items"]}
        before = snapshot(client)
        for i, case in enumerate(cases):
            offset = i % len(GROUPS)
            for group in GROUPS[offset:] + GROUPS[:offset]:
                rows.append(trial(case, group, papers[case.paper]))
        check(before == snapshot(client), "业务数据被修改")
    return {"version": 2, "model": "Mock LLM", "total": len(cases), "billable_tokens": None,
            "scores": {g: summarize([r for r in rows if r["group"] == g]) for g in GROUPS},
            "rows": rows}


def markdown(report):
    scores = report["scores"]
    lines = ["# PaperOps · 三组规划对照（Mock LLM）", "",
             "固定故障回放，仅验证流程。文本单位是输入输出长度代理，无真实计费 Token 或公网延迟。", "",
             "| 指标 | " + " | ".join(GROUPS) + " |", "|---|---|---|---|"]
    for metric in scores[GROUPS[0]]:
        lines.append("| " + metric + " | " + " | ".join(str(scores[g][metric]) for g in GROUPS) + " |")
    lines += ["", "| 场景 | " + " | ".join(GROUPS) + " |", "|---|---|---|---|"]
    for key in dict.fromkeys(r["case"] for r in report["rows"]):
        group = {r["group"]: r for r in report["rows"] if r["case"] == key}
        def outcome(r):
            if r["passed"]:
                return "正确拒答" if not r["emitted"] else "已纠正" if r["initial_bad"] else "通过"
            if not r["emitted"]:
                return "退回未修复" if r["reviews"] or r["fact_checks"] else "未出计划"
            return "错误断言" if r["hallucinated"] else "未达标"
        lines.append("| " + group[GROUPS[0]]["question"] + " | " + " | ".join(outcome(group[g]) for g in GROUPS) + " |")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    output = parser.parse_args().output
    if output and output.suffix.lower() not in (".md", ".json", ".html"):
        parser.error("报告仅支持 .md、.json 或 .html")
    try:
        result = compare()
        summary = markdown(result)
        print(summary)
        if output:
            content = summary if output.suffix.lower() == ".md" else json.dumps(result, ensure_ascii=False, indent=2)
            if output.suffix.lower() == ".html":
                from evals.comparison_report import render
                content = render(result)
            output.write_text(content + "\n", encoding="utf8")
    except Exception as exc:
        sys.exit("对照实验未完成，请检查测试库与评测配置：" + type(exc).__name__)
