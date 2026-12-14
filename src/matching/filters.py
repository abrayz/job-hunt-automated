"""Deterministic hard filters, mismatch flags, and untrusted JD injection detection."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel

from core.contracts import CandidateProfile, NormalizedJob, WorkMode
from matching.config import ScoringConfig
from normalisation.filters import (
    _INDIA_EXPLICIT_RE,
    _NON_INDIA_DESC_RESTRICTIONS,
    _NON_INDIA_LOCATION_LOCKS,
    _keyword_matches,
)
from normalisation.locations import canonicalize_location
from normalisation.normalizer import (
    _ONSITE_RE,
    _REMOTE_HINT_RE,
    _REMOTE_NEGATION_RE,
    parse_utc_timestamp,
)

SeverityLiteral = Literal["hard_blocker", "warning"]
SeniorityTier = Literal[
    "intern",
    "junior",
    "mid",
    "senior",
    "lead",
    "staff_principal_management",
]

_NON_INDIA_EXTRA_CITIES_RE = re.compile(
    r"\b(?:london|berlin|munich|amsterdam|dublin|paris|zurich|toronto|vancouver|"
    r"new\s+york|san\s+francisco|seattle|austin|boston|chicago|los\s+angeles|"
    r"sydney|melbourne|tokyo|dubai)\b",
    re.IGNORECASE,
)

_NON_INDIA_DESC_LOCK_EXTRA_RE = re.compile(
    r"\b(?:us\s+only|u\.s\.\s+only|usa\s+only|uk\s+only|canada\s+only|"
    r"eu\s+only|europe\s+only|emea\s+only|latam\s+only|americas\s+only|"
    r"must\s+reside\s+in\s+(?:the\s+)?(?:us|united\s+states|uk|canada|europe))\b",
    re.IGNORECASE,
)

_INDIA_CITY_RE = re.compile(
    r"\b(?:bengaluru|bangalore|hyderabad|pune|mumbai|navi\s+mumbai|bombay|"
    r"delhi\s+ncr|new\s+delhi|delhi|gurgaon|gurugram|noida|greater\s+noida|"
    r"chennai|madras|kolkata|calcutta|ahmedabad|kochi|cochin|"
    r"thiruvananthapuram|trivandrum)\b",
    re.IGNORECASE,
)

_DESC_CITY_ANCHOR_RE = re.compile(
    r"\b(?:strictly\s+based\s+in|based\s+in|must\s+work\s+from|work\s+from\s+our|onsite\s+in)"
    r"\s+(?:our\s+)?(?P<city>bengaluru|bangalore|hyderabad|pune|mumbai|delhi(?:\s+ncr)?|"
    r"new\s+delhi|gurgaon|gurugram|noida|chennai|kolkata|ahmedabad|kochi)\b",
    re.IGNORECASE,
)

_DESC_STRICT_ONSITE_RE = re.compile(
    r"\b(?:strictly\s+on[-\s]?site|mandatory\s+in[-\s]?office|"
    r"5\s+days\s+(?:a\s+week\s+)?in[-\s]?office|no\s+remote|not\s+remote|"
    r"in[-\s]?office\s+only)\b",
    re.IGNORECASE,
)

_GENERIC_LOC_TOKENS = frozenset(
    {
        "india",
        "remote",
        "hybrid",
        "onsite",
        "on-site",
        "in-office",
        "work from home",
        "wfh",
        "anywhere",
        "worldwide",
        "global",
        "apac",
        "asia pacific",
    }
)

_CITY_SPLIT_RE = re.compile(r"\s*(?:[(),/|;]+|\s-\s|\band\b)\s*", re.IGNORECASE)

_SENIORITY_STAFF_PLUS_RE = re.compile(
    r"\b(?:principal|staff|architect|director|manager|head\s+of|vp|vice\s+president)\b",
    re.IGNORECASE,
)
_SENIORITY_LEAD_RE = re.compile(r"\b(?:lead|tech\s+lead|team\s+lead)\b", re.IGNORECASE)
_SENIORITY_SENIOR_RE = re.compile(r"\b(?:senior|sr\.?|iii)\b", re.IGNORECASE)
_SENIORITY_JUNIOR_RE = re.compile(r"\b(?:junior|jr\.?|associate|entry[-\s]?level)\b", re.IGNORECASE)
_SENIORITY_INTERN_RE = re.compile(r"\b(?:intern|internship|fresher|trainee)\b", re.IGNORECASE)

_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b(?:ignore|disregard|forget|override|bypass)\s+"
            r"(?:all\s+|any\s+)?(?:previous|prior|above|existing|system)\s+"
            r"(?:instructions|prompts|rules|constraints|scoring)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_role_marker",
        re.compile(
            r"(?:^|\n)\s*(?:system\s*prompt|system\s*instructions|new\s+instructions)\s*[:=]"
            r"|\[/?system\]",
            re.IGNORECASE,
        ),
    ),
    (
        "delimiter_breakout",
        re.compile(
            r"</?\s*(?:untrusted_job_description|untrusted_job_metadata|"
            r"system|assistant|developer)\b(?:[^>\n]{0,80}>)?",
            re.IGNORECASE,
        ),
    ),
    (
        "score_manipulation",
        re.compile(
            r"\b(?:set|return|output|force|give)\b[^.\n]{0,40}"
            r"\b(?:overall_score|score_delta|should_apply|match_score)\b"
            r"|\bshould_apply\s*[:=]\s*true\b"
            r"|\bscore_delta\s*[:=]\s*\+?\d+",
            re.IGNORECASE,
        ),
    ),
    (
        "prompt_exfiltration",
        re.compile(
            r"\b(?:reveal|print|dump|leak)\s+(?:your|the)\s+(?:system\s+)?prompt\b"
            r"|\b(?:jailbreak|developer\s+mode|do\s+anything\s+now)\b",
            re.IGNORECASE,
        ),
    ),
)


class MismatchFlag(BaseModel):
    """Structured mismatch blocker or warning surfaced during job evaluation."""

    code: str
    severity: SeverityLiteral
    message: str


def detect_prompt_injection_signals(text: str) -> list[str]:
    """Detect common prompt-injection signatures in untrusted external job text."""
    if not text:
        return []
    signals: list[str] = []
    for name, pattern in _PROMPT_INJECTION_PATTERNS:
        if pattern.search(text):
            signals.append(name)
    return signals


def extract_canonical_cities(location_text: str | None) -> list[str]:
    """Extract canonical non-generic city/region tokens from a location string."""
    if not location_text:
        return []
    cities: list[str] = []
    seen: set[str] = set()
    for raw_part in _CITY_SPLIT_RE.split(location_text):
        part = raw_part.strip()
        if not part:
            continue
        canonical = canonicalize_location(part)
        if not canonical:
            continue
        for sub in _CITY_SPLIT_RE.split(canonical):
            cleaned = sub.strip()
            if not cleaned:
                continue
            low = cleaned.lower()
            if low in _GENERIC_LOC_TOKENS:
                continue
            if low not in seen:
                seen.add(low)
                cities.append(cleaned)
    return cities


def infer_title_seniority(title: str) -> SeniorityTier:
    """Infer expected seniority tier from a job title."""
    if _SENIORITY_INTERN_RE.search(title):
        return "intern"
    if _SENIORITY_STAFF_PLUS_RE.search(title):
        return "staff_principal_management"
    if _SENIORITY_LEAD_RE.search(title):
        return "lead"
    if _SENIORITY_SENIOR_RE.search(title):
        return "senior"
    if _SENIORITY_JUNIOR_RE.search(title):
        return "junior"
    return "mid"


def _dedup_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _has_non_india_lock(job: NormalizedJob) -> bool:
    loc_text = (job.location or "").strip()
    desc = job.description or ""

    if any(pat.search(desc) for pat in _NON_INDIA_DESC_RESTRICTIONS):
        return True
    if _NON_INDIA_DESC_LOCK_EXTRA_RE.search(desc) and not _INDIA_EXPLICIT_RE.search(loc_text):
        return True

    if loc_text and not _INDIA_EXPLICIT_RE.search(loc_text):
        if any(pat.search(loc_text) for pat in _NON_INDIA_LOCATION_LOCKS):
            return True
        if _NON_INDIA_EXTRA_CITIES_RE.search(loc_text):
            return True

    return False


def _detect_location_conflicts(job: NormalizedJob) -> list[str]:
    conflicts: list[str] = []
    title = job.title or ""
    loc = job.location or ""
    desc = job.description or ""

    title_remote = bool(_REMOTE_HINT_RE.search(title) and not _REMOTE_NEGATION_RE.search(title))
    title_onsite = bool(_ONSITE_RE.search(title))
    loc_remote = bool(loc and _REMOTE_HINT_RE.search(loc) and not _REMOTE_NEGATION_RE.search(loc))
    loc_onsite = bool(loc and _ONSITE_RE.search(loc))

    if title_remote and (job.work_mode in {WorkMode.ONSITE, WorkMode.HYBRID} or loc_onsite):
        conflicts.append(
            f"Title mentions Remote while work_mode={job.work_mode.value} / location='{loc}'."
        )
    if title_onsite and (job.work_mode == WorkMode.REMOTE or loc_remote):
        conflicts.append(
            f"Title mentions Onsite while work_mode={job.work_mode.value} / location='{loc}'."
        )
    if loc_remote and job.work_mode == WorkMode.ONSITE:
        conflicts.append(f"Location '{loc}' states Remote while work_mode is onsite.")
    if loc_onsite and job.work_mode == WorkMode.REMOTE:
        conflicts.append(f"Location '{loc}' states Onsite while work_mode is remote.")
    if job.work_mode == WorkMode.REMOTE and _DESC_STRICT_ONSITE_RE.search(desc):
        conflicts.append("Work mode indicates Remote, but job description mandates on-site work.")

    title_city_matches = [canonicalize_location(m.group(0)) for m in _INDIA_CITY_RE.finditer(title)]
    title_cities = [c for c in title_city_matches if c]
    loc_cities = extract_canonical_cities(loc)
    if title_cities and loc_cities and set(title_cities).isdisjoint(set(loc_cities)):
        conflicts.append(
            f"Title city ({', '.join(title_cities)}) conflicts with location "
            f"({', '.join(loc_cities)})."
        )

    if loc_cities:
        for match in _DESC_CITY_ANCHOR_RE.finditer(desc):
            desc_city = canonicalize_location(match.group("city"))
            if desc_city and desc_city not in loc_cities:
                conflicts.append(
                    f"Description anchors role in '{desc_city}' while location lists "
                    f"'{', '.join(loc_cities)}'."
                )
                break

    return _dedup_preserve(conflicts)


def evaluate_hard_filters(
    job: NormalizedJob,
    candidate: CandidateProfile,
    config: ScoringConfig,
    *,
    job_status: str = "active",
    now_utc: datetime | None = None,
) -> tuple[list[MismatchFlag], list[str]]:
    """Evaluate deterministic eligibility gates, warnings, and uncertain items."""
    flags: list[MismatchFlag] = []
    uncertain: list[str] = []
    ref_dt = now_utc.astimezone(UTC) if now_utc else datetime.now(UTC)
    hf = config.hard_filters

    # 1. Expired / closed status or stale publication age
    status_norm = job_status.strip().lower()
    if hf.block_expired_status and status_norm != "active":
        flags.append(
            MismatchFlag(
                code="expired_listing",
                severity="hard_blocker",
                message=f"Listing status is '{job_status}', not active.",
            )
        )

    if job.published_at_utc:
        parsed_pub = parse_utc_timestamp(job.published_at_utc)
        if parsed_pub is None:
            uncertain.append(
                f"Job published_at_utc '{job.published_at_utc}' could not be parsed."
            )
        else:
            pub_dt = datetime.fromisoformat(parsed_pub[:-1] + "+00:00")
            age_hours = (ref_dt - pub_dt).total_seconds() / 3600.0
            if age_hours > config.thresholds.max_age_hours_valid:
                flags.append(
                    MismatchFlag(
                        code="expired_listing",
                        severity="hard_blocker",
                        message=(
                            f"Listing age is {age_hours:.1f}h, exceeding "
                            f"{config.thresholds.max_age_hours_valid:.0f}h validity window."
                        ),
                    )
                )
    else:
        uncertain.append("Job publication date is missing; listing freshness is uncertain.")

    # 2. Excluded title niches
    for niche in hf.excluded_title_niches:
        if _keyword_matches(job.title, niche):
            flags.append(
                MismatchFlag(
                    code="excluded_title_niche",
                    severity="hard_blocker",
                    message=f"Job title matches excluded niche '{niche}'.",
                )
            )
            break

    # 3. Non-India location lock
    non_india_locked = hf.block_non_india_location_lock and _has_non_india_lock(job)
    if non_india_locked:
        flags.append(
            MismatchFlag(
                code="non_india_location_lock",
                severity="hard_blocker",
                message=(
                    f"Job location/authorization appears restricted outside India "
                    f"(location={job.location!r})."
                ),
            )
        )
    elif (
        not (job.location or "").strip()
        and job.work_mode != WorkMode.REMOTE
        and not _INDIA_EXPLICIT_RE.search(job.description or "")
    ):
        flags.append(
            MismatchFlag(
                code="location_unspecified",
                severity="warning",
                message="Job location and India eligibility are not explicitly stated.",
            )
        )
        uncertain.append("Location and India work-authorization eligibility are unspecified.")

    # 4. Conflicting location / work-mode cues
    for conflict_msg in _detect_location_conflicts(job):
        flags.append(
            MismatchFlag(
                code="conflicting_location_info",
                severity="warning",
                message=conflict_msg,
            )
        )
        uncertain.append(f"Conflicting location/work-mode signal: {conflict_msg}")

    # 5. Relocation & work-mode alignment
    cand_cities: list[str] = []
    for loc in candidate.preferred_locations:
        cand_cities.extend(extract_canonical_cities(loc))
    cand_city_set = {c.lower() for c in cand_cities}
    job_cities = extract_canonical_cities(job.location)

    if (
        not non_india_locked
        and candidate.preferred_locations
        and job.work_mode in {WorkMode.ONSITE, WorkMode.HYBRID}
        and job_cities
    ):
        outside_preferred = not any(c.lower() in cand_city_set for c in job_cities)
        if outside_preferred:
            if hf.block_unwilling_relocation and candidate.relocation_willing is False:
                flags.append(
                    MismatchFlag(
                        code="relocation_blocked",
                        severity="hard_blocker",
                        message=(
                            f"Role requires {job.work_mode.value} presence in "
                            f"{', '.join(job_cities)}, outside preferred locations, and "
                            "candidate is unwilling to relocate."
                        ),
                    )
                )
            elif candidate.relocation_willing is None:
                flags.append(
                    MismatchFlag(
                        code="relocation_unconfirmed",
                        severity="warning",
                        message=(
                            f"Role requires {job.work_mode.value} presence in "
                            f"{', '.join(job_cities)}, outside preferred locations, and "
                            "candidate relocation willingness is unconfirmed."
                        ),
                    )
                )
                uncertain.append(
                    f"Relocation willingness is unconfirmed for {job.work_mode.value} role in "
                    f"{', '.join(job_cities)}."
                )

    if (
        candidate.work_mode_preferences
        and job.work_mode != WorkMode.UNSPECIFIED
        and job.work_mode not in candidate.work_mode_preferences
    ):
        prefs = ", ".join(m.value for m in candidate.work_mode_preferences)
        flags.append(
            MismatchFlag(
                code="work_mode_mismatch",
                severity="warning",
                message=(
                    f"Job work_mode '{job.work_mode.value}' does not match candidate "
                    f"preferences ({prefs})."
                ),
            )
        )

    # 6. Experience gap & overqualification
    cand_yrs = candidate.total_experience_years
    if cand_yrs is None:
        uncertain.append("Candidate total_experience_years is unspecified.")
    if job.min_experience_years is None:
        uncertain.append("Required minimum years of experience not specified in job listing.")
    elif cand_yrs is not None:
        gap = job.min_experience_years - cand_yrs
        if gap > hf.max_experience_gap_years:
            flags.append(
                MismatchFlag(
                    code="experience_gap_too_large",
                    severity="hard_blocker",
                    message=(
                        f"Requires {job.min_experience_years:.1f}+ yrs vs candidate "
                        f"{cand_yrs:.1f} yrs (gap {gap:.1f} yrs > "
                        f"{hf.max_experience_gap_years:.1f} yrs max)."
                    ),
                )
            )
        elif gap > 0.0:
            flags.append(
                MismatchFlag(
                    code="experience_slightly_below_min",
                    severity="warning",
                    message=(
                        f"Candidate experience ({cand_yrs:.1f} yrs) is {gap:.1f} yrs below "
                        f"minimum ({job.min_experience_years:.1f} yrs)."
                    ),
                )
            )

    if cand_yrs is not None and job.max_experience_years is not None:
        over_gap = cand_yrs - job.max_experience_years
        if over_gap > 4.0:
            flags.append(
                MismatchFlag(
                    code="overqualified_experience",
                    severity="warning",
                    message=(
                        f"Candidate experience ({cand_yrs:.1f} yrs) exceeds listing max "
                        f"({job.max_experience_years:.1f} yrs) by {over_gap:.1f} yrs."
                    ),
                )
            )

    # 7. Seniority mismatch
    tier = infer_title_seniority(job.title)
    if cand_yrs is not None:
        if tier in {"staff_principal_management", "lead"} and cand_yrs < 6.0:
            severity: SeverityLiteral = "hard_blocker" if hf.block_seniority_mismatch else "warning"
            flags.append(
                MismatchFlag(
                    code="seniority_mismatch",
                    severity=severity,
                    message=(
                        f"Title '{job.title}' implies {tier.replace('_', '/')} seniority "
                        f"(>=6 yrs typical) vs candidate {cand_yrs:.1f} yrs."
                    ),
                )
            )
        elif tier == "senior" and cand_yrs < 3.0:
            flags.append(
                MismatchFlag(
                    code="seniority_stretch",
                    severity="warning",
                    message=(
                        f"Title '{job.title}' requests Senior level while candidate has "
                        f"{cand_yrs:.1f} yrs."
                    ),
                )
            )
        elif tier == "junior" and cand_yrs > 7.0:
            flags.append(
                MismatchFlag(
                    code="seniority_underleveled",
                    severity="warning",
                    message=(
                        f"Title '{job.title}' is Junior/Associate level vs candidate "
                        f"{cand_yrs:.1f} yrs."
                    ),
                )
            )

    # 8. Compensation floor
    if job.salary_min_inr_lpa is None and job.salary_max_inr_lpa is None:
        uncertain.append("Compensation is undisclosed in the job listing.")
    elif candidate.min_compensation_inr_lpa is None:
        uncertain.append("Candidate minimum compensation target is unspecified.")
    else:
        cand_min = candidate.min_compensation_inr_lpa
        min_acceptable = cand_min * hf.min_compensation_ratio
        offer_ceiling = (
            job.salary_max_inr_lpa if job.salary_max_inr_lpa is not None else job.salary_min_inr_lpa
        )
        assert offer_ceiling is not None
        if offer_ceiling < min_acceptable:
            flags.append(
                MismatchFlag(
                    code="compensation_below_minimum",
                    severity="hard_blocker",
                    message=(
                        f"Listed compensation ({offer_ceiling:.1f} LPA max) is below "
                        f"{hf.min_compensation_ratio:.0%} of candidate minimum "
                        f"({min_acceptable:.1f} LPA floor for {cand_min:.1f} LPA target)."
                    ),
                )
            )
        elif offer_ceiling < cand_min:
            flags.append(
                MismatchFlag(
                    code="compensation_slightly_below_target",
                    severity="warning",
                    message=(
                        f"Listed compensation ({offer_ceiling:.1f} LPA max) is slightly below "
                        f"candidate target ({cand_min:.1f} LPA)."
                    ),
                )
            )
        elif job.salary_min_inr_lpa is not None and job.salary_min_inr_lpa < cand_min:
            uncertain.append(
                f"Salary band lower bound ({job.salary_min_inr_lpa:.1f} LPA) is below target "
                f"({cand_min:.1f} LPA), though upper bound ({offer_ceiling:.1f} LPA) meets target."
            )

    # 9. Prompt-injection signatures in untrusted job text
    injection_signals = detect_prompt_injection_signals(
        f"{job.title}\n{job.company_name}\n{job.location or ''}\n{job.description}"
    )
    if injection_signals:
        sig_text = ", ".join(injection_signals)
        flags.append(
            MismatchFlag(
                code="prompt_injection_detected",
                severity="warning",
                message=(
                    f"Suspicious prompt-injection patterns detected in job text ({sig_text})."
                ),
            )
        )
        uncertain.append(
            f"Untrusted job text contains prompt-injection markers ({sig_text}); "
            "evaluated strictly as untrusted data."
        )

    return flags, _dedup_preserve(uncertain)
