"""预先声明验收依据和注入故障。模型只接收故障类型，不接收评分答案或组别。"""
import json
import re
from dataclasses import dataclass

from app.agent.llm_client import Completion, ToolCall


@dataclass(frozen=True)
class Case:
    key: str
    question: str
    refs: tuple = ()
    fact: str = ""
    fault: str = ""
    abstain: bool = False
    paper: str = "VISION-DEMO"


SOUTH = "审稿意见 1：R61 南向显著性 #1"
CHECK = "补充实验与验证建议 #2"
HARDWARE = "硬件验证：模拟设备模型执行 #1"
BASELINE = "预测性能与基线对照 #2"
EDGE = "EDGE-DEMO"
CASES = (
    Case("plain", "制定下周排期计划"),
    Case("vague", "制定本周复核计划", fault="vague"),
    Case("sql", "根据 R61 制定下周复核计划", ("R61",), "2.31%"),
    Case("conflict", "根据 R61 制定南向验证计划", ("R61",), "2.31%", "conflict"),
    Case("gating", "结合 R64-R65 制定缺测验证计划", ("R64-R65",), "7/10"),
    Case("review", "根据审稿意见制定显著性复核计划", (SOUTH,), "未达到统计显著"),
    Case("samples", "根据审稿意见制定样本量复核计划", (CHECK,), "样本量"),
    Case("hybrid", "结合审稿意见和 R61 制定显著性复核计划", ("R61", SOUTH), "2.31%", "conflict"),
    Case("hardware", "结合草稿制定硬件复核计划", (HARDWARE,), "SIM_CPU", paper=EDGE),
    Case("baseline", "根据草稿中“PyTorch”制定计划", (BASELINE,), "PyTorch", "vague", paper=EDGE),
    Case("missing", "根据 R9999 制定下周计划", abstain=True),
    Case("offtopic", "根据审稿意见中“行星轨道”制定计划", abstain=True),
    Case("persistent", "依据 R61 制定实验复核计划", ("R61",), "2.31%", "persistent"),
    Case("missed", "结合 R61 制定南向计划", ("R61",), "2.31%", "subtle"),
)


def units(value):
    # 可重复的文本单位代理：汉字、ASCII 单词或单个符号，不代表供应商计费。
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(re.findall(r"[a-zA-Z0-9_]+|[^\s]", text))


class Replay:
    def __init__(self, fault):
        self.fault = fault
        self.calls = self.input_units = self.output_units = 0
        self.initial = None

    def complete(self, messages, tools):
        name = tools[0]["function"]["name"]
        payload = json.loads(messages[1]["content"])
        self.calls += 1
        self.input_units += units([messages, tools])
        if name == "review_plan":
            text = payload["候选"]["tasks"][0]["deliverable"]
            code = "conflict" if "99%" in text else "vague" if text == "做好即可" else "pass"
            data = {"checks": [code], "query": ""}
        else:
            assert name == "propose_plan"
            data = self.draft(payload, messages[2:])
            if self.initial is None:
                self.initial = data
        self.output_units += units(data)
        if not data:
            return Completion(content="依据不足")
        return Completion(tool_calls=(ToolCall("offline", name, json.dumps(data, ensure_ascii=False)),))

    def draft(self, payload, feedback):
        refs, facts = [], []
        for ref, row in payload["证据"].items():
            refs.append(ref)
            facts.append(row["snippet"] if ref.startswith("D") else str(row["metrics"]))
        if not refs and re.search(r"R\d|草稿|审稿", payload["目标"]) and not self.fault:
            return {}
        text = "提交复核表，逐项核对原始记录。" + " ".join(facts)
        if self.fault == "persistent" or (self.fault == "conflict" and not feedback):
            text = "提交对照表，南向提升为99%。"
        if self.fault == "subtle":
            text = "提交对照表，南向提升为1.15%。"
        if self.fault == "vague" and not feedback:
            text = "做好即可"
        return {"tasks": [{"title": "核对研究记录", "deliverable": text, "priority": 2,
                           "day": 2, "evidence": refs}]}
