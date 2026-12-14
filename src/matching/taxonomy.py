"""Canonical skill taxonomy, word-boundary extraction, and proficiency-aware matching."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel

from core.contracts import CandidateSkill, NormalizedJob, SkillProficiency
from matching.config import ProficiencyWeights, ScoringConfig, SkillTaxonomyEntry

MatchStatusLiteral = Literal[
    "matched_production",
    "matched_practical",
    "limited_exposure",
    "missing",
]

_PROFICIENCY_RANK: dict[SkillProficiency, int] = {
    SkillProficiency.PRODUCTION: 4,
    SkillProficiency.PRACTICAL: 3,
    SkillProficiency.LIMITED_EXPOSURE: 2,
    SkillProficiency.LEARNING: 1,
}

_SPACE_RE = re.compile(r"\s+")


class SkillMatchDetail(BaseModel):
    """Per-skill evaluation detail compatible with EvaluationRepository.save_evaluation()."""

    skill_name: str
    match_status: MatchStatusLiteral
    weight: float
    candidate_proficiency: SkillProficiency | None = None
    verified: bool = True
    transferable_note: str | None = None


def _normalize_key(raw: str) -> str:
    return _SPACE_RE.sub(" ", raw.strip()).lower()


def _compile_alias_pattern(alias: str, *, case_sensitive: bool) -> re.Pattern[str]:
    cleaned = _SPACE_RE.sub(" ", alias.strip())
    lower = cleaned.lower()

    if lower == "vault":
        return re.compile(r"(?<!key )\bvault\b", 0 if case_sensitive else re.IGNORECASE)
    if lower == "git":
        return re.compile(r"(?<!-)\bgit\b(?!-ops\b)", 0 if case_sensitive else re.IGNORECASE)

    parts = [re.escape(part) for part in cleaned.split(" ")]
    body = r"\s+".join(parts)
    prefix = r"\b" if cleaned[0].isalnum() else r"(?<!\w)"
    suffix = r"\b" if cleaned[-1].isalnum() else r"(?!\w)"
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(f"{prefix}{body}{suffix}", flags)


class SkillTaxonomy:
    """Canonicalizes skill aliases, extracts grounded skills, and scores skill matches."""

    def __init__(
        self,
        entries: Sequence[SkillTaxonomyEntry],
        transferable_groups: dict[str, list[str]] | None = None,
    ) -> None:
        self._entries: list[SkillTaxonomyEntry] = list(entries)
        self._alias_to_canonical: dict[str, str] = {}
        self._canonical_set: set[str] = set()
        self._categories: dict[str, str] = {}
        self._patterns: list[tuple[str, list[re.Pattern[str]]]] = []

        for entry in self._entries:
            canonical = _SPACE_RE.sub(" ", entry.canonical.strip())
            self._canonical_set.add(canonical)
            self._categories[canonical] = entry.category

            cs_aliases = [
                _SPACE_RE.sub(" ", a.strip()) for a in entry.case_sensitive_aliases if a.strip()
            ]
            cs_lower = {a.lower() for a in cs_aliases}
            ci_aliases = [_SPACE_RE.sub(" ", a.strip()) for a in entry.aliases if a.strip()]

            # Canonical name itself is case-insensitive unless declared in case_sensitive_aliases.
            if canonical.lower() not in cs_lower and canonical.lower() not in {
                a.lower() for a in ci_aliases
            }:
                ci_aliases.insert(0, canonical)

            for alias_key in (
                [canonical.lower()]
                + [a.lower() for a in ci_aliases]
                + [a.lower() for a in cs_aliases]
            ):
                existing = self._alias_to_canonical.get(alias_key)
                if existing is not None and existing != canonical:
                    raise ValueError(
                        f"Alias collision for '{alias_key}': '{existing}' vs '{canonical}'."
                    )
                self._alias_to_canonical[alias_key] = canonical

            compiled = [_compile_alias_pattern(a, case_sensitive=False) for a in ci_aliases]
            compiled.extend(_compile_alias_pattern(a, case_sensitive=True) for a in cs_aliases)
            self._patterns.append((canonical, compiled))

        self._transferable_groups: dict[str, list[str]] = {}
        self._skill_to_groups: dict[str, list[tuple[str, list[str]]]] = {}
        for group_name, skills in (transferable_groups or {}).items():
            canon_members: list[str] = []
            seen: set[str] = set()
            for skill in skills:
                canon = self.canonicalize(skill)
                if canon not in seen:
                    seen.add(canon)
                    canon_members.append(canon)
            self._transferable_groups[group_name] = canon_members
            for member in canon_members:
                peers = [m for m in canon_members if m != member]
                if peers:
                    self._skill_to_groups.setdefault(member, []).append((group_name, peers))

    @classmethod
    def from_scoring_config(cls, config: ScoringConfig) -> SkillTaxonomy:
        """Build SkillTaxonomy from loaded ScoringConfig."""
        return cls(
            entries=config.skill_taxonomy,
            transferable_groups=config.transferable_groups,
        )

    @property
    def canonical_skills(self) -> list[str]:
        """Return canonical skill names in configured deterministic order."""
        return [self._alias_to_canonical[_normalize_key(e.canonical)] for e in self._entries]

    def is_known_skill(self, raw_skill: str) -> bool:
        """Return True if raw_skill maps to a canonical taxonomy skill."""
        return _normalize_key(raw_skill) in self._alias_to_canonical

    def canonicalize(self, raw_skill: str) -> str:
        """Map an alias to its canonical skill name, or return stripped input if unknown."""
        cleaned = _SPACE_RE.sub(" ", raw_skill.strip())
        if not cleaned:
            return ""
        return self._alias_to_canonical.get(cleaned.lower(), cleaned)

    def get_category(self, skill_name: str) -> str | None:
        """Return the taxonomy category for a skill name if known."""
        return self._categories.get(self.canonicalize(skill_name))

    def extract_from_text(self, text: str) -> list[str]:
        """Extract canonical skills from text using word-boundary regexes."""
        if not text:
            return []
        found: list[str] = []
        seen: set[str] = set()
        for canonical, patterns in self._patterns:
            if canonical in seen:
                continue
            if any(pat.search(text) for pat in patterns):
                seen.add(canonical)
                found.append(canonical)
        return found

    def extract_from_job(self, job: NormalizedJob) -> list[str]:
        """Combine canonicalized job.required_skills and skills evidenced in title+description."""
        combined: list[str] = []
        seen: set[str] = set()

        for raw in job.required_skills:
            canon = self.canonicalize(raw)
            if canon and canon not in seen:
                seen.add(canon)
                combined.append(canon)

        for canon in self.extract_from_text(f"{job.title}\n{job.description}"):
            if canon not in seen:
                seen.add(canon)
                combined.append(canon)

        return combined

    def is_skill_evidenced_in_text(self, raw_skill: str, text: str) -> bool:
        """Return True iff raw_skill maps to a taxonomy skill evidenced in text."""
        if not text:
            return False
        canon = self.canonicalize(raw_skill)
        if canon not in self._canonical_set:
            return False
        return canon in set(self.extract_from_text(text))

    def classify_skill_matches(
        self,
        required_skills: Sequence[str],
        candidate_skills: Sequence[CandidateSkill],
        proficiency_weights: ProficiencyWeights,
    ) -> list[SkillMatchDetail]:
        """Classify each required skill without inflating limited_exposure or learning."""
        candidate_by_skill: dict[str, CandidateSkill] = {}
        for item in candidate_skills:
            canon = self.canonicalize(item.name)
            if not canon:
                continue
            existing = candidate_by_skill.get(canon)
            if existing is None:
                candidate_by_skill[canon] = item
                continue
            new_key = (_PROFICIENCY_RANK[item.proficiency], int(item.verified))
            old_key = (_PROFICIENCY_RANK[existing.proficiency], int(existing.verified))
            if new_key > old_key:
                candidate_by_skill[canon] = item

        dedup_required: list[str] = []
        seen_req: set[str] = set()
        for raw_req in required_skills:
            canon = self.canonicalize(raw_req)
            if canon and canon not in seen_req:
                seen_req.add(canon)
                dedup_required.append(canon)

        details: list[SkillMatchDetail] = []
        for skill in dedup_required:
            cand = candidate_by_skill.get(skill)
            if cand is None:
                note = self._build_transferable_note(skill, candidate_by_skill)
                details.append(
                    SkillMatchDetail(
                        skill_name=skill,
                        match_status="missing",
                        weight=0.0,
                        candidate_proficiency=None,
                        verified=True,
                        transferable_note=note,
                    )
                )
                continue

            prof = cand.proficiency
            if prof == SkillProficiency.PRODUCTION:
                status: MatchStatusLiteral = "matched_production"
            elif prof == SkillProficiency.PRACTICAL:
                status = "matched_practical"
            else:
                # SQLite CHECK constraint allows only limited_exposure; preserve LEARNING in
                # candidate_proficiency and apply proficiency_weights.learning (0.30).
                status = "limited_exposure"

            details.append(
                SkillMatchDetail(
                    skill_name=skill,
                    match_status=status,
                    weight=proficiency_weights.for_proficiency(prof),
                    candidate_proficiency=prof,
                    verified=cand.verified,
                    transferable_note=None,
                )
            )
        return details

    def _build_transferable_note(
        self,
        missing_skill: str,
        candidate_by_skill: dict[str, CandidateSkill],
    ) -> str | None:
        groups = self._skill_to_groups.get(missing_skill, [])
        if not groups:
            return None

        notes: list[str] = []
        for group_name, peers in groups:
            related = [
                f"{peer} ({candidate_by_skill[peer].proficiency.value})"
                for peer in peers
                if peer in candidate_by_skill
            ]
            if related:
                notes.append(
                    f"Related {group_name}: {', '.join(related)} "
                    f"(transferable context only; does not substitute for {missing_skill})"
                )
        return "; ".join(notes) if notes else None
