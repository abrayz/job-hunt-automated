"""OpenRouter OpenAI-compatible REST provider adapter."""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any

import httpx

from ai.exceptions import (
    InvalidAPIKeyError,
    InvalidRequestError,
    ProviderConnectionError,
    ProviderTimeoutError,
    SchemaOutputError,
    classify_http_error,
)
from ai.providers.base import LLMProvider, ProviderCallResult
from ai.providers.schema_utils import (
    ensure_reasoning_max_tokens,
    extract_json_schema,
    normalize_reasoning_effort,
    prepare_openrouter_response_format,
)
from core.contracts import AIProviderName, TokenUsage


def _strip_markdown_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


class OpenRouterProvider(LLMProvider):
    """Adapter for OpenRouter chat completions HTTP API."""

    name = AIProviderName.OPENROUTER

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = "https://openrouter.ai/api/v1",
        client: httpx.Client | None = None,
    ) -> None:
        self.api_key = (
            api_key if api_key is not None else os.environ.get("OPENROUTER_API_KEY", "")
        )
        self.base_url = base_url.rstrip("/")
        self._client = client

    def _get_client(self, timeout_seconds: float) -> tuple[httpx.Client, bool]:
        if self._client is not None:
            return self._client, False
        return httpx.Client(timeout=timeout_seconds), True

    def get_usage(self, response: dict[str, Any]) -> TokenUsage:
        usage = response.get("usage")
        if not isinstance(usage, dict):
            return TokenUsage()
        return TokenUsage(
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            total_tokens=usage.get("total_tokens"),
        )

    def health_check(self) -> dict[str, Any]:
        if not self.api_key.strip():
            return {"provider": self.name.value, "ok": False, "reason": "missing_api_key"}
        client, owns_client = self._get_client(10.0)
        try:
            resp = client.get(
                f"{self.base_url}/models",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=10.0,
            )
            if resp.status_code == 200:
                return {"provider": self.name.value, "ok": True}
            return {
                "provider": self.name.value,
                "ok": False,
                "status_code": resp.status_code,
            }
        except httpx.HTTPError as exc:
            return {"provider": self.name.value, "ok": False, "reason": type(exc).__name__}
        finally:
            if owns_client:
                client.close()

    def get_key_balance(self, timeout_seconds: float = 10.0) -> dict[str, Any]:
        """Query OpenRouter /api/v1/auth/key for live credit/limit usage (TR-006)."""
        if not self.api_key.strip():
            raise InvalidAPIKeyError(
                "OPENROUTER_API_KEY is missing or empty.",
                provider=self.name.value,
            )
        client, owns_client = self._get_client(timeout_seconds)
        try:
            resp = client.get(
                f"{self.base_url}/auth/key",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                f"OpenRouter /auth/key timed out after {timeout_seconds}s: {exc}",
                provider=self.name.value,
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError(
                f"OpenRouter /auth/key connection error: {exc}",
                provider=self.name.value,
            ) from exc
        finally:
            if owns_client:
                client.close()

        if resp.status_code >= 400:
            raise classify_http_error(
                self.name.value,
                resp.status_code,
                resp.text,
                resp.headers.get("retry-after"),
            )
        try:
            raw = resp.json()
        except ValueError as exc:
            raise SchemaOutputError(
                f"OpenRouter /auth/key returned non-JSON payload: {exc}",
                provider=self.name.value,
            ) from exc
        if not isinstance(raw, dict):
            raise SchemaOutputError(
                "OpenRouter /auth/key returned non-object JSON payload.",
                provider=self.name.value,
            )
        data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
        return {
            "limit": data.get("limit"),
            "usage": data.get("usage"),
            "limit_remaining": data.get("limit_remaining"),
            "is_free_tier": data.get("is_free_tier"),
        }

    def generate(
        self,
        task: str,
        messages: list[dict[str, str]],
        model_config: dict[str, Any],
        response_schema: Any = None,
        parameters: dict[str, Any] | None = None,
    ) -> ProviderCallResult:
        if not self.api_key.strip():
            raise InvalidAPIKeyError(
                "OPENROUTER_API_KEY is missing or empty.",
                provider=self.name.value,
            )

        model = str(model_config.get("model", "")).strip()
        if not model:
            raise InvalidRequestError(
                f"No model configured for OpenRouter task '{task}'.",
                provider=self.name.value,
            )

        timeout_seconds = float(model_config.get("timeout_seconds", 60.0))
        params = parameters or {}
        expects_json = response_schema is not None or model_config.get("output_format") == "json"

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
        }
        if "temperature" in params:
            payload["temperature"] = params["temperature"]
        reasoning_effort = params.get("reasoning_effort", model_config.get("reasoning_effort"))
        thinking_budget = params.get("thinking_budget", model_config.get("thinking_budget"))
        raw_max_tokens = params.get("max_tokens", model_config.get("max_tokens"))
        max_tokens = ensure_reasoning_max_tokens(
            raw_max_tokens,
            reasoning_effort=reasoning_effort,
            thinking_budget=thinking_budget,
        )
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if thinking_budget is not None:
            budget_val = max(0, int(thinking_budget))
            if budget_val == 0:
                payload["reasoning"] = {"effort": "none"}
            else:
                payload["reasoning"] = {"max_tokens": budget_val}
        elif reasoning_effort:
            try:
                effort_val = normalize_reasoning_effort(str(reasoning_effort))
            except ValueError as exc:
                raise InvalidRequestError(str(exc), provider=self.name.value) from exc
            if effort_val is not None:
                payload["reasoning"] = {"effort": effort_val}
        if expects_json:
            raw_schema = extract_json_schema(response_schema)
            if (
                raw_schema is not None
                and model_config.get("strict_schema", True)
                and model_config.get("supports_structured_output", True)
            ):
                payload["response_format"] = prepare_openrouter_response_format(task, raw_schema)
            else:
                payload["response_format"] = {"type": "json_object"}

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "X-Title": "job-hunt-automated",
        }

        client, owns_client = self._get_client(timeout_seconds)
        start = time.perf_counter()
        try:
            resp = client.post(
                f"{self.base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                f"OpenRouter request timed out after {timeout_seconds}s: {exc}",
                provider=self.name.value,
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError(
                f"OpenRouter connection error: {exc}",
                provider=self.name.value,
            ) from exc
        finally:
            if owns_client:
                client.close()

        latency_ms = int((time.perf_counter() - start) * 1000)

        if resp.status_code >= 400:
            raise classify_http_error(
                self.name.value,
                resp.status_code,
                resp.text,
                resp.headers.get("retry-after"),
            )

        try:
            data = resp.json()
        except ValueError as exc:
            raise SchemaOutputError(
                f"OpenRouter returned non-JSON HTTP 200 payload: {exc}",
                provider=self.name.value,
            ) from exc
        if not isinstance(data, dict):
            raise SchemaOutputError(
                "OpenRouter returned non-object JSON payload.",
                provider=self.name.value,
            )
        choices = data.get("choices") or []
        if not choices:
            raise SchemaOutputError(
                "OpenRouter response contained no choices.",
                provider=self.name.value,
            )

        raw_text = choices[0].get("message", {}).get("content", "") or ""
        parsed_content: Any = raw_text
        if expects_json:
            cleaned = _strip_markdown_fences(raw_text)
            try:
                parsed_content = json.loads(cleaned)
            except json.JSONDecodeError as exc:
                raise SchemaOutputError(
                    f"OpenRouter returned malformed JSON: {exc}",
                    provider=self.name.value,
                ) from exc

        usage = self.get_usage(data)
        usage_dict = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        actual_cost_raw = usage_dict.get("cost")
        actual_cost = float(actual_cost_raw) if isinstance(actual_cost_raw, (int, float)) else None
        request_id = data.get("id") or f"or_{uuid.uuid4().hex[:12]}"

        return ProviderCallResult(
            provider=self.name,
            model=model,
            content=parsed_content,
            raw_text=raw_text,
            usage=usage,
            latency_ms=latency_ms,
            actual_cost=actual_cost,
            currency="USD",
            request_id=request_id,
            raw_metadata={"finish_reason": choices[0].get("finish_reason")},
        )
