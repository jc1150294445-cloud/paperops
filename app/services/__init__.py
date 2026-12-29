from contextlib import closing, contextmanager

import psycopg2
from psycopg2 import sql

from app.core.db import connect_db


class PaperNotFoundError(Exception):
    pass

class ExperimentNotFoundError(Exception):
    pass

class PaperCodeConflictError(Exception):
    pass


def is_int32(value: int) -> bool:
    return -(2**31) <= value < 2**31


def check_paper_id_range(paper_id: int | None):
    if paper_id is not None and not is_int32(paper_id):
        raise PaperNotFoundError

def check_experiment_id_range(experiment_id: int | None):
    if experiment_id is not None and not is_int32(experiment_id):
        raise ExperimentNotFoundError

@contextmanager
def write_transaction(connection=None):
    if connection is not None:
        yield connection
        return
    with closing(connect_db()) as conn:
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def filtered_query(query, filters):
    from app.services.access import projects
    conditions = []
    values = []
    allowed = projects()
    if allowed is not None:
        conditions.append(sql.SQL("paper_id = ANY(%s::integer[])"))
        values.append(allowed)
    for column, value in filters.items():
        if value is not None:
            conditions.append(sql.SQL("{} = %s").format(sql.Identifier(column)))
            values.append(value)
    if conditions:
        query += sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions)
    return query + sql.SQL(" ORDER BY id"), values


def update_assignments(changes):
    return sql.SQL(", ").join(
        sql.SQL("{} = %s").format(sql.Identifier(column)) for column in changes
    )


def database_health():
    try:
        with closing(connect_db()) as conn, conn.cursor() as cursor:
            # 执行一条轻量查询以确认数据库可用。
            cursor.execute("SELECT %s", (1,))
            return True
    except psycopg2.Error:
        return False
