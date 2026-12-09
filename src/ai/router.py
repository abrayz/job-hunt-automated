"""Central task-based AI router with bounded retries and automatic fallback."""

from __future__ import annotations

import random
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ai.exceptions import (
    AIProviderError,
    AllProvidersFailedError,
    InvalidRequestError,
    ValidationFailedError,
)
from ai.performance import PerformanceTracker
from ai.pricing import PricingCatalog
from ai.providers.base import ProviderCallResult
from ai.providers.registry import ProviderRegistry
from ai.registry import ModelRegistry
from ai.validation import OutputValidator
from core.config import load_yaml_config
from core.contracts import (
    CostType,
    ErrorCategory,
    ModelRunStatus,
    NormalizedAIResponse,
    utc_now_iso,
)


class ProviderModelTarget(BaseModel):
    provider: str
    model: str = ""


class TaskRouteConfig(BaseModel):
    preferred: ProviderModelTarget
    fallback: ProviderModelTarget | None = None
    output_format: str = "json"
    quality_threshold: float = 0.85
    max_retries: int = 2
    timeout_seconds: float = 60.0
    max_tokens: int | None = None
    require_validation: bool = False


class RoutingConfig(BaseModel):
    routing_version: str = "1.0.0"
    updated_at_utc: str | None = None
    tasks: dict[str, TaskRouteConfig] = Field(default_factory=dict)

    @classmethod
    def from_yaml(
        cls,
        path: str | Path,
        env: dict[str, str] | None = None,
    ) -> RoutingConfig:
        data = load_yaml_config(path, env=env)
        return cls.model_validate(data)


