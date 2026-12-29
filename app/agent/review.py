"""只读综述：按篇取证，两路并行，最后核对引用编号。"""
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from time import perf_counter

from app.agent import citations, grounded_reply, team
from app.agent.llm_client import TOKEN_FIELDS
from app.core import config
from app.services.document_service import review_sources


def check_refs(text, evidence, ids):
    refs = list(dict.fromkeys(re.findall(r"\[(S[0-9]+)\]", text)))
    unknown = [ref for ref in refs if ref not in evidence]
    cited = {evidence[ref]["document_id"] for ref in refs if ref in evidence}
    missing = [doc_id for doc_id in ids if doc_id not in cited]
    return refs, unknown, missing


def synthesize(client, question, paper_id, ids, usage, trace, meta, *, skill_prompt=""):
    if config.AGENT_MAX_STEPS < 3:
        return "文献综述需要至少 3 步，请调整 Agent 步数上限。"
    progress = {"tool_name": "review_sources", "label": "正在逐篇检索原文证据"}
    yield "tool_start", progress
    start = perf_counter()
    rows = review_sources(paper_id, ids, question)
    evidence = {f"S{i}": row for i, row in enumerate(rows, 1)}
    sources = [{**{k: v for k, v in row.items() if k not in ("snippet", "score")}, "ref": ref}
               for ref, row in evidence.items()]
    summary = {"count": len(rows), "sources": sources, "ok": bool(rows)}
    entry = {"tool_name": progress["tool_name"], "arguments": {"document_ids": ids, "paper_id": paper_id},
             "result_summary": summary, "duration_ms": round((perf_counter() - start) * 1000, 2)}
    trace.append(entry)
    yield "tool_result", {**progress, "ok": bool(rows), "duration_ms": entry["duration_ms"],
                          "result_summary": summary}
    if not rows:
        return "所选参考文献已失效、缺少正文或不属于当前项目，请重新选择。"
    roles = ["methods", "benchmarks", "synthesis"]
    stats = meta["team"] = {"actual": "multi", "roles": roles, "agents": []}

    def finish(record):
        stats["agents"].append(record)
        for key in TOKEN_FIELDS:
            usage[key] += record[key]
        return "agent_result", record

    reports = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {}
        for role in roles[:2]:
            yield "agent_start", {"role": role, "label": team.ROLES[role][0]}
            futures[pool.submit(team.invoke, client, role, question, evidence, [])] = role
        for future in as_completed(futures):
            result, record = future.result()
            yield finish(record)
            if result:
                reports[futures[future]] = result.content[:2500]
    if not reports:
        answer = grounded_reply.compose(question, meta, "unavailable", documents=rows)
        raise grounded_reply.IncompleteReply("分析专家暂时不可用，请稍后重试", answer)
    yield "agent_start", {"role": "synthesis", "label": team.ROLES["synthesis"][0]}
    result, record = team.invoke(client, "synthesis", question, {"证据": evidence, "专家意见": reports},
                                 [], skill_prompt=skill_prompt)
    yield finish(record)
    if not result:
        answer = grounded_reply.compose(question, meta, "unavailable", documents=rows)
        raise grounded_reply.IncompleteReply("综述核验服务暂时不可用", answer)
    refs, unknown, missing = check_refs(result.content, evidence, ids)
    unsupported, contradictions = citations.review_issues(result.content, evidence)
    nli = citations.review_semantics(result.content, evidence) if refs and not (
        unknown or unsupported or contradictions) else {}
    needs_repair = unknown or missing or unsupported or contradictions or nli.get("status") == "conflict"
    if needs_repair and len(stats["agents"]) < config.AGENT_MAX_STEPS:
        roles.append("repair")
        yield "agent_start", {"role": "repair", "label": team.ROLES["repair"][0]}
        revised, record = team.invoke(client, "repair", question, {
            "证据": evidence, "初稿": result.content[:4500],
            "语义冲突句数": nli.get("conflicts", 0),
            "无同句原文支持的数值个数": unsupported, "指标或显著性冲突": contradictions,
            "未知引用": unknown[:20], "尚未引用的文档编号": missing,
        }, [], skill_prompt=skill_prompt)
        accepted = False
        if revised:
            new_refs, invalid, uncovered = check_refs(revised.content, evidence, ids)
            if (new_refs and not invalid and len(uncovered) <= len(missing)
                    and not any(citations.review_issues(revised.content, evidence))):
                updated = citations.review_semantics(revised.content, evidence)
                cleared = nli.get("status") != "conflict" or updated.get("status") == "supported"
                if cleared and updated.get("status") != "conflict":
                    unsupported = contradictions = 0
                    result, refs, unknown, nli = revised, new_refs, invalid, updated
                    accepted = True
        record["accepted"] = accepted
        record["ok"] = accepted
        yield finish(record)
    blocked = not refs or unknown or unsupported or contradictions or nli.get("status") == "conflict"
    meta["citations"] = {
        "status": "blocked" if blocked else "matched", "nli": nli,
        "matched": [[evidence[r]["document_id"], evidence[r]["chunk_index"]] for r in refs if r in evidence],
        "contradictions": contradictions, "invalid": len(unknown), "unsupported_numbers": unsupported,
    }
    if blocked:
        reason = grounded_reply.citation_reason(meta["citations"])
        return grounded_reply.compose(question, meta, reason, documents=rows)
    cited = {evidence[ref]["document_id"] for ref in refs}
    warnings = []
    if len(cited) != len(ids):
        warnings.append(f"仅引用 {len(cited)}/{len(ids)} 篇，未覆盖全部所选文献。")
    if len(reports) < 2:
        warnings.append("一位分析专家未完成，以下综述仅供参考。")
    bibliography = []
    for ref in refs:
        row = evidence[ref]
        doi = " · " + row["source_doi"] if row["source_doi"] else ""
        bibliography.append(f"[{ref}] 《{row['document_title']}》· {row['section_title']} "
                            f"（片段 #{row['chunk_index']}）{doi}")
    return "\n\n".join([*warnings, result.content, "引用定位\n" + "\n".join(bibliography)])
