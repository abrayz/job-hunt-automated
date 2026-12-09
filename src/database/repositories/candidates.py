"""Repository for editable candidate profiles, skills, resumes, and verified facts."""

from __future__ import annotations

import json
import uuid
from typing import Any

from core.contracts import (
    CandidateExperience,
    CandidateProfile,
    CandidateSkill,
    SkillProficiency,
    WorkMode,
    utc_now_iso,
)
from database.connection import DatabaseManager


class CandidateRepository:
    """Stores and retrieves candidate profile, resumes, and verified resume facts."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db_manager = db_manager

    def upsert_profile(self, profile: CandidateProfile) -> str:
        now = utc_now_iso()
        reloc = None if profile.relocation_willing is None else int(profile.relocation_willing)
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO candidate_profiles (
                    id, full_name, current_designation, total_experience_years,
                    notice_period_days, target_roles_json, preferred_locations_json,
                    work_mode_preferences_json, relocation_willing,
                    min_compensation_inr_lpa, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    full_name = excluded.full_name,
                    current_designation = excluded.current_designation,
                    total_experience_years = excluded.total_experience_years,
                    notice_period_days = excluded.notice_period_days,
                    target_roles_json = excluded.target_roles_json,
                    preferred_locations_json = excluded.preferred_locations_json,
                    work_mode_preferences_json = excluded.work_mode_preferences_json,
                    relocation_willing = excluded.relocation_willing,
                    min_compensation_inr_lpa = excluded.min_compensation_inr_lpa,
                    updated_at_utc = excluded.updated_at_utc;
                """,
                (
                    profile.id,
                    profile.full_name,
                    profile.current_designation,
                    profile.total_experience_years,
                    profile.notice_period_days,
                    json.dumps(profile.target_roles),
                    json.dumps(profile.preferred_locations),
                    json.dumps([m.value for m in profile.work_mode_preferences]),
                    reloc,
                    profile.min_compensation_inr_lpa,
                    now,
                    now,
                ),
            )
        return profile.id

    def get_profile(self, candidate_id: str) -> CandidateProfile | None:
        conn = self.db_manager.connect()
        row = conn.execute(
            "SELECT * FROM candidate_profiles WHERE id = ?;",
            (candidate_id,),
        ).fetchone()
        if row is None:
            return None

        skills = self.list_skills(candidate_id)
        experiences = self.list_experiences(candidate_id)
        reloc = None if row["relocation_willing"] is None else bool(row["relocation_willing"])
        return CandidateProfile(
            id=row["id"],
            full_name=row["full_name"],
            current_designation=row["current_designation"],
            total_experience_years=row["total_experience_years"],
            notice_period_days=row["notice_period_days"],
            target_roles=json.loads(row["target_roles_json"]),
            preferred_locations=json.loads(row["preferred_locations_json"]),
            work_mode_preferences=[
                WorkMode(item) for item in json.loads(row["work_mode_preferences_json"])
            ],
            relocation_willing=reloc,
            min_compensation_inr_lpa=row["min_compensation_inr_lpa"],
            skills=skills,
            experiences=experiences,
        )

    def add_skill(self, candidate_id: str, skill: CandidateSkill) -> str:
        skill_id = f"sk_{uuid.uuid4().hex[:12]}"
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO candidate_skills (
                    id, candidate_id, skill_name, proficiency, years_used,
                    verified, notes, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(candidate_id, skill_name) DO UPDATE SET
                    proficiency = excluded.proficiency,
                    years_used = excluded.years_used,
                    verified = excluded.verified,
                    notes = excluded.notes;
                """,
                (
                    skill_id,
                    candidate_id,
                    skill.name,
                    skill.proficiency.value,
                    skill.years_used,
                    int(skill.verified),
                    skill.notes,
                    utc_now_iso(),
                ),
            )
        return skill_id

    def list_skills(self, candidate_id: str) -> list[CandidateSkill]:
        conn = self.db_manager.connect()
        rows = conn.execute(
            "SELECT * FROM candidate_skills WHERE candidate_id = ? ORDER BY skill_name ASC;",
            (candidate_id,),
        ).fetchall()
        return [
            CandidateSkill(
                name=r["skill_name"],
                proficiency=SkillProficiency(r["proficiency"]),
                years_used=r["years_used"],
                verified=bool(r["verified"]),
                notes=r["notes"],
            )
            for r in rows
        ]

    def add_experience(self, candidate_id: str, exp: CandidateExperience) -> str:
        exp_id = f"exp_{uuid.uuid4().hex[:12]}"
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO candidate_experience (
                    id, candidate_id, employer, title, start_date, end_date,
                    is_current, summary, verified_achievements_json, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    exp_id,
                    candidate_id,
                    exp.employer,
                    exp.title,
                    exp.start_date,
                    exp.end_date,
                    int(exp.is_current),
                    exp.summary,
                    json.dumps(exp.verified_achievements),
                    utc_now_iso(),
                ),
            )
        return exp_id

    def list_experiences(self, candidate_id: str) -> list[CandidateExperience]:
        conn = self.db_manager.connect()
        rows = conn.execute(
            "SELECT * FROM candidate_experience WHERE candidate_id = ? ORDER BY start_date DESC;",
            (candidate_id,),
        ).fetchall()
        return [
            CandidateExperience(
                employer=r["employer"],
                title=r["title"],
                start_date=r["start_date"],
                end_date=r["end_date"],
                is_current=bool(r["is_current"]),
                summary=r["summary"] or "",
                verified_achievements=json.loads(r["verified_achievements_json"]),
            )
            for r in rows
        ]

    def save_resume(
        self,
        candidate_id: str,
        file_name: str,
        file_path: str,
        file_sha256: str,
        page_count: int | None,
        raw_text: str,
        is_master: bool = False,
    ) -> str:
        resume_id = f"res_{uuid.uuid4().hex[:12]}"
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO resumes (
                    id, candidate_id, file_name, file_path, file_sha256,
                    page_count, raw_text, is_master, ingested_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    resume_id,
                    candidate_id,
                    file_name,
                    file_path,
                    file_sha256,
                    page_count,
                    raw_text,
                    int(is_master),
                    utc_now_iso(),
                ),
            )
        return resume_id

    def get_resume(self, resume_id: str) -> dict[str, Any] | None:
        conn = self.db_manager.connect()
        row = conn.execute("SELECT * FROM resumes WHERE id = ?;", (resume_id,)).fetchone()
        return dict(row) if row else None

    def add_resume_fact(
        self,
        candidate_id: str,
        fact_category: str,
        fact_text: str,
        proficiency: SkillProficiency | None = None,
        source_resume_id: str | None = None,
        verified: bool = True,
    ) -> str:
        fact_id = f"fact_{uuid.uuid4().hex[:12]}"
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO resume_facts (
                    id, candidate_id, source_resume_id, fact_category,
                    fact_text, proficiency, verified, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    fact_id,
                    candidate_id,
                    source_resume_id,
                    fact_category,
                    fact_text,
                    proficiency.value if proficiency else None,
                    int(verified),
                    utc_now_iso(),
                ),
            )
        return fact_id

    def list_resume_facts(self, candidate_id: str) -> list[dict[str, Any]]:
        conn = self.db_manager.connect()
        rows = conn.execute(
            "SELECT * FROM resume_facts WHERE candidate_id = ? ORDER BY created_at_utc ASC;",
            (candidate_id,),
        ).fetchall()
        return [dict(row) for row in rows]
