"""Deterministic extraction and SQLite synchronization of verified candidate facts."""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

from core.contracts import CandidateProfile, SkillProficiency
from database.repositories.candidates import CandidateRepository
from resumes.pii import redact_contact_pii

FactCategory = Literal[
    "employer",
    "role",
    "achievement",
    "skill",
    "education",
    "award",
    "summary",
]

_SECTION_HEADINGS: dict[str, str] = {
    "education": "education",
    "academic background": "education",
    "academic qualifications": "education",
    "academics": "education",
    "awards": "awards",
    "awards & honors": "awards",
    "awards and honors": "awards",
    "honors": "awards",
    "honours": "awards",
    "certifications": "awards",
    "certificates": "awards",
    "licenses & certifications": "awards",
    "awards & certifications": "awards",
    "experience": "experience",
    "work experience": "experience",
    "professional experience": "experience",
    "employment": "experience",
    "employment history": "experience",
    "skills": "skills",
    "technical skills": "skills",
    "core skills": "skills",
    "summary": "summary",
    "professional summary": "summary",
    "projects": "projects",
}

_EDUCATION_RE = re.compile(
    r"\b(?:B\.?\s?Tech|M\.?\s?Tech|B\.?\s?E\.?|M\.?\s?E\.?|B\.?\s?Sc|M\.?\s?Sc|"
    r"B\.?\s?C\.?A|M\.?\s?C\.?A|Bachelor|Master|Ph\.?D|Diploma|CGPA|GPA|"
    r"University|Institute of Technology)\b",
    re.IGNORECASE,
)
_AWARD_RE = re.compile(
    r"\b(?:AWS Certified|Google Cloud Certified|Microsoft Certified|Azure Administrator|"
    r"Azure Solutions Architect|HashiCorp Certified|CKA|CKAD|CKS|"
    r"Award|Winner|Finalist|Runner[- ]?Up|Scholarship|Dean'?s List|"
    r"Certification|Certified\s+[A-Z])\b",
    re.IGNORECASE,
)
_CONTACT_LINE_RE = re.compile(
    r"(?:@|linkedin\.com/|github\.com/|\+\d{1,3}[\s.-]?\d{5,})",
    re.IGNORECASE,
)
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s+")


def _deterministic_fact_id(fact_category: str, fact_text: str) -> str:
    digest = hashlib.sha256(f"{fact_category}:{fact_text}".encode()).hexdigest()[:12]
    return f"fact_{digest}"


class VerifiedFact(BaseModel):
    """Structured, editable verified candidate fact for grounding and provenance."""

    id: str = Field(default_factory=lambda: f"fact_{uuid.uuid4().hex[:12]}")
    fact_category: FactCategory
    fact_text: str
    proficiency: SkillProficiency | None = None
    verified: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


def _clean_resume_line(line: str) -> str:
    stripped = _BULLET_PREFIX_RE.sub("", line.strip())
    return re.sub(r"\s+", " ", stripped).strip()


def _detect_section(line: str) -> str | None:
    cleaned = re.sub(r"^[#\s]+|[:\s]+$", "", line.strip()).lower()
    return _SECTION_HEADINGS.get(cleaned)


def _extract_raw_education_and_awards(
    raw_resume_text: str,
    *,
    full_name: str | None,
    source_resume_id: str | None,
) -> list[tuple[FactCategory, str, dict[str, Any]]]:
    redacted_text, _ = redact_contact_pii(raw_resume_text, full_name=full_name)
    extracted: list[tuple[FactCategory, str, dict[str, Any]]] = []
    current_section: str | None = None

    for raw_line in redacted_text.splitlines():
        trimmed = raw_line.strip()
        if not trimmed:
            continue

        detected = _detect_section(trimmed)
        if detected is not None:
            current_section = detected
            continue

        cleaned = _clean_resume_line(trimmed)
        if not cleaned or len(cleaned) < 4:
            continue
        if _CONTACT_LINE_RE.search(cleaned):
            continue
        if any(
            marker in cleaned
            for marker in ("[EMAIL_", "[PHONE_", "[PROFILE_URL_", "[CANDIDATE_NAME]")
        ):
            # Drop header-only contact fragments while keeping substantive lines if separated.
            cleaned = re.sub(
                r"\[(?:EMAIL|PHONE|PROFILE_URL)_\d+\]|\[CANDIDATE_NAME\]",
                "",
                cleaned,
            )
            cleaned = re.sub(r"^[|,\s/-]+|[|,\s/-]+$", "", cleaned).strip()
            if len(cleaned) < 6:
                continue

        base_meta: dict[str, Any] = {"source": "raw_resume_text"}
        if source_resume_id:
            base_meta["source_resume_id"] = source_resume_id

        if current_section == "education":
            extracted.append(("education", cleaned, dict(base_meta)))
        elif current_section == "awards":
            extracted.append(("award", cleaned, dict(base_meta)))
        elif current_section not in ("experience", "skills"):
            if _EDUCATION_RE.search(cleaned):
                extracted.append(("education", cleaned, dict(base_meta)))
            elif _AWARD_RE.search(cleaned):
                extracted.append(("award", cleaned, dict(base_meta)))

    return extracted


