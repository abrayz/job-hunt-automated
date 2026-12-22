"""Synthetic unit tests for PII redaction, resume fact parsing, and factual validation."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from ai.performance import PerformanceTracker
from ai.providers.gemini import GeminiProvider
from ai.providers.openrouter import OpenRouterProvider
from ai.providers.registry import ProviderRegistry
from ai.router import ProviderModelTarget, RoutingConfig, TaskRouteConfig, TaskRouter
from core.contracts import (
    CandidateExperience,
    CandidateProfile,
    CandidateSkill,
    SkillProficiency,
    WorkMode,
)
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.ai_runs import AIRunRepository
from database.repositories.candidates import CandidateRepository
from matching.config import load_scoring_config
from matching.profile_loader import sync_candidate_profile_to_db
from matching.taxonomy import SkillTaxonomy
from resumes.parser import VerifiedFact, parse_candidate_facts, sync_resume_facts_to_db
from resumes.pii import redact_contact_pii, rehydrate_contact_pii
from resumes.validator import (
    validate_cover_letter_claims,
    validate_resume_claims,
    validate_resume_with_ai,
)

ROOT = Path(__file__).resolve().parents[2]
SCORING_CONFIG_PATH = ROOT / "config" / "scoring.yaml"


def _make_synthetic_candidate() -> CandidateProfile:
    return CandidateProfile(
        id="cand_synth_1",
        full_name="Aarav Synthetic",
        current_designation="DevOps Engineer",
        total_experience_years=3.5,
        notice_period_days=30,
        target_roles=["DevOps Engineer", "Platform Engineer", "Site Reliability Engineer"],
        preferred_locations=["Bengaluru", "Remote"],
        work_mode_preferences=[WorkMode.REMOTE, WorkMode.HYBRID],
        relocation_willing=True,
        min_compensation_inr_lpa=18.0,
        skills=[
            CandidateSkill(
                name="AWS",
                proficiency=SkillProficiency.PRODUCTION,
                years_used=3.0,
                verified=True,
                notes="Production EKS and S3 workloads",
            ),
            CandidateSkill(
                name="Kubernetes",
                proficiency=SkillProficiency.PRODUCTION,
                years_used=2.5,
                verified=True,
            ),
            CandidateSkill(
                name="Docker",
                proficiency=SkillProficiency.PRODUCTION,
                years_used=3.5,
                verified=True,
            ),
            CandidateSkill(
                name="Terraform",
                proficiency=SkillProficiency.PRACTICAL,
                years_used=2.0,
                verified=True,
            ),
            CandidateSkill(
                name="Python",
                proficiency=SkillProficiency.PRACTICAL,
                years_used=2.0,
                verified=True,
            ),
            CandidateSkill(
                name="ArgoCD",
                proficiency=SkillProficiency.LIMITED_EXPOSURE,
                years_used=0.5,
                verified=True,
                notes="Sandbox and staging rollouts only",
            ),
            CandidateSkill(
                name="OpenTelemetry",
                proficiency=SkillProficiency.LEARNING,
                years_used=0.2,
                verified=True,
                notes="Local lab self-study",
            ),
        ],
        experiences=[
            CandidateExperience(
                employer="Example Cloud Services Pvt Ltd",
                title="DevOps Engineer",
                start_date="2023-06",
                end_date=None,
                is_current=True,
                summary="Managed EKS clusters and GitHub Actions CI/CD pipelines.",
                verified_achievements=[
                    "Reduced deployment lead time by 30% across 550+ deployments.",
                    "Maintained 99.8% uptime on production AWS EKS clusters.",
                ],
            ),
            CandidateExperience(
                employer="Example Systems India Ltd",
                title="Junior Cloud Engineer",
                start_date="2022-01",
                end_date="2023-05",
                is_current=False,
                summary="Supported Linux infrastructure and containerized workloads.",
                verified_achievements=[
                    "Automated health checks across 200 Linux servers using Python.",
                ],
            ),
        ],
    )


def _valid_grounded_markdown(facts: list[VerifiedFact]) -> tuple[str, list[str]]:
    md = """# Aarav Synthetic
