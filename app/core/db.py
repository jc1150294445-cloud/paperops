import logging

from app.core.access_db import prepare_access
from contextlib import closing
from datetime import datetime

import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json, RealDictCursor

from app.core.config import DB_CONFIG
from app.core import config, semantic


vector_ready = False


def prepare_vector(cursor):
    """Optional extension migration. A failed extension install cannot abort normal startup."""
    if not config.VECTOR_ENABLED or not semantic.installed("embed"):
        return False
    cursor.execute("SAVEPOINT optional_vector")
    try:
        cursor.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cursor.execute("""
            ALTER TABLE document_chunks
              ADD COLUMN IF NOT EXISTS embedding vector(384),
              ADD COLUMN IF NOT EXISTS embedding_model TEXT
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS chunks_waiting_e5_v1 ON document_chunks(id)
            WHERE embedding IS NULL OR embedding_model IS DISTINCT FROM %s
        """, (semantic.MODEL,))
        cursor.execute("""
            CREATE OR REPLACE FUNCTION invalidate_chunk_embedding() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                NEW.embedding := NULL;
                NEW.embedding_model := NULL;
                RETURN NEW;
            END
            $$
        """)
        cursor.execute("DROP TRIGGER IF EXISTS reset_embedding ON document_chunks")
        cursor.execute("""
            CREATE TRIGGER reset_embedding BEFORE UPDATE OF content, section_title ON document_chunks
            FOR EACH ROW EXECUTE FUNCTION invalidate_chunk_embedding()
        """)
    except psycopg2.Error:
        cursor.execute("ROLLBACK TO SAVEPOINT optional_vector")
        logging.warning("vector_extension_unavailable")
        return False
    finally:
        cursor.execute("RELEASE SAVEPOINT optional_vector")
    return True


def connect_db():
    return psycopg2.connect(**DB_CONFIG, cursor_factory=RealDictCursor, connect_timeout=5)


def timestamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_db():
    global vector_ready
    with closing(connect_db()) as conn, conn.cursor() as cursor:
        # 与旧任务应用使用同一把事务锁，避免并发初始化。
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (734219051,))
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS papers (
                id SERIAL PRIMARY KEY,
                code VARCHAR(50) UNIQUE NOT NULL,
                title VARCHAR(200) NOT NULL,
                target_tier VARCHAR(30) DEFAULT '二区',
                status VARCHAR(30) DEFAULT '草稿修改中',
                current_version VARCHAR(30) DEFAULT 'v1',
                notes TEXT DEFAULT '',
                created_at VARCHAR(30) NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id SERIAL PRIMARY KEY,
                title VARCHAR(50) NOT NULL,
                content TEXT DEFAULT '',
                priority INTEGER NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'todo',
                created_at VARCHAR(30) NOT NULL
            )
        """)
        cursor.execute("""
            ALTER TABLE tasks
                ADD COLUMN IF NOT EXISTS paper_id INTEGER REFERENCES papers(id) ON DELETE SET NULL,
                ADD COLUMN IF NOT EXISTS task_type VARCHAR(30) DEFAULT 'revision',
                ADD COLUMN IF NOT EXISTS source_ref TEXT DEFAULT '',
                ADD COLUMN IF NOT EXISTS due_date DATE,
                ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS experiment_logs (
                id SERIAL PRIMARY KEY,
                paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
                run_code VARCHAR(50) NOT NULL,
                setup_summary TEXT NOT NULL,
                metrics JSONB DEFAULT '{}'::jsonb,
                conclusion TEXT DEFAULT '',
                created_at VARCHAR(30) NOT NULL
            )
        """)
        cursor.execute("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS experiment_id INTEGER REFERENCES experiment_logs(id) ON DELETE SET NULL")

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_runs (
                id SERIAL PRIMARY KEY,
                request_id VARCHAR(64) DEFAULT '',
                user_message TEXT NOT NULL,
                final_answer TEXT DEFAULT '',
                status VARCHAR(30) NOT NULL,
                model VARCHAR(100) DEFAULT '',
                steps_used INTEGER NOT NULL DEFAULT 0,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                duration_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
                tool_trace JSONB DEFAULT '[]'::jsonb,
                error_message TEXT DEFAULT '',
                created_at VARCHAR(30) NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS agent_pending_actions (
                id SERIAL PRIMARY KEY,
                run_id INTEGER NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
                tool_name VARCHAR(50) NOT NULL,
                arguments JSONB NOT NULL DEFAULT '{}'::jsonb,
                summary TEXT NOT NULL DEFAULT '',
                status VARCHAR(20) NOT NULL DEFAULT 'pending',
                result JSONB DEFAULT '{}'::jsonb,
                created_at VARCHAR(30) NOT NULL,
                decided_at VARCHAR(30) DEFAULT ''
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS paper_documents (
                id SERIAL PRIMARY KEY,
                paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
                title VARCHAR(200) NOT NULL,
                doc_type VARCHAR(30) NOT NULL,
                content TEXT NOT NULL,
                created_at VARCHAR(30) NOT NULL
            )
        """)
        cursor.execute("""
            ALTER TABLE paper_documents ADD COLUMN IF NOT EXISTS source_doi VARCHAR(400),
                ADD COLUMN IF NOT EXISTS source_url TEXT
        """)
        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS paper_documents_doi_unique
            ON paper_documents (paper_id, lower(source_doi)) WHERE source_doi IS NOT NULL
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS document_chunks (
                id SERIAL PRIMARY KEY,
                document_id INTEGER NOT NULL REFERENCES paper_documents(id) ON DELETE CASCADE,
                paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
                chunk_index INTEGER NOT NULL,
                section_title VARCHAR(200) NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                created_at VARCHAR(30) NOT NULL,
                UNIQUE (document_id, chunk_index)
            )
        """)
        cursor.execute("""
            ALTER TABLE document_chunks ADD COLUMN IF NOT EXISTS
                section_title VARCHAR(200) NOT NULL DEFAULT ''
        """)
        cursor.execute("""
            ALTER TABLE agent_runs
                ADD COLUMN IF NOT EXISTS conversation_id UUID,
                ADD COLUMN IF NOT EXISTS context_paper_id INTEGER,
                ADD COLUMN IF NOT EXISTS context_meta JSONB NOT NULL DEFAULT '{}'
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS agent_conversation_idx
            ON agent_runs (conversation_id, context_paper_id, id DESC)
            WHERE conversation_id IS NOT NULL
        """)
        # 自动构图只消费用户已授权的预算。删除或更改原文时，派生证据同步失效。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS graph_builds (
                paper_id INTEGER PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
                watch BOOLEAN NOT NULL, remaining INTEGER NOT NULL,
                chunk_ids INTEGER[] NOT NULL, versions JSONB NOT NULL, destination TEXT NOT NULL,
                status TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS graph_extractions (
                chunk_id INTEGER PRIMARY KEY REFERENCES document_chunks(id) ON DELETE CASCADE,
                model TEXT NOT NULL, status TEXT NOT NULL, token UUID NOT NULL DEFAULT gen_random_uuid(),
                started_at TIMESTAMPTZ NOT NULL DEFAULT now(), detail TEXT NOT NULL DEFAULT '',
                rejected INTEGER NOT NULL DEFAULT 0
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS graph_relations (
                id SERIAL PRIMARY KEY, chunk_id INTEGER NOT NULL REFERENCES graph_extractions(chunk_id) ON DELETE CASCADE,
                subject TEXT NOT NULL, subject_kind TEXT NOT NULL,
                predicate TEXT NOT NULL, object_name TEXT NOT NULL, object_kind TEXT NOT NULL,
                quote TEXT NOT NULL, review TEXT NOT NULL DEFAULT 'pending'
            )
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS graph_relations_chunk_idx ON graph_relations(chunk_id)")
        cursor.execute("""
            CREATE OR REPLACE FUNCTION invalidate_graph_extraction() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                DELETE FROM graph_extractions WHERE chunk_id = OLD.id;
                RETURN NULL;
            END
            $$
        """)
        cursor.execute("DROP TRIGGER IF EXISTS invalidate_graph ON document_chunks")
        cursor.execute("""
            CREATE TRIGGER invalidate_graph AFTER UPDATE ON document_chunks FOR EACH ROW
            WHEN (OLD.content IS DISTINCT FROM NEW.content OR OLD.paper_id IS DISTINCT FROM NEW.paper_id
                  OR OLD.document_id IS DISTINCT FROM NEW.document_id OR OLD.chunk_index IS DISTINCT FROM NEW.chunk_index
                  OR OLD.section_title IS DISTINCT FROM NEW.section_title)
            EXECUTE FUNCTION invalidate_graph_extraction()
        """)
        cursor.execute("CREATE INDEX IF NOT EXISTS document_chunks_paper_idx ON document_chunks (paper_id)")
        # 与原文、片段修改在同一事务内切换版本。回滚不会污染已提交版本。
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS document_revision (
                singleton BOOLEAN PRIMARY KEY CHECK (singleton),
                version UUID NOT NULL DEFAULT gen_random_uuid()
            )
        """)
        cursor.execute("INSERT INTO document_revision (singleton) VALUES (TRUE) ON CONFLICT DO NOTHING")
        cursor.execute("""
            CREATE OR REPLACE FUNCTION bump_document_revision() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                UPDATE document_revision SET version = gen_random_uuid();
                RETURN NULL;
            END
            $$
        """)
        for table in ("paper_documents", "document_chunks"):
            cursor.execute(sql.SQL("DROP TRIGGER IF EXISTS bump_docs ON {}").format(sql.Identifier(table)))
            cursor.execute(sql.SQL("""
                CREATE TRIGGER bump_docs AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE
                ON {} FOR EACH STATEMENT EXECUTE FUNCTION bump_document_revision()
            """).format(sql.Identifier(table)))
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS research_flows (
                id SERIAL PRIMARY KEY, paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
                topic VARCHAR(160) NOT NULL, source TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL,
                data JSONB NOT NULL DEFAULT '{}'::jsonb, detail TEXT NOT NULL DEFAULT '',
                version INTEGER NOT NULL DEFAULT 1, attempts INTEGER NOT NULL DEFAULT 0,
                token UUID, pause_requested BOOLEAN NOT NULL DEFAULT false,
                available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS research_flows_due ON research_flows(available_at,id)
            WHERE status IN ('queued','running')
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS import_jobs (
                id SERIAL PRIMARY KEY,
                paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
                doi VARCHAR(400) NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                attempts INTEGER NOT NULL DEFAULT 0,
                available_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                detail TEXT NOT NULL DEFAULT '',
                token UUID
            )
        """)
        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS import_jobs_active
            ON import_jobs(paper_id, lower(doi)) WHERE status IN ('queued','running')
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS import_jobs_due
            ON import_jobs(available_at) WHERE status IN ('queued','running')
        """)
        cursor.execute("""
            ALTER TABLE tasks ADD COLUMN IF NOT EXISTS completed_on DATE
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS project_memories (
                id SERIAL PRIMARY KEY,
                paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
                category VARCHAR(20) NOT NULL,
                content VARCHAR(400) NOT NULL,
                enabled BOOLEAN NOT NULL DEFAULT FALSE,
                created_at VARCHAR(30) NOT NULL
            )
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS project_memory_idx ON project_memories(paper_id, id DESC)
        """)
        prepare_access(cursor)
        seed_empty_tables(cursor)
        ready = prepare_vector(cursor)
        conn.commit()
        vector_ready = ready


