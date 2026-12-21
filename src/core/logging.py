"""Structured logging with automatic secret redaction."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Iterable

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"AIza[0-9A-Za-z\-_]{10,}"),
    re.compile(r"sk-or-v1-[0-9A-Za-z]{10,}"),
    re.compile(r"(Bearer\s+)[^\s,;\"']+", re.IGNORECASE),
    re.compile(r"([?&](?:key|app_id|app_key)=)[^&\s]+", re.IGNORECASE),
    re.compile(r"(bot)\d+:[A-Za-z0-9_-]{20,}"),
)

_DEFAULT_SECRET_ENV_VARS: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "OPENROUTER_API_KEY",
    "N8N_ENCRYPTION_KEY",
    "DATABASE_URL",
    "ADZUNA_APP_ID",
    "ADZUNA_APP_KEY",
    "LOCAL_API_TOKEN",
    "TELEGRAM_BOT_TOKEN",
)


class SecretRedactingFilter(logging.Filter):
    """Mask known API keys and sensitive tokens in log messages and args."""

    def __init__(self, extra_secrets: Iterable[str] | None = None) -> None:
        super().__init__()
        secrets: list[str] = []
        for var in _DEFAULT_SECRET_ENV_VARS:
            val = os.environ.get(var, "").strip()
            if val and not val.startswith("sqlite:"):
                secrets.append(val)
        if extra_secrets:
            secrets.extend(s for s in extra_secrets if s)
        self._literal_secrets = tuple(sorted(set(secrets), key=len, reverse=True))

    def redact_text(self, text: str) -> str:
        masked = text
        for secret in self._literal_secrets:
            masked = masked.replace(secret, "[REDACTED]")
        masked = _SECRET_PATTERNS[0].sub("[REDACTED_GEMINI_KEY]", masked)
        masked = _SECRET_PATTERNS[1].sub("[REDACTED_OPENROUTER_KEY]", masked)
        masked = _SECRET_PATTERNS[2].sub(r"\1[REDACTED]", masked)
        masked = _SECRET_PATTERNS[3].sub(r"\1[REDACTED]", masked)
        masked = _SECRET_PATTERNS[4].sub(r"\1[REDACTED_TELEGRAM_TOKEN]", masked)
        return masked

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = self.redact_text(rendered)
        record.args = ()
        return True


def configure_logging(
    level: str = "INFO",
    extra_secrets: Iterable[str] | None = None,
) -> logging.Logger:
    """Configure root logger with consistent formatting and secret redaction."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root_logger = logging.getLogger("job_hunt")
    root_logger.setLevel(numeric_level)

    if not root_logger.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            "%(asctime)sZ | %(levelname)s | %(name)s | %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
        handler.setFormatter(formatter)
        root_logger.addHandler(handler)

    redactor = SecretRedactingFilter(extra_secrets=extra_secrets)
    for handler in root_logger.handlers:
        handler.filters = [f for f in handler.filters if not isinstance(f, SecretRedactingFilter)]
        handler.addFilter(redactor)

    return root_logger
