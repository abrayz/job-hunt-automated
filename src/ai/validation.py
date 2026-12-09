"""Schema and quality validation for AI task outputs."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ValidationError


class ValidationResult(BaseModel):
    passed: bool
    score: float
    errors: list[str] = []


class OutputValidator:
    """Validates AI outputs against expected schemas and quality thresholds."""

    def validate(
        self,
        content: Any,
        response_schema: Any = None,
        quality_threshold: float = 0.0,
    ) -> ValidationResult:
        errors: list[str] = []

        if content is None or (isinstance(content, str) and not content.strip()):
            return ValidationResult(passed=False, score=0.0, errors=["Empty AI output."])

        score = 1.0

        if isinstance(response_schema, type) and issubclass(response_schema, BaseModel):
            if not isinstance(content, dict):
                return ValidationResult(
                    passed=False,
                    score=0.0,
                    errors=[f"Expected JSON object for {response_schema.__name__}."],
                )
            try:
                response_schema.model_validate(content)
            except ValidationError as exc:
                for err in exc.errors():
                    loc = ".".join(str(p) for p in err.get("loc", []))
                    errors.append(f"{loc}: {err.get('msg')}")
                score = 0.0

        elif isinstance(response_schema, dict):
            if not isinstance(content, dict):
                return ValidationResult(
                    passed=False,
                    score=0.0,
                    errors=["Expected JSON object matching schema dictionary."],
                )
            required = response_schema.get("required_fields") or response_schema.get("required")
            if isinstance(required, list) and required:
                present = 0
                for field_name in required:
                    val = content.get(field_name)
                    if val is None or val == "":
                        errors.append(f"Missing required field '{field_name}'.")
                    else:
                        present += 1
                score = round(present / len(required), 4)

        passed = len(errors) == 0 and score >= quality_threshold
        if not errors and score < quality_threshold:
            errors.append(
                f"Validation score {score:.2f} below threshold {quality_threshold:.2f}."
            )
        return ValidationResult(passed=passed, score=score, errors=errors)
