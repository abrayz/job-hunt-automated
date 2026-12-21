"""Shared domain contracts, enums, and DTOs owned by the Lead Architect."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class SkillProficiency(StrEnum):
    PRODUCTION = "production"
    PRACTICAL = "practical"
    LIMITED_EXPOSURE = "limited_exposure"
    LEARNING = "learning"


class WorkMode(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNSPECIFIED = "unspecified"


class ApplicationStatus(StrEnum):
    DRAFT = "draft"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    SUBMITTED = "submitted"
    INTERVIEW = "interview"
    OFFER = "offer"
    CLOSED = "closed"


class AIProviderName(StrEnum):
    GEMINI = "gemini"
    OPENROUTER = "openrouter"


class ModelRunStatus(StrEnum):
    SUCCESS = "success"
    FALLBACK_SUCCESS = "fallback_success"
    FAILURE = "failure"
    VALIDATION_FAILURE = "validation_failure"


class CostType(StrEnum):
    ACTUAL = "actual"
    ESTIMATED = "estimated"
    UNAVAILABLE = "unavailable"


class ErrorCategory(StrEnum):
    RATE_LIMIT = "rate_limit"
    QUOTA_EXHAUSTED = "quota_exhausted"
    TIMEOUT = "timeout"
    SERVER_ERROR = "server_error"
    CONNECTION_ERROR = "connection_error"
    INVALID_API_KEY = "invalid_api_key"
    AUTH_ERROR = "auth_error"
    INVALID_REQUEST = "invalid_request"
    SCHEMA_ERROR = "schema_error"
    UNSUPPORTED_MODEL = "unsupported_model"
    VALIDATION_ERROR = "validation_error"
    UNKNOWN = "unknown"


class TokenUsage(BaseModel):
    """Provider token usage; unavailable fields stay None."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


class NormalizedAIResponse(BaseModel):
    """Common internal response contract across all LLM providers."""

    task: str
    provider: AIProviderName
    model: str
    status: ModelRunStatus
    content: Any = None
    raw_text: str | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: int | None = None
    estimated_cost: float | None = None
    actual_cost: float | None = None
    currency: str = "USD"
    cost_type: CostType = CostType.UNAVAILABLE
    request_id: str
    correlation_id: str
    fallback_used: bool = False
    validation_score: float | None = None
    validation_status: str | None = None


class ModelRunRecord(BaseModel):
    """Canonical persistence model matching the ai_model_runs table."""

    id: str
    task_name: str
    provider_id: str
    model_id: str
    job_id: str | None = None
    candidate_id: str | None = None
    application_id: str | None = None
    application_package_id: str | None = None
    prompt_version: str | None = None
    routing_version: str | None = None
    started_at_utc: str
    completed_at_utc: str | None = None
    latency_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    estimated_cost: float | None = None
    actual_cost: float | None = None
    cost_currency: str = "USD"
    cost_type: CostType = CostType.UNAVAILABLE
    status: ModelRunStatus
    retry_count: int = 0
    fallback_used: bool = False
    fallback_reason: str | None = None
    validation_score: float | None = None
    validation_status: str | None = None
    error_category: ErrorCategory | None = None
    request_correlation_id: str
    created_at_utc: str = Field(default_factory=utc_now_iso)


class CandidateSkill(BaseModel):
    name: str
    proficiency: SkillProficiency
    years_used: float | None = None
    verified: bool = True
    notes: str | None = None


class CandidateExperience(BaseModel):
    employer: str
    title: str
    start_date: str
    end_date: str | None = None
    is_current: bool = False
    summary: str = ""
    verified_achievements: list[str] = Field(default_factory=list)


class CandidateProfile(BaseModel):
    id: str
    full_name: str | None = None
    current_designation: str | None = None
    total_experience_years: float | None = None
    notice_period_days: int | None = None
    target_roles: list[str] = Field(default_factory=list)
    preferred_locations: list[str] = Field(default_factory=list)
    work_mode_preferences: list[WorkMode] = Field(default_factory=list)
    relocation_willing: bool | None = None
    min_compensation_inr_lpa: float | None = None
    skills: list[CandidateSkill] = Field(default_factory=list)
    experiences: list[CandidateExperience] = Field(default_factory=list)


class NormalizedJob(BaseModel):
    id: str
    dedup_key: str
    title: str
    company_name: str
    location: str | None = None
    work_mode: WorkMode = WorkMode.UNSPECIFIED
    min_experience_years: float | None = None
    max_experience_years: float | None = None
    salary_min_inr_lpa: float | None = None
    salary_max_inr_lpa: float | None = None
    employment_type: str | None = None
    required_skills: list[str] = Field(default_factory=list)
    description: str
    source_name: str
    source_url: str
    published_at_utc: str | None = None
    discovered_at_utc: str = Field(default_factory=utc_now_iso)
    last_seen_at_utc: str = Field(default_factory=utc_now_iso)


class JobEvaluationResult(BaseModel):
    job_id: str
    candidate_id: str
    overall_score: float
    scoring_version: str
    should_apply: bool
    mismatch_flags: list[str] = Field(default_factory=list)
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    uncertain_items: list[str] = Field(default_factory=list)
    explanation: str
    model_run_id: str | None = None


class ResumePackage(BaseModel):
    id: str
    job_id: str
    candidate_id: str
    primary_resume_version_id: str
    alternative_resume_version_id: str | None = None
    cover_letter_text: str | None = None
    recommended_positioning: str
    factual_validation_passed: bool = False
    approval_status: ApplicationStatus = ApplicationStatus.PENDING_APPROVAL
    created_at_utc: str = Field(default_factory=utc_now_iso)
