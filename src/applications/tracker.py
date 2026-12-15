"""Manual application submission tracking and outcome-lineage service."""

from __future__ import annotations

from typing import Any

from core.contracts import ApplicationStatus
from database.repositories.applications import ApplicationRepository


class ApplicationTrackerService:
    """Manages approved applications, manual submission events, and outcome feedback."""

    def __init__(self, app_repo: ApplicationRepository) -> None:
        self.app_repo = app_repo

    def record_manual_submission(
        self,
        application_id: str,
        *,
        submitted_at_utc: str | None = None,
        submission_channel: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Mark a human-approved application as manually submitted."""
        return self.app_repo.record_manual_submission(
            application_id,
            submitted_at_utc=submitted_at_utc,
            submission_channel=submission_channel,
            notes=notes,
        )

    def update_status(
        self,
        application_id: str,
        *,
        new_status: ApplicationStatus | str,
        employer_response_status: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Transition application lifecycle status and optionally log employer outcome."""
        return self.app_repo.update_application_status(
            application_id,
            new_status=new_status,
            employer_response_status=employer_response_status,
            notes=notes,
        )

    def record_feedback(
        self,
        application_id: str,
        *,
        evidence_type: str,
        outcome: str,
        notes: str | None = None,
    ) -> str:
        """Record separated candidate preference, decision, or employer outcome evidence."""
        return self.app_repo.record_feedback(
            application_id,
            evidence_type=evidence_type,
            outcome=outcome,
            notes=notes,
        )

    def list_applications(
        self,
        candidate_id: str,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List tracked applications for a candidate."""
        return self.app_repo.list_applications(candidate_id, status=status, limit=limit)

    def get_lineage(self, application_id: str) -> dict[str, Any] | None:
        """Return end-to-end lineage connecting application outcomes to models & resumes."""
        return self.app_repo.get_application_lineage(application_id)

    def summary(self, candidate_id: str) -> dict[str, Any]:
        """Return package approval and application status summary counts."""
        return self.app_repo.summary_counts(candidate_id)
