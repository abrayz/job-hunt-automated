"""Configuration loading and environment placeholder expansion."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::([^}]*))?\}")


def expand_env_placeholders(value: Any, env: dict[str, str] | None = None) -> Any:
    """Recursively expand ${VAR} and ${VAR:default} placeholders in loaded YAML data."""
    source_env = env if env is not None else os.environ
    if isinstance(value, str):
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default = match.group(2)
            env_val = source_env.get(var_name)
            if env_val is not None and env_val != "":
                return env_val
            return default if default is not None else ""

        return _ENV_PATTERN.sub(_replace, value)
    if isinstance(value, list):
        return [expand_env_placeholders(item, source_env) for item in value]
    if isinstance(value, dict):
        return {k: expand_env_placeholders(v, source_env) for k, v in value.items()}
    return value


def load_yaml_config(
    path: str | Path,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Load a YAML file and expand environment placeholders."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {file_path}")
    raw = yaml.safe_load(file_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Expected mapping at root of {file_path}")
    return expand_env_placeholders(raw, env=env)


class DatabaseSettings(BaseModel):
    type: str = "sqlite"
    url: str = "sqlite:///data/job_hunt.db"


class LoggingSettings(BaseModel):
    level: str = "INFO"


class PathsSettings(BaseModel):
    data_dir: Path = Path("data")
    candidate_profile: Path = Path("data/candidate_profile.yaml")
    model_routing: Path = Path("config/model_routing.yaml")
    model_registry: Path = Path("config/model_registry.yaml")
    pricing: Path = Path("config/pricing.yaml")


class DiscoverySettings(BaseModel):
    target_market: str = "India"
    target_locations: list[str] = Field(default_factory=list)


class AppSettings(BaseModel):
    """Top-level application settings loaded from config/app.yaml and .env."""

    name: str = "job-hunt-automated"
    environment: str = "development"
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    paths: PathsSettings = Field(default_factory=PathsSettings)
    discovery: DiscoverySettings = Field(default_factory=DiscoverySettings)
    gemini_api_key_configured: bool = False
    openrouter_api_key_configured: bool = False


def load_app_settings(
    config_path: str | Path = "config/app.yaml",
    dotenv_path: str | Path | None = ".env",
) -> AppSettings:
    """Load optional .env and parse config/app.yaml into AppSettings."""
    if dotenv_path is not None and Path(dotenv_path).exists():
        load_dotenv(dotenv_path=dotenv_path, override=False)

    data = load_yaml_config(config_path)
    app_section = data.get("app", {})
    return AppSettings(
        name=app_section.get("name", "job-hunt-automated"),
        environment=app_section.get("environment", "development"),
        database=DatabaseSettings.model_validate(data.get("database", {})),
        logging=LoggingSettings.model_validate(data.get("logging", {})),
        paths=PathsSettings.model_validate(data.get("paths", {})),
        discovery=DiscoverySettings.model_validate(data.get("discovery", {})),
        gemini_api_key_configured=bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        openrouter_api_key_configured=bool(os.environ.get("OPENROUTER_API_KEY", "").strip()),
    )
