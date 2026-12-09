"""Dated, versioned model pricing catalog for honest cost estimation."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel

from core.config import load_yaml_config
from core.contracts import CostType, TokenUsage, utc_now_iso


def _parse_utc(ts: str) -> datetime:
    normalized = ts.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class PricingRate(BaseModel):
    provider: str
    model_id: str
    effective_from_utc: str
    effective_to_utc: str | None = None
    input_cost_per_1m: float
    output_cost_per_1m: float
    currency: str = "USD"
    is_free_tier: bool = False
    notes: str | None = None


class PricingCatalog:
    """Selects dated model rates and estimates costs without inventing missing usage."""

    def __init__(
        self,
        rates: list[PricingRate] | None = None,
        default_currency: str = "USD",
        pricing_version: str = "1.0.0",
    ) -> None:
        self.rates = rates or []
        self.default_currency = default_currency
        self.pricing_version = pricing_version

    @classmethod
    def from_yaml(cls, path: str | Path) -> PricingCatalog:
        data = load_yaml_config(path)
        raw_rates = data.get("rates") or []
        rates = [PricingRate.model_validate(item) for item in raw_rates]
        return cls(
            rates=rates,
            default_currency=data.get("default_currency", "USD"),
            pricing_version=str(data.get("pricing_version", "1.0.0")),
        )

    def find_rate(
        self,
        provider: str,
        model_id: str,
        as_of_utc: str | None = None,
    ) -> PricingRate | None:
        target_dt = _parse_utc(as_of_utc or utc_now_iso())
        matching: list[PricingRate] = []
        for rate in self.rates:
            if rate.provider != provider or rate.model_id != model_id:
                continue
            start_dt = _parse_utc(rate.effective_from_utc)
            end_dt = _parse_utc(rate.effective_to_utc) if rate.effective_to_utc else None
            if start_dt <= target_dt and (end_dt is None or target_dt < end_dt):
                matching.append(rate)
        if not matching:
            return None
        matching.sort(key=lambda r: _parse_utc(r.effective_from_utc), reverse=True)
        return matching[0]

    def estimate_cost(
        self,
        provider: str,
        model_id: str,
        usage: TokenUsage,
        as_of_utc: str | None = None,
    ) -> tuple[float | None, str, CostType]:
        rate = self.find_rate(provider, model_id, as_of_utc=as_of_utc)
        if rate is None:
            return None, self.default_currency, CostType.UNAVAILABLE

        if rate.is_free_tier:
            return 0.0, rate.currency, CostType.ESTIMATED

        if usage.input_tokens is None or usage.output_tokens is None:
            return None, rate.currency, CostType.UNAVAILABLE

        cost = (
            (usage.input_tokens / 1_000_000.0) * rate.input_cost_per_1m
            + (usage.output_tokens / 1_000_000.0) * rate.output_cost_per_1m
        )
        return round(cost, 8), rate.currency, CostType.ESTIMATED
