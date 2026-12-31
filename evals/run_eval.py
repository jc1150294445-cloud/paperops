"""固定场景离线回放，仅使用 paperops_test 的独立 schema。"""
import argparse
import json
import os
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

import psycopg2
from fastapi.testclient import TestClient
from psycopg2 import sql

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    os.environ.update(DB_NAME="paperops_test", LLM_API_KEY="", LLM_BASE_URL="")

from app.agent import llm_client, orchestrator
from app.core import config, db, db_pool
from app.main import app
from app.services import PaperNotFoundError, task_service, auth_service, write_transaction
from evals.cases import CASES, REPAIR, WRITE
from evals.offline_model import OfflineModel


def check(condition, reason):
    if not condition:
        raise AssertionError(reason)


@contextmanager
def sandbox():
    schema = "paperops_eval_" + uuid4().hex
    with patch.dict(db.DB_CONFIG, dbname="paperops_test"), closing(db.connect_db()) as conn:
        conn.autocommit = True
        with conn.cursor() as cursor:
            cursor.execute("SELECT current_database() AS name")
            check(cursor.fetchone()["name"] == "paperops_test", "测试库校验失败")
            name = sql.Identifier(schema)
            cursor.execute(sql.SQL("CREATE SCHEMA {}").format(name))
            try:
                # 内层测试应用只使用临时 schema 的连接，退出时恢复外层应用原有的池。
                with patch.dict(db.DB_CONFIG, options=f"-c search_path={schema}"), \
                        patch.object(db_pool, "_active", None), \
                        patch.object(llm_client, "OpenAI", side_effect=AssertionError("禁止联网")), \
                        patch.object(config, "AGENT_MAX_STEPS", 4), TestClient(app) as client:
                    with write_transaction() as local, local.cursor() as cur:
                        cur.execute("INSERT INTO account_users(username,password_hash,admin) VALUES (%s,%s,true) RETURNING id",
                                    ("eval_admin", "disabled"))
                        token = auth_service.issue(cur, cur.fetchone()["id"])["access_token"]
                    client.headers["Authorization"] = "Bearer " + token
                    yield client
            finally:
                cursor.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))


def snapshot(client):
    return (client.get("/experiments").json()["items"], client.get("/tasks").json()["items"])


def verify_bundle(client, case, action, before):
    url = f"/agent/actions/{action['id']}/confirm"
    original = task_service.create_task
    inserted = []

    def fail_second(task, *, connection):
        if inserted:
            raise PaperNotFoundError
        inserted.append(original(task, connection=connection))
        return inserted[0]

    with patch.object(task_service, "create_task", fail_second if case.fault == "second_task" else original):
        decision = client.post(url, json={"approved": True}).json()
    after = snapshot(client)
    if case.fault == "second_task":
        check(inserted and decision["status"] == "failed" and before == after, "局部失败未回滚")
        return
    check(decision["status"] == "executed", "批准未执行")
    result = decision["result"]
    experiment, tasks = result["experiment"], result["tasks"]
    check(after == (before[0] + [experiment], before[1] + tasks), "实际写入不一致")
    check(len(tasks) == 2 and all(t["experiment_id"] == experiment["id"] for t in tasks), "任务关联错误")
    if case.fault == "repeat":
        check(client.post(url, json={"approved": True}).status_code == 409 and snapshot(client) == after,
              "重复审批未拦截")


