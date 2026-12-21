"""Descriptive SQL feedback aggregates and grounded recommendations (Phase 8 / TR-011)."""

from __future__ import annotations

import json
import logging
import math
from collections import Counter
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ai.exceptions import AIProviderError, AllProvidersFailedError
from ai.router import TaskRouter
from core.config import load_yaml_config
from database.connection import DatabaseManager

logger = logging.getLogger("job_hunt.feedback")

_DEFAULT_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "config" / "prompts"


class FeedbackAnalysisAIOutput(BaseModel):
    """Structured LLM output grounded strictly in precomputed SQL aggregates."""

    summary: str
    evidence_notes: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    cited_metrics: dict[str, float] = Field(default_factory=dict)


def compute_feedback_aggregates(
    db_manager: DatabaseManager,
    candidate_id: str,
) -> dict[str, Any]:
    """Compute exact descriptive SQL aggregates keeping evidence types strictly separate."""
    conn = db_manager.connect()

    app_rows = conn.execute(
        """
        SELECT
            a.id,
            a.job_id,
            a.status,
            a.selected_resume_version_id,
            rv.positioning_type
        FROM applications a
        LEFT JOIN resume_versions rv ON rv.id = a.selected_resume_version_id
        WHERE a.candidate_id = ?;
        """,
        (candidate_id,),
    ).fetchall()

    total_applications = len(app_rows)
    status_counts: dict[str, int] = dict(Counter(str(r["status"]) for r in app_rows))
    submitted_or_beyond = sum(
        1
        for r in app_rows
        if str(r["status"]) in {"submitted", "interview", "offer", "closed"}
    )
    interviewed_apps = {
        str(r["id"]) for r in app_rows if str(r["status"]) in {"interview", "offer"}
    }
    offer_count = status_counts.get("offer", 0)

    fb_rows = conn.execute(
        """
        SELECT
            fb.application_id,
            fb.evidence_type,
            fb.outcome
        FROM application_feedback fb
        JOIN applications a ON a.id = fb.application_id
        WHERE a.candidate_id = ?;
        """,
        (candidate_id,),
    ).fetchall()

    outcomes_by_evidence_type: dict[str, dict[str, int]] = {
        "candidate_preference": {},
        "candidate_decision": {},
        "employer_outcome": {},
    }
    evidence_counts: dict[str, int] = {
        "candidate_preference": 0,
        "candidate_decision": 0,
        "employer_outcome": 0,
    }
    employer_interview_app_ids = set(interviewed_apps)
    employer_rejected_app_ids: set[str] = set()

    for row in fb_rows:
        ev_type = str(row["evidence_type"])
        outcome = str(row["outcome"])
        bucket = outcomes_by_evidence_type.setdefault(ev_type, {})
        bucket[outcome] = bucket.get(outcome, 0) + 1
        evidence_counts[ev_type] = evidence_counts.get(ev_type, 0) + 1
        if ev_type == "employer_outcome":
            low = outcome.lower()
            if "interview" in low or "offer" in low:
                employer_interview_app_ids.add(str(row["application_id"]))
            elif "reject" in low:
                employer_rejected_app_ids.add(str(row["application_id"]))

    positioning_performance: dict[str, dict[str, int]] = {
        "primary": {"applications": 0, "interviews": 0},
        "alternative": {"applications": 0, "interviews": 0},
    }
    for row in app_rows:
        pos = str(row["positioning_type"] or "")
        if pos in positioning_performance:
            positioning_performance[pos]["applications"] += 1
            if str(row["id"]) in employer_interview_app_ids:
                positioning_performance[pos]["interviews"] += 1

    matched_interviewed: Counter[str] = Counter()
    missing_rejected: Counter[str] = Counter()

    def _skill_counts_for_app(app_row: Any) -> tuple[list[str], list[str]]:
        eval_row = conn.execute(
            """
            SELECT id FROM job_evaluations
            WHERE job_id = ? AND candidate_id = ?
            ORDER BY created_at_utc DESC, rowid DESC
            LIMIT 1;
            """,
            (str(app_row["job_id"]), candidate_id),
        ).fetchone()
        if eval_row is None:
            return ([], [])
        sm_rows = conn.execute(
            """
            SELECT skill_name, match_status FROM job_skill_matches
            WHERE evaluation_id = ?;
            """,
            (str(eval_row["id"]),),
        ).fetchall()
        matched = [
            str(s["skill_name"])
            for s in sm_rows
            if str(s["match_status"]) in {"matched_production", "matched_practical"}
        ]
        missing = [
            str(s["skill_name"])
            for s in sm_rows
            if str(s["match_status"]) == "missing"
        ]
        return (matched, missing)

    for row in app_rows:
        app_id = str(row["id"])
        if app_id in employer_interview_app_ids or app_id in employer_rejected_app_ids:
            matched, missing = _skill_counts_for_app(row)
            if app_id in employer_interview_app_ids:
                matched_interviewed.update(matched)
            if app_id in employer_rejected_app_ids:
                missing_rejected.update(missing)

    interview_rate = (
        round(len(employer_interview_app_ids) / submitted_or_beyond, 4)
        if submitted_or_beyond > 0
        else None
    )
    offer_rate = (
        round(offer_count / submitted_or_beyond, 4)
        if submitted_or_beyond > 0
        else None
    )
    employer_outcome_count = evidence_counts.get("employer_outcome", 0)

    return {
        "candidate_id": candidate_id,
        "total_applications": total_applications,
        "submitted_or_beyond": submitted_or_beyond,
        "status_counts": status_counts,
        "interview_rate": interview_rate,
        "offer_rate": offer_rate,
        "evidence_counts": evidence_counts,
        "outcomes_by_evidence_type": outcomes_by_evidence_type,
        "positioning_performance": positioning_performance,
        "top_matched_skills_interviewed": [
            {"skill": k, "count": v} for k, v in matched_interviewed.most_common(10)
        ],
        "top_missing_skills_rejected": [
            {"skill": k, "count": v} for k, v in missing_rejected.most_common(10)
        ],
        "sample_size_warning": employer_outcome_count < 5,
    }


