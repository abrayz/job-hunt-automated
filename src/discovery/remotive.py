"""Remotive public remote jobs API adapter."""

from __future__ import annotations

import httpx

from discovery.base import DiscoverySourceError, JobSourceAdapter, RawJobListing


class RemotiveAdapter(JobSourceAdapter):
    """Fetches public remote job listings from Remotive's JSON API."""

    ats_platform = "remotive"
    BASE_URL = "https://remotive.com/api/remote-jobs"

    def __init__(
        self,
        *,
        category: str = "devops-sysadmin",
        source_name: str | None = None,
        client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        user_agent: str = "job-hunt-automated/0.1 (permitted-public-ats-discovery)",
    ) -> None:
        self.category = category.strip()
        super().__init__(
            source_name=source_name or f"remotive:{self.category}",
            client=client,
            timeout_seconds=timeout_seconds,
            user_agent=user_agent,
        )

    def fetch_jobs(self, limit: int | None = None) -> list[RawJobListing]:
        params = {"category": self.category} if self.category else None
        payload = self._get_json(self.BASE_URL, params=params)
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise DiscoverySourceError(
                self.source_name,
                "Unexpected Remotive payload shape: expected object with 'jobs' list",
                category="invalid_payload",
            )

        if limit is not None and limit <= 0:
            return []

        listings: list[RawJobListing] = []
        for item in payload["jobs"]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            company_name = str(item.get("company_name") or "").strip()
            source_url = str(item.get("url") or "").strip()
            if not title or not company_name or not source_url:
                continue

            location = str(item.get("candidate_required_location") or "").strip() or "Remote"
            salary = str(item.get("salary") or "").strip() or None
            job_type = str(item.get("job_type") or "").strip() or None
            published_raw = str(item.get("publication_date") or "").strip() or None

            listings.append(
                RawJobListing(
                    source_name=self.source_name,
                    external_job_id=str(item["id"]) if item.get("id") is not None else None,
                    company_name=company_name,
                    title=title,
                    location=location,
                    description_raw=str(item.get("description") or ""),
                    source_url=source_url,
                    published_at_raw=published_raw,
                    salary_raw=salary,
                    employment_type=job_type,
                    work_mode_hint="remote",
                    raw_payload=item,
                )
            )
            if limit is not None and len(listings) >= limit:
                break
        return listings
