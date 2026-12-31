import os
from contextlib import closing

import psycopg2
import pytest
from fastapi.testclient import TestClient
from psycopg2 import sql

# 在导入应用配置前锁死测试库并清空模型凭据，同时仍允许从 .env 读取本地数据库连接凭据。
os.environ.update(DB_NAME="paperops_test", LLM_BASE_URL="", LLM_API_KEY="")

from app.core import config, db
from app.main import app
from app.services import auth_service, write_transaction


TEST_DB_NAME = "paperops_test"


def require_test_database(name):
    if name != "paperops_test" or name == "task_manager":
        pytest.fail("拒绝在非 PaperOps 测试库执行测试操作。", pytrace=False)
    assert name != "task_manager"


def require_test_connection(conn):
    with conn.cursor() as cursor:
        cursor.execute("SELECT current_database() AS name")
        require_test_database(cursor.fetchone()["name"])


@pytest.fixture(scope="session")
def test_database():
    require_test_database(TEST_DB_NAME)
    assert config.DB_CONFIG is db.DB_CONFIG
    require_test_database(db.DB_CONFIG["dbname"])
    maintenance_config = {**config.DB_CONFIG, "dbname": "postgres"}
    try:
        with closing(psycopg2.connect(**maintenance_config, connect_timeout=5)) as maintenance:
            maintenance.autocommit = True
            with maintenance.cursor() as cursor:
                # 在整个会话中持有维护库的锁，避免并行测试互相重置数据。
                cursor.execute("SELECT pg_advisory_lock(%s)", (734219052,))
                cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB_NAME,))
                if cursor.fetchone() is None:
                    cursor.execute(
                        sql.SQL("CREATE DATABASE {}").format(sql.Identifier(TEST_DB_NAME))
                    )

            with closing(db.connect_db()) as conn:
                require_test_connection(conn)
            db.init_db()
            yield
    except psycopg2.Error as error:
        pytest.fail(
            f"测试库初始化失败（{type(error).__name__}）。"
            "请检查本地 PostgreSQL 连接及创建数据库的权限。",
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def reset_test_tables(test_database):
    require_test_database(db.DB_CONFIG["dbname"])
    try:
        with closing(db.connect_db()) as conn, conn.cursor() as cursor:
            require_test_connection(conn)
            cursor.execute("""
                TRUNCATE TABLE paper_document_revisions, project_members, account_sessions, account_users, graph_relations, graph_extractions, graph_builds, research_flows, project_memories, import_jobs, document_chunks, paper_documents, agent_pending_actions,
                               agent_runs, experiment_logs, tasks, papers
                RESTART IDENTITY
            """)
            conn.commit()
        db.init_db()
    except psycopg2.Error as error:
        pytest.fail(f"重置测试表失败（{type(error).__name__}）。", pytrace=False)


@pytest.fixture
def client(reset_test_tables):
    with TestClient(app) as client:
        with write_transaction() as conn, conn.cursor() as cur:
            cur.execute("INSERT INTO account_users(username,password_hash,admin) VALUES (%s,%s,true) RETURNING id",
                        ("fixture_admin", "disabled"))
            token = auth_service.issue(cur, cur.fetchone()["id"])["access_token"]
        client.headers["Authorization"] = "Bearer " + token
        yield client
