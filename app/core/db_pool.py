"""FastAPI 进程共享数据库连接。独立脚本没有应用生命周期，仍按次直连。"""
from contextlib import closing, contextmanager
from threading import BoundedSemaphore

import psycopg2
from psycopg2.extensions import TRANSACTION_STATUS_IDLE
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool

from app.core import config
from app.core.db import connect_db


class PoolBusy(Exception):
    """等待空闲连接超时，业务 SQL 尚未执行。"""


class DatabasePool:
    def __init__(self, size, wait):
        # psycopg2 只保留 minconn 条空闲连接。固定大小，避免高峰时频繁新建和关闭。
        self._slots = BoundedSemaphore(size)
        self._wait = wait
        self._size = size
        self._pool = ThreadedConnectionPool(
            size, size, **config.DB_CONFIG, cursor_factory=RealDictCursor, connect_timeout=5
        )

    def _borrow(self):
        # 先清除上一次的只读、隔离级别等设置。数据库重启后逐个丢弃失效连接。
        for attempt in range(self._size + 1):
            conn = self._pool.getconn()
            try:
                conn.reset()
                return conn
            except psycopg2.Error:
                self._pool.putconn(conn, close=True)
                if attempt == self._size:
                    raise

    @contextmanager
    def connection(self):
        if not self._slots.acquire(timeout=self._wait):
            raise PoolBusy
        try:
            conn = self._borrow()
            try:
                yield conn
            finally:
                # 提交由业务层决定。读操作和失败操作都不能留下未结束的事务。
                discard = bool(conn.closed)
                if not discard:
                    try:
                        if conn.info.transaction_status != TRANSACTION_STATUS_IDLE:
                            conn.rollback()
                    except psycopg2.Error:
                        discard = True
                self._pool.putconn(conn, close=discard)
        finally:
            self._slots.release()

    def close(self):
        self._pool.closeall()


_active = None


def start_pool():
    global _active
    if _active is not None:
        raise RuntimeError("数据库连接池已启动")
    _active = DatabasePool(config.DB_POOL_SIZE, config.DB_POOL_WAIT)


def stop_pool():
    global _active
    pool, _active = _active, None
    if pool is not None:
        pool.close()


def connection():
    pool = _active
    return closing(connect_db()) if pool is None else pool.connection()
