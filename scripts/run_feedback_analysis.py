"""CLI entrypoint for descriptive SQL feedback aggregates and grounded recommendations."""

from __future__ import annotations

import argparse
import json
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
from applications.feedback import analyze_feedback
from core.config import load_app_settings
from core.logging import configure_logging
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.ai_runs import AIRunRepository


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compute descriptive SQL feedback aggregates and optional AI recommendations."
    )
    parser.add_argument("--db", default="data/job_hunt.db", help="Path to SQLite database.")
    parser.add_argument(
        "--candidate-id",
        default="default_candidate",
        help="Candidate ID in SQLite (default: default_candidate).",
    )
    parser.add_argument(
        "--use-ai",
        action="store_true",
        help="Run grounded LLM feedback_analysis on top of SQL aggregates.",
    )
    parser.add_argument("--json", action="store_true", help="Print output as JSON.")
    return parser


def _build_router(db_manager: DatabaseManager) -> TaskRouter:
    settings = load_app_settings()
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
    ai_repo = AIRunRepository(db_manager)
    return TaskRouter(
        routing_config=routing,
        provider_registry=registry,
        pricing_catalog=pricing,
        performance_tracker=PerformanceTracker(ai_repo),
        model_registry=model_reg,
        budget_guard=BudgetGuard(ai_run_repo=ai_repo),
    )


def main(argv: list[str] | None = None) -> int:
    if Path(".env").exists():
        load_dotenv(dotenv_path=".env", override=False)
    configure_logging("INFO")
    args = build_arg_parser().parse_args(argv)

    db_manager = DatabaseManager(args.db)
    try:
        MigrationRunner(db_manager).apply_pending()
        router = _build_router(db_manager) if args.use_ai else None
        result = analyze_feedback(
            db_manager,
            args.candidate_id,
            task_router=router,
            use_ai=args.use_ai,
        )
    finally:
        db_manager.close()

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    agg = result["aggregates"]
    print(
        f"Feedback Summary | candidate_id={agg['candidate_id']} "
        f"total_applications={agg['total_applications']} "
        f"submitted_or_beyond={agg['submitted_or_beyond']} "
        f"interview_rate={agg['interview_rate']} "
        f"offer_rate={agg['offer_rate']} "
        f"sample_size_warning={agg['sample_size_warning']}"
    )
    print(f"  evidence_counts={agg['evidence_counts']}")
    print(f"  positioning_performance={agg['positioning_performance']}")
    if result["ai_analysis"] is not None:
        print(f"  ai_summary={result['ai_analysis']['summary']}")
        if result["ungrounded_metrics"]:
            print(f"  WARNING ungrounded_metrics={result['ungrounded_metrics']}")
    elif result["ai_fallback_reason"]:
        print(f"  ai_fallback_reason={result['ai_fallback_reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
