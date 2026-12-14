"""SmartRecruiters public postings API adapter."""

from __future__ import annotations

import httpx

from discovery.base import DiscoverySourceError, JobSourceAdapter, RawJobListing


class SmartRecruitersAdapter(JobSourceAdapter):
    """Fetches active public job postings from SmartRecruiters for one company."""

    ats_platform = "smartrecruiters"
    BASE_URL = "https://api.smartrecruiters.com/v1/companies"

    def __init__(
        self,
        company_id: str,
        *,
        query: str | None = None,
        country: str | None = "in",
        company_name: str | None = None,
        source_name: str | None = None,
        client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        user_agent: str = "job-hunt-automated/0.1 (permitted-public-ats-discovery)",
    ) -> None:
        self.company_id = company_id.strip()
        if not self.company_id:
            raise ValueError("company_id must not be empty")
        self.query = query.strip() if query else None
        self.country = country.strip() if country else None
        self.company_name = company_name or self.company_id
        super().__init__(
            source_name=source_name or f"smartrecruiters:{self.company_id}",
            client=client,
            timeout_seconds=timeout_seconds,
            user_agent=user_agent,
        )

    def fetch_jobs(self, limit: int | None = None) -> list[RawJobListing]:
        if limit is not None and limit <= 0:
            return []

        params: dict[str, str | int] = {"limit": min(limit, 100) if limit is not None else 50}
        if self.query:
            params["q"] = self.query
        if self.country:
            params["country"] = self.country

        url = f"{self.BASE_URL}/{self.company_id}/postings"
        payload = self._get_json(url, params=params)
        if not isinstance(payload, dict) or not isinstance(payload.get("content"), list):
            raise DiscoverySourceError(
                self.source_name,
                "Unexpected SmartRecruiters payload shape: expected object with 'content' list",
                category="invalid_payload",
            )

        listings: list[RawJobListing] = []
        for item in payload["content"]:
            if not isinstance(item, dict):
                continue
            posting_id = str(item.get("id") or "").strip()
            title = str(item.get("name") or "").strip()
            if not posting_id or not title:
                continue

            comp_obj = item.get("company") if isinstance(item.get("company"), dict) else {}
            company_name = str(comp_obj.get("name") or self.company_name).strip()

            loc_obj = item.get("location") if isinstance(item.get("location"), dict) else {}
            city = str(loc_obj.get("city") or "").strip()
            region = str(loc_obj.get("region") or "").strip()
            country_code = str(loc_obj.get("country") or "").strip()
            country_label = "India" if country_code.lower() == "in" else country_code.upper()
            loc_parts = [p for p in (city, region, country_label) if p]
            location = ", ".join(loc_parts) or None
            is_remote = bool(loc_obj.get("remote"))

            source_url = str(item.get("applyUrl") or "").strip()
            if not source_url:
                source_url = f"https://jobs.smartrecruiters.com/{self.company_id}/{posting_id}"

            emp_obj = (
                item.get("typeOfEmployment")
                if isinstance(item.get("typeOfEmployment"), dict)
                else {}
            )
            employment_type = str(emp_obj.get("label") or "").strip() or None

            dept_obj = item.get("department") if isinstance(item.get("department"), dict) else {}
            func_obj = item.get("function") if isinstance(item.get("function"), dict) else {}
            meta_parts = [
                str(x).strip()
                for x in (dept_obj.get("label"), func_obj.get("label"))
                if x and str(x).strip()
            ]
            desc = f"{title}. " + (" | ".join(meta_parts) if meta_parts else "")

            listings.append(
                RawJobListing(
                    source_name=self.source_name,
                    external_job_id=posting_id,
                    company_name=company_name,
                    title=title,
                    location=location,
                    description_raw=desc.strip(),
                    source_url=source_url,
                    published_at_raw=str(item.get("releasedDate") or "").strip() or None,
                    employment_type=employment_type,
                    work_mode_hint="remote" if is_remote else None,
                    raw_payload=item,
                )
            )
            if limit is not None and len(listings) >= limit:
                break
        return listings
