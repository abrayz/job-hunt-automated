"""CLI entrypoint to prepare pending-approval tailored application packages."""

from __future__ import annotations

import argparse
from pathlib import Path

from dotenv import load_dotenv

from ai import (
    BudgetGuard,
    GeminiProvider,
    ModelRegistry,
    OpenRouterProvider,
    PerformanceTracker,
    PricingCatalog,
    ProviderRegistry,
    RoutingConfig,
    TaskRouter,
)
from applications import ApplicationPackageBuilder, PreparedPackageResult
from core.config import load_app_settings
from core.contracts import NormalizedJob
from core.logging import configure_logging
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.ai_runs import AIRunRepository
from database.repositories.candidates import CandidateRepository
from database.repositories.evaluations import EvaluationRepository
from database.repositories.jobs import JobRepository
from database.repositories.packages import ResumePackageRepository
from matching.config import load_scoring_config
from matching.pipeline import row_to_normalized_job
from matching.taxonomy import SkillTaxonomy
from resumes.tailor import ResumeTailor


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Prepare dual-resume pending_approval application packages "
            "grounded in verified candidate facts."
        )
    )
    parser.add_argument(
        "--db",
        default="data/job_hunt.db",
        help="Path to SQLite database (default: data/job_hunt.db)",
    )
    parser.add_argument(
        "--scoring-config",
        default="config/scoring.yaml",
        help="Path to scoring YAML config (default: config/scoring.yaml)",
    )
    parser.add_argument(
        "--candidate-id",
        default="default_candidate",
        help="Candidate ID in SQLite (default: default_candidate)",
    )
    parser.add_argument(
        "--job-id",
        default=None,
        help="Specific job ID to prepare a package for (default: top ranked should_apply jobs).",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=1,
        help="Top ranked should_apply jobs to prepare when --job-id is omitted (default: 1)",
    )
    cover_group = parser.add_mutually_exclusive_group()
    cover_group.add_argument(
        "--with-cover-letter",
        dest="with_cover_letter",
        action="store_true",
        default=True,
        help="Generate supporting cover letter (default: enabled).",
    )
    cover_group.add_argument(
        "--no-cover-letter",
        dest="with_cover_letter",
        action="store_false",
        help="Skip cover letter generation.",
    )
    parser.add_argument(
        "--use-ai",
        action="store_true",
        help="Enable TaskRouter AI tailoring and AI factual audit with PII redaction.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate and validate packages without writing to SQLite or exporting files.",
    )
    parser.add_argument(
        "--output-dir",
        default="data/packages",
        help="Local directory for exported Markdown artifacts (default: data/packages).",
    )
    return parser


def _build_task_router(
    db_manager: DatabaseManager,
    *,
    dry_run: bool,
) -> tuple[TaskRouter, AIRunRepository | None]:
    settings = load_app_settings()
    configure_logging(settings.logging.level)
    routing = RoutingConfig.from_yaml(settings.paths.model_routing)
    registry = ProviderRegistry()
    registry.register(GeminiProvider())
    registry.register(OpenRouterProvider())

    model_reg = (
        ModelRegistry.from_yaml(settings.paths.model_registry)
        if Path(settings.paths.model_registry).exists()
        else None
    )
    pricing = (
        PricingCatalog.from_yaml(settings.paths.pricing)
        if Path(settings.paths.pricing).exists()
        else PricingCatalog()
    )

    ai_run_repo = AIRunRepository(db_manager) if not dry_run else None
    tracker = PerformanceTracker(ai_run_repo) if ai_run_repo is not None else None
    budget_guard = BudgetGuard(ai_run_repo=ai_run_repo)
    router = TaskRouter(
        routing_config=routing,
        provider_registry=registry,
        pricing_catalog=pricing,
        performance_tracker=tracker,
        model_registry=model_reg,
        budget_guard=budget_guard,
    )
    return router, ai_run_repo


def _fetch_job_by_id(
    db_manager: DatabaseManager,
    job_repo: JobRepository,
    job_id: str,
) -> NormalizedJob | None:
    conn = db_manager.connect()
    row = conn.execute("SELECT * FROM jobs WHERE id = ?;", (job_id,)).fetchone()
    if row is None:
        return None
    sources = job_repo.get_job_sources(job_id)
    return row_to_normalized_job(dict(row), sources)


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if Path(".env").exists():
        load_dotenv(dotenv_path=".env", override=False)
    configure_logging("INFO")

    scoring_config = load_scoring_config(args.scoring_config)
    taxonomy = SkillTaxonomy.from_scoring_config(scoring_config)

    db_manager = DatabaseManager(args.db)
    results: list[tuple[NormalizedJob, PreparedPackageResult]] = []
    try:
        if not args.dry_run:
            MigrationRunner(db_manager).apply_pending()

        candidate_repo = CandidateRepository(db_manager)
        job_repo = JobRepository(db_manager)
        eval_repo = EvaluationRepository(db_manager)
        package_repo = ResumePackageRepository(db_manager)

        candidate = candidate_repo.get_profile(args.candidate_id)
        if candidate is None:
            raise ValueError(
                f"Candidate profile '{args.candidate_id}' not found in SQLite."
            )

        target_jobs: list[NormalizedJob] = []
        if args.job_id:
            job = _fetch_job_by_id(db_manager, job_repo, args.job_id)
            if job is None:
                raise ValueError(f"Job '{args.job_id}' not found in SQLite.")
            target_jobs.append(job)
        else:
            ranked = eval_repo.list_ranked_evaluations(
                args.candidate_id,
                only_should_apply=True,
                limit=max(1, args.top),
            )
            for item in ranked:
                job = _fetch_job_by_id(db_manager, job_repo, str(item["job_id"]))
                if job is not None:
                    target_jobs.append(job)

        if not target_jobs:
            print(
                "Application preparation summary | "
                f"dry_run={args.dry_run} candidate_id={args.candidate_id} prepared=0 "
                "(no matching target jobs found)"
            )
            return 0

        router: TaskRouter | None = None
        ai_run_repo: AIRunRepository | None = None
        if args.use_ai:
            router, ai_run_repo = _build_task_router(db_manager, dry_run=args.dry_run)

        tailor = ResumeTailor(
            scoring_config,
            taxonomy,
            task_router=router,
            ai_run_repo=ai_run_repo,
        )
        builder = ApplicationPackageBuilder(
            candidate_repo,
            job_repo,
            package_repo,
            tailor,
            evaluation_repo=eval_repo,
        )

        export_dir = None if args.dry_run or not args.output_dir else args.output_dir
        for job in target_jobs:
            res = builder.prepare_package(
                job,
                candidate,
                with_cover_letter=args.with_cover_letter,
                use_ai=args.use_ai,
                dry_run=args.dry_run,
                output_dir=export_dir,
            )
            results.append((job, res))
    finally:
        db_manager.close()

    passed_count = sum(1 for _job, r in results if r.package.factual_validation_passed)
    print(
        "Application preparation summary | "
        f"dry_run={args.dry_run} "
        f"candidate_id={args.candidate_id} "
        f"prepared={len(results)} "
        f"validation_passed={passed_count} "
        f"approval_status=pending_approval"
    )
    for job, res in results:
        pkg_ref = res.package_id or "dry_run"
        print(
            f"  [{job.id}] company={job.company_name} title={job.title} "
            f"package_id={pkg_ref} "
            f"approval_status={res.package.approval_status.value} "
            f"validation_passed={res.package.factual_validation_passed} "
            f"primary={res.primary_draft.positioning_focus!r} "
            f"alternative={res.alternative_draft.positioning_focus!r} "
            f"exported={len(res.exported_files)}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
