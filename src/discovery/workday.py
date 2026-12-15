"""Workday CXS public job-board JSON API adapter."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx

from discovery.base import DiscoverySourceError, JobSourceAdapter, RawJobListing
from normalisation.normalizer import parse_utc_timestamp

logger = logging.getLogger("job_hunt.discovery.workday")

_WORKDAY_HOST_RE = re.compile(
    r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.myworkdayjobs\.com$",
    re.IGNORECASE,
)
_PATH_SEGMENT_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_POSTED_DAYS_AGO_RE = re.compile(r"^posted\s+(\d+)\+?\s+days?\s+ago$", re.IGNORECASE)

_INDIA_DETAIL_HINT_RE = re.compile(
    r"\b(?:india|bengaluru|bangalore|hyderabad|pune|mumbai|delhi|ncr|gurgaon|gurugram"
    r"|noida|chennai|kolkata|ahmedabad|kochi|thiruvananthapuram)\b",
    re.IGNORECASE,
)
_GLOBAL_REMOTE_DETAIL_HINT_RE = re.compile(
    r"\b(?:remote|global|worldwide|anywhere|apac|asia\s*pacific)\b",
    re.IGNORECASE,
)
_MULTI_LOCATION_HINT_RE = re.compile(r"\b\d+\s+locations?\b", re.IGNORECASE)
_NON_INDIA_DETAIL_LOCK_RE = re.compile(
    r"\b(?:united\s+states|u\.s\.a?\.|usa|united\s+kingdom|canada|europe|emea|latam"
    r"|americas|us\s+only|uk\s+only)\b"
    r"|(?:^|[\s,(/\-–])(?:us|uk|eu)(?:$|[\s,)/\-–])"
    r"|,\s*(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IA|KS|KY|LA|ME|MD|MA|MI|MN|"
    r"MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|"
    r"WA|WV|WI|WY|DC)(?:$|[\s,)/\-–])",
    re.IGNORECASE,
)


def _should_fetch_workday_detail(locations_text: str | None) -> bool:
    """Return True only when summary location is empty, multi-location, India, or open remote."""
    cleaned = (locations_text or "").strip()
    if not cleaned:
        return True
    if _INDIA_DETAIL_HINT_RE.search(cleaned):
        return True
    if _MULTI_LOCATION_HINT_RE.search(cleaned):
        return True
    if _GLOBAL_REMOTE_DETAIL_HINT_RE.search(cleaned) and not _NON_INDIA_DETAIL_LOCK_RE.search(
        cleaned
    ):
        return True
    return False


def _sanitize_external_path(raw_path: str) -> str | None:
    """Validate and normalize a Workday externalPath, rejecting traversal/injection vectors."""
    cleaned = raw_path.strip()
    if not cleaned:
        return None
    decoded = unquote(cleaned)
    for candidate in (cleaned, decoded):
        if "\\" in candidate or "//" in candidate:
            return None
        if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in candidate):
            return None
        parsed = urlsplit(candidate)
        if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
            return None

    ext_path = cleaned if cleaned.startswith("/") else f"/{cleaned}"
    decoded_path = decoded if decoded.startswith("/") else f"/{decoded}"
    for candidate in (ext_path, decoded_path):
        if "//" in candidate:
            return None
        if any(seg in {".", ".."} for seg in candidate.split("/")):
            return None
    return ext_path


def _parse_workday_posted_on(
    raw_posted: Any,
    *,
    now_utc: datetime | None = None,
) -> str | None:
    """Convert Workday relative postedOn strings or ISO dates to ISO-8601 UTC strings."""
    if raw_posted is None:
        return None
    text = str(raw_posted).strip()
    if not text:
        return None

    ref = now_utc.astimezone(UTC) if now_utc is not None else datetime.now(UTC)
    lowered = text.lower()
    if lowered == "posted today":
        return ref.isoformat().replace("+00:00", "Z")
    if lowered == "posted yesterday":
        return (ref - timedelta(days=1)).isoformat().replace("+00:00", "Z")

    match = _POSTED_DAYS_AGO_RE.match(text)
    if match:
        days = int(match.group(1))
        if "+" in text:
            days += 1
        return (ref - timedelta(days=days)).isoformat().replace("+00:00", "Z")

    return parse_utc_timestamp(text)


class WorkdayAdapter(JobSourceAdapter):
    """Fetches open public roles from a Workday CXS career portal."""

    ats_platform = "workday"

    def __init__(
        self,
        host: str,
        tenant: str,
        site: str,
        *,
        search_text: str = "",
        applied_facets: dict[str, list[str]] | None = None,
        fetch_details: bool = True,
        max_detail_fetches: int = 25,
        page_size: int = 20,
        max_pages: int = 3,
        company_name: str | None = None,
        source_name: str | None = None,
        client: httpx.Client | None = None,
        timeout_seconds: float = 15.0,
        user_agent: str = "job-hunt-automated/0.1 (permitted-public-ats-discovery)",
        max_age_hours: float | None = None,
        now_utc: datetime | None = None,
    ) -> None:
        cleaned_host = host.strip().lower()
        if not _WORKDAY_HOST_RE.fullmatch(cleaned_host):
            raise ValueError(
                f"Invalid Workday host {host!r}: must match '*.myworkdayjobs.com'"
            )
        cleaned_tenant = tenant.strip()
        if not _PATH_SEGMENT_RE.fullmatch(cleaned_tenant):
            raise ValueError(
                f"Invalid Workday tenant {tenant!r}: must be a single alphanumeric/_/- segment"
            )
        cleaned_site = site.strip()
        if not _PATH_SEGMENT_RE.fullmatch(cleaned_site):
            raise ValueError(
                f"Invalid Workday site {site!r}: must be a single alphanumeric/_/- segment"
            )

        self.host = cleaned_host
        self.tenant = cleaned_tenant
        self.site = cleaned_site
        self.search_text = search_text.strip()
        self.applied_facets = dict(applied_facets) if applied_facets else {}
        self.fetch_details = fetch_details
        self.max_detail_fetches = max(0, max_detail_fetches)
        self.page_size = max(1, min(page_size, 20))
        self.max_pages = max(1, max_pages)
        self.company_name = company_name or self.tenant
        self._now_utc = now_utc
        super().__init__(
            source_name=source_name or f"workday:{self.tenant}:{self.site}",
            client=client,
            timeout_seconds=timeout_seconds,
            user_agent=user_agent,
            max_age_hours=max_age_hours,
        )

    def fetch_jobs(self, limit: int | None = None) -> list[RawJobListing]:
        if limit is not None and limit <= 0:
            return []

        if self._client is not None:
            return self._fetch_jobs_with_client(limit=limit)

        # Reuse one pooled HTTP client across pagination POSTs and detail GETs.
        with httpx.Client(timeout=self.timeout_seconds, follow_redirects=True) as pooled:
            self._client = pooled
            try:
                return self._fetch_jobs_with_client(limit=limit)
            finally:
                self._client = None

    def _fetch_jobs_with_client(self, limit: int | None = None) -> list[RawJobListing]:
        ref_now = self._now_utc if self._now_utc is not None else datetime.now(UTC)
        search_url = f"https://{self.host}/wday/cxs/{self.tenant}/{self.site}/jobs"

        listings: list[RawJobListing] = []
        detail_fetches = 0

        for page in range(self.max_pages):
            remaining = limit - len(listings) if limit is not None else self.page_size
            if remaining <= 0:
                break
            req_limit = min(self.page_size, remaining)
            offset = page * self.page_size
            body = {
                "appliedFacets": self.applied_facets,
                "limit": req_limit,
                "offset": offset,
                "searchText": self.search_text,
            }
            payload = self._post_json(search_url, json_body=body)
            if not isinstance(payload, dict) or not isinstance(payload.get("jobPostings"), list):
                raise DiscoverySourceError(
                    self.source_name,
                    "Unexpected Workday payload shape: expected object with 'jobPostings' list",
                    category="invalid_payload",
                )

            postings = payload["jobPostings"]
            if not postings:
                break

            for item in postings:
                if not isinstance(item, dict):
                    continue
                title = str(item.get("title") or "").strip()
                raw_ext_path = str(item.get("externalPath") or "").strip()
                if not title or not raw_ext_path:
                    continue

                ext_path = _sanitize_external_path(raw_ext_path)
                if ext_path is None:
                    continue

                source_url = f"https://{self.host}/{self.site}{ext_path}"
                locations_text = str(item.get("locationsText") or "").strip() or None
                published_at_raw = _parse_workday_posted_on(
                    item.get("postedOn"),
                    now_utc=ref_now,
                )
                description_raw = title
                employment_type: str | None = None
                work_mode_hint: str | None = None
                raw_payload = dict(item)

                bullet_fields = item.get("bulletFields")
                external_job_id = (
                    str(bullet_fields[0]).strip()
                    if isinstance(bullet_fields, list)
                    and bullet_fields
                    and str(bullet_fields[0]).strip()
                    else ext_path
                )

                if (
                    self.fetch_details
                    and detail_fetches < self.max_detail_fetches
                    and _should_fetch_workday_detail(locations_text)
                ):
                    detail_fetches += 1
                    detail_url = f"https://{self.host}/wday/cxs/{self.tenant}/{self.site}{ext_path}"
                    try:
                        detail_payload = self._get_json(detail_url)
                        if isinstance(detail_payload, dict):
                            info = detail_payload.get("jobPostingInfo")
                            if isinstance(info, dict):
                                raw_payload["jobPostingInfo"] = info
                                detail_desc = str(info.get("jobDescription") or "").strip()
                                if detail_desc:
                                    description_raw = detail_desc

                                detail_loc = _combine_workday_locations(info)
                                if detail_loc:
                                    locations_text = detail_loc

                                detail_pub = _parse_workday_detail_date(
                                    info,
                                    now_utc=ref_now,
                                )
                                if detail_pub:
                                    published_at_raw = detail_pub

                                time_type = str(info.get("timeType") or "").strip()
                                if time_type:
                                    employment_type = time_type

                                remote_type = str(info.get("remoteType") or "").strip()
                                if remote_type:
                                    work_mode_hint = remote_type

                                req_id = str(info.get("jobReqId") or "").strip()
                                if req_id:
                                    external_job_id = req_id
                    except DiscoverySourceError as exc:
                        if exc.category in {"rate_limit", "access_denied"}:
                            raise
                        logger.warning(
                            "Workday detail fetch failed for %s (%s): %s",
                            self.source_name,
                            ext_path,
                            exc.message,
                        )

                listings.append(
                    RawJobListing(
                        source_name=self.source_name,
                        external_job_id=external_job_id,
                        company_name=self.company_name,
                        title=title,
                        location=locations_text,
                        description_raw=description_raw,
                        source_url=source_url,
                        published_at_raw=published_at_raw,
                        employment_type=employment_type,
                        work_mode_hint=work_mode_hint,
                        raw_payload=raw_payload,
                    )
                )
                if limit is not None and len(listings) >= limit:
                    return listings

            if len(postings) < req_limit:
                break

        return listings


def _combine_workday_locations(info: dict[str, Any]) -> str | None:
    parts: list[str] = []
    seen: set[str] = set()
    primary = str(info.get("location") or "").strip()
    if primary:
        parts.append(primary)
        seen.add(primary.lower())

    additional = info.get("additionalLocations")
    if isinstance(additional, list):
        for loc in additional:
            cleaned = str(loc or "").strip()
            if cleaned and cleaned.lower() not in seen:
                seen.add(cleaned.lower())
                parts.append(cleaned)
    return " / ".join(parts) if parts else None


def _parse_workday_detail_date(
    info: dict[str, Any],
    *,
    now_utc: datetime,
) -> str | None:
    start_date = info.get("startDate")
    if start_date is not None:
        parsed = parse_utc_timestamp(str(start_date).strip())
        if parsed is not None:
            return parsed
    return _parse_workday_posted_on(info.get("postedOn"), now_utc=now_utc)
