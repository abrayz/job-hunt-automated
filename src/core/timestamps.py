"""Shared UTC timestamp parsing utilities across discovery, normalisation, and matching."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


def parse_utc_timestamp(raw_ts: str | int | float | None) -> str | None:
    """Parse ISO-8601, RFC-2822, or epoch timestamps to ISO-8601 UTC string, or None."""
    if raw_ts is None:
        return None
    if isinstance(raw_ts, (int, float)):
        seconds = raw_ts / 1000.0 if raw_ts > 1e12 else float(raw_ts)
        try:
            dt = datetime.fromtimestamp(seconds, tz=UTC)
            return dt.isoformat().replace("+00:00", "Z")
        except (OSError, OverflowError, ValueError):
            return None

    text = str(raw_ts).strip()
    if not text:
        return None

    if re.fullmatch(r"\d{10,13}(?:\.\d+)?", text):
        return parse_utc_timestamp(float(text))

    iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        else:
            dt = dt.astimezone(UTC)
        return dt.isoformat().replace("+00:00", "Z")
    except ValueError:
        pass

    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        else:
            dt = dt.astimezone(UTC)
        return dt.isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError):
        return None
