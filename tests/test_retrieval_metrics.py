from evals.retrieval import metrics, run


def test_known_ranks_and_negatives():
    cases = [{"target": target, "x": {"rank": rank, "ids": hits, "ms": 1}}
             for target, rank, hits in [(1, 1, [1]), (2, 2, [1, 2]), (3, 0, []),
                                        (None, 0, [1]), (None, 0, [])]]
    result = metrics(cases, "x")
    assert result == {"hit1": 1/3, "hit3": 2/3, "mrr10": .5, "false_positive": .5, "p95_ms": 1}


def test_replay_matches_snapshot():
    import json
    from pathlib import Path
    saved = json.loads((Path(__file__).parents[1] / "frontend/retrieval.json").read_text("utf8"))
    report = run(1)
    assert report["corpus"] == saved["corpus"]
    for new, old in zip(report["cases"], saved["cases"], strict=True):
        for method in ["bm25", "hybrid"]:
            new[method].pop("ms")
            old[method].pop("ms")
        assert new == old
