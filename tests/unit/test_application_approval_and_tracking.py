"""Tests for Phase 6 human approval queue, application safety gates, tracking, and lineage."""

from __future__ import annotations

import importlib.util
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from applications.approval import ApprovalQueueService
from applications.tracker import ApplicationTrackerService
from core.contracts import (
    AIProviderName,
    CandidateProfile,
    CandidateSkill,
    JobEvaluationResult,
    ModelRunRecord,
    ModelRunStatus,
    NormalizedJob,
    SkillProficiency,
    WorkMode,
)
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories import (
    AIRunRepository,
    ApplicationRepository,
    ApprovalGateError,
    CandidateRepository,
    DuplicateApplicationError,
    EvaluationRepository,
    InvalidStatusTransitionError,
    JobRepository,
    ResumePackageRepository,
)


def _load_script_main(script_filename: str):
    script_path = Path(__file__).resolve().parents[2] / "scripts" / script_filename
    spec = importlib.util.spec_from_file_location(script_filename.replace(".py", ""), script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.main


def _seed_pipeline_fixtures(
    db: DatabaseManager,
    *,
    validation_passed: bool = True,
    with_ai_runs: bool = False,
) -> dict[str, str]:
    MigrationRunner(db).apply_pending()
    cand_repo = CandidateRepository(db)
    job_repo = JobRepository(db)
    eval_repo = EvaluationRepository(db)
    pkg_repo = ResumePackageRepository(db)
    ai_repo = AIRunRepository(db)

    candidate = CandidateProfile(
        id="cand_phase6",
        full_name="Synthetic Candidate",
        current_designation="DevOps Engineer",
        total_experience_years=4.0,
        target_roles=["DevOps Engineer", "SRE"],
        preferred_locations=["Bengaluru", "Remote"],
        skills=[CandidateSkill(name="Kubernetes", proficiency=SkillProficiency.PRODUCTION)],
    )
    cand_repo.upsert_profile(candidate)

    job = NormalizedJob(
        id="job_phase6_01",
        dedup_key="dedup_phase6_01",
        title="Platform SRE",
        company_name="Example Cloud Corp",
        location="Bengaluru",
        work_mode=WorkMode.HYBRID,
        required_skills=["Kubernetes", "Linux"],
        description="Operate Kubernetes clusters and Linux CI/CD automation.",
        source_name="greenhouse_example",
        source_url="https://boards.greenhouse.io/example/jobs/101",
    )
    job_repo.upsert_job_with_source(job, external_job_id="101", ats_platform="greenhouse")

    eval_run_id = None
    tailor_run_id = None
    if with_ai_runs:
        eval_run_id = "run_eval_01"
        tailor_run_id = "run_tailor_01"
        ai_repo.record_run(
            ModelRunRecord(
                id=eval_run_id,
                task_name="job_matching",
                provider_id=AIProviderName.GEMINI.value,
                model_id="gemini-4-hydrogen",
                job_id=job.id,
                started_at_utc="2026-12-15T00:00:00Z",
                status=ModelRunStatus.SUCCESS,
                request_correlation_id="corr_eval_01",
            )
        )
        ai_repo.record_run(
            ModelRunRecord(
                id=tailor_run_id,
                task_name="resume_tailoring",
                provider_id=AIProviderName.GEMINI.value,
                model_id="gemini-4-hydrogen",
                job_id=job.id,
                started_at_utc="2026-12-15T00:01:00Z",
                status=ModelRunStatus.SUCCESS,
                request_correlation_id="corr_tailor_01",
            )
        )

    eval_repo.save_evaluation(
        JobEvaluationResult(
            job_id=job.id,
            candidate_id=candidate.id,
            overall_score=86.5,
            scoring_version="1.0.0",
            should_apply=True,
            mismatch_flags=[],
            matched_skills=["Kubernetes"],
            missing_skills=["Linux"],
            uncertain_items=["Compensation undisclosed"],
            explanation="Strong Kubernetes alignment.",
            model_run_id=eval_run_id,
        ),
        [{"skill_name": "Kubernetes", "match_status": "matched_production", "weight": 1.0}],
    )

    primary_ver_id = pkg_repo.save_resume_version(
        candidate_id=candidate.id,
        base_resume_id=None,
        job_id=job.id,
        positioning_type="primary",
        positioning_focus="Kubernetes & Platform SRE",
        content_markdown="# Resume\n- Production Kubernetes operations.",
        source_fact_ids=["fact_01"],
        model_run_id=tailor_run_id,
        factual_validation_passed=validation_passed,
    )
    alt_ver_id = pkg_repo.save_resume_version(
        candidate_id=candidate.id,
        base_resume_id=None,
        job_id=job.id,
        positioning_type="alternative",
        positioning_focus="CI/CD & Infrastructure Automation",
        content_markdown="# Resume\n- Automated Kubernetes CI/CD workflows.",
        source_fact_ids=["fact_01"],
        model_run_id=tailor_run_id,
        factual_validation_passed=validation_passed,
    )
    package_id = pkg_repo.save_application_package(
        job_id=job.id,
        candidate_id=candidate.id,
        primary_resume_version_id=primary_ver_id,
        alternative_resume_version_id=alt_ver_id,
        cover_letter_text="Dear Hiring Team, excited about Platform SRE.",
        application_notes="Validation passed cleanly.",
        recommended_positioning="Kubernetes & Platform SRE",
        factual_validation_passed=validation_passed,
    )
    return {
        "candidate_id": candidate.id,
        "job_id": job.id,
        "package_id": package_id,
        "primary_version_id": primary_ver_id,
        "alternative_version_id": alt_ver_id,
        "eval_run_id": eval_run_id or "",
        "tailor_run_id": tailor_run_id or "",
    }


def test_sqlite_and_repo_block_unapproved_submission() -> None:
    db = DatabaseManager(":memory:")
    try:
        ids = _seed_pipeline_fixtures(db, validation_passed=True)
        app_repo = ApplicationRepository(db)

        # Direct SQL INSERT with status='submitted' and human_approved=0 violates CHECK constraint
        conn = db.connect()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO applications (
                    id, job_id, candidate_id, package_id, selected_resume_version_id,
                    status, human_approved, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, 'submitted', 0, ?, ?);
                """,
                (
                    "app_illegal",
                    ids["job_id"],
                    ids["candidate_id"],
                    ids["package_id"],
                    ids["primary_version_id"],
                    "2026-12-15T00:00:00Z",
                    "2026-12-15T00:00:00Z",
                ),
            )

        # Even if a draft row exists manually with human_approved=0, repo blocks submission
        with db.transaction() as tx:
            tx.execute(
                """
                INSERT INTO applications (
                    id, job_id, candidate_id, package_id, selected_resume_version_id,
                    status, human_approved, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, 'approved', 0, ?, ?);
                """,
                (
                    "app_unapproved",
                    ids["job_id"],
                    ids["candidate_id"],
                    ids["package_id"],
                    ids["primary_version_id"],
                    "2026-12-15T00:00:00Z",
                    "2026-12-15T00:00:00Z",
                ),
            )

        with pytest.raises(ApprovalGateError, match="human_approved=1"):
            app_repo.record_manual_submission("app_unapproved")
    finally:
        db.close()


def test_rejected_and_unvalidated_packages_cannot_enter_submission_flow() -> None:
    db = DatabaseManager(":memory:")
    try:
        ids = _seed_pipeline_fixtures(db, validation_passed=False)
        app_repo = ApplicationRepository(db)
        queue = ApprovalQueueService(
            ResumePackageRepository(db),
            EvaluationRepository(db),
            app_repo,
            JobRepository(db),
        )

        # Unvalidated package blocked by default
        with pytest.raises(ApprovalGateError, match="failed factual validation"):
            queue.approve_package(ids["package_id"], approved_by="candidate")

        # Rejecting package records candidate_decision + candidate_preference, never applications
        rejected = queue.reject_package(
            ids["package_id"],
            rejected_by="candidate",
            rejection_reason="Notice period incompatible",
            preference_notes="Prefer 30-day notice tolerant roles",
        )
        assert rejected["approval_status"] == "rejected"
        assert app_repo.list_applications(ids["candidate_id"]) == []

        conn = db.connect()
        fb_cats = [
            r["category"]
            for r in conn.execute(
                "SELECT category FROM feedback WHERE related_entity_id = ? ORDER BY category ASC;",
                (ids["package_id"],),
            ).fetchall()
        ]
        assert fb_cats == ["candidate_decision", "candidate_preference"]

        # Rejected package cannot later be approved or rejected again
        with pytest.raises(ApprovalGateError, match="rejected"):
            queue.approve_package(
                ids["package_id"], approved_by="candidate", allow_unvalidated=True
            )
        with pytest.raises(ApprovalGateError, match="rejected"):
            queue.reject_package(
                ids["package_id"], rejected_by="candidate", rejection_reason="Duplicate"
            )
    finally:
        db.close()


def test_duplicate_prevention_and_resume_version_integrity() -> None:
    db = DatabaseManager(":memory:")
    try:
        ids = _seed_pipeline_fixtures(db, validation_passed=True)
        pkg_repo = ResumePackageRepository(db)
        app_repo = ApplicationRepository(db)

        # Unrelated resume version from a different job cannot be bound on approval
        foreign_rver = pkg_repo.save_resume_version(
            candidate_id=ids["candidate_id"],
            base_resume_id=None,
            job_id="other_job",
            positioning_type="primary",
            positioning_focus="Other",
            content_markdown="# Resume\n- Other.",
            source_fact_ids=["fact_01"],
            factual_validation_passed=True,
        )
        with pytest.raises(ApprovalGateError, match="does not belong to package"):
            app_repo.approve_package(
                ids["package_id"],
                approved_by="candidate",
                selected_resume_version_id=foreign_rver,
            )

        # Approve choosing alternative resume version cleanly
        app = ApprovalQueueService(
            pkg_repo, EvaluationRepository(db), app_repo, JobRepository(db)
        ).approve_package(
            ids["package_id"],
            approved_by="candidate",
            resume_choice="alternative",
        )
        assert app["selected_resume_version_id"] == ids["alternative_version_id"]
        assert app["status"] == "approved"
        assert app["human_approved"] is True

        # Second package for the same (job_id, candidate_id) cannot create a duplicate application
        pkg2_id = pkg_repo.save_application_package(
            job_id=ids["job_id"],
            candidate_id=ids["candidate_id"],
            primary_resume_version_id=ids["primary_version_id"],
            recommended_positioning="Kubernetes & Platform SRE",
            factual_validation_passed=True,
        )
        with pytest.raises(DuplicateApplicationError, match="Application already exists"):
            app_repo.approve_package(pkg2_id, approved_by="candidate")
    finally:
        db.close()


def test_lifecycle_transitions_feedback_separation_and_full_lineage() -> None:
    db = DatabaseManager(":memory:")
    try:
        ids = _seed_pipeline_fixtures(db, validation_passed=True, with_ai_runs=True)
        app_repo = ApplicationRepository(db)
        queue = ApprovalQueueService(
            ResumePackageRepository(db),
            EvaluationRepository(db),
            app_repo,
            JobRepository(db),
        )
        tracker = ApplicationTrackerService(app_repo)

        cards = queue.list_queue(ids["candidate_id"])
        assert len(cards) == 1
        assert cards[0]["overall_score"] == 86.5
        assert cards[0]["has_cover_letter"] is True

        detail = queue.inspect_package(ids["package_id"])
        assert detail is not None
        assert "description" not in detail["job"]
        assert detail["primary_resume_version"]["model_run_id"] == ids["tailor_run_id"]

        app = queue.approve_package(ids["package_id"], approved_by="candidate")

        # Cannot jump approved -> interview or fake submitted via generic update_status
        with pytest.raises(InvalidStatusTransitionError):
            tracker.update_status(app["id"], new_status="interview")
        with pytest.raises(InvalidStatusTransitionError, match="record_manual_submission"):
            tracker.update_status(app["id"], new_status="submitted")

        # Valid lifecycle: approved -> submitted -> interview -> offer -> closed
        submitted = tracker.record_manual_submission(
            app["id"],
            submission_channel="company_careers_portal",
            notes="Applied directly via Greenhouse link.",
        )
        assert submitted["status"] == "submitted"
        assert submitted["submitted_at_utc"] is not None

        interview = tracker.update_status(
            app["id"],
            new_status="interview",
            employer_response_status="shortlisted_technical_round",
            notes="Recruiter scheduled technical interview.",
        )
        assert interview["status"] == "interview"
        assert interview["employer_response_status"] == "shortlisted_technical_round"

        # Invalid evidence_type is rejected
        with pytest.raises(ValueError, match="Invalid evidence_type"):
            tracker.record_feedback(app["id"], evidence_type="guesswork", outcome="maybe")

        tracker.record_feedback(
            app["id"],
            evidence_type="candidate_preference",
            outcome="strong_role_fit",
            notes="Liked the hybrid Bengaluru platform scope.",
        )

        closed = tracker.update_status(
            app["id"],
            new_status="offer",
            employer_response_status="offer_extended",
        )
        assert closed["status"] == "offer"

        # Terminal closed state rejects further transitions
        tracker.update_status(app["id"], new_status="closed")
        with pytest.raises(InvalidStatusTransitionError):
            tracker.update_status(app["id"], new_status="interview")

        # Full lineage connects outcome to selected resume, evaluation, sources, and AI runs
        lineage = tracker.get_lineage(app["id"])
        assert lineage is not None
        assert lineage["application"]["id"] == app["id"]
        assert lineage["selected_resume_version"]["id"] == ids["primary_version_id"]
        assert lineage["latest_evaluation"]["overall_score"] == 86.5
        assert len(lineage["job_sources"]) == 1
        run_ids = {r["id"] for r in lineage["ai_model_runs"]}
        assert {ids["eval_run_id"], ids["tailor_run_id"]}.issubset(run_ids)
        assert [e["event_type"] for e in lineage["events"]] == [
            "package_approved",
            "manual_submission_recorded",
            "status_updated",
            "status_updated",
            "status_updated",
        ]
        assert set(lineage["feedback_by_evidence_type"].keys()) == {
            "candidate_preference",
            "candidate_decision",
            "employer_outcome",
        }
        assert len(lineage["feedback_by_evidence_type"]["candidate_decision"]) == 1
        assert len(lineage["feedback_by_evidence_type"]["candidate_preference"]) == 1
        assert len(lineage["feedback_by_evidence_type"]["employer_outcome"]) == 2
    finally:
        db.close()


def test_phase6_clis_end_to_end_and_no_pii_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    approval_cli_main = _load_script_main("approval_queue.py")
    track_cli_main = _load_script_main("track_application.py")
    db_path = tmp_path / "phase6_cli.db"
    db = DatabaseManager(db_path)
    try:
        ids = _seed_pipeline_fixtures(db, validation_passed=True, with_ai_runs=True)
    finally:
        db.close()

    assert (
        approval_cli_main(
            ["list", "--db", str(db_path), "--candidate-id", ids["candidate_id"]]
        )
        == 0
    )
    assert approval_cli_main(["inspect", ids["package_id"], "--db", str(db_path)]) == 0
    assert (
        approval_cli_main(
            [
                "approve",
                ids["package_id"],
                "--db",
                str(db_path),
                "--approved-by",
                "candidate",
                "--resume",
                "primary",
            ]
        )
        == 0
    )

    db_check = DatabaseManager(db_path)
    try:
        app_id = ApplicationRepository(db_check).list_applications(ids["candidate_id"])[0]["id"]
    finally:
        db_check.close()

    assert (
        track_cli_main(
            ["submit", app_id, "--db", str(db_path), "--channel", "careers_portal"]
        )
        == 0
    )
    assert (
        track_cli_main(
            [
                "update",
                app_id,
                "--db",
                str(db_path),
                "--status",
                "interview",
                "--employer-response",
                "phone_screen",
            ]
        )
        == 0
    )
    assert (
        track_cli_main(
            [
                "feedback",
                app_id,
                "--db",
                str(db_path),
                "--evidence-type",
                "candidate_preference",
                "--outcome",
                "positive",
            ]
        )
        == 0
    )
    assert track_cli_main(["lineage", app_id, "--db", str(db_path)]) == 0
    assert (
        track_cli_main(
            ["list", "--db", str(db_path), "--candidate-id", ids["candidate_id"]]
        )
        == 0
    )
    assert (
        track_cli_main(
            ["summary", "--db", str(db_path), "--candidate-id", ids["candidate_id"]]
        )
        == 0
    )

    out = capsys.readouterr().out
    assert "Synthetic Candidate" not in out
    assert "Approval queue" in out
    assert f"Submitted application={app_id} status=submitted" in out
    assert f"Lineage [{app_id}]" in out
    assert "ai_runs=2" in out


def test_no_circular_import_when_applications_or_matching_imported_first() -> None:
    wt_src = str(Path(__file__).resolve().parents[2] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = wt_src
    proc = subprocess.run(
        [sys.executable, "-c", "import applications, matching, normalisation"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_qa_regressions_lineage_isolation_and_correlation_chain() -> None:
    db = DatabaseManager(":memory:")
    try:
        ids = _seed_pipeline_fixtures(db, validation_passed=True, with_ai_runs=True)
        cand_repo = CandidateRepository(db)
        ai_repo = AIRunRepository(db)
        eval_repo = EvaluationRepository(db)
        pkg_repo = ResumePackageRepository(db)
        app_repo = ApplicationRepository(db)

        # Primary failed + fallback succeeded sharing corr_tailor_01 for Candidate A
        ai_repo.record_run(
            ModelRunRecord(
                id="run_tailor_01_primary_fail",
                task_name="resume_tailoring",
                provider_id=AIProviderName.GEMINI.value,
                model_id="gemini-4-hydrogen",
                job_id=ids["job_id"],
                started_at_utc="2026-12-15T00:00:55Z",
                status=ModelRunStatus.FAILURE,
                request_correlation_id="corr_tailor_01",
            )
        )

        # Second candidate running AI against the SAME job_id (must NOT leak!)
        cand_repo.upsert_profile(CandidateProfile(id="cand_other", full_name="Other Synth"))
        ai_repo.record_run(
            ModelRunRecord(
                id="run_other_cand_01",
                task_name="job_matching",
                provider_id=AIProviderName.OPENROUTER.value,
                model_id="deepseek/deepseek-v4.1-flash",
                job_id=ids["job_id"],
                started_at_utc="2026-12-15T00:02:00Z",
                status=ModelRunStatus.SUCCESS,
                request_correlation_id="corr_other_01",
            )
        )
        eval_repo.save_evaluation(
            JobEvaluationResult(
                job_id=ids["job_id"],
                candidate_id="cand_other",
                overall_score=70.0,
                scoring_version="1.0.0",
                should_apply=True,
                explanation="Other candidate eval.",
                model_run_id="run_other_cand_01",
            ),
            [],
        )

        # Unlinked stale/rejected attempt for Candidate A on the same job_id (must NOT leak!)
        ai_repo.record_run(
            ModelRunRecord(
                id="run_stale_pkg_01",
                task_name="resume_tailoring",
                provider_id=AIProviderName.GEMINI.value,
                model_id="gemini-4-hydrogen",
                job_id=ids["job_id"],
                started_at_utc="2026-12-15T00:03:00Z",
                status=ModelRunStatus.SUCCESS,
                request_correlation_id="corr_stale_01",
            )
        )
        stale_rver = pkg_repo.save_resume_version(
            candidate_id=ids["candidate_id"],
            base_resume_id=None,
            job_id=ids["job_id"],
            positioning_type="primary",
            positioning_focus="Stale",
            content_markdown="# Resume\n- Stale bullet.",
            source_fact_ids=["fact_01"],
            model_run_id="run_stale_pkg_01",
            factual_validation_passed=True,
        )
        pkg_repo.save_application_package(
            job_id=ids["job_id"],
            candidate_id=ids["candidate_id"],
            primary_resume_version_id=stale_rver,
            recommended_positioning="Stale",
            factual_validation_passed=True,
        )

        app = app_repo.approve_package(ids["package_id"], approved_by="candidate")
        lineage = app_repo.get_application_lineage(app["id"])
        assert lineage is not None
        run_ids = {r["id"] for r in lineage["ai_model_runs"]}
        assert {
            ids["eval_run_id"],
            ids["tailor_run_id"],
            "run_tailor_01_primary_fail",
        } == run_ids
        assert "run_other_cand_01" not in run_ids
        assert "run_stale_pkg_01" not in run_ids
    finally:
        db.close()


def test_qa_regressions_validation_empty_args_state_and_cli_errors(tmp_path: Path) -> None:
    db_path = tmp_path / "phase6_qa.db"
    db = DatabaseManager(db_path)
    try:
        ids = _seed_pipeline_fixtures(db, validation_passed=False)
        cand_repo = CandidateRepository(db)
        pkg_repo = ResumePackageRepository(db)
        app_repo = ApplicationRepository(db)
        queue = ApprovalQueueService(
            pkg_repo, EvaluationRepository(db), app_repo, JobRepository(db)
        )

        # Empty approved_by / selected_resume_version_id='' rejected
        with pytest.raises(ApprovalGateError, match="approved_by"):
            app_repo.approve_package(ids["package_id"], approved_by="   ")
        with pytest.raises(ApprovalGateError, match="selected_resume_version_id"):
            app_repo.approve_package(
                ids["package_id"],
                approved_by="candidate",
                selected_resume_version_id="",
                allow_unvalidated=True,
            )
        with pytest.raises(ApprovalGateError, match="selected_resume_version_id"):
            queue.approve_package(
                ids["package_id"],
                approved_by="candidate",
                resume_choice="alternative",
                selected_resume_version_id="",
                allow_unvalidated=True,
            )

        # Resume version unvalidated even when package says passed=True
        pkg_inconsistent = pkg_repo.save_application_package(
            job_id=ids["job_id"],
            candidate_id=ids["candidate_id"],
            primary_resume_version_id=ids["primary_version_id"],
            recommended_positioning="Primary",
            factual_validation_passed=True,
        )
        with pytest.raises(ApprovalGateError, match="Selected resume version"):
            app_repo.approve_package(pkg_inconsistent, approved_by="candidate")

        # Other-candidate resume_version rejected
        cand_repo.upsert_profile(CandidateProfile(id="cand_b"))
        other_rver = pkg_repo.save_resume_version(
            candidate_id="cand_b",
            base_resume_id=None,
            job_id=ids["job_id"],
            positioning_type="primary",
            positioning_focus="Other",
            content_markdown="# Resume\n- Other.",
            source_fact_ids=["fact_01"],
            factual_validation_passed=True,
        )
        with db.transaction() as tx:
            tx.execute(
                "UPDATE application_packages SET alternative_resume_version_id = ? WHERE id = ?;",
                (other_rver, pkg_inconsistent),
            )
        with pytest.raises(ApprovalGateError, match="belongs to another candidate"):
            app_repo.approve_package(
                pkg_inconsistent,
                approved_by="candidate",
                selected_resume_version_id=other_rver,
            )

        # Empty rejection fields fail, while explicit allow_unvalidated=True succeeds
        with pytest.raises(ApprovalGateError, match="rejected_by"):
            app_repo.reject_package(ids["package_id"], rejected_by="", rejection_reason="skip")
        with pytest.raises(ApprovalGateError, match="rejection_reason"):
            app_repo.reject_package(
                ids["package_id"], rejected_by="candidate", rejection_reason="  "
            )

        app = app_repo.approve_package(
            ids["package_id"], approved_by="candidate", allow_unvalidated=True
        )
        with pytest.raises(ApprovalGateError, match="already 'approved'|approved"):
            app_repo.reject_package(
                ids["package_id"], rejected_by="candidate", rejection_reason="Too late"
            )

        # Invalid submitted_at_utc fails cleanly
        with pytest.raises(ValueError, match="Invalid submitted_at_utc"):
            app_repo.record_manual_submission(app["id"], submitted_at_utc="not-a-date")
        with pytest.raises(ValueError, match="Invalid submitted_at_utc"):
            app_repo.record_manual_submission(app["id"], submitted_at_utc="   ")

        # Corrupt linked package status / mismatched resume version blocked on manual submission
        with db.transaction() as tx:
            tx.execute(
                "UPDATE application_packages SET approval_status = 'rejected' WHERE id = ?;",
                (ids["package_id"],),
            )
        with pytest.raises(ApprovalGateError, match="is not approved"):
            app_repo.record_manual_submission(app["id"])
        with db.transaction() as tx:
            tx.execute(
                "UPDATE application_packages SET approval_status = 'approved' WHERE id = ?;",
                (ids["package_id"],),
            )

        # Valid non-UTC timestamp normalizes to UTC 'Z'
        submitted = app_repo.record_manual_submission(
            app["id"], submitted_at_utc="2026-12-15T12:30:00+05:30"
        )
        assert submitted["submitted_at_utc"] == "2026-12-15T07:00:00Z"

        # Whitespace employer_response_status must not wipe existing response
        app_repo.update_application_status(
            app["id"],
            new_status="interview",
            employer_response_status="technical_round",
        )
        preserved = app_repo.update_application_status(
            app["id"],
            new_status="offer",
            employer_response_status="   ",
        )
        assert preserved["employer_response_status"] == "technical_round"
    finally:
        db.close()

    # CLI negative exit codes
    approval_cli_main = _load_script_main("approval_queue.py")
    track_cli_main = _load_script_main("track_application.py")
    assert approval_cli_main(["inspect", "pkg_missing", "--db", str(db_path)]) == 1
    assert (
        approval_cli_main(
            ["reject", ids["package_id"], "--db", str(db_path), "--reason", "Already approved"]
        )
        == 1
    )
    assert track_cli_main(["lineage", "app_missing", "--db", str(db_path)]) == 1
    assert track_cli_main(["submit", app["id"], "--db", str(db_path)]) == 1
