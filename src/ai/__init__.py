"""Model-agnostic AI provider abstraction, task routing, pricing, and performance tracking."""

from ai.evaluation import (
    CandidateModelSpec,
    EvaluationDataset,
    EvaluationHarness,
    EvaluationReport,
    EvaluationSample,
    ModelComparisonRow,
    SampleEvalOutcome,
    evaluate_sample_output,
    format_evaluation_report,
    load_evaluation_dataset,
    parse_candidate_spec,
)
from ai.exceptions import (
    AIProviderError,
    AllProvidersFailedError,
    AuthenticationError,
    InvalidAPIKeyError,
    InvalidRequestError,
    ProviderConnectionError,
    ProviderServerError,
    ProviderTimeoutError,
    QuotaExhaustedError,
    RateLimitError,
    SchemaOutputError,
    UnsupportedModelError,
    ValidationFailedError,
)
from ai.governance import RoutingGovernanceService
from ai.performance import PerformanceTracker
from ai.pricing import PricingCatalog, PricingRate
from ai.providers import (
    GeminiProvider,
    LLMProvider,
    OpenRouterProvider,
    ProviderCallResult,
    ProviderRegistry,
)
from ai.registry import ModelEntry, ModelRegistry
from ai.router import ProviderModelTarget, RoutingConfig, TaskRouteConfig, TaskRouter
from ai.validation import OutputValidator, ValidationResult

__all__ = [
    "AIProviderError",
    "AllProvidersFailedError",
    "AuthenticationError",
    "CandidateModelSpec",
    "EvaluationDataset",
    "EvaluationHarness",
    "EvaluationReport",
    "EvaluationSample",
    "GeminiProvider",
    "InvalidAPIKeyError",
    "InvalidRequestError",
    "LLMProvider",
    "ModelComparisonRow",
    "ModelEntry",
    "ModelRegistry",
    "OpenRouterProvider",
    "OutputValidator",
    "PerformanceTracker",
    "PricingCatalog",
    "PricingRate",
    "ProviderCallResult",
    "ProviderConnectionError",
    "ProviderModelTarget",
    "ProviderRegistry",
    "ProviderServerError",
    "ProviderTimeoutError",
    "QuotaExhaustedError",
    "RateLimitError",
    "RoutingConfig",
    "RoutingGovernanceService",
    "SampleEvalOutcome",
    "SchemaOutputError",
    "TaskRouteConfig",
    "TaskRouter",
    "UnsupportedModelError",
    "ValidationFailedError",
    "ValidationResult",
    "evaluate_sample_output",
    "format_evaluation_report",
    "load_evaluation_dataset",
    "parse_candidate_spec",
]
