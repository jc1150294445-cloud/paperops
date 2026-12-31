"""用真实的 paperops_test 检查复用、事务边界和 FastAPI 生命周期。"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import psycopg2
import pytest
from fastapi.testclient import TestClient
from psycopg2.extensions import TRANSACTION_STATUS_IDLE

from app import main
from app.core import config, db_pool
from app.services import task_service, write_transaction


@pytest.fixture
def single_pool(monkeypatch):
    pool = db_pool.DatabasePool(1, 2.0)
    monkeypatch.setattr(db_pool, "_active", pool)
    try:
        yield pool
    finally:
        pool.close()


def test_readonly_session_is_reset_before_next_write(single_pool):
    with db_pool.connection() as first, first.cursor() as cur:
        first.set_session(readonly=True, isolation_level="REPEATABLE READ")
        cur.execute("SELECT pg_backend_pid() AS pid")
        pid = cur.fetchone()["pid"]
    assert first.info.transaction_status == TRANSACTION_STATUS_IDLE
    with write_transaction() as second, second.cursor() as cur:
        assert second.get_backend_pid() == pid
        assert second.readonly is None and second.isolation_level is None
        cur.execute("UPDATE tasks SET title=%s WHERE id=1", ("可正常写入",))
        assert cur.rowcount == 1
    assert task_service.get_task(1)["title"] == "可正常写入"


def test_uncommitted_changes_and_sql_errors_do_not_escape(single_pool):
    before = task_service.get_task(1)
    with db_pool.connection() as conn, conn.cursor() as cur:
        cur.execute("UPDATE tasks SET title=%s WHERE id=1", ("未提交",))
    assert task_service.get_task(1) == before
    with pytest.raises(psycopg2.errors.DivisionByZero):
        with write_transaction() as conn, conn.cursor() as cur:
            cur.execute("UPDATE tasks SET title=%s WHERE id=1", ("事务失败",))
            cur.execute("SELECT 1/0")
    assert task_service.get_task(1) == before


def test_broken_connection_replaced_and_slot_released(single_pool):
    with db_pool.connection() as first:
        first.close()
    with db_pool.connection() as second:
        assert second is not first
    second.close()  # 模拟连接闲置期间断开
    assert task_service.get_task(1)


def test_waiter_gets_returned_connection(single_pool):
    started = Event()

    def waiter():
        started.set()
        with db_pool.connection() as conn:
            return conn.get_backend_pid()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with db_pool.connection() as conn:
            pid = conn.get_backend_pid()
            future = executor.submit(waiter)
            assert started.wait(2)
        assert future.result(timeout=2) == pid


def test_busy_api_recovers_and_shutdown_closes_pool(monkeypatch):
    monkeypatch.setattr(config, "DB_POOL_SIZE", 1)
    monkeypatch.setattr(config, "DB_POOL_WAIT", 0.05)
    with TestClient(main.app) as web:
        with db_pool.connection() as held:
            response = web.get("/health")
            assert response.status_code == 503
            assert "繁忙" in response.json()["detail"]
        assert web.get("/health").status_code == 200
    assert held.closed and db_pool._active is None


def test_startup_failure_also_closes_pool(monkeypatch):
    def fail():
        raise RuntimeError("startup interrupted")

    monkeypatch.setattr(main.vector_service, "start", fail)
    with pytest.raises(RuntimeError, match="startup interrupted"):
        with TestClient(main.app):
            pass
    assert db_pool._active is None
