"""Stdlib ThreadingHTTPServer exposing tested Python workflows on 127.0.0.1 for n8n 2.x."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import uuid
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from pydantic import BaseModel, Field, ValidationError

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
from api.auth import (
    validate_api_token_strength,
    validate_loopback_host,
    verify_bearer_token,
)
from api.ui import render_dashboard_html
from applications.approval import ApprovalQueueService
from applications.feedback import compute_feedback_aggregates
from applications.package_builder import (
    ApplicationPackageBuilder,
    resolve_safe_base_resume_path,
    resolve_safe_package_dir,
)
from applications.tracker import ApplicationTrackerService
from core.config import load_app_settings, load_yaml_config
from core.contracts import NormalizedJob, utc_now_iso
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
from matching.ai_analyzer import sanitize_untrusted_jd
from matching.config import load_scoring_config
from matching.pipeline import MatchingPipeline, row_to_normalized_job
from matching.profile_loader import load_candidate_profile_yaml, sync_candidate_profile_to_db
from matching.taxonomy import SkillTaxonomy
from normalisation.normalizer import strip_html
from resumes.pdf_compiler import compile_markdown_to_ats_pdf, load_local_contact_header
from resumes.tailor import ResumeTailor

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


class PreparePackagesRequest(BaseModel):
    candidate_id: str = "default_candidate"
    max_packages: int = Field(default=3, ge=1, le=10)
    min_score: float = Field(default=75.0, ge=0.0, le=100.0, allow_inf_nan=False)
    use_ai: bool = True
    with_cover_letter: bool = True
    dry_run: bool = False
    output_dir: str = "data/packages"


class SendTelegramPDFRequest(BaseModel):
    resume_choice: str = "primary"
    output_dir: str = "data/packages"


class SubmitApplicationRequest(BaseModel):
    submission_channel: str = "portal"
    notes: str | None = None


class TelegramTailorRequest(BaseModel):
    text: str
    candidate_id: str = "default_candidate"
    use_ai: bool = True
    dry_run: bool = False
    output_dir: str = "data/packages"


class PrepareOnePackageRequest(BaseModel):
    job_id: str
    candidate_id: str = "default_candidate"
    use_ai: bool = True
    with_cover_letter: bool = True
    dry_run: bool = False
    output_dir: str = "data/packages"


class SendBaseResumeRequest(BaseModel):
    candidate_id: str = "default_candidate"


_TITLE_TAG_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _validate_public_https_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip())
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("Only public https:// job URLs are allowed.")
    host = parsed.hostname.strip().lower()
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".local"):
        raise ValueError(f"Blocked non-public host: {host}")
    try:
        ip_literal = ipaddress.ip_address(host)
        if not ip_literal.is_global:
            raise ValueError(f"Blocked non-public IP address: {host}")
        return raw_url.strip()
    except ValueError as exc:
        if "Blocked non-public" in str(exc):
            raise
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve host '{host}': {exc}") from exc
    for info in infos:
        addr = info[4][0]
        ip_obj = ipaddress.ip_address(addr)
        if not ip_obj.is_global:
            raise ValueError(f"Blocked host '{host}' resolving to non-public IP {addr}.")
    return raw_url.strip()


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

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        data: bytes,
        *,
        content_disposition: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if content_disposition:
            self.send_header("Content-Disposition", content_disposition)
        self.end_headers()
        self.wfile.write(data)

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

        if method == "GET" and path == "/":
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", "/ui")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        if method == "GET" and path == "/ui":
            html_bytes = render_dashboard_html().encode("utf-8")
            self._send_bytes(
                HTTPStatus.OK,
                "text/html; charset=utf-8",
                html_bytes,
            )
            return

        if not self._authenticate():
            return

        try:
            if method == "GET" and path == "/resumes/base-pdf":
                candidate_id = (
                    _first_query(query, "candidate_id", "default_candidate") or "default_candidate"
                )
                pdf_bytes, filename = state.get_base_resume_pdf_bytes(candidate_id)
                self._send_bytes(
                    HTTPStatus.OK,
                    "application/pdf",
                    pdf_bytes,
                    content_disposition=f'inline; filename="{filename}"',
                )
                return

            if method == "GET" and path.startswith("/packages/") and "/pdf/" in path:
                rest = path[len("/packages/") :]
                parts = [unquote(p) for p in rest.split("/") if p]
                if len(parts) == 3 and parts[1] == "pdf" and parts[2] in {"primary", "alternative"}:
                    output_dir = _first_query(query, "output_dir", "data/packages") or (
                        "data/packages"
                    )
                    pdf_bytes, filename = state.get_package_pdf_bytes(
                        parts[0], parts[2], output_dir=output_dir
                    )
                    self._send_bytes(
                        HTTPStatus.OK,
                        "application/pdf",
                        pdf_bytes,
                        content_disposition=f'inline; filename="{filename}"',
                    )
                    return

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
        telegram_chat_id: str | None = None,
        telegram_http_transport: httpx.BaseTransport | None = None,
        package_tailor_factory: Callable[[Any, Any, AIRunRepository | None, bool], ResumeTailor]
        | None = None,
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
        raw_tg_chat = (
            telegram_chat_id
            if telegram_chat_id is not None
            else os.environ.get("TELEGRAM_CHAT_ID", "")
        )
        self.telegram_bot_token: str | None = raw_tg_token.strip() or None
        self.telegram_chat_id: str | None = raw_tg_chat.strip() or None
        self.telegram_http_transport = telegram_http_transport
        self.package_tailor_factory = package_tailor_factory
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

    def _build_tailor(
        self,
        scoring_config: Any,
        taxonomy: SkillTaxonomy,
        ai_repo: AIRunRepository | None,
        use_ai: bool,
    ) -> ResumeTailor:
        if self.package_tailor_factory is not None:
            return self.package_tailor_factory(scoring_config, taxonomy, ai_repo, use_ai)
        router: TaskRouter | None = None
        if use_ai:
            settings = load_app_settings()
            routing_path = (
                self.routing_config_path
                if self.routing_config_path.exists()
                else Path(settings.paths.model_routing)
            )
            routing = RoutingConfig.from_yaml(routing_path)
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
            tracker = PerformanceTracker(ai_repo) if ai_repo is not None else None
            router = TaskRouter(
                routing_config=routing,
                provider_registry=registry,
                pricing_catalog=pricing,
                performance_tracker=tracker,
                model_registry=model_reg,
                budget_guard=BudgetGuard(ai_run_repo=ai_repo),
            )
        return ResumeTailor(
            scoring_config,
            taxonomy,
            task_router=router,
            ai_run_repo=ai_repo,
        )

    def _poll_telegram_callbacks(
        self,
        ai_repo: AIRunRepository,
        *,
        include_commands: bool = False,
    ) -> tuple[int, dict[str, Any]]:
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

            allowed_updates = ["callback_query", "message"] if include_commands else [
                "callback_query"
            ]
            payload: dict[str, Any] = {
                "timeout": 0,
                "allowed_updates": allowed_updates,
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
            commands: list[dict[str, Any]] = []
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
                if include_commands:
                    msg = upd.get("message")
                    if isinstance(msg, dict):
                        txt = str(msg.get("text") or "").strip()
                        low = txt.lower()
                        if (
                            low.startswith("/tailor ")
                            or low in {"/resume", "/primary", "/myresume"}
                        ):
                            commands.append({"update_id": uid, "message": msg, "text": txt})

            if max_update_id is not None:
                next_offset = max_update_id + 1
                ai_repo.record_system_event(
                    "INFO",
                    "telegram_poller",
                    "telegram_poll_offset",
                    metadata={"next_offset": next_offset},
                )
                self._telegram_offset = next_offset

            result: dict[str, Any] = {
                "count": len(callbacks),
                "next_offset": self._telegram_offset,
                "callbacks": callbacks,
            }
            if include_commands:
                result["command_count"] = len(commands)
                result["commands"] = commands
            return (HTTPStatus.OK, result)

    def _send_telegram_pdf(
        self,
        package_id: str,
        req: SendTelegramPDFRequest,
        pkg_repo: ResumePackageRepository,
    ) -> tuple[int, dict[str, Any]]:
        token = self.telegram_bot_token
        chat_id = self.telegram_chat_id
        if not token or not chat_id:
            return (
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be configured in .env"},
            )
        choice = req.resume_choice.strip().lower()
        if choice not in {"primary", "alternative"}:
            raise ValueError("resume_choice must be 'primary' or 'alternative'.")

        pkg = pkg_repo.get_application_package(package_id)
        if pkg is None:
            raise KeyError(package_id)

        version_id = (
            pkg.get("alternative_resume_version_id")
            if choice == "alternative"
            else pkg.get("primary_resume_version_id")
        )
        if not version_id:
            raise ValueError(f"Package {package_id} has no {choice} resume version.")
        rver = pkg_repo.get_resume_version(str(version_id))
        if rver is None:
            raise KeyError(str(version_id))

        pdf_bytes: bytes | None = None
        filename: str | None = None
        caption: str
        if choice == "primary":
            try:
                pdf_bytes, filename = self.get_base_resume_pdf_bytes(str(pkg["candidate_id"]))
                caption = f"Primary Resume [{package_id}] ({filename})"
            except KeyError:
                pdf_bytes = None
                filename = None

        if pdf_bytes is None or filename is None:
            target_dir = resolve_safe_package_dir(req.output_dir, str(pkg["job_id"]))
            pdf_path = (target_dir / f"resume_{choice}.pdf").resolve()
            if not pdf_path.is_relative_to(target_dir):
                raise ValueError("Unsafe PDF artifact path.")
            if not pdf_path.exists():
                contact_line = load_local_contact_header(self.candidate_profile_path)
                compile_markdown_to_ats_pdf(
                    str(rver["content_markdown"]),
                    pdf_path,
                    contact_line=contact_line,
                )
            filename = pdf_path.name
            pdf_bytes = pdf_path.read_bytes()
            caption = (
                f"Tailored {choice.title()} Resume [{package_id}] ({rver.get('positioning_focus')})"
            )

        url = f"https://api.telegram.org/bot{token}/sendDocument"
        try:
            with httpx.Client(
                timeout=20.0, transport=self.telegram_http_transport
            ) as client:
                resp = client.post(
                    url,
                    data={"chat_id": chat_id, "caption": caption[:1024]},
                    files={"document": (filename, pdf_bytes, "application/pdf")},
                )
        except httpx.HTTPError as exc:
            safe_msg = str(exc).replace(token, "[REDACTED_TELEGRAM_TOKEN]")
            return (
                HTTPStatus.BAD_GATEWAY,
                {"error": f"Telegram sendDocument failed: {safe_msg}"},
            )

        if resp.status_code != 200:
            safe_body = resp.text.replace(token, "[REDACTED_TELEGRAM_TOKEN]")
            return (
                HTTPStatus.BAD_GATEWAY,
                {"error": f"Telegram sendDocument HTTP {resp.status_code}: {safe_body[:300]}"},
            )
        return (
            HTTPStatus.OK,
            {
                "sent": True,
                "package_id": package_id,
                "resume_choice": choice,
                "filename": filename,
            },
        )

    def get_base_resume_pdf_bytes(self, candidate_id: str) -> tuple[bytes, str]:
        """Safely read the candidate's latest base primary resume PDF from data/."""
        with self._lock:
            pkg_repo = ResumePackageRepository(self.db_manager)
            row = pkg_repo.get_latest_resume(candidate_id)
        if row is None or not row.get("file_path"):
            raise KeyError(f"Base resume PDF not found for candidate '{candidate_id}'")
        candidate_path = resolve_safe_base_resume_path(str(row["file_path"]))
        if not candidate_path.exists() or candidate_path.suffix.lower() != ".pdf":
            raise KeyError(f"Base resume PDF file missing for candidate '{candidate_id}'")
        return (candidate_path.read_bytes(), candidate_path.name)

    def get_package_pdf_bytes(
        self,
        package_id: str,
        resume_choice: str,
        *,
        output_dir: str = "data/packages",
    ) -> tuple[bytes, str]:
        """Return (compiling if needed) the tailored primary or alternative PDF bytes."""
        choice = resume_choice.strip().lower()
        if choice not in {"primary", "alternative"}:
            raise ValueError("resume_choice must be 'primary' or 'alternative'.")
        with self._lock:
            pkg_repo = ResumePackageRepository(self.db_manager)
            pkg = pkg_repo.get_application_package(package_id)
            if pkg is None:
                raise KeyError(package_id)
            version_id = (
                pkg.get("alternative_resume_version_id")
                if choice == "alternative"
                else pkg.get("primary_resume_version_id")
            )
            if not version_id:
                raise KeyError(f"{package_id}:{choice}")
            rver = pkg_repo.get_resume_version(str(version_id))
            if rver is None:
                raise KeyError(str(version_id))
            if choice == "primary":
                try:
                    return self.get_base_resume_pdf_bytes(str(pkg["candidate_id"]))
                except KeyError:
                    pass
            target_dir = resolve_safe_package_dir(output_dir, str(pkg["job_id"]))
            pdf_path = (target_dir / f"resume_{choice}.pdf").resolve()
            if not pdf_path.is_relative_to(target_dir):
                raise ValueError("Unsafe PDF artifact path.")
            if not pdf_path.exists():
                contact_line = load_local_contact_header(self.candidate_profile_path)
                compile_markdown_to_ats_pdf(
                    str(rver["content_markdown"]),
                    pdf_path,
                    contact_line=contact_line,
                )
            return (pdf_path.read_bytes(), f"{package_id}_{choice}.pdf")

    def _send_base_resume_telegram(self, candidate_id: str) -> tuple[int, dict[str, Any]]:
        token = self.telegram_bot_token
        chat_id = self.telegram_chat_id
        if not token or not chat_id:
            return (
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be configured in .env"},
            )
        pdf_bytes, filename = self.get_base_resume_pdf_bytes(candidate_id)
        url = f"https://api.telegram.org/bot{token}/sendDocument"
        try:
            with httpx.Client(
                timeout=20.0, transport=self.telegram_http_transport
            ) as client:
                resp = client.post(
                    url,
                    data={
                        "chat_id": chat_id,
                        "caption": f"Your Base Primary Resume ({filename})",
                    },
                    files={"document": (filename, pdf_bytes, "application/pdf")},
                )
        except httpx.HTTPError as exc:
            safe_msg = str(exc).replace(token, "[REDACTED_TELEGRAM_TOKEN]")
            return (
                HTTPStatus.BAD_GATEWAY,
                {"error": f"Telegram sendDocument failed: {safe_msg}"},
            )
        if resp.status_code != 200:
            safe_body = resp.text.replace(token, "[REDACTED_TELEGRAM_TOKEN]")
            return (
                HTTPStatus.BAD_GATEWAY,
                {"error": f"Telegram sendDocument HTTP {resp.status_code}: {safe_body[:300]}"},
            )
        return (HTTPStatus.OK, {"sent": True, "filename": filename})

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

        if method == "POST" and path.startswith("/applications/") and path.endswith("/submit"):
            inner = path[len("/applications/") : -len("/submit")].strip("/")
            if inner and "/" not in inner:
                app_id = unquote(inner)
                req = SubmitApplicationRequest.model_validate(body)
                if tracker.app_repo.get_application(app_id) is None:
                    raise KeyError(app_id)
                updated = tracker.record_manual_submission(
                    app_id,
                    submission_channel=req.submission_channel,
                    notes=req.notes,
                )
                return (HTTPStatus.OK, updated)

        if method == "POST" and path == "/packages/prepare":
            req = PreparePackagesRequest.model_validate(body)
            started_at = utc_now_iso()
            profile = cand_repo.get_profile(req.candidate_id)
            if profile is None:
                raise KeyError(f"Candidate profile '{req.candidate_id}' not found")
            scoring_config = load_scoring_config(self.scoring_config_path)
            taxonomy = SkillTaxonomy.from_scoring_config(scoring_config)
            ranked = eval_repo.list_ranked_evaluations(
                req.candidate_id,
                only_should_apply=True,
                limit=200,
            )
            conn = self.db_manager.connect()
            existing_pkg_jobs = {
                str(r["job_id"])
                for r in conn.execute(
                    "SELECT job_id FROM application_packages WHERE candidate_id = ?;",
                    (req.candidate_id,),
                ).fetchall()
            }
            existing_app_jobs = {
                str(r["job_id"])
                for r in conn.execute(
                    "SELECT job_id FROM applications WHERE candidate_id = ?;",
                    (req.candidate_id,),
                ).fetchall()
            }
            skip_jobs = existing_pkg_jobs | existing_app_jobs
            selected_jobs: list[NormalizedJob] = []
            scores_by_job_id: dict[str, float] = {}
            skipped_existing = 0
            for item in ranked:
                if float(item["overall_score"]) < req.min_score:
                    continue
                jid = str(item["job_id"])
                if jid in skip_jobs:
                    skipped_existing += 1
                    continue
                jrow = conn.execute("SELECT * FROM jobs WHERE id = ?;", (jid,)).fetchone()
                if jrow is None:
                    continue
                sources = job_repo.get_job_sources(jid)
                selected_jobs.append(row_to_normalized_job(dict(jrow), sources))
                scores_by_job_id[jid] = float(item["overall_score"])
                if len(selected_jobs) >= req.max_packages:
                    break

            tailor = self._build_tailor(
                scoring_config,
                taxonomy,
                None if req.dry_run else ai_repo,
                req.use_ai,
            )
            builder = ApplicationPackageBuilder(
                cand_repo, job_repo, pkg_repo, tailor, evaluation_repo=eval_repo
            )
            contact_line = load_local_contact_header(self.candidate_profile_path)
            export_dir = None if req.dry_run or not req.output_dir else req.output_dir
            prepared_items: list[dict[str, Any]] = []
            passed_count = 0
            for job in selected_jobs:
                res = builder.prepare_package(
                    job,
                    profile,
                    with_cover_letter=req.with_cover_letter,
                    use_ai=req.use_ai,
                    dry_run=req.dry_run,
                    output_dir=export_dir,
                    contact_line=contact_line,
                )
                if res.package.factual_validation_passed:
                    passed_count += 1
                prepared_items.append(
                    {
                        "package_id": res.package_id or "dry_run",
                        "job_id": job.id,
                        "company_name": job.company_name,
                        "job_title": job.title,
                        "overall_score": scores_by_job_id.get(job.id),
                        "primary_url": job.source_url,
                        "factual_validation_passed": res.package.factual_validation_passed,
                        "approval_status": res.package.approval_status.value,
                        "primary_positioning_focus": res.primary_draft.positioning_focus,
                        "alternative_positioning_focus": res.alternative_draft.positioning_focus,
                        "exported_count": len(res.exported_files),
                    }
                )
            summary_payload: dict[str, Any] = {
                "candidate_id": req.candidate_id,
                "prepared": len(prepared_items),
                "validation_passed": passed_count,
                "skipped_existing": skipped_existing,
                "packages": prepared_items,
            }
            summary_payload["workflow_run_id"] = self._record_workflow_run(
                workflow_name="packages_prepare",
                trigger_source="local_api",
                status="completed",
                summary_data={k: v for k, v in summary_payload.items() if k != "packages"},
                started_at=started_at,
            )
            return (HTTPStatus.OK, summary_payload)

        if (
            method == "POST"
            and path.startswith("/packages/")
            and path.endswith("/send-telegram-pdf")
        ):
            inner = path[len("/packages/") : -len("/send-telegram-pdf")].strip("/")
            if inner and "/" not in inner:
                req = SendTelegramPDFRequest.model_validate(body)
                return self._send_telegram_pdf(unquote(inner), req, pkg_repo)

        if method == "POST" and path == "/telegram/poll-callbacks":
            include_cmds = bool(body.get("include_commands", False))
            return self._poll_telegram_callbacks(ai_repo, include_commands=include_cmds)

        if method == "POST" and path == "/telegram/tailor":
            req = TelegramTailorRequest.model_validate(body)
            profile = cand_repo.get_profile(req.candidate_id)
            if profile is None:
                raise KeyError(f"Candidate profile '{req.candidate_id}' not found")
            raw_text = req.text.strip()
            if raw_text.lower().startswith("/tailor "):
                raw_text = raw_text[8:].strip()
            if not raw_text:
                raise ValueError("Provide a public https:// job URL or job description text.")

            job_title = "Submitted Role"
            company_name = "Submitted Company"
            source_url = "https://manual.local/telegram-tailor"
            desc_text = raw_text
            if raw_text.lower().startswith(("http://", "https://")):
                safe_url = _validate_public_https_url(raw_text)
                source_url = safe_url
                try:
                    with httpx.Client(
                        timeout=15.0,
                        follow_redirects=False,
                        transport=self.telegram_http_transport,
                    ) as client:
                        fetch_resp = client.get(
                            safe_url,
                            headers={"User-Agent": "JobHuntAutomation/3.0"},
                        )
                except httpx.HTTPError as exc:
                    return (
                        HTTPStatus.BAD_GATEWAY,
                        {"error": f"Failed to fetch job URL: {exc}"},
                    )
                if fetch_resp.status_code in {401, 403, 429}:
                    return (
                        HTTPStatus.BAD_GATEWAY,
                        {
                            "error": (
                                f"Target site returned HTTP {fetch_resp.status_code}; "
                                "paste the JD text directly instead (never bypassing protections)."
                            )
                        },
                    )
                if fetch_resp.status_code >= 400:
                    return (
                        HTTPStatus.BAD_GATEWAY,
                        {"error": f"Target site returned HTTP {fetch_resp.status_code}."},
                    )
                body_text = fetch_resp.text
                title_match = _TITLE_TAG_RE.search(body_text)
                if title_match:
                    raw_title = strip_html(title_match.group(1)).strip()
                    if raw_title:
                        job_title = raw_title[:120]
                parsed_host = urlparse(safe_url).hostname or "company"
                company_name = parsed_host.removeprefix("www.").split(".")[0].title()
                desc_text = strip_html(body_text)[:12000]
            else:
                first_line = raw_text.splitlines()[0].strip()
                if 3 <= len(first_line) <= 100:
                    job_title = first_line

            sanitized_desc, _ = sanitize_untrusted_jd(desc_text)
            dedup_key = hashlib.sha256(
                f"telegram:{source_url}:{job_title}:{company_name}".encode()
            ).hexdigest()[:24]
            job = NormalizedJob(
                id=f"job_tg_{dedup_key[:12]}",
                dedup_key=dedup_key,
                title=job_title,
                company_name=company_name,
                description=sanitized_desc,
                source_name="telegram_on_demand",
                source_url=source_url,
            )
            if not req.dry_run:
                job_repo.upsert_job_with_source(
                    job, external_job_id=job.id, ats_platform="telegram"
                )
            scoring_config = load_scoring_config(self.scoring_config_path)
            taxonomy = SkillTaxonomy.from_scoring_config(scoring_config)
            pipeline = MatchingPipeline(
                scoring_config,
                job_repository=job_repo,
                evaluation_repository=None if req.dry_run else eval_repo,
                taxonomy=taxonomy,
            )
            eval_summary = pipeline.run(
                profile,
                jobs=[job],
                dry_run=req.dry_run,
            )
            eval_result = eval_summary.evaluations[0].result if eval_summary.evaluations else None
            tailor = self._build_tailor(
                scoring_config,
                taxonomy,
                None if req.dry_run else ai_repo,
                req.use_ai,
            )
            builder = ApplicationPackageBuilder(
                cand_repo, job_repo, pkg_repo, tailor, evaluation_repo=eval_repo
            )
            contact_line = load_local_contact_header(self.candidate_profile_path)
            export_dir = None if req.dry_run or not req.output_dir else req.output_dir
            pkg_res = builder.prepare_package(
                job,
                profile,
                evaluation=eval_result,
                use_ai=req.use_ai,
                dry_run=req.dry_run,
                output_dir=export_dir,
                contact_line=contact_line,
            )
            return (
                HTTPStatus.OK,
                {
                    "package_id": pkg_res.package_id or "dry_run",
                    "job_id": job.id,
                    "company_name": job.company_name,
                    "job_title": job.title,
                    "overall_score": eval_result.overall_score if eval_result else None,
                    "factual_validation_passed": pkg_res.package.factual_validation_passed,
                    "primary_positioning_focus": pkg_res.primary_draft.positioning_focus,
                    "alternative_positioning_focus": pkg_res.alternative_draft.positioning_focus,
                    "primary_url": job.source_url,
                },
            )

        if method == "GET" and path == "/recommendations":
            candidate_id = (
                _first_query(query, "candidate_id", "default_candidate") or "default_candidate"
            )
            only_raw = (_first_query(query, "only_should_apply", "true") or "true").lower()
            only_should_apply = only_raw in {"1", "true", "yes"}
            limit = _int_query(query, "limit", 50, maximum=200)
            ranked = eval_repo.list_ranked_evaluations(
                candidate_id,
                only_should_apply=only_should_apply,
                limit=limit,
            )
            conn = self.db_manager.connect()
            pkg_rows = conn.execute(
                """
                SELECT id, job_id, approval_status, factual_validation_passed,
                       recommended_positioning
                FROM application_packages
                WHERE candidate_id = ?
                ORDER BY created_at_utc DESC, rowid DESC;
                """,
                (candidate_id,),
            ).fetchall()
            latest_pkg_by_job: dict[str, dict[str, Any]] = {}
            for pr in pkg_rows:
                jid = str(pr["job_id"])
                if jid not in latest_pkg_by_job:
                    latest_pkg_by_job[jid] = dict(pr)

            items: list[dict[str, Any]] = []
            for r in ranked:
                jid = str(r["job_id"])
                ev_id = str(r["id"])
                jrow = conn.execute(
                    "SELECT company_name, title, location, work_mode, primary_url "
                    "FROM jobs WHERE id = ?;",
                    (jid,),
                ).fetchone()
                sm_rows = conn.execute(
                    "SELECT skill_name, match_status FROM job_skill_matches "
                    "WHERE evaluation_id = ?;",
                    (ev_id,),
                ).fetchall()
                matched = [
                    str(s["skill_name"])
                    for s in sm_rows
                    if str(s["match_status"]) in {"matched_production", "matched_practical"}
                ]
                missing = [
                    str(s["skill_name"])
                    for s in sm_rows
                    if str(s["match_status"]) == "missing"
                ]
                pkg = latest_pkg_by_job.get(jid)
                items.append(
                    {
                        "job_id": jid,
                        "company_name": jrow["company_name"] if jrow else None,
                        "title": jrow["title"] if jrow else None,
                        "location": jrow["location"] if jrow else None,
                        "work_mode": jrow["work_mode"] if jrow else None,
                        "primary_url": jrow["primary_url"] if jrow else None,
                        "overall_score": float(r["overall_score"]),
                        "should_apply": bool(r["should_apply"]),
                        "matched_skills": matched,
                        "missing_skills": missing,
                        "package_id": pkg["id"] if pkg else None,
                        "approval_status": pkg["approval_status"] if pkg else None,
                        "factual_validation_passed": (
                            bool(pkg["factual_validation_passed"]) if pkg else None
                        ),
                        "recommended_positioning": (
                            pkg["recommended_positioning"] if pkg else None
                        ),
                    }
                )
            return (
                HTTPStatus.OK,
                {"candidate_id": candidate_id, "count": len(items), "items": items},
            )

        if method == "POST" and path == "/packages/prepare-one":
            req = PrepareOnePackageRequest.model_validate(body)
            profile = cand_repo.get_profile(req.candidate_id)
            if profile is None:
                raise KeyError(f"Candidate profile '{req.candidate_id}' not found")
            jrow = self.db_manager.connect().execute(
                "SELECT * FROM jobs WHERE id = ?;", (req.job_id,)
            ).fetchone()
            if jrow is None:
                raise KeyError(req.job_id)
            sources = job_repo.get_job_sources(req.job_id)
            job = row_to_normalized_job(dict(jrow), sources)
            scoring_config = load_scoring_config(self.scoring_config_path)
            taxonomy = SkillTaxonomy.from_scoring_config(scoring_config)
            tailor = self._build_tailor(
                scoring_config,
                taxonomy,
                None if req.dry_run else ai_repo,
                req.use_ai,
            )
            builder = ApplicationPackageBuilder(
                cand_repo, job_repo, pkg_repo, tailor, evaluation_repo=eval_repo
            )
            contact_line = load_local_contact_header(self.candidate_profile_path)
            export_dir = None if req.dry_run or not req.output_dir else req.output_dir
            pkg_res = builder.prepare_package(
                job,
                profile,
                with_cover_letter=req.with_cover_letter,
                use_ai=req.use_ai,
                dry_run=req.dry_run,
                output_dir=export_dir,
                contact_line=contact_line,
            )
            return (
                HTTPStatus.OK,
                {
                    "package_id": pkg_res.package_id or "dry_run",
                    "job_id": job.id,
                    "company_name": job.company_name,
                    "job_title": job.title,
                    "factual_validation_passed": pkg_res.package.factual_validation_passed,
                    "approval_status": pkg_res.package.approval_status.value,
                    "primary_positioning_focus": pkg_res.primary_draft.positioning_focus,
                    "alternative_positioning_focus": pkg_res.alternative_draft.positioning_focus,
                    "exported_count": len(pkg_res.exported_files),
                },
            )

        if method == "POST" and path == "/telegram/send-base-resume":
            req = SendBaseResumeRequest.model_validate(body)
            return self._send_base_resume_telegram(req.candidate_id)

        if method == "GET" and path == "/feedback/summary":
            candidate_id = (
                _first_query(query, "candidate_id", "default_candidate") or "default_candidate"
            )
            return (HTTPStatus.OK, compute_feedback_aggregates(self.db_manager, candidate_id))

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
