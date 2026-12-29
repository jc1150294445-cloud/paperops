"""Single-process API metrics. Never label samples with user or model text."""
from contextlib import contextmanager

from prometheus_client import (
    CollectorRegistry, Counter, Histogram, ProcessCollector, start_http_server,
)
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

from app.core import cache, config


registry = CollectorRegistry()
ProcessCollector(registry=registry)
http_requests = Counter("paperops_http_requests", "Finished HTTP requests.",
                        ("method", "route", "status"), registry=registry)
http_seconds = Histogram("paperops_http_duration_seconds", "ASGI request duration including streaming.",
                         ("route",), buckets=(.005, .01, .025, .05, .1, .25, .5, 1, 2, 5, 10, 30, 60, 120, 300),
                         registry=registry)
runs = Counter("paperops_agent_runs", "Recorded Agent runs.", ("mode", "status"), registry=registry)
agent_seconds = Histogram("paperops_agent_duration_seconds", "Recorded orchestration duration.",
                          ("mode",), buckets=(.05, .1, .25, .5, 1, 2, 5, 10, 20, 30, 60, 120, 300),
                          registry=registry)
tokens = Counter("paperops_agent_tokens", "Total token usage reported by upstream.", registry=registry)
tool_calls = Counter("paperops_tool_calls", "Dispatched tool calls.", ("tool", "result"), registry=registry)
tool_seconds = Histogram("paperops_tool_duration_seconds", "Tool dispatch duration.",
                         ("tool",), registry=registry)


def record_http(scope, status, seconds):
    # Use route templates only. Unmatched paths and arbitrary HTTP verbs share fixed labels.
    route = getattr(scope.get("route"), "path", None) or "unmatched"
    if scope["path"].startswith("/console/"):
        route = "/console"
    method = scope["method"]
    if method not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}:
        method = "OTHER"
    http_requests.labels(method, route, str(status)).inc()
    http_seconds.labels(route).observe(seconds)


def record_run(mode, status, usage):
    if mode not in {"auto", "single", "multi", "literature", "review"}:
        mode = "other"
    runs.labels(mode, status).inc()
    agent_seconds.labels(mode).observe(usage["duration_ms"] / 1000)
    tokens.inc(max(0, usage["total_tokens"]))


def record_tool(name, ok, seconds):
    tool_calls.labels(name, "ok" if ok else "error").inc()
    tool_seconds.labels(name).observe(seconds)


class CacheCollector:
    """Reuse cache accounting without querying Redis, loading documents or touching the DB."""
    def collect(self):
        stats = cache.documents.snapshot()
        reads = CounterMetricFamily("paperops_cache_reads", "Document cache lookups.", labels=["result"])
        for result in ("redis_hits", "local_hits", "misses"):
            reads.add_metric([result], stats[result])
        yield reads
        yield CounterMetricFamily("paperops_cache_redis_errors", "Redis operation errors.",
                                  value=stats["redis_errors"])
        mode = GaugeMetricFamily("paperops_cache_mode", "Current cache policy.", labels=["mode"])
        for name in ("local", "redis", "fallback"):
            mode.add_metric([name], int(name == stats["mode"]))
        yield mode


registry.register(CacheCollector())


@contextmanager
def exporter():
    if not config.METRICS_PORT:
        yield
        return
    server, thread = start_http_server(config.METRICS_PORT, addr=config.METRICS_HOST, registry=registry)
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
