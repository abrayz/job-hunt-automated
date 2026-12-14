"""Deterministic job deduplication and cross-source provenance classification."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from core.contracts import NormalizedJob, WorkMode
from deduplication.locations import canonicalize_location

_PUNCT_RE = re.compile(r"[^a-z0-9\s]+")
_SPACE_RE = re.compile(r"\s+")
_COMPANY_SUFFIX_RE = re.compile(
    r"\b(?:inc|incorporated|llc|ltd|limited|pvt|private|corp|corporation|gmbh|plc|llp)\b"
)


def normalize_dedup_token(text: str | None, *, strip_company_suffixes: bool = False) -> str:
    """Normalize text into lowercase alphanumeric tokens for deterministic hashing."""
    if not text:
        return ""
    cleaned = text.lower().strip()
    cleaned = _PUNCT_RE.sub(" ", cleaned)
    if strip_company_suffixes:
        cleaned = _COMPANY_SUFFIX_RE.sub(" ", cleaned)
    return _SPACE_RE.sub(" ", cleaned).strip()


def compute_dedup_key(
    company_name: str,
    title: str,
    location: str | None,
    work_mode: WorkMode | str,
) -> str:
    """Compute a stable SHA-256 deduplication key across normalized job attributes."""
    canonical_loc = canonicalize_location(location)
    mode_str = work_mode.value if isinstance(work_mode, WorkMode) else str(work_mode or "")
    parts = [
        normalize_dedup_token(company_name, strip_company_suffixes=True),
        normalize_dedup_token(title),
        normalize_dedup_token(canonical_loc),
        normalize_dedup_token(mode_str),
    ]
    payload = "|".join(parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def classify_incoming_job(
    existing_job: dict[str, Any] | None,
    existing_sources: list[dict[str, Any]],
    incoming_job: NormalizedJob,
) -> str:
    """Classify an incoming job against existing database state.

    Returns one of:
    - ``"new"``: no matching job exists yet.
    - ``"duplicate_source_added"``: existing job matched, and this ``(source_name, source_url)``
      is a newly discovered provenance source for the same vacancy.
    - ``"refreshed"``: existing job and same ``(source_name, source_url)`` already recorded
      (re-seen, updated, or re-activated listing).
    """
    if existing_job is None:
        return "new"

    incoming_pair = (incoming_job.source_name, incoming_job.source_url)
    known_pairs = {
        (str(src.get("source_name") or ""), str(src.get("source_url") or ""))
        for src in existing_sources
    }
    if incoming_pair in known_pairs:
        return "refreshed"
    return "duplicate_source_added"
