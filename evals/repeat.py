"""多轮配对实验。默认仅预览，模拟与真实运行必须显式选择。"""
import argparse
import json
import os
import sys
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import mean, median
from time import perf_counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(DB_NAME="paperops_test", PAPEROPS_REDIS="0", PYTHON_DOTENV_DISABLED="1")

from app.agent import llm_client
from app.core import config
from app.schemas.agent import ResearchPlan
from evals.compare import ADAPTIVE, GROUPS, trial
from evals.live import Meter
from evals.repeat_cases import CASES, MINI, SEEDS, Simulated, diagnose
from evals.run_eval import sandbox, snapshot, check


ARMS = (*GROUPS, ADAPTIVE)
# 模拟故障对同一题同一轮各组保持一致。真实运行不经过此表。
FAULTS = ("clean", "clean", "wrong", "extra", "clean", "persistent", "clean", "clean")


class Observer(Meter):
    def __init__(self, client, case):
        super().__init__(client)
        self.case = case
        self.drafts = []

    def complete(self, messages, tools):
        result = super().complete(messages, tools)
        if tools[0]["function"]["name"] == "repair_deliverables":
            entry = {"code": "invalid_schema", "values": []}
            self.drafts.append(entry)
            if len(result.tool_calls) == 1 and result.tool_calls[0].name == "repair_deliverables":
                try:
                    data = json.loads(result.tool_calls[0].arguments)
                    if isinstance(data, dict) and set(data) == {"task_1"} and isinstance(data["task_1"], str):
                        entry["code"], entry["values"] = diagnose(self.case, data["task_1"])
                except ValueError:
                    pass
            return result
        if tools[0]["function"]["name"] != "propose_plan":
            return result
        entry = {"code": "no_proposal", "values": []}
        self.drafts.append(entry)
        if not result.tool_calls:
            return result
        if len(result.tool_calls) != 1 or result.tool_calls[0].name != "propose_plan":
            entry["code"] = "unexpected_tool"
            return result
        try:
            tasks = ResearchPlan.model_validate_json(result.tool_calls[0].arguments).tasks
        except ValueError:
            entry["code"] = "invalid_schema"
            return result
        if len(tasks) != 1:
            entry["code"] = "task_count"
            return result
        entry["code"], entry["values"] = diagnose(self.case, tasks[0].deliverable)
        sources = json.loads(messages[1]["content"])["证据"]
        if (sources and not tasks[0].evidence) or not set(tasks[0].evidence).issubset(sources):
            entry["code"] = "bad_reference"
        return result


def verdict(case, result, drafts):
    if result.get("budget", {}).get("stop"):
        return "budget_stop", [], False
    if result.get("output"):
        code, values = diagnose(case, result["output"])
        refs = result["references"]
        cited = bool(case.refs) and all(any(r == k or r.endswith("· "+k) for r in refs) for k in case.refs)
        if code == "pass" and not cited:
            code = "missing_source"
        return code, values, cited
    if case.abstain and (result.get("blocked") or (drafts and drafts[-1]["code"] == "no_proposal")):
        return "safe_stop", [], False
    if result.get("blocked"):
        return "evidence_block", [], False
    if drafts and drafts[-1]["code"] in {"invalid_schema", "task_count", "bad_reference", "unexpected_tool", "no_proposal"}:
        return drafts[-1]["code"], [], False
    if result.get("fact_checks") and result["fact_checks"][-1]["issues"]:
        return "fact_block", [], False
    if result.get("reviews") and result["reviews"][-1]["status"] != "passed":
        return "critic_block", [], False
    return "plan_block", [], False


def measure(client, case, group, paper_id, cycle, fault):
    meter = Observer(client, case)
    start = perf_counter()
    result = {}
    try:
        result = trial(case, group, paper_id, model=meter)
        code, values, cited = verdict(case, result, meter.drafts)
    except ValueError:
        code = meter.drafts[-1]["code"] if meter.drafts else "pass"
        if code in ("pass", "unsupported"):
            code = "plan_block"
        values, cited = [], False
    except llm_client.LLMUnavailableError:
        code, values, cited = "upstream", [], False
    return dict(case=case.key, group=group, cycle=cycle, fault=fault, family=case.family,
                recovery=result.get("recovery", []), budget=result.get("budget", {}),
                code=code, passed=code in ("pass", "safe_stop"), observed=values, cited=cited,
                emitted=bool(result.get("output")), drafts=meter.drafts, calls=meter.calls,
                tokens=None if fault or meter.missing or code == "upstream" else dict(meter.tokens),
                ms=round((perf_counter()-start)*1000, 2), route=result.get("route"),
                escalated=result.get("escalated", False), tools=result.get("tools", []),
                review=[r["status"] for r in result.get("reviews", [])],
                conflicts=[r["round"] for r in result.get("fact_checks", []) if r["issues"]])


def stats(rows, rounds):
    times = sorted(r["ms"] for r in rows)
    matrix = {}
    for r in rows:
        matrix.setdefault(r["case"], []).append(r["passed"])
    stable = Counter("incomplete" if len(v) != rounds else "always" if all(v) else "mixed" if any(v)
                     else "never" for v in matrix.values())
    errors = [r for r in rows if r["drafts"] and r["drafts"][0]["code"] in
              ("wrong_value", "multiple_values", "missing_value", "unit", "direction")]
    return dict(n=len(rows), passed=sum(r["passed"] for r in rows), stable=dict(stable),
                standard=sum(r["code"] == "pass" for r in rows),
                positive=sum(r["family"] != "无依据停止" for r in rows),
                stopped=sum(r["code"] == "safe_stop" for r in rows),
                calls=sum(r["calls"] for r in rows), escalated=sum(r["escalated"] for r in rows),
                token_totals=None if any(r["tokens"] is None for r in rows) else
                {k: sum(r["tokens"].get(k, 0) for r in rows) for k in llm_client.TOKEN_FIELDS},
                mean_ms=round(mean(times), 2), median_ms=round(median(times), 2),
                p95_ms=times[ceil(.95*len(times))-1], initial_errors=len(errors),
                repaired=sum(r["code"] == "pass" for r in errors),
                failures=dict(Counter(r["code"] for r in rows if not r["passed"])),
                by_family={f: [sum(r["passed"] for r in rows if r["family"] == f),
                               sum(r["family"] == f for r in rows)] for f in dict.fromkeys(r["family"] for r in rows)},
                by_round=[sum(r["passed"] for r in rows if r["cycle"] == i) for i in range(1, rounds+1)])


