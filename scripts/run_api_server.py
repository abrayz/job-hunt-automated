"""CLI entrypoint to run the loopback-only HTTP bridge for n8n 2.x workflows."""

from __future__ import annotations

import argparse
import os
import sys

from dotenv import load_dotenv

from api.server import LocalAPIServer
from core.logging import configure_logging
from database.connection import DatabaseManager


def _env_or_default(name: str, default: str) -> str:
    val = (os.getenv(name) or "").strip()
    return val if val else default


def _env_int_or_default(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    return int(raw)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Start the loopback-only localhost HTTP API bridge for n8n 2.x."
    )
    parser.add_argument(
        "--host",
        default=_env_or_default("LOCAL_API_HOST", "127.0.0.1"),
        help="Loopback bind host (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Port to listen on (default: LOCAL_API_PORT or 8787)",
    )
    parser.add_argument("--db", default="data/job_hunt.db")
    parser.add_argument("--discovery-config", default="config/discovery.yaml")
    parser.add_argument("--scoring-config", default="config/scoring.yaml")
    parser.add_argument("--routing-config", default="config/model_routing.yaml")
    parser.add_argument("--candidate-profile", default="data/candidate_profile.yaml")
    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv(override=False)
    configure_logging("INFO")
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        port = args.port if args.port is not None else _env_int_or_default("LOCAL_API_PORT", 8787)
    except ValueError:
        print("Error: LOCAL_API_PORT must be a valid integer.", file=sys.stderr)
        return 1

    token = os.getenv("LOCAL_API_TOKEN", "").strip()
    if not token:
        print(
            "Error: LOCAL_API_TOKEN is required in environment or .env (>=16 chars).",
            file=sys.stderr,
        )
        return 1

    db_manager = DatabaseManager(args.db)
    server: LocalAPIServer | None = None
    try:
        server = LocalAPIServer(
            db_manager=db_manager,
            api_token=token,
            host=args.host,
            port=port,
            discovery_config_path=args.discovery_config,
            scoring_config_path=args.scoring_config,
            routing_config_path=args.routing_config,
            candidate_profile_path=args.candidate_profile,
        )
        server.start()
        host, bound_port = server.server_address
        print(f"Listening on http://{host}:{bound_port} (loopback-only, Bearer auth enabled)")
        server.serve_forever()
        return 0
    except KeyboardInterrupt:
        return 0
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1
    finally:
        if server is not None:
            server.shutdown()
        db_manager.close()


if __name__ == "__main__":
    raise SystemExit(main())
