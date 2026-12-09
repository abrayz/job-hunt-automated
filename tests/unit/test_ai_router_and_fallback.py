"""Tests for TaskRouter, bounded retries, automatic fallback, and audit persistence."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from ai.exceptions import (
    AllProvidersFailedError,
    InvalidAPIKeyError,
    InvalidRequestError,
    UnsupportedModelError,
    ValidationFailedError,
)
from ai.performance import PerformanceTracker
from ai.pricing import PricingCatalog, PricingRate
from ai.providers.gemini import GeminiProvider
from ai.providers.openrouter import OpenRouterProvider
from ai.providers.registry import ProviderRegistry
from ai.registry import ModelEntry, ModelRegistry
from ai.router import ProviderModelTarget, RoutingConfig, TaskRouteConfig, TaskRouter
from core.contracts import CostType, ErrorCategory, ModelRunStatus
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.ai_runs import AIRunRepository


class MatchSchema(BaseModel):
    should_apply: bool
    summary: str


def _make_router(
    *,
    gemini_handler,
    openrouter_handler,
    max_retries: int = 1,
    quality_threshold: float = 0.85,
    model_registry: ModelRegistry | None = None,
) -> tuple[TaskRouter, AIRunRepository, DatabaseManager, list[float]]:
    db = DatabaseManager(":memory:")
    MigrationRunner(db).apply_pending()
    repo = AIRunRepository(db)
    tracker = PerformanceTracker(repo)

    registry = ProviderRegistry()
    registry.register(
        GeminiProvider(
            api_key="AIza_test",
            client=httpx.Client(transport=httpx.MockTransport(gemini_handler)),
        )
    )
    registry.register(
        OpenRouterProvider(
            api_key="sk-or-test",
            client=httpx.Client(transport=httpx.MockTransport(openrouter_handler)),
        )
    )

    routing = RoutingConfig(
        routing_version="1.0.0",
        tasks={
            "job_matching": TaskRouteConfig(
                preferred=ProviderModelTarget(provider="gemini", model="gemini-primary"),
                fallback=ProviderModelTarget(provider="openrouter", model="openrouter-fallback"),
                output_format="json",
                quality_threshold=quality_threshold,
                max_retries=max_retries,
                timeout_seconds=10.0,
            )
        },
    )
    pricing = PricingCatalog(
        rates=[
            PricingRate(
                provider="openrouter",
                model_id="openrouter-fallback",
                effective_from_utc="2026-01-01T00:00:00Z",
                input_cost_per_1m=1.0,
                output_cost_per_1m=2.0,
            )
        ]
    )
    sleeps: list[float] = []
    router = TaskRouter(
        routing_config=routing,
        provider_registry=registry,
        pricing_catalog=pricing,
        performance_tracker=tracker,
        model_registry=model_registry,
        sleep_fn=sleeps.append,
        base_backoff_seconds=0.01,
    )
    return router, repo, db, sleeps


def test_gemini_429_triggers_bounded_retry_then_openrouter_fallback() -> None:
    gem_calls = 0
    or_calls = 0

    def gem_handler(request: httpx.Request) -> httpx.Response:
        nonlocal gem_calls
        gem_calls += 1
        return httpx.Response(429, text="Rate limit", headers={"retry-after": "0.02"})

    def or_handler(request: httpx.Request) -> httpx.Response:
        nonlocal or_calls
        or_calls += 1
        return httpx.Response(
            200,
            json={
                "id": "or-fallback-1",
                "choices": [
                    {
                        "message": {
                            "content": '{"should_apply": true, "summary": "Strong K8s match"}'
                        }
                    }
                ],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
            },
        )

    router, repo, db, sleeps = _make_router(
        gemini_handler=gem_handler,
        openrouter_handler=or_handler,
        max_retries=1,
    )
    try:
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, dedup_key, company_name, title, description, primary_url,
                    discovered_at_utc, last_seen_at_utc
                ) VALUES (
                    'job_123', 'k_123', 'Acme', 'SRE', 'K8s', 'https://example.com/123',
                    '2026-12-09T00:00:00Z', '2026-12-09T00:00:00Z'
                );
                """
            )
        res = router.execute(
            "job_matching",
            [{"role": "user", "content": "Match job"}],
            response_schema=MatchSchema,
            context={"job_id": "job_123", "prompt_version": "v1"},
        )
        assert gem_calls == 2  # initial + 1 retry
        assert or_calls == 1
        assert sleeps == [0.02]
        assert res.provider.value == "openrouter"
        assert res.status == ModelRunStatus.FALLBACK_SUCCESS
        assert res.fallback_used is True
        assert res.cost_type == CostType.ESTIMATED
        assert res.estimated_cost == pytest.approx(0.002)

        runs = repo.get_runs_by_correlation(res.correlation_id)
        assert len(runs) == 2
        assert runs[0]["status"] == "failure"
        assert runs[0]["error_category"] == ErrorCategory.RATE_LIMIT.value
        assert runs[1]["status"] == "fallback_success"
        assert runs[1]["fallback_used"] == 1
        assert runs[1]["fallback_reason"] == ErrorCategory.RATE_LIMIT.value
        assert runs[1]["job_id"] == "job_123"
    finally:
        db.close()


