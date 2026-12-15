"""CLI entrypoint for deterministic job discovery, normalisation, and storage."""

from __future__ import annotations

import argparse
import os
from urllib.parse import quote, quote_plus

from dotenv import load_dotenv

from core.logging import configure_logging
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.jobs import JobRepository
from ingestion.pipeline import (
    DiscoveryPipeline,
    build_adapters_from_config,
    load_discovery_config,
    summary_as_dict,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run deterministic job discovery for India DevOps/Cloud/Platform/SRE roles."
    )
    parser.add_argument(
        "--config",
        default="config/discovery.yaml",
        help="Path to discovery YAML config (default: config/discovery.yaml)",
    )
    parser.add_argument(
        "--db",
        default="data/job_hunt.db",
        help="Path to SQLite database (default: data/job_hunt.db)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch, normalise, and filter without writing to SQLite.",
    )
    parser.add_argument(
        "--max-per-source",
        type=int,
        default=None,
        help="Maximum raw listings to fetch per enabled source.",
    )
    parser.add_argument(
        "--recent-hours",
        type=float,
        default=None,
        help=(
            "Override freshness max age in hours "
            "(defaults to per-source ATS/aggregator limits: 336h/168h)."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    load_dotenv(override=False)
    extra_secrets: list[str] = []
    for var in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY"):
        val = os.environ.get(var, "").strip()
        if val:
            extra_secrets.extend((quote(val, safe=""), quote_plus(val)))
    configure_logging("INFO", extra_secrets=extra_secrets)
    config = load_discovery_config(args.config)
    adapters = build_adapters_from_config(config)

    db_manager: DatabaseManager | None = None
    job_repo: JobRepository | None = None
    try:
        if not args.dry_run:
            db_manager = DatabaseManager(args.db)
            MigrationRunner(db_manager).apply_pending()
            job_repo = JobRepository(db_manager)

        pipeline = DiscoveryPipeline(adapters, config, job_repository=job_repo)
        summary = pipeline.run(
            dry_run=args.dry_run,
            max_per_source=args.max_per_source,
            recent_hours=args.recent_hours,
        )
    finally:
        if db_manager is not None:
            db_manager.close()

    stats = summary_as_dict(summary)
    print(
        "Discovery summary | "
        f"dry_run={stats['dry_run']} "
        f"fetched={stats['fetched']} "
        f"filtered_out={stats['filtered_out']} "
        f"new_jobs={stats['new_jobs']} "
        f"duplicate_sources={stats['duplicate_sources']} "
        f"refreshed_jobs={stats['refreshed_jobs']} "
        f"source_errors={stats['source_errors']}"
    )
    for err in summary.source_errors:
        print(f"  Source error [{err.source_name}] ({err.category}): {err.message}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
