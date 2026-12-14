"""Workable public job-board widget JSON API adapter."""

from __future__ import annotations

import httpx

from discovery.base import DiscoverySourceError, JobSourceAdapter, RawJobListing


class WorkableAdapter(JobSourceAdapter):
    """Fetches public job listings from Workable's read-only widget JSON endpoint."""

    ats_platform = "workable"
    BASE_URL = "https://apply.workable.com/api/v1/widget/accounts"

    def __init__(
        self,
        subdomain: str,
        *,
        company_name: str | None = None,
        source_name: str | None = None,
        client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        user_agent: str = "job-hunt-automated/0.1 (permitted-public-ats-discovery)",
    ) -> None:
        self.subdomain = subdomain.strip()
        if not self.subdomain:
            raise ValueError("subdomain must not be empty")
        self.company_name = company_name or self.subdomain
        super().__init__(
            source_name=source_name or f"workable:{self.subdomain}",
            client=client,
            timeout_seconds=timeout_seconds,
            user_agent=user_agent,
        )

    def fetch_jobs(self, limit: int | None = None) -> list[RawJobListing]:
        if limit is not None and limit <= 0:
            return []

        url = f"{self.BASE_URL}/{self.subdomain}"
        payload = self._get_json(url, params={"details": "true"})
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise DiscoverySourceError(
                self.source_name,
                "Unexpected Workable payload shape: expected object with 'jobs' list",
                category="invalid_payload",
            )

        board_company = str(payload.get("name") or self.company_name).strip()
        listings: list[RawJobListing] = []
        for item in payload["jobs"]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            source_url = str(item.get("url") or item.get("shortlink") or "").strip()
            if not title or not source_url:
                continue

            loc_parts = [
                str(item.get(k) or "").strip()
                for k in ("city", "state", "country")
                if str(item.get(k) or "").strip()
            ]
            location = ", ".join(loc_parts) or None
            if not location and item.get("telecommuting"):
                location = "Remote"

            desc = str(item.get("full_description") or item.get("description") or "")
            ext_id = str(item.get("shortcode") or item.get("id") or source_url)
            listings.append(
                RawJobListing(
                    source_name=self.source_name,
                    external_job_id=ext_id,
                    company_name=board_company,
                    title=title,
                    location=location,
                    description_raw=desc,
                    source_url=source_url,
                    published_at_raw=str(item.get("published_on") or "").strip() or None,
                    employment_type=str(item.get("employment_type") or "").strip() or None,
                    work_mode_hint="remote" if item.get("telecommuting") else None,
                    raw_payload=item,
                )
            )
            if limit is not None and len(listings) >= limit:
                break
        return listings
