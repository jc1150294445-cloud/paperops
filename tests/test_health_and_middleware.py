import logging
import re

from fastapi.testclient import TestClient

import app.main as main
from app.core.middleware import logger


def test_frontend_cors_preflight_and_request_id(client):
    origin = main.CORS_ORIGINS[0]
    preflight = client.options("/tasks/1", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "PATCH",
        "Access-Control-Request-Headers": "content-type, x-request-id",
    })
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == origin
    assert "PATCH" in preflight.headers["access-control-allow-methods"]
    assert "x-request-id" in preflight.headers["access-control-allow-headers"].lower()
    response = client.get("/health", headers={"Origin": origin, "X-Request-ID": "cors-test"})
    assert response.headers["access-control-allow-origin"] == origin
    assert "x-request-id" in response.headers["access-control-expose-headers"].lower()
    assert response.headers["X-Request-ID"] == "cors-test"


def test_health_has_generated_request_id(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["X-Request-ID"])


def test_health_echoes_request_id(client):
    response = client.get("/health", headers={"X-Request-ID": "test-req-001"})
    assert response.headers["X-Request-ID"] == "test-req-001"


def test_request_log_has_all_fields(client, caplog):
    with caplog.at_level(logging.INFO, logger=logger.name):
        response = client.get("/health?hidden=value", headers={"X-Request-ID": "test-req-001"})
    assert response.status_code == 200
    records = [record.getMessage() for record in caplog.records if record.name == logger.name]
    assert len(records) == 1
    assert re.fullmatch(
        r'request_id="test-req-001" method="GET" path="/health" status_code=200 duration_ms=\d+\.\d{2}',
        records[0],
    )


def test_root_redirects_to_docs(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/docs"
    assert response.headers["X-Request-ID"]


def test_unhandled_error_returns_safe_json_and_logs_stack(monkeypatch, caplog):
    def fail_health():
        raise RuntimeError("internal test detail")

    monkeypatch.setattr(main, "database_health", fail_health)
    with TestClient(main.app, raise_server_exceptions=False) as client:
        response = client.get("/health", headers={"X-Request-ID": "test-error"})
    assert response.status_code == 500
    assert response.json() == {"detail": "服务器内部错误", "request_id": "test-error"}
    assert response.headers["X-Request-ID"] == "test-error"
    records = [record for record in caplog.records if record.name == logger.name]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    message = records[0].getMessage()
    assert 'request_id="test-error"' in message
    assert "status_code=500" in message
    assert "error_type=RuntimeError" in message
    assert "stack=" in message and "fail_health" in message
    assert "internal test detail" not in message
