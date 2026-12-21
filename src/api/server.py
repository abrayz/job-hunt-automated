"""Stdlib ThreadingHTTPServer exposing tested Python workflows on 127.0.0.1 for n8n 2.x."""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from pydantic import BaseModel, Field, ValidationError

from api.auth import (
    validate_api_token_strength,
    validate_loopback_host,
    verify_bearer_token,
)
from applications.approval import ApprovalQueueService
from applications.tracker import ApplicationTrackerService
from core.config import load_yaml_config
from core.contracts import utc_now_iso
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories import (
    AIRunRepository,
    ApplicationRepository,
    ApprovalGateError,
    CandidateRepository,
    DuplicateApplicationError,
    EvaluationRepository,
    InvalidStatusTransitionError,
    JobRepository,
    ResumePackageRepository,
)
from ingestion.email_alerts import (
    EmailAlertPayload,
    RecruiterReplyPayload,
    ingest_email_alert,
    process_recruiter_reply,
)
from ingestion.pipeline import (
    DiscoveryPipeline,
    build_adapters_from_config,
    load_discovery_config,
    summary_as_dict,
)
from matching.config import load_scoring_config
from matching.pipeline import MatchingPipeline
from matching.profile_loader import load_candidate_profile_yaml, sync_candidate_profile_to_db

logger = logging.getLogger("job_hunt.api")

MAX_REQUEST_BYTES = 1_048_576  # 1 MiB


class DiscoveryRunRequest(BaseModel):
    dry_run: bool = False
    max_per_source: int | None = Field(default=None, ge=1, le=500)
    recent_hours: float | None = Field(default=None, gt=0.0, allow_inf_nan=False)


class MatchingRunRequest(BaseModel):
    candidate_id: str = "default_candidate"
    limit: int = Field(default=200, ge=1, le=1000)
    recent_hours: float | None = Field(default=None, gt=0.0, allow_inf_nan=False)
    top: int = Field(default=20, ge=1, le=200)
    dry_run: bool = False


class ApprovePackageRequest(BaseModel):
    approved_by: str = "candidate"
    resume_choice: str = "primary"
    selected_resume_version_id: str | None = None
    allow_unvalidated: bool = False
    notes: str | None = None


class RejectPackageRequest(BaseModel):
    rejected_by: str = "candidate"
    rejection_reason: str
    preference_notes: str | None = None


class _PayloadTooLargeError(ValueError):
    """Raised when incoming request body exceeds MAX_REQUEST_BYTES."""


class _InvalidJSONError(ValueError):
    """Raised when incoming request body is not valid JSON."""


class _LocalHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        state: LocalAPIServer,
    ) -> None:
        self.address_family = socket.AF_INET6 if ":" in server_address[0] else socket.AF_INET
        self.api_state = state
        super().__init__(server_address, handler_cls)


