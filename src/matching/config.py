"""Configuration models and YAML loader for deterministic and AI-assisted job matching."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from core.config import load_yaml_config
from core.contracts import SkillProficiency


class ScoringWeights(BaseModel):
    """Configurable dimension weights (must sum to 1.0 within 1e-6)."""

    skill_alignment: float = Field(default=0.30, ge=0.0, le=1.0)
    experience_alignment: float = Field(default=0.20, ge=0.0, le=1.0)
    role_relevance: float = Field(default=0.15, ge=0.0, le=1.0)
    seniority_alignment: float = Field(default=0.10, ge=0.0, le=1.0)
    location_work_mode_fit: float = Field(default=0.10, ge=0.0, le=1.0)
    compensation_fit: float = Field(default=0.10, ge=0.0, le=1.0)
    freshness: float = Field(default=0.05, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_sum(self) -> ScoringWeights:
        total = (
            self.skill_alignment
            + self.experience_alignment
            + self.role_relevance
            + self.seniority_alignment
            + self.location_work_mode_fit
            + self.compensation_fit
            + self.freshness
        )
        if abs(total - 1.0) > 1e-6:
            raise ValueError(f"Scoring weights must sum to 1.0 within 1e-6 (got {total:.8f}).")
        return self


class ThresholdsConfig(BaseModel):
    """Apply and freshness thresholds used by deterministic scoring and filtering."""

    min_apply_score: float = Field(default=65.0, ge=0.0, le=100.0)
    strong_match_score: float = Field(default=80.0, ge=0.0, le=100.0)
    max_age_hours_fresh: float = Field(default=24.0, gt=0.0)
    max_age_hours_valid: float = Field(default=336.0, gt=0.0)

    @model_validator(mode="after")
    def _validate_order(self) -> ThresholdsConfig:
        if self.strong_match_score < self.min_apply_score:
            raise ValueError("strong_match_score must be >= min_apply_score.")
        if self.max_age_hours_valid < self.max_age_hours_fresh:
            raise ValueError("max_age_hours_valid must be >= max_age_hours_fresh.")
        return self


class ProficiencyWeights(BaseModel):
    """Per-skill credit multipliers by candidate proficiency level."""

    production: float = Field(default=1.0, ge=0.0, le=1.0)
    practical: float = Field(default=0.85, ge=0.0, le=1.0)
    limited_exposure: float = Field(default=0.45, ge=0.0, le=1.0)
    learning: float = Field(default=0.30, ge=0.0, le=1.0)

    def for_proficiency(self, proficiency: SkillProficiency) -> float:
        mapping = {
            SkillProficiency.PRODUCTION: self.production,
            SkillProficiency.PRACTICAL: self.practical,
            SkillProficiency.LIMITED_EXPOSURE: self.limited_exposure,
            SkillProficiency.LEARNING: self.learning,
        }
        return mapping[proficiency]


class HardFilterConfig(BaseModel):
    """Deterministic eligibility gates that prevent misleading high scores."""

    block_expired_status: bool = True
    max_experience_gap_years: float = Field(default=3.0, ge=0.0)
    block_seniority_mismatch: bool = True
    block_non_india_location_lock: bool = True
    block_unwilling_relocation: bool = True
    min_compensation_ratio: float = Field(default=0.85, gt=0.0, le=1.0)
    excluded_title_niches: list[str] = Field(
        default_factory=lambda: [
            "salesforce",
            "sap basis",
            "mainframe",
            "servicenow",
            "peoplesoft",
            "mulesoft",
            "intern",
            "internship",
            "fresher",
        ]
    )


class AIAnalysisConfig(BaseModel):
    """Controls optional AI qualitative match refinement."""

    enabled_by_default: bool = False
    max_ai_score_adjustment: float = Field(default=8.0, ge=0.0, le=25.0)


class SkillTaxonomyEntry(BaseModel):
    """Canonical skill entry with aliases, category, and optional case-sensitive aliases."""

    canonical: str = Field(min_length=1)
    category: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    case_sensitive_aliases: list[str] = Field(default_factory=list)
    core_weight: float = Field(default=1.0, gt=0.0)


class ScoringConfig(BaseModel):
    """Top-level configuration loaded from config/scoring.yaml."""

    scoring_version: str = "1.0.0"
    weights: ScoringWeights = Field(default_factory=ScoringWeights)
    thresholds: ThresholdsConfig = Field(default_factory=ThresholdsConfig)
    proficiency_weights: ProficiencyWeights = Field(default_factory=ProficiencyWeights)
    hard_filters: HardFilterConfig = Field(default_factory=HardFilterConfig)
    ai_analysis: AIAnalysisConfig = Field(default_factory=AIAnalysisConfig)
    skill_taxonomy: list[SkillTaxonomyEntry] = Field(default_factory=list)
    transferable_groups: dict[str, list[str]] = Field(default_factory=dict)


def load_scoring_config(path: str | Path = "config/scoring.yaml") -> ScoringConfig:
    """Load and validate scoring, hard-filter, and taxonomy configuration from YAML."""
    data = load_yaml_config(path)
    return ScoringConfig.model_validate(data)
