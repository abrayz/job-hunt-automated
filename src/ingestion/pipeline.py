"""Deterministic discovery, normalisation, filtering, deduplication, and persistence pipeline."""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from core.config import load_yaml_config
from core.contracts import NormalizedJob, utc_now_iso
from database.repositories.jobs import JobRepository
from discovery import (
    AdzunaIndiaAdapter,
    AshbyAdapter,
    DiscoverySourceError,
    GreenhouseAdapter,
    HimalayasAdapter,
    JobSourceAdapter,
    LeverAdapter,
    RemotiveAdapter,
    SmartRecruitersAdapter,
    WorkableAdapter,
    WorkdayAdapter,
)
from normalisation import (
    is_excluded_company,
    is_india_or_remote_eligible,
    is_relevant_role,
    is_within_freshness,
    normalize_job,
)

logger = logging.getLogger("job_hunt.ingestion")

_ATS_PLATFORMS = frozenset(
    {"greenhouse", "lever", "ashby", "smartrecruiters", "workable", "workday"}
)


class FreshnessConfig(BaseModel):
    default_recent_hours: float = 24.0
    max_age_hours: float = 168.0
    ats_max_age_hours: float = 336.0


class HttpClientDefaults(BaseModel):
    timeout_seconds: float = 15.0
    user_agent: str = "job-hunt-automated/0.1 (permitted-public-ats-discovery)"


class SourceConfig(BaseModel):
    name: str
    adapter: str
    enabled: bool = True
    board_token: str | None = None
    company_slug: str | None = None
    board_name: str | None = None
    company_id: str | None = None
    subdomain: str | None = None
    host: str | None = None
    tenant: str | None = None
    site: str | None = None
    search_text: str = ""
    applied_facets: dict[str, list[str]] | None = None
    fetch_details: bool = True
    query: str | None = None
    where: str | None = None
    max_days_old: int = 7
    country: str | None = None
    category: str = "devops-sysadmin"
    company_name: str | None = None
    ats_platform: str | None = None
    max_age_hours: float | None = None
    timeout_seconds: float | None = None
    user_agent: str | None = None


class DiscoveryConfig(BaseModel):
    target_role_keywords: list[str] = Field(default_factory=list)
    exclude_title_keywords: list[str] = Field(default_factory=list)
    exclude_company_keywords: list[str] = Field(default_factory=list)
    india_location_keywords: list[str] = Field(default_factory=list)
    freshness: FreshnessConfig = Field(default_factory=FreshnessConfig)
    http: HttpClientDefaults = Field(default_factory=HttpClientDefaults)
    sources: list[SourceConfig] = Field(default_factory=list)


class SourceRunError(BaseModel):
    source_name: str
    category: str
    message: str
    status_code: int | None = None


class DiscoveryRunSummary(BaseModel):
    fetched: int = 0
    filtered_out: int = 0
    new_jobs: int = 0
    duplicate_sources: int = 0
    refreshed_jobs: int = 0
    source_errors: list[SourceRunError] = Field(default_factory=list)
    dry_run: bool = False
    persisted_job_ids: list[str] = Field(default_factory=list)


def load_discovery_config(path: str | Path = "config/discovery.yaml") -> DiscoveryConfig:
    """Load and validate discovery configuration YAML."""
    data = load_yaml_config(path)
    return DiscoveryConfig.model_validate(data)


