"""Bounded, opt-in project extraction. No database connection is held during model calls."""
import hashlib

from psycopg2.extras import Json

from app.core import config
from app.services import is_int32, write_transaction


class BuildConflict(Exception):
    pass


def available():
    return bool(config.LLM_API_KEY and config.LLM_BASE_URL)


def destination():
    # Pause rather than forward approved documents to a changed endpoint or model.
    return hashlib.sha256((config.LLM_BASE_URL + "\n" + config.LLM_MODEL).encode()).hexdigest()


def begin(paper_id, body):
    if not is_int32(paper_id) or (body.document_id is not None and not is_int32(body.document_id)):
        return None
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM papers WHERE id=%s FOR UPDATE", (paper_id,))
        if not cur.fetchone():
            return None
        cur.execute("SELECT status FROM graph_builds WHERE paper_id=%s FOR UPDATE", (paper_id,))
        prior = cur.fetchone()
        cur.execute("""
            SELECT 1 FROM graph_extractions x JOIN document_chunks c ON c.id=x.chunk_id
            WHERE c.paper_id=%s AND x.status='running' LIMIT 1
        """, (paper_id,))
        if cur.fetchone() or prior and prior["status"] == "active":
            raise BuildConflict("本项目已有构图任务，请先停止或等待完成。")
        if body.document_id is not None:
            cur.execute("SELECT id FROM paper_documents WHERE paper_id=%s AND id=%s", (paper_id, body.document_id))
            if not cur.fetchone():
                return None
        # A one-shot grant covers only the selected snapshot. A watch can consume future chunks.
        cur.execute("""
            SELECT c.id, c.xmin::text AS version FROM document_chunks c
            JOIN paper_documents d ON d.id=c.document_id AND d.paper_id=c.paper_id
            LEFT JOIN graph_extractions x ON x.chunk_id=c.id
            WHERE c.paper_id=%s AND (%s::integer IS NULL OR d.id=%s)
              AND (x.status IS NULL OR x.status='failed')
            ORDER BY d.id DESC, c.chunk_index LIMIT %s
        """, (paper_id, body.document_id, body.document_id, body.budget))
        versions = {r["id"]: r["version"] for r in cur.fetchall()}
        ids = list(versions)
        remaining = body.budget if body.watch else len(ids)
        if not remaining:
            raise BuildConflict("所选文档没有待抽取的片段。")
        cur.execute("""
            INSERT INTO graph_builds(paper_id, watch, remaining, chunk_ids, versions, destination, status)
            VALUES (%s,%s,%s,%s,%s,%s,'active')
            ON CONFLICT (paper_id) DO UPDATE SET watch=excluded.watch, remaining=excluded.remaining,
                chunk_ids=excluded.chunk_ids, versions=excluded.versions, destination=excluded.destination, status='active', updated_at=now()
        """, (paper_id, body.watch, remaining, ids, Json(versions), destination()))
        return {"remaining": remaining, "watch": body.watch}


def stop(paper_id):
    if not is_int32(paper_id):
        return None
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("""
            UPDATE graph_builds SET status='stopped', remaining=0 WHERE paper_id=%s RETURNING paper_id
        """, (paper_id,))
        return cur.fetchone()


def claim():
    with write_transaction() as conn, conn.cursor() as cur:
        # Do not replay a paid request after a crash. A fresh approval is required.
        cur.execute("""
            WITH expired AS (
                UPDATE graph_extractions SET status='failed', detail='请求超时或服务曾中断，请检查后重新授权。'
                WHERE status='running' AND started_at < now() - interval '5 minutes' RETURNING chunk_id
            )
            UPDATE graph_builds SET status='failed', remaining=0 WHERE paper_id IN
                (SELECT paper_id FROM document_chunks JOIN expired ON id=chunk_id)
        """)
        cur.execute("""
            SELECT b.* FROM graph_builds b WHERE b.status='active' AND b.remaining>0
            AND NOT EXISTS (
                SELECT 1 FROM graph_extractions x JOIN document_chunks c ON c.id=x.chunk_id
                WHERE c.paper_id=b.paper_id AND x.status='running'
            )
            AND (NOT b.watch OR EXISTS (
                SELECT 1 FROM document_chunks c
                JOIN paper_documents d ON d.id=c.document_id AND d.paper_id=c.paper_id
                LEFT JOIN graph_extractions x ON x.chunk_id=c.id
                WHERE c.paper_id=b.paper_id AND (x.status IS NULL OR x.status='failed' AND c.id=ANY(b.chunk_ids))
            ))
            ORDER BY b.updated_at, b.paper_id LIMIT 1 FOR UPDATE SKIP LOCKED
        """)
        build = cur.fetchone()
        if not build:
            return None
        pid = build["paper_id"]
        if not available() or build["destination"] != destination():
            cur.execute("UPDATE graph_builds SET status='config_changed', remaining=0 WHERE paper_id=%s", (pid,))
            return None
        cur.execute("""
            SELECT c.id, c.content FROM document_chunks c
            JOIN paper_documents d ON d.id=c.document_id AND d.paper_id=c.paper_id
            LEFT JOIN graph_extractions x ON x.chunk_id=c.id
            WHERE c.paper_id=%s AND (c.id=ANY(%s) OR %s AND x.status IS NULL)
              AND (%s OR c.xmin::text=(%s::jsonb ->> c.id::text))
              AND (x.status IS NULL OR x.status='failed')
            ORDER BY d.id DESC, c.chunk_index LIMIT 1 FOR SHARE OF c
        """, (pid, build["chunk_ids"], build["watch"], build["watch"], Json(build["versions"])))
        chunk = cur.fetchone()
        if not chunk:
            cur.execute("UPDATE graph_builds SET status='complete', remaining=0 WHERE paper_id=%s", (pid,))
            return None
        cur.execute("""
            UPDATE graph_builds SET remaining=remaining-1, updated_at=now(),
                chunk_ids=array_remove(chunk_ids,%s),
                status=CASE WHEN remaining=1 THEN 'complete' ELSE 'active' END
            WHERE paper_id=%s
        """, (chunk["id"], pid))
        cur.execute("""
            INSERT INTO graph_extractions(chunk_id,model,status) VALUES (%s,%s,'running')
            ON CONFLICT (chunk_id) DO UPDATE SET token=gen_random_uuid(), model=excluded.model,
                status='running', started_at=now(), detail='' WHERE graph_extractions.status='failed'
            RETURNING token::text
        """, (chunk["id"], config.LLM_MODEL))
        return {**chunk, "paper_id": pid, "token": cur.fetchone()["token"]}


