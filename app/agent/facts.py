"""核对规划中可定位到实验指标的数值；不推断单位、不做浮点近似。"""
import re
from decimal import Decimal
from unicodedata import normalize

from app.agent.context import RUN


DIRECTIONS = {"南向": "south", "北向": "north", "东向": "east", "西向": "west"}
NUMBER = re.compile(r"(?<![\d.])([+-]?\d+(?:\.\d+)?)\s*(%|/\s*\d+|小时|h(?![a-z])|ms(?![a-z])|秒|个点|个百分点)?", re.I)
TARGET = re.compile(r"(?:目标值?|计划达到|预期|假设|争取|置信水平|置信区间|验收阈值|至少达到)[为是: ≥<=]*$")
PLAIN = re.compile(r"(?:为|是|=|:|达到|提升|下降|增加|降低|减少|误差|得分)\s*$")


def value(m):
    unit = (m[2] or "").lower().replace(" ", "")
    return Decimal(m[1]), {"小时": "h", "个点": "个百分点"}.get(unit, unit)


def metrics(obj, path=""):
    if isinstance(obj, dict):
        for key, item in obj.items():
            yield from metrics(item, str(key))
    elif isinstance(obj, (int, float, str)) and not isinstance(obj, bool):
        text = normalize("NFKC", str(obj)).strip()
        match = NUMBER.fullmatch(re.sub(r"\s*\([^()]*\)$", "", text).lstrip("<>=≥≤ "))
        if match and path:
            yield path.lower(), value(match)


def inspect(tasks, sources):
    issues, count = [], 0
    experiments = {k: v for k, v in sources.items() if k.startswith("E")}
    if not experiments:
        return {"checked": 0, "issues": []}
    known = {k: list(metrics(row["metrics"])) for k, row in experiments.items()}
    names = {name for pairs in known.values() for name, _ in pairs}
    names.update(DIRECTIONS)
    pattern = re.compile("|".join(re.escape(k) if not k.isascii() else
                                  r"(?<![a-z0-9_])" + re.escape(k) + r"(?![a-z0-9_])"
                                  for k in sorted(names, key=lambda n: (-len(n), n))))
    for index, task in enumerate(tasks, 1):
        cited = [k for k in task["evidence"] if k in experiments]
        text = normalize("NFKC", task["title"] + "；" + task["deliverable"])
        for clause in re.split(r"[,;。!?、\n]", text):
            codes = set(RUN.findall(clause.upper()))
            rows = [k for k in cited if not codes or experiments[k]["run_code"].upper() in codes]
            allowed = [pair for k in rows for pair in known[k]]
            clause = RUN.sub(" ", clause).lower()
            fields = list(pattern.finditer(clause))
            for m in NUMBER.finditer(clause):
                if any(f.start() <= m.start() < f.end() for f in fields):
                    continue
                prefix = clause[:m.start()].rstrip()
                labels = [f.group() for f in fields if f.end() <= m.start()]
                field = DIRECTIONS.get(labels[-1], labels[-1]) if labels else None
                if TARGET.search(prefix) or clause[m.end():].lstrip().startswith(("置信区间", "置信水平", "目标")):
                    continue
                if m[2] and m[2].startswith("/") and clause[m.end():].startswith("/"):
                    continue
                if not m[2] and not (field and PLAIN.search(prefix)):
                    continue
                if not field and not codes and not cited:
                    continue
                count += 1
                if not any((not field or field == key) and value(m) == expected for key, expected in allowed):
                    label = next((zh for zh, en in DIRECTIONS.items() if field == en), field or "指标")
                    issues.append(f"第{index}项的{label} {m[0].strip()} 与所引实验不符，请核对原值、方向与单位")
    return {"checked": count, "issues": issues[:5]}
