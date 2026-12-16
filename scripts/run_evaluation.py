"""CLI entrypoint for offline-safe cross-model AI evaluation benchmarks."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv

from ai.evaluation import (
    SUPPORTED_EVAL_TASKS,
    CandidateModelSpec,
    EvaluationHarness,
    format_evaluation_report,
    load_evaluation_dataset,
    parse_candidate_spec,
)
from ai.pricing import PricingCatalog
from ai.providers.gemini import GeminiProvider
from ai.providers.openrouter import OpenRouterProvider
from ai.providers.registry import ProviderRegistry
from ai.router import RoutingConfig
from core.contracts import AIProviderName
from core.logging import configure_logging
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.ai_runs import AIRunRepository

_SUPPORTED_PROVIDERS = frozenset(p.value for p in AIProviderName)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run equivalent-input cross-model AI evaluation benchmarks "
            "(offline-safe by default)."
        )
    )
    parser.add_argument(
        "--dataset",
        default="config/evaluations/devops_india_v1.yaml",
        help="Path to evaluation dataset YAML (default: config/evaluations/devops_india_v1.yaml)",
    )
    parser.add_argument(
        "--task",
        default="job_classification",
        help="AI task name to evaluate (default: job_classification)",
    )
    parser.add_argument(
        "--models",
        default=None,
        help=(
            "Comma-separated candidate models as provider:model "
            "(e.g. gemini:gemini-3.5-flash-lite,openrouter:deepseek/deepseek-v4.1-flash)"
        ),
    )
    parser.add_argument(
        "--db",
        default="data/job_hunt.db",
        help="Path to SQLite database (default: data/job_hunt.db)",
    )
    parser.add_argument(
        "--routing-config",
        default="config/model_routing.yaml",
        help="Routing YAML used to resolve default candidates when --models is omitted.",
    )
    parser.add_argument(
        "--pricing-config",
        default="config/pricing.yaml",
        help="Dated pricing YAML path (default: config/pricing.yaml)",
    )
    parser.add_argument(
        "--name",
        default=None,
        help="Optional evaluation run display name.",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=1024,
        help="Max output tokens per evaluation sample (default: 1024)",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=30.0,
        help="Request timeout in seconds per call (default: 30.0)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Validate dataset, task samples, and candidate specs offline "
            "without API calls or DB writes."
        ),
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Explicitly allow live external AI API calls and persist evaluation results.",
    )
    return parser


def _resolve_candidates(
    models_arg: str | None,
    *,
    task_name: str,
    routing_config_path: str,
    allowed_providers: frozenset[str],
) -> list[CandidateModelSpec]:
    candidates: list[CandidateModelSpec] = []
    if models_arg:
        raw_items = [item.strip() for item in models_arg.split(",") if item.strip()]
        if not raw_items:
            raise ValueError("--models was provided but contained no valid provider:model specs.")
        for item in raw_items:
            spec = parse_candidate_spec(item)
            if spec.provider not in allowed_providers:
                allowed_list = sorted(allowed_providers)
                raise ValueError(
                    f"Unsupported provider {spec.provider!r}; expected one of {allowed_list}."
                )
            candidates.append(spec)
    else:
        routing_path = Path(routing_config_path)
        if routing_path.exists():
            routing = RoutingConfig.from_yaml(routing_path)
            route = routing.tasks.get(task_name)
            if route is not None:
                for target in (route.preferred, route.fallback):
                    if target is not None and target.model.strip():
                        candidates.append(
                            CandidateModelSpec(provider=target.provider, model=target.model)
                        )
    deduped: list[CandidateModelSpec] = []
    seen: set[tuple[str, str]] = set()
    for cand in candidates:
        key = (cand.provider, cand.model)
        if key not in seen:
            seen.add(key)
            deduped.append(cand)
    return deduped


def main(
    argv: list[str] | None = None,
    *,
    provider_registry: ProviderRegistry | None = None,
) -> int:
    if Path(".env").exists():
        load_dotenv(dotenv_path=".env", override=False)
    else:
        load_dotenv(override=False)
    configure_logging("INFO")

    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.dry_run and args.live:
        print("Error: --dry-run and --live cannot be used together.", file=sys.stderr)
        return 1

    try:
        if args.task not in SUPPORTED_EVAL_TASKS:
            raise ValueError(
                f"Unsupported task {args.task!r}; expected one of {sorted(SUPPORTED_EVAL_TASKS)}."
            )

        dataset = load_evaluation_dataset(args.dataset)
        samples = dataset.samples_for_task(args.task)
        if not samples:
            raise ValueError(
                f"No samples found for task {args.task!r} in dataset {args.dataset!r}."
            )

        allowed_providers = (
            frozenset(provider_registry.list_providers())
            if provider_registry is not None
            else _SUPPORTED_PROVIDERS
        )
        candidates = _resolve_candidates(
            args.models,
            task_name=args.task,
            routing_config_path=args.routing_config,
            allowed_providers=allowed_providers,
        )

        if args.dry_run:
            cand_display = (
                ", ".join(c.display_id for c in candidates)
                if candidates
                else "(none configured; pass --models provider:model)"
            )
            print(
                f"Evaluation dry-run | dataset={dataset.name} v{dataset.dataset_version} "
                f"task={args.task} samples={len(samples)} live_calls=False persisted=False"
            )
            print(f"  sample_ids={[s.id for s in samples]}")
            print(f"  candidates={cand_display}")
            return 0

        if not args.live:
            print(
                "Error: Refusing live external AI API calls without explicit --live flag. "
                "Pass --dry-run to verify dataset and candidates offline, or --live to execute.",
                file=sys.stderr,
            )
            return 1

        if not candidates:
            raise ValueError(
                "No candidate models specified. Pass --models provider:model,... "
                "or configure task models in .env."
            )

        active_registry = provider_registry
        if active_registry is None:
            active_registry = ProviderRegistry()
            active_registry.register(GeminiProvider())
            active_registry.register(OpenRouterProvider())

        pricing_path = Path(args.pricing_config)
        pricing = (
            PricingCatalog.from_yaml(pricing_path)
            if pricing_path.exists()
            else PricingCatalog()
        )

        db_manager = DatabaseManager(args.db)
        try:
            MigrationRunner(db_manager).apply_pending()
            ai_run_repo = AIRunRepository(db_manager)
            harness = EvaluationHarness(
                provider_registry=active_registry,
                ai_run_repo=ai_run_repo,
                pricing_catalog=pricing,
            )
            report = harness.run_comparison(
                dataset,
                task_name=args.task,
                candidates=candidates,
                evaluation_name=args.name,
                persist=True,
                max_tokens=args.max_tokens,
                timeout_seconds=args.timeout_seconds,
            )
        finally:
            db_manager.close()

        print(format_evaluation_report(report))
        return 0
    except (ValueError, KeyError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
