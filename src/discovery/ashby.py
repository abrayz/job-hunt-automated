"""Ashby public posting API adapter."""

from __future__ import annotations

from typing import Any

import httpx

from discovery.base import DiscoverySourceError, JobSourceAdapter, RawJobListing


class AshbyAdapter(JobSourceAdapter):
    """Fetches open roles from Ashby's public job-board posting API."""

    ats_platform = "ashby"
    BASE_URL = "https://api.ashbyhq.com/posting-api/job-board/{board_name}"

    def __init__(
        self,
        board_name: str,
        *,
        company_name: str | None = None,
        source_name: str | None = None,
        client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        user_agent: str = "job-hunt-automated/0.1 (permitted-public-ats-discovery)",
    ) -> None:
        self.board_name = board_name.strip()
        self.company_name = company_name or self.board_name
        super().__init__(
            source_name=source_name or f"ashby:{self.board_name}",
            client=client,
            timeout_seconds=timeout_seconds,
            user_agent=user_agent,
        )

    def fetch_jobs(self, limit: int | None = None) -> list[RawJobListing]:
        url = self.BASE_URL.format(board_name=self.board_name)
        payload = self._get_json(url, params={"includeCompensation": "true"})
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise DiscoverySourceError(
                self.source_name,
                "Unexpected Ashby payload shape: expected object with 'jobs' list",
                category="invalid_payload",
            )

        if limit is not None and limit <= 0:
            return []

        listings: list[RawJobListing] = []
        for item in payload["jobs"]:
            if not isinstance(item, dict):
                continue
            if item.get("isListed") is False:
                continue
            title = str(item.get("title") or "").strip()
            source_url = str(item.get("jobUrl") or item.get("applyUrl") or "").strip()
            if not title or not source_url:
                continue

            location = _combine_ashby_locations(item)
            description_raw = str(
                item.get("descriptionHtml") or item.get("descriptionPlain") or ""
            )
            work_mode_hint = _extract_ashby_work_mode(item)
            salary_raw = _extract_ashby_compensation(item.get("compensation"))

            listings.append(
                RawJobListing(
                    source_name=self.source_name,
                    external_job_id=str(item["id"]) if item.get("id") is not None else None,
                    company_name=self.company_name,
                    title=title,
                    location=location,
                    description_raw=description_raw,
                    source_url=source_url,
                    published_at_raw=str(item["publishedAt"]) if item.get("publishedAt") else None,
                    salary_raw=salary_raw,
                    employment_type=(
                        str(item["employmentType"]).strip() if item.get("employmentType") else None
                    ),
                    work_mode_hint=work_mode_hint,
                    raw_payload=item,
                )
            )
            if limit is not None and len(listings) >= limit:
                break
        return listings


def _combine_ashby_locations(item: dict[str, Any]) -> str | None:
    parts: list[str] = []
    primary = str(item.get("location") or "").strip()
    if primary:
        parts.append(primary)
    secondary = item.get("secondaryLocations")
    if isinstance(secondary, list):
        for entry in secondary:
            if isinstance(entry, dict):
                loc = str(entry.get("location") or entry.get("locationName") or "").strip()
            else:
                loc = str(entry or "").strip()
            if loc and loc not in parts:
                parts.append(loc)
    return ", ".join(parts) if parts else None


def _extract_ashby_work_mode(item: dict[str, Any]) -> str | None:
    workplace = item.get("workplaceType")
    if isinstance(workplace, str) and workplace.strip():
        return workplace.strip()
    if item.get("isRemote") is True:
        return "remote"
    return None


def _extract_ashby_compensation(comp: Any) -> str | None:
    if not isinstance(comp, dict):
        return None
    summary = comp.get("compensationTierSummary") or comp.get("scrapeableCompensationSalarySummary")
    if isinstance(summary, str) and summary.strip():
        return summary.strip()
    return None
