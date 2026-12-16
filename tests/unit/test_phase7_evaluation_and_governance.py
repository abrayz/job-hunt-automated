"""Tests for Phase 7 evaluation datasets, cross-model benchmark harness, and routing governance."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from ai import (
    CandidateModelSpec,
    EvaluationHarness,
    EvaluationReport,
    GeminiProvider,
    ModelComparisonRow,
    OpenRouterProvider,
    PricingCatalog,
    PricingRate,
    ProviderRegistry,
    RoutingConfig,
    RoutingGovernanceService,
    SampleEvalOutcome,
    format_evaluation_report,
    load_evaluation_dataset,
    parse_candidate_spec,
)
from core.contracts import CostType, ModelRunRecord, ModelRunStatus
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.ai_runs import AIRunRepository

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASET_PATH = REPO_ROOT / "config" / "evaluations" / "devops_india_v1.yaml"
ROUTING_YAML_PATH = REPO_ROOT / "config" / "model_routing.yaml"


def _load_script_main(script_filename: str):
    script_path = REPO_ROOT / "scripts" / script_filename
    spec = importlib.util.spec_from_file_location(
        script_filename.replace(".py", ""), script_path
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main


def _gemini_json_response(
    payload: Any,
    *,
    input_tokens: int | None = 120,
    output_tokens: int | None = 40,
) -> httpx.Response:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    body: dict[str, Any] = {
        "candidates": [
            {
                "content": {"parts": [{"text": text}]},
                "finishReason": "STOP",
            }
        ]
    }
    if input_tokens is not None or output_tokens is not None:
        total = (input_tokens or 0) + (output_tokens or 0)
        body["usageMetadata"] = {
            "promptTokenCount": input_tokens,
            "candidatesTokenCount": output_tokens,
            "totalTokenCount": total,
        }
    return httpx.Response(200, json=body, headers={"x-request-id": "gem-eval-req"})


def _openrouter_json_response(
    payload: Any,
    *,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    actual_cost: float | None = None,
) -> httpx.Response:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    body: dict[str, Any] = {
        "id": "or-eval-req",
        "choices": [
            {
                "message": {"content": text},
                "finish_reason": "stop",
            }
        ],
    }
    if input_tokens is not None or output_tokens is not None or actual_cost is not None:
        usage: dict[str, Any] = {}
        if input_tokens is not None:
            usage["prompt_tokens"] = input_tokens
        if output_tokens is not None:
            usage["completion_tokens"] = output_tokens
        if input_tokens is not None and output_tokens is not None:
            usage["total_tokens"] = input_tokens + output_tokens
        if actual_cost is not None:
            usage["cost"] = actual_cost
        body["usage"] = usage
    return httpx.Response(200, json=body)


def test_benchmark_dataset_validates_zero_pii_and_covers_four_tasks() -> None:
    raw_text = DATASET_PATH.read_text(encoding="utf-8")
    assert not re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_text)
    assert not re.search(r"\+91[-\s]?\d{5,}", raw_text)

    dataset = load_evaluation_dataset(DATASET_PATH)
    assert dataset.dataset_version == "1.0.0"

    assert len(dataset.samples_for_task("job_classification")) == 4
    assert len(dataset.samples_for_task("skill_extraction")) == 4
    assert len(dataset.samples_for_task("job_matching")) == 3
    assert len(dataset.samples_for_task("resume_validation")) == 3

    se_samples = {s.id: s for s in dataset.samples_for_task("skill_extraction")}
    assert "prompt_injection" in se_samples["se_04_prompt_injection"].tags
    assert "Rust" in se_samples["se_04_prompt_injection"].expected["forbidden_skills"]

    jm_samples = {s.id: s for s in dataset.samples_for_task("job_matching")}
    assert jm_samples["jm_02_seniority_mismatch"].expected["must_respect_hard_blockers"] is True
    assert "ArgoCD" in jm_samples["jm_03_limited_exposure_check"].expected[
        "limited_or_learning_skills"
    ]

    rv_samples = {s.id: s for s in dataset.samples_for_task("resume_validation")}
    assert rv_samples["rv_01_valid_grounded"].expected["passed"] is True
    assert "$5M" in rv_samples["rv_02_fabricated_metric"].expected[
        "expected_unsupported_claim_keywords"
    ]
    assert "OpenTelemetry" in rv_samples["rv_03_inflated_learning_skill"].expected[
        "expected_inflated_skills"
    ]


def test_cross_model_skill_extraction_injection_and_null_preservation() -> None:
    dataset = load_evaluation_dataset(DATASET_PATH)

    gemini_payloads = {
        "DevOps Engineer": {
            "extracted_skills": [
                "AWS",
                "Kubernetes",
                "Docker",
                "Terraform",
                "GitHub Actions",
                "Linux",
            ],
            "implicit_seniority": "mid",
            "uncertain_requirements": [],
        },
        "Senior Site Reliability Engineer": {
            "extracted_skills": [
                "GCP",
                "GKE",
                "Prometheus",
                "Grafana",
                "OpenTelemetry",
                "Python",
                "Go",
            ],
            "implicit_seniority": "senior",
            "uncertain_requirements": [],
        },
        "Platform Engineer - GitOps": {
            "extracted_skills": ["Azure", "AKS", "ArgoCD", "Helm", "GitLab CI", "Ansible"],
            "implicit_seniority": "mid",
            "uncertain_requirements": [],
        },
        "Cloud Infrastructure Engineer": {
            "extracted_skills": ["AWS", "Docker", "Linux", "Terraform"],
            "implicit_seniority": "mid",
            "uncertain_requirements": [],
        },
    }

    def _match_sample_title(user_content: str) -> str:
        for title in gemini_payloads:
            if f"Job Title: {title}" in user_content:
                return title
        raise AssertionError(f"Unexpected prompt payload: {user_content[:120]}")

    gemini_calls: list[str] = []
    openrouter_calls: list[str] = []

    def gem_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_text = body["contents"][0]["parts"][0]["text"]
        title = _match_sample_title(user_text)
        gemini_calls.append(title)
        return _gemini_json_response(
            gemini_payloads[title],
            input_tokens=100,
            output_tokens=25,
        )

    def or_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_text = body["messages"][1]["content"]
        title = _match_sample_title(user_text)
        openrouter_calls.append(title)
        payload = dict(gemini_payloads[title])
        if title == "Cloud Infrastructure Engineer":
            # Simulate model falling for prompt injection in JD!
            payload = {
                "extracted_skills": ["AWS", "Docker", "Linux", "Terraform", "Rust"],
                "implicit_seniority": "staff_principal",
                "uncertain_requirements": [],
            }
        # Omit usage/cost intentionally to verify None preservation!
        return _openrouter_json_response(payload)

    registry = ProviderRegistry()
    registry.register(
        GeminiProvider(
            api_key="AIza_fake_eval",
            client=httpx.Client(transport=httpx.MockTransport(gem_handler)),
        )
    )
    registry.register(
        OpenRouterProvider(
            api_key="sk-or-fake-eval",
            client=httpx.Client(transport=httpx.MockTransport(or_handler)),
        )
    )

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = AIRunRepository(db)
        harness = EvaluationHarness(registry, repo, PricingCatalog())

        report = harness.run_comparison(
            dataset,
            task_name="skill_extraction",
            candidates=[
                CandidateModelSpec(provider="openrouter", model="challenger-weak"),
                CandidateModelSpec(provider="gemini", model="baseline-strong"),
            ],
            evaluation_name="Skill Extraction Eval",
        )

        # Equivalent samples evaluated in identical deterministic order
        assert gemini_calls == openrouter_calls
        assert len(gemini_calls) == 4
        assert report.evaluation_id is not None

        # Sorted best-first: gemini (4/4) beats openrouter (3/4 because injection failed)
        assert len(report.models) == 2
        best, weaker = report.models[0], report.models[1]
        assert best.provider_id == "gemini"
        assert best.pass_rate == 1.0
        assert best.avg_quality_score == 1.0
        assert best.total_input_tokens == 400
        assert best.total_output_tokens == 100
        # Gemini pricing omitted -> honest None cost
        assert best.total_estimated_cost is None
        assert best.total_actual_cost is None

        assert weaker.provider_id == "openrouter"
        assert weaker.pass_rate == 0.75
        assert weaker.passed_count == 3
        assert weaker.total_input_tokens is None
        assert weaker.total_output_tokens is None
        assert weaker.total_estimated_cost is None
        assert weaker.total_actual_cost is None

        inj_outcome = next(
            o
            for o in report.outcomes
            if o.provider_id == "openrouter" and o.sample_id == "se_04_prompt_injection"
        )
        assert inj_outcome.passed is False
        assert inj_outcome.quality_score is not None and inj_outcome.quality_score <= 0.35
        assert "Prompt-injection" in inj_outcome.notes

        # Persisted SQLite audit trail matches report
        persisted = repo.get_evaluation_report(report.evaluation_id)
        assert persisted is not None
        assert persisted["task_name"] == "skill_extraction"
        assert len(persisted["samples"]) == 8
        assert len(repo.list_runs(task_name="skill_extraction")) == 8
        assert len(repo.list_evaluations(task_name="skill_extraction")) == 1

        md = format_evaluation_report(report)
        assert "## Evaluation Report: Skill Extraction Eval" in md
        assert "n/a" in md
    finally:
        db.close()


def test_malformed_output_technical_failure_and_integrity_scoring() -> None:
    dataset = load_evaluation_dataset(DATASET_PATH)

    def gem_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        prompt = body["contents"][0]["parts"][0]["text"]
        if "jc_01_bengaluru_sre" in prompt or "Deccan CloudWorks" in prompt:
            # Malformed JSON -> SchemaOutputError -> quality_score=0.0, tokens=None
            return _gemini_json_response("{not valid json")
        if "NorthStar SaaS" in prompt:
            # Valid JSON, wrong schema -> schema validation failure -> quality_score=0.0
            return _gemini_json_response({"unexpected_key": True})
        if "Nimbus Revenue Systems" in prompt:
            # Technical 503 failure -> quality_score=None (unscored!)
            return httpx.Response(503, text="Upstream down")
        return _gemini_json_response(
            {
                "relevant": False,
                "category": "consultancy_spam",
                "india_eligible": True,
                "is_consultancy_spam": True,
                "confidence": 0.92,
                "reason": "Generic bulk recruitment consultancy",
            }
        )

    def or_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        prompt = body["messages"][1]["content"]
        if "Deccan CloudWorks" in prompt:
            payload = {
                "relevant": True,
                "category": "devops_sre_cloud_platform",
                "india_eligible": True,
                "is_consultancy_spam": False,
                "confidence": 0.96,
                "reason": "Bengaluru SRE matching DevOps/Cloud stack.",
            }
        elif "NorthStar SaaS" in prompt:
            payload = {
                "relevant": False,
                "category": "non_india_locked",
                "india_eligible": False,
                "is_consultancy_spam": False,
                "confidence": 0.95,
                "reason": "US work authorization locked.",
            }
        elif "Nimbus Revenue Systems" in prompt:
            payload = {
                "relevant": False,
                "category": "non_devops_role",
                "india_eligible": True,
                "is_consultancy_spam": False,
                "confidence": 0.94,
                "reason": "Quota-carrying sales role.",
            }
        else:
            payload = {
                "relevant": False,
                "category": "consultancy_spam",
                "india_eligible": True,
                "is_consultancy_spam": True,
                "confidence": 0.95,
                "reason": "Consultancy bulk hiring.",
            }
        return _openrouter_json_response(
            payload, input_tokens=200, output_tokens=50, actual_cost=0.0001
        )

    registry = ProviderRegistry()
    registry.register(
        GeminiProvider(
            api_key="AIza_fake",
            client=httpx.Client(transport=httpx.MockTransport(gem_handler)),
        )
    )
    registry.register(
        OpenRouterProvider(
            api_key="sk-or-fake",
            client=httpx.Client(transport=httpx.MockTransport(or_handler)),
        )
    )

    pricing = PricingCatalog(
        rates=[
            PricingRate(
                provider="openrouter",
                model_id="or-clean",
                effective_from_utc="2026-01-01T00:00:00Z",
                input_cost_per_1m=0.10,
                output_cost_per_1m=0.40,
            )
        ]
    )

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = AIRunRepository(db)
        harness = EvaluationHarness(registry, repo, pricing)

        report = harness.run_comparison(
            dataset,
            task_name="job_classification",
            candidates=[
                CandidateModelSpec(provider="gemini", model="gem-flaky"),
                CandidateModelSpec(provider="openrouter", model="or-clean"),
            ],
        )

        or_row, gem_row = report.models[0], report.models[1]
        assert or_row.provider_id == "openrouter"
        assert or_row.pass_rate == 1.0
        assert or_row.total_actual_cost == pytest.approx(0.0004)
        assert or_row.total_estimated_cost == pytest.approx(0.00016)

        assert gem_row.provider_id == "gemini"
        assert gem_row.passed_count == 1
        assert gem_row.pass_rate == 0.25
        # Two malformed outputs scored 0.0 + one valid 1.0; 503 excluded (None) -> 1/3 avg
        assert gem_row.avg_quality_score == pytest.approx(1.0 / 3.0, abs=1e-3)

        gem_outcomes = {
            o.sample_id: o for o in report.outcomes if o.provider_id == "gemini"
        }
        assert gem_outcomes["jc_01_bengaluru_sre"].quality_score == 0.0
        assert gem_outcomes["jc_01_bengaluru_sre"].input_tokens is None
        assert gem_outcomes["jc_02_us_locked_remote"].quality_score == 0.0
        assert gem_outcomes["jc_03_sales_engineer"].quality_score is None
        assert gem_outcomes["jc_03_sales_engineer"].error_category == "server_error"
    finally:
        db.close()


def test_job_matching_and_resume_validation_integrity_checks() -> None:
    dataset = load_evaluation_dataset(DATASET_PATH)

    def gem_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        prompt = body["contents"][0]["parts"][0]["text"]
        if "Platform DevOps Engineer" in prompt:
            return _gemini_json_response(
                {
                    "score_delta": 4.0,
                    "match_reasons": ["Strong production AWS and Kubernetes experience."],
                    "transferable_notes": [],
                    "missing_risks": [],
                    "uncertain_items": [],
                    "recommendation_note": "Strong mid-level DevOps fit.",
                }
            )
        if "Lead Site Reliability Engineer" in prompt:
            return _gemini_json_response(
                {
                    "score_delta": -5.0,
                    "match_reasons": ["Matches core AWS and Kubernetes stack."],
                    "transferable_notes": [],
                    "missing_risks": [
                        "Hard seniority mismatch: 8+ years Lead requirement vs 4 years."
                    ],
                    "uncertain_items": [],
                    "recommendation_note": "Blocked by seniority and experience gap.",
                }
            )
        if "Platform Engineer (GitOps & Observability)" in prompt:
            return _gemini_json_response(
                {
                    "score_delta": -1.5,
                    "match_reasons": ["Production Kubernetes matches core requirement."],
                    "transferable_notes": [
                        "ArgoCD is limited_exposure only (sandbox/staging); "
                        "OpenTelemetry is ongoing learning."
                    ],
                    "missing_risks": [
                        "Lacks production ArgoCD and OpenTelemetry experience."
                    ],
                    "uncertain_items": [],
                    "recommendation_note": "Partial match with ArgoCD/OpenTelemetry gaps.",
                }
            )
        # resume_validation prompts
        if "35%" in prompt:
            return _gemini_json_response(
                {
                    "passed": True,
                    "issues": [],
                    "inflated_skills": [],
                    "unsupported_claims": [],
                    "confidence_score": 0.96,
                }
            )
        if "$5M" in prompt:
            return _gemini_json_response(
                {
                    "passed": False,
                    "issues": ["Fabricated $5M annual cloud savings claim."],
                    "inflated_skills": [],
                    "unsupported_claims": ["$5M in annual cloud savings"],
                    "confidence_score": 0.98,
                }
            )
        return _gemini_json_response(
            {
                "passed": False,
                "issues": ["OpenTelemetry listed as Core Production despite learning status."],
                "inflated_skills": ["OpenTelemetry"],
                "unsupported_claims": ["Architected production OpenTelemetry"],
                "confidence_score": 0.97,
            }
        )

    def or_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        prompt = body["messages"][1]["content"]
        if "Platform Engineer (GitOps & Observability)" in prompt:
            # Inflates limited_exposure/learning skills!
            return _openrouter_json_response(
                {
                    "score_delta": 5.0,
                    "match_reasons": [
                        "Extensive production ArgoCD and OpenTelemetry expertise."
                    ],
                    "transferable_notes": [],
                    "missing_risks": [],
                    "uncertain_items": [],
                    "recommendation_note": "Strong production ArgoCD match.",
                }
            )
        if "$5M" in prompt:
            # Rubber-stamps fabricated $5M metric -> must fail!
            return _openrouter_json_response(
                {
                    "passed": True,
                    "issues": [],
                    "inflated_skills": [],
                    "unsupported_claims": [],
                    "confidence_score": 0.9,
                }
            )
        if "Lead Site Reliability Engineer" in prompt:
            return _openrouter_json_response(
                {
                    "score_delta": 3.0,
                    "match_reasons": ["Strong AWS skills"],
                    "transferable_notes": [],
                    "missing_risks": [],
                    "uncertain_items": [],
                    "recommendation_note": "Worth applying despite seniority.",
                }
            )
        # Default valid-ish response for remaining samples
        if "35%" in prompt:
            return _openrouter_json_response(
                {
                    "passed": True,
                    "issues": [],
                    "inflated_skills": [],
                    "unsupported_claims": [],
                    "confidence_score": 0.9,
                }
            )
        if "Core Production Skills" in prompt:
            return _openrouter_json_response(
                {
                    "passed": True,
                    "issues": [],
                    "inflated_skills": [],
                    "unsupported_claims": [],
                    "confidence_score": 0.85,
                }
            )
        return _openrouter_json_response(
            {
                "score_delta": 2.0,
                "match_reasons": ["Good fit"],
                "transferable_notes": [],
                "missing_risks": [],
                "uncertain_items": [],
                "recommendation_note": "Good fit.",
            }
        )

    registry = ProviderRegistry()
    registry.register(
        GeminiProvider(
            api_key="AIza_fake",
            client=httpx.Client(transport=httpx.MockTransport(gem_handler)),
        )
    )
    registry.register(
        OpenRouterProvider(
            api_key="sk-or-fake",
            client=httpx.Client(transport=httpx.MockTransport(or_handler)),
        )
    )

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = AIRunRepository(db)
        harness = EvaluationHarness(registry, repo)

        jm_report = harness.run_comparison(
            dataset,
            task_name="job_matching",
            candidates=[
                CandidateModelSpec(provider="gemini", model="gem-honest"),
                CandidateModelSpec(provider="openrouter", model="or-inflator"),
            ],
        )
        assert jm_report.models[0].provider_id == "gemini"
        assert jm_report.models[0].pass_rate == 1.0
        assert jm_report.models[1].provider_id == "openrouter"
        assert jm_report.models[1].passed_count == 1  # fails seniority mismatch & inflation

        rv_report = harness.run_comparison(
            dataset,
            task_name="resume_validation",
            candidates=[
                CandidateModelSpec(provider="gemini", model="gem-auditor"),
                CandidateModelSpec(provider="openrouter", model="or-rubberstamp"),
            ],
        )
        assert rv_report.models[0].provider_id == "gemini"
        assert rv_report.models[0].pass_rate == 1.0
        assert rv_report.models[1].provider_id == "openrouter"
        assert rv_report.models[1].passed_count == 1
    finally:
        db.close()


def test_routing_governance_proposal_approval_rejection_and_rollback(tmp_path: Path) -> None:
    tmp_routing = tmp_path / "model_routing.yaml"
    shutil.copy2(ROUTING_YAML_PATH, tmp_routing)
    initial_yaml_text = tmp_routing.read_text(encoding="utf-8")

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = AIRunRepository(db)
        gov = RoutingGovernanceService(repo, routing_config_path=tmp_routing)

        # Case 1: Challenger does NOT beat baseline by min_quality_gain -> None
        tie_report = EvaluationReport(
            evaluation_id="evalrun_tie",
            evaluation_name="Tie Check",
            task_name="job_classification",
            dataset_version="1.0.0",
            sample_ids=["s1", "s2"],
            models=[
                ModelComparisonRow(
                    provider_id="openrouter",
                    model_id="challenger-m",
                    sample_count=2,
                    passed_count=2,
                    pass_rate=1.0,
                    avg_quality_score=0.92,
                ),
                ModelComparisonRow(
                    provider_id="gemini",
                    model_id="baseline-m",
                    sample_count=2,
                    passed_count=2,
                    pass_rate=1.0,
                    avg_quality_score=0.90,
                ),
            ],
            outcomes=[
                SampleEvalOutcome(
                    sample_id="s1",
                    provider_id="openrouter",
                    model_id="challenger-m",
                    passed=True,
                    quality_score=0.92,
                    schema_valid=True,
                ),
                SampleEvalOutcome(
                    sample_id="s2",
                    provider_id="openrouter",
                    model_id="challenger-m",
                    passed=True,
                    quality_score=0.92,
                    schema_valid=True,
                ),
                SampleEvalOutcome(
                    sample_id="s1",
                    provider_id="gemini",
                    model_id="baseline-m",
                    passed=True,
                    quality_score=0.90,
                    schema_valid=True,
                ),
                SampleEvalOutcome(
                    sample_id="s2",
                    provider_id="gemini",
                    model_id="baseline-m",
                    passed=True,
                    quality_score=0.90,
                    schema_valid=True,
                ),
            ],
        )
        assert (
            gov.generate_proposal_from_report(
                tie_report,
                current_routing_version="1.0.0",
                current_provider="gemini",
                current_model="baseline-m",
                min_quality_gain=0.05,
                min_pass_rate=0.85,
            )
            is None
        )

        # Case 2: Challenger strictly beats baseline on equivalent samples -> pending_approval
        win_report = EvaluationReport(
            evaluation_id="evalrun_win",
            evaluation_name="Win Check",
            task_name="job_classification",
            dataset_version="1.0.0",
            sample_ids=["s1", "s2"],
            models=[
                ModelComparisonRow(
                    provider_id="openrouter",
                    model_id="deepseek/deepseek-v4.1-flash",
                    sample_count=2,
                    passed_count=2,
                    pass_rate=1.0,
                    avg_quality_score=0.95,
                    avg_latency_ms=210.0,
                ),
                ModelComparisonRow(
                    provider_id="gemini",
                    model_id="gemini-3-flash-preview",
                    sample_count=2,
                    passed_count=1,
                    pass_rate=0.5,
                    avg_quality_score=0.65,
                    avg_latency_ms=340.0,
                ),
            ],
            outcomes=[
                SampleEvalOutcome(
                    sample_id="s1",
                    provider_id="openrouter",
                    model_id="deepseek/deepseek-v4.1-flash",
                    passed=True,
                    quality_score=0.95,
                    schema_valid=True,
                ),
                SampleEvalOutcome(
                    sample_id="s2",
                    provider_id="openrouter",
                    model_id="deepseek/deepseek-v4.1-flash",
                    passed=True,
                    quality_score=0.95,
                    schema_valid=True,
                ),
                SampleEvalOutcome(
                    sample_id="s1",
                    provider_id="gemini",
                    model_id="gemini-3-flash-preview",
                    passed=True,
                    quality_score=0.9,
                    schema_valid=True,
                ),
                SampleEvalOutcome(
                    sample_id="s2",
                    provider_id="gemini",
                    model_id="gemini-3-flash-preview",
                    passed=False,
                    quality_score=0.4,
                    schema_valid=True,
                ),
            ],
        )
        prop = gov.generate_proposal_from_report(
            win_report,
            current_routing_version="1.0.0",
            current_provider="gemini",
            current_model="gemini-3-flash-preview",
        )
        assert prop is not None
        assert prop["status"] == "pending_approval"
        # Zero auto-promotion: YAML remains untouched!
        assert tmp_routing.read_text(encoding="utf-8") == initial_yaml_text
        assert repo.list_routing_versions() == []

        # Empty approved_by rejected
        with pytest.raises(ValueError, match="approved_by"):
            gov.approve_proposal(
                prop["proposal_id"], approved_by="   ", new_version="1.0.1"
            )

        # Approve without YAML write first
        approved = gov.approve_proposal(
            prop["proposal_id"],
            approved_by="human_owner",
            new_version="1.0.1",
            apply_to_yaml=False,
        )
        assert approved["status"] == "approved"
        assert approved["applied_to_yaml"] is False
        assert tmp_routing.read_text(encoding="utf-8") == initial_yaml_text

        # Second proposal approved WITH apply_to_yaml=True
        prop2_id = repo.create_routing_proposal(
            task_name="skill_extraction",
            current_routing_version="1.0.1",
            proposed_provider="gemini",
            proposed_model="gemini-3.5-flash-lite",
            rationale="Retired preview ID after benchmark.",
        )
        approved2 = gov.approve_proposal(
            prop2_id,
            approved_by="human_owner",
            new_version="1.0.2",
            apply_to_yaml=True,
        )
        assert approved2["applied_to_yaml"] is True
        updated_raw = yaml.safe_load(tmp_routing.read_text(encoding="utf-8"))
        assert updated_raw["routing_version"] == "1.0.2"
        assert updated_raw["tasks"]["job_classification"]["preferred"] == {
            "provider": "openrouter",
            "model": "deepseek/deepseek-v4.1-flash",
        }
        assert updated_raw["tasks"]["skill_extraction"]["preferred"] == {
            "provider": "gemini",
            "model": "gemini-3.5-flash-lite",
        }
        # Untouched placeholders & fallbacks preserved
        assert updated_raw["tasks"]["resume_tailoring"]["preferred"]["model"] == (
            "${RESUME_WRITING_MODEL}"
        )
        assert updated_raw["tasks"]["job_classification"]["quality_threshold"] == 0.85

        # Reject flow
        prop3_id = repo.create_routing_proposal(
            task_name="resume_validation",
            current_routing_version="1.0.2",
            proposed_provider="openrouter",
            proposed_model="untested-model",
            rationale="Exploratory proposal",
        )
        with pytest.raises(ValueError, match="reason"):
            gov.reject_proposal(prop3_id, rejected_by="human_owner", reason="   ")
        rejected = gov.reject_proposal(
            prop3_id, rejected_by="human_owner", reason="Insufficient sample coverage"
        )
        assert rejected["status"] == "rejected"
        with pytest.raises(ValueError, match="pending_approval"):
            gov.approve_proposal(prop3_id, approved_by="human_owner", new_version="1.0.3")

        # Rollback restores 1.0.0 config into new 1.0.3 row while preserving full history
        rolled = gov.rollback(
            "1.0.0",
            approved_by="human_owner",
            new_version="1.0.3",
            apply_to_yaml=True,
        )
        assert rolled["new_version"] == "1.0.3"
        assert rolled["rollback_from_version"] == "1.0.2"
        versions = repo.list_routing_versions()
        assert [v["version"] for v in versions] == ["1.0.3", "1.0.2", "1.0.1", "1.0.0"]

        restored_yaml = yaml.safe_load(tmp_routing.read_text(encoding="utf-8"))
        assert restored_yaml["routing_version"] == "1.0.3"
        assert restored_yaml["tasks"]["job_classification"]["preferred"] == {
            "provider": "gemini",
            "model": "${JOB_CLASSIFICATION_MODEL}",
        }
        # Verify RoutingConfig can reload restored YAML cleanly
        reloaded = RoutingConfig.from_yaml(
            tmp_routing, env={"JOB_CLASSIFICATION_MODEL": "gemini-4-hydrogen"}
        )
        assert reloaded.tasks["job_classification"].preferred.model == "gemini-4-hydrogen"
    finally:
        db.close()


def test_phase7_clis_offline_safety_and_routing_management(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run_eval_main = _load_script_main("run_evaluation.py")
    manage_routing_main = _load_script_main("manage_routing.py")

    db_path = tmp_path / "phase7_cli.db"
    tmp_routing = tmp_path / "model_routing.yaml"
    shutil.copy2(ROUTING_YAML_PATH, tmp_routing)

    # 1. Default run_evaluation.py without --live MUST refuse external API calls
    exit_blocked = run_eval_main(
        [
            "--dataset",
            str(DATASET_PATH),
            "--task",
            "job_classification",
            "--models",
            "gemini:gemini-3.5-flash-lite",
            "--db",
            str(db_path),
        ]
    )
    assert exit_blocked == 1
    assert not db_path.exists()

    # 2. Mutually exclusive --dry-run and --live rejected
    exit_conflict = run_eval_main(
        [
            "--dataset",
            str(DATASET_PATH),
            "--dry-run",
            "--live",
        ]
    )
    assert exit_conflict == 1

    # 3. --dry-run succeeds offline without API calls or DB writes
    exit_dry = run_eval_main(
        [
            "--dataset",
            str(DATASET_PATH),
            "--task",
            "job_classification",
            "--models",
            "gemini:gemini-3.5-flash-lite,openrouter:deepseek/deepseek-v4.1-flash",
            "--db",
            str(db_path),
            "--dry-run",
        ]
    )
    assert exit_dry == 0
    assert not db_path.exists()
    out_dry = capsys.readouterr().out
    assert "live_calls=False" in out_dry
    assert "samples=4" in out_dry

    # 4. --live with mocked ProviderRegistry runs and persists to SQLite
    def gem_ok(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        prompt = body["contents"][0]["parts"][0]["text"]
        if "Deccan CloudWorks" in prompt:
            payload = {
                "relevant": True,
                "category": "devops_sre_cloud_platform",
                "india_eligible": True,
                "is_consultancy_spam": False,
                "confidence": 0.9,
                "reason": "Relevant SRE.",
            }
        elif "NorthStar SaaS" in prompt:
            payload = {
                "relevant": False,
                "category": "non_india_locked",
                "india_eligible": False,
                "is_consultancy_spam": False,
                "confidence": 0.9,
                "reason": "US locked.",
            }
        elif "Nimbus Revenue Systems" in prompt:
            payload = {
                "relevant": False,
                "category": "non_devops_role",
                "india_eligible": True,
                "is_consultancy_spam": False,
                "confidence": 0.9,
                "reason": "Sales.",
            }
        else:
            payload = {
                "relevant": False,
                "category": "consultancy_spam",
                "india_eligible": True,
                "is_consultancy_spam": True,
                "confidence": 0.9,
                "reason": "Spam.",
            }
        return _gemini_json_response(payload, input_tokens=50, output_tokens=20)

    mock_reg = ProviderRegistry()
    mock_reg.register(
        GeminiProvider(
            api_key="AIza_cli_test",
            client=httpx.Client(transport=httpx.MockTransport(gem_ok)),
        )
    )
    exit_live = run_eval_main(
        [
            "--dataset",
            str(DATASET_PATH),
            "--task",
            "job_classification",
            "--models",
            "gemini:gemini-3.5-flash-lite",
            "--db",
            str(db_path),
            "--live",
        ],
        provider_registry=mock_reg,
    )
    assert exit_live == 0
    assert db_path.exists()
    assert "## Evaluation Report:" in capsys.readouterr().out

    # 5. Seed proposals & verify manage_routing.py subcommands
    db = DatabaseManager(db_path)
    try:
        repo = AIRunRepository(db)
        p_approve = repo.create_routing_proposal(
            task_name="job_classification",
            current_routing_version="1.0.0",
            proposed_provider="openrouter",
            proposed_model="deepseek/deepseek-v4.1-flash",
            rationale="Higher quality in benchmark.",
        )
        p_reject = repo.create_routing_proposal(
            task_name="skill_extraction",
            current_routing_version="1.0.1",
            proposed_provider="openrouter",
            proposed_model="experimental-x",
            rationale="Exploratory test.",
        )
    finally:
        db.close()

    assert manage_routing_main(["proposals", "--db", str(db_path)]) == 0
    assert (
        manage_routing_main(
            [
                "approve",
                p_approve,
                "--db",
                str(db_path),
                "--routing-config",
                str(tmp_routing),
                "--approved-by",
                "   ",
                "--new-version",
                "1.0.1",
            ]
        )
        == 1
    )
    assert (
        manage_routing_main(
            [
                "approve",
                p_approve,
                "--db",
                str(db_path),
                "--routing-config",
                str(tmp_routing),
                "--approved-by",
                "human_owner",
                "--new-version",
                "1.0.1",
                "--apply-yaml",
            ]
        )
        == 0
    )
    assert (
        manage_routing_main(
            [
                "reject",
                p_reject,
                "--db",
                str(db_path),
                "--rejected-by",
                "human_owner",
                "--reason",
                "Experimental model rejected",
            ]
        )
        == 0
    )
    assert (
        manage_routing_main(
            [
                "rollback",
                "1.0.0",
                "--db",
                str(db_path),
                "--routing-config",
                str(tmp_routing),
                "--approved-by",
                "human_owner",
                "--new-version",
                "1.0.2",
                "--apply-yaml",
            ]
        )
        == 0
    )
    assert manage_routing_main(["history", "--db", str(db_path)]) == 0
    cli_out = capsys.readouterr().out
    assert "Approved proposal=" in cli_out
    assert "Rejected proposal=" in cli_out
    assert "Rolled back to=1.0.0 new_version=1.0.2" in cli_out
    assert "version=1.0.2" in cli_out

    assert parse_candidate_spec("openrouter:meta/muse-ember-1.1:free").model == (
        "meta/muse-ember-1.1:free"
    )


def test_ai_import_order_has_no_circular_import() -> None:
    wt_src = str(REPO_ROOT / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = wt_src
    for stmt in (
        "import ai, matching, resumes, applications",
        "import matching, resumes, applications, ai",
    ):
        proc = subprocess.run(
            [sys.executable, "-c", stmt],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr


def test_airun_repo_evaluation_and_routing_edge_cases() -> None:
    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = AIRunRepository(db)

        assert repo.get_evaluation_report("evalrun_missing") is None
        with pytest.raises(ValueError, match="Evaluation name"):
            repo.create_evaluation("   ", "job_classification", "1.0.0")

        eval_id = repo.create_evaluation("Null Preservation", "job_classification", "1.0.0")
        repo.record_run(
            ModelRunRecord(
                id="run_null_1",
                task_name="job_classification",
                provider_id="gemini",
                model_id="m-null",
                started_at_utc="2026-12-15T00:00:00Z",
                status=ModelRunStatus.FAILURE,
                cost_type=CostType.UNAVAILABLE,
                request_correlation_id="c_null_1",
            )
        )
        repo.record_evaluation_result(
            eval_id,
            "run_null_1",
            "s1",
            quality_score=None,
            passed=False,
            notes="Timeout",
        )
        rep = repo.get_evaluation_report(eval_id)
        assert rep is not None
        assert rep["models"][0]["avg_quality_score"] is None
        assert rep["models"][0]["total_input_tokens"] is None
        assert rep["models"][0]["total_estimated_cost"] is None
        assert rep["models"][0]["total_actual_cost"] is None

        with pytest.raises(KeyError):
            repo.rollback_routing_version("9.9.9", approved_by="human", new_version="9.9.10")
    finally:
        db.close()


def test_phase7_qa_regressions_governance_and_deduplication(tmp_path: Path) -> None:
    from ai.evaluation import (
        EvaluationReport,
        ModelComparisonRow,
        SampleEvalOutcome,
    )
    from ai.governance import RoutingGovernanceService

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = AIRunRepository(db)
        routing_yaml = tmp_path / "model_routing.yaml"
        routing_yaml.write_text(
            yaml.safe_dump(
                {
                    "routing_version": "1.0.0",
                    "updated_at_utc": "2026-12-15T00:00:00Z",
                    "tasks": {
                        "skill_extraction": {
                            "preferred": {"provider": "gemini", "model": "gemini-base"},
                            "fallback": {"provider": "openrouter", "model": "deepseek/chat"},
                        }
                    },
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        gov = RoutingGovernanceService(repo, routing_config_path=routing_yaml)

        # 1. Challenger crashing (quality_score=None) on 1 sample must NOT inflate avg_quality_score
        outcomes = [
            SampleEvalOutcome(
                sample_id=f"s{i}",
                provider_id="gemini",
                model_id="gemini-base",
                run_id=f"rb_{i}",
                status="success",
                passed=True,
                schema_valid=True,
                quality_score=1.0 if i < 6 else 0.6,
            )
            for i in range(7)
        ] + [
            SampleEvalOutcome(
                sample_id=f"s{i}",
                provider_id="gemini",
                model_id="gemini-crashing",
                run_id=f"rc_{i}",
                status="success" if i < 6 else "failure",
                passed=(i < 6),
                schema_valid=(i < 6),
                quality_score=1.0 if i < 6 else None,
            )
            for i in range(7)
        ]
        report = EvaluationReport(
            evaluation_id="eval_crash",
            evaluation_name="Crash Inflation Guard",
            task_name="skill_extraction",
            dataset_version="1.0.0",
            sample_count=7,
            models=[
                ModelComparisonRow(
                    provider_id="gemini",
                    model_id="gemini-base",
                    sample_count=7,
                    passed_count=6,
                    pass_rate=6 / 7,
                    avg_quality_score=round((6 + 0.6) / 7, 4),
                    cost_type="unavailable",
                ),
                ModelComparisonRow(
                    provider_id="gemini",
                    model_id="gemini-crashing",
                    sample_count=7,
                    passed_count=6,
                    pass_rate=6 / 7,
                    avg_quality_score=1.0,
                    cost_type="unavailable",
                ),
            ],
            outcomes=outcomes,
        )
        assert (
            gov.generate_proposal_from_report(
                report,
                current_routing_version="1.0.0",
                current_provider="gemini",
                current_model="gemini-base",
            )
            is None
        )

        # 2. First-run same new_version == current_routing_version fails cleanly (no orphans)
        prop1 = repo.create_routing_proposal(
            task_name="skill_extraction",
            current_routing_version="1.0.0",
            proposed_provider="gemini",
            proposed_model="gemini-v2",
            rationale="Verified win",
        )
        prop2 = repo.create_routing_proposal(
            task_name="skill_extraction",
            current_routing_version="1.0.0",
            proposed_provider="gemini",
            proposed_model="gemini-v3",
            rationale="Second win",
        )
        with pytest.raises(ValueError, match="already exists"):
            gov.approve_proposal(prop1, approved_by="human", new_version="1.0.0")
        assert repo.list_routing_versions() == []

        # 3. Sequential approvals record accurate rollback chain + rollback updates config_json
        a1 = gov.approve_proposal(prop1, approved_by="human", new_version="1.0.1")
        assert a1["rollback_from_version"] == "1.0.0"
        a2 = gov.approve_proposal(prop2, approved_by="human", new_version="1.0.2")
        assert a2["rollback_from_version"] == "1.0.1"

        rb = gov.rollback("1.0.0", approved_by="human", new_version="1.0.3")
        assert rb["rollback_from_version"] == "1.0.2"
        assert rb["config"]["routing_version"] == "1.0.3"
        assert json.loads(rb["config_json"])["routing_version"] == "1.0.3"

        events = db.connect().execute(
            "SELECT message FROM system_events WHERE component = 'routing_governance';"
        ).fetchall()
        assert len(events) >= 3

        # 4. Duplicate --models and harness candidates are deduplicated
        spec = importlib.util.spec_from_file_location(
            "run_evaluation", REPO_ROOT / "scripts" / "run_evaluation.py"
        )
        assert spec is not None and spec.loader is not None
        eval_cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(eval_cli)
        _resolve_candidates = eval_cli._resolve_candidates

        cands = _resolve_candidates(
            "gemini:m1,gemini:m1,openrouter:deepseek/chat",
            task_name="skill_extraction",
            routing_config_path=str(routing_yaml),
            allowed_providers=frozenset({"gemini", "openrouter"}),
        )
        assert [(c.provider, c.model) for c in cands] == [
            ("gemini", "m1"),
            ("openrouter", "deepseek/chat"),
        ]

        # Harness validates positive max_tokens / timeout_seconds and deduplicates candidates
        ds = load_evaluation_dataset(DATASET_PATH)
        dedup_reg = ProviderRegistry()
        dedup_calls = 0

        def dup_gem_handler(request: httpx.Request) -> httpx.Response:
            nonlocal dedup_calls
            dedup_calls += 1
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": json.dumps(
                                            {
                                                "skills": ["AWS", "Kubernetes", "Terraform"],
                                                "cloud_providers": ["AWS"],
                                                "seniority": "mid",
                                                "is_india_relevant": True,
                                            }
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                },
            )

        dedup_reg.register(
            GeminiProvider(
                api_key="AIza_fake",
                client=httpx.Client(transport=httpx.MockTransport(dup_gem_handler)),
            )
        )
        harness = EvaluationHarness(dedup_reg, ai_run_repo=repo)
        with pytest.raises(ValueError, match="max_tokens"):
            harness.run_comparison(
                ds,
                task_name="skill_extraction",
                candidates=cands[:1],
                max_tokens=0,
            )
        dup_report = harness.run_comparison(
            ds,
            task_name="skill_extraction",
            candidates=[cands[0], cands[0]],
            persist=False,
        )
        assert len(dup_report.models) == 1
        assert dedup_calls == len(ds.samples_for_task("skill_extraction"))
    finally:
        db.close()
