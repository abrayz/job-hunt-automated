# PROJECT_STATUS.md

**Project:** Job Search Automation (Version 3.0 + Version 3.1 Addendum)  
**Last Updated:** 2026-12-23  
**Current Phase:** Phases 1–8 Complete (`main` @ `0f6751700b3c88601340a019c47dedc4fefed18b` + uncommitted Hybrid Review UI & `validator.py` clause-level fix)

---

## 1. Repository & Git Baseline

- **Baseline Setup Commit (`main` / `origin/main`):** `0f7016c71ba8350546f96f703a02ad29100420e3` (`chore(repo): configure repository setup, agent rules and specialists`)
- **Initial Commit (`main`):** `2b916c2e22532366943b840a42ec6c9705a6782a`
- **Active Branch:** `main` (Phases 1–7 + AI Hardening integrated at `342ca723d3668b023b5934c8cceee645a50b4945`)
- **GitHub Remote:** `origin` -> `https://github.com/abrayz/job-hunt-automated.git` (private)
- **Local Handover Files:** `Handover 3.0.txt` and `Handover 3.1.txt` are preserved untouched locally and excluded via `.gitignore` (`Handover *.txt`).

---

## 2. Environment & Tooling Status

- **Python Runtime:** Python `3.15.3` installed; project `.venv` created with editable install (`pyproject.toml` + `pydantic`, `pyyaml`, `httpx`, `python-dotenv`, `pypdf`, `pytest`, `ruff`).
- **n8n Orchestration:** `n8n` `2.50.8` installed globally via npm (`sqlite3` native addon `node_sqlite3.node` built and `n8n audit` verified exiting `0`).
  - **Operational Note:** `n8n` 2.x excludes `n8n-nodes-base.executeCommand` by default, confirming that Python HTTP endpoints (rather than shell execution nodes) should be used when wiring n8n workflows to the Python engine.
