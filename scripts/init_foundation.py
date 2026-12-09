"""Initialize the local SQLite database, run migrations, and verify foundation config."""

from __future__ import annotations

import argparse
from pathlib import Path

from core.config import load_app_settings
from core.logging import configure_logging
from database.connection import DatabaseManager, resolve_sqlite_path
from database.migrations.runner import MigrationRunner
from database.repositories.candidates import CandidateRepository
from resumes.ingest import ingest_resume_file


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize Job Search Automation foundation.")
    parser.add_argument(
        "--config",
        default="config/app.yaml",
        help="Path to app YAML configuration (default: config/app.yaml)",
    )
    parser.add_argument(
        "--ingest-resume",
        default=None,
        help="Optional path to a local PDF resume to ingest into SQLite.",
    )
    parser.add_argument(
        "--candidate-id",
        default="default_candidate",
        help="Candidate profile ID for optional resume ingestion.",
    )
    args = parser.parse_args()

    settings = load_app_settings(config_path=args.config)
    logger = configure_logging(settings.logging.level)

    db_path = resolve_sqlite_path(settings.database.url)
    db_manager = DatabaseManager(db_path)
    try:
        runner = MigrationRunner(db_manager)
        applied_now = runner.apply_pending()
        all_applied = runner.applied_versions()

        print(f"Database path: {db_path}")
        print(f"Newly applied migrations: {applied_now or 'none'}")
        print(f"Total applied migrations: {all_applied}")
        print(
            "Gemini API key: "
            + ("configured" if settings.gemini_api_key_configured else "missing_api_key")
        )
        print(
            "OpenRouter API key: "
            + ("configured" if settings.openrouter_api_key_configured else "missing_api_key")
        )

        if args.ingest_resume:
            repo = CandidateRepository(db_manager)
            summary = ingest_resume_file(
                repo,
                candidate_id=args.candidate_id,
                file_path=Path(args.ingest_resume),
            )
            logger.info(
                "Ingested resume %s (%s pages, %s chars)",
                summary["resume_id"],
                summary["page_count"],
                summary["char_count"],
            )
            print(f"Resume ingested: {summary}")
    finally:
        db_manager.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
