"""Tests for dated pricing, performance summaries, and human-approved routing changes."""

from __future__ import annotations

import pytest

from ai.performance import PerformanceTracker
from ai.pricing import PricingCatalog, PricingRate
from core.contracts import CostType, ModelRunRecord, ModelRunStatus, TokenUsage
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.ai_runs import AIRunRepository


def test_dated_pricing_and_honest_missing_tokens() -> None:
    catalog = PricingCatalog(
        rates=[
            PricingRate(
                provider="gemini",
                model_id="m1",
                effective_from_utc="2026-01-01T00:00:00Z",
                effective_to_utc="2026-06-01T00:00:00Z",
                input_cost_per_1m=1.0,
                output_cost_per_1m=2.0,
            ),
            PricingRate(
                provider="gemini",
                model_id="m1",
                effective_from_utc="2026-06-01T00:00:00Z",
                input_cost_per_1m=0.5,
                output_cost_per_1m=1.5,
            ),
            PricingRate(
                provider="openrouter",
                model_id="free-model",
                effective_from_utc="2026-01-01T00:00:00Z",
                input_cost_per_1m=0.0,
                output_cost_per_1m=0.0,
                is_free_tier=True,
            ),
        ]
    )

    old_cost, _, old_type = catalog.estimate_cost(
        "gemini",
        "m1",
        TokenUsage(input_tokens=1_000_000, output_tokens=1_000_000),
        as_of_utc="2026-03-01T00:00:00Z",
    )
    new_cost, _, new_type = catalog.estimate_cost(
        "gemini",
        "m1",
        TokenUsage(input_tokens=1_000_000, output_tokens=1_000_000),
        as_of_utc="2026-12-01T00:00:00Z",
    )
    assert old_cost == pytest.approx(3.0)
    assert old_type == CostType.ESTIMATED
    assert new_cost == pytest.approx(2.0)
    assert new_type == CostType.ESTIMATED

    missing_cost, _, missing_type = catalog.estimate_cost(
        "gemini", "m1", TokenUsage(), as_of_utc="2026-12-01T00:00:00Z"
    )
    assert missing_cost is None
    assert missing_type == CostType.UNAVAILABLE

    free_cost, _, free_type = catalog.estimate_cost(
        "openrouter", "free-model", TokenUsage(input_tokens=500, output_tokens=100)
    )
    assert free_cost == 0.0
    assert free_type == CostType.ESTIMATED


def test_performance_summary_and_human_approved_routing_rollback() -> None:
    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = AIRunRepository(db)
        tracker = PerformanceTracker(repo)

        repo.record_run(
            ModelRunRecord(
                id="r1",
                task_name="skill_extraction",
                provider_id="gemini",
                model_id="m-a",
                started_at_utc="2026-12-09T00:00:00Z",
                latency_ms=100,
                status=ModelRunStatus.SUCCESS,
                request_correlation_id="c1",
            )
        )
        repo.record_run(
            ModelRunRecord(
                id="r2",
                task_name="skill_extraction",
                provider_id="gemini",
                model_id="m-a",
                started_at_utc="2026-12-09T00:01:00Z",
                latency_ms=300,
                status=ModelRunStatus.SUCCESS,
                request_correlation_id="c2",
            )
        )

        summary = tracker.summarize("skill_extraction")
        assert len(summary) == 1
        assert summary[0]["avg_latency_ms"] == 200.0
        assert summary[0]["median_latency_ms"] == 200.0
        assert summary[0]["total_input_tokens"] is None
        assert summary[0]["total_estimated_cost"] is None

        repo.save_routing_version("1.0.0", {"tasks": {}})
        proposal_id = tracker.propose_routing_change(
            task_name="skill_extraction",
            current_routing_version="1.0.0",
            proposed_provider="openrouter",
            proposed_model="m-b",
            rationale="Higher schema compliance in evaluation.",
        )

        with pytest.raises(ValueError):
            tracker.approve_routing_change(
                proposal_id=proposal_id,
                approved_by="   ",
                new_version="1.0.1",
                new_config_dict={"tasks": {"skill_extraction": {"model": "m-b"}}},
            )

        approved = tracker.approve_routing_change(
            proposal_id=proposal_id,
            approved_by="human_owner",
            new_version="1.0.1",
            new_config_dict={"tasks": {"skill_extraction": {"model": "m-b"}}},
        )
        assert approved["rollback_from_version"] == "1.0.0"
        version_row = repo.get_routing_version("1.0.1")
        assert version_row is not None
        assert version_row["rollback_from_version"] == "1.0.0"
    finally:
        db.close()
