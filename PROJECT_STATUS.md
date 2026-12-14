# PROJECT_STATUS.md

**Project:** Job Search Automation (Version 3.0 + Version 3.1 Addendum)  
**Last Updated:** 2026-12-14  
**Current Phase:** Phase 2 (Real Job Discovery) Complete (`main` @ `65f4610229f66b1bc17c93c972d9def8bebf157b`); ready for Phase 3 (Job Matching & Ranking)

---

## 1. Repository & Git Baseline

- **Baseline Setup Commit (`main` / `origin/main`):** `0f7016c71ba8350546f96f703a02ad29100420e3` (`chore(repo): configure repository setup, agent rules and specialists`)
- **Initial Commit (`main`):** `2b916c2e22532366943b840a42ec6c9705a6782a`
- **Active Branch:** `main` (Phase 2 `feature/job-discovery` integrated at `65f4610229f66b1bc17c93c972d9def8bebf157b`)
- **GitHub Remote:** `origin` -> `https://github.com/abrayz/job-hunt-automated.git` (private)
- **Local Handover Files:** `Handover 3.0.txt` and `Handover 3.1.txt` are preserved untouched locally and excluded via `.gitignore` (`Handover *.txt`).

---

## 2. Environment & Tooling Status

- **Python Runtime:** Python `3.15.3` installed; project `.venv` created with editable install (`pyproject.toml` + `pydantic`, `pyyaml`, `httpx`, `python-dotenv`, `pypdf`, `pytest`, `ruff`).
- **n8n Orchestration:** `n8n` `2.50.8` installed globally via npm (`sqlite3` native addon `node_sqlite3.node` built and `n8n audit` verified exiting `0`).
  - **Operational Note:** `n8n` 2.x excludes `n8n-nodes-base.executeCommand` by default, confirming that Python HTTP endpoints (rather than shell execution nodes) should be used when wiring n8n workflows to the Python engine.
- **SQLite Database:** Local database initialized at `data/job_hunt.db` via `scripts/init_foundation.py` with migration `0001` applied (`data/` remains gitignored).
- **Candidate Resume:** Local resume PDF placed in `data/` (gitignored; never committed).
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
  - 8 test modules, `63 passed` via `.\.venv\Scripts\pytest -v` (25 foundation + 38 Phase 2 discovery/normalisation/dedup tests using mocked HTTP and in-memory SQLite)
  - `.\.venv\Scripts\ruff check src tests scripts`: `All checks passed!`
- **Phase 2 Deliverables (`feature/job-discovery` merged at `65f4610229f66b1bc17c93c972d9def8bebf157b`):**
  - `config/discovery.yaml`: India DevOps/Cloud/Platform/SRE role, consultancy, location, and freshness configuration plus curated live-verified public ATS/API sources (`himalayas`, `remotive`, `greenhouse`, `lever`, `ashby`, `smartrecruiters`, and `workable` template).
  - `src/discovery/`: `JobSourceAdapter`, `RawJobListing`, `DiscoverySourceError`, and 7 adapters (`GreenhouseAdapter`, `LeverAdapter`, `AshbyAdapter`, `RemotiveAdapter`, `HimalayasAdapter`, `SmartRecruitersAdapter`, `WorkableAdapter`) with explicit no-bypass abort on HTTP `401`/`403` and `rate_limit` classification on `429`.
  - `src/normalisation/`: Entity-safe HTML stripping, `http`/`https` `source_url` validation, Indian city alias canonicalization (`Bangalore` -> `Bengaluru`, `Gurgaon`/`Noida` -> `Delhi NCR`), `WorkMode` inference, experience & salary-context-guarded INR LPA extraction, deterministic skill extraction, and role/consultancy/India-eligibility/freshness pre-filters.
  - `src/deduplication/` & `src/database/repositories/jobs.py`: SHA-256 `dedup_key` generation, `JobRepository` retaining full `job_sources` provenance and distinguishing `new`, `duplicate_source_added`, and `refreshed` listings.
  - `src/ingestion/pipeline.py` & `scripts/run_discovery.py`: `DiscoveryPipeline` with per-source/per-listing isolation and CLI (`--dry-run` verified; live run persisted `56` deduplicated India vacancies across `41` companies and `59` `job_sources` rows into gitignored `data/job_hunt.db` with `0` source errors).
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

1. Push `main` to `origin/main` when approved, and settle workflow weights / Gemini billing tier decisions (`TR-008`).
2. Begin **Phase 3 (Job Matching & Ranking on `feature/job-matching`)** using `matching-specialist` in an isolated worktree outside OneDrive against `JobRepository.list_active_jobs()` and `NormalizedJob`.
