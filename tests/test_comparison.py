from copy import deepcopy

from evals.compare import GROUPS, compare, markdown, score
from evals.comparison_cases import CASES
from evals.comparison_report import render


def test_compare_paired_offline():
    report = compare()
    rows = report["rows"]
    index = {(r["case"], r["group"]): r for r in rows}
    assert len(index) == len(rows) == 3 * len(CASES)
    direct, retrieval, reviewed = GROUPS
    assert report["scores"][direct]["引用准确"] == "N/A"
    assert report["billable_tokens"] is None
    for case in CASES:
        a, b, c = [index[case.key, g] for g in GROUPS]
        assert a["question"] == b["question"] == c["question"] == case.question
        assert not a["tools"] and not b["reviews"]
        assert b["initial_bad"] == c["initial_bad"]
        if case.abstain:
            assert b["blocked"] and c["blocked"] and not c["calls"]
        if case.fault == "vague":
            assert not b["passed"] and c["passed"] and c["calls"] == 4
            assert [v["status"] for v in c["reviews"]] == ["rejected", "passed"]
    assert index["gating", reviewed]["passed"]
    assert not index["persistent", reviewed]["emitted"]
    assert not index["persistent", reviewed]["passed"]
    assert index["missed", retrieval]["hallucinated"]
    assert not index["missed", reviewed]["emitted"]
    assert index["missed", reviewed]["fact_checks"][0]["issues"]
    for name in ("conflict", "hybrid"):
        row = index[name, reviewed]
        assert row["passed"] and row["calls"] == 3
        assert row["fact_checks"][0]["issues"] and not row["fact_checks"][1]["issues"]
        assert index[name, retrieval]["hallucinated"]
    assert "退回未修复" in markdown(report)
    sample = deepcopy(report)
    sample["rows"][0]["output"] = "<script>alert(1)</script>"
    page = render(sample)
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert page.count("<details>") == len(CASES)


def test_gold_is_independent_of_critic():
    case = next(c for c in CASES if c.key == "sql")
    assert not score(case, None)["passed"]
    for ref, text in [("R610", "提交 2.31%"), ("R61", "做好即可"), ("R61", "提交 1.15%")]:
        result = score(case, {"source_ref": ref, "content": text})
        assert not result["passed"] and result["supported"] == 0
    assert score(case, {"source_ref": "R61", "content": "提交 2.31%"})["passed"]
