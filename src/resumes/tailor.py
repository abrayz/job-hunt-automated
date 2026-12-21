"""Deterministic and AI-assisted resume tailoring, alternative positioning, and cover letters."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from ai.exceptions import AIProviderError, AllProvidersFailedError
from ai.router import TaskRouter
from core.config import load_yaml_config
from core.contracts import (
    CandidateProfile,
    JobEvaluationResult,
    NormalizedJob,
    SkillProficiency,
)
from database.repositories.ai_runs import AIRunRepository
from matching.ai_analyzer import build_anonymized_candidate_summary, sanitize_untrusted_jd
from matching.config import ScoringConfig
from matching.taxonomy import SkillTaxonomy
from resumes.parser import VerifiedFact
from resumes.pii import PIIRedactionMap, redact_contact_pii, rehydrate_contact_pii
from resumes.validator import (
    FactualValidationResult,
    ValidationIssue,
    validate_cover_letter_claims,
    validate_resume_claims,
    validate_resume_with_ai,
)

logger = logging.getLogger("job_hunt.resumes")

_CTRL_INLINE_RE = re.compile(r"[\x00-\x1f\x7f]+")
_EMBEDDED_MD_HEADING_RE = re.compile(r"(?m)^#{1,6}\s+")
_EMBEDDED_BULLET_PREFIX_RE = re.compile(r"^\s*[-*•]+\s+")

_POSITIONING_THEMES: tuple[tuple[str, frozenset[str], tuple[str, ...]], ...] = (
    (
        "Kubernetes & Platform Engineering",
        frozenset(
            {
                "Kubernetes",
                "EKS",
                "GKE",
                "AKS",
                "Helm",
                "Kustomize",
                "Docker",
                "Podman",
                "Istio",
                "Envoy",
                "GitOps",
                "ArgoCD",
                "Flux",
            }
        ),
        ("kubernetes", "k8s", "platform", "container", "helm", "eks", "gke", "aks", "gitops"),
    ),
    (
        "Cloud Infrastructure & IaC Automation",
        frozenset(
            {
                "AWS",
                "Azure",
                "GCP",
                "OpenStack",
                "Terraform",
                "OpenTofu",
                "Pulumi",
                "CloudFormation",
                "Ansible",
                "Cloud Storage",
                "Networking",
                "DNS",
            }
        ),
        ("cloud", "infrastructure", "iac", "terraform", "aws", "azure", "gcp", "ansible", "vpc"),
    ),
    (
        "CI/CD & Release Automation",
        frozenset(
            {
                "GitHub Actions",
                "GitLab CI",
                "Jenkins",
                "Azure DevOps",
                "CircleCI",
                "Bitbucket Pipelines",
                "CI/CD",
                "Docker",
                "Packer",
                "Git",
                "Python",
                "Bash",
                "Shell Scripting",
            }
        ),
        (
            "ci/cd",
            "cicd",
            "pipeline",
            "release",
            "github actions",
            "gitlab",
            "jenkins",
            "automation",
        ),
    ),
    (
        "Site Reliability, Observability & Linux Operations",
        frozenset(
            {
                "Prometheus",
                "Grafana",
                "Datadog",
                "CloudWatch",
                "ELK",
                "Loki",
                "OpenTelemetry",
                "Jaeger",
                "Splunk",
                "Linux",
                "RHEL",
                "Python",
                "Bash",
                "Shell Scripting",
            }
        ),
        (
            "sre",
            "site reliability",
            "reliability",
            "observability",
            "monitoring",
            "prometheus",
            "grafana",
            "linux",
            "incident",
        ),
    ),
    (
        "DevSecOps & Cloud Security Operations",
        frozenset(
            {
                "DevSecOps",
                "Vault",
                "Azure Key Vault",
                "SSH",
                "Networking",
                "DNS",
                "Linux",
                "AWS",
                "Azure",
            }
        ),
        ("devsecops", "security", "vault", "compliance", "hardening", "secrets"),
    ),
)


class GeneratedResumeDraft(BaseModel):
    """Generated tailored resume markdown paired with provenance and validation results."""

    positioning_type: Literal["primary", "alternative"]
    positioning_focus: str
    content_markdown: str
    source_fact_ids: list[str] = Field(default_factory=list)
    model_run_id: str | None = None
    validation: FactualValidationResult


class TailoredBulletAI(BaseModel):
    """Single AI-generated bullet grounded by explicit verified fact IDs."""

    text: str
    source_fact_ids: list[str] = Field(default_factory=list)


class ResumeTailoringAIOutput(BaseModel):
    """Expected strict JSON schema for resume_tailoring / alternative_positioning prompts."""

    summary: str
    positioning_focus: str
    skills_highlighted: list[str] = Field(default_factory=list)
    experience_bullets: list[TailoredBulletAI] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @field_validator("notes", mode="before")
    @classmethod
    def _coerce_notes(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            stripped = value.strip()
            return [stripped] if stripped else []
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return [str(value).strip()]


class CoverLetterAIOutput(BaseModel):
    """Expected strict JSON schema for cover_letter prompt."""

    cover_letter_text: str
    source_fact_ids: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @field_validator("notes", mode="before")
    @classmethod
    def _coerce_notes(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            stripped = value.strip()
            return [stripped] if stripped else []
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return [str(value).strip()]


def _resolve_prompts_dir(prompts_dir: Path | None) -> Path:
    if prompts_dir is not None:
        return prompts_dir
    module_prompts = Path(__file__).resolve().parents[2] / "config" / "prompts"
    if module_prompts.exists():
        return module_prompts
    return Path("config/prompts")


def _clean_inline(text: str) -> str:
    return re.sub(r"\s+", " ", _CTRL_INLINE_RE.sub(" ", text)).strip()


def _sanitize_ai_markdown_text(text: str, *, strip_bullet_prefix: bool = False) -> str:
    """Strip embedded Markdown headings and collapse newlines to block section injection."""
    without_headings = _EMBEDDED_MD_HEADING_RE.sub("", text)
    cleaned = _clean_inline(without_headings)
    if strip_bullet_prefix:
        cleaned = _EMBEDDED_BULLET_PREFIX_RE.sub("", cleaned).strip()
    return cleaned


def _dedup_preserve(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        cleaned = str(item).strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _resolve_model_run_id(ai_run_repo: AIRunRepository | None, correlation_id: str) -> str:
    if ai_run_repo is None:
        return correlation_id
    runs = ai_run_repo.get_runs_by_correlation(correlation_id)
    if not runs:
        return correlation_id
    successful = [r for r in runs if r.get("status") in ("success", "fallback_success")]
    chosen = successful[-1] if successful else runs[-1]
    return str(chosen["id"])


class ResumeTailor:
    """Generates primary/alternative tailored resumes and grounded cover letters."""

    def __init__(
        self,
        scoring_config: ScoringConfig,
        taxonomy: SkillTaxonomy,
        *,
        task_router: TaskRouter | None = None,
        ai_run_repo: AIRunRepository | None = None,
        prompts_dir: Path | None = None,
    ) -> None:
        self.scoring_config = scoring_config
        self.taxonomy = taxonomy
        self.task_router = task_router
        self.ai_run_repo = ai_run_repo
        self.prompts_dir = _resolve_prompts_dir(prompts_dir)

        self._tailor_prompt = load_yaml_config(self.prompts_dir / "resume_tailoring.yaml")
        self._alt_prompt = load_yaml_config(self.prompts_dir / "alternative_positioning.yaml")
        self._cover_letter_prompt = load_yaml_config(self.prompts_dir / "cover_letter.yaml")
        self.last_cover_letter_validation: FactualValidationResult | None = None

    def select_positioning_angles(
        self,
        job: NormalizedJob,
        candidate: CandidateProfile,
        evaluation: JobEvaluationResult | None = None,
    ) -> tuple[str, str]:
        """Select distinct, defensible (primary_focus, alternative_focus) angles."""
        cand_core_weights: dict[str, float] = {}
        for skill in candidate.skills:
            if not skill.verified:
                continue
            canon = self.taxonomy.canonicalize(skill.name)
            if skill.proficiency == SkillProficiency.PRODUCTION:
                cand_core_weights[canon] = max(cand_core_weights.get(canon, 0.0), 1.5)
            elif skill.proficiency == SkillProficiency.PRACTICAL:
                cand_core_weights[canon] = max(cand_core_weights.get(canon, 0.0), 1.0)

        job_skills = set(self.taxonomy.extract_from_job(job))
        if evaluation is not None:
            for matched in evaluation.matched_skills:
                job_skills.add(self.taxonomy.canonicalize(matched))

        title_low = job.title.lower()
        desc_low = job.description.lower()

        scored: list[tuple[float, int, str]] = []
        for idx, (theme_name, theme_skills, keywords) in enumerate(_POSITIONING_THEMES):
            cand_score = sum(
                weight
                for skill_name, weight in cand_core_weights.items()
                if skill_name in theme_skills
            )
            overlap_score = sum(
                3.0
                for skill_name in theme_skills
                if skill_name in cand_core_weights and skill_name in job_skills
            )
            title_score = sum(2.5 for kw in keywords if kw in title_low)
            desc_score = min(2.0, sum(0.5 for kw in keywords if kw in desc_low))
            defensible_bonus = 10.0 if cand_score > 0 else 0.0
            total = defensible_bonus + overlap_score + cand_score + title_score + desc_score
            scored.append((total, -idx, theme_name))

        scored.sort(reverse=True)
        primary_focus = scored[0][2]
        alternative_focus = next(
            (name for _score, _neg_idx, name in scored[1:] if name != primary_focus),
            "Cloud & Linux Systems Engineering",
        )
        return (primary_focus, alternative_focus)

    def _theme_skills_for(self, positioning_focus: str) -> frozenset[str]:
        low = positioning_focus.lower()
        for theme_name, theme_skills, keywords in _POSITIONING_THEMES:
            if theme_name.lower() == low or any(kw in low for kw in keywords):
                return theme_skills
        return frozenset()

    def _local_rehydrate_name(self, text: str, candidate: CandidateProfile) -> str:
        cleaned_name = (candidate.full_name or "").strip()
        if not cleaned_name:
            return text
        return rehydrate_contact_pii(
            text,
            PIIRedactionMap(mapping={"[CANDIDATE_NAME]": cleaned_name}),
        )

    def _collect_verified_fact_indexes(
        self,
        verified_facts: Sequence[VerifiedFact],
    ) -> tuple[
        list[VerifiedFact],
        dict[str, VerifiedFact],
        dict[str, VerifiedFact],
        dict[str, str],
        dict[str, str],
        dict[str, list[VerifiedFact]],
        list[VerifiedFact],
        list[VerifiedFact],
        list[VerifiedFact],
    ]:
        valid_facts = [f for f in verified_facts if f.verified]
        skill_facts: dict[str, VerifiedFact] = {}
        employer_facts: dict[str, str] = {}
        role_facts: dict[str, str] = {}
        achievement_facts: dict[str, VerifiedFact] = {}
        exp_summary_facts: dict[str, list[VerifiedFact]] = {}
        profile_summary_facts: list[VerifiedFact] = []
        education_facts: list[VerifiedFact] = []
        award_facts: list[VerifiedFact] = []

        for fact in valid_facts:
            if fact.fact_category == "skill":
                raw_name = str(fact.metadata.get("skill_name") or "").strip()
                if not raw_name:
                    raw_name = fact.fact_text.split("(", 1)[0].strip()
                if raw_name:
                    canon = self.taxonomy.canonicalize(raw_name).lower()
                    skill_facts[canon] = fact
                    skill_facts[raw_name.lower()] = fact
            elif fact.fact_category == "employer":
                emp_key = str(fact.metadata.get("employer") or fact.fact_text).strip().lower()
                if emp_key:
                    employer_facts[emp_key] = fact.id
            elif fact.fact_category == "role":
                emp_key = str(fact.metadata.get("employer") or "").strip().lower()
                title_key = str(fact.metadata.get("title") or "").strip().lower()
                if emp_key:
                    role_facts[f"{emp_key}::{title_key}"] = fact.id
                    role_facts.setdefault(emp_key, fact.id)
            elif fact.fact_category == "achievement":
                achievement_facts[fact.fact_text.strip()] = fact
            elif fact.fact_category == "summary":
                emp_key = str(fact.metadata.get("employer") or "").strip().lower()
                if emp_key:
                    exp_summary_facts.setdefault(emp_key, []).append(fact)
                else:
                    profile_summary_facts.append(fact)
            elif fact.fact_category == "education":
                education_facts.append(fact)
            elif fact.fact_category == "award":
                award_facts.append(fact)

        return (
            valid_facts,
            skill_facts,
            achievement_facts,
            employer_facts,
            role_facts,
            exp_summary_facts,
            profile_summary_facts,
            education_facts,
            award_facts,
        )

    def _order_skills_by_relevance(
        self,
        candidate: CandidateProfile,
        job: NormalizedJob,
        positioning_focus: str,
    ) -> tuple[list[str], list[str], list[tuple[str, SkillProficiency]]]:
        job_skills = set(self.taxonomy.extract_from_job(job))
        theme_skills = self._theme_skills_for(positioning_focus)

        prod: list[str] = []
        prac: list[str] = []
        low_prof: list[tuple[str, SkillProficiency]] = []

        for skill in candidate.skills:
            if not skill.verified:
                continue
            if skill.proficiency == SkillProficiency.PRODUCTION:
                prod.append(skill.name.strip())
            elif skill.proficiency == SkillProficiency.PRACTICAL:
                prac.append(skill.name.strip())
            else:
                low_prof.append((skill.name.strip(), skill.proficiency))

        prod.sort(
            key=lambda s: (
                -(int(self.taxonomy.canonicalize(s) in theme_skills) * 2
                  + int(self.taxonomy.canonicalize(s) in job_skills)),
                s.lower(),
            )
        )
        prac.sort(
            key=lambda s: (
                -(int(self.taxonomy.canonicalize(s) in theme_skills) * 2
                  + int(self.taxonomy.canonicalize(s) in job_skills)),
                s.lower(),
            )
        )
        low_prof.sort(
            key=lambda item: (
                -(int(self.taxonomy.canonicalize(item[0]) in job_skills)),
                item[0].lower(),
            )
        )
        return prod, prac, low_prof

    def _bullet_relevance_score(
        self,
        bullet_text: str,
        job: NormalizedJob,
        positioning_focus: str,
    ) -> int:
        skills_in_bullet = set(self.taxonomy.extract_from_text(bullet_text))
        theme_skills = self._theme_skills_for(positioning_focus)
        job_skills = set(self.taxonomy.extract_from_job(job))
        score = sum(2 for s in skills_in_bullet if s in theme_skills)
        score += sum(2 for s in skills_in_bullet if s in job_skills)
        low = bullet_text.lower()
        for _name, _sk, kws in _POSITIONING_THEMES:
            if _name == positioning_focus:
                score += sum(1 for kw in kws if kw in low)
        return score

    def _render_skills_section(
        self,
        prod_skills: list[str],
        prac_skills: list[str],
        low_prof_skills: list[tuple[str, SkillProficiency]],
        *,
        extra_unverified: list[str] | None = None,
    ) -> list[str]:
        lines = ["## Skills"]
        if prod_skills:
            lines.append("### Production Skills")
            lines.append(f"- {', '.join(prod_skills)}")
        if prac_skills:
            lines.append("### Practical Skills")
            lines.append(f"- {', '.join(prac_skills)}")
        if low_prof_skills:
            lines.append("### Limited Exposure & Ongoing Learning")
            labeled: list[str] = []
            for name, prof in low_prof_skills:
                tag = (
                    "limited exposure"
                    if prof == SkillProficiency.LIMITED_EXPOSURE
                    else "learning"
                )
                labeled.append(f"{name} ({tag})")
            lines.append(f"- {', '.join(labeled)}")
        if extra_unverified:
            lines.append("### Additional Highlighted Skills")
            lines.append(f"- {', '.join(extra_unverified)}")
        return lines

    def _build_deterministic_resume(
        self,
        job: NormalizedJob,
        candidate: CandidateProfile,
        verified_facts: Sequence[VerifiedFact],
        *,
        positioning_type: Literal["primary", "alternative"],
        positioning_focus: str,
    ) -> GeneratedResumeDraft:
        (
            valid_facts,
            skill_facts,
            achievement_facts,
            employer_facts,
            role_facts,
            exp_summary_facts,
            profile_summary_facts,
            education_facts,
            award_facts,
        ) = self._collect_verified_fact_indexes(verified_facts)

        prod_skills, prac_skills, low_prof_skills = self._order_skills_by_relevance(
            candidate, job, positioning_focus
        )
        cited_ids: list[str] = []

        header_name = (
            "[CANDIDATE_NAME]"
            if candidate.full_name
            else (candidate.current_designation or "Candidate Profile")
        )
        lines: list[str] = [f"# {header_name}"]
        meta_parts = [f"**Positioning Focus:** {positioning_focus}"]
        if candidate.current_designation:
            meta_parts.append(f"**Current Role:** {_clean_inline(candidate.current_designation)}")
        if candidate.total_experience_years is not None:
            meta_parts.append(
                f"**Verified Experience:** {candidate.total_experience_years:g} years"
            )
        lines.append(" | ".join(meta_parts))
        lines.append("")

        # Summary section
        lines.append("## Summary")
        top_core = (prod_skills + prac_skills)[:5]
        desig = _clean_inline(candidate.current_designation or "Infrastructure & DevOps Engineer")
        if candidate.total_experience_years is not None:
            summary_line = (
                f"{desig} with {candidate.total_experience_years:g} years of verified experience, "
                f"focused on {positioning_focus} for {_clean_inline(job.title)}."
            )
        else:
            summary_line = (
                f"{desig} focused on {positioning_focus} for {_clean_inline(job.title)}."
            )
        if top_core:
            summary_line += f" Core verified strengths include {', '.join(top_core)}."
        lines.append(summary_line)
        lines.append("")
        cited_ids.extend(f.id for f in profile_summary_facts)

        # Skills section
        lines.extend(self._render_skills_section(prod_skills, prac_skills, low_prof_skills))
        lines.append("")
        for skill_name in [*prod_skills, *prac_skills, *(n for n, _p in low_prof_skills)]:
            sf = skill_facts.get(self.taxonomy.canonicalize(skill_name).lower()) or skill_facts.get(
                skill_name.lower()
            )
            if sf is not None:
                cited_ids.append(sf.id)

        # Experience section
        if candidate.experiences:
            lines.append("## Experience")
            for exp in candidate.experiences:
                end_label = (
                    "Present"
                    if (exp.is_current or not exp.end_date)
                    else exp.end_date.strip()
                )
                lines.append(
                    f"### {exp.title.strip()} — {exp.employer.strip()} "
                    f"({exp.start_date.strip()} – {end_label})"
                )
                emp_key = exp.employer.strip().lower()
                if emp_key in employer_facts:
                    cited_ids.append(employer_facts[emp_key])
                role_key = f"{emp_key}::{exp.title.strip().lower()}"
                if role_key in role_facts:
                    cited_ids.append(role_facts[role_key])
                elif emp_key in role_facts:
                    cited_ids.append(role_facts[emp_key])

                ordered_achievements = sorted(
                    [a.strip() for a in exp.verified_achievements if a.strip()],
                    key=lambda a: self._bullet_relevance_score(a, job, positioning_focus),
                    reverse=True,
                )
                for ach in ordered_achievements:
                    lines.append(f"- {ach}")
                    af = achievement_facts.get(ach)
                    if af is not None:
                        cited_ids.append(af.id)

                if not ordered_achievements and exp.summary.strip():
                    lines.append(f"- {exp.summary.strip()}")
                    for sf in exp_summary_facts.get(emp_key, []):
                        if sf.fact_text.strip() == exp.summary.strip():
                            cited_ids.append(sf.id)
                lines.append("")

        if education_facts:
            lines.append("## Education")
            for edu in education_facts:
                lines.append(f"- {edu.fact_text}")
                cited_ids.append(edu.id)
            lines.append("")

        if award_facts:
            lines.append("## Awards & Certifications")
            for award in award_facts:
                lines.append(f"- {award.fact_text}")
                cited_ids.append(award.id)
            lines.append("")

        if not cited_ids and valid_facts:
            cited_ids.append(valid_facts[0].id)

        cited_ids = _dedup_preserve(cited_ids)
        rendered_md = self._local_rehydrate_name("\n".join(lines).strip() + "\n", candidate)

        validation = validate_resume_claims(
            rendered_md,
            cited_ids,
            verified_facts,
            candidate,
            taxonomy=self.taxonomy,
        )
        return GeneratedResumeDraft(
            positioning_type=positioning_type,
            positioning_focus=positioning_focus,
            content_markdown=rendered_md,
            source_fact_ids=cited_ids,
            model_run_id=None,
            validation=validation,
        )

    def _build_anonymized_facts_payload(
        self,
        verified_facts: Sequence[VerifiedFact],
        candidate: CandidateProfile,
    ) -> list[dict[str, Any]]:
        payload: list[dict[str, Any]] = []
        for fact in verified_facts:
            if not fact.verified:
                continue
            redacted_text, _ = redact_contact_pii(fact.fact_text, full_name=candidate.full_name)
            entry: dict[str, Any] = {
                "id": fact.id,
                "category": fact.fact_category,
                "text": redacted_text,
                "proficiency": fact.proficiency.value if fact.proficiency else None,
                "verified": fact.verified,
            }
            if fact.metadata.get("employer"):
                redacted_emp, _ = redact_contact_pii(
                    str(fact.metadata["employer"]),
                    full_name=candidate.full_name,
                )
                entry["employer"] = redacted_emp
            if fact.metadata.get("title"):
                redacted_title, _ = redact_contact_pii(
                    str(fact.metadata["title"]),
                    full_name=candidate.full_name,
                )
                entry["title"] = redacted_title
            if fact.metadata.get("start_date"):
                entry["start_date"] = str(fact.metadata["start_date"])
            if fact.metadata.get("end_date"):
                entry["end_date"] = str(fact.metadata["end_date"])
            payload.append(entry)
        return payload

    def _render_ai_resume(
        self,
        job: NormalizedJob,
        candidate: CandidateProfile,
        verified_facts: Sequence[VerifiedFact],
        *,
        positioning_type: Literal["primary", "alternative"],
        positioning_focus: str,
        primary_positioning_focus: str | None,
    ) -> GeneratedResumeDraft:
        assert self.task_router is not None
        prompt_cfg = self._tailor_prompt if positioning_type == "primary" else self._alt_prompt
        prompt_version = str(prompt_cfg.get("prompt_version", "1.0.0"))

        sanitized_title, _ = sanitize_untrusted_jd(job.title)
        sanitized_company, _ = sanitize_untrusted_jd(job.company_name)
        sanitized_location, _ = sanitize_untrusted_jd(job.location or "unspecified")
        sanitized_desc, _ = sanitize_untrusted_jd(job.description)

        anonymized_candidate = build_anonymized_candidate_summary(candidate)
        facts_payload = self._build_anonymized_facts_payload(verified_facts, candidate)

        fmt_kwargs: dict[str, Any] = {
            "positioning_focus": positioning_focus,
            "anonymized_candidate_json": json.dumps(anonymized_candidate, indent=2),
            "verified_facts_json": json.dumps(facts_payload, indent=2),
            "job_title": sanitized_title,
            "company_name": sanitized_company,
            "location": sanitized_location,
            "work_mode": job.work_mode.value,
            "min_exp": job.min_experience_years,
            "max_exp": job.max_experience_years,
            "sanitized_description": sanitized_desc,
        }
        if positioning_type == "alternative":
            fmt_kwargs["primary_positioning_focus"] = primary_positioning_focus or "Primary Fit"

        user_content = str(prompt_cfg["user_prompt_template"]).format(**fmt_kwargs)
        response = self.task_router.execute(
            "resume_tailoring",
            [
                {"role": "system", "content": str(prompt_cfg["system_prompt"]).strip()},
                {"role": "user", "content": user_content},
            ],
            response_schema=ResumeTailoringAIOutput,
            context={
                "job_id": job.id,
                "candidate_id": candidate.id,
                "positioning_type": positioning_type,
                "prompt_version": prompt_version,
            },
        )
        ai_out = ResumeTailoringAIOutput.model_validate(response.content)
        model_run_id = _resolve_model_run_id(self.ai_run_repo, response.correlation_id)

        (
            _valid_facts,
            skill_facts,
            _ach_facts,
            employer_facts,
            role_facts,
            _exp_sum,
            profile_sum_facts,
            education_facts,
            award_facts,
        ) = self._collect_verified_fact_indexes(verified_facts)

        fact_by_id = {f.id: f for f in verified_facts}
        verified_skill_map = {
            self.taxonomy.canonicalize(s.name).lower(): s
            for s in candidate.skills
            if s.verified
        }
        for s in candidate.skills:
            if s.verified:
                verified_skill_map.setdefault(s.name.strip().lower(), s)

        effective_focus = _clean_inline(ai_out.positioning_focus) or positioning_focus
        if (
            positioning_type == "alternative"
            and primary_positioning_focus
            and effective_focus.lower() == primary_positioning_focus.lower()
        ):
            effective_focus = positioning_focus

        cited_ids: list[str] = [f.id for f in profile_sum_facts]
        uncited_bullet_issues: list[ValidationIssue] = []

        header_name = (
            "[CANDIDATE_NAME]"
            if candidate.full_name
            else (candidate.current_designation or "Candidate Profile")
        )
        lines: list[str] = [f"# {header_name}"]
        meta_parts = [f"**Positioning Focus:** {effective_focus}"]
        if candidate.current_designation:
            meta_parts.append(f"**Current Role:** {_clean_inline(candidate.current_designation)}")
        if candidate.total_experience_years is not None:
            meta_parts.append(
                f"**Verified Experience:** {candidate.total_experience_years:g} years"
            )
        lines.append(" | ".join(meta_parts))
        lines.append("")

        sanitized_ai_summary = _sanitize_ai_markdown_text(ai_out.summary)
        redacted_summary, _ = redact_contact_pii(
            sanitized_ai_summary, full_name=candidate.full_name
        )
        lines.append("## Summary")
        lines.append(redacted_summary)
        lines.append("")

        # Categorize AI-highlighted skills faithfully without inflating or masking unverified ones.
        prod_sk: list[str] = []
        prac_sk: list[str] = []
        low_sk: list[tuple[str, SkillProficiency]] = []
        unknown_sk: list[str] = []
        seen_sk: set[str] = set()
        for raw_sk in ai_out.skills_highlighted:
            cleaned_sk = _clean_inline(raw_sk)
            if not cleaned_sk:
                continue
            canon_sk = self.taxonomy.canonicalize(cleaned_sk)
            key = canon_sk.lower()
            if key in seen_sk or cleaned_sk.lower() in seen_sk:
                continue
            seen_sk.add(key)
            cand_sk = verified_skill_map.get(key) or verified_skill_map.get(cleaned_sk.lower())
            if cand_sk is None:
                unknown_sk.append(cleaned_sk)
                continue
            if cand_sk.proficiency == SkillProficiency.PRODUCTION:
                prod_sk.append(cand_sk.name)
            elif cand_sk.proficiency == SkillProficiency.PRACTICAL:
                prac_sk.append(cand_sk.name)
            else:
                low_sk.append((cand_sk.name, cand_sk.proficiency))
            sf = skill_facts.get(key) or skill_facts.get(cand_sk.name.lower())
            if sf is not None:
                cited_ids.append(sf.id)

        lines.extend(
            self._render_skills_section(
                prod_sk, prac_sk, low_sk, extra_unverified=unknown_sk or None
            )
        )
        lines.append("")

        # Group AI experience bullets under their exact verified role/employer header
        # so multiple roles at the same employer never duplicate bullets.
        bullets_by_exp_idx: dict[int, list[TailoredBulletAI]] = {}
        unmapped_bullets: list[TailoredBulletAI] = []
        exp_by_exact: dict[tuple[str, str, str], int] = {}
        exp_by_emp_title: dict[tuple[str, str], int] = {}
        exp_indices_by_emp: dict[str, list[int]] = {}
        for idx, exp in enumerate(candidate.experiences):
            emp_key = exp.employer.strip().lower()
            title_key = exp.title.strip().lower()
            start_key = exp.start_date.strip().lower()
            exp_by_exact.setdefault((emp_key, title_key, start_key), idx)
            exp_by_emp_title.setdefault((emp_key, title_key), idx)
            exp_indices_by_emp.setdefault(emp_key, []).append(idx)

        for bullet in ai_out.experience_bullets:
            bullet_citations = _dedup_preserve(bullet.source_fact_ids)
            if not bullet_citations:
                uncited_bullet_issues.append(
                    ValidationIssue(
                        code="non_empty_citations",
                        severity="error",
                        message="AI experience bullet omitted required source_fact_ids.",
                        claim_text=bullet.text,
                    )
                )
            else:
                cited_ids.extend(bullet_citations)

            assigned_idx: int | None = None
            for fid in bullet_citations:
                fact = fact_by_id.get(fid)
                if fact is None:
                    continue
                emp_meta = str(fact.metadata.get("employer") or "").strip().lower()
                title_meta = str(fact.metadata.get("title") or "").strip().lower()
                start_meta = str(fact.metadata.get("start_date") or "").strip().lower()
                if (emp_meta, title_meta, start_meta) in exp_by_exact:
                    assigned_idx = exp_by_exact[(emp_meta, title_meta, start_meta)]
                    break
                if (emp_meta, title_meta) in exp_by_emp_title:
                    assigned_idx = exp_by_emp_title[(emp_meta, title_meta)]
                    break
            if assigned_idx is None:
                for fid in bullet_citations:
                    fact = fact_by_id.get(fid)
                    if fact is None:
                        continue
                    emp_meta = str(fact.metadata.get("employer") or "").strip().lower()
                    if emp_meta in exp_indices_by_emp:
                        assigned_idx = exp_indices_by_emp[emp_meta][0]
                        break
            if assigned_idx is not None:
                bullets_by_exp_idx.setdefault(assigned_idx, []).append(bullet)
            else:
                unmapped_bullets.append(bullet)

        seen_rendered_bullets: set[str] = set()
        if candidate.experiences or unmapped_bullets:
            lines.append("## Experience")
            for idx, exp in enumerate(candidate.experiences):
                emp_key = exp.employer.strip().lower()
                emp_bullets = bullets_by_exp_idx.get(idx, [])
                if not emp_bullets and unmapped_bullets:
                    emp_bullets = unmapped_bullets
                    unmapped_bullets = []
                end_label = (
                    "Present"
                    if (exp.is_current or not exp.end_date)
                    else exp.end_date.strip()
                )
                lines.append(
                    f"### {exp.title.strip()} — {exp.employer.strip()} "
                    f"({exp.start_date.strip()} – {end_label})"
                )
                if emp_key in employer_facts:
                    cited_ids.append(employer_facts[emp_key])
                role_key = f"{emp_key}::{exp.title.strip().lower()}"
                if role_key in role_facts:
                    cited_ids.append(role_facts[role_key])
                elif emp_key in role_facts:
                    cited_ids.append(role_facts[emp_key])

                if emp_bullets:
                    for b in emp_bullets:
                        sanitized_bullet = _sanitize_ai_markdown_text(
                            b.text, strip_bullet_prefix=True
                        )
                        clean_b, _ = redact_contact_pii(
                            sanitized_bullet, full_name=candidate.full_name
                        )
                        norm_b = clean_b.strip().lower()
                        if norm_b and norm_b not in seen_rendered_bullets:
                            seen_rendered_bullets.add(norm_b)
                            lines.append(f"- {clean_b}")
                else:
                    for ach in exp.verified_achievements[:2]:
                        cleaned_ach = ach.strip()
                        norm_ach = cleaned_ach.lower()
                        if cleaned_ach and norm_ach not in seen_rendered_bullets:
                            seen_rendered_bullets.add(norm_ach)
                            lines.append(f"- {cleaned_ach}")
                            af = _ach_facts.get(cleaned_ach)
                            if af is not None:
                                cited_ids.append(af.id)
                lines.append("")

            for orphan in unmapped_bullets:
                sanitized_orphan = _sanitize_ai_markdown_text(
                    orphan.text, strip_bullet_prefix=True
                )
                clean_b, _ = redact_contact_pii(sanitized_orphan, full_name=candidate.full_name)
                norm_b = clean_b.strip().lower()
                if norm_b and norm_b not in seen_rendered_bullets:
                    seen_rendered_bullets.add(norm_b)
                    lines.append(f"- {clean_b}")

        if education_facts:
            lines.append("## Education")
            for edu in education_facts:
                lines.append(f"- {edu.fact_text}")
                cited_ids.append(edu.id)
            lines.append("")

        if award_facts:
            lines.append("## Awards & Certifications")
            for award in award_facts:
                lines.append(f"- {award.fact_text}")
                cited_ids.append(award.id)
            lines.append("")

        cited_ids = _dedup_preserve(cited_ids)
        rendered_md = self._local_rehydrate_name("\n".join(lines).strip() + "\n", candidate)

        validation = validate_resume_claims(
            rendered_md,
            cited_ids,
            verified_facts,
            candidate,
            taxonomy=self.taxonomy,
        )
        if uncited_bullet_issues:
            validation = validation.model_copy(
                update={
                    "passed": False,
                    "issues": [*validation.issues, *uncited_bullet_issues],
                }
            )

        try:
            validation = validate_resume_with_ai(
                self.task_router,
                rendered_md,
                verified_facts,
                candidate,
                validation,
                ai_run_repo=self.ai_run_repo,
                prompts_dir=self.prompts_dir,
                job_id=job.id,
            )
        except (AllProvidersFailedError, AIProviderError) as exc:
            logger.warning(
                "AI factual validation failed for job %s (%s); preserving deterministic check.",
                job.id,
                type(exc).__name__,
            )
            validation = validation.model_copy(
                update={
                    "issues": [
                        *validation.issues,
                        ValidationIssue(
                            code="ai_validation_unavailable",
                            severity="warning",
                            message=(
                                f"AI factual auditor unavailable ({type(exc).__name__}); "
                                "deterministic validation preserved."
                            ),
                        ),
                    ]
                }
            )

        return GeneratedResumeDraft(
            positioning_type=positioning_type,
            positioning_focus=effective_focus,
            content_markdown=rendered_md,
            source_fact_ids=cited_ids,
            model_run_id=model_run_id,
            validation=validation,
        )

    def generate_resume(
        self,
        job: NormalizedJob,
        candidate: CandidateProfile,
        verified_facts: Sequence[VerifiedFact],
        *,
        positioning_type: Literal["primary", "alternative"] = "primary",
        positioning_focus: str | None = None,
        use_ai: bool = False,
    ) -> GeneratedResumeDraft:
        """Generate a primary or alternative tailored resume with mandatory validation."""
        primary_angle, alt_angle = self.select_positioning_angles(job, candidate)
        chosen_focus = positioning_focus or (
            primary_angle if positioning_type == "primary" else alt_angle
        )

        if use_ai and self.task_router is not None:
            try:
                return self._render_ai_resume(
                    job,
                    candidate,
                    verified_facts,
                    positioning_type=positioning_type,
                    positioning_focus=chosen_focus,
                    primary_positioning_focus=primary_angle,
                )
            except (AllProvidersFailedError, AIProviderError) as exc:
                logger.warning(
                    "AI resume tailoring failed for job %s (%s); "
                    "falling back to deterministic draft.",
                    job.id,
                    type(exc).__name__,
                )
                draft = self._build_deterministic_resume(
                    job,
                    candidate,
                    verified_facts,
                    positioning_type=positioning_type,
                    positioning_focus=chosen_focus,
                )
                updated_val = draft.validation.model_copy(
                    update={
                        "issues": [
                            *draft.validation.issues,
                            ValidationIssue(
                                code="ai_tailoring_fallback",
                                severity="warning",
                                message=(
                                    f"AI resume tailoring unavailable ({type(exc).__name__}); "
                                    "used deterministic grounded resume."
                                ),
                            ),
                        ]
                    }
                )
                return draft.model_copy(update={"validation": updated_val})

        return self._build_deterministic_resume(
            job,
            candidate,
            verified_facts,
            positioning_type=positioning_type,
            positioning_focus=chosen_focus,
        )

    def generate_cover_letter(
        self,
        job: NormalizedJob,
        candidate: CandidateProfile,
        verified_facts: Sequence[VerifiedFact],
        *,
        positioning_focus: str,
        use_ai: bool = False,
    ) -> tuple[str, list[str], str | None]:
        """Generate and validate a concise, grounded supporting cover letter."""
        if use_ai and self.task_router is not None:
            try:
                text, cited_ids, model_run_id = self._generate_ai_cover_letter(
                    job, candidate, verified_facts, positioning_focus=positioning_focus
                )
                self.last_cover_letter_validation = validate_cover_letter_claims(
                    text,
                    cited_ids,
                    verified_facts,
                    candidate,
                    taxonomy=self.taxonomy,
                )
                return (text, cited_ids, model_run_id)
            except (AllProvidersFailedError, AIProviderError) as exc:
                logger.warning(
                    "AI cover letter failed for job %s (%s); falling back to deterministic letter.",
                    job.id,
                    type(exc).__name__,
                )

        text, cited_ids, model_run_id = self._generate_deterministic_cover_letter(
            job, candidate, verified_facts, positioning_focus=positioning_focus
        )
        self.last_cover_letter_validation = validate_cover_letter_claims(
            text,
            cited_ids,
            verified_facts,
            candidate,
            taxonomy=self.taxonomy,
        )
        return (text, cited_ids, model_run_id)

    def _generate_deterministic_cover_letter(
        self,
        job: NormalizedJob,
        candidate: CandidateProfile,
        verified_facts: Sequence[VerifiedFact],
        *,
        positioning_focus: str,
    ) -> tuple[str, list[str], str | None]:
        (
            valid_facts,
            skill_facts,
            achievement_facts,
            _emp_facts,
            role_facts,
            _exp_sum,
            profile_sum_facts,
            _edu_facts,
            _award_facts,
        ) = self._collect_verified_fact_indexes(verified_facts)

        prod_skills, prac_skills, low_prof_skills = self._order_skills_by_relevance(
            candidate, job, positioning_focus
        )
        job_skills = set(self.taxonomy.extract_from_job(job))
        cited_ids: list[str] = [f.id for f in profile_sum_facts]

        core_matches = [
            s for s in [*prod_skills, *prac_skills] if self.taxonomy.canonicalize(s) in job_skills
        ]
        highlight_skills = core_matches[:4] if core_matches else [*prod_skills, *prac_skills][:4]
        for s in highlight_skills:
            canon_key = self.taxonomy.canonicalize(s).lower()
            sf = skill_facts.get(canon_key) or skill_facts.get(s.lower())
            if sf is not None:
                cited_ids.append(sf.id)

        top_achievements: list[str] = []
        for exp in candidate.experiences:
            emp_key = exp.employer.strip().lower()
            if emp_key in role_facts:
                cited_ids.append(role_facts[emp_key])
            for ach in exp.verified_achievements:
                if ach.strip():
                    top_achievements.append(ach.strip())
        top_achievements.sort(
            key=lambda a: self._bullet_relevance_score(a, job, positioning_focus),
            reverse=True,
        )
        selected_achs = top_achievements[:2]
        for ach in selected_achs:
            if ach in achievement_facts:
                cited_ids.append(achievement_facts[ach].id)

        low_relevant = [
            (name, prof)
            for name, prof in low_prof_skills
            if self.taxonomy.canonicalize(name) in job_skills
        ]
        for name, _prof in low_relevant:
            sf = skill_facts.get(self.taxonomy.canonicalize(name).lower()) or skill_facts.get(
                name.lower()
            )
            if sf is not None:
                cited_ids.append(sf.id)

        exp_phrase = (
            f"{candidate.total_experience_years:g} years of experience"
            if candidate.total_experience_years is not None
            else "hands-on engineering experience"
        )
        role_label = _clean_inline(candidate.current_designation or "DevOps / Cloud Engineer")
        skills_clause = (
            f" across {', '.join(highlight_skills)}" if highlight_skills else ""
        )

        paragraphs = [
            f"Dear Hiring Team at {_clean_inline(job.company_name)},",
            (
                f"I am applying for the {_clean_inline(job.title)} role with a focus on "
                f"{positioning_focus}. As a {role_label} with {exp_phrase}{skills_clause}, "
                "my background aligns well with your core infrastructure and delivery needs."
            ),
        ]
        if selected_achs:
            paragraphs.append(
                "Key verified outcomes from my experience include: "
                + "; ".join(ach.rstrip(".") for ach in selected_achs)
                + "."
            )
        if low_relevant:
            honest_parts: list[str] = []
            for name, prof in low_relevant:
                tag = (
                    "limited exposure"
                    if prof == SkillProficiency.LIMITED_EXPOSURE
                    else "currently learning"
                )
                honest_parts.append(f"{name} ({tag})")
            honest_list = ", ".join(honest_parts)
            paragraphs.append(
                f"For transparency, my current experience with {honest_list} represents "
                "familiarity and ongoing learning rather than primary production ownership."
            )
        paragraphs.append("Sincerely,\n[CANDIDATE_NAME]")

        if not cited_ids and valid_facts:
            cited_ids.append(valid_facts[0].id)
        cited_ids = _dedup_preserve(cited_ids)

        text = "\n\n".join(paragraphs)
        if candidate.full_name:
            text = self._local_rehydrate_name(text, candidate)
        else:
            text = text.replace("[CANDIDATE_NAME]", role_label)
        return (text, cited_ids, None)

    def _generate_ai_cover_letter(
        self,
        job: NormalizedJob,
        candidate: CandidateProfile,
        verified_facts: Sequence[VerifiedFact],
        *,
        positioning_focus: str,
    ) -> tuple[str, list[str], str | None]:
        assert self.task_router is not None
        prompt_cfg = self._cover_letter_prompt
        prompt_version = str(prompt_cfg.get("prompt_version", "1.0.0"))

        sanitized_title, _ = sanitize_untrusted_jd(job.title)
        sanitized_company, _ = sanitize_untrusted_jd(job.company_name)
        sanitized_location, _ = sanitize_untrusted_jd(job.location or "unspecified")
        sanitized_desc, _ = sanitize_untrusted_jd(job.description)

        anonymized_candidate = build_anonymized_candidate_summary(candidate)
        facts_payload = self._build_anonymized_facts_payload(verified_facts, candidate)

        task_name = (
            "cover_letter"
            if "cover_letter" in self.task_router.routing_config.tasks
            else "resume_tailoring"
        )
        response = self.task_router.execute(
            task_name,
            [
                {"role": "system", "content": str(prompt_cfg["system_prompt"]).strip()},
                {
                    "role": "user",
                    "content": str(prompt_cfg["user_prompt_template"]).format(
                        positioning_focus=positioning_focus,
                        anonymized_candidate_json=json.dumps(anonymized_candidate, indent=2),
                        verified_facts_json=json.dumps(facts_payload, indent=2),
                        job_title=sanitized_title,
                        company_name=sanitized_company,
                        location=sanitized_location,
                        work_mode=job.work_mode.value,
                        sanitized_description=sanitized_desc,
                    ),
                },
            ],
            response_schema=CoverLetterAIOutput,
            context={
                "job_id": job.id,
                "candidate_id": candidate.id,
                "artifact_type": "cover_letter",
                "prompt_version": prompt_version,
            },
        )
        ai_out = CoverLetterAIOutput.model_validate(response.content)
        model_run_id = _resolve_model_run_id(self.ai_run_repo, response.correlation_id)

        cited_ids = _dedup_preserve([str(fid).strip() for fid in ai_out.source_fact_ids])

        if not ai_out.cover_letter_text.strip():
            return self._generate_deterministic_cover_letter(
                job, candidate, verified_facts, positioning_focus=positioning_focus
            )

        redacted_text, _ = redact_contact_pii(
            ai_out.cover_letter_text.strip(),
            full_name=candidate.full_name,
        )
        if candidate.full_name:
            final_text = self._local_rehydrate_name(redacted_text, candidate)
        else:
            final_text = redacted_text.replace(
                "[CANDIDATE_NAME]",
                _clean_inline(candidate.current_designation or "Candidate"),
            )
        return (final_text, cited_ids, model_run_id)
