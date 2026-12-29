"""文档读取缓存。跨进程用 Redis，同一进程内合并并发未命中。"""
import json
from hashlib import sha256
from threading import Lock
from time import monotonic

from cachetools import TTLCache
from redis import Redis, RedisError
from redis.backoff import NoBackoff
from redis.retry import Retry

from app.core import config


def redis_client():
    return Redis(host=config.REDIS_HOST, port=config.REDIS_PORT, socket_timeout=0.2,
                 socket_connect_timeout=0.2, retry=Retry(NoBackoff(), 0), max_connections=16)


class DocumentCache:
    def __init__(self, remote=None, ttl=config.CACHE_TTL):
        self.remote = remote
        self.ttl = ttl
        self.local = TTLCache(maxsize=16 * 1024**2, ttl=ttl, getsizeof=lambda v: len(v) + 256)
        self.guard = Lock()
        self.locks = [Lock() for _ in range(64)]
        self.retry_after = 0
        self.stats = dict(redis_hits=0, local_hits=0, misses=0, redis_errors=0)

    def snapshot(self):
        with self.guard:
            mode = "local"
            if self.remote is not None:
                mode = "fallback" if monotonic() < self.retry_after else "redis"
            return {"mode": mode, "ttl_seconds": self.ttl, **self.stats}

    def failure(self):
        with self.guard:
            self.retry_after = monotonic() + 15
            self.stats["redis_errors"] += 1

    def read(self, revision, operation, arguments, load):
        digest = sha256(json.dumps([revision, arguments], sort_keys=True).encode()).hexdigest()
        key = f"paperops:docs:v1:{operation}:{digest}"
        with self.locks[int(digest[:2], 16) % len(self.locks)]:
            remote = self.remote is not None and monotonic() >= self.retry_after
            if remote:
                try:
                    raw = self.remote.get(key)
                    if raw is not None:
                        rows = json.loads(raw)
                        if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
                            with self.guard:
                                self.stats["redis_hits"] += 1
                            return rows
                except (ValueError, TypeError, RecursionError):
                    pass
                except (RedisError, OSError):
                    self.failure()
                    remote = False
            if not remote:
                with self.guard:
                    raw = self.local.get(key)
                    if raw is not None:
                        self.stats["local_hits"] += 1
                        return json.loads(raw)
            with self.guard:
                self.stats["misses"] += 1
            rows = load()
            raw = json.dumps(rows, ensure_ascii=False).encode()
            if len(raw) > 512 * 1024:
                return rows
            if remote:
                try:
                    self.remote.set(key, raw, ex=self.ttl)
                    return rows
                except (RedisError, OSError):
                    self.failure()
            with self.guard:
                self.local[key] = raw
            return rows


documents = DocumentCache(redis_client() if config.REDIS_ENABLED else None)
