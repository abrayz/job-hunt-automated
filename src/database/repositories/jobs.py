"""Repository for discovered companies, normalised jobs, and cross-source provenance."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from core.contracts import NormalizedJob, utc_now_iso
from database.connection import DatabaseManager
from deduplication.deduplicator import classify_incoming_job


class JobRepository:
    """Persists normalised jobs, company records, and per-source provenance."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager

    def _upsert_company_in_tx(
        self,
        conn: Any,
        name: str,
        *,
        website_url: str | None = None,
        career_page_url: str | None = None,
        ats_platform: str | None = None,
    ) -> str:
        cleaned_name = name.strip()
        company_id = f"comp_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO companies (
                id, name, website_url, career_page_url, ats_platform, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                website_url = COALESCE(excluded.website_url, companies.website_url),
                career_page_url = COALESCE(excluded.career_page_url, companies.career_page_url),
                ats_platform = COALESCE(excluded.ats_platform, companies.ats_platform);
            """,
            (company_id, cleaned_name, website_url, career_page_url, ats_platform, now),
        )
        row = conn.execute(
            "SELECT id FROM companies WHERE name = ?;",
            (cleaned_name,),
        ).fetchone()
        return str(row["id"])

    def upsert_company(
        self,
        name: str,
        *,
        website_url: str | None = None,
        career_page_url: str | None = None,
        ats_platform: str | None = None,
    ) -> str:
        """Insert or enrich a company row by unique name, returning company_id."""
        with self.db_manager.transaction() as conn:
            return self._upsert_company_in_tx(
                conn,
                name,
                website_url=website_url,
                career_page_url=career_page_url,
                ats_platform=ats_platform,
            )

    def upsert_job_with_source(
        self,
        job: NormalizedJob,
        *,
        external_job_id: str | None = None,
        raw_payload: dict[str, Any] | None = None,
        ats_platform: str | None = None,
    ) -> tuple[str, str]:
        """Persist or refresh a job and its source provenance record.

        Returns ``(job_id, outcome)`` where ``outcome`` is ``"new"``,
        ``"duplicate_source_added"``, or ``"refreshed"``.
        """
        payload_json = (
            json.dumps(raw_payload, ensure_ascii=False) if raw_payload is not None else None
        )
        skills_json = json.dumps(job.required_skills, ensure_ascii=False)

        with self.db_manager.transaction() as conn:
            company_id = self._upsert_company_in_tx(
                conn,
                job.company_name,
                ats_platform=ats_platform,
            )
            existing_row = conn.execute(
                "SELECT * FROM jobs WHERE dedup_key = ?;",
                (job.dedup_key,),
            ).fetchone()

            if existing_row is None:
                # Fallback check: same (source_name, source_url) already tracked under a job_id.
                src_match = conn.execute(
                    "SELECT job_id FROM job_sources WHERE source_name = ? AND source_url = ?;",
                    (job.source_name, job.source_url),
                ).fetchone()
                if src_match is not None:
                    existing_row = conn.execute(
                        "SELECT * FROM jobs WHERE id = ?;",
                        (src_match["job_id"],),
                    ).fetchone()

            if existing_row is None:
                conn.execute(
                    """
                    INSERT INTO jobs (
                        id, dedup_key, company_id, company_name, title, location, work_mode,
                        min_experience_years, max_experience_years,
                        salary_min_inr_lpa, salary_max_inr_lpa,
                        employment_type, required_skills_json, description, primary_url,
                        status, published_at_utc, discovered_at_utc, last_seen_at_utc
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?,
                        ?, ?,
                        ?, ?,
                        ?, ?, ?, ?,
                        'active', ?, ?, ?
                    );
                    """,
                    (
                        job.id,
                        job.dedup_key,
                        company_id,
                        job.company_name,
                        job.title,
                        job.location,
                        job.work_mode.value,
                        job.min_experience_years,
                        job.max_experience_years,
                        job.salary_min_inr_lpa,
                        job.salary_max_inr_lpa,
                        job.employment_type,
                        skills_json,
                        job.description,
                        job.source_url,
                        job.published_at_utc,
                        job.discovered_at_utc,
                        job.last_seen_at_utc,
                    ),
                )
                self._insert_job_source(
                    conn,
                    job_id=job.id,
                    job=job,
                    external_job_id=external_job_id,
                    payload_json=payload_json,
                )
                return (job.id, "new")

            existing_job = dict(existing_row)
            existing_job_id = str(existing_job["id"])
            existing_sources = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM job_sources WHERE job_id = ?;",
                    (existing_job_id,),
                ).fetchall()
            ]
            outcome = classify_incoming_job(existing_job, existing_sources, job)

            next_status = (
                "active" if existing_job["status"] == "expired" else existing_job["status"]
            )
            conn.execute(
                """
                UPDATE jobs SET
                    company_id = COALESCE(company_id, ?),
                    dedup_key = ?,
                    title = ?,
                    work_mode = ?,
                    location = COALESCE(location, ?),
                    min_experience_years = COALESCE(min_experience_years, ?),
                    max_experience_years = COALESCE(max_experience_years, ?),
                    salary_min_inr_lpa = COALESCE(salary_min_inr_lpa, ?),
                    salary_max_inr_lpa = COALESCE(salary_max_inr_lpa, ?),
                    employment_type = COALESCE(employment_type, ?),
                    required_skills_json = CASE
                        WHEN ? != '[]' THEN ?
                        ELSE required_skills_json
                    END,
                    description = CASE
                        WHEN LENGTH(?) > LENGTH(description) THEN ?
                        ELSE description
                    END,
                    status = ?,
                    published_at_utc = COALESCE(?, published_at_utc),
                    last_seen_at_utc = ?
                WHERE id = ?;
                """,
                (
                    company_id,
                    job.dedup_key,
                    job.title,
                    job.work_mode.value,
                    job.location,
                    job.min_experience_years,
                    job.max_experience_years,
                    job.salary_min_inr_lpa,
                    job.salary_max_inr_lpa,
                    job.employment_type,
                    skills_json,
                    skills_json,
                    job.description,
                    job.description,
                    next_status,
                    job.published_at_utc,
                    job.last_seen_at_utc,
                    existing_job_id,
                ),
            )

            self._upsert_job_source(
                conn,
                job_id=existing_job_id,
                job=job,
                external_job_id=external_job_id,
                payload_json=payload_json,
            )
            return (existing_job_id, outcome)

    def _insert_job_source(
        self,
        conn: Any,
        *,
        job_id: str,
        job: NormalizedJob,
        external_job_id: str | None,
        payload_json: str | None,
    ) -> None:
        source_row_id = f"jsrc_{uuid.uuid4().hex[:12]}"
        conn.execute(
            """
            INSERT INTO job_sources (
                id, job_id, source_name, external_job_id, source_url,
                raw_payload_json, discovered_at_utc, last_seen_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                source_row_id,
                job_id,
                job.source_name,
                external_job_id,
                job.source_url,
                payload_json,
                job.discovered_at_utc,
                job.last_seen_at_utc,
            ),
        )

    def _upsert_job_source(
        self,
        conn: Any,
        *,
        job_id: str,
        job: NormalizedJob,
        external_job_id: str | None,
        payload_json: str | None,
    ) -> None:
        source_row_id = f"jsrc_{uuid.uuid4().hex[:12]}"
        conn.execute(
            """
            INSERT INTO job_sources (
                id, job_id, source_name, external_job_id, source_url,
                raw_payload_json, discovered_at_utc, last_seen_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_name, source_url) DO UPDATE SET
                job_id = excluded.job_id,
                external_job_id = COALESCE(excluded.external_job_id, job_sources.external_job_id),
                raw_payload_json = COALESCE(
                    excluded.raw_payload_json, job_sources.raw_payload_json
                ),
                last_seen_at_utc = excluded.last_seen_at_utc;
            """,
            (
                source_row_id,
                job_id,
                job.source_name,
                external_job_id,
                job.source_url,
                payload_json,
                job.discovered_at_utc,
                job.last_seen_at_utc,
            ),
        )

    def list_active_jobs(
        self,
        *,
        limit: int = 100,
        recent_hours: float | None = None,
        now_utc: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """List active jobs, optionally restricted to listings recent within recent_hours."""
        conn = self.db_manager.connect()
        params: list[Any] = []
        where_clauses = ["status = 'active'"]

        if recent_hours is not None:
            ref = now_utc.astimezone(UTC) if now_utc else datetime.now(UTC)
            cutoff = (ref - timedelta(hours=recent_hours)).isoformat().replace("+00:00", "Z")
            where_clauses.append(
                "(COALESCE(published_at_utc, discovered_at_utc) >= ? OR last_seen_at_utc >= ?)"
            )
            params.extend([cutoff, cutoff])

        params.append(limit)
        sql = (
            "SELECT * FROM jobs WHERE "
            + " AND ".join(where_clauses)
            + " ORDER BY COALESCE(published_at_utc, discovered_at_utc) DESC LIMIT ?;"
        )
        rows = conn.execute(sql, tuple(params)).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["required_skills"] = json.loads(item.get("required_skills_json") or "[]")
            results.append(item)
        return results

    def get_job_sources(self, job_id: str) -> list[dict[str, Any]]:
        """Return all provenance source rows recorded for a job_id."""
        conn = self.db_manager.connect()
        rows = conn.execute(
            "SELECT * FROM job_sources WHERE job_id = ? ORDER BY discovered_at_utc ASC;",
            (job_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def mark_stale_jobs_expired(self, older_than_utc: str) -> int:
        """Mark active jobs not seen since older_than_utc as expired."""
        with self.db_manager.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE jobs
                SET status = 'expired'
                WHERE status = 'active' AND last_seen_at_utc < ?;
                """,
                (older_than_utc,),
            )
            return int(cursor.rowcount)
