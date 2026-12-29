import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.agent import citations, entailment, orchestrator
from app.agent.llm_client import Completion, ToolCall
from app.core import config, semantic
from app.services import document_service, quality
from evals import holdout, multilingual, retrieval


def candidate(score=0.85, **changes):
    return {**dict(document_id=7, paper_id=1, doc_type="draft", document_title="报告", chunk_index=1,
                   snippet="Satellite imagery maps coastal erosion.", section_title="Results",
                   retrieval="rerank", score=score), **changes}


def test_bridge_conditions():
    good = candidate()
    query = "卫星图像海岸侵蚀"
    rows = [good, candidate(.45)]
    assert quality.cross_candidate(query, rows) == good
    assert quality.cross_candidate(query, [candidate(.66)]) is None
    assert quality.cross_candidate(query, [good, candidate(.81)]) is None
    assert quality.cross_candidate(query, [candidate(10, retrieval="keyword")]) is None
    assert quality.cross_candidate("R309 " + query, rows) is None
    assert quality.cross_candidate("“河流模拟”" + query, rows) is None
    assert quality.cross_candidate("river bank analysis", rows) is None
    assert quality.verify(query, 1, lambda q: rows, adaptive=False)[0] == []
    assert quality.verify(query, 1, lambda q: rows)[1]["cross_language"]
    def rewritten(q):
        return [] if q == "查询" + query else rows
    assert quality.verify("查询" + query, 1, rewritten)[0] == []


@pytest.fixture
def nli(monkeypatch):
    monkeypatch.setattr(config, "NLI_ENABLED", True)
    monkeypatch.setattr(entailment, "_retry_after", 0)
    monkeypatch.setattr(semantic, "installed", lambda name: name == "nli")
    predict = Mock(side_effect=lambda pairs: [[.90, .06, .04] for _ in pairs])
    monkeypatch.setattr(semantic, "infer_nli", predict)
    return predict


def test_nli_batch_limit_and_privacy(nli):
    evidence = {"S1": candidate()}
    audit = citations.review_semantics("陈述 [S1]。" * 9, evidence)
    assert audit["status"] == "uncertain"
    assert audit["checked"] == audit["supported"] == 6 and audit["skipped"] == 3
    assert nli.call_count == 3
    assert nli.call_args.args[0][0] == (candidate()["snippet"], "陈述")
    assert "Satellite" not in str(audit) and "陈述" not in str(audit)


def test_nli_skips_joint_and_long_sources(nli):
    info = citations.review_semantics("结果 [S1][S2]。结果 [S2]。",
                                     {"S1": candidate(), "S2": candidate(snippet="字"*500)})
    assert info == {"status": "unchecked", "skipped": 2}
    nli.assert_not_called()


@pytest.mark.parametrize("scores", [[.8,.8,0], [0,0,float("nan")], [1], [-1,1,1]])
def test_invalid_distribution(scores):
    with pytest.raises(ValueError):
        entailment.decision(scores)


def test_safe_fallback(nli, caplog):
    nli.side_effect = RuntimeError("private-marker")
    for _ in range(2):
        info = citations.review_semantics("结果 [S1]", {"S1":candidate()})
        assert info == {"status": "unavailable"}
    assert nli.call_count == 1 and "private-marker" not in caplog.text


def test_bridge_to_agent(client, monkeypatch, nli):
    model = Mock()
    model.complete.return_value = Completion(content="卫星图像用于研究海岸侵蚀《报告》· Results（片段 #1）")
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: model)
    monkeypatch.setattr(document_service, "search_documents", lambda **kw: [candidate()])
    run = client.post("/agent/chat", json={"message":"文档中卫星图像海岸侵蚀", "agent_mode":"auto",
                                           "paper_id":1}).json()
    assert run["context_meta"]["verification"]["cross_language"]
    assert run["context_meta"]["citations"]["nli"]["supported"] == 1
    assert "卫星图像" in run["answer"]


def test_nli_rejects_before_sse_and_approval(client, monkeypatch, nli):
    model = Mock()
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: model)
    monkeypatch.setattr(document_service, "search_documents", lambda **kw: [candidate()])
    nli.side_effect = lambda pairs: [[0.01, 0.04, 0.95]]
    model.complete.side_effect = [
        Completion(tool_calls=(ToolCall("d", "search_paper_docs", '{"query":"海岸"}'),)),
        Completion(content="错误陈述《报告》片段 #1",
                   tool_calls=(ToolCall("a", "create_task", '{"title":"待核对"}'),)),
    ]
    stream = client.post("/agent/chat/stream", json={"message": "检查原文并创建任务"}).text
    assert "错误陈述" not in stream
    run = json.loads(stream.split("event: done\ndata: ")[1])
    assert run["pending_actions"] == []
    saved = client.get(f"/agent/runs/{run['run_id']}").json()
    assert saved["context_meta"]["citations"]["nli"]["status"] == "conflict"
    assert saved["pending_actions"] == []


def test_new_cases_and_metrics():
    old = holdout.dataset()
    new = multilingual.dataset()
    assert not {c["query"] for c in new["cases"]} & {c["query"] for c in old["cases"]}
    assert not {c["snippet"] for c in new["corpus"]} & {c["snippet"] for c in old["corpus"]}
    for filename, source in (("adaptive", old), ("multilingual", new)):
        path = Path(__file__).parents[1] / f"frontend/{filename}.json"
        report = json.loads(path.read_text(encoding="utf8"))
        assert report["corpus"] == source["corpus"]
        cases = report["cases"]
        for row, expected in zip(cases, source["cases"], strict=True):
            assert all(row[k] == v for k,v in expected.items())
            for m in report["metrics"]:
                ids = row[m]["ids"]
                assert row[m]["rank"] == (ids.index(row["target"])+1 if row["target"] in ids else 0)
        for m in ("verified", "rerank", "adaptive"):
            expected = retrieval.metrics(cases, m)
            known = [row for row in cases if row["target"]]
            expected["false_reject"] = sum(not row[m]["ids"] for row in known) / len(known)
            assert report["metrics"][m] == expected
    assert [(r["premise"], r["claim"], r["expected"]) for r in report["claims"]] == multilingual.CLAIMS
