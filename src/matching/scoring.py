"""Deterministic 7-dimension job scoring, recommendation logic, and explanation builder."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from pydantic import BaseModel

from core.contracts import (
    CandidateProfile,
    JobEvaluationResult,
    NormalizedJob,
    SkillProficiency,
    WorkMode,
)
from matching.config import ScoringConfig
from matching.filters import (
    MismatchFlag,
    evaluate_hard_filters,
    extract_canonical_cities,
    infer_title_seniority,
)
from matching.taxonomy import SkillMatchDetail, SkillTaxonomy
from normalisation.normalizer import parse_utc_timestamp

_SENIORITY_NOISE_RE = re.compile(
    r"\b(?:senior|sr\.?|lead|tech\s+lead|team\s+lead|staff|principal|"
    r"junior|jr\.?|associate|entry[-\s]?level|iii|ii|i)\b",
    re.IGNORECASE,
)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9+/#]+")
_GENERIC_ROLE_WORDS = frozenset({"engineer", "developer", "specialist", "architect", "manager"})

_ROLE_FAMILIES: dict[str, tuple[str, ...]] = {
    "devops": ("devops", "devsecops", "ci/cd", "cicd", "release", "build"),
    "sre": ("sre", "site reliability", "reliability", "production engineer"),
    "platform": ("platform", "kubernetes", "infrastructure", "idp"),
    "cloud": ("cloud", "cloudops", "sysops", "systems"),
}


class DimensionScores(BaseModel):
    """Per-dimension deterministic scores on a 0..100 scale."""

    skill_alignment: float
    experience_alignment: float
    role_relevance: float
    seniority_alignment: float
    location_work_mode_fit: float
    compensation_fit: float
    freshness: float


class EvaluationBundle(BaseModel):
    """Full evaluation output bundling JobEvaluationResult with breakdowns and flags."""

    result: JobEvaluationResult
    dimensions: DimensionScores
    skill_matches: list[SkillMatchDetail]
    hard_blockers: list[MismatchFlag]
    warnings: list[MismatchFlag]


def _normalize_role_phrase(text: str) -> str:
    stripped = _SENIORITY_NOISE_RE.sub(" ", text.lower())
    cleaned = _NON_ALNUM_RE.sub(" ", stripped).strip()
    return re.sub(r"\s+", " ", cleaned)


def _role_families_for(text: str) -> set[str]:
    low = text.lower()
    families: set[str] = set()
    for family, keywords in _ROLE_FAMILIES.items():
        if any(kw in low for kw in keywords):
            families.add(family)
    return families


def _score_skills(
    skill_matches: list[SkillMatchDetail],
    uncertain: list[str],
) -> float:
    if not skill_matches:
        uncertain.append(
            "No technical skills extracted from job listing; skill alignment scored neutrally."
        )
        return 50.0
    avg_weight = sum(item.weight for item in skill_matches) / len(skill_matches)
    return round(min(100.0, max(0.0, avg_weight * 100.0)), 2)


def _score_experience(job: NormalizedJob, candidate: CandidateProfile) -> float:
    cand_yrs = candidate.total_experience_years
    min_exp = job.min_experience_years
    max_exp = job.max_experience_years

    if cand_yrs is None or min_exp is None:
        return 60.0

    if max_exp is not None and min_exp <= cand_yrs <= max_exp:
        return 100.0

    if max_exp is None and cand_yrs >= min_exp:
        over = cand_yrs - min_exp
        if over <= 4.0:
            return 100.0
        return round(max(65.0, 100.0 - (over - 4.0) * 5.0), 2)

    if cand_yrs < min_exp:
        gap = min_exp - cand_yrs
        if gap <= 1.0:
            return round(85.0 - gap * 15.0, 2)
        if gap <= 3.0:
            return round(max(20.0, 70.0 - (gap - 1.0) * 20.0), 2)
        return round(max(0.0, 30.0 - (gap - 3.0) * 10.0), 2)

    assert max_exp is not None
    over_max = cand_yrs - max_exp
    if over_max <= 2.0:
        return 90.0
    if over_max <= 4.0:
        return 75.0
    return round(max(40.0, 75.0 - (over_max - 4.0) * 8.0), 2)


def _score_role_relevance(
    job: NormalizedJob,
    candidate: CandidateProfile,
    hard_blockers: list[MismatchFlag],
    uncertain: list[str],
) -> float:
    if any(b.code == "excluded_title_niche" for b in hard_blockers):
        return 0.0

    targets = [t for t in candidate.target_roles if t.strip()]
    if not targets and candidate.current_designation and candidate.current_designation.strip():
        targets = [candidate.current_designation.strip()]
    if not targets:
        uncertain.append("Candidate target_roles unspecified; role relevance scored neutrally.")
        return 50.0

    job_norm = _normalize_role_phrase(job.title)
    job_tokens = {tok for tok in job_norm.split() if tok not in _GENERIC_ROLE_WORDS}
    job_families = _role_families_for(job.title)

    best = 0.0
    for target in targets:
        target_norm = _normalize_role_phrase(target)
        if not target_norm:
            continue
        if job_norm == target_norm:
            return 100.0
        if target_norm in job_norm:
            best = max(best, 95.0)
            continue

        target_tokens = {tok for tok in target_norm.split() if tok not in _GENERIC_ROLE_WORDS}
        target_families = _role_families_for(target)

        if target_tokens and job_tokens:
            overlap = len(target_tokens & job_tokens) / len(target_tokens)
            if overlap > 0:
                best = max(best, round(65.0 + 30.0 * overlap, 2))

        if job_families and target_families:
            if job_families & target_families:
                best = max(best, 88.0)
            else:
                best = max(best, 72.0)

    if best > 0.0:
        return best

    if job_families:
        return 70.0
    if _role_families_for(job.description):
        return 35.0
    return 15.0


def _score_seniority(job: NormalizedJob, candidate: CandidateProfile) -> float:
    cand_yrs = candidate.total_experience_years
    if cand_yrs is None:
        return 60.0

    tier = infer_title_seniority(job.title)
    if tier == "intern":
        return 90.0 if cand_yrs <= 1.5 else 10.0
    if tier == "junior":
        if cand_yrs <= 3.0:
            return 100.0
        if cand_yrs <= 5.0:
            return 70.0
        return 40.0
    if tier == "mid":
        if 1.5 <= cand_yrs <= 6.5:
            return 100.0
        if cand_yrs < 1.5:
            return 70.0
        if cand_yrs <= 9.0:
            return 75.0
        return 55.0
    if tier == "senior":
        if 3.5 <= cand_yrs <= 9.0:
            return 100.0
        if 2.5 <= cand_yrs < 3.5:
            return 65.0
        if cand_yrs < 2.5:
            return 30.0
        return 80.0
    if tier == "lead":
        if cand_yrs >= 6.0:
            return 95.0
        if cand_yrs >= 4.0:
            return 25.0
        return 10.0

    # staff_principal_management
    if cand_yrs >= 8.0:
        return 100.0
    if cand_yrs >= 6.0:
        return 75.0
    if cand_yrs >= 3.0:
        return 15.0
    return 0.0


def _score_location_work_mode(
    job: NormalizedJob,
    candidate: CandidateProfile,
    hard_blockers: list[MismatchFlag],
    warnings: list[MismatchFlag],
) -> float:
    if any(b.code == "non_india_location_lock" for b in hard_blockers):
        return 0.0

    # Work mode component
    prefs = candidate.work_mode_preferences
    if not prefs:
        mode_score = 75.0
    elif job.work_mode in prefs:
        mode_score = 100.0
    elif job.work_mode == WorkMode.UNSPECIFIED:
        mode_score = 65.0
    elif job.work_mode == WorkMode.HYBRID and WorkMode.REMOTE in prefs:
        mode_score = 60.0
    elif job.work_mode == WorkMode.ONSITE and WorkMode.REMOTE in prefs:
        mode_score = 30.0
    else:
        mode_score = 45.0

    # City / relocation component
    cand_cities: list[str] = []
    for loc in candidate.preferred_locations:
        cand_cities.extend(extract_canonical_cities(loc))
    cand_city_set = {c.lower() for c in cand_cities}
    job_cities = extract_canonical_cities(job.location)

    if job.work_mode == WorkMode.REMOTE:
        city_score = 100.0
    elif not candidate.preferred_locations:
        city_score = 75.0
    elif not job_cities:
        city_score = 65.0
    elif any(c.lower() in cand_city_set for c in job_cities):
        city_score = 100.0
    elif candidate.relocation_willing is True:
        city_score = 60.0
    elif candidate.relocation_willing is None:
        city_score = 35.0
    else:
        city_score = 0.0

    combined = round(0.55 * city_score + 0.45 * mode_score, 2)
    if any(w.code == "conflicting_location_info" for w in warnings):
        combined = min(combined, 50.0)
    return combined


def _score_compensation(
    job: NormalizedJob,
    candidate: CandidateProfile,
    config: ScoringConfig,
) -> float:
    if job.salary_min_inr_lpa is None and job.salary_max_inr_lpa is None:
        # Undisclosed salary is never penalized with 0.
        return 60.0

    cand_min = candidate.min_compensation_inr_lpa
    if cand_min is None:
        return 75.0

    offer_high = (
        job.salary_max_inr_lpa if job.salary_max_inr_lpa is not None else job.salary_min_inr_lpa
    )
    offer_low = job.salary_min_inr_lpa if job.salary_min_inr_lpa is not None else offer_high
    assert offer_high is not None and offer_low is not None

    if offer_low >= cand_min:
        return 100.0
    if offer_high >= cand_min:
        mid = (offer_low + offer_high) / 2.0
        return 85.0 if mid >= cand_min else 78.0

    ratio = offer_high / cand_min if cand_min > 0 else 1.0
    floor_ratio = config.hard_filters.min_compensation_ratio
    if ratio >= floor_ratio:
        span = max(1e-6, 1.0 - floor_ratio)
        return round(55.0 + ((ratio - floor_ratio) / span) * 20.0, 2)

    return round(max(0.0, (ratio / max(1e-6, floor_ratio)) * 35.0), 2)


def _score_freshness(
    job: NormalizedJob,
    config: ScoringConfig,
    ref_dt: datetime,
) -> float:
    if not job.published_at_utc:
        return 55.0
    parsed = parse_utc_timestamp(job.published_at_utc)
    if parsed is None:
        return 30.0
    pub_dt = datetime.fromisoformat(parsed[:-1] + "+00:00")
    age_hours = max(0.0, (ref_dt - pub_dt).total_seconds() / 3600.0)

    fresh_h = config.thresholds.max_age_hours_fresh
    valid_h = config.thresholds.max_age_hours_valid
    if age_hours <= fresh_h:
        return 100.0
    if age_hours <= valid_h:
        span = max(1.0, valid_h - fresh_h)
        progress = (age_hours - fresh_h) / span
        return round(100.0 - progress * 75.0, 2)
    return 0.0


def determine_recommendation_label(
    overall_score: float,
    hard_blockers: list[MismatchFlag],
    warnings: list[MismatchFlag],
    config: ScoringConfig,
) -> str:
    """Return 'Apply', 'Consider with caution', or 'Do not apply'."""
    if hard_blockers:
        return "Do not apply"
    if overall_score < config.thresholds.min_apply_score:
        return "Consider with caution" if overall_score >= 50.0 else "Do not apply"
    if warnings:
        return "Consider with caution"
    return "Apply"


def build_structured_explanation(
    *,
    job: NormalizedJob,
    candidate: CandidateProfile,
    overall_score: float,
    should_apply: bool,
    recommendation: str,
    dimensions: DimensionScores,
    skill_matches: list[SkillMatchDetail],
    hard_blockers: list[MismatchFlag],
    warnings: list[MismatchFlag],
    uncertain_items: list[str],
) -> str:
    """Render structured 6-section explanation aligned with Handover Section 10.3."""
    prod_skills = [
        d.skill_name
        for d in skill_matches
        if d.match_status == "matched_production" and d.verified
    ]
    prac_skills = [
        d.skill_name
        for d in skill_matches
        if d.match_status == "matched_practical" and d.verified
    ]
    unverified_skills = [
        f"{d.skill_name} ({d.candidate_proficiency.value})"
        if d.candidate_proficiency
        else d.skill_name
        for d in skill_matches
        if d.match_status in {"matched_production", "matched_practical"} and not d.verified
    ]
    limited_skills = [
        (
            f"{d.skill_name} ({d.candidate_proficiency.value}"
            + ("" if d.verified else ", unverified")
            + ")"
        )
        if d.candidate_proficiency
        else d.skill_name
        for d in skill_matches
        if d.match_status == "limited_exposure"
    ]
    missing_items = [d for d in skill_matches if d.match_status == "missing"]

    lines: list[str] = [
        f"Application Recommendation: {recommendation} "
        f"(Score: {overall_score:.1f}/100, should_apply={should_apply})",
    ]
    if hard_blockers:
        blocker_summary = "; ".join(f"{b.code}: {b.message}" for b in hard_blockers)
        lines.append(f"BLOCKING REASONS: {blocker_summary}")

    lines.append("")
    lines.append("1. Why the Job Matches:")
    lines.append(
        f"- Role '{job.title}' at '{job.company_name}' "
        f"(location={job.location or 'unspecified'}, work_mode={job.work_mode.value}) "
        f"scored role_relevance={dimensions.role_relevance:.1f}/100, "
        f"skill_alignment={dimensions.skill_alignment:.1f}/100, "
        f"location_work_mode_fit={dimensions.location_work_mode_fit:.1f}/100, "
        f"compensation_fit={dimensions.compensation_fit:.1f}/100."
    )

    lines.append("2. Relevant Skills:")
    lines.append(
        f"- Verified production skills: {', '.join(prod_skills) if prod_skills else 'None'}"
    )
    lines.append(
        f"- Verified practical skills: {', '.join(prac_skills) if prac_skills else 'None'}"
    )
    if unverified_skills:
        lines.append(
            "- Unverified production/practical skills in profile (unconfirmed): "
            + ", ".join(unverified_skills)
        )
    lines.append(
        "- Limited exposure / ongoing learning (partial credit only, not production-verified): "
        + (", ".join(limited_skills) if limited_skills else "None")
    )

    lines.append("3. Missing Requirements:")
    if missing_items:
        for item in missing_items:
            if item.transferable_note:
                lines.append(f"- Missing skill '{item.skill_name}' ({item.transferable_note})")
            else:
                lines.append(f"- Missing skill '{item.skill_name}'")
    else:
        lines.append("- Missing skills: None identified from extracted requirements.")
    for blocker in hard_blockers:
        lines.append(f"- [Hard Blocker - {blocker.code}] {blocker.message}")
    for warn in warnings:
        lines.append(f"- [Warning - {warn.code}] {warn.message}")

    lines.append("4. Experience & Seniority Alignment:")
    cand_exp_str = (
        f"{candidate.total_experience_years:.1f} yrs"
        if candidate.total_experience_years is not None
        else "unspecified"
    )
    if job.min_experience_years is not None and job.max_experience_years is not None:
        job_exp_str = f"{job.min_experience_years:.1f}-{job.max_experience_years:.1f} yrs"
    elif job.min_experience_years is not None:
        job_exp_str = f"{job.min_experience_years:.1f}+ yrs"
    else:
        job_exp_str = "unspecified"
    lines.append(
        f"- Candidate experience: {cand_exp_str} vs job requirement: {job_exp_str} "
        f"(experience_alignment={dimensions.experience_alignment:.1f}/100, "
        f"seniority_alignment={dimensions.seniority_alignment:.1f}/100, "
        f"inferred_tier={infer_title_seniority(job.title)})."
    )

    lines.append("5. Application Recommendation:")
    if hard_blockers:
        lines.append(
            f"- {recommendation}: Hard eligibility blockers prevent recommending application "
            "regardless of weighted score."
        )
    elif should_apply:
        lines.append(
            f"- {recommendation}: Weighted score ({overall_score:.1f}) meets apply threshold "
            f"with no hard blockers."
        )
    else:
        lines.append(
            f"- {recommendation}: Weighted score ({overall_score:.1f}) is below apply threshold."
        )

    lines.append("6. Uncertain Information:")
    if uncertain_items:
        for item in uncertain_items:
            lines.append(f"- {item}")
    else:
        lines.append("- None identified.")

    return "\n".join(lines)


def _dedup_strings(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def score_job(
    job: NormalizedJob,
    candidate: CandidateProfile,
    config: ScoringConfig,
    taxonomy: SkillTaxonomy,
    *,
    job_status: str = "active",
    now_utc: datetime | None = None,
) -> EvaluationBundle:
    """Deterministically evaluate, filter, score, and explain job-candidate fit."""
    ref_dt = now_utc.astimezone(UTC) if now_utc else datetime.now(UTC)
    flags, uncertain = evaluate_hard_filters(
        job,
        candidate,
        config,
        job_status=job_status,
        now_utc=ref_dt,
    )
    hard_blockers = [f for f in flags if f.severity == "hard_blocker"]
    warnings = [f for f in flags if f.severity == "warning"]

    required_skills = taxonomy.extract_from_job(job)
    skill_matches = taxonomy.classify_skill_matches(
        required_skills,
        candidate.skills,
        config.proficiency_weights,
    )

    # Note any unverified matched skills in uncertain_items without altering match_status.
    cand_unverified = {
        taxonomy.canonicalize(s.name) for s in candidate.skills if not s.verified
    }
    for detail in skill_matches:
        if detail.match_status != "missing" and detail.skill_name in cand_unverified:
            uncertain.append(
                f"Candidate skill '{detail.skill_name}' is marked unverified in profile."
            )
        if detail.candidate_proficiency in {
            SkillProficiency.LIMITED_EXPOSURE,
            SkillProficiency.LEARNING,
        }:
            uncertain.append(
                f"Required skill '{detail.skill_name}' is at "
                f"{detail.candidate_proficiency.value} level (partial credit only)."
            )

    dimensions = DimensionScores(
        skill_alignment=_score_skills(skill_matches, uncertain),
        experience_alignment=_score_experience(job, candidate),
        role_relevance=_score_role_relevance(job, candidate, hard_blockers, uncertain),
        seniority_alignment=_score_seniority(job, candidate),
        location_work_mode_fit=_score_location_work_mode(
            job, candidate, hard_blockers, warnings
        ),
        compensation_fit=_score_compensation(job, candidate, config),
        freshness=_score_freshness(job, config, ref_dt),
    )

    w = config.weights
    overall_score = round(
        dimensions.skill_alignment * w.skill_alignment
        + dimensions.experience_alignment * w.experience_alignment
        + dimensions.role_relevance * w.role_relevance
        + dimensions.seniority_alignment * w.seniority_alignment
        + dimensions.location_work_mode_fit * w.location_work_mode_fit
        + dimensions.compensation_fit * w.compensation_fit
        + dimensions.freshness * w.freshness,
        2,
    )

    should_apply = (not hard_blockers) and (overall_score >= config.thresholds.min_apply_score)
    recommendation = determine_recommendation_label(
        overall_score, hard_blockers, warnings, config
    )
    uncertain = _dedup_strings(uncertain)

    explanation = build_structured_explanation(
        job=job,
        candidate=candidate,
        overall_score=overall_score,
        should_apply=should_apply,
        recommendation=recommendation,
        dimensions=dimensions,
        skill_matches=skill_matches,
        hard_blockers=hard_blockers,
        warnings=warnings,
        uncertain_items=uncertain,
    )

    matched_skills = [
        d.skill_name
        for d in skill_matches
        if d.match_status in {"matched_production", "matched_practical"}
    ]
    missing_skills = [d.skill_name for d in skill_matches if d.match_status == "missing"]
    mismatch_flags = [f"[{f.severity}] {f.code}: {f.message}" for f in flags]

    result = JobEvaluationResult(
        job_id=job.id,
        candidate_id=candidate.id,
        overall_score=overall_score,
        scoring_version=config.scoring_version,
        should_apply=should_apply,
        mismatch_flags=mismatch_flags,
        matched_skills=matched_skills,
        missing_skills=missing_skills,
        uncertain_items=uncertain,
        explanation=explanation,
        model_run_id=None,
    )
    return EvaluationBundle(
        result=result,
        dimensions=dimensions,
        skill_matches=skill_matches,
        hard_blockers=hard_blockers,
        warnings=warnings,
    )
