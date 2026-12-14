"""Greenhouse public job board API adapter."""

from __future__ import annotations

from typing import Any

import httpx

from discovery.base import DiscoverySourceError, JobSourceAdapter, RawJobListing


class GreenhouseAdapter(JobSourceAdapter):
    """Fetches open roles from Greenhouse's public Job Board JSON API."""

    ats_platform = "greenhouse"
    BASE_URL = "https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs"

    def __init__(
        self,
        board_token: str,
        *,
        company_name: str | None = None,
        source_name: str | None = None,
        client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        user_agent: str = "job-hunt-automated/0.1 (permitted-public-ats-discovery)",
    ) -> None:
        self.board_token = board_token.strip()
        self.company_name = company_name or self.board_token
        super().__init__(
            source_name=source_name or f"greenhouse:{self.board_token}",
            client=client,
            timeout_seconds=timeout_seconds,
            user_agent=user_agent,
        )

    def fetch_jobs(self, limit: int | None = None) -> list[RawJobListing]:
        url = self.BASE_URL.format(board_token=self.board_token)
        payload = self._get_json(url, params={"content": "true"})
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise DiscoverySourceError(
                self.source_name,
                "Unexpected Greenhouse payload shape: expected object with 'jobs' list",
                category="invalid_payload",
            )

        if limit is not None and limit <= 0:
            return []

        listings: list[RawJobListing] = []
        for item in payload["jobs"]:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            source_url = str(item.get("absolute_url") or "").strip()
            if not title or not source_url:
                continue

            location_obj = item.get("location")
            location_name = (
                str(location_obj.get("name") or "").strip()
                if isinstance(location_obj, dict)
                else None
            )
            published_raw = item.get("first_published") or item.get("updated_at")
            company = str(item.get("company_name") or self.company_name).strip()
            work_mode_hint = _extract_greenhouse_work_mode(item)

            listings.append(
                RawJobListing(
                    source_name=self.source_name,
                    external_job_id=str(item["id"]) if item.get("id") is not None else None,
                    company_name=company,
                    title=title,
                    location=location_name or None,
                    description_raw=str(item.get("content") or ""),
                    source_url=source_url,
                    published_at_raw=str(published_raw) if published_raw else None,
                    employment_type=_extract_greenhouse_metadata(item, "employment_type"),
                    work_mode_hint=work_mode_hint,
                    raw_payload=item,
                )
            )
            if limit is not None and len(listings) >= limit:
                break
        return listings


def _extract_greenhouse_metadata(item: dict[str, Any], target_name: str) -> str | None:
    metadata = item.get("metadata")
    if not isinstance(metadata, list):
        return None
    for entry in metadata:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "").strip().lower().replace(" ", "_")
        if name == target_name and entry.get("value"):
            return str(entry["value"]).strip()
    return None


def _extract_greenhouse_work_mode(item: dict[str, Any]) -> str | None:
    for key in ("workplace_type", "work_mode", "remote"):
        val = _extract_greenhouse_metadata(item, key)
        if val:
            return val
    return None
