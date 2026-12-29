"""回答不可靠时，仅用本轮已授权的工具结果组织答复，不传入有问题的模型草稿。"""
import json
import re

from app.agent.context import RUN
from app.agent.facts import DIRECTIONS
from app.agent.llm_client import LLMUnavailableError


class IncompleteReply(LLMUnavailableError):
    """保持失败语义，同时携带可直接展示的说明。"""

    def __init__(self, detail, answer, run_id=None):
        super().__init__(detail)
        self.answer = answer
        self.run_id = run_id


def citation_reason(audit):
    if audit.get("unavailable"):
        return "verification"
    if audit.get("contradictions") or (audit.get("nli") or {}).get("status") == "conflict":
        return "conflict"
    if audit.get("unsupported_numbers"):
        return "numbers"
    return "uncited" if audit.get("status") == "uncited" else "reference"


NOTES = {
    "conflict": "有些判断和原文的表述不一致，暂时不能据此下结论。",
    "numbers": "有些数字在对应的原文或实验记录里找不到，我只保留了能核对的内容。",
    "uncited": "我找到了相关段落，但还不能把每个判断对应到具体出处。",
    "reference": "有些引用没能对应到本轮查到的原文，相关结论还需要核实。",
    "unavailable": "这次没能完成模型分析。以上是我查到的记录，可以稍后再试。",
    "verification": "我暂时没能核对引用。以上是本轮查到的资料，相关判断还需要确认。",
    "empty": "这次没有生成完整的回答。可以把问题缩小到一个段落或一个实验再试。",
    "limit": "这次查询到了步数上限，还没完成全部分析。可以先聚焦一个实验或一个章节。",
}


def _records(messages):
    # 只解析实际读取成功的结果。忽略用户文本、助手草稿、写操作提议和工具报错。
    readers = {c["id"]: c["function"]["name"] for msg in messages if msg.get("role") == "assistant"
               for c in msg.get("tool_calls", [])}
    for msg in messages:
        if msg.get("role") != "tool":
            continue
        name = readers.get(msg.get("tool_call_id"))
        if name not in {"search_paper_docs", "read_document_section", "list_experiments", "list_tasks"}:
            continue
        result = json.loads(msg["content"])
        if result.get("ok") and isinstance(result.get("data"), list):
            for row in result["data"]:
                if isinstance(row, dict):
                    yield name, row


def _excerpt(row, question):
    text = (row.get("snippet") or row.get("content") or "").strip()
    sentences = re.split(r"(?<=[。！？])|(?<=[.!?])\s+|\n+", text)
    # 选取完整句，避免在数值、单位或否定词中间断开。
    options = [s.strip() for s in sentences if 0 < len(s.strip()) <= 180]
    if not options:
        return ""
    question = question[:500]
    words = set(re.findall(r"[a-z0-9]+", question.casefold()))
    words.update(re.findall(r"(?=([\u3400-\u9fff]{2}))", question))
    return max(options, key=lambda s: sum(word in s.casefold() for word in words))


def _experiment(row, question):
    code = row["run_code"]
    names = {key: label for label, key in DIRECTIONS.items()}
    values = []
    for key, value in (row.get("metrics") or {}).items():
        if isinstance(value, (dict, list)) or value is None or len(str(value)) > 80:
            continue
        label = names.get(key, key)
        values.append((label, str(value)))
    focus = [(k, v) for k, v in values if k and k.casefold() in question.casefold()]
    selected = (focus or values)[:5]
    if not selected:
        return f"我找到了实验 {code}，还需要核对这组实验的具体指标。"
    data = "，".join(f"{k} {v}" for k, v in selected)
    note = "其中 ns 表示未达到统计显著。" if any(re.search(r"[（(]ns[）)]", v, re.I) for _, v in selected) else ""
    if len(selected) == 1:
        return f"{code} 的{selected[0][0]}指标为 {selected[0][1]}。{note}"
    return f"{code} 的实验记录显示，{data}。{note}"


def compose(question, meta, reason, *, messages=(), documents=(), note="", write=False):
    """提供可追溯的原句、实测值或明确的资料缺口。审计元数据只记录定位信息。"""
    info = meta["fallback"] = {"reason": reason, "sources": [], "experiments": []}
    checks = meta.get("verification") or {}
    verified = {tuple(pair) for pair in checks.get("accepted", [])}
    runs, tasks, docs = {}, [], list(documents)
    requested = set(RUN.findall(question.upper()))
    if meta.get("facts"):
        runs[meta["facts"]["run_code"]] = meta["facts"]
    for name, row in _records(messages):
        if name == "list_experiments":
            runs[row["run_code"]] = row
        elif name == "list_tasks":
            tasks.append(row)
        elif checks.get("status") not in ("blocked", "checking"):
            key = (row.get("document_id"), row.get("chunk_index"))
            if name != "search_paper_docs" or not checks or key in verified:
                docs.append(row)

    lines = []
    linked = set()
    sources = set()
    for code, row in runs.items():
        if requested and code.upper() not in requested:
            continue
        lines.append(_experiment(row, question))
        if row.get("id") is not None:
            linked.add(row["id"])
        sources.add((row.get("paper_id"), code.upper()))
        info["experiments"].append(code)
        if len(info["experiments"]) == 5:
            break

    seen = set()
    for row in docs:
        doc = row["document_id"]
        if doc in seen or len(seen) >= (5 if documents else 2):
            continue
        quote = _excerpt(row, question)
        location = f"《{row['document_title']}》· {row.get('section_title') or '正文'}（片段 #{row['chunk_index']}）"
        if quote:
            lines.append(f"“{quote}”\n——{location}")
        else:
            lines.append("较长的原文见" + location)
        info["sources"].append([doc, row["chunk_index"]])
        seen.add(doc)

    if re.search("任务|待办|排期", question):
        labels = {}
        for row in tasks:
            # 旧任务有时只填写了来源。仅接受同项目、编号完全相同的备注，不把它当作正式绑定。
            experiment = row.get("experiment_id")
            source = (row.get("source_ref") or "").strip()
            if requested and experiment not in linked:
                if experiment is not None or (row.get("paper_id"), source.upper()) not in sources:
                    continue
            state = "已完成" if row["status"] == "done" else "待办"
            if requested and experiment is None:
                state += f"，来源备注为 {source}"
            labels[row["id"]] = f"「{row['title']}」（{state}）"
            if len(labels) == 3:
                break
        if labels:
            lines.append("已有任务包括" + "、".join(labels.values()) + "。")

    if not note:
        note = NOTES[reason]
        if not lines and reason == "unavailable":
            note = "这次没能收到模型的回复。你的问题还在，可以稍后再试。"
        elif documents and reason == "reference":
            note = "综述中有些出处没通过引用编号校验。以上是所选文献的原文，还不足以比较它们的优劣。"
        elif not lines and reason == "verification":
            note = "这次没能核对回答的出处。请贴出相关原文，或稍后再试。"
        elif not lines and reason in {"conflict", "numbers", "reference", "uncited"}:
            note = "我没找到足以核对这个结论的原文。请贴出相关段落，或告诉我文档标题和章节，我就能逐句核对。"
    if write:
        note += "这次没有提交审批，也没有修改任何记录。"
    lines.append(note)
    return "\n\n".join(lines)
