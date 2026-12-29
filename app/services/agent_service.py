from contextlib import closing

import psycopg2
from psycopg2.extras import Json

from app.core.db import connect_db, timestamp
from app.services import access, ExperimentNotFoundError, PaperNotFoundError, is_int32, write_transaction


class ActionAlreadyDecidedError(Exception):
    pass


class ActionExecutionError(Exception):
    pass


def save_run(record, pending_actions):
    with write_transaction() as conn, conn.cursor() as cursor:
        # 在同一事务中保存运行记录和本轮待审批动作。
        cursor.execute("""
            INSERT INTO agent_runs (
                request_id, user_message, final_answer, status, model, steps_used,
                prompt_tokens, completion_tokens, total_tokens, duration_ms,
                tool_trace, error_message, created_at, conversation_id, context_paper_id, context_meta, actor_id
            ) VALUES (
                %(request_id)s, %(user_message)s, %(final_answer)s, %(status)s, %(model)s,
                %(steps_used)s, %(prompt_tokens)s, %(completion_tokens)s, %(total_tokens)s,
                %(duration_ms)s, %(tool_trace)s, %(error_message)s, %(created_at)s,\n                %(conversation_id)s, %(context_paper_id)s, %(context_meta)s, %(actor_id)s
            ) RETURNING id
        """, {
            **record, "actor_id": access.actor(), "tool_trace": Json(record["tool_trace"]), "created_at": timestamp(),
            "conversation_id": record.get("conversation_id"), "context_paper_id": record.get("context_paper_id"),
            "context_meta": Json(record.get("context_meta", {})),
        })
        run_id = cursor.fetchone()["id"]
        actions = []
        for action in pending_actions:
            cursor.execute("""
                INSERT INTO agent_pending_actions (run_id, tool_name, arguments, summary, created_at)
                VALUES (%s, %s, %s, %s, %s) RETURNING *
            """, (run_id, action["tool_name"], Json(action["arguments"]), action["summary"], timestamp()))
            actions.append(cursor.fetchone())
        return run_id, actions


# An unassigned legacy run belongs only to the administrator. Private conversations stay private.
VISIBLE = """(actor_id IS NOT DISTINCT FROM %s OR (%s AND actor_id IS NULL))
             AND (%s::integer[] IS NULL OR context_paper_id=ANY(%s))"""


def visibility():
    ids = access.projects()
    return access.actor(), ids is None, ids, ids


def list_runs(limit: int):
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        # 按运行编号倒序读取最近记录。
        cursor.execute("SELECT * FROM agent_runs WHERE " + VISIBLE + " ORDER BY id DESC LIMIT %s", (*visibility(), limit))
        return cursor.fetchall()


def get_run(run_id: int):
    if not is_int32(run_id):
        return None
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        # 读取运行详情和与之关联的审批动作。
        cursor.execute("SELECT * FROM agent_runs WHERE id = %s AND " + VISIBLE, (run_id, *visibility()))
        run = cursor.fetchone()
        if run is None:
            return None
        cursor.execute(
            "SELECT * FROM agent_pending_actions WHERE run_id = %s ORDER BY id", (run_id,)
        )
        return {**run, "pending_actions": cursor.fetchall()}


def decide_action(action_id: int, approved: bool, execute):
    if not is_int32(action_id):
        return None
    with write_transaction() as conn, conn.cursor() as cursor:
        # 锁住审批行，使业务写入和状态更新原子提交，并拒绝重复审批。
        cursor.execute("""
            SELECT a.*,r.context_paper_id FROM agent_pending_actions a JOIN agent_runs r ON r.id=a.run_id
            WHERE a.id=%s AND """ + VISIBLE + " FOR UPDATE OF a", (action_id, *visibility()))
        action = cursor.fetchone()
        if action is None:
            return None
        pid = action.pop("context_paper_id")
        if access.projects() is not None:
            access.require(pid, "editor")
            args = action["arguments"]
            target = args.get("experiment", args)
            if target.get("paper_id", pid) != pid:
                raise access.Forbidden
            if action["tool_name"] == "update_task":
                task_id = args.get("task_id")
                if type(task_id) is not int or not is_int32(task_id):
                    raise access.NotVisible
                cursor.execute("SELECT 1 FROM tasks WHERE id=%s AND paper_id=%s FOR UPDATE", (task_id,pid))
                if not cursor.fetchone():
                    raise access.NotVisible
        if action["status"] != "pending":
            raise ActionAlreadyDecidedError

        status, result = "rejected", {}
        if approved:
            cursor.execute("SAVEPOINT agent_action_write")
            try:
                result = execute(action["tool_name"], action["arguments"], conn)
                status = "executed"
            except (ActionExecutionError, PaperNotFoundError, ExperimentNotFoundError, psycopg2.Error) as error:
                cursor.execute("ROLLBACK TO SAVEPOINT agent_action_write")
                status = "failed"
                if isinstance(error, PaperNotFoundError):
                    error_text = "找不到关联论文"
                elif isinstance(error, ExperimentNotFoundError):
                    error_text = "找不到关联实验"
                else:
                    error_text = "无法执行该审批动作"
                result = {"error": error_text}

        cursor.execute("""
            UPDATE agent_pending_actions SET status = %s, result = %s, decided_at = %s
            WHERE id = %s RETURNING *
        """, (status, Json(result), timestamp(), action_id))
        return cursor.fetchone()


def conversation_runs(conversation_id, paper_id, *, memory=False):
    """会话与论文共同限定范围，跨论文使用相同 UUID 也不共享上下文。"""
    if paper_id is not None and not is_int32(paper_id):
        return []
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        cursor.execute("""
            SELECT * FROM agent_runs
            WHERE """ + VISIBLE + """ AND conversation_id = %s AND context_paper_id IS NOT DISTINCT FROM %s
              AND (NOT %s OR status = 'completed')
            ORDER BY id DESC LIMIT %s
        """, (*visibility(), str(conversation_id), paper_id, memory, 4 if memory else 30))
        rows = cursor.fetchall()[::-1]
        if rows and not memory:
            cursor.execute("""
                SELECT * FROM agent_pending_actions WHERE run_id = ANY(%s) ORDER BY id
            """, ([row["id"] for row in rows],))
            by_id = {row["id"]: [] for row in rows}
            for action in cursor.fetchall():
                by_id[action["run_id"]].append(action)
            for row in rows:
                row["pending_actions"] = by_id[row["id"]]
        return rows


def evidence_version(paper_id):
    """只比较行标识与 PostgreSQL 行版本，不重新加载正文和指标。"""
    if paper_id is not None and not is_int32(paper_id):
        return None
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        cursor.execute("""
            SELECT md5(COALESCE(string_agg(kind || id::text || ':' || rev, ',' ORDER BY kind, id), '')) AS version
            FROM (
                SELECT 'e' AS kind, id, xmin::text AS rev, paper_id FROM experiment_logs
                UNION ALL SELECT 't', id, xmin::text, paper_id FROM tasks
                UNION ALL SELECT 'd', id, xmin::text, paper_id FROM paper_documents
                UNION ALL SELECT 'p', id, xmin::text, id FROM papers
                UNION ALL SELECT 'm', id, xmin::text, paper_id FROM project_memories
            ) versions WHERE %s::integer IS NULL OR paper_id = %s
        """, (paper_id, paper_id))
        return cursor.fetchone()["version"]