- **SQLite Database:** Local database initialized at `data/job_hunt.db` via `scripts/init_foundation.py` with migrations `0001`, `0002`, and `0003` applied (`data/` remains gitignored).
- **Candidate Resume & Profile:** Local resume PDF placed in `data/` and ingested into SQLite (`res_006fa1a1099c`); gitignored `data/candidate_profile.yaml` populated and synced (`default_candidate`). Live expanded discovery populated `153` deduplicated India vacancies across `166` `job_sources` rows and `490` evaluations.
- **Credentials & Model IDs:** Local `.env` created with `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `LOCAL_API_TOKEN`, `TELEGRAM_CHAT_ID`, and `TELEGRAM_BOT_TOKEN` (`.env` confirmed gitignored; launcher preflight verified) and finalized to Policy B model IDs (`job_classification`/`skill_extraction`=`gemini-3.5-flash-lite`, `job_matching`/`resume_validation`/`feedback_analysis`=`gemini-4-hydrogen`, `resume_tailoring`=`gemini-4-neon`; all fallbacks=`deepseek/deepseek-v4.1-flash-1214`). Gemini prepaid Paid Tier identity verification cleared on 2026-12-17 (`TR-008` completed).

---

## 3. Completed Deliverables (`feature/foundation`)

- **Packaging & Configuration:**
  - `pyproject.toml`
  - `config/app.yaml`, `config/model_routing.yaml`, `config/model_registry.yaml`, `config/pricing.yaml`
- **Core Contracts, Config & Security (`src/core/`):**
  - `src/core/config.py`: `.env` loader + `${VAR:default}` YAML expansion
  - `src/core/logging.py`: structured logging + `SecretRedactingFilter`
  - `src/core/contracts.py`: shared enums & Pydantic DTOs (`NormalizedAIResponse`, `ModelRunRecord`, `CandidateProfile`, `NormalizedJob`, `JobEvaluationResult`, `ResumePackage`, `SkillProficiency`, `ApplicationStatus`, etc.)
- **Database & Migrations (`src/database/`):**
  - `src/database/connection.py`: `DatabaseManager` with `PRAGMA foreign_keys = ON`, WAL mode, transactions
  - `src/database/migrations/runner.py` & `src/database/migrations/sql/0001_initial_schema.sql`: 29 canonical tables, indexes, and application approval `CHECK` constraints
  - `src/database/repositories/ai_runs.py` & `src/database/repositories/candidates.py`
- **Model-Agnostic AI Layer (`src/ai/`):**
  - `src/ai/exceptions.py`: recoverable vs non-recoverable error classification
  - `src/ai/providers/`: `LLMProvider` ABC, `GeminiProvider` (header-based `x-goog-api-key`), `OpenRouterProvider`, `ProviderRegistry`
  - `src/ai/pricing.py`: dated/versioned pricing catalog with `unavailable` preservation when usage is missing
  - `src/ai/validation.py`, `src/ai/registry.py`, `src/ai/performance.py`, `src/ai/router.py`
- **Resume Ingestion Helper & CLI:**
  - `src/resumes/ingest.py` (`pypdf` PDF extraction + SQLite storage without printing raw text)
  - `scripts/init_foundation.py`
- **Tests (`tests/unit/`):**
  - 17 test modules, `146 passed` via `.\.venv\Scripts\pytest.exe -q` (25 foundation + 50 discovery/Workday/Adzuna/normalisation/dedup + 13 matching + 19 resume parsing/PII/validation/tailoring/packaging + 8 Phase 6 approval-gate/state-machine/lineage/CLI/circular-import + 7 Phase 6b localhost API/Telegram callback polling/email-alert/recruiter-reply/n8n export + 9 Phase 7 evaluation/governance/rollback + 7 AI hardening Buckets A & B / Pattern 2 / Policy B + 8 Phase 8 `TR-011`/`TR-013`/`TR-019`/`TR-020`–`TR-023`, Hybrid UI, Windows-path/traversal, & base-as-primary tests using mocked HTTP and in-memory/tmp SQLite)
  - `.\.venv\Scripts\ruff.exe check src tests scripts`: `All checks passed!`
- **Phase 2 Deliverables (`feature/job-discovery` merged at `65f4610229f66b1bc17c93c972d9def8bebf157b`):**
  - `config/discovery.yaml`: India DevOps/Cloud/Platform/SRE role, consultancy, location, and freshness configuration plus curated live-verified public ATS/API sources (`himalayas`, `remotive`, `greenhouse`, `lever`, `ashby`, `smartrecruiters`, and `workable` template).
  - `src/discovery/`: `JobSourceAdapter`, `RawJobListing`, `DiscoverySourceError`, and 7 adapters (`GreenhouseAdapter`, `LeverAdapter`, `AshbyAdapter`, `RemotiveAdapter`, `HimalayasAdapter`, `SmartRecruitersAdapter`, `WorkableAdapter`) with explicit no-bypass abort on HTTP `401`/`403` and `rate_limit` classification on `429`.
  - `src/normalisation/`: Entity-safe HTML stripping, `http`/`https` `source_url` validation, Indian city alias canonicalization (`Bangalore` -> `Bengaluru`, `Gurgaon`/`Noida` -> `Delhi NCR`), `WorkMode` inference, experience & salary-context-guarded INR LPA extraction, deterministic skill extraction, and role/consultancy/India-eligibility/freshness pre-filters.
  - `src/deduplication/` & `src/database/repositories/jobs.py`: SHA-256 `dedup_key` generation, `JobRepository` retaining full `job_sources` provenance and distinguishing `new`, `duplicate_source_added`, and `refreshed` listings.
  - `src/ingestion/pipeline.py` & `scripts/run_discovery.py`: `DiscoveryPipeline` with per-source/per-listing isolation and CLI (`--dry-run` verified; live run persisted `56` deduplicated India vacancies across `41` companies and `59` `job_sources` rows into gitignored `data/job_hunt.db` with `0` source errors).
- **Discovery Expansion (`TR-016` merged on `feature/job-discovery` at `f5b6ace325fc389ac23e89d8a6bfe54abb7b0079`):**
  - `src/discovery/workday.py` (`WorkdayAdapter`): SSRF-validated `*.myworkdayjobs.com` host & single-segment `tenant`/`site`, `_sanitize_external_path` traversal/control-char guard, bounded `POST /wday/cxs/{tenant}/{site}/jobs` pagination, relative `postedOn` parsing, India/remote-scoped detail `GET` enrichment with immediate `429`/`401`/`403` abort.
  - `src/discovery/adzuna.py` (`AdzunaIndiaAdapter`): official India search API (`GET /v1/api/jobs/in/search/{page}`), INR-to-LPA formatting, recursive `raw_payload`/error/URL credential scrubbing, `allow_redirects=False`, `.env.example` empty placeholders (`ADZUNA_APP_ID=`, `ADZUNA_APP_KEY=`), and `SecretRedactingFilter` support in `src/core/logging.py`.
  - `src/discovery/base.py`, `src/discovery/greenhouse.py`, `src/ingestion/pipeline.py`, `scripts/run_discovery.py`: shared `_request_json` / `_post_json` with HTTPS redirect enforcement & `InvalidURL` classification, Greenhouse newer-of-`updated_at`-vs-`first_published` freshness fix, `ats_max_age_hours: 336.0` (14-day ATS vs 7-day aggregator window), and graceful `INFO` skip when Adzuna keys are unset.
  - `config/discovery.yaml`: expanded to `75` enabled sources (`72` live-verified non-Adzuna HTTP `200` boards across Himalayas, Remotive, 29 Greenhouse, 7 Lever, 10 Ashby, 6 SmartRecruiters, 14 Workday GCCs + 3 optional Adzuna India queries); live `--dry-run` verified `fetched=9346`, `new_jobs=73`, `duplicate_sources=2`, `source_errors=0`.
- **Phase 3 Deliverables (`feature/job-matching` merged at `b72955b4a00b3c9596df0235d92980e846903b1a`):**
  - `config/scoring.yaml`, `config/prompts/skill_extraction.yaml`, `config/prompts/job_matching.yaml`, `config/candidate_profile.example.yaml`: configurable 7-dimension weights (`30/20/15/10/10/10/5`), proficiency weights, hard-filter gates, 62 canonical DevOps/Cloud/Platform/SRE skills, 16 transferable groups, untrusted JD/metadata XML prompt fences, and PII-free profile template.
  - `src/database/repositories/evaluations.py`: `EvaluationRepository` persisting/querying `job_evaluations`, `job_skill_matches`, and latest-per-job ranked queries with `model_run_id` linkage.
  - `src/matching/`: `config.py`, `taxonomy.py` (non-inflating proficiency classification and JD skill-grounding verification), `filters.py` (deterministic hard blockers, location/relocation/conflict/seniority/experience/compensation/niche gates, parenthetical city parsing, prompt-injection detection), `scoring.py` (reproducible weighted scoring where hard blockers always force `should_apply=False` and structured 6-section explanations), `ai_analyzer.py` (`sanitize_untrusted_jd`, `build_anonymized_candidate_summary`, bounded `score_delta` with `allow_inf_nan=False`, immutable hard-blocker/proficiency invariants), `profile_loader.py`, and `pipeline.py` (`MatchingPipeline` with deterministic ranking and graceful AI fallback).
  - `scripts/run_matching.py`: CLI supporting `--dry-run`, `--profile-yaml`, `--use-ai`, and PII-free ranked summaries.
- **Phase 5 Deliverables (`feature/resume-engine` merged at `bffa5e224af12a238f2945bd580ccc82f14fa66d`):**
  - `config/prompts/{resume_tailoring,alternative_positioning,cover_letter,resume_validation}.yaml`: strict JSON prompt templates enforcing `<untrusted_job_metadata>`, `<untrusted_job_description>`, and `<resume_draft>` XML isolation, `source_fact_ids` citations, zero PII, and non-inflation of `limited_exposure`/`learning` skills.
  - `src/database/repositories/packages.py`: `ResumePackageRepository` storing `resume_versions` (`primary`/`alternative` + `source_facts_json`) and `application_packages` strictly in `approval_status='pending_approval'` (never auto-approving and never touching `applications`).
  - `src/resumes/`: `pii.py` (`redact_contact_pii`/`rehydrate_contact_pii`), `parser.py` (`VerifiedFact` extraction + idempotent `resume_facts` SQLite sync), `validator.py` (`validate_resume_claims`, `validate_cover_letter_claims`, `validate_resume_with_ai` preventing ungrounded metrics, CGPA/`years=` leaks, unverified employers/dates/skills, and proficiency inflation with SDLC-environment guard), `tailor.py` (`ResumeTailor` primary + distinct alternative positioning & cover letters with module-relative prompt loading).
  - `src/applications/package_builder.py` & `scripts/prepare_application.py`: `ApplicationPackageBuilder` + `resolve_safe_package_dir` path-traversal guard and PII-free CLI (`--dry-run` verified against live DB job `job_0f6953445fed`).
- **Phase 6 Core Deliverables (`feature/approval-tracking` merged at `d2bd13a85aede78d77810ca8fb2ec70e13574154`):**
  - `src/core/timestamps.py`: shared `parse_utc_timestamp()` extracted from `src/normalisation/normalizer.py` (re-exported for backwards compatibility; imported cleanly by `src/discovery/{greenhouse,workday}.py` to eliminate circular import).
  - `src/database/repositories/applications.py`: `ApplicationRepository` with atomic transactions, `ApprovalGateError`/`DuplicateApplicationError`/`InvalidStatusTransitionError`, package-and-selected-version validation gates, `reject_package()`, manual-only `record_manual_submission()`, strict state machine (`approved -> submitted -> interview -> offer -> closed`), separated `application_feedback` (`candidate_preference`, `candidate_decision`, `employer_outcome`), and isolated correlation-chain `get_application_lineage()`.
  - `src/applications/approval.py`, `src/applications/tracker.py`, `scripts/approval_queue.py`, `scripts/track_application.py`: `ApprovalQueueService`, `ApplicationTrackerService`, and PII-free operator CLIs loading `.env` before `configure_logging`.
- **Phase 6b Deliverables (`feature/n8n-workflows` merged at `7581a4edfa4ce5cf53758bac1b5ab579eeeaae1f`, completing `TR-010`, `TR-017`, `TR-018`):**
  - `src/api/{__init__.py,auth.py,server.py}` & `scripts/run_api_server.py`: loopback-only `ThreadingHTTPServer` (`127.0.0.1` / `localhost` / `::1` with `AF_INET6`), constant-time Bearer token auth (`hmac.compare_digest`), 1 MiB body limit (`413` + `Connection: close`), `Transfer-Encoding` & non-finite JSON rejection, `_LockedJobRepository` concurrency isolation, and endpoints for discovery, email alerts, matching, approval queue, applications/lineage, recruiter replies, `/ai/performance`, and `/ai/routing`.
  - `src/ingestion/email_alerts.py` & `src/ingestion/__init__.py`: ToS-compliant Gmail alert parser (`EmailAlertPayload`, card-isolated HTML anchor extraction, CRLF/control-char URL filtering) and recruiter-reply classifier/tracker (`RecruiterReplyPayload`, rejection-before-interview/offer precedence, active-submitted-only matching, `[msg:<id>]` idempotency).
  - `workflows/n8n/{01_scheduled_discovery_and_matching,02_gmail_job_alerts_ingestion,03_gmail_recruiter_reply_tracker,04_telegram_human_approval_queue}.json` & `workflows/n8n/README.md`: sanitised n8n 2.x exports using `httpBearerAuth` credentials, V2 `filter` schemas (`options.version: 2`), fail-closed Telegram `chat.id`/`from.id` + `callback_query.data` regex gating, and zero `executeCommand` nodes or hardcoded secrets.
  - `scripts/start_local_orchestration.ps1` *(uncommitted)*: 1-click PowerShell launcher (`-CheckOnly` preflight verified) starting `run_api_server.py` + `n8n` with `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` and `TELEGRAM_CHAT_ID`.
  - **Local Orchestration & Validation Fixes *(uncommitted)*:**
    - `src/resumes/tailor.py` & `config/prompts/{resume_tailoring,alternative_positioning}.yaml`: added `start_date`/`end_date` fact metadata and per-experience-index bullet grouping (`exp_by_exact` -> `exp_by_emp_title` -> `exp_indices_by_emp`) with `seen_rendered_bullets` deduplication so multiple roles at the same employer never duplicate bullets (live verified against `job_392e81f854de` Bosch Group -> `pkg_10d636251679`, `primary=PASS`, `alternative=PASS`, `cover_letter=PASS`, `factual_validation_passed=True`).
    - `src/api/server.py`, `src/core/logging.py`, `.env.example`, `workflows/n8n/04_telegram_human_approval_queue.json`, `workflows/n8n/README.md`: added `POST /telegram/poll-callbacks` (`system_events` `next_offset` persistence + automatic `409 deleteWebhook` recovery + `TELEGRAM_BOT_TOKEN` redaction) and replaced `telegramTrigger` in Workflow 04 with 15s outbound `getUpdates` polling, `answerQuery`, and Telegram confirmation/block replies (100% local behind NAT, zero public tunnels).
    - `src/api/server.py` (`POST /matching/run`) & `workflows/n8n/01_scheduled_discovery_and_matching.json`: enriched `top_matches` with `company_name`, `title`, and `primary_url` and formatted Top 5 shortlisted jobs with apply links in `Send Telegram Digest`.
    - `scripts/run_matching.py`: fixed `--candidate-id` default from `"candidate_default"` to `"default_candidate"`.
  - `.env.example` & `src/core/logging.py`: added `LOCAL_API_HOST`, `LOCAL_API_PORT`, `LOCAL_API_TOKEN`, `TELEGRAM_CHAT_ID` placeholders and `LOCAL_API_TOKEN` redaction in `SecretRedactingFilter`.
- **Phase 7 Deliverables (`feature/ai-routing` merged at `8ae5a7dd47216973703bd40d4ecdc97b8c1ca2b0`):**
  - `config/evaluations/devops_india_v1.yaml`: zero-PII synthetic India DevOps/Cloud/Platform/SRE benchmark dataset (`dataset_version: "1.0.0"`, `14` samples across `job_classification`, `skill_extraction`, `job_matching`, and `resume_validation`).
  - `src/ai/evaluation.py` & `src/ai/__init__.py`: `EvaluationHarness`, deterministic per-task evaluators, prompt-injection defense checks, and honest `None` preservation for unavailable token/cost/technical-failure metrics.
  - `src/ai/governance.py` & extended `src/database/repositories/ai_runs.py`: `RoutingGovernanceService`, atomic baseline snapshot + proposal approval/rejection (`pending_approval` -> `approved`/`rejected`), technical-failure inflation guard (`cand_scored >= baseline_scored`), `system_events` audit entries, and `rollback_routing_version` restoring versioned `config_json` metadata.
  - `scripts/run_evaluation.py` & `scripts/manage_routing.py`: offline-by-default evaluation CLI (requires explicit `--live` to call external APIs; `--dry-run` verified) and routing management CLI (`proposals`, `history`, `approve`, `reject`, `rollback`).
- **AI Hardening Sprint Deliverables (`feature/ai-routing` merged at `342ca723d3668b023b5934c8cceee645a50b4945`, retiring `TR-001`–`TR-007`, `TR-012`, `TR-014`):**
  - `src/ai/exceptions.py`: added `CreditDepletedError` (HTTP `402` and `403` spending-cap checked before `"api key"`), `BudgetExceededError`, and `retry_same_provider=False, failover_eligible=True` for immediate failover on quota/budget exhaustion.
  - `src/ai/providers/schema_utils.py`, `src/ai/providers/gemini.py`, `src/ai/providers/openrouter.py`: recursive `$defs`/`$ref` inlining (with cycle protection), Gemini `responseJsonSchema` + `thinkingConfig`, OpenRouter `json_schema` + `reasoning` (`effort`/`max_tokens`), safe `ensure_reasoning_max_tokens()` headroom, non-JSON HTTP `200` handling, and `OpenRouterProvider.get_key_balance()` (`/auth/key`).
  - `src/ai/budget.py`, `src/ai/router.py`, `scripts/run_matching.py`, `scripts/prepare_application.py`: `BudgetGuard` (`$1.85` software stop / `$2.00` hard cap, reasoning-expanded preflight, conservative unpriced fallback, circuit breaker exempting `:free`, deduplicated 50%/75%/90% `system_events` alerts) wired into `TaskRouter` and production CLIs; Pattern 2 `QualityEscalationConfig` selective 1-hop repair/escalation.
  - `src/database/migrations/sql/0002_ai_hardening.sql` & `src/database/repositories/ai_runs.py`: persistent `(task_name, idempotency_key)` cache with TTL + `routing_version` checks, `get_daily_usage_by_provider_model()`, `get_provider_cumulative_spend()`, and `record_system_event()`.
  - `.gitattributes`, `config/model_routing.yaml` (`1.1.0`, Policy B), `config/pricing.yaml` (`1.1.0`), `config/model_registry.yaml` (`1.1.0`): verified Dec 16, 2026 OpenRouter & Gemini Paid Tier rates; controlled live OpenRouter benchmark (`TR-008` OpenRouter half) passed `14/14 (100%)` with `deepseek/deepseek-v4.1-flash-1214` (`$0.007393` total spend across 42 calls); controlled live Gemini Paid Tier verification (`TR-008` Gemini half, 2026-12-17) passed 3-call `responseJsonSchema` + `thinkingConfig` smoke probe (`gemini-3.5-flash-lite`, `gemini-4-hydrogen`, `gemini-4-neon`) and 14-sample `devops_india_v1` benchmark (`gemini-4-hydrogen` = `14/14, 100%, 1.0000 quality, $0.0326`; `gemini-4-neon` = `14/14, 100%, 1.0000 quality, $0.0671`; `gemini-3.5-flash-lite` = `12/14, 85.7%, $0.0065`, `100%` on `skill_extraction` & `resume_validation`).
- **Phase 8 Deliverables (committed & pushed at `0f6751700b3c88601340a019c47dedc4fefed18b`, retiring `TR-011`, `TR-013`, `TR-019`, `TR-020`–`TR-023`):**
  - **`TR-013` (`scripts/worktree.ps1`):** Isolated Git worktree helper (`create` | `list` | `remove`) targeting `%USERPROFILE%\.worktrees\job-hunt-automated\<safe-branch>` outside OneDrive.
  - **`TR-019` (`src/database/migrations/sql/0003_provenance.sql` + lineage):** Added `ai_model_runs.candidate_id`, `resume_versions.validation_model_run_id`, and `application_packages.cover_letter_model_run_id` (validated against `ai_model_runs` in `ResumePackageRepository`), `AIRunRepository.backfill_package_provenance()`, and `candidate_id` propagation across `ModelRunRecord`, `PerformanceTracker`, `ResumeTailor`, `validate_resume_with_ai()`, `ApplicationPackageBuilder`, and `ApplicationRepository.get_application_lineage()`.
  - **`TR-011` (`config/prompts/feedback_analysis.yaml`, `src/applications/feedback.py`, `scripts/run_feedback_analysis.py`, `GET /feedback/summary`):** Descriptive SQL aggregates keeping `candidate_preference`, `candidate_decision`, and `employer_outcome` strictly separate, with `sample_size_warning` (`< 5` employer outcomes) and grounded metric verification for optional AI recommendations.
  - **`TR-021` (`src/resumes/pdf_compiler.py`, `src/applications/package_builder.py`, `POST /packages/{package_id}/send-telegram-pdf`):** Pure-Python single-column ATS-safe PDF 1.4 compiler (locally rehydrating contact headers from gitignored YAML without exposing PII to LLMs; `export_pdf=True` default -> 6 exported artifacts including `resume_primary.pdf` & `resume_alternative.pdf`) plus Telegram `sendDocument` delivery.
  - **`TR-020` (`POST /packages/prepare`, Workflows `01` & `02`):** Bounded auto-package preparation (`max_packages`, `min_score`) skipping already-packaged/applied jobs; chained `Auto Prepare Top Packages` -> `Send Telegram Digest` in Workflow `01` and `If New Alert Jobs` -> `Run Matching After Alert` in Workflow `02`.
  - **`TR-023` & `TR-022` (`POST /applications/{id}/submit`, `POST /telegram/tailor`, `scripts/start_local_orchestration.ps1`, Workflow `04`):** `TELEGRAM_BOT_TOKEN` preflight check/warning, `Send Approved PDF` + inline `[✅ Mark Submitted]` button + `If Mark Submitted` branch in Workflow `04`, SSRF-guarded public HTTPS / pasted-JD `/telegram/tailor` endpoint, and optional `include_commands` on `POST /telegram/poll-callbacks`.
  - `tests/unit/test_phase8_tr_upgrades.py`: 6 tests verifying all 7 TR upgrades (`pypdf` text extraction, SSRF rejection, metric grounding, migration `0003` lineage, API endpoints, and Hybrid UI / PDF / `/resume` flow).
- **Hybrid Review UI & `validator.py` Clause-Level Fix *(uncommitted)*:**
  - `src/resumes/validator.py`: updated `_has_adjacent_exposure_qualifier()` with preceding exposure/learning phrase detection (`limited exposure to ...`, `additional exposure to ...`) so honest mixed cover-letter sentences pass while direct/conjoined inflation remains blocked.
  - `src/api/ui.py` & `src/api/dashboard.html`: self-contained dark-mode local review console served at `http://127.0.0.1:8787/ui` (Bearer-authenticated via browser `localStorage`, pinned **`View My Primary Resume`** modal button, searchable **Job Recommendations** with 1-click **Prepare Package**, side-by-side **Primary vs. Alternative** embedded PDF previews, Cover Letter & validation report viewer, Approve/Reject/Send-to-Telegram controls, and Feedback Summary tab).
  - `src/api/server.py`: added `GET /ui`, `GET /recommendations`, `POST /packages/prepare-one`, `GET /resumes/base-pdf` (strictly scoped to `data/`), `GET /packages/{id}/pdf/{primary|alternative}`, `POST /telegram/send-base-resume`, and `/resume` / `/primary` command support in `POST /telegram/poll-callbacks`.
  - `workflows/n8n/01_scheduled_discovery_and_matching.json`, `workflows/n8n/04_telegram_human_approval_queue.json`, `workflows/n8n/README.md`: added `Review UI: http://127.0.0.1:8787/ui` links and 2-row inline Telegram keyboard (`Preview Primary` | `Preview Alt` / `Approve (Primary)` | `Approve (Alt)` | `Reject`) wired to `If Preview PDF` -> `Send Preview PDF` -> `Answer Preview Callback`.
