"""Tests for Buckets A & B AI hardening, Pattern 2 escalation (TR-003), and Policy B."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from ai import (
    BudgetConfig,
    BudgetGuard,
    CreditDepletedError,
    GeminiProvider,
    OpenRouterProvider,
    PerformanceTracker,
    PricingCatalog,
    PricingRate,
    ProviderModelTarget,
    ProviderRegistry,
    QualityEscalationConfig,
    QuotaExhaustedError,
    RoutingConfig,
    TaskRouteConfig,
    TaskRouter,
    load_evaluation_dataset,
)
from ai.exceptions import AllProvidersFailedError, ValidationFailedError, classify_http_error
from ai.providers.schema_utils import (
    ensure_reasoning_max_tokens,
    prepare_gemini_json_schema,
    prepare_openrouter_response_format,
)
from core.contracts import CostType, ErrorCategory, ModelRunRecord, ModelRunStatus
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.ai_runs import AIRunRepository


class _NestedItem(BaseModel):
    skill: str
    note: str | None = None


class _SampleOutput(BaseModel):
    should_apply: bool
    items: list[_NestedItem]


def test_tr001_tr002_credit_depleted_and_quota_skip_retries() -> None:
    err_402 = classify_http_error("gemini", 402, "Your prepayment credits are depleted")
    assert isinstance(err_402, CreditDepletedError)
    assert err_402.recoverable is True
    assert err_402.retry_same_provider is False
    assert err_402.failover_eligible is True

    err_403_cap = classify_http_error("openrouter", 403, "Key spending limit exceeded")
    assert isinstance(err_403_cap, CreditDepletedError)
    assert err_403_cap.retry_same_provider is False
    assert err_403_cap.failover_eligible is True

    err_429_quota = classify_http_error("gemini", 429, "Quota exceeded for model")
    assert isinstance(err_429_quota, QuotaExhaustedError)
    assert err_429_quota.retry_same_provider is False

    gem_calls = 0
    or_calls = 0
    sleeps: list[float] = []

    def gem_handler(request: httpx.Request) -> httpx.Response:
        nonlocal gem_calls
        gem_calls += 1
        return httpx.Response(402, text="Your prepayment credits are depleted")

    def or_handler(request: httpx.Request) -> httpx.Response:
        nonlocal or_calls
        or_calls += 1
        return httpx.Response(
            200,
            json={
                "id": "or-ok",
                "choices": [{"message": {"content": '{"should_apply": true, "items": []}'}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
            },
        )

    reg = ProviderRegistry()
    reg.register(
        GeminiProvider(
            api_key="AIza_fake",
            client=httpx.Client(transport=httpx.MockTransport(gem_handler)),
        )
    )
    reg.register(
        OpenRouterProvider(
            api_key="sk-or-fake",
            client=httpx.Client(transport=httpx.MockTransport(or_handler)),
        )
    )
    routing = RoutingConfig(
        routing_version="1.1.0",
        tasks={
            "job_classification": TaskRouteConfig(
                preferred=ProviderModelTarget(provider="gemini", model="gemini-4-neon"),
                fallback=ProviderModelTarget(
                    provider="openrouter", model="deepseek/deepseek-v4.1-flash-1214"
                ),
                max_retries=3,
            )
        },
    )
    router = TaskRouter(routing, reg, sleep_fn=sleeps.append)
    res = router.execute(
        "job_classification",
        [{"role": "user", "content": "classify"}],
        response_schema=_SampleOutput,
    )
    assert gem_calls == 1  # skipped retries on 402
    assert sleeps == []
    assert or_calls == 1
    assert res.provider.value == "openrouter"
    assert res.fallback_used is True


def test_tr003_pattern2_selective_quality_escalation() -> None:
    def gem_handler(request: httpx.Request) -> httpx.Response:
        # Valid JSON, missing required fields -> ValidationFailedError
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": '{"bad": 1}'}]}}]},
        )

    def or_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "or-esc",
                "choices": [
                    {
                        "message": {
                            "content": (
                                '{"should_apply": true, '
                                '"items": [{"skill": "Kubernetes", "note": null}]}'
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 80, "completion_tokens": 40, "total_tokens": 120},
            },
        )

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = AIRunRepository(db)
        tracker = PerformanceTracker(repo)
        reg = ProviderRegistry()
        reg.register(
            GeminiProvider(
                api_key="AIza_fake",
                client=httpx.Client(transport=httpx.MockTransport(gem_handler)),
            )
        )
        reg.register(
            OpenRouterProvider(
                api_key="sk-or-fake",
                client=httpx.Client(transport=httpx.MockTransport(or_handler)),
            )
        )
        routing = RoutingConfig(
            routing_version="1.1.0",
            tasks={
                "job_classification": TaskRouteConfig(
                    preferred=ProviderModelTarget(provider="gemini", model="gemini-lite"),
                    fallback=ProviderModelTarget(provider="openrouter", model="or-esc"),
                    quality_escalation=QualityEscalationConfig(enabled=False),
                ),
                "job_matching": TaskRouteConfig(
                    preferred=ProviderModelTarget(provider="gemini", model="gemini-hydro"),
                    fallback=ProviderModelTarget(provider="openrouter", model="or-esc"),
                    quality_threshold=0.9,
                    quality_escalation=QualityEscalationConfig(
                        enabled=True,
                        on_schema_error=True,
                        on_validation_failure=True,
                        max_escalations=1,
                    ),
                ),
            },
        )
        router = TaskRouter(routing, reg, performance_tracker=tracker)

        # Disabled task still raises ValidationFailedError directly
        with pytest.raises(ValidationFailedError):
            router.execute(
                "job_classification",
                [{"role": "user", "content": "hi"}],
                response_schema=_SampleOutput,
            )

        # Enabled Pattern 2 task escalates once and shares correlation_id
        res = router.execute(
            "job_matching",
            [{"role": "user", "content": "hi"}],
            response_schema=_SampleOutput,
        )
        assert res.provider.value == "openrouter"
        assert res.fallback_used is True
        runs = repo.get_runs_by_correlation(res.correlation_id)
        assert len(runs) == 2
        assert runs[0]["status"] == "validation_failure"
        assert runs[1]["status"] == "fallback_success"
        assert str(runs[1]["fallback_reason"]).startswith("quality_escalation:")
    finally:
        db.close()


def test_tr004_tr005_strict_schema_and_reasoning_budget_headroom() -> None:
    raw = _SampleOutput.model_json_schema()
    gem_schema = prepare_gemini_json_schema(raw)
    assert "$defs" not in gem_schema
    assert gem_schema["properties"]["items"]["items"]["properties"]["note"]["nullable"] is True

    or_fmt = prepare_openrouter_response_format("job matching!", raw)
    assert or_fmt["type"] == "json_schema"
    assert or_fmt["json_schema"]["name"] == "job_matching"
    assert or_fmt["json_schema"]["schema"]["additionalProperties"] is False

    assert ensure_reasoning_max_tokens(64, reasoning_effort="low") == 768

    captured_gem: dict[str, object] = {}
    captured_or: dict[str, object] = {}

    def gem_handler(request: httpx.Request) -> httpx.Response:
        captured_gem["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": '{"should_apply": true, "items": []}'}]}}
                ]
            },
        )

    def or_handler(request: httpx.Request) -> httpx.Response:
        captured_or["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"should_apply": true, "items": []}'}}]
            },
        )

    gem = GeminiProvider(
        api_key="AIza_fake",
        client=httpx.Client(transport=httpx.MockTransport(gem_handler)),
    )
    gem.generate(
        "job_matching",
        [{"role": "user", "content": "hi"}],
        {"model": "gemini-4-hydrogen", "max_tokens": 64, "reasoning_effort": "low"},
        response_schema=_SampleOutput,
    )
    gem_gen_cfg = captured_gem["body"]["generationConfig"]  # type: ignore[index]
    assert "responseJsonSchema" in gem_gen_cfg
    assert gem_gen_cfg["thinkingConfig"] == {"thinkingBudget": 512}
    assert gem_gen_cfg["maxOutputTokens"] == 768

    or_prov = OpenRouterProvider(
        api_key="sk-or-fake",
        client=httpx.Client(transport=httpx.MockTransport(or_handler)),
    )
    or_prov.generate(
        "job_matching",
        [{"role": "user", "content": "hi"}],
        {
            "model": "deepseek/deepseek-v4.1-flash-1214",
            "max_tokens": 64,
            "reasoning_effort": "medium",
            "supports_structured_output": True,
        },
        response_schema=_SampleOutput,
    )
    or_body = captured_or["body"]  # type: ignore[assignment]
    assert or_body["response_format"]["type"] == "json_schema"  # type: ignore[index]
    assert or_body["reasoning"] == {"effort": "medium"}  # type: ignore[index]
    assert or_body["max_tokens"] == 2304  # type: ignore[index]


def test_tr006_budget_guard_alerts_breaker_and_auth_key_sync() -> None:
    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = AIRunRepository(db)
        guard = BudgetGuard(
            BudgetConfig(
                hard_limit_usd=2.00,
                software_stop_usd=1.85,
                alert_thresholds=(0.50, 0.75, 0.90),
            ),
            ai_run_repo=repo,
        )
        pricing = PricingCatalog(
            rates=[
                PricingRate(
                    provider="openrouter",
                    model_id="paid-model",
                    effective_from_utc="2026-01-01T00:00:00Z",
                    input_cost_per_1m=1.0,
                    output_cost_per_1m=10.0,
                ),
                PricingRate(
                    provider="openrouter",
                    model_id="free-model:free",
                    effective_from_utc="2026-01-01T00:00:00Z",
                    input_cost_per_1m=0.0,
                    output_cost_per_1m=0.0,
                    is_free_tier=True,
                ),
            ]
        )

        # Spend crossing 50% ($1.00) and 75% ($1.50) emits deduplicated alerts
        guard.record_spend("openrouter", 1.10)
        guard.record_spend("openrouter", 0.45)
        events = db.connect().execute(
            "SELECT message FROM system_events WHERE component = 'budget_guard';"
        ).fetchall()
        msgs = [r["message"] for r in events]
        assert any("[budget_50pct]" in m for m in msgs)
        assert any("[budget_75pct]" in m for m in msgs)
        assert not any("[budget_90pct]" in m for m in msgs)

        # Syncing from /auth/key >= $1.85 trips circuit breaker and blocks paid calls
        def or_auth_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/auth/key"):
                return httpx.Response(
                    200,
                    json={"data": {"limit": 2.0, "usage": 1.88, "limit_remaining": 0.12}},
                )
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

        or_prov = OpenRouterProvider(
            api_key="sk-or-fake",
            client=httpx.Client(transport=httpx.MockTransport(or_auth_handler)),
        )
        bal = guard.sync_from_openrouter(or_prov)
        assert bal["usage"] == pytest.approx(1.88)
        assert guard.is_circuit_open("openrouter") is True

        reg = ProviderRegistry()
        reg.register(or_prov)
        routing = RoutingConfig(
            routing_version="1.1.0",
            tasks={
                "job_matching": TaskRouteConfig(
                    preferred=ProviderModelTarget(provider="openrouter", model="paid-model"),
                    max_cost_usd=0.50,
                )
            },
        )
        router = TaskRouter(
            routing, reg, pricing_catalog=pricing, performance_tracker=PerformanceTracker(repo),
            budget_guard=guard,
        )
        with pytest.raises(AllProvidersFailedError):
            router.execute("job_matching", [{"role": "user", "content": "hi"}])
    finally:
        db.close()


def test_tr007_tr012_sqlite_idempotency_and_daily_quota_telemetry() -> None:
    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = AIRunRepository(db)
        tracker = PerformanceTracker(repo)
        calls = 0

        def gem_handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": '{"should_apply": true, "items": []}'}]}}
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 100,
                        "candidatesTokenCount": 25,
                        "totalTokenCount": 125,
                    },
                },
            )

        reg = ProviderRegistry()
        reg.register(
            GeminiProvider(
                api_key="AIza_fake",
                client=httpx.Client(transport=httpx.MockTransport(gem_handler)),
            )
        )
        routing = RoutingConfig(
            routing_version="1.1.0",
            tasks={
                "job_matching": TaskRouteConfig(
                    preferred=ProviderModelTarget(provider="gemini", model="gemini-4-hydrogen"),
                )
            },
        )
        router1 = TaskRouter(routing, reg, performance_tracker=tracker)
        r1 = router1.execute(
            "job_matching",
            [{"role": "user", "content": "match"}],
            response_schema=_SampleOutput,
            idempotency_key="persist-key-1",
        )
        # New TaskRouter instance simulating process restart must hit SQLite cache
        router2 = TaskRouter(routing, reg, performance_tracker=tracker)
        r2 = router2.execute(
            "job_matching",
            [{"role": "user", "content": "match"}],
            response_schema=_SampleOutput,
            idempotency_key="persist-key-1",
        )
        assert calls == 1
        assert r2.request_id == r1.request_id

        # TR-012 daily telemetry
        repo.record_run(
            ModelRunRecord(
                id="run_rl_1",
                task_name="job_matching",
                provider_id="gemini",
                model_id="gemini-4-hydrogen",
                started_at_utc="2026-12-16T05:00:00Z",
                status=ModelRunStatus.FAILURE,
                error_category=ErrorCategory.RATE_LIMIT,
                cost_type=CostType.UNAVAILABLE,
                request_correlation_id="corr_rl",
            )
        )
        daily = repo.get_daily_usage_by_provider_model(
            utc_date="2026-12-16", provider_id="gemini"
        )
        assert len(daily) == 1
        assert daily[0]["rate_limit_count"] == 1
        assert daily[0]["total_cost_usd"] is None
    finally:
        db.close()


def test_tr014_and_policy_b_configs_valid() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    gitattrs = (repo_root / ".gitattributes").read_text(encoding="utf-8")
    assert "* text=auto eol=lf" in gitattrs
    assert "*.ps1 text eol=crlf" in gitattrs

    env_stub = {
        "JOB_CLASSIFICATION_MODEL": "gemini-3.5-flash-lite",
        "JOB_CLASSIFICATION_FALLBACK_MODEL": "deepseek/deepseek-v4.1-flash-1214",
        "SKILL_EXTRACTION_MODEL": "gemini-3.5-flash-lite",
        "SKILL_EXTRACTION_FALLBACK_MODEL": "deepseek/deepseek-v4.1-flash-1214",
        "JOB_MATCHING_MODEL": "gemini-4-hydrogen",
        "JOB_MATCHING_FALLBACK_MODEL": "deepseek/deepseek-v4.1-flash-1214",
        "RESUME_WRITING_MODEL": "gemini-4-hydrogen",
        "RESUME_WRITING_FALLBACK_MODEL": "deepseek/deepseek-v4.1-flash-1214",
        "RESUME_REVIEW_MODEL": "gemini-4-hydrogen",
        "RESUME_REVIEW_FALLBACK_MODEL": "deepseek/deepseek-v4.1-flash-1214",
        "FEEDBACK_MODEL": "gemini-4-hydrogen",
        "FEEDBACK_FALLBACK_MODEL": "deepseek/deepseek-v4.1-flash-1214",
    }
    routing = RoutingConfig.from_yaml(repo_root / "config" / "model_routing.yaml", env=env_stub)
    assert routing.routing_version == "1.1.0"
    for task in routing.tasks.values():
        assert task.preferred.provider == "gemini"
        assert task.fallback is not None and task.fallback.provider == "openrouter"
    assert routing.tasks["job_classification"].priority_tier == "low"
    assert routing.tasks["resume_validation"].priority_tier == "critical"
    assert routing.tasks["resume_validation"].quality_escalation.enabled is True
    assert routing.tasks["job_classification"].quality_escalation.enabled is False

    pricing = PricingCatalog.from_yaml(repo_root / "config" / "pricing.yaml")
    assert pricing.find_rate("gemini", "gemini-4-hydrogen", as_of_utc="2026-12-16T12:00:00Z")
    assert pricing.find_rate(
        "openrouter", "deepseek/deepseek-v4.1-flash-1214", as_of_utc="2026-12-16T12:00:00Z"
    )
    ds = load_evaluation_dataset(repo_root / "config" / "evaluations" / "devops_india_v1.yaml")
    assert ds.dataset_version == "1.0.0"


def test_qa_regressions_budget_idempotency_403_and_cyclic_schemas() -> None:
    from ai import BudgetExceededError, InvalidRequestError, SchemaOutputError
    from ai.providers.schema_utils import extract_json_schema, inline_json_schema_refs

    # 1. HTTP 403 "API key spending limit exceeded" -> CreditDepletedError (recoverable failover)
    err = classify_http_error("openrouter", 403, "API key spending limit exceeded")
    assert isinstance(err, CreditDepletedError)
    assert err.recoverable is True
    assert err.failover_eligible is True

    # 2. Cyclic $ref and validator shorthand dict schemas transform without dangling refs
    class CyclicNode(BaseModel):
        val: int
        nxt: CyclicNode | None = None

    CyclicNode.model_rebuild()
    inlined = inline_json_schema_refs(CyclicNode.model_json_schema())
    assert "$defs" not in inlined
    assert "$ref" not in json.dumps(inlined)

    shorthand = extract_json_schema({"required_fields": ["should_apply", "summary"]})
    assert shorthand == {
        "type": "object",
        "properties": {"should_apply": {}, "summary": {}},
        "required": ["should_apply", "summary"],
    }

    # 3. BudgetConfig validates software_stop_usd <= hard_limit_usd
    with pytest.raises(ValueError, match="cannot exceed"):
        BudgetConfig(hard_limit_usd=2.0, software_stop_usd=2.5)

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = AIRunRepository(db)

        # 4. record_system_event defaults metadata=None to '{}' cleanly
        evt_id = repo.record_system_event("INFO", "qa_check", "ok")
        assert evt_id.startswith("sysevt_")

        # 5. Cross-restart BudgetGuard spend alerts + :free exemption while breaker open
        repo.record_run(
            ModelRunRecord(
                id="run_prior_spend",
                task_name="job_matching",
                provider_id="openrouter",
                model_id="paid-m",
                started_at_utc="2026-12-16T00:00:00Z",
                status=ModelRunStatus.SUCCESS,
                estimated_cost=1.50,
                actual_cost=1.50,
                cost_type=CostType.ACTUAL,
                request_correlation_id="corr_prior",
            )
        )
        pricing = PricingCatalog(
            rates=[
                PricingRate(
                    provider="openrouter",
                    model_id="paid-m",
                    effective_from_utc="2026-01-01T00:00:00Z",
                    input_cost_per_1m=1.0,
                    output_cost_per_1m=10.0,
                ),
                PricingRate(
                    provider="openrouter",
                    model_id="free-m:free",
                    effective_from_utc="2026-01-01T00:00:00Z",
                    input_cost_per_1m=0.0,
                    output_cost_per_1m=0.0,
                    is_free_tier=True,
                ),
            ]
        )
        guard = BudgetGuard(BudgetConfig(), ai_run_repo=repo)
        total = guard.record_spend("openrouter", 0.35)
        assert total == pytest.approx(1.85)
        assert repo.has_system_event_marker("budget_guard", "[budget_90pct]") is True

        guard.trip_circuit_breaker("openrouter", "limit reached")
        # :free model remains allowed even with open circuit breaker
        assert (
            guard.check_preflight(
                "openrouter",
                "free-m:free",
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=1024,
                task_max_cost_usd=0.01,
                pricing_catalog=pricing,
            )
            == 0.0
        )

        # Unpriced paid model uses conservative fallback rate and enforces task_max_cost_usd
        guard2 = BudgetGuard(BudgetConfig(), ai_run_repo=repo)
        with pytest.raises(BudgetExceededError):
            guard2.check_preflight(
                "openrouter",
                "unpriced/paid-model",
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=4096,
                task_max_cost_usd=0.005,
                pricing_catalog=pricing,
            )

        # 6. Task-scoped idempotency cache prevents cross-task collisions
        or_prov = OpenRouterProvider(
            api_key="sk-or-fake",
            client=httpx.Client(
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(
                        200,
                        json={
                            "choices": [
                                {"message": {"content": '{"should_apply": true, "items": []}'}}
                            ]
                        },
                    )
                )
            ),
        )
        reg = ProviderRegistry()
        reg.register(or_prov)
        routing = RoutingConfig(
            routing_version="1.1.0",
            tasks={
                "task_a": TaskRouteConfig(
                    preferred=ProviderModelTarget(provider="openrouter", model="free-m:free")
                ),
                "task_b": TaskRouteConfig(
                    preferred=ProviderModelTarget(provider="openrouter", model="free-m:free")
                ),
            },
        )
        router = TaskRouter(
            routing, reg, pricing_catalog=pricing, performance_tracker=PerformanceTracker(repo)
        )
        ra = router.execute("task_a", [{"role": "user", "content": "a"}], idempotency_key="k1")
        rb = router.execute("task_b", [{"role": "user", "content": "b"}], idempotency_key="k1")
        assert ra.task == "task_a"
        assert rb.task == "task_b"
        assert ra.request_id != rb.request_id

        # 7. Invalid reasoning_effort and non-JSON HTTP 200 payload raise typed errors
        with pytest.raises(InvalidRequestError):
            or_prov.generate(
                "t",
                [{"role": "user", "content": "hi"}],
                {"model": "free-m:free", "reasoning_effort": "bogus"},
            )
        bad_json_prov = OpenRouterProvider(
            api_key="sk-or-fake",
            client=httpx.Client(
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(200, text="<html>proxy error</html>")
                )
            ),
        )
        with pytest.raises(SchemaOutputError):
            bad_json_prov.generate("t", [{"role": "user", "content": "hi"}], {"model": "m"})
    finally:
        db.close()
