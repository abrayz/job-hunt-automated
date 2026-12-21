"""Model performance tracker and human-gated routing governance."""

from __future__ import annotations

import uuid
from typing import Any

from ai.providers.base import ProviderCallResult
from core.contracts import (
    CostType,
    ErrorCategory,
    ModelRunRecord,
    ModelRunStatus,
    utc_now_iso,
)
from database.repositories.ai_runs import AIRunRepository


class PerformanceTracker:
    """Records every AI model run and exposes comparison & routing approval helpers."""

    def __init__(self, repo: AIRunRepository) -> None:
        self.repo = repo

    def record_success(
        self,
        *,
        task_name: str,
        call_result: ProviderCallResult,
        correlation_id: str,
        routing_version: str | None,
        started_at_utc: str,
        retry_count: int,
        fallback_used: bool,
        fallback_reason: str | None,
        estimated_cost: float | None,
        cost_currency: str,
        cost_type: CostType,
        validation_score: float | None,
        validation_status: str | None,
        context: dict[str, str] | None = None,
    ) -> str:
        ctx = context or {}
        effective_cost_type = (
            CostType.ACTUAL if call_result.actual_cost is not None else cost_type
        )
        status = (
            ModelRunStatus.FALLBACK_SUCCESS if fallback_used else ModelRunStatus.SUCCESS
        )
        record = ModelRunRecord(
            id=f"run_{uuid.uuid4().hex[:14]}",
            task_name=task_name,
            provider_id=call_result.provider.value,
            model_id=call_result.model,
            job_id=ctx.get("job_id"),
            candidate_id=ctx.get("candidate_id"),
            application_id=ctx.get("application_id"),
            application_package_id=ctx.get("application_package_id"),
            prompt_version=ctx.get("prompt_version"),
            routing_version=routing_version,
            started_at_utc=started_at_utc,
            completed_at_utc=utc_now_iso(),
            latency_ms=call_result.latency_ms,
            input_tokens=call_result.usage.input_tokens,
            output_tokens=call_result.usage.output_tokens,
            total_tokens=call_result.usage.total_tokens,
            estimated_cost=estimated_cost,
            actual_cost=call_result.actual_cost,
            cost_currency=cost_currency,
            cost_type=effective_cost_type,
            status=status,
            retry_count=retry_count,
            fallback_used=fallback_used,
            fallback_reason=fallback_reason,
            validation_score=validation_score,
            validation_status=validation_status,
            error_category=None,
            request_correlation_id=correlation_id,
        )
        return self.repo.record_run(record)

    def record_failure(
        self,
        *,
        task_name: str,
        provider_id: str,
        model_id: str,
        correlation_id: str,
        routing_version: str | None,
        started_at_utc: str,
        retry_count: int,
        fallback_used: bool,
        fallback_reason: str | None,
        error_category: ErrorCategory,
        status: ModelRunStatus = ModelRunStatus.FAILURE,
        validation_score: float | None = None,
        validation_status: str | None = None,
        latency_ms: int | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        total_tokens: int | None = None,
        estimated_cost: float | None = None,
        actual_cost: float | None = None,
        cost_currency: str = "USD",
        cost_type: CostType = CostType.UNAVAILABLE,
        context: dict[str, str] | None = None,
    ) -> str:
        ctx = context or {}
        record = ModelRunRecord(
            id=f"run_{uuid.uuid4().hex[:14]}",
            task_name=task_name,
            provider_id=provider_id,
            model_id=model_id,
            job_id=ctx.get("job_id"),
            candidate_id=ctx.get("candidate_id"),
            application_id=ctx.get("application_id"),
            application_package_id=ctx.get("application_package_id"),
            prompt_version=ctx.get("prompt_version"),
            routing_version=routing_version,
            started_at_utc=started_at_utc,
            completed_at_utc=utc_now_iso(),
            latency_ms=latency_ms,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            estimated_cost=estimated_cost,
            actual_cost=actual_cost,
            cost_currency=cost_currency,
            cost_type=cost_type,
            status=status,
            retry_count=retry_count,
            fallback_used=fallback_used,
            fallback_reason=fallback_reason,
            validation_score=validation_score,
            validation_status=validation_status,
            error_category=error_category,
            request_correlation_id=correlation_id,
        )
        return self.repo.record_run(record)

    def summarize(self, task_name: str | None = None) -> list[dict[str, Any]]:
        return self.repo.summarize_performance(task_name=task_name)

    def propose_routing_change(
        self,
        *,
        task_name: str,
        current_routing_version: str,
        proposed_provider: str,
        proposed_model: str,
        rationale: str,
    ) -> str:
        return self.repo.create_routing_proposal(
            task_name=task_name,
            current_routing_version=current_routing_version,
            proposed_provider=proposed_provider,
            proposed_model=proposed_model,
            rationale=rationale,
        )

    def approve_routing_change(
        self,
        *,
        proposal_id: str,
        approved_by: str,
        new_version: str,
        new_config_dict: dict[str, Any],
    ) -> dict[str, Any]:
        return self.repo.approve_routing_proposal(
            proposal_id=proposal_id,
            approved_by=approved_by,
            new_version=new_version,
            new_config_dict=new_config_dict,
        )