def parse_candidate_facts(
    profile: CandidateProfile,
    *,
    raw_resume_text: str | None = None,
    source_resume_id: str | None = None,
) -> list[VerifiedFact]:
    """Extract verified facts from CandidateProfile and optional raw resume text.

    Preserves skill proficiency labels faithfully and never invents or upgrades skills.
    """
    facts: list[VerifiedFact] = []
    seen_keys: set[tuple[str, str]] = set()

    def _append_fact(
        category: FactCategory,
        text: str,
        *,
        proficiency: SkillProficiency | None = None,
        verified: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        normalized_text = re.sub(r"\s+", " ", text.strip())
        if not normalized_text:
            return
        key = (category, normalized_text)
        if key in seen_keys:
            return
        seen_keys.add(key)
        meta = dict(metadata or {})
        if source_resume_id and "source_resume_id" not in meta:
            meta["source_resume_id"] = source_resume_id
        facts.append(
            VerifiedFact(
                id=_deterministic_fact_id(category, normalized_text),
                fact_category=category,
                fact_text=normalized_text,
                proficiency=proficiency,
                verified=verified,
                metadata=meta,
            )
        )

    summary_parts: list[str] = []
    if profile.current_designation:
        summary_parts.append(f"Current designation: {profile.current_designation.strip()}")
    if profile.total_experience_years is not None:
        yrs = (
            f"{profile.total_experience_years:g}"
            if isinstance(profile.total_experience_years, float)
            else str(profile.total_experience_years)
        )
        summary_parts.append(f"Total verified experience: {yrs} years")
    if summary_parts:
        _append_fact(
            "summary",
            "; ".join(summary_parts),
            metadata={"source": "candidate_profile"},
        )

    for exp in profile.experiences:
        end_label = "Present" if (exp.is_current or not exp.end_date) else exp.end_date.strip()
        exp_meta: dict[str, Any] = {
            "employer": exp.employer.strip(),
            "title": exp.title.strip(),
            "start_date": exp.start_date.strip(),
            "end_date": exp.end_date.strip() if exp.end_date else None,
            "is_current": exp.is_current,
        }
        _append_fact("employer", exp.employer.strip(), metadata=exp_meta)
        role_label = (
            f"{exp.title.strip()} at {exp.employer.strip()} "
            f"({exp.start_date.strip()} to {end_label})"
        )
        _append_fact("role", role_label, metadata=exp_meta)
        if exp.summary.strip():
            _append_fact("summary", exp.summary.strip(), metadata=exp_meta)
        for achievement in exp.verified_achievements:
            if achievement.strip():
                _append_fact("achievement", achievement.strip(), metadata=exp_meta)

    for skill in profile.skills:
        skill_name = skill.name.strip()
        if not skill_name:
            continue
        detail_parts = [f"proficiency={skill.proficiency.value}"]
        if skill.years_used is not None:
            detail_parts.append(f"years={skill.years_used:g}")
        skill_text = f"{skill_name} ({', '.join(detail_parts)})"
        if skill.notes and skill.notes.strip():
            redacted_note, _ = redact_contact_pii(
                skill.notes.strip(),
                full_name=profile.full_name,
            )
            skill_text = f"{skill_text} - {redacted_note}"
        _append_fact(
            "skill",
            skill_text,
            proficiency=skill.proficiency,
            verified=skill.verified,
            metadata={
                "skill_name": skill_name,
                "years_used": skill.years_used,
                "notes": skill.notes,
            },
        )

    if raw_resume_text and raw_resume_text.strip():
        for category, text, meta in _extract_raw_education_and_awards(
            raw_resume_text,
            full_name=profile.full_name,
            source_resume_id=source_resume_id,
        ):
            _append_fact(category, text, verified=True, metadata=meta)

    return facts


def sync_resume_facts_to_db(
    candidate_repo: CandidateRepository,
    candidate_id: str,
    facts: Sequence[VerifiedFact],
    *,
    source_resume_id: str | None = None,
) -> list[VerifiedFact]:
    """Idempotently persist VerifiedFacts into resume_facts and return DB-backed IDs."""
    if candidate_repo.get_profile(candidate_id) is None:
        raise ValueError(f"Candidate profile not found: {candidate_id}")

    existing_rows = candidate_repo.list_resume_facts(candidate_id)
    existing_lookup: dict[tuple[str, str], dict[str, Any]] = {}
    for row in existing_rows:
        key = (str(row["fact_category"]), str(row["fact_text"]).strip())
        existing_lookup.setdefault(key, row)

    synced: list[VerifiedFact] = []
    seen_input: set[tuple[str, str]] = set()
    for fact in facts:
        cleaned_text = re.sub(r"\s+", " ", fact.fact_text.strip())
        if not cleaned_text:
            continue
        key = (fact.fact_category, cleaned_text)
        if key in seen_input:
            continue
        seen_input.add(key)

        existing = existing_lookup.get(key)
        if existing is not None:
            synced.append(
                fact.model_copy(
                    update={
                        "id": str(existing["id"]),
                        "fact_text": cleaned_text,
                        "proficiency": (
                            SkillProficiency(existing["proficiency"])
                            if existing.get("proficiency")
                            else fact.proficiency
                        ),
                        "verified": bool(existing.get("verified", fact.verified)),
                    }
                )
            )
            continue

        resolved_source_id = source_resume_id or fact.metadata.get("source_resume_id")
        fact_id = candidate_repo.add_resume_fact(
            candidate_id=candidate_id,
            fact_category=fact.fact_category,
            fact_text=cleaned_text,
            proficiency=fact.proficiency,
            source_resume_id=resolved_source_id,
            verified=fact.verified,
        )
        existing_lookup[key] = {
            "id": fact_id,
            "fact_category": fact.fact_category,
            "fact_text": cleaned_text,
            "proficiency": fact.proficiency.value if fact.proficiency else None,
            "verified": int(fact.verified),
        }
        synced.append(fact.model_copy(update={"id": fact_id, "fact_text": cleaned_text}))

    return synced
