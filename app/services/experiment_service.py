from contextlib import closing

from psycopg2 import errors, sql
from psycopg2.extras import Json

from app.core.db import connect_db, timestamp
from app.schemas.experiment import ExperimentCreate, ExperimentWithTasksCreate
from app.services import task_service
from app.services import (
    PaperNotFoundError, check_paper_id_range, filtered_query, is_int32, write_transaction,
)


def create_experiment(experiment: ExperimentCreate, *, connection=None):
    check_paper_id_range(experiment.paper_id)
    try:
        with write_transaction(connection) as conn, conn.cursor() as cursor:
            # 写入实验记录，并把指标字典存为 JSONB。
            cursor.execute(
                """
                INSERT INTO experiment_logs
                    (paper_id, run_code, setup_summary, metrics, conclusion, created_at)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING *
                """,
                (experiment.paper_id, experiment.run_code, experiment.setup_summary,
                 Json(experiment.metrics), experiment.conclusion, timestamp()),
            )
            return cursor.fetchone()
    except errors.ForeignKeyViolation as error:
        raise PaperNotFoundError from error

def create_experiment_with_tasks(payload: ExperimentWithTasksCreate, *, connection=None):
    with write_transaction(connection) as conn:
        experiment = create_experiment(payload.experiment, connection=conn)
        tasks = []
        for task in payload.tasks:
            linked = task.model_copy(update={"paper_id": payload.experiment.paper_id, "experiment_id": experiment["id"]})
            tasks.append(task_service.create_task(linked, connection=conn))
        return {"experiment": experiment, "tasks": tasks}

def list_experiments(paper_id=None, run_code=None):
    if paper_id is not None and not is_int32(paper_id):
        return []
    query, values = filtered_query(
        sql.SQL("SELECT * FROM experiment_logs"),
        {"paper_id": paper_id, "run_code": run_code},
    )
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        # 按论文编号和运行编号筛选实验记录。
        cursor.execute(query, values)
        return cursor.fetchall()


def get_experiment(exp_id: int):
    if not is_int32(exp_id):
        return None
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        # 查询指定编号的实验记录。
        cursor.execute("SELECT * FROM experiment_logs WHERE id = %s", (exp_id,))
        return cursor.fetchone()


def delete_experiment(exp_id: int):
    if not is_int32(exp_id):
        return None
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        # 删除指定实验并返回实际删除的编号。
        cursor.execute("DELETE FROM experiment_logs WHERE id = %s RETURNING id", (exp_id,))
        result = cursor.fetchone()
        conn.commit()
        return None if result is None else result["id"]
