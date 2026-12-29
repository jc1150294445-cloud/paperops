"""自动模式的证据检查。只对本地原文补查，实验编号不做近似替换。"""
import json
import re

from app.agent.context import RUN
from app.agent.llm_client import ToolCall
from app.services import hybrid, quality


TYPES = {"review": "审稿意见", "draft": "草稿", "reference": "参考文献"}
TOPICS = ("置信区间", "显著性", "缺测", "样本量", "消融", "误差分布", "南向", "北向", "东向", "西向",
          "损失函数", "训练集", "测试集", "超参数", "泛化", "复现性", "硬件", "时延", "显存")
NOISE = re.compile(
    "审稿人|审稿意见|审稿|修订意见|参考文献|文档|草稿|原文|论文中|论文里|正文|请问|请|根据|依据|"
    "结合|针对|基于|参考|比较|对比|核对|核查|查询|检索|分析|回答|帮我|要求|提到|提出|什么|哪些|"
    "如何|怎么|建议|问题|解释|补充|下周|本周|计划|安排|制定|复核|实验|任务|拆解|规划|结果|指标|关于|验证"
)


def requirements(question):
    kinds = [k for k, pattern in (("review", "审稿|修订意见"), ("draft", "草稿"),
                                   ("reference", "参考文献")) if re.search(pattern, question)]
    quoted = re.findall(r'[“「"]([^”」"\n]{1,80})[”」"]', question)
    # 排期指令、实验记录等结构化条件单独处理，不强制它们出现在论文原文中。
    text = re.sub(r"实验结果|实验记录|列出|验收条件|验收标准|交付物|截止日期|具体步骤|优先级|"
                  r"解决方案|给出|进行|提出|详细|具体|制定|修订|安排|拆解|拆分|工作|下一步|下周|"
                  r"每项|每个|明确|包含|重点|任务|待办|日期|排期|如何|说明|有关|分别|注意事项",
                  " ", RUN.sub(" ", question))
    terms = quoted + [t for t in TOPICS if t in text]
    normalized = hybrid.normalized(text)
    for i, pattern in enumerate(hybrid.PATTERNS):
        match = pattern.search(normalized)
        if match and not any(t in match.group() or match.group() in t for t in terms):
            terms.append(match.group())
    if terms:
        # 保留主题之外的限定词，防止“火星轨道的显著性”仅命中“显著性”。
        residual = NOISE.sub(" ", text)
        for term in sorted(terms, key=len, reverse=True):
            residual = residual.replace(term, " ")
        residual = re.sub(r"的|和|与|有关|情况|相关|统计|提升|百分比|修改|内容|证据|一项|写明|是否|为何|需要|依据|原因", " ", residual)
        terms.extend(re.findall(r"[\u3400-\u9fff]{4,}", residual))
    else:
        for word in re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{2,}|[\u3400-\u9fff]{3,}", NOISE.sub(" ", text)):
            term = word.strip("了在和与对的是中及有做把将给吗呢并为从按")
            if len(term) >= 3:
                terms.append(term)
    return kinds or [None], list(dict.fromkeys(terms))


def covers(term, text):
    term = hybrid.normalized(term)
    if term == "显著性":
        return "显著" in text or "significan" in text
    return quality.admits(term, {"section_title": "", "snippet": text})


def assess(rows, kinds, terms, codes):
    selected = {}
    found_types, found_terms = set(), set()
    for row in rows:
        kind = row["doc_type"] if kinds != [None] else None
        if kind not in kinds:
            continue
        text = hybrid.normalized(row["section_title"] + " " + row["snippet"])
        mentioned = set(RUN.findall(text.upper()))
        if codes and mentioned and not mentioned.intersection(codes):
            continue
        matched = {term for term in terms if covers(term, text)}
        if terms and not matched:
            continue
        found_types.add(kind)
        found_terms.update(matched)
        selected[hybrid.key(row)] = row
    return (list(selected.values()), [k for k in kinds if k not in found_types],
            [t for t in terms if t not in found_terms])


