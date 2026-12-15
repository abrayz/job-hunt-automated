"""Operator CLI for reviewing, approving, and rejecting prepared application packages."""

from __future__ import annotations

import argparse
import sys

from dotenv import load_dotenv

from applications.approval import ApprovalQueueService
from core.logging import configure_logging
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories import (
    ApplicationRepository,
    ApprovalGateError,
    DuplicateApplicationError,
    EvaluationRepository,
    JobRepository,
    ResumePackageRepository,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage the human approval queue before manual job applications."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    list_p = sub.add_parser("list", help="List packages in the approval queue.")
    list_p.add_argument("--db", default="data/job_hunt.db")
    list_p.add_argument("--candidate-id", default="default_candidate")
    list_p.add_argument(
        "--status",
        default="pending_approval",
        choices=["pending_approval", "approved", "rejected", "all"],
    )
    list_p.add_argument("--limit", type=int, default=20)

    inspect_p = sub.add_parser("inspect", help="Inspect full non-PII review context for a package.")
    inspect_p.add_argument("package_id")
    inspect_p.add_argument("--db", default="data/job_hunt.db")

    app_p = sub.add_parser("approve", help="Explicitly approve a prepared package.")
    app_p.add_argument("package_id")
    app_p.add_argument("--db", default="data/job_hunt.db")
    app_p.add_argument("--approved-by", default="candidate")
    app_p.add_argument("--resume", choices=["primary", "alternative"], default="primary")
    app_p.add_argument("--allow-unvalidated", action="store_true")
    app_p.add_argument("--notes", default=None)

    rej_p = sub.add_parser("reject", help="Explicitly reject a prepared package.")
    rej_p.add_argument("package_id")
    rej_p.add_argument("--db", default="data/job_hunt.db")
    rej_p.add_argument("--rejected-by", default="candidate")
    rej_p.add_argument("--reason", required=True)
    rej_p.add_argument("--preference-notes", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv(override=False)
    configure_logging("INFO")
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    db_manager = DatabaseManager(args.db)
    try:
        MigrationRunner(db_manager).apply_pending()
        service = ApprovalQueueService(
            package_repo=ResumePackageRepository(db_manager),
            eval_repo=EvaluationRepository(db_manager),
            app_repo=ApplicationRepository(db_manager),
            job_repo=JobRepository(db_manager),
        )

        if args.command == "list":
            status_filter = None if args.status == "all" else args.status
            cards = service.list_queue(
                args.candidate_id,
                approval_status=status_filter,
                limit=args.limit,
            )
            print(
                f"Approval queue | candidate_id={args.candidate_id} "
                f"status={args.status} count={len(cards)}"
            )
            for idx, card in enumerate(cards, start=1):
                score_str = (
                    f"{card['overall_score']:.1f}"
                    if card["overall_score"] is not None
                    else "n/a"
                )
                flags = ",".join(card["mismatch_flags"]) if card["mismatch_flags"] else "none"
                print(
                    f"  #{idx} [{card['package_id']}] company={card['company_name']} "
                    f"title={card['job_title']} score={score_str} "
                    f"validated={card['factual_validation_passed']} "
                    f"approval={card['approval_status']} flags={flags}"
                )
            return 0

        if args.command == "inspect":
            detail = service.inspect_package(args.package_id)
            if detail is None:
                print(f"Package not found: {args.package_id}", file=sys.stderr)
                return 1
            pkg = detail["package"]
            job = detail["job"] or {}
            ev = detail["evaluation"] or {}
            print(
                f"Package [{pkg['id']}] | job={job.get('id')} "
                f"company={job.get('company_name')} title={job.get('title')} "
                f"url={job.get('primary_url')}"
            )
            print(
                f"  approval_status={pkg['approval_status']} "
                f"factual_validation_passed={pkg['factual_validation_passed']} "
                f"recommended_positioning='{pkg.get('recommended_positioning')}'"
            )
            if ev:
                print(
                    f"  evaluation: score={ev.get('overall_score'):.1f} "
                    f"should_apply={ev.get('should_apply')} "
                    f"flags={ev.get('mismatch_flags')} "
                    f"uncertain={ev.get('uncertain_items')}"
                )
            for label, key in (
                ("primary", "primary_resume_version"),
                ("alternative", "alternative_resume_version"),
            ):
                ver = detail.get(key)
                if ver:
                    print(
                        f"  resume[{label}]: id={ver['id']} "
                        f"focus='{ver.get('positioning_focus')}' "
                        f"validated={ver['factual_validation_passed']} "
                        f"facts={ver['source_fact_count']} "
                        f"model_run_id={ver.get('model_run_id')}"
                    )
            if pkg.get("application_notes"):
                print(f"  notes: {pkg['application_notes']}")
            return 0

        if args.command == "approve":
            app = service.approve_package(
                args.package_id,
                approved_by=args.approved_by,
                resume_choice=args.resume,
                allow_unvalidated=args.allow_unvalidated,
                notes=args.notes,
            )
            print(
                f"Approved package={args.package_id} -> application_id={app['id']} "
                f"status={app['status']} resume_version={app['selected_resume_version_id']}"
            )
            return 0

        if args.command == "reject":
            pkg = service.reject_package(
                args.package_id,
                rejected_by=args.rejected_by,
                rejection_reason=args.reason,
                preference_notes=args.preference_notes,
            )
            print(
                f"Rejected package={args.package_id} "
                f"approval_status={pkg['approval_status']} "
                f"reason='{pkg['rejection_reason']}'"
            )
            return 0

        return 1
    except (ApprovalGateError, DuplicateApplicationError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        db_manager.close()


if __name__ == "__main__":
    raise SystemExit(main())
