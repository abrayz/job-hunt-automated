"""Adzuna India public job search API adapter."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, quote_plus

import httpx

from discovery.base import DiscoverySourceError, JobSourceAdapter, RawJobListing

_CREDENTIAL_PARAM_RE = re.compile(
    r"((?:app_id|app_key)=)[^&\s'\"]+",
    re.IGNORECASE,
)


def _format_inr_salary_lpa(salary_min: Any, salary_max: Any) -> str | None:
    """Convert Adzuna INR rupee figures (>10000) into an LPA string for normalizer extraction."""
    low = _to_lpa(salary_min)
    high = _to_lpa(salary_max)
    if low is not None and high is not None:
        if low > high:
            low, high = high, low
        return f"{low:.1f} - {high:.1f} LPA"
    if low is not None:
        return f"{low:.1f}+ LPA"
    if high is not None:
        return f"Up to {high:.1f} LPA"
    return None


def _to_lpa(raw_val: Any) -> float | None:
    if raw_val is None or isinstance(raw_val, bool):
        return None
    try:
        num = float(raw_val)
    except (TypeError, ValueError):
        return None
    if num <= 10_000:
        return None
    return round(num / 100_000.0, 1)


class AdzunaIndiaAdapter(JobSourceAdapter):
    """Fetches India job listings from Adzuna's public search API."""

    ats_platform = "adzuna"
    BASE_URL = "https://api.adzuna.com/v1/api/jobs/in/search"

    def __init__(
        self,
        *,
        app_id: str,
        app_key: str,
        query: str = "devops",
        where: str | None = None,
        max_days_old: int = 7,
        results_per_page: int = 50,
        max_pages: int = 2,
        source_name: str | None = None,
        client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        user_agent: str = "job-hunt-automated/0.1 (permitted-public-ats-discovery)",
        max_age_hours: float | None = None,
    ) -> None:
        cleaned_id = app_id.strip()
        cleaned_key = app_key.strip()
        if not cleaned_id or not cleaned_key:
            raise ValueError("Adzuna app_id and app_key must not be empty")

        self._app_id = cleaned_id
        self._app_key = cleaned_key
        self.query = query.strip() or "devops"
        self.where = where.strip() if where and where.strip() else None
        self.max_days_old = max(1, max_days_old)
        self.results_per_page = max(1, min(results_per_page, 50))
        self.max_pages = max(1, max_pages)
        slug = self.query.lower().replace(" ", "_")
        super().__init__(
            source_name=source_name or f"adzuna:in:{slug}",
            client=client,
            timeout_seconds=timeout_seconds,
            user_agent=user_agent,
            max_age_hours=max_age_hours,
            allow_redirects=False,
        )

    def _scrub_secrets(self, text: str) -> str:
        scrubbed = _CREDENTIAL_PARAM_RE.sub(r"\1[REDACTED]", text)
        for secret in (
            self._app_id,
            self._app_key,
            quote(self._app_id, safe=""),
            quote(self._app_key, safe=""),
            quote_plus(self._app_id),
            quote_plus(self._app_key),
        ):
            if secret:
                scrubbed = scrubbed.replace(secret, "[REDACTED]")
        return scrubbed

    def _scrub_value(self, value: Any) -> Any:
        """Recursively scrub credentials from nested dict/list/string payloads."""
        if isinstance(value, str):
            return self._scrub_secrets(value)
        if isinstance(value, (list, tuple)):
            return [self._scrub_value(item) for item in value]
        if isinstance(value, dict):
            return {
                self._scrub_secrets(str(k)): self._scrub_value(v)
                for k, v in value.items()
                if str(k).lower() not in {"app_id", "app_key"}
            }
        return value

    def fetch_jobs(self, limit: int | None = None) -> list[RawJobListing]:
        if limit is not None and limit <= 0:
            return []

        listings: list[RawJobListing] = []
        for page in range(1, self.max_pages + 1):
            remaining = limit - len(listings) if limit is not None else self.results_per_page
            if remaining <= 0:
                break
            per_page = min(self.results_per_page, remaining)

            params: dict[str, Any] = {
                "app_id": self._app_id,
                "app_key": self._app_key,
                "what": self.query,
                "max_days_old": self.max_days_old,
                "results_per_page": per_page,
                "content-type": "application/json",
            }
            if self.where:
                params["where"] = self.where

            url = f"{self.BASE_URL}/{page}"
            try:
                payload = self._get_json(url, params=params)
            except DiscoverySourceError as exc:
                raise DiscoverySourceError(
                    exc.source_name,
                    self._scrub_secrets(exc.message),
                    category=exc.category,
                    status_code=exc.status_code,
                ) from None
            except httpx.HTTPError as exc:
                raise DiscoverySourceError(
                    self.source_name,
                    self._scrub_secrets(f"HTTP client error: {exc}"),
                    category="http_error",
                ) from None

            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise DiscoverySourceError(
                    self.source_name,
                    "Unexpected Adzuna payload shape: expected object with 'results' list",
                    category="invalid_payload",
                )

            results = payload["results"]
            if not results:
                break

            for item in results:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                redirect_url = str(item.get("redirect_url") or "").strip()
                if not title or not redirect_url:
                    continue

                company_obj = item.get("company")
                company_name = (
                    str(company_obj.get("display_name") or "").strip()
                    if isinstance(company_obj, dict)
                    else ""
                ) or "Unknown Company"

                loc_obj = item.get("location")
                location = (
                    str(loc_obj.get("display_name") or "").strip()
                    if isinstance(loc_obj, dict)
                    else ""
                ) or None

                contract_time = str(item.get("contract_time") or "").strip()
                contract_type = str(item.get("contract_type") or "").strip()
                emp_parts = [p for p in (contract_time, contract_type) if p]
                employment_type = " / ".join(emp_parts) if emp_parts else None

                safe_url = self._scrub_secrets(redirect_url)
                safe_payload = self._scrub_value(item)

                listings.append(
                    RawJobListing(
                        source_name=self.source_name,
                        external_job_id=str(item["id"]) if item.get("id") is not None else None,
                        company_name=company_name,
                        title=title,
                        location=location,
                        description_raw=str(item.get("description") or ""),
                        source_url=safe_url,
                        published_at_raw=str(item.get("created") or "").strip() or None,
                        salary_raw=_format_inr_salary_lpa(
                            item.get("salary_min"),
                            item.get("salary_max"),
                        ),
                        employment_type=employment_type,
                        raw_payload=safe_payload,
                    )
                )
                if limit is not None and len(listings) >= limit:
                    return listings

            if len(results) < per_page:
                break

        return listings
