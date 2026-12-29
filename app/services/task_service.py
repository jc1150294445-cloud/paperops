from contextlib import closing

from psycopg2 import errors, sql

from app.core.db import connect_db, timestamp
from app.schemas.task import TaskCreate, TaskUpdate
from app.services import (
    access,
    PaperNotFoundError,
    ExperimentNotFoundError,
    check_experiment_id_range,
    check_paper_id_range,
    filtered_query,
    is_int32,
    update_assignments,
    write_transaction,
)


class TaskConflictError(Exception):
    """其他请求已更新此任务。"""


def serialize_task(row):
    # 工具消息和审批结果也使用同一日期格式，避免 JSONB 序列化日期失败。
    if row and row.get("due_date"):
        row["due_date"] = row["due_date"].isoformat()
    if row:
        row.pop("completed_on", None)
    return row


def check_binding(cur, paper_id, experiment_id):
    if experiment_id is not None:
        cur.execute("SELECT paper_id FROM experiment_logs WHERE id=%s FOR SHARE", (experiment_id,))
        record = cur.fetchone()
        if not record or record["paper_id"] != paper_id:
            raise ExperimentNotFoundError


def create_task(task: TaskCreate, *, connection=None):
    check_paper_id_range(task.paper_id)
    check_experiment_id_range(task.experiment_id)
    try:
        with write_transaction(connection) as conn, conn.cursor() as cursor:
            if access.projects() is not None:
                access.require(task.paper_id, "editor")
            check_binding(cursor, task.paper_id, task.experiment_id)
            # 创建任务，由数据库填入默认待办状态。
            cursor.execute(
                """
                INSERT INTO tasks (title, content, priority, paper_id, task_type, source_ref, created_at, experiment_id, due_date)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
                """,
                (task.title, task.content, task.priority, task.paper_id,
                 task.task_type, task.source_ref, timestamp(), task.experiment_id, task.due_date),
            )
            return serialize_task(cursor.fetchone())
    except errors.ForeignKeyViolation as error:
        if error.diag.constraint_name == "tasks_experiment_id_fkey":
            raise ExperimentNotFoundError from error
        raise PaperNotFoundError from error


def list_tasks(status=None, priority=None, paper_id=None, task_type=None, experiment_id=None):
    if experiment_id is not None and not is_int32(experiment_id):
        return []
    if (paper_id is not None and not is_int32(paper_id)) or (
        priority is not None and not is_int32(priority)
    ):
        return []
    query, values = filtered_query(
        sql.SQL("SELECT * FROM tasks"),
        {"status": status, "priority": priority, "paper_id": paper_id, "task_type": task_type, "experiment_id": experiment_id},
    )
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        # 组合状态、优先级、论文编号和任务类型筛选任务。
        cursor.execute(query, values)
        return [serialize_task(row) for row in cursor.fetchall()]


def get_task(task_id: int):
    if not is_int32(task_id):
        return None
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        # 查询指定编号的任务。
        cursor.execute("SELECT * FROM tasks WHERE id = %s", (task_id,))
        return serialize_task(cursor.fetchone())


def update_task(task_id: int, task: TaskUpdate, *, connection=None, expected_version=None):
    if not is_int32(task_id):
        return None
    changes = task.model_dump(exclude_unset=True, exclude_none=True)
    if expected_version is not None and not is_int32(expected_version):
        raise TaskConflictError
    if "due_date" in task.model_fields_set:
        changes["due_date"] = task.due_date
    if "experiment_id" in task.model_fields_set and task.experiment_id is None:
        changes["experiment_id"] = None
    if not changes:
        current = get_task(task_id)
        if current and expected_version is not None and current["version"] != expected_version:
            raise TaskConflictError
        return current
    check_paper_id_range(task.paper_id)
    check_experiment_id_range(task.experiment_id)
    # 只记录实际完成日。重复勾选不重置日期，重新打开则清除。
    if changes.get("status") == "todo":
        changes["completed_on"] = None
    assignments = update_assignments(changes)
    if changes.get("status") == "done":
        assignments += sql.SQL(
            ", completed_on = CASE WHEN status = 'done' THEN completed_on ELSE CURRENT_DATE END"
        )
    query = sql.SQL("UPDATE tasks SET {}, version = version + 1 WHERE id = %s").format(
        assignments
    )
    params = [*changes.values(), task_id]
    if expected_version is not None:
        query += sql.SQL(" AND version = %s")
        params.append(expected_version)
    try:
        with write_transaction(connection) as conn, conn.cursor() as cursor:
            cursor.execute("SELECT paper_id,experiment_id FROM tasks WHERE id=%s FOR UPDATE", (task_id,))
            prior = cursor.fetchone()
            if not prior:
                return None
            target = changes.get("paper_id", prior["paper_id"])
            if access.projects() is not None:
                access.require(prior["paper_id"], "editor")
                if target != prior["paper_id"]:
                    raise access.Forbidden
            check_binding(cursor, target, changes.get("experiment_id", prior["experiment_id"]))
            # 局部更新任务并返回更新后的记录。
            # 比较版本和写入在同一条 SQL 中完成，避免先查后改的竞争窗口。
            cursor.execute(query + sql.SQL(" RETURNING *"), params)
            updated = cursor.fetchone()
            if not updated and expected_version is not None:
                cursor.execute("SELECT 1 FROM tasks WHERE id = %s", (task_id,))
                if cursor.fetchone():
                    raise TaskConflictError
            return serialize_task(updated)
    except errors.ForeignKeyViolation as error:
        if error.diag.constraint_name == "tasks_experiment_id_fkey":
            raise ExperimentNotFoundError from error
        raise PaperNotFoundError from error


def delete_task(task_id: int):
    if not is_int32(task_id):
        return None
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        # 按编号删除任务并返回实际删除的编号。
        cursor.execute("DELETE FROM tasks WHERE id = %s RETURNING id", (task_id,))
        result = cursor.fetchone()
        conn.commit()
        return None if result is None else result["id"]
