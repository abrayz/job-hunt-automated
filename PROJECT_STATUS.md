# PROJECT_STATUS.md

**Project:** Job Search Automation (Version 3.0 + Version 3.1 Addendum)  
**Last Updated:** 2026-12-09  
**Current Phase:** Phase 1 + Early Phase 4 Foundation Complete (`main`); holding for Phase 2

---

## 1. Repository & Git Baseline

- **Baseline Setup Commit (`main` / `origin/main`):** `0f7016c71ba8350546f96f703a02ad29100420e3` (`chore(repo): configure repository setup, agent rules and specialists`)
- **Initial Commit (`main`):** `2b916c2e22532366943b840a42ec6c9705a6782a`
- **Active Branch:** `main` (integrating `feature/foundation`, holding for Phase 2)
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
  - 6 test modules, `25 passed` via `.\.venv\Scripts\pytest -v` (mocked `httpx.MockTransport`, in-memory SQLite, synthetic generated PDF)
  - `.\.venv\Scripts\ruff check src tests scripts`: `All checks passed!`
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

1. Push `main` to `origin/main` when approved, and finalize task model IDs in local `.env`.
2. Begin **Phase 2 (Job Discovery on `feature/job-discovery`)** and/or **Phase 3 (Matching & Ranking on `feature/job-matching`)** using the specialist agents in isolated worktrees outside OneDrive against the shared contracts and SQLite schema.
