"""Runtime registry of instantiated LLMProvider adapters."""

from __future__ import annotations

from ai.providers.base import LLMProvider
from core.contracts import AIProviderName


class ProviderRegistry:
    """Maps provider names (gemini, openrouter, ...) to adapter instances."""

    def __init__(self) -> None:
        self._providers: dict[str, LLMProvider] = {}

    def register(self, provider: LLMProvider) -> None:
        key = (
            provider.name.value
            if isinstance(provider.name, AIProviderName)
            else str(provider.name)
        )
        self._providers[key] = provider

    def get(self, name: str | AIProviderName) -> LLMProvider:
        key = name.value if isinstance(name, AIProviderName) else str(name)
        if key not in self._providers:
            raise KeyError(f"LLMProvider '{key}' is not registered.")
        return self._providers[key]

    def list_providers(self) -> list[str]:
        return sorted(self._providers.keys())
