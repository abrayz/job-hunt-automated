"""OpenRouter budget guardrails, circuit breaker, and threshold alerting (TR-006)."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field, model_validator

from ai.exceptions import BudgetExceededError
from ai.pricing import PricingCatalog
from ai.providers.openrouter import OpenRouterProvider
from core.contracts import TokenUsage
from database.repositories.ai_runs import AIRunRepository

logger = logging.getLogger("job_hunt.ai.budget")


class BudgetConfig(BaseModel):
    """Configuration for application-level OpenRouter spending guardrails."""

    provider_id: str = "openrouter"
    hard_limit_usd: float = Field(default=2.00, gt=0.0)
    software_stop_usd: float = Field(default=1.85, gt=0.0)
    alert_thresholds: tuple[float, ...] = (0.50, 0.75, 0.90)
    circuit_breaker_cooldown_seconds: float = Field(default=3600.0, ge=0.0)
    unpriced_fallback_input_per_1m: float = Field(default=1.00, ge=0.0)
    unpriced_fallback_output_per_1m: float = Field(default=3.00, ge=0.0)

    @model_validator(mode="after")
    def _validate_stop_within_hard_limit(self) -> BudgetConfig:
        if self.software_stop_usd > self.hard_limit_usd:
            raise ValueError(
                f"software_stop_usd ({self.software_stop_usd}) cannot exceed "
                f"hard_limit_usd ({self.hard_limit_usd})."
            )
        return self


class BudgetGuard:
    """Enforces pre-flight cost ceilings, circuit breaker, and 50/75/90% alerts."""

    def __init__(
        self,
        config: BudgetConfig | None = None,
        *,
        ai_run_repo: AIRunRepository | None = None,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config or BudgetConfig()
        self.ai_run_repo = ai_run_repo
        self.clock_fn = clock_fn
        self._memory_spend: dict[str, float] = {}
        self._circuit_open_until: dict[str, float] = {}
        self._emitted_thresholds: set[int] = set()

    def _is_guarded(self, provider_id: str) -> bool:
        return provider_id.strip().lower() == self.config.provider_id.strip().lower()

    @staticmethod
    def _is_free_model(model_id: str, rate: Any | None) -> bool:
        if rate is not None:
            return bool(rate.is_free_tier)
        return model_id.strip().lower().endswith(":free")

    def get_cumulative_spend(self, provider_id: str) -> float:
        key = provider_id.strip().lower()
        mem_val = self._memory_spend.get(key, 0.0)
        if self.ai_run_repo is not None:
            db_val = self.ai_run_repo.get_provider_cumulative_spend(key)
            return max(mem_val, db_val)
        return mem_val

    def is_circuit_open(self, provider_id: str) -> bool:
        key = provider_id.strip().lower()
        deadline = self._circuit_open_until.get(key)
        if deadline is None:
            return False
        if self.clock_fn() >= deadline:
            self._circuit_open_until.pop(key, None)
            return False
        return True

    def trip_circuit_breaker(self, provider_id: str, reason: str) -> None:
        key = provider_id.strip().lower()
        if not self._is_guarded(key):
            return
        self._circuit_open_until[key] = (
            self.clock_fn() + self.config.circuit_breaker_cooldown_seconds
        )
        logger.warning("Circuit breaker opened for %s: %s", key, reason)
        if self.ai_run_repo is not None:
            self.ai_run_repo.record_system_event(
                "WARNING",
                "budget_guard",
                f"Circuit breaker opened for {key}: {reason[:200]}",
                metadata={"provider_id": key, "reason": reason[:200]},
            )

    def estimate_worst_case_cost(
        self,
        provider_id: str,
        model_id: str,
        messages: list[dict[str, str]],
        max_tokens: int | None,
        pricing_catalog: PricingCatalog,
    ) -> float:
        """Compute conservative upper-bound cost from character count and max_tokens."""
        rate = pricing_catalog.find_rate(provider_id, model_id)
        if self._is_free_model(model_id, rate):
            return 0.0
        total_chars = sum(len(str(m.get("content", ""))) for m in messages)
        est_input_tokens = max(1, math.ceil(total_chars / 3.5))
        est_output_tokens = int(max_tokens) if max_tokens is not None else 1024
        if rate is None:
            est = (
                (est_input_tokens / 1_000_000.0) * self.config.unpriced_fallback_input_per_1m
                + (est_output_tokens / 1_000_000.0) * self.config.unpriced_fallback_output_per_1m
            )
            return round(est, 8)
        est_cost, _, _ = pricing_catalog.estimate_cost(
            provider_id,
            model_id,
            TokenUsage(
                input_tokens=est_input_tokens,
                output_tokens=est_output_tokens,
                total_tokens=est_input_tokens + est_output_tokens,
            ),
        )
        return float(est_cost or 0.0)

    def check_preflight(
        self,
        provider_id: str,
        model_id: str,
        *,
        messages: list[dict[str, str]],
        max_tokens: int | None,
        task_max_cost_usd: float | None,
        pricing_catalog: PricingCatalog,
    ) -> float | None:
        """Validate :free exemption, circuit breaker, per-task cap, and software stop."""
        if not self._is_guarded(provider_id):
            return None

        rate = pricing_catalog.find_rate(provider_id, model_id)
        if self._is_free_model(model_id, rate):
            return 0.0

        if self.is_circuit_open(provider_id):
            raise BudgetExceededError(
                f"Budget circuit breaker is open for {provider_id}; skipping {model_id}.",
                provider=provider_id,
            )

        est_worst = self.estimate_worst_case_cost(
            provider_id, model_id, messages, max_tokens, pricing_catalog
        )
        if task_max_cost_usd is not None and est_worst > task_max_cost_usd:
            raise BudgetExceededError(
                f"Estimated worst-case cost (${est_worst:.5f}) for {provider_id}/{model_id} "
                f"exceeds per-task limit (${task_max_cost_usd:.5f}).",
                provider=provider_id,
            )

        current_spend = self.get_cumulative_spend(provider_id)
        projected = current_spend + est_worst
        if current_spend >= self.config.software_stop_usd or (
            projected > self.config.software_stop_usd
        ):
            self.trip_circuit_breaker(
                provider_id,
                (
                    f"Projected spend ${projected:.4f} reaches software stop "
                    f"${self.config.software_stop_usd:.2f}"
                ),
            )
            raise BudgetExceededError(
                f"{provider_id} spend (${current_spend:.4f}, projected ${projected:.4f}) "
                f"reached software stop ${self.config.software_stop_usd:.2f} "
                f"(hard cap ${self.config.hard_limit_usd:.2f}).",
                provider=provider_id,
            )
        return est_worst

    def record_spend(self, provider_id: str, cost_usd: float | None) -> float:
        """Update cumulative spend monotonically and emit deduplicated 50/75/90% alerts."""
        key = provider_id.strip().lower()
        if not self._is_guarded(key):
            return 0.0
        prev = self.get_cumulative_spend(key)
        if cost_usd is not None and cost_usd > 0:
            self._memory_spend[key] = prev + float(cost_usd)
        total = self.get_cumulative_spend(key)
        self._check_threshold_alerts(key, total)
        return total

    def _check_threshold_alerts(self, provider_id: str, total_spend: float) -> None:
        ratio = total_spend / self.config.hard_limit_usd
        for frac in self.config.alert_thresholds:
            pct = int(round(frac * 100))
            if ratio < frac:
                continue
            marker = f"[budget_{pct}pct]"
            if pct in self._emitted_thresholds:
                continue
            if self.ai_run_repo is not None and self.ai_run_repo.has_system_event_marker(
                "budget_guard", marker
            ):
                self._emitted_thresholds.add(pct)
                continue
            self._emitted_thresholds.add(pct)
            msg = (
                f"{marker} {provider_id} cumulative spend ${total_spend:.4f} "
                f"reached {pct}% of ${self.config.hard_limit_usd:.2f} hard cap"
            )
            logger.warning(msg)
            if self.ai_run_repo is not None:
                self.ai_run_repo.record_system_event(
                    "WARNING",
                    "budget_guard",
                    msg,
                    metadata={
                        "provider_id": provider_id,
                        "spend_usd": round(total_spend, 6),
                        "hard_limit_usd": self.config.hard_limit_usd,
                        "threshold_pct": pct,
                    },
                )

    def sync_from_openrouter(self, provider: OpenRouterProvider) -> dict[str, Any]:
        """Reconcile live OpenRouter /auth/key usage with software budget tracking."""
        balance = provider.get_key_balance()
        usage_raw = balance.get("usage")
        if isinstance(usage_raw, (int, float)):
            key = self.config.provider_id.strip().lower()
            self._memory_spend[key] = max(self._memory_spend.get(key, 0.0), float(usage_raw))
            total = self.get_cumulative_spend(key)
            self._check_threshold_alerts(key, total)
            if total >= self.config.software_stop_usd:
                self.trip_circuit_breaker(
                    key, f"Live OpenRouter usage ${total:.4f} >= software stop"
                )
        return balance
