"""Check coordinates and literal facts before optional semantic verification."""
import json
import re
import unicodedata
from decimal import Decimal

from app.agent import entailment
from app.agent.facts import DIRECTIONS, metrics
from app.agent.context import RUN
from app.services.hybrid import key

LOCATION = re.compile(
    r"《([^《》\n]+)》\s*(?:[·•]\s*([^\n《》]*?))?\s*[（(]?\s*片段\s*[#＃]?\s*([0-9]{1,10})(?!\d)\s*[）)]?"
)
MARKER = re.compile(r"片段\s*[#＃]\s*\d+")
REF = re.compile(r"\[S[0-9]+\]")
VALUE = re.compile(
    r"(?<![a-z0-9.])([+-]?\d+(?:\.\d+)?)(?:\s*(%|个百分点|ms(?![a-z])|秒|小时|倍|个样本))?(?!\d)", re.I
)


def values(text):
    text = unicodedata.normalize("NFKC", text)
    for m in VALUE.finditer(text):
        if m[2] or "." in m[1] or re.search(r"(?:为|是|达到|共|=)\s*$", text[:m.start()]):
            yield Decimal(m[1]), (m[2] or "").lower()


# Explicit contradictions only. Do not infer entailment from missing keywords.
SIGNIFICANCE = re.compile(r"(?:未(?:能)?达到?|没有达到?|不具有|不具备|并不|不|无|未|达到?|具有|存在)(?:统计学?)?显著")
MEASURE = re.compile(r"(准确率|召回率|精确率|精准率|precision|accuracy|recall|rmse|mae|mse)"
                     r"(?:为|是|达到|约为|:|=| was | is )?\s*([+-]?\d+(?:\.\d+)?\s*%?)", re.I)
NAMES = {"准确率": "accuracy", "精确率": "precision", "精准率": "precision", "召回率": "recall"}


def measures(text):
    for name, value in MEASURE.findall(unicodedata.normalize("NFKC", text).lower()):
        yield NAMES.get(name, name), (Decimal(value.strip().rstrip("%").strip()), "%" in value)


def polarities(text):
    return {not m[0].startswith(("未", "没", "不", "并不", "无")) for m in SIGNIFICANCE.finditer(text)}


def conflicts(text, pattern, resolve):
    issues = 0
    for sentence in re.split(r"[。；;！!？?\n]|\.(?=\s|$)", text):
        evidence = [row.get("snippet", row.get("content", "")) for ref in pattern.finditer(sentence)
                    if (row := resolve(ref))]
        if not evidence:
            continue
        original = "\n".join(evidence)
        claim = pattern.sub(" ", sentence)
        observed = polarities(original)
        if observed and not polarities(claim).issubset(observed):
            issues += 1
        known = set(measures(original))
        for name, value in measures(claim):
            if (name, value) not in known and any(v == value for _, v in known):
                issues += 1
    return issues


def unsupported(text, pattern, resolve, experiments=()):
    """Bind quantities to references within the same sentence only."""
    missing = 0
    for sentence in re.split(r"[。；;！!？?\n]|\.(?=\s|$)", text):
        rows = [row for ref in pattern.finditer(sentence) if (row := resolve(ref))]
        claim = pattern.sub(" ", sentence)
        facts = list(values(claim))
        if not facts:
            continue
        allowed = {v for row in rows for v in values(row.get("snippet", row.get("content", "")))}
        codes = set(RUN.findall(claim.upper()))
        directions = {key for label, key in DIRECTIONS.items() if label in claim}
        for record in experiments:
            if record["run_code"].upper() in codes or (not codes and len(experiments) == 1 and directions):
                allowed.update(value for name, value in metrics(record["metrics"])
                               if not directions or name in directions)
        missing += sum(v not in allowed for v in facts)
    return missing


def review_issues(text, evidence):
    def resolve(match):
        return evidence.get(match[0][1:-1])
    return unsupported(text, REF, resolve), conflicts(text, REF, resolve)


def review_semantics(text, evidence):
    return entailment.assess(text, REF, lambda m: evidence.get(m[0][1:-1]))


def chat(answer, messages, reused=None):
    rows = {}
    experiments = [reused] if reused else []
    for message in messages:
        if message["role"] != "tool":
            continue
        data = json.loads(message["content"]).get("data")
        if not isinstance(data, list):
            continue
        for row in data:
            if not isinstance(row, dict):
                continue
            if "run_code" in row and "metrics" in row:
                experiments.append(row)
            if "document_id" in row and "chunk_index" in row and "document_title" in row:
                rows[key(row)] = row

    def resolve(match):
        title, section, number = match.groups()
        matches = [r for r in rows.values() if r["document_title"].strip() == title.strip()
                   and r["chunk_index"] == int(number)
                   and (section is None or (r["section_title"] or "正文").strip() == section.strip())]
        return matches[0] if len(matches) == 1 else None

    cited = []
    invalid = len(MARKER.findall(LOCATION.sub("", answer))) + len(REF.findall(answer))
    for match in LOCATION.finditer(answer):
        row = resolve(match)
        if row:
            cited.append(list(key(row)))
        else:
            invalid += 1
    if not rows and not invalid:
        return None
    numbers = unsupported(answer, LOCATION, resolve, experiments) if cited else 0
    contradictions = conflicts(answer, LOCATION, resolve) if cited else 0
    status = "blocked" if invalid or numbers or contradictions else "matched" if cited else "uncited"
    nli = entailment.assess(answer, LOCATION, resolve, exclude_runs=bool(experiments)) if status == "matched" else None
    if nli and nli["status"] == "conflict":
        status = "blocked"
    return {"status": status, "nli": nli, "matched": cited, "invalid": invalid, "unsupported_numbers": numbers,
            "contradictions": contradictions}
