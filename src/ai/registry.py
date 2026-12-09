"""Model registry tracking verified capabilities and production approval."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from ai.exceptions import UnsupportedModelError
from core.config import load_yaml_config


class ModelEntry(BaseModel):
    provider: str
    model_id: str
    display_name: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    supports_structured_output: bool | None = None
    context_window: int | None = None
    availability_status: str = "unverified"
    approved_for_production: bool = False
    last_tested_utc: str | None = None


class ModelRegistry:
    """In-memory view of config/model_registry.yaml."""

    def __init__(
        self,
        models: list[ModelEntry] | None = None,
        registry_version: str = "1.0.0",
    ) -> None:
        self.registry_version = registry_version
        self._entries: dict[tuple[str, str], ModelEntry] = {
            (m.provider, m.model_id): m for m in (models or [])
        }

    @classmethod
    def from_yaml(cls, path: str | Path) -> ModelRegistry:
        data = load_yaml_config(path)
        raw_models = data.get("models") or []
        entries = [ModelEntry.model_validate(item) for item in raw_models]
        return cls(
            models=entries,
            registry_version=str(data.get("registry_version", "1.0.0")),
        )

    def get(self, provider: str, model_id: str) -> ModelEntry | None:
        return self._entries.get((provider, model_id))

    def list_models(self, provider: str | None = None) -> list[ModelEntry]:
        items = list(self._entries.values())
        if provider:
            items = [m for m in items if m.provider == provider]
        return sorted(items, key=lambda m: (m.provider, m.model_id))

    def check_capability(
        self,
        provider: str,
        model_id: str,
        *,
        require_structured_output: bool = False,
    ) -> None:
        """Raise UnsupportedModelError if a registered model lacks a required capability."""
        entry = self.get(provider, model_id)
        if entry is None:
            return
        if entry.availability_status == "disabled":
            raise UnsupportedModelError(
                f"Model '{provider}/{model_id}' is marked disabled in registry.",
                provider=provider,
            )
        if require_structured_output and entry.supports_structured_output is False:
            raise UnsupportedModelError(
                f"Model '{provider}/{model_id}' does not support structured output.",
                provider=provider,
            )
