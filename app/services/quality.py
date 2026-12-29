"""Evidence admission is separate from ranking. Always check the original question."""
import re

from app.services import hybrid

CODE = re.compile(r"(?<![a-z0-9])r\d+(?:-r?\d+)?(?![a-z0-9])", re.I)
QUOTED = re.compile(r'[“「"]([^”」"\n]{1,100})[”」"]')
FILLER = re.compile(
    r"请问|请帮我|能否|请|查询|有没有|是否|给出|文档中?|论文中?|原文|提到|关于|如何|为什么|什么|哪些|"
    r"多少|采用|使用|研究了|解释|描述|介绍|说明|分析|比较|对比|的|和|与|是|了|在|吗|呢|"
    r"\b(?:how|what|which|where|did|does|is|was|are|were|the|a|an|of|on|in|for|and|using|with|used|to)\b"
)
# Expand compact queries once, never let an expansion replace a required literal.
SYNONYMS = (
    ("置信区间", "confidence interval"), ("显著性", "statistical significance"),
    ("样本量", "sample size"), ("缺测", "missing data"), ("推理延迟", "inference latency"),
    ("召回率", "recall"), ("精确率", "precision"), ("能耗", "energy consumption"),
    ("学习率", "learning rate"), ("训练时长", "training time"),
)
EXTRA = tuple(re.compile("|".join(re.escape(term) if not term.isascii() else
                                   r"\b" + term + r"s?\b" for term in pair)) for pair in SYNONYMS)
PATTERNS = (*hybrid.PATTERNS, *EXTRA)
ALIASES = (*[group.split("|") for group in hybrid.ALIASES], *SYNONYMS)


def features(text):
    text = hybrid.normalized(text)
    units = set()
    for i, pattern in enumerate(PATTERNS):
        if pattern.search(text):
            units.add(i)
            text = pattern.sub(" ", text)
    words = re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", FILLER.sub(" ", text))
    for word in words:
        if word.isascii():
            units.add(word)
        else:
            units.update(word[j:j+2] for j in range(len(word)-1))
    return units


def rewrite(query):
    text = hybrid.normalized(query)
    aliases = []
    for pattern, terms in zip(PATTERNS, ALIASES):
        if pattern.search(text):
            aliases.extend(t for t in terms if t not in text)
    compact = " ".join(FILLER.sub(" ", query.casefold()).split())
    return " ".join(dict.fromkeys([*CODE.findall(query), *QUOTED.findall(query), compact, *aliases])).strip()


def anchors_match(query, raw):
    if not set(CODE.findall(query.upper())).issubset(CODE.findall(raw.upper())):
        return False
    return all(hybrid.normalized(t) in hybrid.normalized(raw) for t in QUOTED.findall(query))


def language(text):
    """Only distinguish clearly English and Chinese text; ignore run identifiers."""
    text = CODE.sub(" ", text)
    han = len(re.findall(r"[\u3400-\u9fff]", text))
    latin = len(re.findall(r"[a-zA-Z]{2,}", text))
    if han >= 2 and han >= 2 * latin:
        return "zh"
    if latin >= 2 and latin >= han:
        return "en"
    return None


def cross_candidate(query, rows):
    """Use only the original BGE ranking. A rewritten score cannot certify the original intent."""
    if not rows or any(row.get("retrieval") != "rerank" for row in rows):
        return None
    best = rows[0]
    if not anchors_match(query, best["section_title"] + " " + best["snippet"]):
        return None
    if {language(query), language(best["snippet"])} != {"zh", "en"}:
        return None
    runner_up = max((r["score"] for r in rows[1:]), default=0)
    # Raise the absolute threshold when no second candidate is available for comparison.
    if best["score"] >= (0.55 if len(rows) > 1 else 0.75) and best["score"] - runner_up >= 0.25:
        return best
    return None


def admits(query, row):
    raw = row["section_title"] + " " + row["snippet"]
    text = hybrid.normalized(raw)
    if not anchors_match(query, raw):
        return False
    literal = hybrid.normalized(query)
    if not literal or not re.search(r"[a-z0-9\u3400-\u9fff]", literal):
        return False
    if literal in text and not literal.isascii() and not re.search(r"[a-z0-9]", literal):
        return True
    required = features(query)
    observed = features(raw)
    if not required:
        return literal in text
    coverage = len(required & observed) / len(required)
    # A BGE score alone cannot establish a match. Never compare BM25 or RRF scores to it.
    semantic = row.get("retrieval") == "rerank" and row["score"] >= 0.35
    return coverage >= 0.8 or (semantic and coverage >= 0.5)


def verify(query, limit, search, *, adaptive=True):
    """A single bounded retry using the same scope. Keep only safe aggregate diagnostics."""
    attempts = []
    for candidate in dict.fromkeys([query, rewrite(query)]):
        if not candidate or (attempts and candidate.casefold() == query.casefold()):
            continue
        rows = search(candidate)
        hits = [row for row in rows if admits(query, row)]
        bridge = cross_candidate(query, rows) if adaptive and candidate == query else None
        if bridge is not None and bridge not in hits:
            hits.insert(0, bridge)
            return hits[:limit], {"status": "ready", "cross_language": True,
                                  "rounds": [{"candidates": len(rows), "accepted": len(hits)}]}
        attempts.append({"candidates": len(rows), "accepted": len(hits)})
        if hits:
            return hits[:limit], {"status": "ready" if len(attempts) == 1 else "recovered", "rounds": attempts}
    return [], {"status": "blocked", "rounds": attempts}
