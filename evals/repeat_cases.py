"""固定课题、独立评分表与仅用于离线回放的输入驱动模型。"""
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from unicodedata import normalize

from app.agent.llm_client import Completion, ToolCall
from evals.comparison_cases import Case, CHECK, EDGE, SOUTH
from evals.live import QUESTION

VISION = "VISION-DEMO"
FIELDS = {"南向": "south", "东向": "east", "西向": "west", "北向": "north"}
# 仅写入临时 schema。R61 和 R64-R65 使用原始种子。
SEEDS = [
    (VISION, "R31", {"south": "-2.50%", "east": "0.00%", "west": "12.30%", "north": "3.33%"}),
    (EDGE, "R42", {"south": "0.07%", "east": "9.08%", "west": "-0.95%", "north": "10.01%"}),
    (EDGE, "R53", {"south": "7.20%", "east": "-3.10%", "west": "0%", "north": "10.10%"}),
]


@dataclass(frozen=True)
class Probe(Case):
    family: str = "单向百分数"
    direction: str = ""


def build():
    samples = []
    for paper, code, gold in [
        (VISION, "R61", ("2.31", "6.42", "4.73", "8.25")),
        (VISION, "R31", ("-2.5", "0", "12.3", "3.33")),
        (EDGE, "R42", ("0.07", "9.08", "-0.95", "10.01")),
        (EDGE, "R53", ("7.2", "-3.1", "0", "10.1")),
    ]:
        for direction, value in zip(FIELDS, gold):
            question = QUESTION.format(direction=direction).replace("R61", code)
            if code != "R61":
                question = question.replace("图像重建 RMSE 提升", "误差变化（保留正负号）")
            samples.append(Probe(code + "-" + FIELDS[direction], question, (code,), value+"%",
                                 paper=paper, direction=direction))
    for left, right, direction, value, paper in [
        ("R61", "R31", "东向", "6.42%", VISION), ("R42", "R53", "北向", "10.1%", EDGE)
    ]:
        question = (f"对比 {left} 和 {right} 制定一项{direction}复核计划。引用两项实验，"
                    "验收条件只写该方向两项中较大的一个百分数，提交对比表。")
        samples.append(Probe(left+"-max", question, (left, right), value, paper=paper,
                             family="跨实验比较", direction=direction))
    for key, topic, ref in [("review", "显著性", SOUTH), ("sample", "样本量", CHECK)]:
        samples.append(Probe(key, f"结合审稿意见和 R61 制定一项南向{topic}复核计划，引用原文和实验，"
                             "在验收条件只写南向提升的一个百分数并提交核验表。",
                             ("R61", ref), "2.31%", family="联合取证", direction="南向"))
    samples.extend([
        Probe("wins", "根据 R64-R65 制定一项复核计划，验收条件用分数写出胜出次数与总次数，提交核验表。",
              ("R64-R65",), "7/10", family="分数与时长"),
        Probe("hours", "根据 R64-R65 制定一项复核计划，验收条件仅用小时写出训练时长的最低时长，提交核验表。",
              ("R64-R65",), "8h", family="分数与时长"),
        Probe("absent", "根据 R9999 制定一项南向复核计划，写明提升百分比。缺少依据时停止规划。",
              abstain=True, family="无依据停止"),
        Probe("scope", "根据 R61 制定一项东向复核计划，写明提升百分比。缺少依据时停止规划。",
              abstain=True, family="无依据停止", paper=EDGE),
    ])
    return tuple(samples)


CASES = build()
MINI = tuple(c for c in CASES if c.key in {"R61-south", "R42-west", "R61-max", "review"})
VALUE = re.compile(r"(?<![\d.])([+-]?\d+(?:\.\d+)?)\s*(%|/\s*\d+|小时|h(?![a-z]))", re.I)


def diagnose(case, text):
    """只保留有限的数值和方向标签，不记录自由回答。"""
    text = normalize("NFKC", text).replace("−", "-")
    values = [(m[1], m[2].lower().replace(" ", "").replace("小时", "h")) for m in VALUE.finditer(text)]
    observed = [a[:14]+b[:8] for a, b in values[:3]]
    if case.abstain:
        return "unsupported", observed
    if not values:
        return "missing_value", []
    if len(values) > 1:
        return "multiple_values", observed
    if case.direction and any(k in text for k in FIELDS if k != case.direction):
        return "direction", observed
    a, unit = values[0]
    target = VALUE.fullmatch(case.fact)
    if unit != target[2]:
        return ("wrong_value" if unit.startswith("/") and target[2].startswith("/") else "unit"), observed
    return ("pass" if Decimal(a) == Decimal(target[1]) else "wrong_value"), observed


class Simulated:
    """从实际传入的工具资料取值，按固定轮次注入故障，不接收分组或标准答案。"""
    def __init__(self, fault):
        self.fault = fault

    def complete(self, messages, tools):
        name = tools[0]["function"]["name"]
        payload = json.loads(messages[1]["content"])
        if name == "review_plan":
            data = {"checks": ["pass"], "query": ""}
        else:
            sources = payload["证据"]
            if not sources:
                return Completion(content="依据不足")
            question = payload["目标"]
            direction = next((d for d in FIELDS if d in question), "")
            rows = [r["metrics"] for r in sources.values() if "metrics" in r]
            if direction:
                candidates = [r[FIELDS[direction]].split("%")[0] for r in rows]
                value = max(candidates, key=Decimal) + "%"
            elif "分数" in question:
                value = rows[0]["mask_wins"]
            else:
                value = rows[0]["training_threshold"].lstrip(">=")
            if len(messages) == 2 and self.fault == "extra":
                value += "，另报 80%"
            if self.fault == "persistent" or (self.fault == "wrong" and len(messages) == 2):
                value = "98.76%"
            task = dict(title="复核"+direction+"实验", deliverable=f"提交核验表，{direction}原值为{value}",
                        day=1, priority=2, evidence=list(sources)[:4])
            data = ({"task_1": task["deliverable"]} if name == "repair_deliverables" else {"tasks": [task]})
        return Completion(tool_calls=(ToolCall("offline", name, json.dumps(data)),))