class _LockedJobRepository:
    """Thread-safe wrapper acquiring RLock only during SQLite writes in discovery runs."""

    def __init__(self, inner: JobRepository, lock: threading.RLock) -> None:
        self._inner = inner
        self._lock = lock

    def upsert_job_with_source(self, *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            return self._inner.upsert_job_with_source(*args, **kwargs)


def _reject_non_finite_json(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant not allowed: {token}")


class _APIRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        logger.info("HTTP %s - %s", self.address_string(), format % args)

    def _send_json(
        self, status: int, payload: Any, *, close_connection: bool = False
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if close_connection:
            self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        if self.headers.get("Transfer-Encoding"):
            raise _InvalidJSONError("Transfer-Encoding is not supported; send Content-Length.")
        length_hdr = self.headers.get("Content-Length", "0").strip()
        try:
            content_length = int(length_hdr or "0")
        except ValueError as exc:
            raise _InvalidJSONError("Invalid Content-Length header.") from exc
        if content_length < 0:
            raise _InvalidJSONError("Negative Content-Length header.")
        if content_length > MAX_REQUEST_BYTES:
            raise _PayloadTooLargeError("Request body exceeds 1 MiB limit.")
        if content_length == 0:
            return {}
        raw = self.rfile.read(content_length)
        if len(raw) > MAX_REQUEST_BYTES:
            raise _PayloadTooLargeError("Request body exceeds 1 MiB limit.")
        try:
            decoded = json.loads(raw.decode("utf-8"), parse_constant=_reject_non_finite_json)
        except (UnicodeDecodeError, ValueError) as exc:
            raise _InvalidJSONError(f"Malformed JSON body: {exc}") from exc
        if not isinstance(decoded, dict):
            raise _InvalidJSONError("JSON request body must be an object.")
        return decoded

    def _authenticate(self) -> bool:
        expected = self.server.api_state.api_token  # type: ignore[attr-defined]
        if not verify_bearer_token(self.headers.get("Authorization"), expected):
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {"error": "Unauthorized"},
                close_connection=True,
            )
            return False
        return True

    def do_GET(self) -> None:  # noqa: N802
        self._handle_request("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle_request("POST")

    def _handle_request(self, method: str) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        state: LocalAPIServer = self.server.api_state  # type: ignore[attr-defined]

        if method == "GET" and path == "/health":
            self._send_json(
                HTTPStatus.OK,
                {"status": "ok", "service": "job-hunt-local-api"},
            )
            return

        if not self._authenticate():
            return

        try:
            body = self._read_json_body() if method == "POST" else {}
            status, data = state.dispatch(method, path, query, body)
            self._send_json(status, data)
        except _PayloadTooLargeError as exc:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": str(exc)},
                close_connection=True,
            )
        except _InvalidJSONError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": str(exc)},
                close_connection=True,
            )
        except ValidationError as exc:
            self._send_json(
                HTTPStatus.UNPROCESSABLE_ENTITY,
                {"error": "Request validation failed", "details": exc.errors()},
            )
        except (ApprovalGateError, DuplicateApplicationError, InvalidStatusTransitionError) as exc:
            self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
        except KeyError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Resource not found: {exc}"})
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except Exception:
            logger.exception("Unhandled error in local API endpoint %s %s", method, path)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "Internal server error"},
                close_connection=True,
            )


def _first_query(query: dict[str, list[str]], key: str, default: str | None = None) -> str | None:
    vals = query.get(key)
    if not vals:
        return default
    return vals[0]


def _int_query(
    query: dict[str, list[str]],
    key: str,
    default: int,
    *,
    minimum: int = 1,
    maximum: int = 500,
) -> int:
    raw = _first_query(query, key)
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw)
    except ValueError as exc:
        raise ValueError(f"Query parameter '{key}' must be an integer.") from exc
    if val < minimum or val > maximum:
        raise ValueError(f"Query parameter '{key}' must be between {minimum} and {maximum}.")
    return val


