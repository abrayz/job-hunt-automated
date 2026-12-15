# PROJECT_STATUS.md

**Project:** Job Search Automation (Version 3.0 + Version 3.1 Addendum)  
**Last Updated:** 2026-12-15  
**Current Phase:** Phase 6 Core (Approval Queue, Manual Submission Tracking & Lineage) Complete (`main` @ `d2bd13a85aede78d77810ca8fb2ec70e13574154`); Phase 6b (`TR-010`/`TR-017`/`TR-018`) & Phase 7 (Evaluation & Governance) in progress

---

## 1. Repository & Git Baseline

- **Baseline Setup Commit (`main` / `origin/main`):** `0f7016c71ba8350546f96f703a02ad29100420e3` (`chore(repo): configure repository setup, agent rules and specialists`)
- **Initial Commit (`main`):** `2b916c2e22532366943b840a42ec6c9705a6782a`
- **Active Branch:** `main` (Phase 6 Core `feature/approval-tracking` integrated at `d2bd13a85aede78d77810ca8fb2ec70e13574154`)
- **GitHub Remote:** `origin` -> `https://github.com/abrayz/job-hunt-automated.git` (private)
- **Local Handover Files:** `Handover 3.0.txt` and `Handover 3.1.txt` are preserved untouched locally and excluded via `.gitignore` (`Handover *.txt`).

---

## 2. Environment & Tooling Status

- **Python Runtime:** Python `3.15.3` installed; project `.venv` created with editable install (`pyproject.toml` + `pydantic`, `pyyaml`, `httpx`, `python-dotenv`, `pypdf`, `pytest`, `ruff`).
- **n8n Orchestration:** `n8n` `2.50.8` installed globally via npm (`sqlite3` native addon `node_sqlite3.node` built and `n8n audit` verified exiting `0`).
  - **Operational Note:** `n8n` 2.x excludes `n8n-nodes-base.executeCommand` by default, confirming that Python HTTP endpoints (rather than shell execution nodes) should be used when wiring n8n workflows to the Python engine.
- **SQLite Database:** Local database initialized at `data/job_hunt.db` via `scripts/init_foundation.py` with migration `0001` applied (`data/` remains gitignored).
- **Candidate Resume & Profile:** Local resume PDF placed in `data/` and ingested into SQLite (`res_006fa1a1099c`); gitignored `data/candidate_profile.yaml` populated and synced (`default_candidate`). Live expanded discovery populated `128` active India vacancies (`38` recommended across top boards including TD SYNNEX, Nexcess, Hivex, NTT DATA, Okta, Rubrik, and Zscaler; `87` hard-blocked).
- **Credentials & Model IDs:** Local `.env` created with `GEMINI_API_KEY` and `OPENROUTER_API_KEY` (live `/models` checks returned HTTP `200`; `.env` confirmed gitignored). Task model IDs pending selection in `.env`.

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
  - 13 test modules, `113 passed` via `.\.venv\Scripts\pytest -v` (25 foundation + 50 discovery/Workday/Adzuna/normalisation/dedup + 13 matching + 17 resume parsing/PII/validation/tailoring/packaging + 8 Phase 6 approval-gate/state-machine/lineage/CLI/circular-import tests using mocked HTTP and in-memory/tmp SQLite)
  - `.\.venv\Scripts\ruff check src tests scripts`: `All checks passed!`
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
- **Persistent Project Memory & Automated Documentation Lifecycle:**
  - `TECHNICAL_RECOMMENDATIONS.md`: Engineering recommendation and decision register tracking `Proposed`, `Under Review`, `Approved`, and `Deferred` findings with exact baseline Git commits (`TR-001`–`TR-014`).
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

1. Build **Phase 6b (`TR-010` localhost Python HTTP service, `TR-017` n8n Gmail alert/reply ingestion, `TR-018` Telegram approval notifications on `feature/n8n-workflows`)** and **Phase 7 (Evaluation datasets, cross-model comparison harness & human-approved routing governance on `feature/ai-routing`)** in isolated worktrees.
2. Run controlled live evaluation benchmark (`TR-008`) to finalize `.env` model assignments and enter **Phase 8 (Continuous Improvement)**.