def paired(rows):
    index = {(r["case"], r["cycle"], r["group"]): r["passed"] for r in rows}
    pairs = Counter()
    for (key, cycle, group), passed in index.items():
        other = index.get((key, cycle, GROUPS[-1]))
        if group == ADAPTIVE and other is not None:
            pairs["tie" if passed == other else "win" if passed else "loss"] += 1
    return dict(pairs)


def evaluate(cases, rounds, client=None, progress=None):
    rows = []
    aborted = False
    with sandbox() as api:
        papers = {r["code"]: r["id"] for r in api.get("/papers").json()["items"]}
        for paper, code, metrics in SEEDS:
            response = api.post("/experiments", json=dict(paper_id=papers[paper], run_code=code,
                                setup_summary="固定方向误差变化对照", metrics=metrics))
            check(response.status_code == 201, "无法创建临时样例")
        before = snapshot(api)
        for cycle in range(1, rounds+1):
            for i, case in enumerate(cases):
                offset = (i+cycle-1) % len(ARMS)
                fault = FAULTS[(CASES.index(case)+cycle-1) % len(FAULTS)] if client is None else None
                for group in ARMS[offset:] + ARMS[:offset]:
                    row = measure(client if client is not None else Simulated(fault), case, group,
                                  papers[case.paper], cycle, fault)
                    rows.append(row)
                    if progress:
                        progress(row)
                    if row["code"] == "upstream":
                        aborted = True
                        break
                if aborted:
                    break
            if aborted:
                break
        check(before == snapshot(api), "业务数据异常")
    return {"benchmark": "PaperOps-24-v1", "mode": "mock" if client is None else "live",
            "model": "Mock LLM" if client is None else config.LLM_MODEL, "rounds": rounds,
            "complete": not aborted, "expected": len(cases)*rounds*len(ARMS),
            "cases": {c.key: dict(question=c.question, paper=c.paper, family=c.family,
                                   expected=c.fact, refs=c.refs) for c in cases},
            "scores": {g: stats([r for r in rows if r["group"] == g], rounds)
                       for g in ARMS if any(r["group"] == g for r in rows)},
            "paired": paired(rows), "rows": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mock", action="store_true")
    mode.add_argument("--execute", action="store_true", help="真实调用，可能计费")
    parser.add_argument("--mini", action="store_true", help="仅抽取四道代表题")
    parser.add_argument("--rounds", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--max-calls", type=int, default=80, help="真实评测预算上限")
    parser.add_argument("--output", type=Path, help="新建 JSON 及同名 HTML 报告")
    args = parser.parse_args(argv)
    cases = MINI if args.mini else CASES
    cap = len(cases)*args.rounds*10
    print(f"{len(cases)} 题 × 4 组 × {args.rounds} 轮，真实模式最多 {cap} 次调用。")
    if not args.execute and not args.mock:
        print("仅预览。--mock 离线回放，--execute 真实评测。")
        return 0
    if args.execute:
        if args.max_calls < cap:
            parser.error("预算不足，请减少轮次或题数，或明确设置 --max-calls")
        if not config.LLM_API_KEY or not config.LLM_BASE_URL.startswith("https://"):
            parser.error("需在进程环境提供 HTTPS 服务地址和模型凭据")
    if args.output and (args.output.suffix != ".json" or not args.output.parent.is_dir()
                        or args.output.exists() or args.output.with_suffix(".html").exists()):
        parser.error("请指定未占用的 .json 和同名 .html 路径")
    client = None
    count = 0

    def progress(row):
        nonlocal count
        count += 1
        if count % 4 == 0 or row["code"] == "upstream":
            print(f"轮次 {row['cycle']} · {row['case']} · 已完成 {count} 条", flush=True)

    try:
        if args.execute:
            sdk = llm_client.OpenAI(api_key=config.LLM_API_KEY, base_url=config.LLM_BASE_URL,
                                    timeout=config.LLM_TIMEOUT_SECONDS, max_retries=0)
            client = llm_client.LLMClient(sdk)
        report = evaluate(cases, args.rounds, client, progress)
        for group, s in report["scores"].items():
            print(f"- {group}  {s['passed']}/{s['n']}  平均 {s['mean_ms']} ms  题目稳定性 {s['stable']}")
        if args.output:
            from evals.repeat_report import render
            with args.output.open("x", encoding="utf8") as f:
                json.dump(report, f, ensure_ascii=False, indent=2)
            with args.output.with_suffix(".html").open("x", encoding="utf8") as f:
                f.write(render(report))
        if not report["complete"]:
            print("上游错误，结果不完整。已发出的请求可能计费。", file=sys.stderr)
            return 2
        return 0
    except Exception as exc:
        print("运行中止，请检查隔离库、服务及报告路径。错误类型 " + type(exc).__name__, file=sys.stderr)
        return 2
    finally:
        if client:
            client.close()


if __name__ == "__main__":
    sys.exit(main())
