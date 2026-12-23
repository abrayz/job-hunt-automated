"""Tests for Phase 8 technical recommendations (TR-011, TR-013, TR-019, TR-020..TR-023)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest
from pypdf import PdfReader

from ai.performance import PerformanceTracker
from ai.providers.gemini import GeminiProvider
from ai.providers.registry import ProviderRegistry
from ai.router import ProviderModelTarget, RoutingConfig, TaskRouteConfig, TaskRouter
from api.server import LocalAPIServer
from applications.feedback import analyze_feedback, compute_feedback_aggregates
from applications.package_builder import ApplicationPackageBuilder
from core.contracts import (
    CandidateExperience,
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
    AIRunRepository,
    ApplicationRepository,
    CandidateRepository,
    EvaluationRepository,
    JobRepository,
    ResumePackageRepository,
)
from matching.config import load_scoring_config
from matching.profile_loader import sync_candidate_profile_to_db
from matching.taxonomy import SkillTaxonomy
from resumes.pdf_compiler import compile_markdown_to_ats_pdf, load_local_contact_header
from resumes.tailor import ResumeTailor

ROOT = Path(__file__).resolve().parents[2]
SCORING_CFG = ROOT / "config" / "scoring.yaml"
PROMPTS_DIR = ROOT / "config" / "prompts"


def _seed_candidate_and_job(db: DatabaseManager) -> tuple[CandidateProfile, NormalizedJob]:
    cand = CandidateProfile(
        id="default_candidate",
        full_name="Aarav Synthetic",
        current_designation="DevOps Engineer",
        total_experience_years=4.0,
        target_roles=["DevOps Engineer", "Platform Engineer", "SRE"],
        preferred_locations=["Bengaluru", "Remote"],
        skills=[
            CandidateSkill(name="Kubernetes", proficiency=SkillProficiency.PRODUCTION),
            CandidateSkill(name="Terraform", proficiency=SkillProficiency.PRACTICAL),
            CandidateSkill(name="Linux", proficiency=SkillProficiency.PRODUCTION),
        ],
        experiences=[
            CandidateExperience(
                employer="Acme Cloud",
                title="DevOps Engineer",
                start_date="2023-01",
                is_current=True,
                verified_achievements=[
                    "Managed production Kubernetes clusters and Linux servers."
                ],
            )
        ],
    )
    job = NormalizedJob(
        id="job_p8_01",
        dedup_key="dedup_p8_01",
        title="Platform Engineer",
        company_name="CloudIndia",
        location="Bengaluru",
        work_mode=WorkMode.HYBRID,
        required_skills=["Kubernetes", "Terraform", "Linux"],
        description="Operate Kubernetes, Terraform, and Linux infrastructure in Bengaluru.",
        source_name="greenhouse_cloudindia",
        source_url="https://boards.greenhouse.io/cloudindia/jobs/12345",
    )
    sync_candidate_profile_to_db(cand, CandidateRepository(db))
    JobRepository(db).upsert_job_with_source(
        job, external_job_id="12345", ats_platform="greenhouse"
    )
    EvaluationRepository(db).save_evaluation(
        JobEvaluationResult(
            job_id=job.id,
            candidate_id=cand.id,
            overall_score=86.5,
            scoring_version="1.0.0",
            should_apply=True,
            matched_skills=["Kubernetes", "Terraform", "Linux"],
            missing_skills=["Helm"],
            explanation="Strong platform match.",
        ),
        [
            {"skill_name": "Kubernetes", "match_status": "matched_production", "weight": 1.0},
            {"skill_name": "Terraform", "match_status": "matched_practical", "weight": 0.8},
            {"skill_name": "Helm", "match_status": "missing", "weight": 0.5},
        ],
    )
    return cand, job


def test_tr013_worktree_helper_list_succeeds() -> None:
    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "worktree.ps1"),
            "-Action",
            "list",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert str(ROOT.name) in proc.stdout


def test_tr019_migration_0003_and_full_ai_provenance_lineage(tmp_path: Path) -> None:
    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        cand, job = _seed_candidate_and_job(db)
        cand_repo = CandidateRepository(db)
        job_repo = JobRepository(db)
        pkg_repo = ResumePackageRepository(db)
        eval_repo = EvaluationRepository(db)
        app_repo = ApplicationRepository(db)
        ai_repo = AIRunRepository(db)

        def gem_handler(request: httpx.Request) -> httpx.Response:
            txt = request.content.decode("utf-8")
            if "cover_letter_text" in txt:
                fact_row = db.connect().execute(
                    "SELECT id FROM resume_facts WHERE candidate_id = ? LIMIT 1;",
                    (cand.id,),
                ).fetchone()
                fid = str(fact_row["id"]) if fact_row else "fact_01"
                payload = {
                    "cover_letter_text": "Dear CloudIndia Team,\n\nSincerely,\n[CANDIDATE_NAME]",
                    "source_fact_ids": [fid],
                    "notes": [],
                }
            elif "inflated_skills" in txt:
                payload = {
                    "passed": True,
                    "issues": [],
                    "inflated_skills": [],
                    "unsupported_claims": [],
                    "confidence_score": 0.99,
                }
            else:
                payload = {
                    "summary": "DevOps Engineer with 4 years of verified experience.",
                    "positioning_focus": "Kubernetes & Platform Engineering",
                    "skills_highlighted": ["Kubernetes", "Terraform", "Linux"],
                    "experience_bullets": [],
                    "notes": [],
                }
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]},
            )

        reg = ProviderRegistry()
        reg.register(
            GeminiProvider(
                api_key="AIzaFakeKey1234567890",
                client=httpx.Client(transport=httpx.MockTransport(gem_handler)),
            )
        )
        routing = RoutingConfig(
            tasks={
                "resume_tailoring": TaskRouteConfig(
                    preferred=ProviderModelTarget(provider="gemini", model="gemini-4-neon"),
                    max_retries=0,
                ),
                "resume_validation": TaskRouteConfig(
                    preferred=ProviderModelTarget(provider="gemini", model="gemini-4-hydrogen"),
                    max_retries=0,
                ),
            }
        )
        router = TaskRouter(routing, reg, performance_tracker=PerformanceTracker(ai_repo))
        scoring_cfg = load_scoring_config(SCORING_CFG)
        tailor = ResumeTailor(
            scoring_cfg,
            SkillTaxonomy.from_scoring_config(scoring_cfg),
            task_router=router,
            ai_run_repo=ai_repo,
            prompts_dir=PROMPTS_DIR,
        )
        builder = ApplicationPackageBuilder(
            cand_repo, job_repo, pkg_repo, tailor, evaluation_repo=eval_repo
        )
        pkg_res = builder.prepare_package(
            job,
            cand,
            with_cover_letter=True,
            use_ai=True,
            output_dir=tmp_path / "pkgs",
        )
        assert pkg_res.package_id is not None

        pkg_row = pkg_repo.get_application_package(pkg_res.package_id)
        assert pkg_row is not None
        assert pkg_row["cover_letter_model_run_id"] is not None
        pver = pkg_repo.get_resume_version(pkg_row["primary_resume_version_id"])
        assert pver is not None
        assert pver["validation_model_run_id"] is not None

        runs = ai_repo.list_runs(limit=50)
        assert runs
        assert all(r["candidate_id"] == cand.id for r in runs)
        assert all(r["application_package_id"] == pkg_res.package_id for r in runs)

        app = app_repo.approve_package(pkg_res.package_id, approved_by="candidate")
        lineage = app_repo.get_application_lineage(app["id"])
        assert lineage is not None
        assert len(lineage["ai_model_runs"]) >= 5
    finally:
        db.close()


def test_tr021_ats_pdf_compiler_and_contact_header(tmp_path: Path) -> None:
    profile_yaml = tmp_path / "profile.yaml"
    profile_yaml.write_text(
        "contact_email: aarav@example.com\n"
        "contact_phone: '+91-99999-00000'\n"
        "location: Bengaluru, India\n",
        encoding="utf-8",
    )
    contact_line = load_local_contact_header(profile_yaml)
    assert contact_line == "aarav@example.com | +91-99999-00000 | Bengaluru, India"

    md = (
        "# Aarav Synthetic\n"
        "**Positioning Focus:** Kubernetes & Platform Engineering\n\n"
        "## Summary\n"
        "DevOps Engineer with 4 years of verified production Kubernetes experience.\n\n"
        "## Experience\n"
        "### DevOps Engineer — Acme Cloud (2023-01 – Present)\n"
        "- Managed production Kubernetes clusters and Terraform pipelines.\n"
    )
    pdf_path = compile_markdown_to_ats_pdf(md, tmp_path / "resume.pdf", contact_line=contact_line)
    assert pdf_path.exists()
    reader = PdfReader(str(pdf_path))
    assert len(reader.pages) == 1
    extracted = reader.pages[0].extract_text()
    assert "Aarav Synthetic" in extracted
    assert "aarav@example.com" in extracted
    assert "Kubernetes" in extracted
    assert "Acme Cloud" in extracted


def test_tr011_feedback_aggregates_and_metric_grounding() -> None:
    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        cand, job = _seed_candidate_and_job(db)
        pkg_repo = ResumePackageRepository(db)
        app_repo = ApplicationRepository(db)

        pver = pkg_repo.save_resume_version(
            candidate_id=cand.id,
            base_resume_id=None,
            job_id=job.id,
            positioning_type="primary",
            positioning_focus="Platform Engineering",
            content_markdown="# Resume\n- Kubernetes",
            source_fact_ids=["f1"],
            factual_validation_passed=True,
        )
        pkg_id = pkg_repo.save_application_package(
            job_id=job.id,
            candidate_id=cand.id,
            primary_resume_version_id=pver,
            recommended_positioning="Platform Engineering",
            factual_validation_passed=True,
        )
        app = app_repo.approve_package(pkg_id, approved_by="candidate")
        app_repo.record_manual_submission(app["id"], submission_channel="greenhouse")
        app_repo.record_feedback(
            app["id"], evidence_type="candidate_preference", outcome="preferred_primary"
        )
        app_repo.record_feedback(
            app["id"], evidence_type="employer_outcome", outcome="interview_invite"
        )

        agg = compute_feedback_aggregates(db, cand.id)
        assert agg["total_applications"] == 1
        assert agg["submitted_or_beyond"] == 1
        assert agg["interview_rate"] == 1.0
        assert agg["sample_size_warning"] is True
        assert agg["evidence_counts"]["candidate_preference"] == 1
        assert agg["evidence_counts"]["employer_outcome"] == 1
        assert agg["positioning_performance"]["primary"] == {"applications": 1, "interviews": 1}

        def gem_fb(request: httpx.Request) -> httpx.Response:
            out = {
                "summary": "Preliminary sample shows 1 interview.",
                "evidence_notes": ["Sample size < 5."],
                "recommendations": ["Keep tracking outcomes."],
                "cited_metrics": {"interview_rate": 1.0, "hallucinated_rate": 0.77},
            }
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"text": json.dumps(out)}]}}]},
            )

        reg = ProviderRegistry()
        reg.register(
            GeminiProvider(
                api_key="AIzaFakeKey1234567890",
                client=httpx.Client(transport=httpx.MockTransport(gem_fb)),
            )
        )
        router = TaskRouter(
            RoutingConfig(
                tasks={
                    "feedback_analysis": TaskRouteConfig(
                        preferred=ProviderModelTarget(
                            provider="gemini", model="gemini-4-hydrogen"
                        ),
                        max_retries=0,
                    )
                }
            ),
            reg,
        )
        res = analyze_feedback(
            db, cand.id, task_router=router, use_ai=True, prompts_dir=PROMPTS_DIR
        )
        assert res["ai_analysis"] is not None
        assert any("hallucinated_rate" in m for m in res["ungrounded_metrics"])
    finally:
        db.close()


def test_tr020_tr021_tr022_tr023_api_endpoints(tmp_path: Path) -> None:
    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        cand, _job = _seed_candidate_and_job(db)
        sent_docs: list[str] = []

        def tg_mock(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/sendDocument"):
                sent_docs.append(request.url.path)
                return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})
            if request.url.host == "jobs.example.com":
                return httpx.Response(
                    200,
                    text=(
                        "<html><title>SRE Role</title>"
                        "<body>Kubernetes and Linux SRE</body></html>"
                    ),
                )
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [
                        {
                            "update_id": 700,
                            "message": {
                                "chat": {"id": 111},
                                "text": "/tailor SRE at ZetaCorp with Kubernetes",
                            },
                        }
                    ],
                },
            )

        out_dir = str(tmp_path / "packages")
        server = LocalAPIServer(
            db_manager=db,
            api_token="test-local-token-at-least-32-chars",
            host="127.0.0.1",
            port=0,
            discovery_config_path=ROOT / "config" / "discovery.yaml",
            scoring_config_path=SCORING_CFG,
            routing_config_path=ROOT / "config" / "model_routing.yaml",
            candidate_profile_path=tmp_path / "missing.yaml",
            telegram_bot_token="123456789:AAFakeTelegramBotTokenForUnitTesting12345",
            telegram_chat_id="111",
            telegram_http_transport=httpx.MockTransport(tg_mock),
        )

        # TR-020: Auto-prepare top packages (first prepares 1, second skips existing)
        st, prep = server.dispatch(
            "POST",
            "/packages/prepare",
            {},
            {
                "candidate_id": cand.id,
                "max_packages": 3,
                "min_score": 75.0,
                "use_ai": False,
                "output_dir": out_dir,
            },
        )
        assert st == 200
        assert prep["prepared"] == 1
        pkg_id = prep["packages"][0]["package_id"]
        assert prep["packages"][0]["exported_count"] == 6
        assert prep["packages"][0]["overall_score"] == 86.5
        assert prep["packages"][0]["primary_url"].startswith("https://")

        st_dup, prep_dup = server.dispatch(
            "POST",
            "/packages/prepare",
            {},
            {
                "candidate_id": cand.id,
                "max_packages": 3,
                "min_score": 75.0,
                "use_ai": False,
                "output_dir": out_dir,
            },
        )
        assert st_dup == 200
        assert prep_dup["prepared"] == 0
        assert prep_dup["skipped_existing"] == 1

        # TR-021: Send approved PDF to Telegram
        st_pdf, pdf_res = server.dispatch(
            "POST",
            f"/packages/{pkg_id}/send-telegram-pdf",
            {},
            {"resume_choice": "primary", "output_dir": out_dir},
        )
        assert st_pdf == 200
        assert pdf_res["sent"] is True
        assert sent_docs

        # TR-023: Approve + submit via API
        st_app, app_res = server.dispatch(
            "POST",
            f"/approval-queue/{pkg_id}/approve",
            {},
            {"approved_by": "telegram_user", "resume_choice": "primary"},
        )
        assert st_app == 200
        st_sub, sub_res = server.dispatch(
            "POST",
            f"/applications/{app_res['id']}/submit",
            {},
            {"submission_channel": "greenhouse"},
        )
        assert st_sub == 200
        assert sub_res["status"] == "submitted"

        # TR-011: GET /feedback/summary
        st_fb, fb_res = server.dispatch(
            "GET",
            "/feedback/summary",
            {"candidate_id": [cand.id]},
            {},
        )
        assert st_fb == 200
        assert fb_res["total_applications"] == 1
        assert fb_res["submitted_or_beyond"] == 1

        # TR-022: On-demand /tailor pasted JD + SSRF rejection on loopback URL
        st_poll, poll_res = server.dispatch(
            "POST",
            "/telegram/poll-callbacks",
            {},
            {"include_commands": True},
        )
        assert st_poll == 200
        assert poll_res["command_count"] == 1

        st_tailor, tailor_res = server.dispatch(
            "POST",
            "/telegram/tailor",
            {},
            {
                "text": "/tailor SRE at ZetaCorp\nKubernetes, Linux, Terraform experience.",
                "candidate_id": cand.id,
                "use_ai": False,
                "output_dir": out_dir,
            },
        )
        assert st_tailor == 200
        assert tailor_res["package_id"].startswith("pkg_")
        assert tailor_res["factual_validation_passed"] is True

        with pytest.raises(ValueError, match="Blocked non-public"):
            server.dispatch(
                "POST",
                "/telegram/tailor",
                {},
                {
                    "text": "/tailor https://127.0.0.1:8787/health",
                    "candidate_id": cand.id,
                    "use_ai": False,
                },
            )
    finally:
        db.close()


def test_hybrid_ui_pdf_endpoints_recommendations_and_resume_cmd(tmp_path: Path) -> None:
    import threading

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        cand, job = _seed_candidate_and_job(db)

        # Seed a base primary PDF inside workspace data/ (copied to temp path only via mock)
        base_pdf_path = tmp_path / "base_resume.pdf"
        compile_markdown_to_ats_pdf(
            "# Aarav Synthetic\n## Summary\nBase Primary Resume PDF.",
            base_pdf_path,
        )

        sent_docs: list[str] = []

        def tg_mock(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/sendDocument"):
                sent_docs.append(request.url.path)
                return httpx.Response(200, json={"ok": True, "result": {"message_id": 99}})
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": [
                        {
                            "update_id": 800,
                            "message": {"chat": {"id": 111}, "text": "/resume"},
                        }
                    ],
                },
            )

        out_dir = str(tmp_path / "pkgs")
        token = "test-local-token-at-least-32-chars"
        server = LocalAPIServer(
            db_manager=db,
            api_token=token,
            host="127.0.0.1",
            port=0,
            discovery_config_path=ROOT / "config" / "discovery.yaml",
            scoring_config_path=SCORING_CFG,
            routing_config_path=ROOT / "config" / "model_routing.yaml",
            candidate_profile_path=tmp_path / "missing.yaml",
            telegram_bot_token="123456789:AAFakeTelegramBotTokenForUnitTesting12345",
            telegram_chat_id="111",
            telegram_http_transport=httpx.MockTransport(tg_mock),
        )
        server.start()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        host, port = server.server_address
        headers = {"Authorization": f"Bearer {token}"}
        try:
            with httpx.Client(base_url=f"http://{host}:{port}", timeout=10.0) as client:
                # 1. GET / redirects to /ui and GET /ui is open HTML without secrets
                root_resp = client.get("/", follow_redirects=False)
                assert root_resp.status_code == 302
                assert root_resp.headers["location"] == "/ui"
                assert "[tool.setuptools.package-data]" in (
                    ROOT / "pyproject.toml"
                ).read_text(encoding="utf-8")

                ui_resp = client.get("/ui")
                assert ui_resp.status_code == 200
                assert "Job Hunt Review Console" in ui_resp.text
                assert "View My Primary Resume" in ui_resp.text
                assert "d.primary_resume_version" in ui_resp.text
                assert "d.alternative_resume_version" in ui_resp.text
                assert "pkg.alternative_resume_version_id" not in ui_resp.text
                assert token not in ui_resp.text

                # 2. GET /recommendations requires auth and returns seeded job
                assert client.get("/recommendations").status_code == 401
                rec_resp = client.get(
                    f"/recommendations?candidate_id={cand.id}", headers=headers
                )
                assert rec_resp.status_code == 200
                assert rec_resp.json()["count"] == 1
                assert rec_resp.json()["items"][0]["job_id"] == job.id

                # 3. POST /packages/prepare-one creates package + PDFs on demand
                prep_resp = client.post(
                    "/packages/prepare-one",
                    headers=headers,
                    json={
                        "job_id": job.id,
                        "candidate_id": cand.id,
                        "use_ai": False,
                        "output_dir": out_dir,
                    },
                )
                assert prep_resp.status_code == 200
                pkg_id = prep_resp.json()["package_id"]
                assert pkg_id.startswith("pkg_")

                # 4. GET /packages/{id}/pdf/primary & alternative serve valid PDF bytes
                for choice in ("primary", "alternative"):
                    pdf_resp = client.get(
                        f"/packages/{pkg_id}/pdf/{choice}",
                        params={"output_dir": out_dir},
                        headers=headers,
                    )
                    assert pdf_resp.status_code == 200
                    assert pdf_resp.headers["content-type"] == "application/pdf"
                    assert pdf_resp.content.startswith(b"%PDF-1.4")

                # 5. /resume command recognized by /telegram/poll-callbacks
                poll_resp = client.post(
                    "/telegram/poll-callbacks",
                    headers=headers,
                    json={"include_commands": True},
                )
                assert poll_resp.status_code == 200
                assert poll_resp.json()["commands"][0]["text"] == "/resume"
        finally:
            server.shutdown()
            thread.join(timeout=2.0)

        # 6. Verify Workflow 04 includes Preview Primary & Preview Alt nodes
        wf04 = json.loads(
            (ROOT / "workflows" / "n8n" / "04_telegram_human_approval_queue.json").read_text(
                encoding="utf-8"
            )
        )
        wf04_nodes = {n["name"]: n for n in wf04["nodes"]}
        assert "If Preview PDF" in wf04_nodes
        assert "Send Preview PDF" in wf04_nodes
        assert "Answer Preview Callback" in wf04_nodes
        assert "If Authorized Resume Command" in wf04_nodes
        assert "Send Base Resume PDF" in wf04_nodes
        assert "preview_primary" in json.dumps(wf04_nodes["Send Approval Card"]["parameters"])
        assert "preview_alternative" in json.dumps(wf04_nodes["Send Approval Card"]["parameters"])

        wf01 = json.loads(
            (ROOT / "workflows" / "n8n" / "01_scheduled_discovery_and_matching.json").read_text(
                encoding="utf-8"
            )
        )
        wf01_nodes = {n["name"]: n for n in wf01["nodes"]}
        assert "If Packages Prepared" in wf01_nodes
        assert "Split Prepared Packages" in wf01_nodes
        assert "Send Prepared Package Card" in wf01_nodes
        assert "preview_primary" in json.dumps(
            wf01_nodes["Send Prepared Package Card"]["parameters"]
        )
        assert "preview_alternative" in json.dumps(
            wf01_nodes["Send Prepared Package Card"]["parameters"]
        )
    finally:
        db.close()


def test_get_base_resume_pdf_normalizes_windows_backslashes_and_blocks_traversal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    pdf_file = data_dir / "resume_test.pdf"
    compile_markdown_to_ats_pdf("# Test\n## Summary\nBase PDF.", pdf_file)
    outside_pdf = tmp_path / "secret.pdf"
    compile_markdown_to_ats_pdf("# Secret\n## Summary\nOutside.", outside_pdf)

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        cand, _ = _seed_candidate_and_job(db)
        server = LocalAPIServer(
            db_manager=db,
            api_token="test-local-token-at-least-32-chars",
            host="127.0.0.1",
            port=0,
            discovery_config_path=ROOT / "config" / "discovery.yaml",
            scoring_config_path=SCORING_CFG,
            routing_config_path=ROOT / "config" / "model_routing.yaml",
            candidate_profile_path=tmp_path / "missing.yaml",
        )

        # Windows-style relative path stored in SQLite resolves cleanly under data/
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO resumes (
                    id, candidate_id, file_name, file_path, file_sha256,
                    raw_text, is_master, ingested_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, 0, '2026-12-23T00:00:00Z');
                """,
                (
                    "res_win_ok",
                    cand.id,
                    "resume_test.pdf",
                    r"data\resume_test.pdf",
                    "0" * 64,
                    "Base PDF.",
                ),
            )
        pdf_bytes, filename = server.get_base_resume_pdf_bytes(cand.id)
        assert filename == "resume_test.pdf"
        assert pdf_bytes.startswith(b"%PDF-1.4")

        # Windows-style traversal path escaping data/ must still be rejected
        with db.transaction() as conn:
            conn.execute(
                "UPDATE resumes SET file_path = ? WHERE id = 'res_win_ok';",
                (r"data\..\secret.pdf",),
            )
        with pytest.raises(ValueError, match="Blocked base resume path outside data/"):
            server.get_base_resume_pdf_bytes(cand.id)
    finally:
        db.close()


