"""Typed provider and routing exceptions with recoverable error classification."""

from __future__ import annotations

from typing import Any

from core.contracts import ErrorCategory


class AIProviderError(Exception):
    """Base error for AI provider and routing failures."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        category: ErrorCategory,
        recoverable: bool,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        retry_same_provider: bool | None = None,
        failover_eligible: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.category = category
        self.recoverable = recoverable
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.retry_same_provider = (
            recoverable if retry_same_provider is None else retry_same_provider
        )
        self.failover_eligible = (
            recoverable if failover_eligible is None else failover_eligible
        )


class RateLimitError(AIProviderError):
    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: int = 429,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.RATE_LIMIT,
            recoverable=True,
            status_code=status_code,
            retry_after_seconds=retry_after_seconds,
            retry_same_provider=True,
            failover_eligible=True,
        )


class QuotaExhaustedError(AIProviderError):
    """Quota exhausted: skip same-provider retry sleep and fail over immediately (TR-002)."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: int = 429,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.QUOTA_EXHAUSTED,
            recoverable=True,
            status_code=status_code,
            retry_after_seconds=retry_after_seconds,
            retry_same_provider=False,
            failover_eligible=True,
        )


class CreditDepletedError(AIProviderError):
    """HTTP 402 / 403 spending-cap error: immediate failover without retries (TR-001)."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: int = 402,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.QUOTA_EXHAUSTED,
            recoverable=True,
            status_code=status_code,
            retry_after_seconds=retry_after_seconds,
            retry_same_provider=False,
            failover_eligible=True,
        )


class BudgetExceededError(AIProviderError):
    """Software budget guardrail / circuit-breaker block on a provider (TR-006)."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.QUOTA_EXHAUSTED,
            recoverable=True,
            status_code=None,
            retry_after_seconds=None,
            retry_same_provider=False,
            failover_eligible=True,
        )


class ProviderTimeoutError(AIProviderError):
    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.TIMEOUT,
            recoverable=True,
        )


class ProviderServerError(AIProviderError):
    def __init__(self, message: str, *, provider: str, status_code: int = 500) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.SERVER_ERROR,
            recoverable=True,
            status_code=status_code,
        )


class ProviderConnectionError(AIProviderError):
    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.CONNECTION_ERROR,
            recoverable=True,
        )


class InvalidAPIKeyError(AIProviderError):
    def __init__(self, message: str, *, provider: str, status_code: int = 401) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.INVALID_API_KEY,
            recoverable=False,
            status_code=status_code,
        )


class AuthenticationError(AIProviderError):
    def __init__(self, message: str, *, provider: str, status_code: int = 403) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.AUTH_ERROR,
            recoverable=False,
            status_code=status_code,
        )


class InvalidRequestError(AIProviderError):
    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: int | None = 400,
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.INVALID_REQUEST,
            recoverable=False,
            status_code=status_code,
        )


class SchemaOutputError(AIProviderError):
    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.SCHEMA_ERROR,
            recoverable=False,
        )


class UnsupportedModelError(AIProviderError):
    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: int | None = 404,
    ) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.UNSUPPORTED_MODEL,
            recoverable=False,
            status_code=status_code,
        )


class ValidationFailedError(AIProviderError):
    def __init__(self, message: str, *, provider: str, errors: list[str] | None = None) -> None:
        super().__init__(
            message,
            provider=provider,
            category=ErrorCategory.VALIDATION_ERROR,
            recoverable=False,
        )
        self.errors = errors or []


class AllProvidersFailedError(Exception):
    """Raised when both primary and fallback providers fail."""

    def __init__(
        self,
        message: str,
        *,
        correlation_id: str,
        attempts: list[dict[str, Any]],
    ) -> None:
        super().__init__(message)
        self.correlation_id = correlation_id
        self.attempts = attempts


def _parse_retry_after(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        value = float(raw.strip())
        return value if value >= 0 else None
    except ValueError:
        return None


_BUDGET_CAP_MARKERS = (
    "spend",
    "spending limit",
    "budget",
    "credit limit",
    "key limit",
    "credits depleted",
    "exceeded your",
    "prepayment",
    "insufficient credit",
)


def classify_http_error(
    provider: str,
    status_code: int,
    body_text: str,
    retry_after_header: str | None = None,
) -> AIProviderError:
    """Classify an HTTP error status/body into recoverable vs non-recoverable AIProviderError."""
    lower = body_text.lower()
    retry_after = _parse_retry_after(retry_after_header)
    snippet = body_text[:300]

    if status_code == 402:
        return CreditDepletedError(
            f"{provider} credits depleted (HTTP 402): {snippet}",
            provider=provider,
            status_code=status_code,
            retry_after_seconds=retry_after,
        )

    if status_code == 429:
        if any(tok in lower for tok in ("quota", "insufficient_quota", "exhausted", "credit")):
            return QuotaExhaustedError(
                f"{provider} quota exhausted (HTTP 429): {snippet}",
                provider=provider,
                status_code=status_code,
                retry_after_seconds=retry_after,
            )
        return RateLimitError(
            f"{provider} rate limited (HTTP 429): {snippet}",
            provider=provider,
            status_code=status_code,
            retry_after_seconds=retry_after,
        )

    if status_code == 401:
        return InvalidAPIKeyError(
            f"{provider} authentication failed (HTTP 401): {snippet}",
            provider=provider,
            status_code=status_code,
        )

    if status_code == 403:
        if any(marker in lower for marker in _BUDGET_CAP_MARKERS):
            return CreditDepletedError(
                f"{provider} spending/budget cap reached (HTTP 403): {snippet}",
                provider=provider,
                status_code=status_code,
                retry_after_seconds=retry_after,
            )
        if "api key" in lower or "api_key_invalid" in lower:
            return InvalidAPIKeyError(
                f"{provider} invalid API key (HTTP 403): {snippet}",
                provider=provider,
                status_code=status_code,
            )
        return AuthenticationError(
            f"{provider} permission denied (HTTP 403): {snippet}",
            provider=provider,
            status_code=status_code,
        )

    if status_code == 404:
        return UnsupportedModelError(
            f"{provider} model/endpoint not found (HTTP 404): {snippet}",
            provider=provider,
            status_code=status_code,
        )

    if status_code in (400, 422):
        if "api key" in lower or "api_key_invalid" in lower:
            return InvalidAPIKeyError(
                f"{provider} invalid API key (HTTP {status_code}): {snippet}",
                provider=provider,
                status_code=status_code,
            )
        if "not found" in lower or "unsupported" in lower:
            return UnsupportedModelError(
                f"{provider} unsupported model or capability (HTTP {status_code}): {snippet}",
                provider=provider,
                status_code=status_code,
            )
        return InvalidRequestError(
            f"{provider} invalid request (HTTP {status_code}): {snippet}",
            provider=provider,
            status_code=status_code,
        )

    if 500 <= status_code < 600:
        return ProviderServerError(
            f"{provider} server error (HTTP {status_code}): {snippet}",
            provider=provider,
            status_code=status_code,
        )

    return AIProviderError(
        f"{provider} unexpected HTTP {status_code}: {snippet}",
        provider=provider,
        category=ErrorCategory.UNKNOWN,
        recoverable=False,
        status_code=status_code,
    )