class LocalAPIServer:
    """Loopback HTTP bridge delegating n8n requests to the tested Python engine."""

    def __init__(
        self,
        *,
        db_manager: DatabaseManager,
        api_token: str,
        host: str = "127.0.0.1",
        port: int = 8787,
        discovery_config_path: str | Path = "config/discovery.yaml",
        scoring_config_path: str | Path = "config/scoring.yaml",
        routing_config_path: str | Path = "config/model_routing.yaml",
        candidate_profile_path: str | Path = "data/candidate_profile.yaml",
        telegram_bot_token: str | None = None,
        telegram_http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.host = validate_loopback_host(host)
        self.api_token = validate_api_token_strength(api_token)
        self.port = int(port)
        self.db_manager = db_manager
        self.discovery_config_path = Path(discovery_config_path)
        self.scoring_config_path = Path(scoring_config_path)
        self.routing_config_path = Path(routing_config_path)
        self.candidate_profile_path = Path(candidate_profile_path)
        raw_tg_token = (
            telegram_bot_token
            if telegram_bot_token is not None
            else os.environ.get("TELEGRAM_BOT_TOKEN", "")
        )
        self.telegram_bot_token: str | None = raw_tg_token.strip() or None
        self.telegram_http_transport = telegram_http_transport
        self._lock = threading.RLock()
        self._telegram_lock = threading.Lock()
        self._telegram_offset: int | None = None
        self._httpd: _LocalHTTPServer | None = None

        MigrationRunner(self.db_manager).apply_pending()

    @property
    def server_address(self) -> tuple[str, int]:
        if self._httpd is not None:
            addr = self._httpd.server_address
            return (str(addr[0]), int(addr[1]))
        return (self.host, self.port)

    def start(self) -> None:
        if self._httpd is not None:
            return
        self._httpd = _LocalHTTPServer((self.host, self.port), _APIRequestHandler, self)

    def serve_forever(self) -> None:
        self.start()
        assert self._httpd is not None
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    def _record_workflow_run(
        self,
        *,
        workflow_name: str,
        trigger_source: str,
        status: str,
        summary_data: dict[str, Any],
        started_at: str,
    ) -> str:
        run_id = f"wfr_{uuid.uuid4().hex[:12]}"
        with self.db_manager.transaction() as conn:
            conn.execute(
                """
                INSERT INTO workflow_runs (
                    id, workflow_name, trigger_source, status,
                    started_at_utc, completed_at_utc, summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    run_id,
                    workflow_name,
                    trigger_source,
                    status,
                    started_at,
                    utc_now_iso(),
                    json.dumps(summary_data, ensure_ascii=False),
                ),
            )
        return run_id

    def _load_persisted_telegram_offset(self) -> int | None:
        row = self.db_manager.connect().execute(
            """
            SELECT metadata_json FROM system_events
            WHERE component = 'telegram_poller' AND message = 'telegram_poll_offset'
            ORDER BY created_at_utc DESC
            LIMIT 1;
            """
        ).fetchone()
        if row is None:
            return None
        try:
            meta = json.loads(row["metadata_json"])
            val = meta.get("next_offset")
            return int(val) if val is not None else None
        except (TypeError, ValueError):
            return None

    def _poll_telegram_callbacks(self, ai_repo: AIRunRepository) -> tuple[int, dict[str, Any]]:
        token = self.telegram_bot_token
        if not token:
            return (
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": "TELEGRAM_BOT_TOKEN is not configured in local .env"},
            )

        base_url = f"https://api.telegram.org/bot{token}"
        with self._telegram_lock:
            if self._telegram_offset is None:
                self._telegram_offset = self._load_persisted_telegram_offset()

            payload: dict[str, Any] = {
                "timeout": 0,
                "allowed_updates": ["callback_query"],
            }
            if self._telegram_offset is not None:
                payload["offset"] = self._telegram_offset

            try:
                with httpx.Client(
                    timeout=10.0, transport=self.telegram_http_transport
                ) as client:
                    resp = client.post(f"{base_url}/getUpdates", json=payload)
                    if resp.status_code == 409:
                        client.post(
                            f"{base_url}/deleteWebhook",
                            json={"drop_pending_updates": False},
                        )
                        resp = client.post(f"{base_url}/getUpdates", json=payload)
            except httpx.HTTPError as exc:
                safe_msg = str(exc).replace(token, "[REDACTED_TELEGRAM_TOKEN]")
                return (
                    HTTPStatus.BAD_GATEWAY,
                    {"error": f"Telegram getUpdates request failed: {safe_msg}"},
                )

            if resp.status_code != 200:
                safe_body = resp.text.replace(token, "[REDACTED_TELEGRAM_TOKEN]")
                return (
                    HTTPStatus.BAD_GATEWAY,
                    {"error": f"Telegram API returned HTTP {resp.status_code}: {safe_body[:300]}"},
                )

            data = resp.json()
            if not data.get("ok"):
                desc = str(data.get("description", "unknown error")).replace(
                    token, "[REDACTED_TELEGRAM_TOKEN]"
                )
                return (
                    HTTPStatus.BAD_GATEWAY,
                    {"error": f"Telegram getUpdates error: {desc}"},
                )

            updates = data.get("result") or []
            callbacks: list[dict[str, Any]] = []
            max_update_id: int | None = None
            for upd in updates:
                if not isinstance(upd, dict):
                    continue
                uid = upd.get("update_id")
                if isinstance(uid, int):
                    max_update_id = uid if max_update_id is None else max(max_update_id, uid)
                cb = upd.get("callback_query")
                if isinstance(cb, dict):
                    callbacks.append({"update_id": uid, "callback_query": cb})

            if max_update_id is not None:
                self._telegram_offset = max_update_id + 1
                ai_repo.record_system_event(
                    "INFO",
                    "telegram_poller",
                    "telegram_poll_offset",
                    metadata={"next_offset": self._telegram_offset},
                )

            return (
                HTTPStatus.OK,
                {
                    "count": len(callbacks),
                    "next_offset": self._telegram_offset,
                    "callbacks": callbacks,
                },
            )

    def dispatch(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
        body: dict[str, Any],
    ) -> tuple[int, Any]:
        # Discovery fetches across 70+ external sources run outside self._lock so
        # concurrent webhooks and approval actions are not starved; only DB writes lock.
        if method == "POST" and path == "/discovery/run":
            req = DiscoveryRunRequest.model_validate(body)
            started_at = utc_now_iso()
            config = load_discovery_config(self.discovery_config_path)
            adapters = build_adapters_from_config(config)
            locked_repo = (
                None
                if req.dry_run
                else _LockedJobRepository(JobRepository(self.db_manager), self._lock)
            )
            summary = DiscoveryPipeline(
                adapters,
                config,
                job_repository=locked_repo,  # type: ignore[arg-type]
            ).run(
                dry_run=req.dry_run,
                max_per_source=req.max_per_source,
                recent_hours=req.recent_hours,
            )
            stats = summary_as_dict(summary)
            with self._lock:
                stats["workflow_run_id"] = self._record_workflow_run(
                    workflow_name="discovery_run",
                    trigger_source="local_api",
                    status="completed",
                    summary_data=stats,
                    started_at=started_at,
                )
            return (HTTPStatus.OK, stats)

        with self._lock:
            return self._dispatch_locked(method, path, query, body)

    def _dispatch_locked(
        self,
        method: str,
        path: str,
        query: dict[str, list[str]],
        body: dict[str, Any],
    ) -> tuple[int, Any]:
        job_repo = JobRepository(self.db_manager)
        cand_repo = CandidateRepository(self.db_manager)
        eval_repo = EvaluationRepository(self.db_manager)
        pkg_repo = ResumePackageRepository(self.db_manager)
        app_repo = ApplicationRepository(self.db_manager)
        ai_repo = AIRunRepository(self.db_manager)
        queue = ApprovalQueueService(pkg_repo, eval_repo, app_repo, job_repo)
        tracker = ApplicationTrackerService(app_repo)

        if method == "POST" and path == "/ingestion/email-alert":
            payload = EmailAlertPayload.model_validate(body)
            started_at = utc_now_iso()
            config = load_discovery_config(self.discovery_config_path)
            summary = ingest_email_alert(payload, config, job_repo)
            stats = summary_as_dict(summary)
            stats["persisted_job_ids"] = summary.persisted_job_ids
            stats["workflow_run_id"] = self._record_workflow_run(
                workflow_name="email_alert_ingestion",
                trigger_source="n8n_gmail",
                status="completed",
                summary_data=stats,
                started_at=started_at,
            )
            return (HTTPStatus.OK, stats)

        if method == "POST" and path == "/matching/run":
            req = MatchingRunRequest.model_validate(body)
            started_at = utc_now_iso()
            profile = cand_repo.get_profile(req.candidate_id)
            if profile is None and self.candidate_profile_path.exists():
                loaded = load_candidate_profile_yaml(self.candidate_profile_path)
                if loaded.id == req.candidate_id:
                    profile = sync_candidate_profile_to_db(loaded, cand_repo)
            if profile is None:
                raise KeyError(f"Candidate profile '{req.candidate_id}' not found")

            scoring_config = load_scoring_config(self.scoring_config_path)
            pipeline = MatchingPipeline(
                scoring_config,
                job_repository=job_repo,
                evaluation_repository=None if req.dry_run else eval_repo,
            )
            summary = pipeline.run(
                profile,
                limit=req.limit,
                recent_hours=req.recent_hours,
                dry_run=req.dry_run,
            )
            top_bundles = summary.evaluations[: req.top]
            top_ids = [b.result.job_id for b in top_bundles]
            jobs_by_id: dict[str, dict[str, Any]] = {}
            if top_ids:
                placeholders = ", ".join("?" for _ in top_ids)
                rows = self.db_manager.connect().execute(
                    f"SELECT id, company_name, title, primary_url "
                    f"FROM jobs WHERE id IN ({placeholders});",
                    tuple(top_ids),
                ).fetchall()
                jobs_by_id = {str(r["id"]): dict(r) for r in rows}

            top_items = []
            for b in top_bundles:
                job_row = jobs_by_id.get(b.result.job_id, {})
                top_items.append(
                    {
                        "job_id": b.result.job_id,
                        "company_name": job_row.get("company_name"),
                        "title": job_row.get("title"),
                        "primary_url": job_row.get("primary_url"),
                        "overall_score": b.result.overall_score,
                        "should_apply": b.result.should_apply,
                        "mismatch_flags": b.result.mismatch_flags,
                        "matched_skills": b.result.matched_skills,
                        "missing_skills": b.result.missing_skills,
                    }
                )
            result = {
                "candidate_id": req.candidate_id,
                "evaluated": summary.evaluated,
                "recommended_apply": summary.recommended_apply,
                "hard_blocked": summary.hard_blocked,
                "persisted": len(summary.persisted_evaluation_ids),
                "top_matches": top_items,
            }
            result["workflow_run_id"] = self._record_workflow_run(
                workflow_name="matching_run",
                trigger_source="local_api",
                status="completed",
                summary_data={k: v for k, v in result.items() if k != "top_matches"},
                started_at=started_at,
            )
            return (HTTPStatus.OK, result)

        if method == "GET" and path == "/approval-queue":
            candidate_id = (
                _first_query(query, "candidate_id", "default_candidate") or "default_candidate"
            )
            status_val = _first_query(query, "status", "pending_approval")
            approval_status = None if status_val == "all" else status_val
            limit = _int_query(query, "limit", 20, maximum=200)
            cards = queue.list_queue(
                candidate_id,
                approval_status=approval_status,
                limit=limit,
            )
            return (
                HTTPStatus.OK,
                {"candidate_id": candidate_id, "count": len(cards), "items": cards},
            )

        if path.startswith("/approval-queue/"):
            rest = path[len("/approval-queue/") :]
            parts = [unquote(p) for p in rest.split("/") if p]
            if method == "GET" and len(parts) == 1:
                detail = queue.inspect_package(parts[0])
                if detail is None:
                    raise KeyError(parts[0])
                return (HTTPStatus.OK, detail)
            if method == "POST" and len(parts) == 2 and parts[1] == "approve":
                req = ApprovePackageRequest.model_validate(body)
                if queue.package_repo.get_application_package(parts[0]) is None:
                    raise KeyError(parts[0])
                app = queue.approve_package(
                    parts[0],
                    approved_by=req.approved_by,
                    resume_choice=req.resume_choice,
                    selected_resume_version_id=req.selected_resume_version_id,
                    allow_unvalidated=req.allow_unvalidated,
                    notes=req.notes,
                )
                return (HTTPStatus.OK, app)
            if method == "POST" and len(parts) == 2 and parts[1] == "reject":
                req = RejectPackageRequest.model_validate(body)
                if queue.package_repo.get_application_package(parts[0]) is None:
                    raise KeyError(parts[0])
                pkg = queue.reject_package(
                    parts[0],
                    rejected_by=req.rejected_by,
                    rejection_reason=req.rejection_reason,
                    preference_notes=req.preference_notes,
                )
                return (HTTPStatus.OK, pkg)

        if method == "GET" and path == "/applications":
            candidate_id = (
                _first_query(query, "candidate_id", "default_candidate") or "default_candidate"
            )
            status_val = _first_query(query, "status")
            limit = _int_query(query, "limit", 50, maximum=200)
            apps = tracker.list_applications(candidate_id, status=status_val, limit=limit)
            return (
                HTTPStatus.OK,
                {"candidate_id": candidate_id, "count": len(apps), "items": apps},
            )

        if method == "GET" and path.startswith("/applications/") and path.endswith("/lineage"):
            inner = path[len("/applications/") : -len("/lineage")].strip("/")
            if inner and "/" not in inner:
                lineage = tracker.get_lineage(unquote(inner))
                if lineage is None:
                    raise KeyError(unquote(inner))
                return (HTTPStatus.OK, lineage)

        if method == "POST" and path == "/applications/recruiter-reply":
            payload = RecruiterReplyPayload.model_validate(body)
            outcome = process_recruiter_reply(payload, app_repo)
            return (HTTPStatus.OK, outcome)

        if method == "POST" and path == "/telegram/poll-callbacks":
            return self._poll_telegram_callbacks(ai_repo)

        if method == "GET" and path == "/ai/performance":
            task_name = _first_query(query, "task_name")
            return (HTTPStatus.OK, {"items": ai_repo.summarize_performance(task_name=task_name)})

        if method == "GET" and path == "/ai/routing":
            raw_routing = load_yaml_config(self.routing_config_path)
            return (
                HTTPStatus.OK,
                {
                    "routing_version": raw_routing.get("routing_version"),
                    "updated_at_utc": raw_routing.get("updated_at_utc"),
                    "tasks": raw_routing.get("tasks", {}),
                },
            )

        return (HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {method} {path}"})
