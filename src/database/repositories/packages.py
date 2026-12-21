"""Repository for parsed resumes, tailored resume versions, and approval-queued packages."""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any

from core.contracts import ApplicationStatus, utc_now_iso
from database.connection import DatabaseManager

VALID_POSITIONING_TYPES = frozenset({"primary", "alternative"})


class ResumePackageRepository:
    """Persists tailored resume versions and human-approval-gated application packages."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager

    def get_latest_resume(self, candidate_id: str) -> dict[str, Any] | None:
        """Return the latest ingested resume row (preferring master) without altering PII."""
        conn = self.db_manager.connect()
        row = conn.execute(
            """
            SELECT * FROM resumes
            WHERE candidate_id = ?
            ORDER BY is_master DESC, ingested_at_utc DESC, rowid DESC
            LIMIT 1;
            """,
            (candidate_id,),
        ).fetchone()
        return dict(row) if row else None

    def update_resume_parsed_json(
        self,
        resume_id: str,
        parsed_data: dict[str, Any],
    ) -> None:
        """Persist structured parsed metadata JSON onto an existing resumes row."""
        payload = json.dumps(parsed_data, ensure_ascii=False)
        with self.db_manager.transaction() as conn:
            cursor = conn.execute(
                "UPDATE resumes SET parsed_json = ? WHERE id = ?;",
                (payload, resume_id),
            )
            if cursor.rowcount == 0:
                raise ValueError(f"Resume not found: {resume_id}")

    def save_resume_version(
        self,
        *,
        candidate_id: str,
        base_resume_id: str | None,
        job_id: str | None,
        positioning_type: str,
        positioning_focus: str | None,
        content_markdown: str,
        source_fact_ids: Sequence[str],
        model_run_id: str | None = None,
        validation_model_run_id: str | None = None,
        factual_validation_passed: bool = False,
    ) -> str:
        """Persist a versioned tailored resume record with exact source-fact provenance."""
        pos_type = positioning_type.strip().lower()
        if pos_type not in VALID_POSITIONING_TYPES:
            raise ValueError(
                f"Invalid positioning_type {positioning_type!r}; "
                "expected 'primary' or 'alternative'."
            )
        if not content_markdown.strip():
            raise ValueError("content_markdown must not be empty.")

        version_id = f"rver_{uuid.uuid4().hex[:12]}"
        fact_ids = [str(fid).strip() for fid in source_fact_ids if str(fid).strip()]
        created_at = utc_now_iso()

        with self.db_manager.transaction() as conn:
            resolved_val_run_id: str | None = validation_model_run_id
            if resolved_val_run_id is not None:
                exists = conn.execute(
                    "SELECT 1 FROM ai_model_runs WHERE id = ?;",
                    (resolved_val_run_id,),
                ).fetchone()
                if exists is None:
                    resolved_val_run_id = None
            conn.execute(
                """
                INSERT INTO resume_versions (
                    id, candidate_id, base_resume_id, job_id, positioning_type,
                    positioning_focus, content_markdown, source_facts_json,
                    model_run_id, validation_model_run_id,
                    factual_validation_passed, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    version_id,
                    candidate_id,
                    base_resume_id,
                    job_id,
                    pos_type,
                    positioning_focus,
                    content_markdown,
                    json.dumps(fact_ids, ensure_ascii=False),
                    model_run_id,
                    resolved_val_run_id,
                    int(bool(factual_validation_passed)),
                    created_at,
                ),
            )
        return version_id

    @staticmethod
    def _hydrate_resume_version(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["source_fact_ids"] = json.loads(item.get("source_facts_json") or "[]")
        item["factual_validation_passed"] = bool(item["factual_validation_passed"])
        return item

    def get_resume_version(self, version_id: str) -> dict[str, Any] | None:
        """Fetch a tailored resume version by version_id."""
        conn = self.db_manager.connect()
        row = conn.execute(
            "SELECT * FROM resume_versions WHERE id = ?;",
            (version_id,),
        ).fetchone()
        return self._hydrate_resume_version(row) if row else None

    def list_resume_versions(
        self,
        candidate_id: str,
        *,
        job_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List resume versions for a candidate, optionally filtered by job_id."""
        conn = self.db_manager.connect()
        if job_id is not None:
            rows = conn.execute(
                """
                SELECT * FROM resume_versions
                WHERE candidate_id = ? AND job_id = ?
                ORDER BY created_at_utc DESC, rowid DESC;
                """,
                (candidate_id, job_id),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM resume_versions
                WHERE candidate_id = ?
                ORDER BY created_at_utc DESC, rowid DESC;
                """,
                (candidate_id,),
            ).fetchall()
        return [self._hydrate_resume_version(r) for r in rows]

    def save_application_package(
        self,
        *,
        job_id: str,
        candidate_id: str,
        primary_resume_version_id: str,
        alternative_resume_version_id: str | None = None,
        cover_letter_text: str | None = None,
        application_notes: str | None = None,
        recommended_positioning: str,
        cover_letter_model_run_id: str | None = None,
        factual_validation_passed: bool = False,
    ) -> str:
        """Persist an application package strictly in 'pending_approval' state.

        Hard invariant: packages are never auto-approved and never insert into applications.
        """
        if not recommended_positioning.strip():
            raise ValueError("recommended_positioning must not be empty.")

        package_id = f"pkg_{uuid.uuid4().hex[:12]}"
        created_at = utc_now_iso()

        with self.db_manager.transaction() as conn:
            resolved_cl_run_id: str | None = cover_letter_model_run_id
            if resolved_cl_run_id is not None:
                exists = conn.execute(
                    "SELECT 1 FROM ai_model_runs WHERE id = ?;",
                    (resolved_cl_run_id,),
                ).fetchone()
                if exists is None:
                    resolved_cl_run_id = None
            conn.execute(
                """
                INSERT INTO application_packages (
                    id, job_id, candidate_id, primary_resume_version_id,
                    alternative_resume_version_id, cover_letter_text,
                    cover_letter_model_run_id, application_notes,
                    recommended_positioning, factual_validation_passed,
                    approval_status, approved_by, approved_at_utc, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?);
                """,
                (
                    package_id,
                    job_id,
                    candidate_id,
                    primary_resume_version_id,
                    alternative_resume_version_id,
                    cover_letter_text,
                    resolved_cl_run_id,
                    application_notes,
                    recommended_positioning,
                    int(bool(factual_validation_passed)),
                    ApplicationStatus.PENDING_APPROVAL.value,
                    created_at,
                ),
            )
        return package_id

    @staticmethod
    def _hydrate_package(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["factual_validation_passed"] = bool(item["factual_validation_passed"])
        return item

    def get_application_package(self, package_id: str) -> dict[str, Any] | None:
        """Fetch an application package by package_id."""
        conn = self.db_manager.connect()
        row = conn.execute(
            "SELECT * FROM application_packages WHERE id = ?;",
            (package_id,),
        ).fetchone()
        return self._hydrate_package(row) if row else None

    def list_application_packages(
        self,
        candidate_id: str,
        *,
        approval_status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List application packages joined with job title/company/url."""
        conn = self.db_manager.connect()
        clauses = ["ap.candidate_id = ?"]
        params: list[Any] = [candidate_id]
        if approval_status is not None:
            clauses.append("ap.approval_status = ?")
            params.append(approval_status)
        params.append(limit)
        where_sql = " AND ".join(clauses)
        rows = conn.execute(
            f"""
            SELECT
                ap.*,
                j.title AS job_title,
                j.company_name AS company_name,
                j.primary_url AS primary_url
            FROM application_packages ap
            JOIN jobs j ON j.id = ap.job_id
            WHERE {where_sql}
            ORDER BY ap.created_at_utc DESC, ap.rowid DESC
            LIMIT ?;
            """,
            tuple(params),
        ).fetchall()
        return [self._hydrate_package(r) for r in rows]
