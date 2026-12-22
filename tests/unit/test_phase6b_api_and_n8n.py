"""Tests for Phase 6b localhost HTTP API, Gmail job-alert/reply ingestion, and n8n exports."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import httpx
import pytest

from api.auth import validate_loopback_host, verify_bearer_token
from api.server import MAX_REQUEST_BYTES, LocalAPIServer
from core.contracts import (
    CandidateProfile,
    CandidateSkill,
    JobEvaluationResult,
    NormalizedJob,
    SkillProficiency,
    WorkMode,
)
from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories import (
    ApplicationRepository,
    CandidateRepository,
    EvaluationRepository,
    JobRepository,
    ResumePackageRepository,
)
from ingestion.email_alerts import (
    EmailAlertPayload,
    RecruiterReplyPayload,
    classify_recruiter_reply,
    detect_email_portal,
    parse_job_alert_email,
    process_recruiter_reply,
)


def _seed_api_fixtures(db: DatabaseManager) -> dict[str, str]:
    cand_repo = CandidateRepository(db)
    job_repo = JobRepository(db)
    eval_repo = EvaluationRepository(db)
    pkg_repo = ResumePackageRepository(db)

    cand_repo.upsert_profile(
        CandidateProfile(
            id="default_candidate",
            current_designation="DevOps Engineer",
            total_experience_years=4.0,
            target_roles=["DevOps Engineer", "SRE"],
            preferred_locations=["Bengaluru", "Remote"],
            skills=[CandidateSkill(name="Kubernetes", proficiency=SkillProficiency.PRODUCTION)],
        )
    )
    job = NormalizedJob(
        id="job_api_01",
        dedup_key="dedup_api_01",
        title="Platform Engineer",
        company_name="Acme Cloud India",
        location="Bengaluru",
        work_mode=WorkMode.HYBRID,
        required_skills=["Kubernetes", "Docker"],
        description="Operate Kubernetes and Docker pipelines in Bengaluru.",
        source_name="greenhouse_acme",
        source_url="https://boards.greenhouse.io/acme/jobs/777",
    )
    job_repo.upsert_job_with_source(job, external_job_id="777", ats_platform="greenhouse")
    eval_repo.save_evaluation(
        JobEvaluationResult(
            job_id=job.id,
            candidate_id="default_candidate",
            overall_score=88.0,
            scoring_version="1.0.0",
            should_apply=True,
            matched_skills=["Kubernetes"],
            missing_skills=["Docker"],
            explanation="Strong match.",
        ),
        [{"skill_name": "Kubernetes", "match_status": "matched_production", "weight": 1.0}],
    )
    pver = pkg_repo.save_resume_version(
        candidate_id="default_candidate",
        base_resume_id=None,
        job_id=job.id,
        positioning_type="primary",
        positioning_focus="Kubernetes & Cloud Infrastructure",
        content_markdown="# Resume\n- Production Kubernetes.",
        source_fact_ids=["fact_01"],
        factual_validation_passed=True,
    )
    aver = pkg_repo.save_resume_version(
        candidate_id="default_candidate",
        base_resume_id=None,
        job_id=job.id,
        positioning_type="alternative",
        positioning_focus="CI/CD Automation",
        content_markdown="# Resume\n- Automated CI/CD pipelines.",
        source_fact_ids=["fact_01"],
        factual_validation_passed=True,
    )
    pkg_id = pkg_repo.save_application_package(
        job_id=job.id,
        candidate_id="default_candidate",
        primary_resume_version_id=pver,
        alternative_resume_version_id=aver,
        cover_letter_text="Grounded cover letter.",
        recommended_positioning="Kubernetes & Cloud Infrastructure",
        factual_validation_passed=True,
    )
    pkg_reject_id = pkg_repo.save_application_package(
        job_id=job.id,
        candidate_id="default_candidate",
        primary_resume_version_id=pver,
        recommended_positioning="CI/CD Automation",
        factual_validation_passed=True,
    )
    return {
        "job_id": job.id,
        "package_id": pkg_id,
        "reject_package_id": pkg_reject_id,
    }


def test_loopback_validation_and_token_verification() -> None:
    assert validate_loopback_host("127.0.0.1") == "127.0.0.1"
    assert validate_loopback_host("localhost") == "localhost"
    with pytest.raises(ValueError, match="non-loopback"):
        validate_loopback_host("0.0.0.0")
    with pytest.raises(ValueError, match="non-loopback"):
        validate_loopback_host("192.168.1.50")

    secret = "super-secret-local-token-1234"
    assert verify_bearer_token(f"Bearer {secret}", secret) is True
    assert verify_bearer_token("Bearer wrong", secret) is False
    assert verify_bearer_token(secret, secret) is False
    assert verify_bearer_token(None, secret) is False


def test_email_alert_parsing_for_indian_portals_and_safety() -> None:
    html_body = """
    <html><body>
      <a href="https://www.linkedin.com/jobs/view/991122/">
        Senior DevOps Engineer at Razorpay (Bengaluru)
      </a>
      <a href="https://www.instahyre.com/job-12345-sre-at-cred/">
        Site Reliability Engineer - CRED - Bengaluru
      </a>
      <a href="https://www.naukri.com/unsubscribe?id=1">Unsubscribe</a>
      <a href="javascript:alert(1)">Malicious Link</a>
    </body></html>
    """
    payload = EmailAlertPayload(
        sender="jobalerts-noreply@linkedin.com",
        subject="New DevOps & SRE jobs in Bengaluru",
        body_html=html_body,
        body_text="Senior DevOps Engineer at Razorpay (Bengaluru) with Kubernetes & Linux",
        received_at_utc="2026-12-15T06:00:00Z",
        message_id="msg_01",
    )
    assert detect_email_portal(payload.sender, payload.subject, html_body) == "linkedin"
    listings = parse_job_alert_email(payload)
    assert len(listings) == 2
    assert listings[0].source_name == "email_linkedin"
    assert listings[0].title == "Senior DevOps Engineer"
    assert listings[0].company_name == "Razorpay"
    assert listings[0].location == "Bengaluru"
    assert listings[1].title == "Site Reliability Engineer"
    assert listings[1].company_name == "CRED"
    assert all("javascript:" not in item.source_url for item in listings)
    assert all("unsubscribe" not in item.source_url for item in listings)

    wellfound_text = EmailAlertPayload(
        sender="alerts@wellfound.com",
        subject="Platform Engineer roles",
        body_text=(
            "Platform Engineer at Zepto - Bengaluru Remote "
            "https://wellfound.com/jobs/554433-platform-engineer\n"
            "DevOps & Kubernetes required."
        ),
    )
    wf_listings = parse_job_alert_email(wellfound_text)
    assert len(wf_listings) == 1
    assert wf_listings[0].source_name == "email_wellfound"
    assert wf_listings[0].company_name == "Zepto"

    assert classify_recruiter_reply(
        "Interview invitation",
        "Can we schedule a technical round tomorrow?",
    )["signal"] == "interview_invite"
    assert classify_recruiter_reply(
        "Application update",
        "Unfortunately we are not moving forward with your application.",
    )["signal"] == "rejection"


def test_local_api_server_auth_endpoints_and_safety(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    db = DatabaseManager(":memory:")
    MigrationRunner(db).apply_pending()
    ids = _seed_api_fixtures(db)

    with pytest.raises(ValueError, match="16 characters"):
        LocalAPIServer(db_manager=db, api_token="short", port=0)

    token = "test-local-token-at-least-32-chars"
    server = LocalAPIServer(
        db_manager=db,
        api_token=token,
        host="127.0.0.1",
        port=0,
        discovery_config_path=repo_root / "config" / "discovery.yaml",
        scoring_config_path=repo_root / "config" / "scoring.yaml",
        routing_config_path=repo_root / "config" / "model_routing.yaml",
        candidate_profile_path=tmp_path / "missing_profile.yaml",
    )
    server.start()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    base_url = f"http://{host}:{port}"
    headers = {"Authorization": f"Bearer {token}"}

    try:
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            # 1. /health open without secrets; protected endpoints enforce 401
            health = client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"
            assert client.get("/approval-queue").status_code == 401
            bad_auth = client.get("/approval-queue", headers={"Authorization": "Bearer wrong"})
            assert bad_auth.status_code == 401

            # 2. Oversized body (> 1 MiB) -> 413
            import http.client

            conn = http.client.HTTPConnection(host, port, timeout=10.0)
            try:
                conn.putrequest("POST", "/ingestion/email-alert")
                conn.putheader("Authorization", f"Bearer {token}")
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", str(MAX_REQUEST_BYTES + 100))
                conn.putheader("Connection", "close")
                conn.endheaders()
                oversized_resp = conn.getresponse()
                assert oversized_resp.status == 413
            finally:
                conn.close()

            # 3. Email alert ingestion persists & deduplicates
            alert_payload = {
                "sender": "job-alerts@naukri.com",
                "subject": "DevOps openings",
                "body_html": (
                    "<a href='https://www.naukri.com/job-listings-devops-123'>"
                    "DevOps Engineer at PhonePe (Bengaluru)</a>"
                    "<p>Kubernetes, Docker, Linux, CI/CD experience in Bengaluru India.</p>"
                ),
                "received_at_utc": "2026-12-15T10:00:00Z",
                "message_id": "naukri_01",
            }
            r1 = client.post("/ingestion/email-alert", headers=headers, json=alert_payload)
            assert r1.status_code == 200
            assert r1.json()["new_jobs"] == 1
            r2 = client.post("/ingestion/email-alert", headers=headers, json=alert_payload)
            assert r2.status_code == 200
            assert r2.json()["refreshed_jobs"] == 1

            # 4. Matching endpoint ranks jobs cleanly without PII
            match_resp = client.post(
                "/matching/run",
                headers=headers,
                json={"candidate_id": "default_candidate", "dry_run": False, "top": 5},
            )
            assert match_resp.status_code == 200
            match_data = match_resp.json()
            assert match_data["evaluated"] >= 2
            assert match_data["top_matches"][0]["company_name"]
            assert match_data["top_matches"][0]["title"]
            assert match_data["top_matches"][0]["primary_url"].startswith("https://")

            # 5. Approval queue list, inspect, approve, and reject
            q_resp = client.get(
                "/approval-queue?candidate_id=default_candidate", headers=headers
            )
            assert q_resp.status_code == 200
            assert q_resp.json()["count"] == 2

            insp = client.get(f"/approval-queue/{ids['package_id']}", headers=headers)
            assert insp.status_code == 200
            assert "description" not in insp.json()["job"]

            app_resp = client.post(
                f"/approval-queue/{ids['package_id']}/approve",
                headers=headers,
                json={"approved_by": "telegram_user", "resume_choice": "alternative"},
            )
            assert app_resp.status_code == 200
            app_data = app_resp.json()
            assert app_data["human_approved"] is True
            assert app_data["status"] == "approved"  # NEVER auto-submitted

            rej_resp = client.post(
                f"/approval-queue/{ids['reject_package_id']}/reject",
                headers=headers,
                json={"rejected_by": "telegram_user", "rejection_reason": "Duplicate card"},
            )
            assert rej_resp.status_code == 200
            assert rej_resp.json()["approval_status"] == "rejected"

            # Record manual submission in repo, then test recruiter reply webhook
            app_repo = ApplicationRepository(db)
            app_repo.record_manual_submission(app_data["id"], submission_channel="naukri")

            reply_resp = client.post(
                "/applications/recruiter-reply",
                headers=headers,
                json={
                    "sender": "recruiter@acmecloud.example",
                    "subject": "Interview invitation - Acme Cloud India Platform Engineer",
                    "body_text": "We shortlisted you for a technical round this Friday.",
                    "candidate_id": "default_candidate",
                },
            )
            assert reply_resp.status_code == 200
            assert reply_resp.json()["matched"] is True
            assert reply_resp.json()["updated_status"] == "interview"

            lin_resp = client.get(
                f"/applications/{app_data['id']}/lineage", headers=headers
            )
            assert lin_resp.status_code == 200
            assert len(lin_resp.json()["feedback_by_evidence_type"]["employer_outcome"]) == 1

            # 6. AI telemetry & sanitized routing endpoints
            assert client.get("/ai/performance", headers=headers).status_code == 200
            routing_resp = client.get("/ai/routing", headers=headers)
            assert routing_resp.status_code == 200
            assert "tasks" in routing_resp.json()
    finally:
        server.shutdown()
        thread.join(timeout=2.0)
        db.close()


def test_n8n_workflow_exports_are_valid_sanitised_and_execute_command_free() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    workflows_dir = repo_root / "workflows" / "n8n"
    json_files = sorted(workflows_dir.glob("*.json"))
    assert len(json_files) == 4

    forbidden_substrings = (
        "AIza",
        "sk-or-v1-",
        "executeCommand",
        "0.0.0.0",
        "$env.LOCAL_API_TOKEN",
    )
    for wf_path in json_files:
        raw = wf_path.read_text(encoding="utf-8")
        for secret_marker in forbidden_substrings:
            assert secret_marker not in raw, f"Forbidden marker {secret_marker!r} in {wf_path.name}"
        data = json.loads(raw)
        assert isinstance(data.get("nodes"), list) and len(data["nodes"]) >= 2
        assert data.get("active") is False
        for node in data["nodes"]:
            node_type = str(node.get("type", ""))
            assert "executeCommand" not in node_type
            url = str(node.get("parameters", {}).get("url", ""))
            if url:
                assert "127.0.0.1:8787" in url
                assert node["parameters"].get("genericAuthType") == "httpBearerAuth"
                assert "httpBearerAuth" in node.get("credentials", {})
            if node_type == "n8n-nodes-base.if":
                conds = node["parameters"]["conditions"]
                assert conds.get("combinator") in {"and", "or"}
                assert isinstance(conds.get("conditions"), list) and conds["conditions"]
                assert conds.get("options", {}).get("version") == 2

    wf04 = json.loads((workflows_dir / "04_telegram_human_approval_queue.json").read_text())
    wf04_nodes = {n["name"]: n for n in wf04["nodes"]}
    assert "Poll Telegram Callbacks" in wf04_nodes
    assert "Answer Approve Callback" in wf04_nodes
    assert "Send Approved PDF" in wf04_nodes
    assert "Send Approve Confirmation" in wf04_nodes
    assert "If Mark Submitted" in wf04_nodes
    assert "Mark Application Submitted" in wf04_nodes
    assert "If Authorized Callback" in wf04_nodes
    assert "If Human Rejected" in wf04_nodes
    auth_exprs = json.dumps(wf04_nodes["If Authorized Callback"]["parameters"]["conditions"])
    assert "TELEGRAM_CHAT_ID" in auth_exprs
    assert (
        "approve_primary|approve_alternative|preview_primary|preview_alternative|reject"
        in auth_exprs
    )
    assert "mark_submitted" in auth_exprs

    wf01 = json.loads((workflows_dir / "01_scheduled_discovery_and_matching.json").read_text())
    wf01_nodes = {n["name"]: n for n in wf01["nodes"]}
    assert "Auto Prepare Top Packages" in wf01_nodes
    assert "primary_url" in wf01_nodes["Send Telegram Digest"]["parameters"]["text"]

    wf02 = json.loads((workflows_dir / "02_gmail_job_alerts_ingestion.json").read_text())
    wf02_nodes = {n["name"]: n for n in wf02["nodes"]}
    assert "If New Alert Jobs" in wf02_nodes
    assert "Run Matching After Alert" in wf02_nodes


def test_phase6b_qa_regressions_email_alerts_and_recruiter_replies() -> None:
    # Stub body_text must not shadow rich HTML alert content; multi-job digest must not bleed cards
    digest = EmailAlertPayload(
        sender="jobalerts-noreply@linkedin.com",
        subject="2 new jobs matching DevOps",
        body_text="View in browser",
        body_html=(
            "<html><body>"
            "<div><a href='https://www.linkedin.com/jobs/view/111/'>"
            "DevOps Engineer at AlphaTech (Bengaluru)</a>"
            "<p>Kubernetes, Terraform, AWS in Bengaluru India.</p></div>"
            "<div><a href='https://www.linkedin.com/jobs/view/222/'>"
            "Site Reliability Engineer at BetaCorp (London)</a>"
            "<p>UK visa sponsorship required in London UK.</p></div>"
            "<div><a href='https://boards.greenhouse.io/acme/jobs/privacy-engineer-999'>"
            "Privacy Engineer at Acme Cloud (Remote India)</a>"
            "<p>Security &amp; Privacy infrastructure.</p></div>"
            "<div><a href='https://example.com/jobs/1\r\nX-Injected: 1'>"
            "CRLF Inject Role at Evil (Bengaluru)</a></div>"
            "</body></html>"
        ),
    )
    listings = parse_job_alert_email(digest)
    assert len(listings) == 3
    assert "Bengaluru" in listings[0].description_raw
    assert "UK visa" not in listings[0].description_raw
    assert "Bengaluru" not in listings[1].description_raw
    assert "London" in listings[1].description_raw
    assert listings[2].source_url == "https://boards.greenhouse.io/acme/jobs/privacy-engineer-999"

    # Classification precedence: rejection beats prior "interview" mention;
    # "offer you an interview slot" -> interview_invite
    assert (
        classify_recruiter_reply(
            "Re: Your interview with Acme",
            (
                "Thank you for interviewing. "
                "Unfortunately we are not moving forward with your application."
            ),
        )["signal"]
        == "rejection"
    )
    assert (
        classify_recruiter_reply(
            "Next steps",
            "We are pleased to offer you an interview slot next week.",
        )["signal"]
        == "interview_invite"
    )

    # DB integrity: unsubmitted 'approved' apps never closed, cross-company title match blocked
    db = DatabaseManager(":memory:")
    MigrationRunner(db).apply_pending()
    try:
        ids = _seed_api_fixtures(db)
        pkg_repo = ResumePackageRepository(db)
        app_repo = ApplicationRepository(db)
        approved_unsubmitted = pkg_repo.get_application_package(ids["package_id"])
        assert approved_unsubmitted is not None
        app = app_repo.approve_package(ids["package_id"], approved_by="candidate")

        # 1) Unsubmitted 'approved' app must not match or close on rejection email
        unsubmitted_res = process_recruiter_reply(
            RecruiterReplyPayload(
                sender="hr@acmecloud.example",
                subject="Application update",
                body_html="<p>Unfortunately we are not moving forward.</p>",
                message_id="m_unsub_1",
                candidate_id="default_candidate",
            ),
            app_repo,
        )
        assert unsubmitted_res["matched"] is False
        assert app_repo.get_application(app["id"])["status"] == "approved"

        # Now submit manually
        app_repo.record_manual_submission(app["id"], submission_channel="linkedin")

        # 2) Unrelated company mentioning only job title must NOT match
        other_company = process_recruiter_reply(
            RecruiterReplyPayload(
                sender="spam@othercompany.example",
                subject="Platform Engineer position",
                body_text="The Platform Engineer role is no longer open; not moving forward.",
                message_id="m_other_1",
                candidate_id="default_candidate",
            ),
            app_repo,
        )
        assert other_company["matched"] is False
        assert app_repo.get_application(app["id"])["status"] == "submitted"

        # 3) Real company reply transitions to interview & deduplicates on repeated message_id
        real_reply = RecruiterReplyPayload(
            sender="recruiter@acmecloud.example",
            subject="Interview slot\r\nInjected: header",
            body_html="<p>We are pleased to offer you an interview slot with Acme Cloud India.</p>",
            message_id="gmail_msg_42",
            candidate_id="default_candidate",
        )
        first = process_recruiter_reply(real_reply, app_repo)
        assert first["matched"] is True
        assert first["updated_status"] == "interview"
        assert first["deduplicated"] is False

        dup = process_recruiter_reply(real_reply, app_repo)
        assert dup["matched"] is True
        assert dup["deduplicated"] is True
        from applications.tracker import ApplicationTrackerService

        fb_rows = ApplicationTrackerService(app_repo).get_lineage(app["id"])[
            "feedback_by_evidence_type"
        ]["employer_outcome"]
        assert len(fb_rows) == 1
        assert "\r" not in fb_rows[0]["notes"] and "\n" not in fb_rows[0]["notes"]
    finally:
        db.close()


def test_phase6b_qa_regressions_api_server_and_cli_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib.util

    repo_root = Path(__file__).resolve().parents[2]
    cli_path = repo_root / "scripts" / "run_api_server.py"
    spec = importlib.util.spec_from_file_location("run_api_server", cli_path)
    assert spec is not None and spec.loader is not None
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)

    db = DatabaseManager(":memory:")
    MigrationRunner(db).apply_pending()
    _seed_api_fixtures(db)

    monkeypatch.setenv("LOCAL_API_PORT", "")
    monkeypatch.setenv("LOCAL_API_HOST", "")
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **kw: False)
    monkeypatch.setenv("LOCAL_API_TOKEN", "")
    assert cli.build_arg_parser().parse_args([]).host == "127.0.0.1"
    assert cli._env_int_or_default("LOCAL_API_PORT", 8787) == 8787
    assert cli.main([]) == 1

    token = "test-local-token-at-least-32-chars"
    server = LocalAPIServer(
        db_manager=db,
        api_token=token,
        host="127.0.0.1",
        port=0,
        discovery_config_path=repo_root / "config" / "discovery.yaml",
        scoring_config_path=repo_root / "config" / "scoring.yaml",
        routing_config_path=repo_root / "config" / "model_routing.yaml",
        candidate_profile_path=tmp_path / "missing.yaml",
    )
    server.start()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    base_url = f"http://{host}:{port}"
    headers = {"Authorization": f"Bearer {token}"}

    try:
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            # 401 on POST must close socket cleanly so subsequent GET /health succeeds
            bad_post = client.post(
                "/matching/run",
                headers={"Authorization": "Bearer wrong-token-1234567890"},
                json={"candidate_id": "default_candidate"},
            )
            assert bad_post.status_code == 401
            assert bad_post.headers.get("connection", "").lower() == "close"
            assert client.get("/health").status_code == 200

            # Infinity/NaN rejected with 400 (not 500)
            inf_resp = client.post(
                "/matching/run",
                headers={**headers, "Content-Type": "application/json"},
                content=b'{"candidate_id": "default_candidate", "recent_hours": Infinity}',
            )
            assert inf_resp.status_code == 400

            # Transfer-Encoding: chunked rejected with 400
            chunked_resp = client.post(
                "/ingestion/email-alert",
                headers={**headers, "Transfer-Encoding": "chunked"},
                content=b"0\r\n\r\n",
            )
            assert chunked_resp.status_code == 400

            # Unknown candidate_id returns 404 (never silently cloned)
            missing_cand = client.post(
                "/matching/run",
                headers=headers,
                json={"candidate_id": "typo_candidate"},
            )
            assert missing_cand.status_code == 404
    finally:
        server.shutdown()
        thread.join(timeout=2.0)
        db.close()


def test_local_api_telegram_poll_callbacks_and_token_redaction() -> None:
    from core.logging import SecretRedactingFilter

    secret_tg_token = "123456789:AAFakeTelegramBotTokenForUnitTesting12345"
    redactor = SecretRedactingFilter(extra_secrets=[secret_tg_token])
    assert secret_tg_token not in redactor.redact_text(
        f"POST https://api.telegram.org/bot{secret_tg_token}/getUpdates"
    )

    db = DatabaseManager(":memory:")
    MigrationRunner(db).apply_pending()
    token = "test-local-token-at-least-32-chars"

    # 1. Missing TELEGRAM_BOT_TOKEN -> 503 Service Unavailable
    no_tok_server = LocalAPIServer(
        db_manager=db,
        api_token=token,
        host="127.0.0.1",
        port=0,
        telegram_bot_token="",
    )
    status_503, body_503 = no_tok_server.dispatch("POST", "/telegram/poll-callbacks", {}, {})
    assert status_503 == 503
    assert "TELEGRAM_BOT_TOKEN" in body_503["error"]

    # 2. HTTP 409 Conflict triggers deleteWebhook recovery, then returns callbacks & persists offset
    calls: list[str] = []

    def tg_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/getUpdates") and calls.count(request.url.path) == 1:
            return httpx.Response(
                409,
                json={"ok": False, "description": "Conflict: webhook active"},
            )
        if request.url.path.endswith("/deleteWebhook"):
            return httpx.Response(200, json={"ok": True, "result": True})
        if request.url.path.endswith("/getUpdates"):
            req_json = json.loads(request.content.decode("utf-8"))
            if "offset" in req_json:
                return httpx.Response(200, json={"ok": True, "result": []})
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [
                        {
                            "update_id": 500,
                            "callback_query": {
                                "id": "cbq_1",
                                "from": {"id": 99999},
                                "data": "approve_primary:pkg_0123456789ab",
                            },
                        }
                    ],
                },
            )
        return httpx.Response(404)

    tg_server = LocalAPIServer(
        db_manager=db,
        api_token=token,
        host="127.0.0.1",
        port=0,
        telegram_bot_token=secret_tg_token,
        telegram_http_transport=httpx.MockTransport(tg_handler),
    )
    status_ok, body_ok = tg_server.dispatch("POST", "/telegram/poll-callbacks", {}, {})
    assert status_ok == 200
    assert body_ok["count"] == 1
    assert body_ok["next_offset"] == 501
    assert body_ok["callbacks"][0]["callback_query"]["data"] == "approve_primary:pkg_0123456789ab"
    assert any(p.endswith("/deleteWebhook") for p in calls)

    # Second poll uses persisted offset (even on a fresh server instance)
    tg_server_restarted = LocalAPIServer(
        db_manager=db,
        api_token=token,
        host="127.0.0.1",
        port=0,
        telegram_bot_token=secret_tg_token,
        telegram_http_transport=httpx.MockTransport(tg_handler),
    )
    status_2, body_2 = tg_server_restarted.dispatch("POST", "/telegram/poll-callbacks", {}, {})
    assert status_2 == 200
    assert body_2["count"] == 0
    assert body_2["next_offset"] == 501
    db.close()
