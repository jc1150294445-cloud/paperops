import json

import pytest

from app.core import config


def test_model_config_is_atomic_and_test_db_ignores_it(monkeypatch, tmp_path):
    path = tmp_path / "settings.json"
    monkeypatch.setenv("PAPEROPS_MODEL_CONFIG", str(path))
    monkeypatch.setenv("LLM_MODEL", "mock")
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_BASE_URL", "")
    path.write_text(json.dumps({"LLM_BASE_URL": "https://example.invalid",
                                "LLM_API_KEY": "test-marker", "LLM_MODEL": "example"}))
    assert config.model_settings() == ("", "", "mock")
    # Only exercise the setting loader, without modifying the live DB connection dict.
    monkeypatch.setattr(config, "DB_CONFIG", {"dbname": "offline-placeholder"})
    assert config.model_settings() == ("https://example.invalid", "test-marker", "example")
    path.write_text('{"LLM_API_KEY": "private-marker"}')
    with pytest.raises(RuntimeError) as exc:
        config.model_settings()
    assert "private-marker" not in str(exc.value)
    monkeypatch.setenv("PAPEROPS_MODEL_CONFIG", str(tmp_path / "absent"))
    assert config.model_settings() == ("", "", "mock")
