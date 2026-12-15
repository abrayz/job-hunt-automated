"""Base models and HTTP adapter interface for permitted public job discovery sources."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx
from pydantic import BaseModel, Field

_MAX_REDIRECTS = 5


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
        max_age_hours: float | None = None,
        allow_redirects: bool = True,
    ) -> None:
        self.source_name = source_name
        self._client = client
        self.timeout_seconds = timeout_seconds
        self.user_agent = user_agent
        self.max_age_hours = max_age_hours
        self._allow_redirects = allow_redirects

    def _get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        """Perform a GET request and return decoded JSON, translating failures safely."""
        return self._request_json(
            "GET",
            url,
            params=params,
            extra_headers=extra_headers,
        )

    def _post_json(
        self,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        """Perform a POST request and return decoded JSON, translating failures safely."""
        return self._request_json(
            "POST",
            url,
            params=params,
            json_body=json_body,
            extra_headers=extra_headers,
        )

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        """Execute an HTTP request and return decoded JSON, translating failures safely."""
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)

        current_method = method
        current_url = url
        current_params = params
        current_json = json_body
        response: httpx.Response | None = None

        for _ in range(_MAX_REDIRECTS + 1):
            try:
                if self._client is not None:
                    response = self._send_with_client(
                        self._client,
                        current_method,
                        current_url,
                        params=current_params,
                        json_body=current_json,
                        headers=headers,
                        timeout=self.timeout_seconds,
                    )
                else:
                    with httpx.Client(timeout=self.timeout_seconds, follow_redirects=False) as c:
                        response = self._send_with_client(
                            c,
                            current_method,
                            current_url,
                            params=current_params,
                            json_body=current_json,
                            headers=headers,
                        )
            except httpx.InvalidURL as exc:
                raise DiscoverySourceError(
                    self.source_name,
                    f"Invalid request URL: {exc}",
                    category="invalid_url",
                ) from exc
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
            if 300 <= status < 400:
                if not self._allow_redirects:
                    raise DiscoverySourceError(
                        self.source_name,
                        f"Redirect blocked by adapter policy (HTTP {status})",
                        category="redirect_blocked",
                        status_code=status,
                    )
                location = response.headers.get("location")
                if not location:
                    raise DiscoverySourceError(
                        self.source_name,
                        f"Redirect response missing Location header (HTTP {status})",
                        category="http_error",
                        status_code=status,
                    )
                target = urljoin(current_url, location)
                parsed = urlsplit(target)
                if parsed.scheme.lower() != "https" or not parsed.netloc:
                    raise DiscoverySourceError(
                        self.source_name,
                        f"Blocked non-HTTPS or invalid redirect target (HTTP {status})",
                        category="invalid_url",
                        status_code=status,
                    )
                current_url = target
                current_params = None
                if status in (301, 302, 303) and current_method == "POST":
                    current_method = "GET"
                    current_json = None
                continue
            break
        else:
            raise DiscoverySourceError(
                self.source_name,
                f"Exceeded maximum redirects ({_MAX_REDIRECTS})",
                category="http_error",
                status_code=response.status_code if response is not None else None,
            )

        assert response is not None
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

    @staticmethod
    def _send_with_client(
        client: httpx.Client,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        kwargs: dict[str, Any] = {
            "params": params,
            "headers": headers,
            "follow_redirects": False,
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        if method == "POST":
            return client.post(url, json=json_body, **kwargs)
        return client.get(url, **kwargs)

    @abstractmethod
    def fetch_jobs(self, limit: int | None = None) -> list[RawJobListing]:
        """Fetch raw job listings from this source."""