def test_non_recoverable_auth_error_does_not_fallback() -> None:
    or_called = False

    def gem_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="Invalid API key")

    def or_handler(request: httpx.Request) -> httpx.Response:
        nonlocal or_called
        or_called = True
        return httpx.Response(200, json={})

    router, repo, db, _ = _make_router(
        gemini_handler=gem_handler,
        openrouter_handler=or_handler,
        max_retries=2,
    )
    try:
        with pytest.raises(InvalidAPIKeyError):
            router.execute("job_matching", [{"role": "user", "content": "hi"}])
        assert or_called is False
        runs = repo.list_runs()
        assert len(runs) == 1
        assert runs[0]["error_category"] == ErrorCategory.INVALID_API_KEY.value
    finally:
        db.close()


def test_both_providers_unavailable_records_both_and_raises() -> None:
    def gem_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Gemini down")

    def or_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="OpenRouter down")

    router, repo, db, _ = _make_router(
        gemini_handler=gem_handler,
        openrouter_handler=or_handler,
        max_retries=0,
    )
    try:
        with pytest.raises(AllProvidersFailedError) as exc:
            router.execute("job_matching", [{"role": "user", "content": "hi"}])
        assert len(exc.value.attempts) == 2
        runs = repo.get_runs_by_correlation(exc.value.correlation_id)
        assert len(runs) == 2
        assert all(r["status"] == "failure" for r in runs)
    finally:
        db.close()


def test_validation_failure_does_not_lower_threshold() -> None:
    def gem_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": '{"wrong": "fields"}'}]}}]},
        )

    def or_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    router, repo, db, _ = _make_router(
        gemini_handler=gem_handler,
        openrouter_handler=or_handler,
        quality_threshold=0.9,
    )
    try:
        with pytest.raises(ValidationFailedError):
            router.execute(
                "job_matching",
                [{"role": "user", "content": "hi"}],
                response_schema=MatchSchema,
            )
        runs = repo.list_runs()
        assert len(runs) == 1
        assert runs[0]["status"] == "validation_failure"
        assert runs[0]["validation_status"] == "fail"
    finally:
        db.close()


def test_idempotency_and_config_reload_and_capability_check(tmp_path: Path) -> None:
    calls = 0

    def gem_handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": '{"should_apply": true, "summary": "ok"}'}]
                        }
                    }
                ]
            },
        )

    def or_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    model_reg = ModelRegistry(
        models=[
            ModelEntry(
                provider="gemini",
                model_id="no-json-model",
                supports_structured_output=False,
            )
        ]
    )
    router, _, db, _ = _make_router(
        gemini_handler=gem_handler,
        openrouter_handler=or_handler,
        model_registry=model_reg,
    )
    try:
        r1 = router.execute(
            "job_matching",
            [{"role": "user", "content": "hi"}],
            response_schema=MatchSchema,
            idempotency_key="idem-1",
        )
        r2 = router.execute(
            "job_matching",
            [{"role": "user", "content": "hi"}],
            response_schema=MatchSchema,
            idempotency_key="idem-1",
        )
        assert calls == 1
        assert r1.request_id == r2.request_id

        # Swap model via YAML reload without Python code changes
        yaml_path = tmp_path / "routing.yaml"
        yaml_path.write_text(
            """
routing_version: "1.0.1"
tasks:
  job_matching:
    preferred:
      provider: gemini
      model: "no-json-model"
    output_format: json
""".strip(),
            encoding="utf-8",
        )
        router.reload_config(yaml_path)
        with pytest.raises(UnsupportedModelError):
            router.execute(
                "job_matching",
                [{"role": "user", "content": "hi"}],
                response_schema=MatchSchema,
            )

        with pytest.raises(InvalidRequestError):
            router.execute("unknown_task", [{"role": "user", "content": "hi"}])
    finally:
        db.close()
