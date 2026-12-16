"""Operator CLI for human-approved AI routing proposals, versions, and rollbacks."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv

from ai.governance import RoutingGovernanceService
from core.logging import configure_logging
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.ai_runs import AIRunRepository


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Review, approve, reject, and roll back AI task routing configurations."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    prop_p = sub.add_parser("proposals", help="List routing change proposals.")
    prop_p.add_argument("--db", default="data/job_hunt.db")
    prop_p.add_argument(
        "--status",
        default="all",
        choices=["pending_approval", "approved", "rejected", "rolled_back", "all"],
    )
    prop_p.add_argument("--limit", type=int, default=50)

    hist_p = sub.add_parser("history", help="List recorded routing version snapshots.")
    hist_p.add_argument("--db", default="data/job_hunt.db")
    hist_p.add_argument("--limit", type=int, default=50)

    app_p = sub.add_parser("approve", help="Approve a pending routing change proposal.")
    app_p.add_argument("proposal_id")
    app_p.add_argument("--db", default="data/job_hunt.db")
    app_p.add_argument("--routing-config", default="config/model_routing.yaml")
    app_p.add_argument("--approved-by", required=True)
    app_p.add_argument("--new-version", required=True)
    app_p.add_argument(
        "--apply-yaml",
        action="store_true",
        help="Also write the approved configuration to --routing-config.",
    )

    rej_p = sub.add_parser("reject", help="Reject a pending routing change proposal.")
    rej_p.add_argument("proposal_id")
    rej_p.add_argument("--db", default="data/job_hunt.db")
    rej_p.add_argument("--rejected-by", required=True)
    rej_p.add_argument("--reason", required=True)

    rb_p = sub.add_parser("rollback", help="Roll back to a prior routing version snapshot.")
    rb_p.add_argument("target_version")
    rb_p.add_argument("--db", default="data/job_hunt.db")
    rb_p.add_argument("--routing-config", default="config/model_routing.yaml")
    rb_p.add_argument("--approved-by", required=True)
    rb_p.add_argument("--new-version", required=True)
    rb_p.add_argument(
        "--apply-yaml",
        action="store_true",
        help="Also write the restored configuration to --routing-config.",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    if Path(".env").exists():
        load_dotenv(dotenv_path=".env", override=False)
    else:
        load_dotenv(override=False)
    configure_logging("INFO")

    parser = build_arg_parser()
    args = parser.parse_args(argv)

    db_manager = DatabaseManager(args.db)
    try:
        MigrationRunner(db_manager).apply_pending()
        repo = AIRunRepository(db_manager)

        if args.command == "proposals":
            status_filter = None if args.status == "all" else args.status
            proposals = repo.list_routing_proposals(status=status_filter, limit=args.limit)
            print(f"Routing proposals | status={args.status} count={len(proposals)}")
            for idx, prop in enumerate(proposals, start=1):
                print(
                    f"  #{idx} [{prop['id']}] task={prop['task_name']} "
                    f"current={prop['current_routing_version']} "
                    f"proposed={prop['proposed_provider']}:{prop['proposed_model']} "
                    f"status={prop['status']} "
                    f"approved_by={prop.get('approved_by') or 'none'} "
                    f"resulting_version={prop.get('resulting_routing_version') or 'none'}"
                )
            return 0

        if args.command == "history":
            versions = repo.list_routing_versions(limit=args.limit)
            print(f"Routing version history | count={len(versions)}")
            for idx, ver in enumerate(versions, start=1):
                tasks = sorted((ver.get("config") or {}).get("tasks", {}).keys())
                print(
                    f"  #{idx} version={ver['version']} "
                    f"approved_by={ver.get('approved_by') or 'none'} "
                    f"rollback_from={ver.get('rollback_from_version') or 'none'} "
                    f"created_at={ver['created_at_utc']} tasks={tasks}"
                )
            return 0

        service = RoutingGovernanceService(
            repo,
            routing_config_path=Path(getattr(args, "routing_config", "config/model_routing.yaml")),
        )

        if args.command == "approve":
            res = service.approve_proposal(
                args.proposal_id,
                approved_by=args.approved_by,
                new_version=args.new_version,
                apply_to_yaml=bool(args.apply_yaml),
            )
            print(
                f"Approved proposal={res['proposal_id']} task={res['task_name']} "
                f"target={res['proposed_provider']}:{res['proposed_model']} "
                f"new_version={res['new_version']} rollback_from={res['rollback_from_version']} "
                f"applied_to_yaml={res['applied_to_yaml']}"
            )
            return 0

        if args.command == "reject":
            res = service.reject_proposal(
                args.proposal_id,
                rejected_by=args.rejected_by,
                reason=args.reason,
            )
            print(
                f"Rejected proposal={res['proposal_id']} status={res['status']} "
                f"rejected_by={res['rejected_by']} reason='{res['reason']}'"
            )
            return 0

        if args.command == "rollback":
            res = service.rollback(
                args.target_version,
                approved_by=args.approved_by,
                new_version=args.new_version,
                apply_to_yaml=bool(args.apply_yaml),
            )
            print(
                f"Rolled back to={res['target_version']} new_version={res['new_version']} "
                f"rollback_from={res['rollback_from_version']} "
                f"approved_by={res['approved_by']} applied_to_yaml={res['applied_to_yaml']}"
            )
            return 0

        return 1
    except (ValueError, KeyError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        db_manager.close()


if __name__ == "__main__":
    raise SystemExit(main())
