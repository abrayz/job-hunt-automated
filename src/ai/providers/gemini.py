"""Google Gemini REST provider adapter."""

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
    prepare_gemini_json_schema,
    resolve_thinking_budget,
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


class GeminiProvider(LLMProvider):
    """Adapter for the Gemini generateContent HTTP API."""

    name = AIProviderName.GEMINI

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        client: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
        self.base_url = base_url.rstrip("/")
        self._client = client

    def _get_client(self, timeout_seconds: float) -> tuple[httpx.Client, bool]:
        if self._client is not None:
            return self._client, False
        return httpx.Client(timeout=timeout_seconds), True

    def get_usage(self, response: dict[str, Any]) -> TokenUsage:
        meta = response.get("usageMetadata")
        if not isinstance(meta, dict):
            return TokenUsage()
        return TokenUsage(
            input_tokens=meta.get("promptTokenCount"),
            output_tokens=meta.get("candidatesTokenCount"),
            total_tokens=meta.get("totalTokenCount"),
        )

    def health_check(self) -> dict[str, Any]:
        if not self.api_key.strip():
            return {"provider": self.name.value, "ok": False, "reason": "missing_api_key"}
        client, owns_client = self._get_client(10.0)
        try:
            resp = client.get(
                f"{self.base_url}/models",
                headers={"x-goog-api-key": self.api_key},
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
                "GEMINI_API_KEY is missing or empty.",
                provider=self.name.value,
            )

        model = str(model_config.get("model", "")).strip()
        if not model:
            raise InvalidRequestError(
                f"No model configured for Gemini task '{task}'.",
                provider=self.name.value,
            )

        timeout_seconds = float(model_config.get("timeout_seconds", 60.0))
        params = parameters or {}

        system_parts: list[dict[str, str]] = []
        contents: list[dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role", "user")
            text = msg.get("content", "")
            if role == "system":
                system_parts.append({"text": text})
            else:
                mapped_role = "model" if role == "assistant" else "user"
                contents.append({"role": mapped_role, "parts": [{"text": text}]})

        generation_config: dict[str, Any] = {}
        if "temperature" in params:
            generation_config["temperature"] = params["temperature"]
        reasoning_effort = params.get("reasoning_effort", model_config.get("reasoning_effort"))
        thinking_budget = params.get("thinking_budget", model_config.get("thinking_budget"))
        raw_max_tokens = params.get("max_tokens", model_config.get("max_tokens"))
        max_tokens = ensure_reasoning_max_tokens(
            raw_max_tokens,
            reasoning_effort=reasoning_effort,
            thinking_budget=thinking_budget,
        )
        if max_tokens is not None:
            generation_config["maxOutputTokens"] = int(max_tokens)
        resolved_budget = resolve_thinking_budget(reasoning_effort, thinking_budget)
        if resolved_budget is not None:
            generation_config["thinkingConfig"] = {"thinkingBudget": resolved_budget}
        if response_schema is not None or model_config.get("output_format") == "json":
            generation_config["responseMimeType"] = "application/json"
            if model_config.get("strict_schema", True):
                raw_schema = extract_json_schema(response_schema)
                if raw_schema is not None:
                    generation_config["responseJsonSchema"] = prepare_gemini_json_schema(
                        raw_schema
                    )

        payload: dict[str, Any] = {"contents": contents}
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}
        if generation_config:
            payload["generationConfig"] = generation_config

        url = f"{self.base_url}/models/{model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key,
        }

        client, owns_client = self._get_client(timeout_seconds)
        start = time.perf_counter()
        try:
            resp = client.post(url, headers=headers, json=payload, timeout=timeout_seconds)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                f"Gemini request timed out after {timeout_seconds}s: {exc}",
                provider=self.name.value,
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError(
                f"Gemini connection error: {exc}",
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
                f"Gemini returned non-JSON HTTP 200 payload: {exc}",
                provider=self.name.value,
            ) from exc
        if not isinstance(data, dict):
            raise SchemaOutputError(
                "Gemini returned non-object JSON payload.",
                provider=self.name.value,
            )
        candidates = data.get("candidates") or []
        if not candidates:
            raise SchemaOutputError(
                "Gemini response contained no candidates.",
                provider=self.name.value,
            )

        parts = candidates[0].get("content", {}).get("parts", [])
        raw_text = "".join(part.get("text", "") for part in parts if isinstance(part, dict))
        expects_json = response_schema is not None or model_config.get("output_format") == "json"

        parsed_content: Any = raw_text
        if expects_json:
            cleaned = _strip_markdown_fences(raw_text)
            try:
                parsed_content = json.loads(cleaned)
            except json.JSONDecodeError as exc:
                raise SchemaOutputError(
                    f"Gemini returned malformed JSON: {exc}",
                    provider=self.name.value,
                ) from exc

        usage = self.get_usage(data)
        request_id = resp.headers.get("x-request-id") or f"gem_{uuid.uuid4().hex[:12]}"
        return ProviderCallResult(
            provider=self.name,
            model=model,
            content=parsed_content,
            raw_text=raw_text,
            usage=usage,
            latency_ms=latency_ms,
            actual_cost=None,
            currency="USD",
            request_id=request_id,
            raw_metadata={"finishReason": candidates[0].get("finishReason")},
        )
