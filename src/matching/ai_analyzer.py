"""Optional AI qualitative skill extraction and job-match refinement via TaskRouter."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ai.router import TaskRouter
from core.config import load_yaml_config
from core.contracts import CandidateProfile, NormalizedJob
from database.repositories.ai_runs import AIRunRepository
from matching.config import ScoringConfig
from matching.filters import detect_prompt_injection_signals
from matching.scoring import (
    EvaluationBundle,
    build_structured_explanation,
    determine_recommendation_label,
)
from matching.taxonomy import SkillTaxonomy

_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TAG_BREAKOUT_RE = re.compile(
    r"</?\s*(?P<tag>untrusted_job_description|untrusted_job_metadata|"
    r"system|assistant|developer)\b(?:[^>\n]{0,80}>)?",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?:\+?\d[\d\s\-()]{7,}\d)")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)


class SkillExtractionAIOutput(BaseModel):
    """Expected JSON schema returned by the skill_extraction prompt."""

    extracted_skills: list[str] = Field(default_factory=list)
    implicit_seniority: str | None = None
    uncertain_requirements: list[str] = Field(default_factory=list)


class JobMatchingAIOutput(BaseModel):
    """Expected JSON schema returned by the job_matching prompt."""

    score_delta: float = Field(default=0.0, allow_inf_nan=False)
    match_reasons: list[str] = Field(default_factory=list)
    transferable_notes: list[str] = Field(default_factory=list)
    missing_risks: list[str] = Field(default_factory=list)
    uncertain_items: list[str] = Field(default_factory=list)
    recommendation_note: str = ""


def _scrub_pii_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", value)
    cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _URL_RE.sub("[REDACTED_URL]", cleaned)
    return cleaned


def sanitize_untrusted_jd(text: str) -> tuple[str, list[str]]:
    """Strip control chars, neutralize XML tag breakouts, and detect injection signals."""
    if not text:
        return ("", [])
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    signals = detect_prompt_injection_signals(normalized)
    cleaned = _CTRL_CHARS_RE.sub("", normalized)
    cleaned = _TAG_BREAKOUT_RE.sub(
        lambda m: f"[TAG_ESCAPED:{m.group('tag').lower()}]",
        cleaned,
    )
    return (cleaned, signals)


def build_anonymized_candidate_summary(candidate: CandidateProfile) -> dict[str, Any]:
    """Build a PII-free candidate summary excluding full_name, employers, and skill notes."""
    return {
        "current_designation": _scrub_pii_text(candidate.current_designation),
        "total_experience_years": candidate.total_experience_years,
        "notice_period_days": candidate.notice_period_days,
        "target_roles": [_scrub_pii_text(r) or "" for r in candidate.target_roles],
        "preferred_locations": list(candidate.preferred_locations),
        "work_mode_preferences": [mode.value for mode in candidate.work_mode_preferences],
        "min_compensation_inr_lpa": candidate.min_compensation_inr_lpa,
        "skills": [
            {
                "name": skill.name,
                "proficiency": skill.proficiency.value,
                "years_used": skill.years_used,
                "verified": skill.verified,
            }
            for skill in candidate.skills
        ],
    }


def _resolve_prompts_dir(prompts_dir: Path | None) -> Path:
    if prompts_dir is not None:
        return prompts_dir
    cwd_prompts = Path("config/prompts")
    if cwd_prompts.exists():
        return cwd_prompts
    return Path(__file__).resolve().parents[2] / "config" / "prompts"


def _dedup_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        stripped = item.strip()
        if stripped and stripped not in seen:
            seen.add(stripped)
            out.append(stripped)
    return out


def _clean_llm_text(value: str) -> str:
    """Strip ASCII control chars and normalize newlines from untrusted/LLM free text."""
    normalized = value.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return _CTRL_CHARS_RE.sub("", normalized).strip()


class AIJobAnalyzer:
    """Runs bounded, injection-hardened LLM skill extraction and qualitative match analysis."""

    def __init__(
        self,
        task_router: TaskRouter,
        taxonomy: SkillTaxonomy,
        *,
        scoring_config: ScoringConfig,
        ai_run_repo: AIRunRepository | None = None,
        prompts_dir: Path | None = None,
    ) -> None:
        self.task_router = task_router
        self.taxonomy = taxonomy
        self.scoring_config = scoring_config
        self.ai_run_repo = ai_run_repo
        self.prompts_dir = _resolve_prompts_dir(prompts_dir)

        self._skill_prompt = load_yaml_config(self.prompts_dir / "skill_extraction.yaml")
        self._match_prompt = load_yaml_config(self.prompts_dir / "job_matching.yaml")

    def _resolve_model_run_id(self, correlation_id: str) -> str:
        if self.ai_run_repo is None:
            return correlation_id
        runs = self.ai_run_repo.get_runs_by_correlation(correlation_id)
        if not runs:
            return correlation_id
        successful = [r for r in runs if r.get("status") in ("success", "fallback_success")]
        chosen = successful[-1] if successful else runs[-1]
        return str(chosen["id"])

    def extract_skills(self, job: NormalizedJob) -> tuple[list[str], str | None]:
        """Extract JD skills via TaskRouter and ground them strictly against SkillTaxonomy."""
        sanitized_title, _ = sanitize_untrusted_jd(job.title)
        sanitized_desc, _ = sanitize_untrusted_jd(job.description)
        prompt_version = str(self._skill_prompt.get("prompt_version", "1.0.0"))

        system_prompt = str(self._skill_prompt["system_prompt"]).strip()
        user_template = str(self._skill_prompt["user_prompt_template"])
        user_prompt = user_template.format(
            job_title=sanitized_title,
            taxonomy_skills=", ".join(self.taxonomy.canonical_skills),
            sanitized_description=sanitized_desc,
        )

        response = self.task_router.execute(
            "skill_extraction",
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_schema=SkillExtractionAIOutput,
            context={"job_id": job.id, "prompt_version": prompt_version},
        )
        parsed = SkillExtractionAIOutput.model_validate(response.content)

        combined_text = f"{sanitized_title}\n{sanitized_desc}"
        grounded: list[str] = []
        seen: set[str] = set()
        for raw_skill in parsed.extracted_skills:
            canon = self.taxonomy.canonicalize(raw_skill)
            if not canon or canon in seen:
                continue
            if self.taxonomy.is_skill_evidenced_in_text(canon, combined_text):
                seen.add(canon)
                grounded.append(canon)

        seniority = (
            _clean_llm_text(parsed.implicit_seniority)
            if parsed.implicit_seniority
            and _clean_llm_text(parsed.implicit_seniority).lower() != "null"
            else None
        )
        return (grounded, seniority or None)

    def analyze_match(
        self,
        job: NormalizedJob,
        candidate: CandidateProfile,
        base_bundle: EvaluationBundle,
    ) -> EvaluationBundle:
        """Refine qualitative insights via TaskRouter while enforcing deterministic invariants."""
        sanitized_title, title_signals = sanitize_untrusted_jd(job.title)
        sanitized_company, company_signals = sanitize_untrusted_jd(job.company_name)
        sanitized_location, loc_signals = sanitize_untrusted_jd(job.location or "unspecified")
        sanitized_desc, desc_signals = sanitize_untrusted_jd(job.description)
        injection_signals = _dedup_preserve(
            title_signals + company_signals + loc_signals + desc_signals
        )

        prompt_version = str(self._match_prompt.get("prompt_version", "1.0.0"))
        max_adj = self.scoring_config.ai_analysis.max_ai_score_adjustment

        anonymized_candidate = build_anonymized_candidate_summary(candidate)
        hard_blockers_payload = [b.model_dump() for b in base_bundle.hard_blockers]
        warnings_payload = [w.model_dump() for w in base_bundle.warnings]
        skill_breakdown_payload = [
            {
                "skill_name": s.skill_name,
                "match_status": s.match_status,
                "candidate_proficiency": (
                    s.candidate_proficiency.value if s.candidate_proficiency else None
                ),
                "weight": s.weight,
            }
            for s in base_bundle.skill_matches
        ]

        system_prompt = str(self._match_prompt["system_prompt"]).strip()
        user_template = str(self._match_prompt["user_prompt_template"])
        user_prompt = user_template.format(
            anonymized_candidate_json=json.dumps(anonymized_candidate, indent=2),
            base_score=base_bundle.result.overall_score,
            scoring_version=base_bundle.result.scoring_version,
            hard_blockers_json=json.dumps(hard_blockers_payload),
            warnings_json=json.dumps(warnings_payload),
            skill_breakdown_json=json.dumps(skill_breakdown_payload),
            max_ai_score_adjustment=max_adj,
            job_title=sanitized_title,
            company_name=sanitized_company,
            location=sanitized_location,
            work_mode=job.work_mode.value,
            min_exp=job.min_experience_years,
            max_exp=job.max_experience_years,
            salary_min=job.salary_min_inr_lpa,
            salary_max=job.salary_max_inr_lpa,
            sanitized_description=sanitized_desc,
        )

        response = self.task_router.execute(
            "job_matching",
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_schema=JobMatchingAIOutput,
            context={"job_id": job.id, "prompt_version": prompt_version},
        )
        ai_out = JobMatchingAIOutput.model_validate(response.content)
        model_run_id = self._resolve_model_run_id(response.correlation_id)

        raw_delta = float(ai_out.score_delta)
        clamped_delta = (
            0.0 if not math.isfinite(raw_delta) else max(-max_adj, min(max_adj, raw_delta))
        )
        new_score = round(
            min(100.0, max(0.0, base_bundle.result.overall_score + clamped_delta)),
            2,
        )

        # Invariant: AI can NEVER override a deterministic hard blocker or set should_apply=True.
        has_hard_blockers = bool(base_bundle.hard_blockers)
        should_apply = (not has_hard_blockers) and (
            new_score >= self.scoring_config.thresholds.min_apply_score
        )
        recommendation = determine_recommendation_label(
            new_score,
            base_bundle.hard_blockers,
            base_bundle.warnings,
            self.scoring_config,
        )

        clean_reasons = _dedup_preserve([_clean_llm_text(r) for r in ai_out.match_reasons])
        clean_transferable = _dedup_preserve(
            [_clean_llm_text(t) for t in ai_out.transferable_notes]
        )
        clean_risks = _dedup_preserve([_clean_llm_text(r) for r in ai_out.missing_risks])
        clean_uncertain_ai = _dedup_preserve([_clean_llm_text(u) for u in ai_out.uncertain_items])
        clean_rec_note = _clean_llm_text(ai_out.recommendation_note)

        merged_uncertain = list(base_bundle.result.uncertain_items)
        merged_uncertain.extend(clean_uncertain_ai)
        if injection_signals:
            merged_uncertain.append(
                f"Sanitized untrusted JD prompt-injection markers ({', '.join(injection_signals)})."
            )
        merged_uncertain = _dedup_preserve(merged_uncertain)

        base_explanation = build_structured_explanation(
            job=job,
            candidate=candidate,
            overall_score=new_score,
            should_apply=should_apply,
            recommendation=recommendation,
            dimensions=base_bundle.dimensions,
            skill_matches=base_bundle.skill_matches,
            hard_blockers=base_bundle.hard_blockers,
            warnings=base_bundle.warnings,
            uncertain_items=merged_uncertain,
        )

        ai_lines = [
            "",
            "AI Qualitative Analysis:",
            f"- model_run_id: {model_run_id}",
            f"- applied_score_delta: {clamped_delta:+.2f} "
            f"(base={base_bundle.result.overall_score:.2f} -> final={new_score:.2f})",
        ]
        if clean_reasons:
            ai_lines.append(f"- match_reasons: {'; '.join(clean_reasons)}")
        if clean_transferable:
            ai_lines.append(f"- transferable_notes: {'; '.join(clean_transferable)}")
        if clean_risks:
            ai_lines.append(f"- missing_risks: {'; '.join(clean_risks)}")
        if clean_rec_note:
            ai_lines.append(f"- recommendation_note: {clean_rec_note}")

        updated_result = base_bundle.result.model_copy(
            update={
                "overall_score": new_score,
                "should_apply": should_apply,
                "uncertain_items": merged_uncertain,
                "explanation": f"{base_explanation}\n" + "\n".join(ai_lines),
                "model_run_id": model_run_id,
            }
        )

        return EvaluationBundle(
            result=updated_result,
            dimensions=base_bundle.dimensions,
            skill_matches=list(base_bundle.skill_matches),
            hard_blockers=list(base_bundle.hard_blockers),
            warnings=list(base_bundle.warnings),
        )
