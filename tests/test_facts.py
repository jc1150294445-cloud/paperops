import json
import sys
from unittest.mock import Mock

import pytest

from app.agent import facts
from app.agent.llm_client import Completion, ToolCall
from evals import live


@pytest.mark.parametrize("text,checked,issues", [
    ("南向提升为2.310％", 1, 0), ("南向提升为1.15%", 1, 1),
    ("南向提升为6.42%", 1, 1), ("东向提升6.42%，南向提升2.31%", 2, 0),
    ("南向提升为-2.31%", 1, 1), ("R61 南向目标为5%，计算95%置信区间", 0, 0),
    ("R61 南向提升为2.31", 1, 1), ("第三天汇总 3 份表格", 0, 0),
    ("R61 accuracy=0.950", 1, 0), ("R61 accuracy=0.951", 1, 1),
    ("R61 胜出6/10", 1, 1), ("R61 胜出7/10", 1, 0),
    ("R61 训练阈值8小时", 1, 0), ("R61 训练阈值24h", 1, 1),
    ("R88 南向提升为2.31%", 1, 1),
    ("mask_wins: 7/10", 1, 0),
    ("mask_wins: 6/10", 1, 1),
])
def test_numeric_claims(text, checked, issues):
    sources = {"E1": {"run_code": "R61", "metrics": {
        "south": "2.31% (ns)", "east": "6.42%", "accuracy": .95, "mask_wins": "7/10", "age": ">=8h"}}}
    report = facts.inspect([dict(title="复核", deliverable=text, evidence=["E1"])], sources)
    assert report["checked"] == checked and len(report["issues"]) == issues


def test_live_preview_is_inert(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["live.py", "--all"])
    factory = Mock(side_effect=AssertionError)
    monkeypatch.setattr(live.llm_client, "OpenAI", factory)
    monkeypatch.setattr(live, "sandbox", factory)
    assert live.main() == 0
    factory.assert_not_called()


def test_metered_three_arm_replay():
    def replay(messages, tools):
        name = tools[0]["function"]["name"]
        payload = json.loads(messages[1]["content"])
        if name == "review_plan":
            data = dict(checks=["pass"], query="")
        else:
            refs = list(payload["证据"])
            data = {"tasks": [dict(title="复核南向", priority=2, day=1, evidence=refs,
                                   deliverable="提交原始记录核验表，南向提升为" +
                                   ("1.15%" if len(messages) == 2 else "2.31%"))]}
        return Completion(tool_calls=(ToolCall("test", name, json.dumps(data)),),
                          usage={"total_tokens": 10, "prompt_tokens": 7, "completion_tokens": 3})
    client = Mock()
    client.complete.side_effect = replay
    report = live.evaluate(client, ["南向"])
    direct, rag, reviewed = report["rows"]
    assert direct["outcome"] == rag["outcome"] == "mismatch"
    assert reviewed["outcome"] == "correct" and reviewed["cited"] and reviewed["checks"] == 2
    assert reviewed["calls"] == 3 and reviewed["tokens"]["total_tokens"] == 30
    assert report["scores"][live.GROUPS[-1]]["repaired"] == 1
    assert "提交原始记录" not in str(report)
    four = live.evaluate(client, ["南向"], adaptive=True)
    added = four["rows"][-1]
    assert added["route"] == "focused" and added["escalated"]
    assert added["calls"] == 3 and added["outcome"] == "correct"


def test_incomplete_usage_is_not_reported_as_free():
    model = Mock()
    model.complete.return_value = Completion()
    meter = live.Meter(model)
    for _ in range(4):
        meter.complete([], [])
    assert meter.missing == 4
    with pytest.raises(RuntimeError):
        meter.complete([], [])
    assert model.complete.call_count == 4
