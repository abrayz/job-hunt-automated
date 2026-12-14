"""Himalayas public remote jobs search API adapter."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx

from discovery.base import DiscoverySourceError, JobSourceAdapter, RawJobListing


def _epoch_to_iso(value: object) -> str | None:
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC).isoformat().replace("+00:00", "Z")
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


class HimalayasAdapter(JobSourceAdapter):
    """Fetches public remote job listings from Himalayas' search JSON API."""

    ats_platform = "himalayas"
    BASE_URL = "https://himalayas.app/jobs/api/search"

    def __init__(
        self,
        *,
        query: str = "devops",
        country: str = "India",
        source_name: str | None = None,
        client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        user_agent: str = "job-hunt-automated/0.1 (permitted-public-ats-discovery)",
    ) -> None:
        self.query = query.strip()
        self.country = country.strip()
        super().__init__(
            source_name=source_name or f"himalayas:{self.query or 'all'}",
            client=client,
            timeout_seconds=timeout_seconds,
            user_agent=user_agent,
        )

    def fetch_jobs(self, limit: int | None = None) -> list[RawJobListing]:
        if limit is not None and limit <= 0:
            return []

        params: dict[str, str | int] = {"limit": min(limit, 50) if limit is not None else 20}
        if self.query:
            params["q"] = self.query
        if self.country:
            params["country"] = self.country

        payload = self._get_json(self.BASE_URL, params=params)
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise DiscoverySourceError(
                self.source_name,
                "Unexpected Himalayas payload shape: expected object with 'jobs' list",
                category="invalid_payload",
            )

        listings: list[RawJobListing] = []
        for item in payload["jobs"]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            company_name = str(item.get("companyName") or "").strip()
            source_url = str(item.get("applicationLink") or item.get("guid") or "").strip()
            if not title or not company_name or not source_url:
                continue

            locs = item.get("locationRestrictions")
            if isinstance(locs, list) and locs:
                location = ", ".join(str(x).strip() for x in locs if str(x).strip()) or "Remote"
            else:
                location = self.country or "Remote"

            min_sal = item.get("minSalary")
            max_sal = item.get("maxSalary")
            currency = str(item.get("currency") or "").strip()
            salary_raw = None
            if min_sal is not None or max_sal is not None:
                lo = "" if min_sal is None else str(min_sal)
                hi = "" if max_sal is None else str(max_sal)
                salary_raw = f"{currency} {lo}-{hi}".strip(" -")

            desc = str(item.get("description") or item.get("excerpt") or "")
            listings.append(
                RawJobListing(
                    source_name=self.source_name,
                    external_job_id=str(item.get("guid") or source_url),
                    company_name=company_name,
                    title=title,
                    location=location,
                    description_raw=desc,
                    source_url=source_url,
                    published_at_raw=_epoch_to_iso(item.get("pubDate")),
                    salary_raw=salary_raw,
                    employment_type=str(item.get("employmentType") or "").strip() or None,
                    work_mode_hint="remote",
                    raw_payload=item,
                )
            )
            if limit is not None and len(listings) >= limit:
                break
        return listings
