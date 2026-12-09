"""Tests for Gemini and OpenRouter provider adapters with mocked HTTP transports."""

from __future__ import annotations

import httpx
import pytest

from ai.exceptions import (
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
)
from ai.providers.gemini import GeminiProvider
from ai.providers.openrouter import OpenRouterProvider


def test_gemini_provider_success_and_header_auth() -> None:
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": '{"role_relevant": true}'}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {
                    "promptTokenCount": 120,
                    "candidatesTokenCount": 30,
                    "totalTokenCount": 150,
                },
            },
            headers={"x-request-id": "req-gem-1"},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = GeminiProvider(api_key="AIza_fake_test_key", client=client)
    res = provider.generate(
        task="job_classification",
        messages=[
            {"role": "system", "content": "Classify JSON."},
            {"role": "user", "content": "DevOps Engineer"},
        ],
        model_config={"model": "gemini-test-model", "output_format": "json"},
    )

    assert res.content == {"role_relevant": True}
    assert res.usage.input_tokens == 120
    assert res.usage.output_tokens == 30
    assert res.usage.total_tokens == 150
    assert res.request_id == "req-gem-1"
    assert len(captured_requests) == 1
    assert captured_requests[0].headers["x-goog-api-key"] == "AIza_fake_test_key"
    assert "AIza_fake_test_key" not in str(captured_requests[0].url)


def test_openrouter_provider_success_and_missing_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sk-or-test-key"
        return httpx.Response(
            200,
            json={
                "id": "gen-or-1",
                "choices": [
                    {
                        "message": {"content": '{"skills": ["Kubernetes"]}'},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenRouterProvider(api_key="sk-or-test-key", client=client)
    res = provider.generate(
        task="skill_extraction",
        messages=[{"role": "user", "content": "Extract skills"}],
        model_config={"model": "openrouter/test-model", "output_format": "json"},
    )

    assert res.content == {"skills": ["Kubernetes"]}
    assert res.usage.input_tokens is None
    assert res.usage.output_tokens is None
    assert res.usage.total_tokens is None
    assert res.actual_cost is None


def test_malformed_json_raises_schema_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "not valid json {"}]}}]},
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = GeminiProvider(api_key="AIza_fake", client=client)
    with pytest.raises(SchemaOutputError) as exc:
        provider.generate(
            task="job_classification",
            messages=[{"role": "user", "content": "hi"}],
            model_config={"model": "gemini-test", "output_format": "json"},
        )
    assert exc.value.recoverable is False


@pytest.mark.parametrize(
    ("status_code", "body", "expected_exc", "recoverable"),
    [
        (429, "Too many requests", RateLimitError, True),
        (429, "Resource exhausted: quota exceeded", QuotaExhaustedError, True),
        (503, "Service unavailable", ProviderServerError, True),
        (401, "Invalid API key", InvalidAPIKeyError, False),
        (403, "Forbidden", AuthenticationError, False),
        (400, "Malformed payload", InvalidRequestError, False),
        (404, "Model not found", UnsupportedModelError, False),
    ],
)
def test_provider_http_error_classification(
    status_code: int,
    body: str,
    expected_exc: type[Exception],
    recoverable: bool,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text=body, headers={"retry-after": "1"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = GeminiProvider(api_key="AIza_fake", client=client)
    with pytest.raises(expected_exc) as exc:
        provider.generate(
            task="job_classification",
            messages=[{"role": "user", "content": "hi"}],
            model_config={"model": "gemini-test", "output_format": "json"},
        )
    assert exc.value.recoverable is recoverable


def test_provider_timeout_and_connection_classification() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    def conn_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    p_timeout = GeminiProvider(
        api_key="AIza_fake",
        client=httpx.Client(transport=httpx.MockTransport(timeout_handler)),
    )
    with pytest.raises(ProviderTimeoutError) as exc1:
        p_timeout.generate("t", [{"role": "user", "content": "x"}], {"model": "m"})
    assert exc1.value.recoverable is True

    p_conn = OpenRouterProvider(
        api_key="sk-or-fake",
        client=httpx.Client(transport=httpx.MockTransport(conn_handler)),
    )
    with pytest.raises(ProviderConnectionError) as exc2:
        p_conn.generate("t", [{"role": "user", "content": "x"}], {"model": "m"})
    assert exc2.value.recoverable is True