- **OCI Always Free Docker Deployment Stack (`505a25b12e2bbb575797a932e7b07618ab47d9bc`):**
  - `.dockerignore`, `Dockerfile` (multi-arch `python:3.12-slim`, UID `1000` `appuser`), `docker-compose.yml` (`network_mode: host` loopback-only `job-hunt-api` + `n8n` with `NODE_OPTIONS=--max-old-space-size=768`, `Asia/Kolkata`, and persistent volumes), and `scripts/backup_sqlite.sh` (atomic `.backup` retaining latest 7 snapshots).
- **Phone-Only Telegram Preview Cards & Tailscale HTTPS Config *(uncommitted)*:**
  - `src/api/server.py` (`POST /packages/prepare`): added `overall_score` and `primary_url` to prepared package items so Workflow `01` pushes complete 2-row inline preview/approval cards right after each digest.
  - `workflows/n8n/01_scheduled_discovery_and_matching.json`: added `If Packages Prepared` -> `Split Prepared Packages` -> `Send Prepared Package Card` (with `📄 Preview Primary` / `📄 Preview Alt` buttons) and conditional `$env.REVIEW_UI_URL`.
  - `workflows/n8n/04_telegram_human_approval_queue.json`: enabled `include_commands: true` and added `If Has Commands` -> `Split Commands` -> `If Authorized Resume Command` (`^/(resume|primary|myresume)$`) -> `Send Base Resume PDF` (`POST /telegram/send-base-resume`) plus conditional `$env.REVIEW_UI_URL`.
  - `.env.example` & `docker-compose.yml`: added optional `REVIEW_UI_URL` and `N8N_EDITOR_BASE_URL` / `WEBHOOK_URL` passthrough for Windows laptop Tailscale `tailscale serve` HTTPS access.