def _collect_numeric_values(obj: Any) -> list[float]:
    values: list[float] = []
    if isinstance(obj, bool):
        return values
    if isinstance(obj, (int, float)) and math.isfinite(float(obj)):
        values.append(float(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            values.extend(_collect_numeric_values(v))
    elif isinstance(obj, list):
        for item in obj:
            values.extend(_collect_numeric_values(item))
    return values


def _verify_cited_metrics(
    cited_metrics: dict[str, float],
    aggregates: dict[str, Any],
) -> list[str]:
    allowed_numbers = _collect_numeric_values(aggregates)
    ungrounded: list[str] = []
    for metric_name, val in cited_metrics.items():
        try:
            num = float(val)
        except (TypeError, ValueError):
            ungrounded.append(f"{metric_name}={val!r}")
            continue
        if not math.isfinite(num):
            ungrounded.append(f"{metric_name}={val!r}")
            continue
        if not any(abs(num - ref) <= 1e-4 for ref in allowed_numbers):
            ungrounded.append(f"{metric_name}={num}")
    return ungrounded


def analyze_feedback(
    db_manager: DatabaseManager,
    candidate_id: str,
    *,
    task_router: TaskRouter | None = None,
    use_ai: bool = False,
    prompts_dir: Path | None = None,
) -> dict[str, Any]:
    """Compute exact SQL aggregates first, then optionally run grounded AI analysis."""
    aggregates = compute_feedback_aggregates(db_manager, candidate_id)
    result: dict[str, Any] = {
        "aggregates": aggregates,
        "ai_analysis": None,
        "ungrounded_metrics": [],
        "ai_fallback_reason": None,
    }
    if not use_ai or task_router is None:
        return result

    pdir = prompts_dir or _DEFAULT_PROMPTS_DIR
    prompt_cfg = load_yaml_config(pdir / "feedback_analysis.yaml")
    prompt_version = str(prompt_cfg.get("prompt_version", "1.0.0"))
    user_prompt = str(prompt_cfg["user_prompt_template"]).format(
        aggregates_json=json.dumps(aggregates, indent=2, sort_keys=True)
    )

    try:
        response = task_router.execute(
            "feedback_analysis",
            [
                {"role": "system", "content": str(prompt_cfg["system_prompt"]).strip()},
                {"role": "user", "content": user_prompt},
            ],
            response_schema=FeedbackAnalysisAIOutput,
            context={
                "candidate_id": candidate_id,
                "prompt_version": prompt_version,
            },
        )
        ai_out = FeedbackAnalysisAIOutput.model_validate(response.content)
        ungrounded = _verify_cited_metrics(ai_out.cited_metrics, aggregates)
        result["ai_analysis"] = ai_out.model_dump()
        result["ungrounded_metrics"] = ungrounded
    except (AllProvidersFailedError, AIProviderError, ValueError) as exc:
        logger.warning("Feedback AI analysis unavailable (%s); returning SQL aggregates.", exc)
        result["ai_fallback_reason"] = type(exc).__name__

    return result
