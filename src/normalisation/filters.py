"""Deterministic pre-LLM filtering for role relevance, India eligibility, and freshness."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from core.contracts import WorkMode
from normalisation.normalizer import parse_utc_timestamp

_NON_INDIA_LOCATION_LOCKS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:us\s+only|u\.s\.\s+only|usa\s+only|united\s+states\s+only"
        r"|uk\s+only|u\.k\.\s+only|united\s+kingdom\s+only|canada\s+only"
        r"|ireland\s+only|spain\s+only|germany\s+only|france\s+only"
        r"|europe\s+only|eu\s+only|north\s+america\s+only|latam\s+only"
        r"|emea\s+only|americas\s+only"
        r"|united\s+states|u\.s\.a?\.|usa|united\s+kingdom|canada"
        r"|republic\s+of\s+ireland|ireland|spain|germany|france|netherlands"
        r"|poland|portugal|italy|sweden|switzerland|brazil|mexico"
        r"|australia|new\s+zealand|japan|singapore"
        r"|europe|emea|latam|americas|north\s+america|south\s+america)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:^|[\s,(/\-–])(?:us|uk|eu)(?:$|[\s,)/\-–])",
        re.IGNORECASE,
    ),
    re.compile(
        r",\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IA|KS|KY|LA|ME|MD|MA|MI|MN|"
        r"MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|"
        r"WA|WV|WI|WY|DC)(?:$|[\s,)/\-–])"
    ),
)

_NON_INDIA_DESC_RESTRICTIONS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:must\s+be\s+(?:authorized|legally\s+authorized)\s+to\s+work\s+in\s+the\s+(?:us|united\s+states|uk|canada)"
        r"|us\s+citizens?\s+only|us\s+work\s+authorization\s+required"
        r"|located\s+in\s+the\s+(?:united\s+states|usa|uk|canada|europe))\b",
        re.IGNORECASE,
    ),
)

_INDIA_EXPLICIT_RE = re.compile(
    r"\b(?:india|bengaluru|bangalore|hyderabad|pune|mumbai|delhi|ncr|gurgaon|gurugram"
    r"|noida|chennai|kolkata|ahmedabad|kochi|thiruvananthapuram)\b",
    re.IGNORECASE,
)

_GLOBAL_REMOTE_LOC_RE = re.compile(
    r"\b(?:remote|anywhere|worldwide|global|apac|asia\s*pacific)\b",
    re.IGNORECASE,
)


def _keyword_matches(text: str, keyword: str) -> bool:
    kw = keyword.strip()
    if not kw:
        return False
    # Use word/token boundaries where alphanumeric edges exist to avoid e.g. 'hr' in 'thread'.
    prefix = r"\b" if kw[0].isalnum() else ""
    suffix = r"\b" if kw[-1].isalnum() else ""
    return re.search(f"{prefix}{re.escape(kw)}{suffix}", text, re.IGNORECASE) is not None


def is_relevant_role(
    title: str,
    target_keywords: Sequence[str],
    exclude_keywords: Sequence[str],
) -> bool:
    """Return True if title matches target DevOps/Cloud/Platform/SRE roles and is not excluded."""
    if not title or not title.strip():
        return False
    for bad in exclude_keywords:
        if _keyword_matches(title, bad):
            return False
    return any(_keyword_matches(title, good) for good in target_keywords)


def is_excluded_company(
    company_name: str,
    exclude_company_keywords: Sequence[str],
) -> bool:
    """Return True if company_name matches an excluded consultancy/staffing pattern."""
    if not company_name or not company_name.strip():
        return False
    return any(_keyword_matches(company_name, kw) for kw in exclude_company_keywords)


def is_india_or_remote_eligible(
    location: str | None,
    work_mode: WorkMode,
    description: str,
    india_keywords: Sequence[str],
) -> bool:
    """Return True if job location/mode is eligible in India or unrestricted remote."""
    loc_text = (location or "").strip()

    # Explicit India city/country mention in location qualifies unless paired with US-only lock.
    non_india_keywords = [
        kw for kw in india_keywords if kw.strip().lower() != "remote"
    ]
    if loc_text and any(_keyword_matches(loc_text, kw) for kw in non_india_keywords):
        return True

    if _INDIA_EXPLICIT_RE.search(loc_text):
        return True

    # Reject explicit non-India geographic locks such as "Remote - US" or "US Only".
    if loc_text and any(pat.search(loc_text) for pat in _NON_INDIA_LOCATION_LOCKS):
        return False

    # Global/APAC/Remote locations qualify unless description adds a non-India work-auth lock.
    is_open_remote = (
        work_mode == WorkMode.REMOTE or bool(_GLOBAL_REMOTE_LOC_RE.search(loc_text))
    )
    if is_open_remote:
        if any(pat.search(description) for pat in _NON_INDIA_DESC_RESTRICTIONS):
            return False
        if _INDIA_EXPLICIT_RE.search(description):
            return True
        if not loc_text or _GLOBAL_REMOTE_LOC_RE.search(loc_text):
            return True

    # Fallback: missing location string, check description for explicit India cues.
    if not loc_text and _INDIA_EXPLICIT_RE.search(description):
        return True

    return False


def is_within_freshness(
    published_at_utc: str | None,
    max_age_hours: float | None,
    now_utc: datetime | None = None,
    *,
    allow_missing_published_at: bool = True,
) -> bool:
    """Return True if published_at_utc is within max_age_hours of now_utc."""
    if max_age_hours is None:
        return True
    if not published_at_utc:
        return allow_missing_published_at

    parsed_iso = parse_utc_timestamp(published_at_utc)
    if not parsed_iso:
        return False

    pub_dt = datetime.fromisoformat(parsed_iso[:-1] + "+00:00")
    ref_dt = now_utc.astimezone(UTC) if now_utc else datetime.now(UTC)
    cutoff = ref_dt - timedelta(hours=max_age_hours)
    return pub_dt >= cutoff