- **OCI VM Live Deployment Fixes *(uncommitted, verified live 2026-12-23)*:**
  - `src/api/server.py` (`get_base_resume_pdf_bytes`): normalized Windows backslashes (`replace("\\", "/")`) before `Path(...).resolve()` while keeping the strict `data/` traversal guard intact so Windows-ingested `resumes.file_path` entries work on Linux containers.
  - `src/api/server.py` (`_poll_telegram_callbacks`): persisted `telegram_poll_offset` to SQLite *before* mutating `self._telegram_offset` in memory so transient DB write failures never silently skip updates.
  - OCI VM `~/job-hunt-automated/data`: repaired UID/GID mismatch (`ubuntu`=`1001` vs container `appuser`=`1000`) via `chown -R 1000:1001`, directories `2775`, files `664`; rebuilt `job-hunt-api` and verified live HTTP `200` on Primary PDF, Alternative PDF, Base Resume PDF, `POST /telegram/send-base-resume`, and Tailscale `/ui`.
- **Base Resume as Permanent Primary (`uncommitted, verified live 2026-12-23`):**
  - `src/applications/package_builder.py`: added `resolve_safe_base_resume_path()` and `use_base_as_primary: bool = True` in `prepare_package()` so when a candidate's base PDF exists inside `data/`, it is used verbatim as Primary (`resume_primary.pdf` copied directly, zero primary AI call) and only Alternative is tailored using the #1 JD positioning angle.
  - `src/api/server.py` (`get_base_resume_pdf_bytes`, `get_package_pdf_bytes`, `_send_telegram_pdf`): reused `resolve_safe_base_resume_path()` and served/sent the unmodified base PDF for `primary` across all existing and new packages (verified live `177358B` matching the base PDF in `data/`).
  - `src/api/dashboard.html`: updated review pane labels to `Primary Resume (Base — Default)` and `Role-Tailored Alternative (...)`.