def test_base_resume_always_used_as_primary_and_only_alternative_tailored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    base_pdf_path = data_dir / "Base Candidate Resume.pdf"
    compile_markdown_to_ats_pdf(
        "# Base Candidate\n## Summary\nUnmodified base primary resume.",
        base_pdf_path,
    )
    expected_base_bytes = base_pdf_path.read_bytes()

    sent_payloads: list[tuple[str, bytes]] = []

    def tg_mock(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/sendDocument"):
            sent_payloads.append((request.url.path, request.content))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 101}})
        return httpx.Response(200, json={"ok": True, "result": []})

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        cand, job = _seed_candidate_and_job(db)
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO resumes (
                    id, candidate_id, file_name, file_path, file_sha256,
                    raw_text, is_master, ingested_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, 0, '2026-12-23T00:00:00Z');
                """,
                (
                    "res_base_primary",
                    cand.id,
                    base_pdf_path.name,
                    f"data/{base_pdf_path.name}",
                    "1" * 64,
                    "Unmodified base primary resume.",
                ),
            )

        out_dir = tmp_path / "packages"
        cand_repo = CandidateRepository(db)
        job_repo = JobRepository(db)
        pkg_repo = ResumePackageRepository(db)
        scoring_config = load_scoring_config(SCORING_CFG)
        taxonomy = SkillTaxonomy.from_scoring_config(scoring_config)
        tailor = ResumeTailor(scoring_config, taxonomy)
        builder = ApplicationPackageBuilder(cand_repo, job_repo, pkg_repo, tailor)

        pkg_res = builder.prepare_package(
            job,
            cand,
            use_ai=False,
            dry_run=False,
            output_dir=out_dir,
        )
        assert pkg_res.package_id is not None
        assert pkg_res.primary_draft.model_run_id is None
        assert pkg_res.primary_draft.positioning_focus.startswith("Base Primary Resume")
        assert pkg_res.alternative_draft.positioning_type == "alternative"
        assert (
            pkg_res.alternative_draft.positioning_focus
            == tailor.select_positioning_angles(job, cand, None)[0]
        )
        primary_exported = next(p for p in pkg_res.exported_files if p.name == "resume_primary.pdf")
        assert primary_exported.read_bytes() == expected_base_bytes

        server = LocalAPIServer(
            db_manager=db,
            api_token="test-local-token-at-least-32-chars",
            host="127.0.0.1",
            port=0,
            discovery_config_path=ROOT / "config" / "discovery.yaml",
            scoring_config_path=SCORING_CFG,
            routing_config_path=ROOT / "config" / "model_routing.yaml",
            candidate_profile_path=tmp_path / "missing.yaml",
            telegram_bot_token="123456789:AAFakeTelegramBotTokenForUnitTesting12345",
            telegram_chat_id="111",
            telegram_http_transport=httpx.MockTransport(tg_mock),
        )

        # GET primary returns exact unmodified base PDF; GET alternative returns tailored PDF
        p_bytes, p_name = server.get_package_pdf_bytes(
            pkg_res.package_id, "primary", output_dir=str(out_dir)
        )
        assert p_name == base_pdf_path.name
        assert p_bytes == expected_base_bytes

        a_bytes, a_name = server.get_package_pdf_bytes(
            pkg_res.package_id, "alternative", output_dir=str(out_dir)
        )
        assert a_name == f"{pkg_res.package_id}_alternative.pdf"
        assert a_bytes.startswith(b"%PDF-1.4")
        assert a_bytes != expected_base_bytes

        # Telegram send for primary sends the exact base PDF filename and bytes
        st_tg, tg_res = server.dispatch(
            "POST",
            f"/packages/{pkg_res.package_id}/send-telegram-pdf",
            {},
            {"resume_choice": "primary", "output_dir": str(out_dir)},
        )
        assert st_tg == 200
        assert tg_res["sent"] is True
        assert tg_res["filename"] == base_pdf_path.name
        assert sent_payloads
        assert expected_base_bytes in sent_payloads[0][1]
    finally:
        db.close()
