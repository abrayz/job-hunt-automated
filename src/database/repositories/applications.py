"""Repository for human approval queues, manual application tracking, and outcome lineage."""

from __future__ import annotations

import json
import uuid
from typing import Any

from core.contracts import ApplicationStatus, utc_now_iso
from core.timestamps import parse_utc_timestamp
from database.connection import DatabaseManager

VALID_EVIDENCE_TYPES = frozenset(
    {
        "candidate_preference",
        "candidate_decision",
        "employer_outcome",
    }
)

VALID_STATUS_TRANSITIONS: dict[str, frozenset[str]] = {
    ApplicationStatus.APPROVED.value: frozenset({ApplicationStatus.CLOSED.value}),
    ApplicationStatus.SUBMITTED.value: frozenset(
        {
            ApplicationStatus.INTERVIEW.value,
            ApplicationStatus.OFFER.value,
            ApplicationStatus.CLOSED.value,
        }
    ),
    ApplicationStatus.INTERVIEW.value: frozenset(
        {
            ApplicationStatus.OFFER.value,
            ApplicationStatus.CLOSED.value,
        }
    ),
    ApplicationStatus.OFFER.value: frozenset({ApplicationStatus.CLOSED.value}),
    ApplicationStatus.CLOSED.value: frozenset(),
}


class ApprovalGateError(ValueError):
    """Raised when an operation violates human approval or package validation gates."""


class DuplicateApplicationError(ValueError):
    """Raised when attempting to create a duplicate application for (job_id, candidate_id)."""


class InvalidStatusTransitionError(ValueError):
    """Raised when attempting an illegal application status transition."""


