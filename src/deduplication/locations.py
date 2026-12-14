"""Indian city and multi-location canonicalization helpers."""

from __future__ import annotations

import re

_CITY_ALIASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bbangalore\b|\bbengaluru\b", re.IGNORECASE), "Bengaluru"),
    (
        re.compile(
            r"\bdelhi\s+ncr\b|\bnew\s+delhi\b|\bgurugram\b|\bgurgaon\b|\bnoida\b"
            r"|\bgreater\s+noida\b|\bfaridabad\b|\bghaziabad\b|\bdelhi\b",
            re.IGNORECASE,
        ),
        "Delhi NCR",
    ),
    (
        re.compile(r"\bnavi\s+mumbai\b|\bbombay\b|\bmumbai\b|\bthane\b", re.IGNORECASE),
        "Mumbai",
    ),
    (re.compile(r"\bmadras\b|\bchennai\b", re.IGNORECASE), "Chennai"),
    (re.compile(r"\bhyderabad\b|\bsecunderabad\b", re.IGNORECASE), "Hyderabad"),
    (re.compile(r"\bpoona\b|\bpune\b", re.IGNORECASE), "Pune"),
    (re.compile(r"\bcalcutta\b|\bkolkata\b", re.IGNORECASE), "Kolkata"),
    (
        re.compile(r"\btrivandrum\b|\bthiruvananthapuram\b", re.IGNORECASE),
        "Thiruvananthapuram",
    ),
    (re.compile(r"\bcochin\b|\bkochi\b", re.IGNORECASE), "Kochi"),
)

_MULTI_SEP_RE = re.compile(r"\s*(?:[;|/]+|\band\b)\s*", re.IGNORECASE)
_SPACE_RE = re.compile(r"\s+")


def _replace_city_aliases(segment: str) -> str:
    result = segment
    for pattern, canonical in _CITY_ALIASES:
        result = pattern.sub(canonical, result)
    return _SPACE_RE.sub(" ", result).strip(" ,")


def canonicalize_location(raw_location: str | None) -> str | None:
    """Canonicalize Indian city aliases while preserving multi-location clarity."""
    if raw_location is None:
        return None
    cleaned = _SPACE_RE.sub(" ", raw_location).strip()
    if not cleaned:
        return None

    major_parts = _MULTI_SEP_RE.split(cleaned)
    tokens: list[str] = []
    seen_lower: set[str] = set()

    for part in major_parts:
        subparts = [s.strip() for s in part.split(",") if s.strip()]
        for sub in subparts:
            canonical = _replace_city_aliases(sub)
            if not canonical:
                continue
            key = canonical.lower()
            if key not in seen_lower:
                seen_lower.add(key)
                tokens.append(canonical)

    if not tokens:
        return None
    return ", ".join(tokens)
