"""YAML loader and SQLite synchronization helpers for editable candidate profiles."""

from __future__ import annotations

from pathlib import Path

from core.config import load_yaml_config
from core.contracts import CandidateProfile
from database.repositories.candidates import CandidateRepository


def load_candidate_profile_yaml(path: str | Path) -> CandidateProfile:
    """Load and validate a CandidateProfile from a local YAML file."""
    data = load_yaml_config(path)
    if (
        "candidate_profile" in data
        and isinstance(data["candidate_profile"], dict)
        and "id" not in data
    ):
        data = data["candidate_profile"]
    return CandidateProfile.model_validate(data)


def sync_candidate_profile_to_db(
    profile: CandidateProfile,
    repo: CandidateRepository,
) -> CandidateProfile:
    """Persist a CandidateProfile, skills, and non-duplicate experiences into SQLite."""
    repo.upsert_profile(profile)

    for skill in profile.skills:
        repo.add_skill(profile.id, skill)

    existing_keys = {
        (exp.employer.strip(), exp.title.strip(), exp.start_date.strip())
        for exp in repo.list_experiences(profile.id)
    }
    for exp in profile.experiences:
        key = (exp.employer.strip(), exp.title.strip(), exp.start_date.strip())
        if key not in existing_keys:
            repo.add_experience(profile.id, exp)
            existing_keys.add(key)

    loaded = repo.get_profile(profile.id)
    return loaded if loaded is not None else profile
