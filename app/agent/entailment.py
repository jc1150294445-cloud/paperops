"""Optional, bounded inference over cited statements. Never store premises or claims."""
import logging
import math
import re
from time import monotonic

from app.core import config, semantic

MAX_PAIRS = 6
_retry_after = 0.0


def decision(scores):
    if len(scores) != 3 or not all(math.isfinite(x) and 0 <= x <= 1 for x in scores):
        raise ValueError("invalid model scores")
    if not math.isclose(sum(scores), 1, abs_tol=1e-5):
        raise ValueError("invalid distribution")
    support, _, conflict = scores
    if conflict >= 0.85:
        return "conflict"
    return "supported" if support >= 0.75 else "uncertain"


def assess(text, pattern, resolve, *, exclude_runs=False):
    global _retry_after
    if not config.NLI_ENABLED:
        return {"status": "disabled"}
    if monotonic() < _retry_after or not semantic.installed("nli"):
        return {"status": "unavailable"}
    pairs, skipped = [], 0
    for sentence in re.split(r"[。；;！!？?\n]|\.(?=\s|$)", text):
        refs = list(pattern.finditer(sentence))
        if not refs:
            continue
        claim = pattern.sub(" ", sentence).strip(" \t，,。*#·")
        if not claim:
            continue
        # Do not mistake joint claims or experimental measurements for a single document's assertion.
        if (len(refs) != 1 or len(pairs) >= MAX_PAIRS or len(claim) > 180
                or (exclude_runs and re.search(r"(?i)(?<![a-z0-9])R\d+|\d+(?:\.\d+)?%", claim))):
            skipped += 1
            continue
        row = resolve(refs[0])
        premise = (row.get("snippet") or row.get("content") or "").strip() if row else ""
        if not premise or len(premise) + len(claim) > 460:
            skipped += 1
            continue
        pairs.append((premise, claim))
    if not pairs:
        return {"status": "unchecked", "skipped": skipped}
    try:
        judgments = []
        for offset in range(0, len(pairs), 2):
            batch = pairs[offset:offset+2]
            scores = semantic.infer_nli(batch)
            if len(scores) != len(batch):
                raise ValueError("missing scores")
            judgments.extend(decision(row) for row in scores)
    except Exception:
        _retry_after = monotonic() + 30
        logging.warning("citation_nli_unavailable")
        return {"status": "unavailable"}
    state = ("conflict" if "conflict" in judgments else "uncertain"
             if skipped or "uncertain" in judgments else "supported")
    return {"status": state, "checked": len(pairs), "skipped": skipped,
            "supported": judgments.count("supported"), "conflicts": judgments.count("conflict"),
            "uncertain": judgments.count("uncertain"), "model": semantic.NLI}