class TaskRouter:
    """Executes AI tasks using configuration-driven routing, fallback, and audit logging."""

    def __init__(
        self,
        routing_config: RoutingConfig,
        provider_registry: ProviderRegistry,
        pricing_catalog: PricingCatalog | None = None,
        performance_tracker: PerformanceTracker | None = None,
        model_registry: ModelRegistry | None = None,
        validator: OutputValidator | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        base_backoff_seconds: float = 0.5,
    ) -> None:
        self.routing_config = routing_config
        self.provider_registry = provider_registry
        self.pricing_catalog = pricing_catalog or PricingCatalog()
        self.performance_tracker = performance_tracker
        self.model_registry = model_registry
        self.validator = validator or OutputValidator()
        self.sleep_fn = sleep_fn
        self.base_backoff_seconds = base_backoff_seconds
        self._idempotency_cache: dict[str, NormalizedAIResponse] = {}

    def reload_config(
        self,
        path: str | Path,
        env: dict[str, str] | None = None,
    ) -> None:
        """Reload task routing configuration from YAML without modifying Python code."""
        self.routing_config = RoutingConfig.from_yaml(path, env=env)

    def _compute_backoff(self, attempt: int, err: AIProviderError) -> float:
        if err.retry_after_seconds is not None:
            return min(err.retry_after_seconds, 30.0)
        delay = self.base_backoff_seconds * (2**attempt)
        jitter = random.uniform(0.0, 0.25 * self.base_backoff_seconds)
        return min(delay + jitter, 30.0)

    def _execute_target(
        self,
        *,
        task_name: str,
        target: ProviderModelTarget,
        route: TaskRouteConfig,
        messages: list[dict[str, str]],
        response_schema: Any,
        parameters: dict[str, Any] | None,
        correlation_id: str,
        fallback_used: bool,
        fallback_reason: str | None,
        context: dict[str, str] | None,
        allow_retries: bool,
    ) -> NormalizedAIResponse:
        if not target.model.strip():
            raise InvalidRequestError(
                f"No model configured for task '{task_name}' on provider '{target.provider}'.",
                provider=target.provider,
            )

        expects_structured = response_schema is not None or route.output_format == "json"
        if self.model_registry is not None:
            self.model_registry.check_capability(
                target.provider,
                target.model,
                require_structured_output=expects_structured,
            )

        provider = self.provider_registry.get(target.provider)
        model_config = {
            "model": target.model,
            "timeout_seconds": route.timeout_seconds,
            "max_tokens": route.max_tokens,
            "output_format": route.output_format,
        }

        max_attempts = (route.max_retries + 1) if allow_retries else 1
        last_error: AIProviderError | None = None

        for attempt in range(max_attempts):
            started_at = utc_now_iso()
            try:
                call_result: ProviderCallResult = provider.generate(
                    task=task_name,
                    messages=messages,
                    model_config=model_config,
                    response_schema=response_schema,
                    parameters=parameters,
                )
            except AIProviderError as exc:
                last_error = exc
                if not exc.recoverable:
                    if self.performance_tracker:
                        self.performance_tracker.record_failure(
                            task_name=task_name,
                            provider_id=target.provider,
                            model_id=target.model,
                            correlation_id=correlation_id,
                            routing_version=self.routing_config.routing_version,
                            started_at_utc=started_at,
                            retry_count=attempt,
                            fallback_used=fallback_used,
                            fallback_reason=fallback_reason,
                            error_category=exc.category,
                            context=context,
                        )
                    raise

                if attempt + 1 < max_attempts:
                    self.sleep_fn(self._compute_backoff(attempt, exc))
                    continue

                if self.performance_tracker:
                    self.performance_tracker.record_failure(
                        task_name=task_name,
                        provider_id=target.provider,
                        model_id=target.model,
                        correlation_id=correlation_id,
                        routing_version=self.routing_config.routing_version,
                        started_at_utc=started_at,
                        retry_count=attempt,
                        fallback_used=fallback_used,
                        fallback_reason=fallback_reason,
                        error_category=exc.category,
                        context=context,
                    )
                raise

            est_cost, currency, cost_type = self.pricing_catalog.estimate_cost(
                provider=call_result.provider.value,
                model_id=call_result.model,
                usage=call_result.usage,
                as_of_utc=started_at,
            )

            val_result = self.validator.validate(
                call_result.content,
                response_schema=response_schema,
                quality_threshold=route.quality_threshold,
            )
            val_status = "pass" if val_result.passed else "fail"

            if not val_result.passed:
                if self.performance_tracker:
                    self.performance_tracker.record_failure(
                        task_name=task_name,
                        provider_id=call_result.provider.value,
                        model_id=call_result.model,
                        correlation_id=correlation_id,
                        routing_version=self.routing_config.routing_version,
                        started_at_utc=started_at,
                        retry_count=attempt,
                        fallback_used=fallback_used,
                        fallback_reason=fallback_reason,
                        error_category=ErrorCategory.VALIDATION_ERROR,
                        status=ModelRunStatus.VALIDATION_FAILURE,
                        validation_score=val_result.score,
                        validation_status=val_status,
                        latency_ms=call_result.latency_ms,
                        input_tokens=call_result.usage.input_tokens,
                        output_tokens=call_result.usage.output_tokens,
                        total_tokens=call_result.usage.total_tokens,
                        estimated_cost=est_cost,
                        actual_cost=call_result.actual_cost,
                        cost_currency=currency,
                        cost_type=(
                            CostType.ACTUAL if call_result.actual_cost is not None else cost_type
                        ),
                        context=context,
                    )
                raise ValidationFailedError(
                    f"Output validation failed for {target.provider}/{target.model}: "
                    + "; ".join(val_result.errors),
                    provider=target.provider,
                    errors=val_result.errors,
                )

            if self.performance_tracker:
                self.performance_tracker.record_success(
                    task_name=task_name,
                    call_result=call_result,
                    correlation_id=correlation_id,
                    routing_version=self.routing_config.routing_version,
                    started_at_utc=started_at,
                    retry_count=attempt,
                    fallback_used=fallback_used,
                    fallback_reason=fallback_reason,
                    estimated_cost=est_cost,
                    cost_currency=currency,
                    cost_type=cost_type,
                    validation_score=val_result.score,
                    validation_status=val_status,
                    context=context,
                )

            effective_cost_type = (
                CostType.ACTUAL if call_result.actual_cost is not None else cost_type
            )
            return NormalizedAIResponse(
                task=task_name,
                provider=call_result.provider,
                model=call_result.model,
                status=(
                    ModelRunStatus.FALLBACK_SUCCESS if fallback_used else ModelRunStatus.SUCCESS
                ),
                content=call_result.content,
                raw_text=call_result.raw_text,
                usage=call_result.usage,
                latency_ms=call_result.latency_ms,
                estimated_cost=est_cost,
                actual_cost=call_result.actual_cost,
                currency=currency,
                cost_type=effective_cost_type,
                request_id=call_result.request_id,
                correlation_id=correlation_id,
                fallback_used=fallback_used,
                validation_score=val_result.score,
                validation_status=val_status,
            )

        assert last_error is not None
        raise last_error

    def execute(
        self,
        task_name: str,
        messages: list[dict[str, str]],
        *,
        response_schema: Any = None,
        parameters: dict[str, Any] | None = None,
        context: dict[str, str] | None = None,
        idempotency_key: str | None = None,
    ) -> NormalizedAIResponse:
        """Execute an AI task with error classification and bounded provider fallback."""
        if idempotency_key and idempotency_key in self._idempotency_cache:
            return self._idempotency_cache[idempotency_key]

        route = self.routing_config.tasks.get(task_name)
        if route is None:
            raise InvalidRequestError(
                f"Unknown AI task '{task_name}' in routing configuration.",
                provider="router",
            )

        correlation_id = f"corr_{uuid.uuid4().hex[:14]}"
        attempts: list[dict[str, Any]] = []

        try:
            response = self._execute_target(
                task_name=task_name,
                target=route.preferred,
                route=route,
                messages=messages,
                response_schema=response_schema,
                parameters=parameters,
                correlation_id=correlation_id,
                fallback_used=False,
                fallback_reason=None,
                context=context,
                allow_retries=True,
            )
            if idempotency_key:
                self._idempotency_cache[idempotency_key] = response
            return response
        except AIProviderError as primary_err:
            attempts.append(
                {
                    "provider": route.preferred.provider,
                    "model": route.preferred.model,
                    "category": primary_err.category.value,
                    "recoverable": primary_err.recoverable,
                    "message": str(primary_err),
                }
            )
            if not primary_err.recoverable:
                raise

            if route.fallback is None or not route.fallback.model.strip():
                raise AllProvidersFailedError(
                    f"Primary provider failed for '{task_name}' and no fallback is configured.",
                    correlation_id=correlation_id,
                    attempts=attempts,
                ) from primary_err

            try:
                response = self._execute_target(
                    task_name=task_name,
                    target=route.fallback,
                    route=route,
                    messages=messages,
                    response_schema=response_schema,
                    parameters=parameters,
                    correlation_id=correlation_id,
                    fallback_used=True,
                    fallback_reason=primary_err.category.value,
                    context=context,
                    allow_retries=False,
                )
                if idempotency_key:
                    self._idempotency_cache[idempotency_key] = response
                return response
            except AIProviderError as fallback_err:
                attempts.append(
                    {
                        "provider": route.fallback.provider,
                        "model": route.fallback.model,
                        "category": fallback_err.category.value,
                        "recoverable": fallback_err.recoverable,
                        "message": str(fallback_err),
                    }
                )
                raise AllProvidersFailedError(
                    f"Both primary and fallback providers failed for task '{task_name}'.",
                    correlation_id=correlation_id,
                    attempts=attempts,
                ) from fallback_err
