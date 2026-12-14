"""Deterministic deduplication and source provenance helpers."""

from deduplication.deduplicator import (
    classify_incoming_job,
    compute_dedup_key,
    normalize_dedup_token,
)

__all__ = [
    "classify_incoming_job",
    "compute_dedup_key",
    "normalize_dedup_token",
]
