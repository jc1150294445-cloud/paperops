from contextlib import closing

from psycopg2 import errors, sql

from app.core.db import connect_db, timestamp
from app.schemas.paper import PaperCreate, PaperUpdate
from app.services import access, PaperCodeConflictError, is_int32, update_assignments


def create_paper(paper: PaperCreate):
    try:
        with closing(connect_db()) as conn, conn.cursor() as cursor:
            # 新建论文并返回完整记录。
            cursor.execute(
                """
                INSERT INTO papers (code, title, target_tier, status, current_version, notes, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *
                """,
                (paper.code, paper.title, paper.target_tier, paper.status,
                 paper.current_version, paper.notes, timestamp()),
            )
            result = cursor.fetchone()
            if access.projects() is not None:
                cursor.execute("INSERT INTO project_members(paper_id,user_id,role) VALUES (%s,%s,'owner')",
                               (result["id"], access.actor()))
            conn.commit()
            return result
    except errors.UniqueViolation as error:
        raise PaperCodeConflictError from error


def list_papers():
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        # 按编号列出论文。
        allowed = access.projects()
        cursor.execute("SELECT * FROM papers WHERE %s::integer[] IS NULL OR id=ANY(%s) ORDER BY id",
                       (allowed, allowed))
        return cursor.fetchall()


def get_paper(paper_id: int):
    if not is_int32(paper_id):
        return None
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        # 查询指定编号的论文。
        cursor.execute("SELECT * FROM papers WHERE id = %s", (paper_id,))
        return cursor.fetchone()


def update_paper(paper_id: int, paper: PaperUpdate):
    if not is_int32(paper_id):
        return None
    changes = paper.model_dump(exclude_unset=True, exclude_none=True)
    if not changes:
        return get_paper(paper_id)
    query = sql.SQL("UPDATE papers SET {} WHERE id = %s RETURNING *").format(
        update_assignments(changes)
    )
    try:
        with closing(connect_db()) as conn, conn.cursor() as cursor:
            # 仅写入请求提供的非空论文属性。
            cursor.execute(query, (*changes.values(), paper_id))
            result = cursor.fetchone()
            conn.commit()
            return result
    except errors.UniqueViolation as error:
        raise PaperCodeConflictError from error
