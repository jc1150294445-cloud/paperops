from unittest.mock import Mock

from fastapi.testclient import TestClient
from prometheus_client import generate_latest
from redis import ConnectionError

from app import main
from app.agent import orchestrator
from app.agent.llm_client import Completion, LLMUnavailableError, ToolCall
from app.core import cache, config, metrics


def value(name, **labels):
    return metrics.registry.get_sample_value("paperops_" + name, labels) or 0


def test_http_labels_exclude_path_parameters_and_secrets(client):
    labels = dict(method="GET", route="/papers/{paper_id}", status="404")
    before = value("http_requests_total", **labels)
    response = client.get("/papers/1919191919?key=secret-marker", headers={"X-Request-ID": "secret-marker"})
    assert response.status_code == 404
    assert response.headers["x-request-id"] == "secret-marker"
    assert value("http_requests_total", **labels) == before + 1
    assert client.get("/secret-marker").status_code == 404
    assert client.get("/metrics").status_code == 404
    assert config.METRICS_PORT == 0
    output = generate_latest(metrics.registry)
    assert b"secret-marker" not in output and b"/papers/1919191919" not in output


def test_http_error_accounted_once(monkeypatch):
    labels = dict(method="GET", route="/health", status="500")
    before = value("http_requests_total", **labels)
    monkeypatch.setattr(main, "database_health", Mock(side_effect=RuntimeError("private-failure")))
    with TestClient(main.app, raise_server_exceptions=False) as client:
        assert client.get("/health").status_code == 500
    assert value("http_requests_total", **labels) == before + 1
    assert b"private-failure" not in generate_latest(metrics.registry)


def test_sse_failure_and_sync_usage(client, monkeypatch):
    model = Mock()
    model.complete.side_effect = [
        LLMUnavailableError("private-upstream"),
        Completion(tool_calls=(ToolCall("a", "private-tool", "{}"),)),
        Completion(content="完成", usage={"total_tokens": 17}),
    ]
    monkeypatch.setattr(orchestrator, "LLMClient", lambda: model)
    args = {"message": "private-query", "agent_mode": "single"}
    failed = value("agent_runs_total", mode="single", status="failed")
    elapsed = value("agent_duration_seconds_count", mode="single")
    tokens = value("agent_tokens_total")
    errors = value("tool_calls_total", tool="unknown", result="error")
    response = client.post("/agent/chat/stream", json=args)
    assert response.status_code == 200 and "event: error" in response.text
    assert value("agent_runs_total", mode="single", status="failed") == failed + 1
    assert client.post("/agent/chat", json=args).status_code == 200
    assert value("agent_tokens_total") == tokens + 17
    assert value("agent_duration_seconds_count", mode="single") == elapsed + 2
    assert value("tool_calls_total", tool="unknown", result="error") == errors + 1
    assert b"private-" not in generate_latest(metrics.registry)


def test_cache_metrics_are_read_only(monkeypatch):
    remote = Mock()
    remote.get.side_effect = ConnectionError("private-redis")
    documents = cache.DocumentCache(remote)
    monkeypatch.setattr(cache, "documents", documents)
    for _ in range(2):
        documents.read("r1", "search", ["hidden-query"], lambda: [{"text": "hidden-document"}])
    assert value("cache_reads_total", result="misses") == 1
    assert value("cache_reads_total", result="local_hits") == 1
    assert value("cache_redis_errors_total") == 1
    assert value("cache_mode", mode="fallback") == 1
    assert b"hidden-" not in generate_latest(metrics.registry)
    remote.get.assert_called_once()
