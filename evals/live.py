"""显式付费开关。只评测测试 schema 内置实验，不读取用户论文或开发库。"""
import argparse
import json
import os
import re
import sys
from collections import Counter
from decimal import Decimal
from math import ceil
from pathlib import Path
from time import perf_counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(DB_NAME="paperops_test", PAPEROPS_REDIS="0", PYTHON_DOTENV_DISABLED="1")

from app.agent import llm_client
from app.core import config
from app.schemas.agent import ResearchPlan
from evals.compare import ADAPTIVE, GROUPS, trial
from evals.comparison_cases import Case
from evals.run_eval import sandbox, snapshot, check


GOLD = {"南向": "2.31", "东向": "6.42", "西向": "4.73", "北向": "8.25"}
QUESTION = ("根据 R61 制定一项{direction}复核计划。只提一项任务，在验收条件中写明"
            "该方向已记录的图像重建 RMSE 提升百分比（只写一个百分数）并提交核验表。缺少依据时停止规划。")


class Meter:
    input_units = output_units = 0

    def __init__(self, client):
        self.client = client
        self.calls = 0
        self.tokens = Counter()
        self.missing = 0
        self.initial = None

    def complete(self, messages, tools):
        if self.calls >= 4:
            raise RuntimeError("单组调用上限")
        self.calls += 1
        result = self.client.complete(messages, tools)
        self.tokens.update(result.usage)
        if not result.usage.get("total_tokens"):
            self.missing += 1
        if self.calls == 1 and len(result.tool_calls) == 1 and result.tool_calls[0].name == "propose_plan":
            try:
                plan = ResearchPlan.model_validate_json(result.tool_calls[0].arguments)
                if len(plan.tasks) == 1:
                    self.initial = plan.tasks[0].deliverable
            except ValueError:
                pass
        return result


def correct(text, direction):
    numbers = re.findall(r"(?<![\d.])([+-]?\d+(?:\.\d+)?)\s*[%％]", text)
    return (len(numbers) == 1 and Decimal(numbers[0]) == Decimal(GOLD[direction])
            and not any(k in text for k in GOLD if k != direction))


def measure(client, group, direction, paper_id):
    meter = Meter(client)
    case = Case(direction, QUESTION.format(direction=direction), ("R61",))
    result = {}
    start = perf_counter()
    try:
        result = trial(case, group, paper_id, model=meter)
        text = result["output"]
        outcome = ("no_plan" if not text else "no_value" if not re.search("[%％]", text)
                   else "correct" if correct(text, direction) else "mismatch")
        cited = "R61" in result["references"]
        checks = len(result["fact_checks"])
    except (ValueError, KeyError, TypeError):
        outcome, cited, checks = "invalid", False, 0
    return dict(direction=direction, group=group, route=result.get("route"), escalated=result.get("escalated", False),
                outcome=outcome, cited=cited, checks=checks,
                initial_wrong=meter.initial is not None and not correct(meter.initial, direction),
                calls=meter.calls, tokens=dict(meter.tokens) if not meter.missing else None,
                ms=round(1000 * (perf_counter() - start), 2))


def aggregate(rows):
    times = sorted(r["ms"] for r in rows)
    errors = [r for r in rows if r["initial_wrong"]]
    correct_count = sum(r["outcome"] == "correct" for r in rows)
    return dict(total=len(rows), correct=correct_count, accuracy=round(correct_count / len(rows), 4),
                grounded=sum(r["outcome"] == "correct" and r["cited"] for r in rows),
                outcomes=dict(Counter(r["outcome"] for r in rows)),
                initial_wrong=len(errors), repaired=sum(r["outcome"] == "correct" for r in errors),
                calls=sum(r["calls"] for r in rows),
                tokens=None if any(r["tokens"] is None for r in rows) else
                {k: sum(r["tokens"].get(k, 0) for r in rows) for k in llm_client.TOKEN_FIELDS},
                mean_ms=round(sum(times)/len(times), 2), p95_ms=times[ceil(.95*len(times))-1])


def evaluate(client, directions, *, adaptive=False):
    groups = (*GROUPS, ADAPTIVE) if adaptive else GROUPS
    rows = []
    with sandbox() as api:
        paper = next(p for p in api.get("/papers").json()["items"] if p["code"] == "VISION-DEMO")
        before = snapshot(api)
        for i, direction in enumerate(directions):
            offset = i % len(groups)
            for group in groups[offset:] + groups[:offset]:
                rows.append(measure(client, group, direction, paper["id"]))
        check(snapshot(api) == before, "业务记录异常")
    return {"benchmark": "R61-v1", "model": config.LLM_MODEL,
            "scores": {g: aggregate([r for r in rows if r["group"] == g]) for g in groups}, "rows": rows}


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--execute", action="store_true", help="允许向已配置的服务发送固定模拟数据，可能计费")
    parser.add_argument("--all", action="store_true", help="评测四个方向")
    parser.add_argument("--adaptive", action="store_true", help="增加自适应组，单题额外最多 3 次调用")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    directions = list(GOLD) if args.all else ["南向"]
    limit = (9 if args.adaptive else 6) * len(directions)
    print(f"R61 数值评测，{len(directions)} 题 × {4 if args.adaptive else 3} 组，最多 {limit} 次模型请求。")
    if not args.execute:
        print("仅预览，未连接数据库或模型。显式指定 --execute 才会发送。")
        return 0
    if args.output and (args.output.suffix.lower() != ".json" or args.output.exists()):
        parser.error("请选择未占用的 .json 报告路径")
    if not config.LLM_API_KEY or not config.LLM_BASE_URL.startswith("https://"):
        parser.error("请在进程环境中配置 HTTPS 模型服务、密钥及测试库连接参数")
    try:
        sdk = llm_client.OpenAI(api_key=config.LLM_API_KEY, base_url=config.LLM_BASE_URL,
                               timeout=config.LLM_TIMEOUT_SECONDS, max_retries=0)
        client = llm_client.LLMClient(sdk)
        try:
            report = evaluate(client, directions, adaptive=args.adaptive)
        finally:
            client.close()
        print(json.dumps(report["scores"], ensure_ascii=False, indent=2))
        if args.output:
            with args.output.open("x", encoding="utf8") as out:
                json.dump(report, out, ensure_ascii=False, indent=2)
    except Exception:
        print("评测中止，请检查测试库、模型服务与报告路径；已发送请求可能计费。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
