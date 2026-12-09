"""Tests for configuration loading, placeholder expansion, and secret redaction."""

from __future__ import annotations

import logging
from pathlib import Path

from core.config import expand_env_placeholders, load_app_settings
from core.logging import SecretRedactingFilter


def test_expand_env_placeholders_with_defaults() -> None:
    env = {"GEMINI_API_KEY": "test-gem-key", "LOG_LEVEL": "DEBUG"}
    data = {
        "key": "${GEMINI_API_KEY}",
        "missing_no_default": "${OPENROUTER_API_KEY}",
        "with_default": "${DATABASE_TYPE:sqlite}",
        "overridden_default": "${LOG_LEVEL:INFO}",
        "nested": ["${DATABASE_TYPE:sqlite}"],
    }
    expanded = expand_env_placeholders(data, env=env)
    assert expanded["key"] == "test-gem-key"
    assert expanded["missing_no_default"] == ""
    assert expanded["with_default"] == "sqlite"
    assert expanded["overridden_default"] == "DEBUG"
    assert expanded["nested"] == ["sqlite"]


def test_load_app_settings_defaults(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    cfg = tmp_path / "app.yaml"
    cfg.write_text(
        """
app:
  name: test-app
  environment: test
database:
  type: "${DATABASE_TYPE:sqlite}"
  url: "${DATABASE_URL:sqlite:///data/test.db}"
logging:
  level: "${LOG_LEVEL:INFO}"
""".strip(),
        encoding="utf-8",
    )
    settings = load_app_settings(config_path=cfg, dotenv_path=None)
    assert settings.name == "test-app"
    assert settings.database.type == "sqlite"
    assert settings.database.url == "sqlite:///data/test.db"
    assert settings.gemini_api_key_configured is False
    assert settings.openrouter_api_key_configured is False


def test_secret_redacting_filter_masks_keys_and_tokens() -> None:
    redactor = SecretRedactingFilter(extra_secrets=["my-custom-secret-value"])
    record = logging.LogRecord(
        name="job_hunt.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=(
            "Calling with AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz1234 "
            "and sk-or-v1-0123456789abcdef0123456789abcdef "
            "and Bearer topsecret_jwt and ?key=rawparam and my-custom-secret-value"
        ),
        args=(),
        exc_info=None,
    )
    assert redactor.filter(record) is True
    msg = str(record.msg)
    assert "AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz1234" not in msg
    assert "sk-or-v1-0123456789abcdef0123456789abcdef" not in msg
    assert "topsecret_jwt" not in msg
    assert "rawparam" not in msg
    assert "my-custom-secret-value" not in msg
    assert "[REDACTED_GEMINI_KEY]" in msg
    assert "[REDACTED_OPENROUTER_KEY]" in msg