def build_adapters_from_config(
    config: DiscoveryConfig,
    *,
    client: httpx.Client | None = None,
) -> list[JobSourceAdapter]:
    """Instantiate enabled JobSourceAdapter objects from DiscoveryConfig."""
    adapters: list[JobSourceAdapter] = []
    for src in config.sources:
        if not src.enabled:
            continue
        timeout = src.timeout_seconds or config.http.timeout_seconds
        ua = src.user_agent or config.http.user_agent
        kind = src.adapter.strip().lower()

        adapter: JobSourceAdapter
        if kind == "greenhouse":
            if not src.board_token:
                raise ValueError(f"Source '{src.name}' missing required 'board_token'")
            adapter = GreenhouseAdapter(
                src.board_token,
                company_name=src.company_name,
                source_name=src.name,
                client=client,
                timeout_seconds=timeout,
                user_agent=ua,
            )
        elif kind == "lever":
            if not src.company_slug:
                raise ValueError(f"Source '{src.name}' missing required 'company_slug'")
            adapter = LeverAdapter(
                src.company_slug,
                company_name=src.company_name,
                source_name=src.name,
                client=client,
                timeout_seconds=timeout,
                user_agent=ua,
            )
        elif kind == "ashby":
            if not src.board_name:
                raise ValueError(f"Source '{src.name}' missing required 'board_name'")
            adapter = AshbyAdapter(
                src.board_name,
                company_name=src.company_name,
                source_name=src.name,
                client=client,
                timeout_seconds=timeout,
                user_agent=ua,
            )
        elif kind == "remotive":
            adapter = RemotiveAdapter(
                category=src.category,
                source_name=src.name,
                client=client,
                timeout_seconds=timeout,
                user_agent=ua,
            )
        elif kind == "himalayas":
            adapter = HimalayasAdapter(
                query=src.query or "devops",
                country=src.country or "India",
                source_name=src.name,
                client=client,
                timeout_seconds=timeout,
                user_agent=ua,
            )
        elif kind == "smartrecruiters":
            if not src.company_id:
                raise ValueError(f"Source '{src.name}' missing required 'company_id'")
            adapter = SmartRecruitersAdapter(
                src.company_id,
                query=src.query,
                country=src.country if src.country is not None else "in",
                company_name=src.company_name,
                source_name=src.name,
                client=client,
                timeout_seconds=timeout,
                user_agent=ua,
            )
        elif kind == "workable":
            if not src.subdomain:
                raise ValueError(f"Source '{src.name}' missing required 'subdomain'")
            adapter = WorkableAdapter(
                src.subdomain,
                company_name=src.company_name,
                source_name=src.name,
                client=client,
                timeout_seconds=timeout,
                user_agent=ua,
            )
        elif kind == "workday":
            if not src.host or not src.tenant or not src.site:
                raise ValueError(
                    f"Source '{src.name}' missing required 'host', 'tenant', or 'site'"
                )
            adapter = WorkdayAdapter(
                src.host,
                src.tenant,
                src.site,
                search_text=src.search_text,
                applied_facets=src.applied_facets,
                fetch_details=src.fetch_details,
                company_name=src.company_name,
                source_name=src.name,
                client=client,
                timeout_seconds=timeout,
                user_agent=ua,
            )
        elif kind == "adzuna":
            app_id = (os.getenv("ADZUNA_APP_ID") or "").strip()
            app_key = (os.getenv("ADZUNA_APP_KEY") or "").strip()
            if not app_id or not app_key:
                logger.info(
                    "Skipping Adzuna source '%s': ADZUNA_APP_ID/ADZUNA_APP_KEY not configured",
                    src.name,
                )
                continue
            adapter = AdzunaIndiaAdapter(
                app_id=app_id,
                app_key=app_key,
                query=src.query or "devops",
                where=src.where,
                max_days_old=src.max_days_old,
                source_name=src.name,
                client=client,
                timeout_seconds=timeout,
                user_agent=ua,
            )
        else:
            raise ValueError(f"Unsupported discovery adapter '{src.adapter}' for '{src.name}'")

        if src.max_age_hours is not None:
            adapter.max_age_hours = src.max_age_hours
        elif adapter.ats_platform in _ATS_PLATFORMS:
            adapter.max_age_hours = config.freshness.ats_max_age_hours
        else:
            adapter.max_age_hours = None

        adapters.append(adapter)
    return adapters


