"""Operator CLI for manual application submission tracking, outcomes, and model lineage."""

from __future__ import annotations

import argparse
import sys

from dotenv import load_dotenv

from applications.tracker import ApplicationTrackerService
from core.logging import configure_logging
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories import (
    ApplicationRepository,
    ApprovalGateError,
    InvalidStatusTransitionError,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Track manually submitted job applications, employer outcomes, and lineage."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    list_p = sub.add_parser("list", help="List tracked applications.")
    list_p.add_argument("--db", default="data/job_hunt.db")
    list_p.add_argument("--candidate-id", default="default_candidate")
    list_p.add_argument("--status", default=None)
    list_p.add_argument("--limit", type=int, default=50)

    sub_p = sub.add_parser("submit", help="Record manual submission of an approved application.")
    sub_p.add_argument("application_id")
    sub_p.add_argument("--db", default="data/job_hunt.db")
    sub_p.add_argument("--submitted-at", default=None)
    sub_p.add_argument("--channel", default=None)
    sub_p.add_argument("--notes", default=None)

    upd_p = sub.add_parser(
        "update",
        help="Update application lifecycle status and employer response.",
    )
    upd_p.add_argument("application_id")
    upd_p.add_argument("--db", default="data/job_hunt.db")
    upd_p.add_argument("--status", required=True, choices=["interview", "offer", "closed"])
    upd_p.add_argument("--employer-response", default=None)
    upd_p.add_argument("--notes", default=None)

    fb_p = sub.add_parser("feedback", help="Record separated feedback for an application.")
    fb_p.add_argument("application_id")
    fb_p.add_argument("--db", default="data/job_hunt.db")
    fb_p.add_argument(
        "--evidence-type",
        required=True,
        choices=["candidate_preference", "candidate_decision", "employer_outcome"],
    )
    fb_p.add_argument("--outcome", required=True)
    fb_p.add_argument("--notes", default=None)

    lin_p = sub.add_parser("lineage", help="Inspect application outcome-to-model-run lineage.")
    lin_p.add_argument("application_id")
    lin_p.add_argument("--db", default="data/job_hunt.db")

    sum_p = sub.add_parser("summary", help="Show approval queue and application counts.")
    sum_p.add_argument("--db", default="data/job_hunt.db")
    sum_p.add_argument("--candidate-id", default="default_candidate")

    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv(override=False)
    configure_logging("INFO")
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    db_manager = DatabaseManager(args.db)
    try:
        MigrationRunner(db_manager).apply_pending()
        service = ApplicationTrackerService(ApplicationRepository(db_manager))

        if args.command == "list":
            apps = service.list_applications(
                args.candidate_id,
                status=args.status,
                limit=args.limit,
            )
            print(f"Applications | candidate_id={args.candidate_id} count={len(apps)}")
            for idx, app in enumerate(apps, start=1):
                print(
                    f"  #{idx} [{app['id']}] company={app['company_name']} "
                    f"title={app['job_title']} status={app['status']} "
                    f"submitted_at={app.get('submitted_at_utc') or 'pending'} "
                    f"employer_response={app.get('employer_response_status') or 'none'}"
                )
            return 0

        if args.command == "submit":
            app = service.record_manual_submission(
                args.application_id,
                submitted_at_utc=args.submitted_at,
                submission_channel=args.channel,
                notes=args.notes,
            )
            print(
                f"Submitted application={app['id']} status={app['status']} "
                f"submitted_at={app['submitted_at_utc']}"
            )
            return 0

        if args.command == "update":
            app = service.update_status(
                args.application_id,
                new_status=args.status,
                employer_response_status=args.employer_response,
                notes=args.notes,
            )
            print(
                f"Updated application={app['id']} status={app['status']} "
                f"employer_response={app.get('employer_response_status') or 'none'}"
            )
            return 0

        if args.command == "feedback":
            fb_id = service.record_feedback(
                args.application_id,
                evidence_type=args.evidence_type,
                outcome=args.outcome,
                notes=args.notes,
            )
            print(
                f"Recorded feedback={fb_id} application={args.application_id} "
                f"evidence_type={args.evidence_type} outcome='{args.outcome}'"
            )
            return 0

        if args.command == "lineage":
            lin = service.get_lineage(args.application_id)
            if lin is None:
                print(f"Application not found: {args.application_id}", file=sys.stderr)
                return 1
            app = lin["application"]
            job = lin["job"] or {}
            sel = lin["selected_resume_version"] or {}
            ev = lin["latest_evaluation"] or {}
            print(
                f"Lineage [{app['id']}] | company={job.get('company_name')} "
                f"title={job.get('title')} status={app['status']}"
            )
            print(
                f"  selected_resume={sel.get('id')} type={sel.get('positioning_type')} "
                f"facts={len(sel.get('source_fact_ids') or [])} "
                f"eval_score={ev.get('overall_score')} "
                f"ai_runs={len(lin['ai_model_runs'])} events={len(lin['events'])}"
            )
            return 0

        if args.command == "summary":
            counts = service.summary(args.candidate_id)
            print(
                f"Summary | candidate_id={counts['candidate_id']} "
                f"packages={counts['packages_by_approval_status']} "
                f"applications={counts['applications_by_status']}"
            )
            return 0

        return 1
    except (ApprovalGateError, InvalidStatusTransitionError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        db_manager.close()


if __name__ == "__main__":
    raise SystemExit(main())
