"""Model-agnostic AI provider abstraction, task routing, pricing, and performance tracking."""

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
    "GeminiProvider",
    "InvalidAPIKeyError",
    "InvalidRequestError",
    "LLMProvider",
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
    "SchemaOutputError",
    "TaskRouteConfig",
    "TaskRouter",
    "UnsupportedModelError",
    "ValidationFailedError",
    "ValidationResult",
]