def check(context, question, messages, execute):
    calls = {c.id: c for c in context.calls}
    doc = doc_type = None
    missing = []
    for msg in messages:
        call = calls.get(msg.get("tool_call_id"))
        if not call:
            continue
        result = json.loads(msg["content"])
        if not result.get("ok"):
            context.meta["verification"] = {"status": "blocked", "missing": [], "retries": 0}
            return "取证工具暂时不可用，请稍后重试。"
        if call.name == "list_paper_docs" and not result["data"]:
            kind = json.loads(call.arguments).get("doc_type")
            if kind in TYPES:
                context.meta["verification"] = {"status": "blocked", "missing": [TYPES[kind]], "retries": 0}
                return "当前范围内没有" + TYPES[kind] + "。请直接粘贴原文，或先在「论文文档」中导入。"
        if call.name == "list_experiments":
            code = json.loads(call.arguments).get("run_code")
            if code and not any(r["run_code"] == code for r in result["data"]):
                missing.append(code)
        if call.name == "search_paper_docs":
            doc = msg
            doc_type = json.loads(call.arguments).get("doc_type")
    if missing:
        context.meta["verification"] = {"status": "blocked", "missing": missing, "retries": 0}
        return "找不到指定实验 " + "、".join(missing) + "，请核对编号或补录实验。"
    if doc is None:
        return None

    if doc_type:
        # 技能动作描述不是原文关键词。仍校验主题、原文短语和指定的材料类型。
        query = re.sub(r"模拟审稿|审稿回复|回复审稿人|起草|逐条|回复|润色|学术|审阅|评审|文稿|英文|中文", " ", question)
        _, terms = requirements(query)
        kinds = [doc_type]
    else:
        kinds, terms = requirements(question)
    codes = set(RUN.findall(question.upper()))
    rows = json.loads(doc["content"])["data"]
    report = context.meta["verification"] = {"status": "checking", "retries": 0, "rounds": [], "accepted": []}
    # Relax topic overlap only for a single, read-only, high-margin cross-language lookup.
    bridge = None
    if not context.write_requested and len(kinds) == 1 and context.meta["mode"] == "rag":
        bridge = quality.cross_candidate(NOISE.sub(" ", question), rows)
        if bridge and ((kinds[0] and bridge["doc_type"] != kinds[0]) or
                       not quality.anchors_match(question, bridge["section_title"] + " " + bridge["snippet"])):
            bridge = None
    attempted = set()
    for iteration in range(3):
        selected, missing_types, gaps = assess(rows, kinds, terms, codes)
        if not iteration and bridge and (gaps or missing_types):
            selected, missing_types, gaps = [bridge], [], []
            report["cross_language"] = True
        missing = [TYPES.get(k, "相关原文") for k in missing_types] + gaps
        # 引号内的短语必须逐字出现，不能靠别名或零散关键词满足。
        for literal in quality.QUOTED.findall(question):
            if not any(hybrid.normalized(literal) in hybrid.normalized(r["section_title"] + " " + r["snippet"])
                       for r in selected) and literal not in missing:
                missing.append(literal)
                gaps.append(literal)
        report.update(missing=missing, accepted=[list(hybrid.key(r)) for r in selected])
        report["rounds"].append({"accepted": len(selected), "missing": missing})
        if not missing:
            report["status"] = "recovered" if iteration else "ready"
            doc["content"] = json.dumps({"ok": True, "data": selected}, ensure_ascii=False)
            return None
        if iteration == 2:
            break
        kind = missing_types[0] if missing_types else kinds[0]
        focus = gaps or terms or sorted(codes) or [TYPES.get(kind, "摘要 结论")]
        query = " ".join(focus)
        if iteration:
            query = " ".join(sorted(codes) + [quality.rewrite(focus[0]) or focus[0], TYPES.get(kind, "原文")])
        args = {"query": query, "top_k": 10}
        if kind:
            args["doc_type"] = kind
        if context.paper_id is not None:
            args["paper_id"] = context.paper_id
        payload = json.dumps(args, ensure_ascii=False)
        if payload in attempted:
            break
        attempted.add(payload)
        report["retries"] += 1
        yield "evidence", {"label": "补查：" + "、".join(missing)[:100], "round": iteration + 1}
        yield from execute(ToolCall(f"retry-{iteration}", "search_paper_docs", payload))
        # 补查保留审计轨迹，合格片段合并回原工具消息，避免孤立的工具响应。
        extra = json.loads(messages.pop()["content"])
        if not extra.get("ok"):
            report["status"] = "blocked"
            return "补查失败，请稍后重试。"
        rows.extend(extra["data"])
    report["status"] = "blocked"
    return "证据仍不足，缺少：" + "、".join(missing) + "。请补充对应原文或明确检索关键词。"
