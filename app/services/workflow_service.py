"""PostgreSQL checkpoints. No remote calls while holding row locks."""
from psycopg2 import errors
from psycopg2.extras import Json

from app.schemas.task import TaskCreate
from app.services import PaperNotFoundError, check_paper_id_range, is_int32, task_service, write_transaction


class FlowConflict(Exception):
    pass


def public(row):
    return {k: v for k, v in row.items() if k not in ("token", "available_at")}


def create(body):
    check_paper_id_range(body.paper_id)
    online = body.source == "online"
    try:
        with write_transaction() as conn, conn.cursor() as cur:
            cur.execute("""
                INSERT INTO research_flows (paper_id,topic,source,stage,status)
                VALUES (%s,%s,%s,%s,%s) RETURNING *
            """, (body.paper_id, body.topic, body.source, "search" if online else "select",
                  "queued" if online else "waiting"))
            return public(cur.fetchone())
    except errors.ForeignKeyViolation:
        raise PaperNotFoundError from None


def recent(paper_id):
    if not is_int32(paper_id):
        return []
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT id, topic, stage, status, created_at FROM research_flows
            WHERE paper_id=%s ORDER BY id DESC
        """, (paper_id,))
        return cur.fetchall()


def get(flow_id, paper_id):
    if not all(map(is_int32, (flow_id, paper_id))):
        return None
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM research_flows WHERE id=%s AND paper_id=%s", (flow_id, paper_id))
        row = cur.fetchone()
        return public(row) if row else None


def _references(cur, paper_id, ids):
    if not all(map(is_int32, ids)):
        raise FlowConflict("无效的文档编号")
    cur.execute("""
        SELECT id, source_doi FROM paper_documents
        WHERE paper_id=%s AND doc_type='reference' AND id=ANY(%s::integer[]) FOR SHARE
    """, (paper_id, ids))
    docs = cur.fetchall()
    if len(docs) != len(ids):
        raise FlowConflict("文献已失效或不在当前项目，请重新选择")
    return {(doc["source_doi"] or "").lower() for doc in docs}


def _approve(conn, cur, row):
    data = row["data"]
    _references(cur, row["paper_id"], data["document_ids"])
    plan = data["plan"]
    origin = "工作流 #{} · ".format(row["id"]) + "、".join(
        "文档 #{} 片段 #{}".format(data["sources"][ref]["document_id"], data["sources"][ref]["chunk_index"])
        for ref in data["gap"]["refs"])
    data["task_ids"] = []
    for step in plan["steps"]:
        task = TaskCreate(title=step["title"], paper_id=row["paper_id"], priority=step["priority"],
                          task_type="experiment", source_ref=origin,
                          content=step["deliverable"] + "\n研究方向：" + row["topic"] + "\n指标：" + plan["metric"])
        data["task_ids"].append(task_service.create_task(task, connection=conn)["id"])


def command(flow_id, paper_id, body):
    if not all(map(is_int32, (flow_id, paper_id, body.version))):
        return None
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM research_flows WHERE id=%s AND paper_id=%s FOR UPDATE", (flow_id, paper_id))
        row = cur.fetchone()
        if not row:
            return None
        stage, status, data = row["stage"], row["status"], row["data"]
        if row["version"] != body.version or status in ("completed", "cancelled"):
            raise FlowConflict("工作流已变化，请刷新后重试")
        action = body.action
        if action in ("select", "approve") and not body.approved:
            raise FlowConflict("请先确认本次操作")
        if action == "pause" and status == "running" and not row["pause_requested"]:
            # Do not revoke an in-flight import. Stop before the next external operation.
            cur.execute("""
                UPDATE research_flows SET pause_requested=true, version=version+1, updated_at=now()
                WHERE id=%s RETURNING *
            """, (flow_id,))
            return public(cur.fetchone())
        if action == "pause" and status == "queued":
            status = "paused"
        elif (action, status) in (("resume", "paused"), ("retry", "failed")):
            status = "queued"
        elif action == "cancel" and status != "running":
            status = "cancelled"
        elif action == "reselect" and status in ("failed", "paused", "waiting") and stage != "search":
            stage, status = "select", "waiting"
            data = {k: data[k] for k in ("candidates", "query") if k in data}
        elif action == "select" and stage == "select" and status == "waiting":
            allowed = {c["doi"].lower(): c["doi"] for c in data.get("candidates", [])}
            existing = _references(cur, paper_id, body.document_ids)
            if any(d.lower() not in allowed or d.lower() in existing for d in body.dois):
                raise FlowConflict("请从本轮候选中选择，且不要重复选择库内文献")
            data.update(document_ids=body.document_ids, dois=[allowed[d.lower()] for d in body.dois], imported=[])
            stage, status = ("import" if body.dois else "compare"), "queued"
        elif action == "approve" and stage == "approval" and status == "waiting":
            _approve(conn, cur, row)
            stage, status = "done", "completed"
        else:
            raise FlowConflict("当前阶段不支持此操作，请刷新后重试")
        cur.execute("""
            UPDATE research_flows SET stage=%s, status=%s, data=%s, version=version+1,
                available_at=now(), updated_at=now(), detail='', attempts=0, pause_requested=false, token=NULL
            WHERE id=%s RETURNING *
        """, (stage, status, Json(data), flow_id))
        return public(cur.fetchone())


def claim():
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("""
            WITH due AS (
                SELECT id FROM research_flows WHERE status IN ('queued','running')
                AND available_at<=now() ORDER BY available_at,id FOR UPDATE SKIP LOCKED LIMIT 1
            )
            UPDATE research_flows f SET status=CASE WHEN pause_requested THEN 'paused' ELSE 'running' END,
                pause_requested=false, version=version+1, token=gen_random_uuid(), updated_at=now(),
                available_at=now()+interval '5 minutes', attempts=attempts+1, detail=''
            FROM due WHERE f.id=due.id RETURNING f.*, f.token::text AS lease
        """)
        row = cur.fetchone()
        return row if row and row["status"] == "running" else None


def finish(job, stage, status, data, detail="", delay=0):
    if not is_int32(job["id"]) or not is_int32(delay):
        return False
    with write_transaction() as conn, conn.cursor() as cur:
        # A previous worker cannot overwrite a more recent lease after a restart.
        cur.execute("""
            UPDATE research_flows SET stage=%s,
                status=CASE WHEN pause_requested AND %s='queued' THEN 'paused' ELSE %s END,
                data=%s, detail=%s, token=NULL, pause_requested=false, version=version+1,
                attempts=CASE WHEN %s THEN 0 ELSE attempts END,
                updated_at=now(), available_at=now()+%s*interval '1 second'
            WHERE id=%s AND token=%s AND status='running'
        """, (stage, status, status, Json(data), detail, not detail, delay, job["id"], job["lease"]))
        return cur.rowcount == 1
