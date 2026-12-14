"""End-to-end job matching, ranking, graceful AI fallback, and evaluation persistence."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from ai.exceptions import AIProviderError, AllProvidersFailedError
from core.contracts import CandidateProfile, NormalizedJob, WorkMode
from database.repositories.evaluations import EvaluationRepository
from database.repositories.jobs import JobRepository
from matching.ai_analyzer import AIJobAnalyzer
from matching.config import ScoringConfig
from matching.scoring import EvaluationBundle, score_job
from matching.taxonomy import SkillTaxonomy

logger = logging.getLogger("job_hunt.matching")


class MatchingRunSummary(BaseModel):
    """Aggregate statistics and ranked evaluation bundles produced by MatchingPipeline."""

    evaluated: int = 0
    recommended_apply: int = 0
    hard_blocked: int = 0
    ai_analyzed: int = 0
    ai_fallbacks_to_deterministic: int = 0
    persisted_evaluation_ids: list[str] = Field(default_factory=list)
    evaluations: list[EvaluationBundle] = Field(default_factory=list)
    dry_run: bool = False


def row_to_normalized_job(
    row: dict[str, Any],
    sources: Sequence[dict[str, Any]] | None = None,
) -> NormalizedJob:
    """Convert a SQLite jobs row (plus optional job_sources rows) into NormalizedJob."""
    if isinstance(row.get("required_skills"), list):
        required_skills = [str(s) for s in row["required_skills"]]
    else:
        raw_json = row.get("required_skills_json") or "[]"
        parsed = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
        required_skills = [str(s) for s in (parsed or [])]

    source_name = str(row.get("source_name") or "database")
    if sources:
        first_src = sources[0].get("source_name")
        if first_src:
            source_name = str(first_src)

    source_url = str(row.get("primary_url") or row.get("source_url") or "")
    work_mode_raw = str(row.get("work_mode") or WorkMode.UNSPECIFIED.value)

    return NormalizedJob(
        id=str(row["id"]),
        dedup_key=str(row["dedup_key"]),
        title=str(row["title"]),
        company_name=str(row["company_name"]),
        location=row.get("location"),
        work_mode=WorkMode(work_mode_raw),
        min_experience_years=row.get("min_experience_years"),
        max_experience_years=row.get("max_experience_years"),
        salary_min_inr_lpa=row.get("salary_min_inr_lpa"),
        salary_max_inr_lpa=row.get("salary_max_inr_lpa"),
        employment_type=row.get("employment_type"),
        required_skills=required_skills,
        description=str(row["description"]),
        source_name=source_name,
        source_url=source_url,
        published_at_utc=row.get("published_at_utc"),
        discovered_at_utc=str(row["discovered_at_utc"]),
        last_seen_at_utc=str(row["last_seen_at_utc"]),
    )


def _degrade_with_ai_unavailable(bundle: EvaluationBundle, reason: str) -> EvaluationBundle:
    note = f"AI qualitative analysis unavailable ({reason}); using deterministic evaluation."
    uncertain = list(bundle.result.uncertain_items)
    if note not in uncertain:
        uncertain.append(note)
    updated_explanation = (
        f"{bundle.result.explanation}\n\nNote: {note}"
        if note not in bundle.result.explanation
        else bundle.result.explanation
    )
    updated_result = bundle.result.model_copy(
        update={
            "uncertain_items": uncertain,
            "explanation": updated_explanation,
        }
    )
    return bundle.model_copy(update={"result": updated_result})


class MatchingPipeline:
    """Coordinates deterministic scoring, optional AI refinement, ranking, and persistence."""

    def __init__(
        self,
        scoring_config: ScoringConfig,
        *,
        job_repository: JobRepository | None = None,
        evaluation_repository: EvaluationRepository | None = None,
        ai_analyzer: AIJobAnalyzer | None = None,
        taxonomy: SkillTaxonomy | None = None,
    ) -> None:
        self.scoring_config = scoring_config
        self.job_repository = job_repository
        self.evaluation_repository = evaluation_repository
        self.ai_analyzer = ai_analyzer
        self.taxonomy = taxonomy or SkillTaxonomy.from_scoring_config(scoring_config)

    def run(
        self,
        candidate: CandidateProfile,
        *,
        jobs: Sequence[NormalizedJob] | None = None,
        limit: int = 100,
        recent_hours: float | None = None,
        use_ai: bool | None = None,
        dry_run: bool = False,
        now_utc: datetime | None = None,
    ) -> MatchingRunSummary:
        """Evaluate active jobs against candidate profile, rank deterministically, and store."""
        if not dry_run and self.evaluation_repository is None:
            raise ValueError("evaluation_repository is required when dry_run=False")

        effective_use_ai = (
            self.scoring_config.ai_analysis.enabled_by_default if use_ai is None else use_ai
        )

        job_items: list[tuple[NormalizedJob, str]] = []
        if jobs is not None:
            job_items = [(job, "active") for job in jobs]
        else:
            if self.job_repository is None:
                raise ValueError("job_repository is required when jobs list is not provided")
            rows = self.job_repository.list_active_jobs(
                limit=limit,
                recent_hours=recent_hours,
                now_utc=now_utc,
            )
            for row in rows:
                sources = self.job_repository.get_job_sources(str(row["id"]))
                job = row_to_normalized_job(row, sources)
                job_items.append((job, str(row.get("status") or "active")))

        summary = MatchingRunSummary(dry_run=dry_run)
        bundles: list[EvaluationBundle] = []

        for job, job_status in job_items:
            bundle = score_job(
                job,
                candidate,
                self.scoring_config,
                self.taxonomy,
                job_status=job_status,
                now_utc=now_utc,
            )

            if effective_use_ai and not bundle.hard_blockers:
                if self.ai_analyzer is None:
                    logger.warning(
                        "AI analysis requested for job %s but no AIJobAnalyzer is configured.",
                        job.id,
                    )
                    bundle = _degrade_with_ai_unavailable(bundle, "analyzer not configured")
                    summary.ai_fallbacks_to_deterministic += 1
                else:
                    try:
                        bundle = self.ai_analyzer.analyze_match(job, candidate, bundle)
                        summary.ai_analyzed += 1
                    except (AllProvidersFailedError, AIProviderError) as exc:
                        logger.warning(
                            "AI match analysis failed for job %s (%s); "
                            "falling back to deterministic score.",
                            job.id,
                            type(exc).__name__,
                        )
                        bundle = _degrade_with_ai_unavailable(bundle, type(exc).__name__)
                        summary.ai_fallbacks_to_deterministic += 1

            bundles.append(bundle)

        # Deterministic ranking: should_apply DESC, overall_score DESC, job_id ASC.
        bundles.sort(
            key=lambda b: (
                not b.result.should_apply,
                -b.result.overall_score,
                b.result.job_id,
            )
        )

        for bundle in bundles:
            if bundle.result.should_apply:
                summary.recommended_apply += 1
            if bundle.hard_blockers:
                summary.hard_blocked += 1
            if not dry_run:
                assert self.evaluation_repository is not None
                eval_id = self.evaluation_repository.save_evaluation(
                    bundle.result,
                    bundle.skill_matches,
                )
                summary.persisted_evaluation_ids.append(eval_id)

        summary.evaluated = len(bundles)
        summary.evaluations = bundles
        return summary


def summary_as_dict(summary: MatchingRunSummary) -> dict[str, Any]:
    """Serialize MatchingRunSummary counters concisely for CLI/logging."""
    return {
        "evaluated": summary.evaluated,
        "recommended_apply": summary.recommended_apply,
        "hard_blocked": summary.hard_blocked,
        "ai_analyzed": summary.ai_analyzed,
        "ai_fallbacks_to_deterministic": summary.ai_fallbacks_to_deterministic,
        "persisted": len(summary.persisted_evaluation_ids),
        "dry_run": summary.dry_run,
    }