class ApplicationRepository:
    """Persists approval decisions, manually submitted applications, events, and lineage."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager

    @staticmethod
    def _hydrate_application(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["human_approved"] = bool(item["human_approved"])
        return item

    @staticmethod
    def _insert_event_in_tx(
        conn: Any,
        application_id: str,
        event_type: str,
        event_data: dict[str, Any],
        created_at: str,
    ) -> str:
        event_id = f"appevt_{uuid.uuid4().hex[:12]}"
        conn.execute(
            """
            INSERT INTO application_events (
                id, application_id, event_type, event_data_json, created_at_utc
            ) VALUES (?, ?, ?, ?, ?);
            """,
            (
                event_id,
                application_id,
                event_type,
                json.dumps(event_data, ensure_ascii=False),
                created_at,
            ),
        )
        return event_id

    @staticmethod
    def _insert_feedback_in_tx(
        conn: Any,
        application_id: str,
        evidence_type: str,
        outcome: str,
        notes: str | None,
        created_at: str,
    ) -> str:
        if evidence_type not in VALID_EVIDENCE_TYPES:
            valid = sorted(VALID_EVIDENCE_TYPES)
            raise ValueError(f"Invalid evidence_type {evidence_type!r}; expected one of {valid}.")
        cleaned_outcome = outcome.strip()
        if not cleaned_outcome:
            raise ValueError("outcome must not be empty.")
        fb_id = f"appfb_{uuid.uuid4().hex[:12]}"
        conn.execute(
            """
            INSERT INTO application_feedback (
                id, application_id, evidence_type, outcome, notes, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?);
            """,
            (fb_id, application_id, evidence_type, cleaned_outcome, notes, created_at),
        )
        return fb_id

    def approve_package(
        self,
        package_id: str,
        *,
        approved_by: str,
        selected_resume_version_id: str | None = None,
        allow_unvalidated: bool = False,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Explicitly approve a pending_approval package and create an approved application."""
        approver = approved_by.strip()
        if not approver:
            raise ApprovalGateError("approved_by must not be empty.")

        now = utc_now_iso()
        with self.db_manager.transaction() as conn:
            pkg = conn.execute(
                "SELECT * FROM application_packages WHERE id = ?;",
                (package_id,),
            ).fetchone()
            if pkg is None:
                raise ValueError(f"Application package not found: {package_id}")

            pkg_status = str(pkg["approval_status"])
            if pkg_status != ApplicationStatus.PENDING_APPROVAL.value:
                raise ApprovalGateError(
                    f"Package {package_id} cannot be approved from state {pkg_status!r}."
                )

            if not bool(pkg["factual_validation_passed"]) and not allow_unvalidated:
                raise ApprovalGateError(
                    f"Package {package_id} failed factual validation; pass "
                    "allow_unvalidated=True only after manual verification."
                )

            allowed_versions = {
                str(v)
                for v in (
                    pkg["primary_resume_version_id"],
                    pkg["alternative_resume_version_id"],
                )
                if v
            }
            if selected_resume_version_id is not None:
                chosen_version_id = selected_resume_version_id.strip()
                if not chosen_version_id:
                    raise ApprovalGateError("selected_resume_version_id must not be empty.")
            else:
                chosen_version_id = str(pkg["primary_resume_version_id"])
            if chosen_version_id not in allowed_versions:
                raise ApprovalGateError(
                    f"Selected resume version {chosen_version_id!r} does not belong to "
                    f"package {package_id}."
                )

            rver = conn.execute(
                """
                SELECT id, candidate_id, job_id, factual_validation_passed
                FROM resume_versions
                WHERE id = ?;
                """,
                (chosen_version_id,),
            ).fetchone()
            if rver is None:
                raise ApprovalGateError(f"Resume version not found: {chosen_version_id}")
            if not bool(rver["factual_validation_passed"]) and not allow_unvalidated:
                raise ApprovalGateError(
                    f"Selected resume version {chosen_version_id} failed factual validation; "
                    "pass allow_unvalidated=True only after manual verification."
                )
            if str(rver["candidate_id"]) != str(pkg["candidate_id"]):
                raise ApprovalGateError(
                    f"Resume version {chosen_version_id} belongs to another candidate."
                )
            if rver["job_id"] is not None and str(rver["job_id"]) != str(pkg["job_id"]):
                raise ApprovalGateError(
                    f"Resume version {chosen_version_id} does not match job {pkg['job_id']}."
                )

            existing = conn.execute(
                "SELECT id FROM applications WHERE job_id = ? AND candidate_id = ?;",
                (pkg["job_id"], pkg["candidate_id"]),
            ).fetchone()
            if existing is not None:
                raise DuplicateApplicationError(
                    f"Application already exists for job {pkg['job_id']} and "
                    f"candidate {pkg['candidate_id']}: {existing['id']}"
                )

            cursor = conn.execute(
                """
                UPDATE application_packages
                SET approval_status = 'approved',
                    approved_by = ?,
                    approved_at_utc = ?
                WHERE id = ? AND approval_status = 'pending_approval';
                """,
                (approver, now, package_id),
            )
            if cursor.rowcount == 0:
                raise ApprovalGateError(
                    f"Package {package_id} could not transition from pending_approval."
                )

            application_id = f"app_{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO applications (
                    id, job_id, candidate_id, package_id, selected_resume_version_id,
                    status, human_approved, submitted_at_utc, employer_response_status,
                    notes, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, 1, NULL, NULL, ?, ?, ?);
                """,
                (
                    application_id,
                    pkg["job_id"],
                    pkg["candidate_id"],
                    package_id,
                    chosen_version_id,
                    ApplicationStatus.APPROVED.value,
                    notes,
                    now,
                    now,
                ),
            )

            self._insert_event_in_tx(
                conn,
                application_id,
                "package_approved",
                {
                    "package_id": package_id,
                    "approved_by": approver,
                    "selected_resume_version_id": chosen_version_id,
                    "allow_unvalidated": bool(allow_unvalidated),
                },
                now,
            )
            self._insert_feedback_in_tx(
                conn,
                application_id,
                "candidate_decision",
                "approved",
                notes,
                now,
            )

            row = conn.execute(
                "SELECT * FROM applications WHERE id = ?;",
                (application_id,),
            ).fetchone()
            return self._hydrate_application(row)

    def reject_package(
        self,
        package_id: str,
        *,
        rejected_by: str,
        rejection_reason: str,
        preference_notes: str | None = None,
    ) -> dict[str, Any]:
        """Explicitly reject a pending_approval package without creating an application."""
        actor = rejected_by.strip()
        reason = rejection_reason.strip()
        if not actor:
            raise ApprovalGateError("rejected_by must not be empty.")
        if not reason:
            raise ApprovalGateError("rejection_reason must not be empty.")

        now = utc_now_iso()
        with self.db_manager.transaction() as conn:
            pkg = conn.execute(
                "SELECT * FROM application_packages WHERE id = ?;",
                (package_id,),
            ).fetchone()
            if pkg is None:
                raise ValueError(f"Application package not found: {package_id}")

            pkg_status = str(pkg["approval_status"])
            if pkg_status != ApplicationStatus.PENDING_APPROVAL.value:
                raise ApprovalGateError(
                    f"Package {package_id} cannot be rejected from state {pkg_status!r}."
                )

            cursor = conn.execute(
                """
                UPDATE application_packages
                SET approval_status = 'rejected',
                    approved_by = ?,
                    approved_at_utc = ?,
                    rejection_reason = ?
                WHERE id = ? AND approval_status = 'pending_approval';
                """,
                (actor, now, reason, package_id),
            )
            if cursor.rowcount == 0:
                raise ApprovalGateError(
                    f"Package {package_id} could not transition from pending_approval."
                )

            conn.execute(
                """
                INSERT INTO feedback (
                    id, related_entity_type, related_entity_id, category,
                    payload_json, created_at_utc
                ) VALUES (?, 'application_package', ?, 'candidate_decision', ?, ?);
                """,
                (
                    f"fb_{uuid.uuid4().hex[:12]}",
                    package_id,
                    json.dumps(
                        {
                            "decision": "rejected",
                            "rejected_by": actor,
                            "reason": reason,
                            "job_id": pkg["job_id"],
                            "candidate_id": pkg["candidate_id"],
                        },
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )

            if preference_notes and preference_notes.strip():
                conn.execute(
                    """
                    INSERT INTO feedback (
                        id, related_entity_type, related_entity_id, category,
                        payload_json, created_at_utc
                    ) VALUES (?, 'application_package', ?, 'candidate_preference', ?, ?);
                    """,
                    (
                        f"fb_{uuid.uuid4().hex[:12]}",
                        package_id,
                        json.dumps(
                            {
                                "notes": preference_notes.strip(),
                                "job_id": pkg["job_id"],
                                "candidate_id": pkg["candidate_id"],
                            },
                            ensure_ascii=False,
                        ),
                        now,
                    ),
                )

            updated = conn.execute(
                "SELECT * FROM application_packages WHERE id = ?;",
                (package_id,),
            ).fetchone()
            item = dict(updated)
            item["factual_validation_passed"] = bool(item["factual_validation_passed"])
            return item

    def record_manual_submission(
        self,
        application_id: str,
        *,
        submitted_at_utc: str | None = None,
        submission_channel: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Record a manual submission for a human-approved application."""
        now = utc_now_iso()
        if submitted_at_utc is not None:
            parsed_ts = parse_utc_timestamp(submitted_at_utc)
            if parsed_ts is None:
                raise ValueError(
                    f"Invalid submitted_at_utc timestamp {submitted_at_utc!r}; "
                    "expected ISO-8601 UTC or parseable timestamp."
                )
            submitted_ts = parsed_ts
        else:
            submitted_ts = now

        with self.db_manager.transaction() as conn:
            app_row = conn.execute(
                "SELECT * FROM applications WHERE id = ?;",
                (application_id,),
            ).fetchone()
            if app_row is None:
                raise ValueError(f"Application not found: {application_id}")

            if not bool(app_row["human_approved"]):
                raise ApprovalGateError(
                    f"Application {application_id} does not have human_approved=1."
                )

            current_status = str(app_row["status"])
            if current_status != ApplicationStatus.APPROVED.value:
                raise InvalidStatusTransitionError(
                    f"Cannot record manual submission from status {current_status!r}; "
                    "application must be in 'approved' state."
                )

            pkg = conn.execute(
                "SELECT * FROM application_packages WHERE id = ?;",
                (app_row["package_id"],),
            ).fetchone()
            if pkg is None or str(pkg["approval_status"]) != ApplicationStatus.APPROVED.value:
                raise ApprovalGateError(
                    f"Linked package {app_row['package_id']} is not approved."
                )

            allowed_versions = {
                str(v)
                for v in (
                    pkg["primary_resume_version_id"],
                    pkg["alternative_resume_version_id"],
                )
                if v
            }
            if str(app_row["selected_resume_version_id"]) not in allowed_versions:
                raise ApprovalGateError(
                    f"Application {application_id} references resume version "
                    f"{app_row['selected_resume_version_id']!r} not linked to package."
                )

            cursor = conn.execute(
                """
                UPDATE applications
                SET status = 'submitted',
                    submitted_at_utc = ?,
                    notes = COALESCE(?, notes),
                    updated_at_utc = ?
                WHERE id = ? AND status = 'approved' AND human_approved = 1;
                """,
                (submitted_ts, notes, now, application_id),
            )
            if cursor.rowcount == 0:
                raise ApprovalGateError(
                    f"Application {application_id} could not transition to 'submitted'."
                )

            self._insert_event_in_tx(
                conn,
                application_id,
                "manual_submission_recorded",
                {
                    "submitted_at_utc": submitted_ts,
                    "submission_channel": submission_channel,
                    "selected_resume_version_id": app_row["selected_resume_version_id"],
                    "notes": notes,
                },
                now,
            )

            updated = conn.execute(
                "SELECT * FROM applications WHERE id = ?;",
                (application_id,),
            ).fetchone()
            return self._hydrate_application(updated)

    def update_application_status(
        self,
        application_id: str,
        *,
        new_status: ApplicationStatus | str,
        employer_response_status: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Transition an application through valid post-approval lifecycle statuses."""
        target = (
            new_status.value
            if isinstance(new_status, ApplicationStatus)
            else str(new_status).strip().lower()
        )
        if target == ApplicationStatus.SUBMITTED.value:
            raise InvalidStatusTransitionError(
                "Use record_manual_submission() to transition an application to 'submitted'."
            )

        now = utc_now_iso()
        with self.db_manager.transaction() as conn:
            app_row = conn.execute(
                "SELECT * FROM applications WHERE id = ?;",
                (application_id,),
            ).fetchone()
            if app_row is None:
                raise ValueError(f"Application not found: {application_id}")

            current = str(app_row["status"])
            allowed = VALID_STATUS_TRANSITIONS.get(current, frozenset())
            if target not in allowed:
                raise InvalidStatusTransitionError(
                    f"Invalid transition {current!r} -> {target!r}; "
                    f"allowed targets: {sorted(allowed)}."
                )

            cleaned_resp = (employer_response_status or "").strip() or None
            conn.execute(
                """
                UPDATE applications
                SET status = ?,
                    employer_response_status = COALESCE(?, employer_response_status),
                    notes = COALESCE(?, notes),
                    updated_at_utc = ?
                WHERE id = ?;
                """,
                (target, cleaned_resp, notes, now, application_id),
            )

            self._insert_event_in_tx(
                conn,
                application_id,
                "status_updated",
                {
                    "from_status": current,
                    "to_status": target,
                    "employer_response_status": cleaned_resp,
                    "notes": notes,
                },
                now,
            )

            if cleaned_resp:
                self._insert_feedback_in_tx(
                    conn,
                    application_id,
                    "employer_outcome",
                    cleaned_resp,
                    notes,
                    now,
                )

            updated = conn.execute(
                "SELECT * FROM applications WHERE id = ?;",
                (application_id,),
            ).fetchone()
            return self._hydrate_application(updated)

    def record_feedback(
        self,
        application_id: str,
        *,
        evidence_type: str,
        outcome: str,
        notes: str | None = None,
    ) -> str:
        """Record separated candidate preference, decision, or employer outcome feedback."""
        now = utc_now_iso()
        with self.db_manager.transaction() as conn:
            app_row = conn.execute(
                "SELECT id FROM applications WHERE id = ?;",
                (application_id,),
            ).fetchone()
            if app_row is None:
                raise ValueError(f"Application not found: {application_id}")
            return self._insert_feedback_in_tx(
                conn,
                application_id,
                evidence_type.strip(),
                outcome,
                notes,
                now,
            )

    def get_application(self, application_id: str) -> dict[str, Any] | None:
        """Fetch an application row by ID with job context."""
        conn = self.db_manager.connect()
        row = conn.execute(
            """
            SELECT
                a.*,
                j.title AS job_title,
                j.company_name AS company_name,
                j.primary_url AS primary_url,
                j.location AS job_location,
                j.work_mode AS job_work_mode
            FROM applications a
            JOIN jobs j ON j.id = a.job_id
            WHERE a.id = ?;
            """,
            (application_id,),
        ).fetchone()
        return self._hydrate_application(row) if row else None

    def list_applications(
        self,
        candidate_id: str,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List applications for a candidate joined with job metadata."""
        conn = self.db_manager.connect()
        clauses = ["a.candidate_id = ?"]
        params: list[Any] = [candidate_id]
        if status is not None:
            clauses.append("a.status = ?")
            params.append(status.strip().lower())
        params.append(limit)
        where_sql = " AND ".join(clauses)
        rows = conn.execute(
            f"""
            SELECT
                a.*,
                j.title AS job_title,
                j.company_name AS company_name,
                j.primary_url AS primary_url
            FROM applications a
            JOIN jobs j ON j.id = a.job_id
            WHERE {where_sql}
            ORDER BY a.updated_at_utc DESC, a.rowid DESC
            LIMIT ?;
            """,
            tuple(params),
        ).fetchall()
        return [self._hydrate_application(r) for r in rows]

    def get_application_events(self, application_id: str) -> list[dict[str, Any]]:
        """Return ordered lifecycle audit events for an application."""
        conn = self.db_manager.connect()
        rows = conn.execute(
            """
            SELECT * FROM application_events
            WHERE application_id = ?
            ORDER BY created_at_utc ASC, rowid ASC;
            """,
            (application_id,),
        ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["event_data"] = json.loads(item.get("event_data_json") or "{}")
            results.append(item)
        return results

    def get_application_feedback(self, application_id: str) -> list[dict[str, Any]]:
        """Return separated evidence-typed feedback entries for an application."""
        conn = self.db_manager.connect()
        rows = conn.execute(
            """
            SELECT * FROM application_feedback
            WHERE application_id = ?
            ORDER BY created_at_utc ASC, rowid ASC;
            """,
            (application_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def summary_counts(self, candidate_id: str) -> dict[str, Any]:
        """Compute aggregate package approval and application lifecycle counts."""
        conn = self.db_manager.connect()
        pkg_rows = conn.execute(
            """
            SELECT approval_status, COUNT(*) AS cnt
            FROM application_packages
            WHERE candidate_id = ?
            GROUP BY approval_status;
            """,
            (candidate_id,),
        ).fetchall()
        app_rows = conn.execute(
            """
            SELECT status, COUNT(*) AS cnt
            FROM applications
            WHERE candidate_id = ?
            GROUP BY status;
            """,
            (candidate_id,),
        ).fetchall()
        return {
            "candidate_id": candidate_id,
            "packages_by_approval_status": {
                str(r["approval_status"]): int(r["cnt"]) for r in pkg_rows
            },
            "applications_by_status": {str(r["status"]): int(r["cnt"]) for r in app_rows},
        }

    def get_application_lineage(self, application_id: str) -> dict[str, Any] | None:
        """Assemble full end-to-end lineage connecting outcomes to resumes and AI model runs."""
        app = self.get_application(application_id)
        if app is None:
            return None

        conn = self.db_manager.connect()
        job_row = conn.execute("SELECT * FROM jobs WHERE id = ?;", (app["job_id"],)).fetchone()
        source_rows = conn.execute(
            "SELECT * FROM job_sources WHERE job_id = ? ORDER BY discovered_at_utc ASC;",
            (app["job_id"],),
        ).fetchall()

        pkg_row = conn.execute(
            "SELECT * FROM application_packages WHERE id = ?;",
            (app["package_id"],),
        ).fetchone()
        pkg = dict(pkg_row) if pkg_row else None
        if pkg is not None:
            pkg["factual_validation_passed"] = bool(pkg["factual_validation_passed"])

        def _fetch_rver(version_id: str | None) -> dict[str, Any] | None:
            if not version_id:
                return None
            r = conn.execute(
                "SELECT * FROM resume_versions WHERE id = ?;",
                (version_id,),
            ).fetchone()
            if r is None:
                return None
            d = dict(r)
            d["source_fact_ids"] = json.loads(d.get("source_facts_json") or "[]")
            d["factual_validation_passed"] = bool(d["factual_validation_passed"])
            return d

        selected_rver = _fetch_rver(str(app["selected_resume_version_id"]))
        primary_rver = _fetch_rver(pkg["primary_resume_version_id"]) if pkg else None
        alternative_rver = _fetch_rver(pkg.get("alternative_resume_version_id")) if pkg else None

        eval_row = conn.execute(
            """
            SELECT * FROM job_evaluations
            WHERE job_id = ? AND candidate_id = ?
            ORDER BY created_at_utc DESC, rowid DESC
            LIMIT 1;
            """,
            (app["job_id"], app["candidate_id"]),
        ).fetchone()
        latest_eval = None
        if eval_row is not None:
            latest_eval = dict(eval_row)
            latest_eval["should_apply"] = bool(latest_eval["should_apply"])
            latest_eval["mismatch_flags"] = json.loads(
                latest_eval.get("mismatch_flags_json") or "[]"
            )
            latest_eval["uncertain_items"] = json.loads(
                latest_eval.get("uncertain_items_json") or "[]"
            )
            sm_rows = conn.execute(
                """
                SELECT id, evaluation_id, skill_name, match_status, weight
                FROM job_skill_matches
                WHERE evaluation_id = ?
                ORDER BY skill_name ASC;
                """,
                (latest_eval["id"],),
            ).fetchall()
            latest_eval["skill_matches"] = [dict(r) for r in sm_rows]

        linked_run_ids = {
            str(rid)
            for rid in (
                latest_eval.get("model_run_id") if latest_eval else None,
                selected_rver.get("model_run_id") if selected_rver else None,
                selected_rver.get("validation_model_run_id") if selected_rver else None,
                primary_rver.get("model_run_id") if primary_rver else None,
                primary_rver.get("validation_model_run_id") if primary_rver else None,
                alternative_rver.get("model_run_id") if alternative_rver else None,
                alternative_rver.get("validation_model_run_id") if alternative_rver else None,
                pkg.get("cover_letter_model_run_id") if pkg else None,
            )
            if rid
        }

        where_parts = [
            "application_id = ?",
            "application_package_id = ?",
        ]
        params: list[Any] = [application_id, app["package_id"]]
        if linked_run_ids:
            placeholders = ", ".join("?" for _ in linked_run_ids)
            sorted_ids = sorted(linked_run_ids)
            where_parts.append(f"id IN ({placeholders})")
            params.extend(sorted_ids)
            where_parts.append(f"request_correlation_id IN ({placeholders})")
            params.extend(sorted_ids)
            where_parts.append(
                f"request_correlation_id IN ("
                f"SELECT request_correlation_id FROM ai_model_runs WHERE id IN ({placeholders})"
                f")"
            )
            params.extend(sorted_ids)

        run_rows = conn.execute(
            f"""
            SELECT * FROM ai_model_runs
            WHERE {" OR ".join(where_parts)}
            ORDER BY started_at_utc ASC, rowid ASC;
            """,
            tuple(params),
        ).fetchall()

        events = self.get_application_events(application_id)
        feedback_rows = self.get_application_feedback(application_id)
        feedback_by_type: dict[str, list[dict[str, Any]]] = {
            "candidate_preference": [],
            "candidate_decision": [],
            "employer_outcome": [],
        }
        for fb in feedback_rows:
            ev_type = str(fb["evidence_type"])
            feedback_by_type.setdefault(ev_type, []).append(fb)

        return {
            "application": app,
            "job": dict(job_row) if job_row else None,
            "job_sources": [dict(r) for r in source_rows],
            "package": pkg,
            "selected_resume_version": selected_rver,
            "primary_resume_version": primary_rver,
            "alternative_resume_version": alternative_rver,
            "latest_evaluation": latest_eval,
            "ai_model_runs": [dict(r) for r in run_rows],
            "events": events,
            "feedback": feedback_rows,
            "feedback_by_evidence_type": feedback_by_type,
        }