**Positioning Focus:** Kubernetes & Platform Engineering | **Verified Experience:** 3.5 years

## Summary
DevOps Engineer with 3.5 years of verified experience across AWS, Kubernetes, Docker, and Terraform.

## Skills
### Production Skills
- AWS, Kubernetes, Docker
### Practical Skills
- Terraform, Python
### Limited Exposure & Ongoing Learning
- ArgoCD (limited exposure), OpenTelemetry (learning)

## Experience
### DevOps Engineer — Example Cloud Services Pvt Ltd (2023-06 – Present)
- Reduced deployment lead time by 30% across 550+ deployments using AWS S3, EC2, K8s, and TLS 1.3.
- Maintained 99.8% uptime on production AWS EKS clusters (Python 3.11, SHA-256).

### Junior Cloud Engineer — Example Systems India Ltd (2022-01 – 2023-05)
- Automated health checks across 200 Linux servers using Python.

## Education
- B.Tech in Computer Science, Example Institute (2017 – 2021), CGPA: 8.6/10
"""
    return md, [f.id for f in facts]


def test_pii_redaction_and_rehydration_preserves_dates() -> None:
    raw = (
        "Aarav Synthetic | aarav.synth@example.com | +91 98765 43210 | "
        "Backup: 98765-43210 | second@example.org\n"
        "LinkedIn: https://www.linkedin.com/in/aarav-synth-123\n"
        "GitHub: https://github.com/aarav-synth\n"
        "Experience: 2022-01 - 2023-05 (2021 - 2024), uptime 99.8%, 550+ deploys."
    )
    redacted, mapping = redact_contact_pii(raw, full_name="Aarav Synthetic")

    assert "Aarav Synthetic" not in redacted
    assert "aarav.synth@example.com" not in redacted
    assert "second@example.org" not in redacted
    assert "98765" not in redacted
    assert "linkedin.com" not in redacted
    assert "github.com" not in redacted

    assert "[CANDIDATE_NAME]" in redacted
    assert "[EMAIL_1]" in redacted
    assert "[EMAIL_2]" in redacted
    assert "[PHONE_1]" in redacted
    assert "[PROFILE_URL_1]" in redacted
    assert "[PROFILE_URL_2]" in redacted
    # Dates and metrics must survive untouched
    assert "2022-01 - 2023-05" in redacted
    assert "2021 - 2024" in redacted
    assert "99.8%" in redacted
    assert "550+" in redacted

    restored = rehydrate_contact_pii(redacted, mapping)
    assert "Aarav Synthetic" in restored
    assert "aarav.synth@example.com" in restored
    assert "+91 98765 43210" in restored
    assert "https://www.linkedin.com/in/aarav-synth-123" in restored
    assert "https://github.com/aarav-synth" in restored


def test_parse_candidate_facts_and_idempotent_db_sync() -> None:
    candidate = _make_synthetic_candidate()
    raw_resume = (
        "Aarav Synthetic | aarav@example.com | +91 98765 43210\n"
        "Education\n"
        "- B.Tech in Computer Science, Example Institute (2017 - 2021), CGPA: 8.6/10\n"
        "Certifications\n"
        "- AWS Certified Solutions Architect - Associate (2024)\n"
        "Experience\n"
        "- Managed clusters\n"
    )

    facts = parse_candidate_facts(candidate, raw_resume_text=raw_resume, source_resume_id=None)
    categories = {f.fact_category for f in facts}
    expected_categories = {
        "summary",
        "employer",
        "role",
        "achievement",
        "skill",
        "education",
        "award",
    }
    assert expected_categories <= categories

    # Zero PII leakage into facts and no proficiency inflation
    for fact in facts:
        assert "Aarav Synthetic" not in fact.fact_text
        assert "aarav@example.com" not in fact.fact_text
        assert "98765" not in fact.fact_text

    argocd_fact = next(
        f for f in facts if f.fact_category == "skill" and f.fact_text.startswith("ArgoCD")
    )
    otel_fact = next(
        f for f in facts if f.fact_category == "skill" and f.fact_text.startswith("OpenTelemetry")
    )
    assert argocd_fact.proficiency == SkillProficiency.LIMITED_EXPOSURE
    assert otel_fact.proficiency == SkillProficiency.LEARNING

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = CandidateRepository(db)
        sync_candidate_profile_to_db(candidate, repo)

        first_sync = sync_resume_facts_to_db(repo, candidate.id, facts)
        second_sync = sync_resume_facts_to_db(repo, candidate.id, facts)

        assert all(f.id.startswith("fact_") for f in first_sync)
        assert [f.id for f in first_sync] == [f.id for f in second_sync]
        assert len(repo.list_resume_facts(candidate.id)) == len(first_sync)
    finally:
        db.close()


def test_validate_resume_claims_accepts_grounded_resume_with_tech_versions() -> None:
    candidate = _make_synthetic_candidate()
    taxonomy = SkillTaxonomy.from_scoring_config(load_scoring_config(SCORING_CONFIG_PATH))
    facts = parse_candidate_facts(
        candidate,
        raw_resume_text=(
            "Education\n"
            "- B.Tech in Computer Science, Example Institute (2017 – 2021), CGPA: 8.6/10"
        ),
    )
    md, cited_ids = _valid_grounded_markdown(facts)
    result = validate_resume_claims(md, cited_ids, facts, candidate, taxonomy=taxonomy)

    assert result.passed is True
    assert result.issues == []
    assert result.missing_fact_ids == []
    assert result.inflated_skills == []
    assert result.unsupported_numbers == []
    assert result.unsupported_employers == []


def test_validate_resume_claims_rejects_empty_and_unknown_citations() -> None:
    candidate = _make_synthetic_candidate()
    facts = parse_candidate_facts(
        candidate,
        raw_resume_text=(
            "Education\n"
            "- B.Tech in Computer Science, Example Institute (2017 – 2021), CGPA: 8.6/10"
        ),
    )
    md, _ = _valid_grounded_markdown(facts)

    empty_res = validate_resume_claims(md, [], facts, candidate)
    assert empty_res.passed is False
    assert any(i.code == "non_empty_citations" for i in empty_res.issues)

    bad_id_res = validate_resume_claims(md, ["fact_unknown999"], facts, candidate)
    assert bad_id_res.passed is False
    assert bad_id_res.missing_fact_ids == ["fact_unknown999"]
    assert any(i.code == "unknown_source_fact_id" for i in bad_id_res.issues)


def test_validate_resume_claims_rejects_unverified_employers_and_dates() -> None:
    candidate = _make_synthetic_candidate()
    facts = parse_candidate_facts(candidate)
    md, cited_ids = _valid_grounded_markdown(facts)

    bad_employer_md = md.replace(
        "### DevOps Engineer — Example Cloud Services Pvt Ltd (2023-06 – Present)",
        "### Senior SRE — FakeCloud Innovations Ltd (2023-06 – Present)",
    )
    res_emp = validate_resume_claims(bad_employer_md, cited_ids, facts, candidate)
    assert res_emp.passed is False
    assert any(i.code == "unverified_employer_or_date" for i in res_emp.issues)
    assert res_emp.unsupported_employers

    bad_date_md = md.replace("(2022-01 – 2023-05)", "(2019-01 – 2023-05)")
    res_date = validate_resume_claims(bad_date_md, cited_ids, facts, candidate)
    assert res_date.passed is False
    assert any(i.code == "unverified_employer_or_date" for i in res_date.issues)


def test_validate_resume_claims_rejects_ungrounded_metrics() -> None:
    candidate = _make_synthetic_candidate()
    facts = parse_candidate_facts(
        candidate,
        raw_resume_text=(
            "Education\n"
            "- B.Tech in Computer Science, Example Institute (2017 – 2021), CGPA: 8.6/10"
        ),
    )
    md, cited_ids = _valid_grounded_markdown(facts)

    inflated_md = md.replace(
        "Reduced deployment lead time by 30% across 550+ deployments",
        "Reduced deployment lead time by 45% across 750+ deployments saving $120k",
    )
    res = validate_resume_claims(inflated_md, cited_ids, facts, candidate)
    assert res.passed is False
    assert any(i.code == "ungrounded_metric" for i in res.issues)
    assert "45%" in res.unsupported_numbers
    assert "750+" in res.unsupported_numbers
    assert "$120k" in res.unsupported_numbers


def test_validate_resume_claims_rejects_proficiency_inflation_and_unverified_skills() -> None:
    candidate = _make_synthetic_candidate()
    candidate.skills.append(
        CandidateSkill(
            name="Helm",
            proficiency=SkillProficiency.PRACTICAL,
            verified=False,
        )
    )
    facts = parse_candidate_facts(
        candidate,
        raw_resume_text=(
            "Education\n"
            "- B.Tech in Computer Science, Example Institute (2017 – 2021), CGPA: 8.6/10"
        ),
    )
    md, cited_ids = _valid_grounded_markdown(facts)

    # 1. Limited exposure placed in Production Skills
    prod_heading_md = md.replace(
        "- AWS, Kubernetes, Docker",
        "- AWS, Kubernetes, Docker, ArgoCD",
    )
    res_heading = validate_resume_claims(prod_heading_md, cited_ids, facts, candidate)
    assert res_heading.passed is False
    assert any(i.code == "proficiency_inflation" for i in res_heading.issues)
    assert "ArgoCD" in res_heading.inflated_skills

    # 2. Learning skill described with expert/production claim in bullet
    prose_inflated_md = md.replace(
        "Automated health checks across 200 Linux servers using Python.",
        "Architected production OpenTelemetry pipelines across 200 Linux servers.",
    )
    res_prose = validate_resume_claims(prose_inflated_md, cited_ids, facts, candidate)
    assert res_prose.passed is False
    assert any(i.code == "proficiency_inflation" for i in res_prose.issues)
    assert "OpenTelemetry" in res_prose.inflated_skills

    # 3. Unverified or missing skills listed under Skills section
    unverified_skill_md = md.replace(
        "- Terraform, Python",
        "- Terraform, Python, Rust, Helm",
    )
    res_skill = validate_resume_claims(unverified_skill_md, cited_ids, facts, candidate)
    assert res_skill.passed is False
    unverified_claims = [i.claim_text for i in res_skill.issues if i.code == "unverified_skill"]
    assert "Rust" in unverified_claims
    assert "Helm" in unverified_claims


def test_validate_resume_with_ai_enforces_invariant_and_strips_pii() -> None:
    candidate = _make_synthetic_candidate()
    facts = parse_candidate_facts(candidate)
    md, cited_ids = _valid_grounded_markdown(facts)
    md_with_contact = md + "\nContact: aarav.synth@example.com | +91 98765 43210\n"

    captured_bodies: list[dict] = []
    ai_responses = [
        # Call 1: AI auditor wrongly returns passed=True on a deterministic failure
        {
            "passed": True,
            "issues": [],
            "inflated_skills": [],
            "unsupported_claims": [],
            "confidence_score": 0.99,
        },
        # Call 2: AI auditor rejects a deterministically valid draft
        {
            "passed": False,
            "issues": ["Detected subtle unverified phrasing."],
            "inflated_skills": ["ArgoCD"],
            "unsupported_claims": ["Claim X"],
            "confidence_score": 0.91,
        },
    ]

    def or_handler(request: httpx.Request) -> httpx.Response:
        captured_bodies.append(json.loads(request.content.decode("utf-8")))
        payload = ai_responses.pop(0)
        return httpx.Response(
            200,
            json={
                "id": "or_val_1",
                "choices": [{"message": {"content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 40, "total_tokens": 160},
            },
        )

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        ai_repo = AIRunRepository(db)
        tracker = PerformanceTracker(ai_repo)
        registry = ProviderRegistry()
        registry.register(
            GeminiProvider(
                api_key="AIzaFakeGeminiKey1234567890",
                client=httpx.Client(
                    transport=httpx.MockTransport(lambda req: httpx.Response(500, json={}))
                ),
            )
        )
        registry.register(
            OpenRouterProvider(
                api_key="sk-or-v1-fakeopenrouterkey123",
                client=httpx.Client(transport=httpx.MockTransport(or_handler)),
            )
        )
        routing = RoutingConfig(
            tasks={
                "resume_validation": TaskRouteConfig(
                    preferred=ProviderModelTarget(
                        provider="openrouter", model="deepseek/deepseek-v3.2"
                    ),
                    fallback=ProviderModelTarget(
                        provider="gemini", model="gemini-4-hydrogen"
                    ),
                    quality_threshold=0.95,
                    max_retries=0,
                )
            }
        )
        router = TaskRouter(routing, registry, performance_tracker=tracker)

        # Case A: deterministic failed -> AI CANNOT override into passed=True
        failed_base = validate_resume_claims(md_with_contact, [], facts, candidate)
        assert failed_base.passed is False

        res_a = validate_resume_with_ai(
            router, md_with_contact, facts, candidate, failed_base, ai_run_repo=ai_repo
        )
        assert res_a.passed is False
        assert res_a.ai_model_run_id is not None

        # Verify zero PII leaked to LLM prompt
        serialized_req = json.dumps(captured_bodies[0])
        assert "Aarav Synthetic" not in serialized_req
        assert "aarav.synth@example.com" not in serialized_req
        assert "98765" not in serialized_req

        # Case B: deterministic passed, AI rejects -> final passed=False
        good_facts = parse_candidate_facts(
            candidate,
            raw_resume_text=(
                "Education\n"
                "- B.Tech in Computer Science, Example Institute (2017 – 2021), CGPA: 8.6/10"
            ),
        )
        good_md, good_ids = _valid_grounded_markdown(good_facts)
        passed_base = validate_resume_claims(good_md, good_ids, good_facts, candidate)
        assert passed_base.passed is True

        res_b = validate_resume_with_ai(
            router, good_md, good_facts, candidate, passed_base, ai_run_repo=ai_repo
        )
        assert res_b.passed is False
        assert "ArgoCD" in res_b.inflated_skills
        assert any(i.code == "ai_unsupported_claim" for i in res_b.issues)
    finally:
        db.close()


def test_qa_regressions_metric_leaks_versions_and_summary_years() -> None:
    candidate = _make_synthetic_candidate()
    facts = parse_candidate_facts(
        candidate,
        raw_resume_text=(
            "Education\n"
            "- B.Tech in Computer Science, Example Institute (2017 - 2021), CGPA: 8.6/10\n"
            "Certifications\n"
            "- AWS Certified Solutions Architect - Associate (2024)\n"
        ),
    )
    md, cited_ids = _valid_grounded_markdown(facts)

    # 1. CGPA /10 and skill.years_used=3 must NOT seed 10 or 3 into general cluster counts
    leak_10 = md.replace(
        "Maintained 99.8% uptime on production AWS EKS clusters (Python 3.11, SHA-256).",
        "Managed 10 production clusters on AWS EKS.",
    )
    res_10 = validate_resume_claims(leak_10, cited_ids, facts, candidate)
    assert res_10.passed is False
    assert "10" in res_10.unsupported_numbers

    leak_3 = md.replace(
        "Maintained 99.8% uptime on production AWS EKS clusters (Python 3.11, SHA-256).",
        "Managed 3 global clusters on AWS EKS.",
    )
    res_3 = validate_resume_claims(leak_3, cited_ids, facts, candidate)
    assert res_3.passed is False
    assert "3" in res_3.unsupported_numbers

    # 2. Grounded award/education year in Summary + 24/7 + software versions pass cleanly
    valid_with_versions = md.replace(
        "DevOps Engineer with 3.5 years of verified experience across AWS, "
        "Kubernetes, Docker, and Terraform.",
        "DevOps Engineer (2024 certified) with 3.5 years of verified experience across "
        "AWS EKS 1.29, Docker 26.1, and 24/7 incident reliability.",
    )
    res_ok = validate_resume_claims(valid_with_versions, cited_ids, facts, candidate)
    assert res_ok.passed is True


def test_qa_regressions_inflation_bypasses_and_unverified_skill_scans() -> None:
    candidate = _make_synthetic_candidate()
    candidate.skills.append(
        CandidateSkill(name="Go", proficiency=SkillProficiency.LEARNING, verified=True)
    )
    facts = parse_candidate_facts(
        candidate,
        raw_resume_text=(
            "Education\n"
            "- B.Tech in Computer Science, Example Institute (2017 - 2021), CGPA: 8.6/10"
        ),
    )
    md, cited_ids = _valid_grounded_markdown(facts)

    # 1. Practical heading + bare Skills line without qualifier -> proficiency_inflation
    practical_md = md.replace(
        "- Terraform, Python",
        "- Terraform, Python, ArgoCD",
    )
    assert validate_resume_claims(practical_md, cited_ids, facts, candidate).passed is False

    bare_skills_md = md.replace(
        "### Production Skills\n- AWS, Kubernetes, Docker\n"
        "### Practical Skills\n- Terraform, Python\n"
        "### Limited Exposure & Ongoing Learning\n"
        "- ArgoCD (limited exposure), OpenTelemetry (learning)",
        "- AWS, Kubernetes, Docker, Terraform, Python, ArgoCD",
    )
    res_bare = validate_resume_claims(bare_skills_md, cited_ids, facts, candidate)
    assert res_bare.passed is False
    assert any(i.code == "proficiency_inflation" for i in res_bare.issues)

    # 2. Ownership verbs and conjoined production phrasing
    for bad_bullet in (
        "Led enterprise ArgoCD rollout across 200 Linux servers.",
        "Owned ArgoCD deployments across 200 Linux servers.",
        "Architected production AWS EKS and ArgoCD (exposure) pipelines across 200 Linux servers.",
    ):
        test_md = md.replace(
            "Automated health checks across 200 Linux servers using Python.",
            bad_bullet,
        )
        res = validate_resume_claims(test_md, cited_ids, facts, candidate)
        assert res.passed is False, f"Expected failure for: {bad_bullet}"
        assert any(i.code == "proficiency_inflation" for i in res.issues)

    # 3. Case-sensitive Go: "go-live" does NOT trigger false positive, "Led Go" DOES fail
    go_live_md = md.replace(
        "Automated health checks across 200 Linux servers using Python.",
        "Led go-live readiness checks across 200 Linux servers using Python.",
    )
    assert validate_resume_claims(go_live_md, cited_ids, facts, candidate).passed is True

    led_go_md = md.replace(
        "Automated health checks across 200 Linux servers using Python.",
        "Led Go microservice automation across 200 Linux servers.",
    )
    res_go = validate_resume_claims(led_go_md, cited_ids, facts, candidate)
    assert res_go.passed is False
    assert "Go" in res_go.inflated_skills

    # 4. Parenthetical skill hiding (AWS (Rust)) and taxonomy skill in Summary/Experience (GCP)
    paren_md = md.replace("- AWS, Kubernetes, Docker", "- AWS (Rust), Kubernetes, Docker")
    res_paren = validate_resume_claims(paren_md, cited_ids, facts, candidate)
    assert res_paren.passed is False
    assert any(i.code == "unverified_skill" and i.claim_text == "Rust" for i in res_paren.issues)

    summary_gcp_md = md.replace(
        "across AWS, Kubernetes, Docker, and Terraform.",
        "across AWS, GCP, Kubernetes, Docker, and Terraform.",
    )
    res_gcp = validate_resume_claims(summary_gcp_md, cited_ids, facts, candidate)
    assert res_gcp.passed is False
    assert any(i.code == "unverified_skill" and i.claim_text == "GCP" for i in res_gcp.issues)

    # 5. Cover letter validator rejects fabricated metric or inflated learning skill
    bad_cl = validate_cover_letter_claims(
        "I led OpenTelemetry production observability cutting latency by 95%.",
        cited_ids,
        facts,
        candidate,
    )
    assert bad_cl.passed is False
    assert "95%" in bad_cl.unsupported_numbers
    assert "OpenTelemetry" in bad_cl.inflated_skills

    # 6. Verbatim verified achievement mentioning dev/staging/prod SDLC environments passes,
    #    whereas non-verbatim ownership rewrites on limited_exposure skills still fail
    sdlc_ach = (
        "Automated reusable Terraform modules across dev, staging, and production environments."
    )
    sdlc_candidate = candidate.model_copy(
        update={
            "skills": [
                *[s for s in candidate.skills if s.name != "Terraform"],
                CandidateSkill(
                    name="Terraform", proficiency=SkillProficiency.LIMITED_EXPOSURE
                ),
            ],
            "experiences": [
                CandidateExperience(
                    employer=candidate.experiences[0].employer,
                    title=candidate.experiences[0].title,
                    start_date=candidate.experiences[0].start_date,
                    end_date=candidate.experiences[0].end_date,
                    is_current=candidate.experiences[0].is_current,
                    summary=candidate.experiences[0].summary,
                    verified_achievements=[
                        *candidate.experiences[0].verified_achievements,
                        sdlc_ach,
                    ],
                ),
                *candidate.experiences[1:],
            ],
        }
    )
    sdlc_facts = parse_candidate_facts(
        sdlc_candidate,
        raw_resume_text=(
            "Education\n"
            "- B.Tech in Computer Science, Example Institute (2017 – 2021), CGPA: 8.6/10"
        ),
    )
    sdlc_md, sdlc_ids = _valid_grounded_markdown(sdlc_facts)
    sdlc_md = sdlc_md.replace("- Terraform, Python", "- Python").replace(
        "- Automated health checks across 200 Linux servers using Python.",
        f"- Automated health checks across 200 Linux servers using Python.\n- {sdlc_ach}",
    )
    if "Terraform (limited exposure)" not in sdlc_md:
        sdlc_md = sdlc_md.replace(
            "- OpenTelemetry (learning)",
            "- OpenTelemetry (learning)\n- Terraform (limited exposure)",
        )
    res_sdlc = validate_resume_claims(
        sdlc_md, [f.id for f in sdlc_facts], sdlc_facts, sdlc_candidate
    )
    assert res_sdlc.passed is True

    rewritten_sdlc = sdlc_md.replace(
        sdlc_ach, "Led enterprise Terraform rollout across production environments."
    )
    res_rewritten = validate_resume_claims(
        rewritten_sdlc, [f.id for f in sdlc_facts], sdlc_facts, sdlc_candidate
    )
    assert res_rewritten.passed is False
    assert "Terraform" in res_rewritten.inflated_skills


def test_validator_clause_level_preceding_exposure_phrase_passes() -> None:
    candidate = CandidateProfile(
        id="cand_clause_test",
        full_name="Aarav Synthetic",
        current_designation="DevOps Engineer",
        total_experience_years=4.0,
        skills=[
            CandidateSkill(name="Python", proficiency=SkillProficiency.PRODUCTION),
            CandidateSkill(name="CI/CD", proficiency=SkillProficiency.PRODUCTION),
            CandidateSkill(name="Git", proficiency=SkillProficiency.PRACTICAL),
            CandidateSkill(name="MySQL", proficiency=SkillProficiency.PRACTICAL),
            CandidateSkill(name="Terraform", proficiency=SkillProficiency.LIMITED_EXPOSURE),
            CandidateSkill(name="AWS", proficiency=SkillProficiency.LIMITED_EXPOSURE),
            CandidateSkill(name="Azure", proficiency=SkillProficiency.LIMITED_EXPOSURE),
        ],
    )
    facts = parse_candidate_facts(candidate)
    cited_ids = [f.id for f in facts]

    honest_cl = validate_cover_letter_claims(
        "Alongside production Python and CI/CD experience, I have practical experience "
        "with Git and MySQL, as well as limited exposure to Terraform for infrastructure "
        "provisioning.",
        cited_ids,
        facts,
        candidate,
    )
    assert honest_cl.passed is True, f"Unexpected issues: {honest_cl.issues}"

    multi_skill_cl = validate_cover_letter_claims(
        "Proven track record of automating production CI/CD pipelines using Python, "
        "with additional exposure to Terraform, AWS, and Azure.",
        cited_ids,
        facts,
        candidate,
    )
    assert multi_skill_cl.passed is True, f"Unexpected issues: {multi_skill_cl.issues}"

    inflated_cl = validate_cover_letter_claims(
        "I bring production Terraform experience to your platform team.",
        cited_ids,
        facts,
        candidate,
    )
    assert inflated_cl.passed is False
    assert "Terraform" in inflated_cl.inflated_skills
