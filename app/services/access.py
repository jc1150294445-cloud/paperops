"""Request-local access scope. Offline jobs have no web principal and use their explicit project IDs."""
from contextvars import ContextVar
from dataclasses import dataclass

from app.services import is_int32, write_transaction


@dataclass(frozen=True)
class Principal:
    id: int
    username: str
    admin: bool
    roles: dict[int, str]
    jti: str


current = ContextVar("paperops_principal", default=None)
RANK = {"viewer": 1, "editor": 2, "owner": 3}


class Forbidden(Exception):
    pass


class NotVisible(Exception):
    pass


class Conflict(Exception):
    pass


def actor():
    user = current.get()
    return user.id if user else None


def projects():
    user = current.get()
    return sorted(user.roles) if user and not user.admin else None


def require_admin():
    user = current.get()
    if not user or not user.admin:
        raise Forbidden


def require(pid, minimum="viewer"):
    user = current.get()
    if not user:
        raise Forbidden
    if user.admin:
        return
    if pid is None or not is_int32(pid) or pid not in user.roles:
        raise NotVisible
    if RANK[user.roles[pid]] < RANK[minimum]:
        raise Forbidden


def resource(kind, record_id, minimum="viewer"):
    if current.get() and current.get().admin:
        return
    if not is_int32(record_id):
        raise NotVisible
    queries = {
        "experiment": "SELECT paper_id FROM experiment_logs WHERE id=%s",
        "document": "SELECT paper_id FROM paper_documents WHERE id=%s",
        "task": "SELECT paper_id FROM tasks WHERE id=%s",
    }
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute(queries[kind], (record_id,))
        row = cur.fetchone()
        if not row:
            raise NotVisible
        require(row["paper_id"], minimum)
