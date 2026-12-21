"""CLI entrypoint for deterministic and optional AI-assisted job matching."""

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
from core.config import load_app_settings
from core.contracts import CandidateProfile
from core.logging import configure_logging
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.ai_runs import AIRunRepository
from database.repositories.candidates import CandidateRepository
from database.repositories.evaluations import EvaluationRepository
from database.repositories.jobs import JobRepository
from matching import (
    AIJobAnalyzer,
    MatchingPipeline,
    SkillTaxonomy,
    load_candidate_profile_yaml,
    load_scoring_config,
    summary_as_dict,
    sync_candidate_profile_to_db,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run deterministic filtering, scoring, and ranking for discovered jobs."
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
        help=(
            "Candidate ID in SQLite (default: default_candidate; "
            "ignored if --profile-yaml sets id)"
        ),
    )
    parser.add_argument(
        "--profile-yaml",
        default=None,
        help="Optional path to candidate profile YAML to load/sync before matching.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Maximum active jobs to evaluate (default: 100)",
    )
    parser.add_argument(
        "--recent-hours",
        type=float,
        default=None,
        help="Only evaluate active jobs seen/published within recent hours.",
    )
    parser.add_argument(
        "--use-ai",
        action="store_true",
        help="Enable optional TaskRouter AI qualitative analysis on non-blocked jobs.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Evaluate and rank without writing evaluations or profile updates to SQLite.",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=10,
        help="Number of top ranked evaluations to print (default: 10)",
    )
    return parser


def _build_ai_analyzer(
    db_manager: DatabaseManager,
    scoring_config,
    taxonomy: SkillTaxonomy,
    *,
    dry_run: bool,
) -> AIJobAnalyzer:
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
    return AIJobAnalyzer(
        router,
        taxonomy,
        scoring_config=scoring_config,
        ai_run_repo=ai_run_repo,
    )


def _load_candidate(
    *,
    profile_yaml: str | None,
    candidate_id: str,
    candidate_repo: CandidateRepository,
    dry_run: bool,
) -> CandidateProfile:
    if profile_yaml:
        profile = load_candidate_profile_yaml(profile_yaml)
        if not dry_run:
            return sync_candidate_profile_to_db(profile, candidate_repo)
        return profile

    loaded = candidate_repo.get_profile(candidate_id)
    if loaded is None:
        raise ValueError(
            f"Candidate profile '{candidate_id}' not found in SQLite. "
            "Pass --profile-yaml or create the profile in SQLite first."
        )
    return loaded


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if Path(".env").exists():
        load_dotenv(dotenv_path=".env", override=False)
    configure_logging("INFO")
    config = load_scoring_config(args.scoring_config)
    taxonomy = SkillTaxonomy.from_scoring_config(config)

    db_manager = DatabaseManager(args.db)
    try:
        if not args.dry_run:
            MigrationRunner(db_manager).apply_pending()

        candidate_repo = CandidateRepository(db_manager)
        job_repo = JobRepository(db_manager)
        eval_repo = None if args.dry_run else EvaluationRepository(db_manager)

        candidate = _load_candidate(
            profile_yaml=args.profile_yaml,
            candidate_id=args.candidate_id,
            candidate_repo=candidate_repo,
            dry_run=args.dry_run,
        )

        ai_analyzer = (
            _build_ai_analyzer(db_manager, config, taxonomy, dry_run=args.dry_run)
            if args.use_ai
            else None
        )
        pipeline = MatchingPipeline(
            config,
            job_repository=job_repo,
            evaluation_repository=eval_repo,
            ai_analyzer=ai_analyzer,
            taxonomy=taxonomy,
        )
        summary = pipeline.run(
            candidate,
            limit=args.limit,
            recent_hours=args.recent_hours,
            use_ai=args.use_ai,
            dry_run=args.dry_run,
        )
    finally:
        db_manager.close()

    stats = summary_as_dict(summary)
    print(
        "Matching summary | "
        f"dry_run={stats['dry_run']} "
        f"candidate_id={candidate.id} "
        f"evaluated={stats['evaluated']} "
        f"recommended_apply={stats['recommended_apply']} "
        f"hard_blocked={stats['hard_blocked']} "
        f"ai_analyzed={stats['ai_analyzed']} "
        f"ai_fallbacks={stats['ai_fallbacks_to_deterministic']} "
        f"persisted={stats['persisted']}"
    )

    top_n = max(0, args.top)
    for idx, bundle in enumerate(summary.evaluations[:top_n], start=1):
        res = bundle.result
        flags_text = (
            ", ".join(f.code for f in bundle.hard_blockers + bundle.warnings)
            or "none"
        )
        print(
            f"  #{idx} [{res.job_id}] score={res.overall_score:.1f} "
            f"should_apply={res.should_apply} "
            f"matched={len(res.matched_skills)} missing={len(res.missing_skills)} "
            f"flags={flags_text}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
