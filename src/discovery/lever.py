"""Lever public postings API adapter."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

from discovery.base import DiscoverySourceError, JobSourceAdapter, RawJobListing


class LeverAdapter(JobSourceAdapter):
    """Fetches open roles from Lever's public Postings JSON API."""

    ats_platform = "lever"
    BASE_URL = "https://api.lever.co/v0/postings/{company_slug}"

    def __init__(
        self,
        company_slug: str,
        *,
        company_name: str | None = None,
        source_name: str | None = None,
        client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        user_agent: str = "job-hunt-automated/0.1 (permitted-public-ats-discovery)",
    ) -> None:
        self.company_slug = company_slug.strip()
        self.company_name = company_name or self.company_slug
        super().__init__(
            source_name=source_name or f"lever:{self.company_slug}",
            client=client,
            timeout_seconds=timeout_seconds,
            user_agent=user_agent,
        )

    def fetch_jobs(self, limit: int | None = None) -> list[RawJobListing]:
        url = self.BASE_URL.format(company_slug=self.company_slug)
        payload = self._get_json(url, params={"mode": "json"})
        if not isinstance(payload, list):
            raise DiscoverySourceError(
                self.source_name,
                "Unexpected Lever payload shape: expected JSON list of postings",
                category="invalid_payload",
            )

        if limit is not None and limit <= 0:
            return []

        listings: list[RawJobListing] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            title = str(item.get("text") or "").strip()
            source_url = str(item.get("hostedUrl") or item.get("applyUrl") or "").strip()
            if not title or not source_url:
                continue

            categories = item.get("categories") if isinstance(item.get("categories"), dict) else {}
            location = _clean_optional_str(categories.get("location"))
            all_locations = categories.get("allLocations")
            if not location and isinstance(all_locations, list) and all_locations:
                location = ", ".join(str(loc).strip() for loc in all_locations if str(loc).strip())

            description_raw = _build_lever_description(item)
            published_raw = _format_lever_created_at(item.get("createdAt"))
            workplace = _clean_optional_str(item.get("workplaceType"))

            listings.append(
                RawJobListing(
                    source_name=self.source_name,
                    external_job_id=_clean_optional_str(item.get("id")),
                    company_name=self.company_name,
                    title=title,
                    location=location,
                    description_raw=description_raw,
                    source_url=source_url,
                    published_at_raw=published_raw,
                    salary_raw=_extract_lever_salary(item),
                    employment_type=_clean_optional_str(categories.get("commitment")),
                    work_mode_hint=workplace,
                    raw_payload=item,
                )
            )
            if limit is not None and len(listings) >= limit:
                break
        return listings


def _clean_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _build_lever_description(item: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("descriptionPlain", "description", "additionalPlain", "additional"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
            if key in ("descriptionPlain", "description"):
                break
    lists_block = item.get("lists")
    if isinstance(lists_block, list):
        for section in lists_block:
            if not isinstance(section, dict):
                continue
            heading = _clean_optional_str(section.get("text"))
            content = _clean_optional_str(section.get("content"))
            if heading:
                parts.append(heading)
            if content:
                parts.append(content)
    return "\n\n".join(parts)


def _format_lever_created_at(raw_created: Any) -> str | None:
    if raw_created is None:
        return None
    if isinstance(raw_created, (int, float)):
        seconds = raw_created / 1000.0 if raw_created > 1e12 else float(raw_created)
        dt = datetime.fromtimestamp(seconds, tz=UTC)
        return dt.isoformat().replace("+00:00", "Z")
    return _clean_optional_str(raw_created)


def _extract_lever_salary(item: dict[str, Any]) -> str | None:
    salary_range = item.get("salaryRange")
    if not isinstance(salary_range, dict):
        return None
    currency = _clean_optional_str(salary_range.get("currency")) or ""
    low = salary_range.get("min")
    high = salary_range.get("max")
    interval = _clean_optional_str(salary_range.get("interval")) or ""
    if low is None and high is None:
        return None
    low_str = str(low) if low is not None else ""
    high_str = str(high) if high is not None else ""
    return f"{currency} {low_str} - {high_str} {interval}".strip()
