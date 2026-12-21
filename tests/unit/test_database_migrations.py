"""Tests for SQLite migrations, schema integrity, and application safety constraints."""

from __future__ import annotations

import sqlite3

import pytest

from core.contracts import CandidateProfile, CandidateSkill, SkillProficiency, WorkMode
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.candidates import CandidateRepository


def test_migrations_apply_idempotently() -> None:
    db = DatabaseManager(":memory:")
    try:
        runner = MigrationRunner(db)
        first = runner.apply_pending()
        second = runner.apply_pending()
        assert first == ["0001", "0002", "0003"]
        assert second == []

        conn = db.connect()
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table';"
            ).fetchall()
        }
        expected = {
            "candidate_profiles",
            "candidate_skills",
            "candidate_experience",
            "resumes",
            "resume_versions",
            "resume_facts",
            "companies",
            "jobs",
            "job_sources",
            "job_evaluations",
            "job_skill_matches",
            "application_packages",
            "applications",
            "application_events",
            "application_feedback",
            "ai_providers",
            "ai_models",
            "ai_routing_versions",
            "ai_task_configs",
            "ai_model_runs",
            "ai_pricing_history",
            "ai_evaluations",
            "ai_evaluation_results",
            "ai_validation_results",
            "ai_routing_proposals",
            "feedback",
            "experiments",
            "workflow_runs",
            "system_events",
            "ai_idempotency_cache",
        }
        assert expected.issubset(tables)
    finally:
        db.close()


def test_database_blocks_unapproved_submitted_application() -> None:
    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        conn = db.connect()
        ts = "2026-12-09T00:00:00Z"
        with db.transaction():
            conn.execute(
                "INSERT INTO candidate_profiles (id, created_at_utc, updated_at_utc) "
                "VALUES ('c1', ?, ?);",
                (ts, ts),
            )
            conn.execute(
                """
                INSERT INTO jobs (
                    id, dedup_key, company_name, title, description, primary_url,
                    discovered_at_utc, last_seen_at_utc
                ) VALUES (
                    'j1', 'k1', 'Acme', 'DevOps Engineer', 'K8s', 'https://example.com/j1', ?, ?
                );
                """,
                (ts, ts),
            )
            conn.execute(
                """
                INSERT INTO resume_versions (
                    id, candidate_id, positioning_type, content_markdown, created_at_utc
                ) VALUES ('rv1', 'c1', 'primary', '# Resume', ?);
                """,
                (ts,),
            )
            conn.execute(
                """
                INSERT INTO application_packages (
                    id, job_id, candidate_id, primary_resume_version_id,
                    recommended_positioning, created_at_utc
                ) VALUES ('pkg1', 'j1', 'c1', 'rv1', 'primary', ?);
                """,
                (ts,),
            )

        with pytest.raises(sqlite3.IntegrityError):
            with db.transaction():
                conn.execute(
                    """
                    INSERT INTO applications (
                        id, job_id, candidate_id, package_id, selected_resume_version_id,
                        status, human_approved, created_at_utc, updated_at_utc
                    ) VALUES ('app1', 'j1', 'c1', 'pkg1', 'rv1', 'submitted', 0, ?, ?);
                    """,
                    (ts, ts),
                )
    finally:
        db.close()


def test_candidate_repository_preserves_skill_proficiency() -> None:
    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = CandidateRepository(db)
        profile = CandidateProfile(
            id="cand_test",
            current_designation="Platform Engineer",
            total_experience_years=4.0,
            target_roles=["DevOps Engineer", "SRE"],
            preferred_locations=["Bengaluru", "Remote"],
            work_mode_preferences=[WorkMode.REMOTE, WorkMode.HYBRID],
        )
        repo.upsert_profile(profile)
        repo.add_skill(
            "cand_test",
            CandidateSkill(
                name="Kubernetes", proficiency=SkillProficiency.PRODUCTION, years_used=3.0
            ),
        )
        repo.add_skill(
            "cand_test",
            CandidateSkill(name="Terraform", proficiency=SkillProficiency.LIMITED_EXPOSURE),
        )
        loaded = repo.get_profile("cand_test")
        assert loaded is not None
        assert len(loaded.skills) == 2
        by_name = {s.name: s for s in loaded.skills}
        assert by_name["Kubernetes"].proficiency == SkillProficiency.PRODUCTION
        assert by_name["Terraform"].proficiency == SkillProficiency.LIMITED_EXPOSURE
    finally:
        db.close()
