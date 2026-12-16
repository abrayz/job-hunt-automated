"""Shared JSON Schema normalization and reasoning/thinking budget helpers (TR-004, TR-005)."""

from __future__ import annotations

import copy
import re
from typing import Any

from pydantic import BaseModel

VALID_REASONING_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high"})

_EFFORT_TO_THINKING_BUDGET: dict[str, int] = {
    "none": 0,
    "minimal": 128,
    "low": 512,
    "medium": 2048,
    "high": 4096,
}

_GEMINI_STRIP_KEYS = frozenset(
    {"$defs", "definitions", "$schema", "title", "default", "additionalProperties"}
)
_OPENROUTER_STRIP_KEYS = frozenset({"$defs", "definitions", "$schema"})


def extract_json_schema(response_schema: Any) -> dict[str, Any] | None:
    """Extract a JSON Schema dict from a Pydantic model, dict, or validator shorthand."""
    if response_schema is None:
        return None
    if isinstance(response_schema, type) and issubclass(response_schema, BaseModel):
        return response_schema.model_json_schema()
    if hasattr(response_schema, "model_json_schema"):
        schema = response_schema.model_json_schema()
        if isinstance(schema, dict):
            return schema
    if isinstance(response_schema, dict):
        if (
            "required_fields" in response_schema
            and "properties" not in response_schema
            and "type" not in response_schema
        ):
            fields = [str(f) for f in response_schema.get("required_fields") or []]
            return {
                "type": "object",
                "properties": {f: {} for f in fields},
                "required": fields,
            }
        return copy.deepcopy(response_schema)
    return None


def inline_json_schema_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Resolve local $defs / definitions $ref pointers recursively without dangling refs."""
    defs: dict[str, Any] = {}
    for key in ("$defs", "definitions"):
        raw_defs = schema.get(key)
        if isinstance(raw_defs, dict):
            defs.update(raw_defs)

    def _resolve(node: Any, seen: frozenset[str]) -> Any:
        if isinstance(node, list):
            return [_resolve(item, seen) for item in node]
        if not isinstance(node, dict):
            return node

        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/"):
            target_name = ref.rsplit("/", 1)[-1]
            if target_name in seen:
                return {"type": "object", "description": f"Recursive reference to {target_name}"}
            if target_name in defs:
                merged = copy.deepcopy(defs[target_name])
                if isinstance(merged, dict):
                    for extra_k, extra_v in node.items():
                        if extra_k != "$ref":
                            merged[extra_k] = extra_v
                    return _resolve(merged, seen | {target_name})

        out: dict[str, Any] = {}
        for k, v in node.items():
            if k in ("$defs", "definitions"):
                continue
            out[k] = _resolve(v, seen)
        return out

    resolved = _resolve(schema, frozenset())
    return resolved if isinstance(resolved, dict) else copy.deepcopy(schema)


def prepare_gemini_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Sanitize a JSON Schema for Gemini generationConfig.responseJsonSchema."""
    inlined = inline_json_schema_refs(schema)

    def _transform(node: Any) -> Any:
        if isinstance(node, list):
            return [_transform(item) for item in node]
        if not isinstance(node, dict):
            return node

        working = copy.deepcopy(node)
        any_of = working.get("anyOf")
        if isinstance(any_of, list):
            non_null = [
                opt
                for opt in any_of
                if not (isinstance(opt, dict) and opt.get("type") == "null")
            ]
            has_null = len(non_null) < len(any_of)
            if len(non_null) == 1:
                chosen = _transform(non_null[0])
                if isinstance(chosen, dict):
                    working.pop("anyOf", None)
                    for k, v in chosen.items():
                        working.setdefault(k, v)
                    if has_null:
                        working["nullable"] = True
            elif len(non_null) > 1:
                working["anyOf"] = [_transform(opt) for opt in non_null]
                if has_null:
                    working["nullable"] = True

        out: dict[str, Any] = {}
        for k, v in working.items():
            if k in _GEMINI_STRIP_KEYS:
                continue
            out[k] = _transform(v)
        return out

    transformed = _transform(inlined)
    return transformed if isinstance(transformed, dict) else inlined


def prepare_openrouter_response_format(name: str, schema: dict[str, Any]) -> dict[str, Any]:
    """Build OpenRouter-compatible response_format={'type': 'json_schema', ...} payload."""
    inlined = inline_json_schema_refs(schema)

    def _transform(node: Any) -> Any:
        if isinstance(node, list):
            return [_transform(item) for item in node]
        if not isinstance(node, dict):
            return node
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k in _OPENROUTER_STRIP_KEYS:
                continue
            out[k] = _transform(v)
        if out.get("type") == "object" or "properties" in out:
            out.setdefault("additionalProperties", False)
        return out

    prepared = _transform(inlined)
    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", name).strip("_")[:64] or "response_schema"
    return {
        "type": "json_schema",
        "json_schema": {
            "name": safe_name,
            "strict": False,
            "schema": prepared,
        },
    }


def normalize_reasoning_effort(reasoning_effort: str | None) -> str | None:
    """Validate and normalize reasoning_effort when provided."""
    if reasoning_effort is None:
        return None
    key = reasoning_effort.strip().lower()
    if not key:
        return None
    if key not in VALID_REASONING_EFFORTS:
        valid = sorted(VALID_REASONING_EFFORTS)
        raise ValueError(f"Unsupported reasoning_effort {reasoning_effort!r}; expected {valid}.")
    return key


def resolve_thinking_budget(
    reasoning_effort: str | None = None,
    thinking_budget: int | None = None,
) -> int | None:
    """Resolve an explicit thinking/reasoning token budget from effort or integer budget."""
    if thinking_budget is not None:
        return max(0, int(thinking_budget))
    effort = normalize_reasoning_effort(reasoning_effort)
    if effort is not None:
        return _EFFORT_TO_THINKING_BUDGET[effort]
    return None


def ensure_reasoning_max_tokens(
    max_tokens: int | None,
    reasoning_effort: str | None = None,
    thinking_budget: int | None = None,
) -> int | None:
    """Ensure max_tokens leaves output headroom when thinking/reasoning is enabled."""
    if max_tokens is None:
        return None
    requested = int(max_tokens)
    budget = resolve_thinking_budget(reasoning_effort, thinking_budget)
    if budget is None or budget <= 0:
        return requested
    return max(requested, 512, budget + 256)