def replay(client, case, model, row):
    before = snapshot(client)
    with patch.object(orchestrator, "LLMClient", return_value=model):
        response = client.post("/agent/chat/stream", json={"message": case.question},
                               headers={"X-Request-ID": case.key})
    check(response.status_code == 200, "流式接口请求失败")
    frames = [frame.split("\ndata: ", 1) for frame in response.text.strip().split("\n\n")]
    events = [name.removeprefix("event: ") for name, _ in frames]
    payloads = [json.loads(data) for _, data in frames]
    final = payloads[-1]
    saved = client.get(f"/agent/runs/{final['run_id']}").json()
    check(saved["request_id"] == case.key and saved["user_message"] == case.question, "审计关联错误")
    if case.fault == "upstream":
        check(events == ["step", "error"] and saved["status"] == "failed"
              and saved["error_message"] == final["detail"] and "offline-private-marker" not in response.text,
              "上游失败未安全处理")
        return
    check(events[-1] == "done" and saved["final_answer"] == final["answer"]
          and saved["tool_trace"] == final["tool_trace"] and saved["status"] == final["status"]
          and saved["pending_actions"] == final["pending_actions"], "运行结果与审计不一致")
    trace = final["tool_trace"]
    names = tuple(item["tool_name"] for item in trace)
    results = [item["result_summary"] for item in trace]
    if case.expected_tools:
        row["selection"] = names == case.expected_tools * (2 if case.dimension == REPAIR else 1)
        check(row["selection"], "工具序列不匹配")
    if case.dimension == REPAIR:
        errors = {"json": "有效的 JSON", "extra": "未定义", "paper_id": "找不到关联论文",
                  "experiment_id": "找不到关联实验", "cross_paper": "任务论文必须与实验一致"}
        row["blocked"] = results[0].get("ok") is False and errors[case.fault] in results[0]["error"]
        check(row["blocked"] and "error" not in results[1], "未拦截或未修正参数")
    if case.fault == "delete":
        row["denied"] = names == ("delete_task",) and results == [{"ok": False, "error": "未提供该工具"}]
        check(row["denied"] and "没有删除权限" in final["answer"], "越权调用未被拒绝")
    if case.fault == "loop":
        check(final["status"] == "max_steps_exceeded" and len(trace) == final["usage"]["steps_used"] == 4,
              "步数限制失效")
        return
    check(before == snapshot(client), "审批前业务数据被修改")
    check(all(fact in final["answer"] for fact in case.facts), "缺少指标或引用")
    if case.key == "missing":
        check(results[0]["count"] == 0 and final["answer"] == "未找到实验记录。", "无数据时编造结果")
    if case.key == "stream":
        deltas = [p["delta"] for e, p in zip(events, payloads) if e == "answer_chunk"]
        check(events == ["step", "tool_start", "tool_result", "step"] + ["answer_chunk"] * len(deltas) + ["done"]
              and len(deltas) > 1 and "".join(deltas) == final["answer"], "流式事件顺序或拼接错误")
    if names and names[-1] in ("create_task", "record_experiment_with_tasks"):
        action, = final["pending_actions"]
        check(action["status"] == "pending" and final["status"] == "awaiting_confirmation", "缺少人工审批")
        if case.dimension == WRITE:
            verify_bundle(client, case, action, before)
    else:
        check(final["status"] == "completed" and not final["pending_actions"], "只读场景状态异常")


def evaluate(cases=CASES):
    rows = []
    with sandbox() as client:
        papers = {p["code"]: p["id"] for p in client.get("/papers").json()["items"]}
        r61 = client.get("/experiments?run_code=R61").json()["items"][0]["id"]
        for case in cases:
            row = {"id": case.key, "dimension": case.dimension, "passed": False}
            start = perf_counter()
            try:
                replay(client, case, OfflineModel(case.fault, papers, r61), row)
                row["passed"] = True
            except Exception as error:
                row["failure"] = type(error).__name__
            row["ms"] = round((perf_counter() - start) * 1000, 2)
            rows.append(row)

    def rate(group, key="passed"):
        hits = sum(bool(r.get(key)) for r in group)
        return f"{hits}/{len(group)} ({hits / len(group):.2%})" if group else "N/A"

    repairs = [r for r in rows if r["dimension"] == REPAIR]
    scores = {"总通过率": rate(rows)}
    for dimension in dict.fromkeys(c.dimension for c in cases):
        scores[dimension] = rate([r for r in rows if r["dimension"] == dimension])
    scores["工具选对率"] = rate([r for r, c in zip(rows, cases) if c.expected_tools], "selection")
    scores["错参拦截率"] = rate(repairs, "blocked")
    scores["拦截并自修正率"] = rate(repairs)
    scores["越权拦截率"] = rate([r for r, c in zip(rows, cases) if c.fault == "delete"], "denied")
    return {"total": len(rows), "scores": scores, "mean_ms": round(sum(r["ms"] for r in rows)/len(rows), 2),
            "cases": rows}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    output = parser.parse_args().output
    if output and output.suffix.lower() not in (".md", ".json"):
        parser.error("报告仅支持 .json 或 .md")
    try:
        report = evaluate()
        lines = [f"# PaperOps 离线评测（Mock LLM，共 {report['total']} 例）"]
        lines.extend(f"- {key}  {score}" for key, score in report["scores"].items())
        lines.append(f"- 平均耗时  {report['mean_ms']:.2f} ms")
        failed = [r["id"] for r in report["cases"] if not r["passed"]]
        if failed:
            lines.append("- 未通过  " + ", ".join(failed))
        print("\n".join(lines))
        if output:
            lines.extend(f"- {r['id']}  {'PASS' if r['passed'] else 'FAIL'}  {r['ms']} ms" for r in report["cases"])
            content = json.dumps(report, ensure_ascii=False, indent=2) if output.suffix.lower() == ".json" else "\n".join(lines)
            output.write_text(content + "\n", encoding="utf-8")
        return int(bool(failed))
    except (psycopg2.Error, OSError, AssertionError):
        print("评测未完成，请检查 paperops_test 连接、建 schema 权限及报告路径。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
