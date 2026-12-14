"""Repository for job evaluations, skill match breakdowns, and ranked queries."""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

from core.contracts import JobEvaluationResult, utc_now_iso
from database.connection import DatabaseManager

VALID_MATCH_STATUSES = frozenset(
    {
        "matched_production",
        "matched_practical",
        "limited_exposure",
        "missing",
    }
)


def _extract_skill_match_fields(item: Any) -> tuple[str, str, float | None]:
    if isinstance(item, dict):
        skill_name = str(item["skill_name"]).strip()
        match_status = str(item["match_status"]).strip()
        weight_raw = item.get("weight")
    else:
        skill_name = str(item.skill_name).strip()
        match_status = str(item.match_status).strip()
        weight_raw = getattr(item, "weight", None)

    if not skill_name:
        raise ValueError("skill_name must not be empty.")
    if match_status not in VALID_MATCH_STATUSES:
        valid = sorted(VALID_MATCH_STATUSES)
        raise ValueError(f"Invalid match_status {match_status!r}; expected one of {valid}.")
    weight = None if weight_raw is None else float(weight_raw)
    return (skill_name, match_status, weight)


class EvaluationRepository:
    """Persists and queries deterministic/AI-assisted job evaluations."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager

    def save_evaluation(
        self,
        evaluation: JobEvaluationResult,
        skill_matches: Sequence[Any],
    ) -> str:
        """Persist a JobEvaluationResult and its per-skill match rows atomically."""
        normalized_matches = [_extract_skill_match_fields(item) for item in skill_matches]
        evaluation_id = f"eval_{uuid.uuid4().hex[:12]}"
        created_at = utc_now_iso()

        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO job_evaluations (
                    id, job_id, candidate_id, scoring_version, overall_score,
                    should_apply, mismatch_flags_json, uncertain_items_json,
                    explanation, model_run_id, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    evaluation_id,
                    evaluation.job_id,
                    evaluation.candidate_id,
                    evaluation.scoring_version,
                    float(evaluation.overall_score),
                    int(evaluation.should_apply),
                    json.dumps(evaluation.mismatch_flags, ensure_ascii=False),
                    json.dumps(evaluation.uncertain_items, ensure_ascii=False),
                    evaluation.explanation,
                    evaluation.model_run_id,
                    created_at,
                ),
            )

            for skill_name, match_status, weight in normalized_matches:
                skill_match_id = f"jsm_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO job_skill_matches (
                        id, evaluation_id, skill_name, match_status, weight
                    ) VALUES (?, ?, ?, ?, ?);
                    """,
                    (
                        skill_match_id,
                        evaluation_id,
                        skill_name,
                        match_status,
                        weight,
                    ),
                )

        return evaluation_id

    def get_skill_matches(self, evaluation_id: str) -> list[dict[str, Any]]:
        """Return all skill match breakdown rows for an evaluation."""
        conn = self.db_manager.connect()
        rows = conn.execute(
            """
            SELECT id, evaluation_id, skill_name, match_status, weight
            FROM job_skill_matches
            WHERE evaluation_id = ?
            ORDER BY skill_name ASC;
            """,
            (evaluation_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def _hydrate_evaluation(self, row: Any) -> dict[str, Any]:
        item = dict(row)
        item["should_apply"] = bool(item["should_apply"])
        item["mismatch_flags"] = json.loads(item.get("mismatch_flags_json") or "[]")
        item["uncertain_items"] = json.loads(item.get("uncertain_items_json") or "[]")
        item["skill_matches"] = self.get_skill_matches(str(item["id"]))
        return item

    def get_evaluation(self, evaluation_id: str) -> dict[str, Any] | None:
        """Fetch an evaluation and its skill matches by evaluation_id."""
        conn = self.db_manager.connect()
        row = conn.execute(
            "SELECT * FROM job_evaluations WHERE id = ?;",
            (evaluation_id,),
        ).fetchone()
        if row is None:
            return None
        return self._hydrate_evaluation(row)

    def get_latest_evaluation(
        self,
        job_id: str,
        candidate_id: str,
    ) -> dict[str, Any] | None:
        """Return the most recent evaluation for a (job_id, candidate_id) pair."""
        conn = self.db_manager.connect()
        row = conn.execute(
            """
            SELECT * FROM job_evaluations
            WHERE job_id = ? AND candidate_id = ?
            ORDER BY created_at_utc DESC, rowid DESC
            LIMIT 1;
            """,
            (job_id, candidate_id),
        ).fetchone()
        if row is None:
            return None
        return self._hydrate_evaluation(row)

    def list_ranked_evaluations(
        self,
        candidate_id: str,
        *,
        only_should_apply: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List latest evaluations per job joined with job metadata, ranked best-first."""
        conn = self.db_manager.connect()
        filter_clause = "WHERE l.rn = 1"
        params: list[Any] = [candidate_id]
        if only_should_apply:
            filter_clause += " AND l.should_apply = 1"
        params.append(limit)

        rows = conn.execute(
            f"""
            WITH latest AS (
                SELECT
                    je.*,
                    ROW_NUMBER() OVER (
                        PARTITION BY je.job_id
                        ORDER BY je.created_at_utc DESC, je.rowid DESC
                    ) AS rn
                FROM job_evaluations je
                WHERE je.candidate_id = ?
            )
            SELECT
                l.id,
                l.job_id,
                l.candidate_id,
                l.scoring_version,
                l.overall_score,
                l.should_apply,
                l.mismatch_flags_json,
                l.uncertain_items_json,
                l.explanation,
                l.model_run_id,
                l.created_at_utc,
                j.title AS job_title,
                j.company_name AS company_name,
                j.location AS job_location,
                j.work_mode AS job_work_mode,
                j.primary_url AS primary_url,
                j.status AS job_status
            FROM latest l
            JOIN jobs j ON j.id = l.job_id
            {filter_clause}
            ORDER BY l.should_apply DESC, l.overall_score DESC, l.created_at_utc DESC
            LIMIT ?;
            """,
            tuple(params),
        ).fetchall()
        return [self._hydrate_evaluation(row) for row in rows]
