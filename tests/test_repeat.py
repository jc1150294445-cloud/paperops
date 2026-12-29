import json
from unittest.mock import Mock

import pytest

from app.agent.llm_client import LLMUnavailableError
from evals import repeat
from evals.repeat_cases import CASES, MINI, diagnose
from evals.repeat_report import render


def test_preview_and_paid_limit(monkeypatch):
    factory = Mock(side_effect=AssertionError)
    monkeypatch.setattr(repeat.llm_client, "OpenAI", factory)
    monkeypatch.setattr(repeat, "sandbox", factory)
    assert repeat.main([]) == 0
    with pytest.raises(SystemExit):
        repeat.main(["--execute", "--rounds", "3"])
    with pytest.raises(SystemExit):
        repeat.main(["--execute", "--mini", "--rounds", "2", "--max-calls", "79"])
    factory.assert_not_called()


def test_fixture_and_diagnosis():
    assert len({c.key for c in CASES}) == 24 and len(MINI) == 4
    assert len({c.paper for c in CASES}) == 2
    for case in CASES:
        if not case.abstain:
            assert diagnose(case, case.fact)[0] == "pass"
    for text, reason in [("东向2.31%", "direction"), ("1.15%", "wrong_value"),
                         ("2.31% 和 5%", "multiple_values"), ("2.31小时", "unit"),
                         ("private-text", "missing_value")]:
        code, values = diagnose(CASES[0], text)
        assert code == reason and "private" not in str(values)
    assert diagnose(CASES[4], "−2.50％")[0] == "pass"


def test_paired_repeats_and_report():
    cases = (CASES[1], CASES[-1])
    report = repeat.evaluate(cases, 2)
    assert report["complete"] and report["expected"] == len(report["rows"]) == 16
    assert sum(report["paired"].values()) == 4
    assert report["scores"][repeat.ARMS[1]]["stable"] == {"mixed": 1, "always": 1}
    assert report["scores"][repeat.ADAPTIVE]["repaired"] == 1
    assert all(r["code"] == "safe_stop" for r in report["rows"] if r["case"] == "scope")
    assert all(r["tokens"] is None for r in report["rows"])
    assert [report["rows"][i]["group"] for i in (0, 8)] == list(repeat.ARMS[:2])
    report["cases"]["scope"]["question"] = "<img src=x>"
    page = render(report)
    assert "&lt;img src=x&gt;" in page and "<img src=x>" not in page
    assert page.count("data-pass=") == 16


def test_upstream_stop_and_redaction():
    model = Mock()
    model.complete.side_effect = LLMUnavailableError("private-marker")
    report = repeat.evaluate(MINI, 2, model)
    assert not report["complete"] and model.complete.call_count == 1
    assert report["rows"][0]["code"] == "upstream"
    assert report["rows"][0]["tokens"] is None
    assert "private-marker" not in json.dumps(report)
    assert "中断" in render(report)
