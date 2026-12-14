"""Base models and HTTP adapter interface for permitted public job discovery sources."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import httpx
from pydantic import BaseModel, Field


class DiscoverySourceError(Exception):
    """Typed error raised when fetching or parsing a discovery source fails."""

    def __init__(
        self,
        source_name: str,
        message: str,
        *,
        category: str = "http_error",
        status_code: int | None = None,
    ) -> None:
        super().__init__(f"[{source_name}] {message}")
        self.source_name = source_name
        self.message = message
        self.category = category
        self.status_code = status_code


class RawJobListing(BaseModel):
    """Untrusted raw job record returned by a public ATS or job-board adapter."""

    source_name: str
    external_job_id: str | None = None
    company_name: str
    title: str
    location: str | None = None
    description_raw: str = ""
    source_url: str
    published_at_raw: str | None = None
    salary_raw: str | None = None
    employment_type: str | None = None
    work_mode_hint: str | None = None
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class JobSourceAdapter(ABC):
    """Abstract base class for public job-source adapters with injectable HTTP client."""

    ats_platform: str | None = None

    def __init__(
        self,
        *,
        source_name: str,
        client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        user_agent: str = "job-hunt-automated/0.1 (permitted-public-ats-discovery)",
    ) -> None:
        self.source_name = source_name
        self._client = client
        self.timeout_seconds = timeout_seconds
        self.user_agent = user_agent

    def _get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        """Perform a GET request and return decoded JSON, translating failures safely."""
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
        }
        try:
            if self._client is not None:
                response = self._client.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=self.timeout_seconds,
                )
            else:
                with httpx.Client(timeout=self.timeout_seconds, follow_redirects=True) as client:
                    response = client.get(url, params=params, headers=headers)
        except httpx.TimeoutException as exc:
            raise DiscoverySourceError(
                self.source_name,
                f"Request timed out after {self.timeout_seconds}s",
                category="timeout",
            ) from exc
        except httpx.ConnectError as exc:
            raise DiscoverySourceError(
                self.source_name,
                f"Connection failed: {exc}",
                category="connection_error",
            ) from exc
        except httpx.HTTPError as exc:
            raise DiscoverySourceError(
                self.source_name,
                f"HTTP client error: {exc}",
                category="http_error",
            ) from exc

        status = response.status_code
        if status == 429:
            raise DiscoverySourceError(
                self.source_name,
                "Rate limited by source (HTTP 429)",
                category="rate_limit",
                status_code=429,
            )
        if status in (401, 403):
            raise DiscoverySourceError(
                self.source_name,
                f"Access denied by source (HTTP {status}); skipping without bypass",
                category="access_denied",
                status_code=status,
            )
        if status >= 500:
            raise DiscoverySourceError(
                self.source_name,
                f"Upstream server error (HTTP {status})",
                category="server_error",
                status_code=status,
            )
        if status >= 400:
            raise DiscoverySourceError(
                self.source_name,
                f"Unexpected HTTP {status} from source",
                category="http_error",
                status_code=status,
            )

        try:
            return response.json()
        except ValueError as exc:
            raise DiscoverySourceError(
                self.source_name,
                f"Malformed JSON payload: {exc}",
                category="invalid_json",
                status_code=status,
            ) from exc

    @abstractmethod
    def fetch_jobs(self, limit: int | None = None) -> list[RawJobListing]:
        """Fetch raw job listings from this source."""