class DiscoveryPipeline:
    """Runs source adapters, deterministic normalisation/filtering, deduplication, and storage."""

    def __init__(
        self,
        adapters: Sequence[JobSourceAdapter],
        config: DiscoveryConfig,
        job_repository: JobRepository | None = None,
    ) -> None:
        self.adapters = list(adapters)
        self.config = config
        self.job_repository = job_repository

    def run(
        self,
        *,
        dry_run: bool = False,
        max_per_source: int | None = None,
        recent_hours: float | None = None,
        now_utc: datetime | None = None,
    ) -> DiscoveryRunSummary:
        if not dry_run and self.job_repository is None:
            raise ValueError("job_repository is required when dry_run=False")

        summary = DiscoveryRunSummary(dry_run=dry_run)
        run_ts = (
            now_utc.isoformat().replace("+00:00", "Z") if now_utc is not None else utc_now_iso()
        )
        dry_seen_sources: dict[str, set[tuple[str, str]]] = {}

        for adapter in self.adapters:
            age_limit = (
                recent_hours
                if recent_hours is not None
                else (
                    adapter.max_age_hours
                    if adapter.max_age_hours is not None
                    else self.config.freshness.max_age_hours
                )
            )
            try:
                raw_listings = adapter.fetch_jobs(limit=max_per_source)
            except DiscoverySourceError as exc:
                logger.warning("Discovery source error on %s: %s", exc.source_name, exc.message)
                summary.source_errors.append(
                    SourceRunError(
                        source_name=exc.source_name,
                        category=exc.category,
                        message=exc.message,
                        status_code=exc.status_code,
                    )
                )
                continue
            except Exception as exc:
                logger.warning("Unexpected error on %s: %s", adapter.source_name, exc)
                summary.source_errors.append(
                    SourceRunError(
                        source_name=adapter.source_name,
                        category="unexpected_error",
                        message=str(exc),
                    )
                )
                continue

            for raw in raw_listings:
                summary.fetched += 1
                try:
                    job = normalize_job(raw, now_utc=run_ts)
                    if not self._passes_filters(job, age_limit=age_limit, now_utc=now_utc):
                        summary.filtered_out += 1
                        continue

                    if dry_run:
                        self._record_dry_run_outcome(job, dry_seen_sources, summary)
                    else:
                        assert self.job_repository is not None
                        job_id, outcome = self.job_repository.upsert_job_with_source(
                            job,
                            external_job_id=raw.external_job_id,
                            raw_payload=raw.raw_payload,
                            ats_platform=adapter.ats_platform,
                        )
                        self._tally_outcome(job_id, outcome, summary)
                except Exception as exc:
                    logger.warning(
                        "Skipping invalid listing from %s (%s): %s",
                        adapter.source_name,
                        raw.external_job_id or raw.title,
                        exc,
                    )
                    summary.source_errors.append(
                        SourceRunError(
                            source_name=adapter.source_name,
                            category="invalid_listing",
                            message=str(exc),
                        )
                    )

        return summary

    def _passes_filters(
        self,
        job: NormalizedJob,
        *,
        age_limit: float | None,
        now_utc: datetime | None,
    ) -> bool:
        if is_excluded_company(job.company_name, self.config.exclude_company_keywords):
            return False
        if not is_relevant_role(
            job.title,
            self.config.target_role_keywords,
            self.config.exclude_title_keywords,
        ):
            return False
        if not is_india_or_remote_eligible(
            job.location,
            job.work_mode,
            job.description,
            self.config.india_location_keywords,
        ):
            return False
        return is_within_freshness(
            job.published_at_utc,
            age_limit,
            now_utc=now_utc,
        )

    def _record_dry_run_outcome(
        self,
        job: NormalizedJob,
        seen: dict[str, set[tuple[str, str]]],
        summary: DiscoveryRunSummary,
    ) -> None:
        pair = (job.source_name, job.source_url)
        if job.dedup_key not in seen:
            seen[job.dedup_key] = {pair}
            summary.new_jobs += 1
        elif pair in seen[job.dedup_key]:
            summary.refreshed_jobs += 1
        else:
            seen[job.dedup_key].add(pair)
            summary.duplicate_sources += 1

    def _tally_outcome(
        self,
        job_id: str,
        outcome: str,
        summary: DiscoveryRunSummary,
    ) -> None:
        if outcome == "new":
            summary.new_jobs += 1
            summary.persisted_job_ids.append(job_id)
        elif outcome == "duplicate_source_added":
            summary.duplicate_sources += 1
        elif outcome == "refreshed":
            summary.refreshed_jobs += 1


def summary_as_dict(summary: DiscoveryRunSummary) -> dict[str, Any]:
    """Serialize summary counts concisely for CLI/logging."""
    return {
        "fetched": summary.fetched,
        "filtered_out": summary.filtered_out,
        "new_jobs": summary.new_jobs,
        "duplicate_sources": summary.duplicate_sources,
        "refreshed_jobs": summary.refreshed_jobs,
        "source_errors": len(summary.source_errors),
        "dry_run": summary.dry_run,
    }
