"""PostgreSQL 是任务状态的唯一来源。事务只覆盖领取或更新，不跨网络请求。"""
from psycopg2 import errors

from app.services import (PaperNotFoundError, check_paper_id_range, fulltext_service,
                          is_int32, write_transaction)


def enqueue(paper_id, dois):
    check_paper_id_range(paper_id)
    unique = {doi.lower(): doi for doi in dois}
    ids = []
    try:
        with write_transaction() as conn, conn.cursor() as cur:
            for key in sorted(unique):
                cur.execute("""
                    INSERT INTO import_jobs(paper_id, doi) VALUES (%s, %s)
                    ON CONFLICT (paper_id, lower(doi)) WHERE status IN ('queued','running')
                    DO UPDATE SET doi=import_jobs.doi RETURNING id
                """, (paper_id, unique[key]))
                ids.append(cur.fetchone()["id"])
    except errors.ForeignKeyViolation:
        raise PaperNotFoundError from None
    return ids


def recent(paper_id=None):
    from app.services.access import projects
    if paper_id is not None and not is_int32(paper_id):
        return []
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT id, paper_id, doi, status, attempts, detail, created_at
            FROM import_jobs WHERE (%s::integer IS NULL OR paper_id=%s)
              AND (%s::integer[] IS NULL OR paper_id=ANY(%s))
            ORDER BY (status IN ('queued','running')) DESC, id DESC LIMIT 50
        """, (paper_id, paper_id, projects(), projects()))
        return cur.fetchall()


def reserve():
    # 发送后未被消费的任务可重新投递。旧消息中的令牌将失效。
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("""
            WITH due AS (
                SELECT id FROM import_jobs WHERE status IN ('queued','running') AND available_at <= now()
                ORDER BY available_at, id FOR UPDATE SKIP LOCKED LIMIT 1
            )
            UPDATE import_jobs j SET token=gen_random_uuid(), available_at=now()+interval '90 seconds',
                status='queued', detail='等待后台处理'
            FROM due WHERE j.id=due.id RETURNING j.id, j.token::text AS token
        """)
        return cur.fetchone()


def finish(job_id, token, status, detail, delay=0):
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("""
            UPDATE import_jobs SET status=%s, detail=%s, token=NULL,
                available_at=now()+%s * interval '1 second'
            WHERE id=%s AND token=%s
        """, (status, detail, delay, job_id, token))


def process(job_id, token):
    if not is_int32(job_id):
        return
    with write_transaction() as conn, conn.cursor() as cur:
        cur.execute("""
            UPDATE import_jobs SET status='running', attempts=attempts+1,
                available_at=now()+interval '4 minutes', detail='正在下载和解析'
            WHERE id=%s AND token=%s AND status='queued'
            RETURNING paper_id, doi, attempts
        """, (job_id, token))
        job = cur.fetchone()
    if not job:
        return
    delay = 0
    try:
        result = fulltext_service.import_work(job["paper_id"], job["doi"])
        status = "created" if result["created"] else "existing"
        detail = f"{result['title']} · {result['chunk_count']} 个片段"
        if result.get("skipped_pages"):
            detail += " · 未识别页码 " + ", ".join(map(str, result["skipped_pages"]))
    except fulltext_service.ImportFailure as error:
        status, detail = "failed", str(error)
        if isinstance(error, fulltext_service.TemporaryFailure) and job["attempts"] < 3:
            delay = 15 * job["attempts"]
            status, detail = "queued", f"暂时不可用，{delay} 秒后重试"
    except Exception:
        status, detail = "failed", "导入未完成，请稍后重试。"
    finish(job_id, token, status, detail, delay)