def finish(job, relations=(), rejected=0, error=""):
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("""
            UPDATE graph_extractions SET status=%s, detail=%s, rejected=%s
            WHERE chunk_id=%s AND token=%s AND status='running' RETURNING chunk_id
        """, ("failed" if error else "ready", error, rejected, job["id"], job["token"]))
        if not cur.fetchone():
            return False
        if error:
            cur.execute("""
                UPDATE graph_builds SET status='failed', remaining=0 WHERE paper_id=%s AND status IN ('active','complete')
            """, (job["paper_id"],))
        else:
            cur.executemany("""
                INSERT INTO graph_relations(chunk_id,subject,subject_kind,predicate,object_name,object_kind,quote)
                VALUES (%s,%s,%s,%s,%s,%s,%s)
            """, [(job["id"], r.subject, r.subject_kind, r.predicate, r.object_name, r.object_kind, r.quote)
                  for r in relations])
        return True


def overview(paper_id, offset=0):
    if not is_int32(paper_id) or not is_int32(offset) or offset < 0:
        return None
    with write_transaction() as conn, conn.cursor() as cur:
        conn.set_session(isolation_level="REPEATABLE READ", readonly=True)
        cur.execute("""
            SELECT b.status,b.watch,b.remaining FROM papers p LEFT JOIN graph_builds b ON p.id=b.paper_id
            WHERE p.id=%s
        """, (paper_id,))
        build = cur.fetchone()
        if not build:
            return None
        cur.execute("""
            SELECT d.id,d.title,count(c.id) AS total,
                count(*) FILTER (WHERE x.status='ready') AS ready,
                count(*) FILTER (WHERE x.status='running') AS running,
                count(*) FILTER (WHERE x.status='failed') AS failed,
                max(x.detail) AS detail, coalesce(sum(x.rejected),0) AS rejected
            FROM paper_documents d
            LEFT JOIN document_chunks c ON c.document_id=d.id AND c.paper_id=d.paper_id
            LEFT JOIN graph_extractions x ON x.chunk_id=c.id
            WHERE d.paper_id=%s GROUP BY d.id ORDER BY d.id DESC
        """, (paper_id,))
        docs = cur.fetchall()
        cur.execute("""
            SELECT r.id, r.subject,r.predicate,r.object_name,r.review,r.quote,
                   c.document_id,c.section_title,c.chunk_index,d.title,x.model,count(*) OVER () AS total
            FROM graph_relations r JOIN document_chunks c ON c.id=r.chunk_id
            JOIN paper_documents d ON d.id=c.document_id AND d.paper_id=c.paper_id
            JOIN graph_extractions x ON x.chunk_id=c.id
            WHERE c.paper_id=%s ORDER BY r.id DESC LIMIT 20 OFFSET %s
        """, (paper_id, offset))
        items = cur.fetchall()
        return {**build, "available": available(), "documents": docs, "items": items,
                "total": items[0]["total"] if items else 0}


def review(paper_id, relation_id, state):
    if not is_int32(paper_id) or not is_int32(relation_id):
        return None
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("""
            UPDATE graph_relations r SET review=%s FROM document_chunks c
            JOIN paper_documents d ON d.id=c.document_id AND d.paper_id=c.paper_id
            WHERE r.id=%s AND c.id=r.chunk_id AND c.paper_id=%s RETURNING r.id,r.review
        """, (state, relation_id, paper_id))
        return cur.fetchone()
