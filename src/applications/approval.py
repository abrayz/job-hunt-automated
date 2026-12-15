"""Human approval queue service presenting complete review cards before manual application."""

from __future__ import annotations

from typing import Any

from database.repositories.applications import ApplicationRepository, ApprovalGateError
from database.repositories.evaluations import EvaluationRepository
from database.repositories.jobs import JobRepository
from database.repositories.packages import ResumePackageRepository


class ApprovalQueueService:
    """Coordinates review, explicit approval, and rejection of prepared packages."""

    def __init__(
        self,
        package_repo: ResumePackageRepository,
        eval_repo: EvaluationRepository,
        app_repo: ApplicationRepository,
        job_repo: JobRepository,
    ) -> None:
        self.package_repo = package_repo
        self.eval_repo = eval_repo
        self.app_repo = app_repo
        self.job_repo = job_repo

    def list_queue(
        self,
        candidate_id: str,
        *,
        approval_status: str | None = "pending_approval",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Return candidate-review cards ordered newest-first, without candidate PII."""
        packages = self.package_repo.list_application_packages(
            candidate_id,
            approval_status=approval_status,
            limit=limit,
        )
        cards: list[dict[str, Any]] = []
        for pkg in packages:
            job_id = str(pkg["job_id"])
            latest_eval = self.eval_repo.get_latest_evaluation(job_id, candidate_id)
            primary_ver = self.package_repo.get_resume_version(
                str(pkg["primary_resume_version_id"])
            )
            alt_ver_id = pkg.get("alternative_resume_version_id")
            alt_ver = (
                self.package_repo.get_resume_version(str(alt_ver_id))
                if alt_ver_id
                else None
            )
            sources = self.job_repo.get_job_sources(job_id)

            cards.append(
                {
                    "package_id": pkg["id"],
                    "job_id": job_id,
                    "company_name": pkg.get("company_name"),
                    "job_title": pkg.get("job_title"),
                    "primary_url": pkg.get("primary_url"),
                    "sources": [s.get("source_name") for s in sources],
                    "overall_score": (
                        latest_eval.get("overall_score") if latest_eval else None
                    ),
                    "should_apply": (
                        latest_eval.get("should_apply") if latest_eval else None
                    ),
                    "mismatch_flags": (
                        latest_eval.get("mismatch_flags", []) if latest_eval else []
                    ),
                    "uncertain_items": (
                        latest_eval.get("uncertain_items", []) if latest_eval else []
                    ),
                    "recommended_positioning": pkg.get("recommended_positioning"),
                    "primary_resume_version_id": pkg["primary_resume_version_id"],
                    "primary_positioning_focus": (
                        primary_ver.get("positioning_focus") if primary_ver else None
                    ),
                    "alternative_resume_version_id": alt_ver_id,
                    "alternative_positioning_focus": (
                        alt_ver.get("positioning_focus") if alt_ver else None
                    ),
                    "has_cover_letter": bool((pkg.get("cover_letter_text") or "").strip()),
                    "factual_validation_passed": bool(pkg["factual_validation_passed"]),
                    "approval_status": pkg["approval_status"],
                    "created_at_utc": pkg["created_at_utc"],
                }
            )
        return cards

    def inspect_package(self, package_id: str) -> dict[str, Any] | None:
        """Return complete non-PII review context for a single prepared package."""
        pkg = self.package_repo.get_application_package(package_id)
        if pkg is None:
            return None

        job_id = str(pkg["job_id"])
        candidate_id = str(pkg["candidate_id"])
        conn = self.app_repo.db_manager.connect()
        job_row = conn.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,)).fetchone()
        job_info = dict(job_row) if job_row else None
        if job_info is not None:
            job_info.pop("description", None)
        sources = self.job_repo.get_job_sources(job_id)

        latest_eval = self.eval_repo.get_latest_evaluation(job_id, candidate_id)
        primary_ver = self.package_repo.get_resume_version(
            str(pkg["primary_resume_version_id"])
        )
        alt_ver_id = pkg.get("alternative_resume_version_id")
        alt_ver = (
            self.package_repo.get_resume_version(str(alt_ver_id)) if alt_ver_id else None
        )

        linked_app = conn.execute(
            "SELECT * FROM applications WHERE package_id = ?;",
            (package_id,),
        ).fetchone()
        cover_text = pkg.get("cover_letter_text") or ""

        def _ver_summary(ver: dict[str, Any] | None) -> dict[str, Any] | None:
            if ver is None:
                return None
            return {
                "id": ver["id"],
                "positioning_type": ver["positioning_type"],
                "positioning_focus": ver.get("positioning_focus"),
                "factual_validation_passed": bool(ver["factual_validation_passed"]),
                "source_fact_count": len(ver.get("source_fact_ids") or []),
                "source_fact_ids": ver.get("source_fact_ids") or [],
                "model_run_id": ver.get("model_run_id"),
                "created_at_utc": ver.get("created_at_utc"),
            }

        return {
            "package": {
                "id": pkg["id"],
                "job_id": job_id,
                "candidate_id": candidate_id,
                "recommended_positioning": pkg.get("recommended_positioning"),
                "application_notes": pkg.get("application_notes"),
                "factual_validation_passed": bool(pkg["factual_validation_passed"]),
                "approval_status": pkg["approval_status"],
                "approved_by": pkg.get("approved_by"),
                "approved_at_utc": pkg.get("approved_at_utc"),
                "rejection_reason": pkg.get("rejection_reason"),
                "cover_letter_present": bool(cover_text.strip()),
                "cover_letter_chars": len(cover_text),
                "created_at_utc": pkg.get("created_at_utc"),
            },
            "job": job_info,
            "sources": [
                {
                    "source_name": s.get("source_name"),
                    "source_url": s.get("source_url"),
                    "discovered_at_utc": s.get("discovered_at_utc"),
                }
                for s in sources
            ],
            "evaluation": latest_eval,
            "primary_resume_version": _ver_summary(primary_ver),
            "alternative_resume_version": _ver_summary(alt_ver),
            "linked_application": (
                self.app_repo._hydrate_application(linked_app) if linked_app else None
            ),
        }

    def approve_package(
        self,
        package_id: str,
        *,
        approved_by: str,
        resume_choice: str = "primary",
        selected_resume_version_id: str | None = None,
        allow_unvalidated: bool = False,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Approve a package after resolving either primary or alternative resume version."""
        if selected_resume_version_id is not None:
            chosen_id = selected_resume_version_id.strip()
            if not chosen_id:
                raise ApprovalGateError("selected_resume_version_id must not be empty.")
        else:
            pkg = self.package_repo.get_application_package(package_id)
            if pkg is None:
                raise ValueError(f"Application package not found: {package_id}")
            choice_norm = resume_choice.strip().lower()
            if choice_norm == "primary":
                chosen_id = str(pkg["primary_resume_version_id"])
            elif choice_norm == "alternative":
                alt_id = pkg.get("alternative_resume_version_id")
                if not alt_id:
                    raise ApprovalGateError(
                        f"Package {package_id} has no alternative resume version."
                    )
                chosen_id = str(alt_id)
            else:
                raise ValueError(
                    f"Invalid resume_choice {resume_choice!r}; expected 'primary' or 'alternative'."
                )

        return self.app_repo.approve_package(
            package_id,
            approved_by=approved_by,
            selected_resume_version_id=chosen_id,
            allow_unvalidated=allow_unvalidated,
            notes=notes,
        )

    def reject_package(
        self,
        package_id: str,
        *,
        rejected_by: str,
        rejection_reason: str,
        preference_notes: str | None = None,
    ) -> dict[str, Any]:
        """Reject a prepared application package with mandatory audit reason."""
        return self.app_repo.reject_package(
            package_id,
            rejected_by=rejected_by,
            rejection_reason=rejection_reason,
            preference_notes=preference_notes,
        )
