"""Common LLMProvider abstraction decoupled from vendor SDKs."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, Field

from core.contracts import AIProviderName, TokenUsage


class ProviderCallResult(BaseModel):
    """Normalized low-level result returned by a provider adapter."""

    provider: AIProviderName
    model: str
    content: Any
    raw_text: str
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: int
    actual_cost: float | None = None
    currency: str = "USD"
    request_id: str
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class LLMProvider(ABC):
    """Abstract base class for all runtime LLM provider adapters."""

    name: AIProviderName

    @abstractmethod
    def generate(
        self,
        task: str,
        messages: list[dict[str, str]],
        model_config: dict[str, Any],
        response_schema: Any = None,
        parameters: dict[str, Any] | None = None,
    ) -> ProviderCallResult:
        """Execute a completion request and return a normalized ProviderCallResult."""

    @abstractmethod
    def health_check(self) -> dict[str, Any]:
        """Verify configuration/connectivity without exposing credentials."""

    @abstractmethod
    def get_usage(self, response: dict[str, Any]) -> TokenUsage:
        """Extract TokenUsage from a raw provider response payload."""