- **OCI Live Tailscale & Packaging Fixes *(uncommitted)*:**
  - `pyproject.toml` (`[tool.setuptools.package-data]` `"*" = ["*.html"]`) & `src/api/ui.py` (fallback path `/app/src/api/dashboard.html`): ensured `dashboard.html` is packaged in non-editable Docker installs (fixed `500 FileNotFoundError` on `/ui`).
  - `src/api/server.py`: added `GET /` -> `302 Found` redirect to `/ui` so bare Tailscale hostname opens the Review Console cleanly instead of returning `401`.
  - `docker-compose.yml`: added `N8N_PROXY_HOPS=1` so n8n trusts `tailscale serve`'s `X-Forwarded-For` header cleanly.
- **Persistent Project Memory & Automated Documentation Lifecycle:**
  - `TECHNICAL_RECOMMENDATIONS.md`: Engineering recommendation and decision register (`0` pending items — all `TR-001` through `TR-023` implemented, verified, and transferred to `PROJECT_STATUS.md`).
  - `AGENTS.md` (Section 6) & `.agents/agents/*.md`: Mandatory pre-work review, approval boundary for pending/deferred items, Lead Architect shared-doc ownership, and specialist completion report item #8.
  - `.agents/skills/project-lifecycle/SKILL.md`: Reusable start/completion, baseline-commit tracking, partial-implementation, and verification skill.
  - `.agents/hooks.json` & `.agents/hooks/doc_lifecycle_hook.py`: Native Antigravity `SessionStart`, `PreInvocation` (debounced), and `Stop` (anti-loop) hooks distinguishing application-code changes from documentation-only changes.
  - `.githooks/pre-commit` & `.githooks/check_docs_precommit.py`: Warning-only Git pre-commit check (activated locally via `git config core.hooksPath .githooks`).

---

## 4. Worktree Isolation Verification

- **Status:** Passed (2026-12-09) — verified outside OneDrive (`%TEMP%\job-hunt-worktree-test`).
- **Operational Note:** Keep specialist worktrees outside OneDrive (e.g., `%USERPROFILE%\.worktrees\job-hunt-automated\<branch>`).

---

## 5. Recommended Next Implementation Task

1. Restart `.\scripts\start_local_orchestration.ps1` (to pick up the new `/ui` endpoints and `validator.py` fix), open `http://127.0.0.1:8787/ui`, paste `LOCAL_API_TOKEN` from `.env`, and review your `41` shortlisted jobs and side-by-side Primary/Alternative PDFs (plus `View My Primary Resume` anytime).
2. Re-import updated Workflows `01` & `04` in n8n (`http://localhost:5678`) to enable Telegram `Preview Primary` / `Preview Alt` buttons and the `Review UI` link.
3. Confirm when ready to `git commit` and `git push origin main` the Hybrid UI + `validator.py` fix batch.