def seed_empty_tables(cursor):
    created_at = timestamp()
    vision = "VISION-DEMO"
    edge = "EDGE-DEMO"

    cursor.execute("SELECT EXISTS (SELECT 1 FROM papers) AS has_rows")
    if not cursor.fetchone()["has_rows"]:
        cursor.executemany(
            """
            INSERT INTO papers (code, title, target_tier, notes, created_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            [
                (vision, "VISION-DEMO 图像旋转鲁棒性（模拟实验）", "二区/三区",
                 "课堂示例，模拟四方向旋转图像的重建误差，非发表论文的实验数据", created_at),
                (edge, "EDGE-DEMO 边缘推理（模拟实验）", "二区/三区",
                 "教学示例，模拟视觉模型的编译与推理验证", created_at),
            ],
        )

    cursor.execute("SELECT id, code FROM papers WHERE code IN (%s, %s)", (vision, edge))
    paper_ids = {row["code"]: row["id"] for row in cursor.fetchall()}

    from app.schemas.document import DocumentCreate
    from app.services.document_service import backfill_section_titles, create_document

    examples = [
        (vision, "VISION-DEMO 审稿意见（示例）", "review", [
            ("审稿意见 1：R61 南向显著性",
             "审稿意见：请解释 R61 中南向图像重建 RMSE 的提升为何未达到统计显著，并与东、西、北方向对照。"),
            ("补充实验与验证建议",
             "建议补充南向图像的样本量、缺测分布和置信区间，区分观测结果与尚待验证的解释。"),
        ]),
        (edge, "EDGE-DEMO 硬件实验分析（示例）", "draft", [
            ("硬件验证：模拟设备模型执行",
             "论文草稿：EDGE-RUN-A 已完成模拟设备 SIM_CPU 后端的模型编译与运行。"),
            ("预测性能与基线对照",
             "实验分析应区分硬件执行状态与预测性能。后续需与 PyTorch 基线对照，再报告边缘推理（模拟实验）误差。"),
        ]),
    ]
    backfill_section_titles(cursor, {
        body: heading for _, _, _, sections in examples for heading, body in sections
    })
    cursor.execute("SELECT EXISTS (SELECT 1 FROM paper_documents) AS has_rows")
    if not cursor.fetchone()["has_rows"]:
        for code, title, doc_type, sections in examples:
            if code in paper_ids:
                content = "\n\n".join(f"## {heading}\n\n{body}" for heading, body in sections)
                document = DocumentCreate(
                    paper_id=paper_ids[code], title=title, doc_type=doc_type, content=content,
                )
                create_document(document, connection=cursor.connection)

    cursor.execute("SELECT EXISTS (SELECT 1 FROM experiment_logs) AS has_rows")
    if not cursor.fetchone()["has_rows"]:
        experiments = [
            (vision, "R61", "东、西、南、北四个方向的图像重建 RMSE 对照",
             {"east": "6.42%", "west": "4.73%", "north": "8.25%", "south": "2.31% (ns)"},
             "记录四个方向的图像重建 RMSE 提升，南向提升未达显著。"),
            (vision, "R64-R65", "图像遮挡与训练时长验证",
             {"mask_wins": "7/10", "training_threshold": ">=8h"},
             "图像遮挡条件下 7/10 胜出，>=8h 训练时长有效。"),
            (edge, "EDGE-RUN-A", "模拟设备硬件模型编译与运行",
             {"backend": "SIM_CPU", "status": "completed"},
             "模型编译与运行已完成。"),
        ]
        cursor.executemany(
            """
            INSERT INTO experiment_logs
                (paper_id, run_code, setup_summary, metrics, conclusion, created_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            [
                (paper_ids[code], run_code, setup, Json(metrics), conclusion, created_at)
                for code, run_code, setup, metrics, conclusion in experiments
                if code in paper_ids
            ],
        )

    cursor.execute("SELECT EXISTS (SELECT 1 FROM tasks) AS has_rows")
    if not cursor.fetchone()["has_rows"]:
        tasks = [
            (vision, "补充四个方向的图像重建误差对比", "核对各方向的 RMSE 提升。", 3, "todo", "R61"),
            (vision, "整理缺测场景实验结果", "汇总图像遮挡前后的误差对照。", 2, "done", "R64-R65"),
            (vision, "核对训练时长实验描述", "统一正文和附录里的训练时间要求。", 2, "todo", "R64-R65"),
            (edge, "记录硬件编译与运行", "整理模拟设备模型的运行记录。", 3, "done", "EDGE-RUN-A"),
            (edge, "补充硬件实验设置说明", "整理后端与模型配置。", 1, "todo", "EDGE-RUN-A"),
        ]
        cursor.executemany(
            """
            INSERT INTO tasks
                (paper_id, title, content, priority, status, source_ref, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (paper_ids[code], title, content, priority, status, source, created_at)
                for code, title, content, priority, status, source in tasks if code in paper_ids
            ],
        )
