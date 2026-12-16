# TECHNICAL_RECOMMENDATIONS.md

**Project:** Job Search Automation (Version 3.0 + Version 3.1 Addendum)  
**Register Initialized:** 2026-12-09  
**Latest Sync:** 2026-12-16 (`main` @ `342ca723d3668b023b5934c8cceee645a50b4945`)

---

## 1. Purpose and Continuous Maintenance Rules

This document is the persistent engineering register for pending technical recommendations, unresolved findings, architectural improvements, and model-routing decisions awaiting evaluation, approval, or implementation.

### Document Separation
- **`PROJECT_STATUS.md`** records **implemented functionality**, completed work, current operational state, and verified test results.
- **`TECHNICAL_RECOMMENDATIONS.md`** records **proposed, under-review, approved-but-unimplemented, and deferred recommendations**. Do not duplicate implemented work between these two documents.

### Valid Recommendation Statuses
- `Proposed`: Identified and documented, awaiting evaluation or prioritization.
- `Under Review`: Actively being evaluated or awaiting user decisions/benchmarks.
- `Approved`: Explicitly approved by the user, awaiting implementation.
- `Deferred`: Intentionally postponed (preserve rationale and context for future revisits).
- `Rejected`: Reviewed and declined (retain briefly with decision rationale if helpful, or archive).
- `Implemented`: Completed, verified, and transferred to `PROJECT_STATUS.md` — remove from the pending register once confirmed in `PROJECT_STATUS.md`.

### Continuous Maintenance Rules
1. **No implicit implementation:** Documenting a recommendation here does **not** grant permission to implement it. Wait for explicit human approval before implementing changes outside the approved phase plan.
2. **Consult before proposing:** Future agent sessions and code reviews must inspect this register before proposing duplicate recommendations or repeating prior investigations.
3. **Mandatory baseline commit:** Every new entry must record the exact Git commit hash (and commit date) against which the finding was observed, or explicitly state `Baseline commit: Not verified`. Never substitute a later `HEAD` commit as the original baseline.
4. **Update rather than duplicate:** When new findings refine an existing entry, update that entry in place using its stable `TR-###` ID.
5. **Cleanup on implementation:** Before adding or updating entries, verify against actual code, Git history, and `PROJECT_STATUS.md`. When an entry is implemented, verify the actual behavior works, update `PROJECT_STATUS.md`, and remove the completed recommendation from the pending register (for partially implemented items, strip the completed portion and retain only what remains).

---

## 2. Summary Index

| ID | Title | Subsystem / Workflow | Status | Partially Implemented? | Baseline Commit |
|---|---|---|---|---|---|
| `TR-008` | Reassess workflow model assignments, retire preview/outdated IDs, and benchmark candidates | `config/model_routing.yaml`, `.env`, `config/evaluations/devops_india_v1.yaml`, `src/ai/evaluation.py` | `Under Review` | **Yes** | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-011` | Layer deterministic pre-filters, grounding checks, and SQL aggregates ahead of LLMs | Phases 2–8 (`discovery`, `matching`, `resumes`, `feedback`) | `Proposed` | Yes | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-013` | Operationalize isolated specialist Git worktrees and SQLite WAL safety outside OneDrive | Development workflow, `scripts/`, `data/` | `Proposed` | Yes | `0f7016c71ba8350546f96f703a02ad29100420e3` |
| `TR-019` | Persist candidate & package provenance (`candidate_id`, validation/cover-letter run IDs) for `ai_model_runs` | `src/database/migrations/`, `src/matching/`, `src/resumes/`, `src/applications/` | `Proposed` | No | `d2bd13a85aede78d77810ca8fb2ec70e13574154` |

*(Retired & transferred to `PROJECT_STATUS.md` on `342ca723d3668b023b5934c8cceee645a50b4945`: `TR-001`, `TR-002`, `TR-003`, `TR-004`, `TR-005`, `TR-006`, `TR-007`, `TR-012`, `TR-014`; previously retired: `TR-009`, `TR-010`, `TR-015`, `TR-016`, `TR-017`, `TR-018`.)*

---

## 3. Pending Recommendations (`Proposed`)

### TR-011: Layer Deterministic Pre-Filters, Grounding Checks, and SQL Aggregates Ahead of LLMs
- **A. Recommendation identification**
  - **ID:** `TR-011`
  - **Title:** Layer deterministic pre-filters, grounding checks, and SQL aggregates ahead of LLMs
  - **Subsystem / Workflow:** Phases 2–8 Workflows (`discovery`, `matching`, `resumes`, `feedback`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - Evaluating all six AI workflows highlighted substantial reliability and cost risks if raw untrusted inputs or unverified claims go straight to LLMs without deterministic guardrails: (1) noisy/expired listings wasting classification tokens, (2) skill hallucinations or prompt-injection payloads during extraction, (3) inflated proficiency (`limited_exposure` treated as `production`) during matching/tailoring, (4) ungrounded numbers/dates in tailored resumes, and (5) small-sample hallucinated trends in feedback analysis.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / References:** `src/core/contracts.py` (`SkillProficiency`, `NormalizedJob`, `JobEvaluationResult`, `ResumePackage`); `src/database/migrations/sql/0001_initial_schema.sql` (`resume_facts`, `job_skill_matches`, `application_feedback`); `Handover 3.0.txt` Section 5.3 & 10.
- **D. Proposed improvement**
  - Enforce deterministic stages around each LLM workflow:
    - *Feedback Analysis (Phase 8 remaining):* Compute exact descriptive SQL metrics first (keeping candidate preference, candidate decision, and employer outcome strictly separate) and verify cited figures in LLM recommendations.
- **E. Expected benefits**
  - Higher factual integrity and grounded feedback recommendations.
  - Fewer unnecessary LLM tokens and higher repeatability across runs.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low-to-moderate (Phase 8 `feedback_analysis`).
- **G. Status:** `Proposed` *(Partially implemented: Phases 2, 3, and 5 deterministic filters, grounding checks, and factual validators are complete on `main`; remaining pending: `feedback_analysis` descriptive SQL aggregates ahead of LLM recommendations in Phase 8.)*

---

### TR-013: Operationalize Isolated Specialist Git Worktrees and SQLite WAL Safety Outside OneDrive
- **A. Recommendation identification**
  - **ID:** `TR-013`
  - **Title:** Operationalize isolated specialist Git worktrees and SQLite WAL safety outside OneDrive
  - **Subsystem / Workflow:** Development Tooling & Local Data Safety (`AGENTS.md`, `scripts/`, `data/`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - The primary repository clone resides inside `OneDrive` (`c:\Users\abrre\OneDrive\Documents\JobHunt_automated\job-hunt-automated`). While policy documentation and external worktrees under `%USERPROFILE%\.worktrees\job-hunt-automated\` succeeded (partially implemented), running high-write SQLite WAL databases inside a cloud-synced OneDrive folder risks sync-lock contention (`-wal`/`-shm` file locks) without a helper script or optional non-OneDrive `DATABASE_URL` path.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `0f7016c71ba8350546f96f703a02ad29100420e3` (2026-12-09 18:56:54 +0530; OneDrive path originally observed at `2b916c2e22532366943b840a42ec6c9705a6782a`)
  - **Files / References:** `AGENTS.md` (Section 5); `PROJECT_STATUS.md` (Section 4); `src/database/connection.py` (`PRAGMA journal_mode = WAL;`)
- **D. Proposed improvement**
  - Provide a small helper script (e.g., `scripts/worktree.ps1`) to create/clean specialist worktrees consistently under `%USERPROFILE%\.worktrees\job-hunt-automated\<branch>` outside OneDrive, and optionally configure `DATABASE_URL` in local `.env` to point to a non-OneDrive local app-data path if concurrent database writes occur.
- **E. Expected benefits**
  - Prevents OneDrive file-locking errors during parallel specialist development and SQLite WAL writes.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low.
- **G. Status:** `Proposed` *(Partially implemented: policy documented in `AGENTS.md` and external worktrees used across Phases 2–7; standardized worktree helper and optional non-OneDrive DB path remain outstanding.)*

---

### TR-019: Persist Candidate and Package Provenance (`candidate_id`, Validation/Cover-Letter Run IDs) for `ai_model_runs`
- **A. Recommendation identification**
  - **ID:** `TR-019`
  - **Title:** Persist candidate and package provenance (`candidate_id`, validation/cover-letter run IDs) for `ai_model_runs`
  - **Subsystem / Workflow:** Database Schema & Lineage (`src/database/migrations/`, `src/matching/`, `src/resumes/`, `src/applications/`)
  - **Date identified:** 2026-12-15
- **B. Original finding**
  - During the Phase 6 QA audit of `ApplicationRepository.get_application_lineage()`, `ai_model_runs` lacked a `candidate_id` column in `0001_initial_schema.sql`, and callers such as `validate_resume_with_ai()`, `generate_cover_letter()`, and `AIJobAnalyzer.extract_skills()` passed `context={"job_id": job.id}` without persisting dedicated run IDs on `resume_versions`/`application_packages` or backfilling `application_package_id`.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `d2bd13a85aede78d77810ca8fb2ec70e13574154` (2026-12-15 12:11:42 +0530)
  - **Files / Functions:** `src/database/migrations/sql/0001_initial_schema.sql` (`ai_model_runs`, `resume_versions`, `application_packages`); `src/database/repositories/applications.py` (`get_application_lineage`); `src/applications/package_builder.py` (`prepare_package`)
- **D. Proposed improvement**
  - In a future migration (`0003`), add `candidate_id` to `ai_model_runs` and dedicated `validation_model_run_id` / `cover_letter_model_run_id` references (or backfill `application_package_id` upon package save) so every AI call links unambiguously to its candidate and package.
- **E. Expected benefits**
  - Complete candidate-isolated outcome-to-model-run attribution across every AI stage.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low (requires schema migration `0003` + small repository/caller updates).
- **G. Status:** `Proposed`

---

## 4. Recommendations Under Review (`Under Review`)

### TR-008: Reassess Workflow Model Assignments, Retire Preview/Outdated IDs, and Run Candidate Benchmark
- **A. Recommendation identification**
  - **ID:** `TR-008`
  - **Title:** Reassess workflow model assignments, retire preview/outdated IDs, and run candidate benchmark
  - **Subsystem / Workflow:** Model Routing & Evaluation (`config/model_routing.yaml`, `.env`, `config/evaluations/devops_india_v1.yaml`, `src/ai/evaluation.py`, `scripts/run_evaluation.py`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - Auditing the starter `.env` configuration and live APIs revealed deprecated/preview model IDs (`gemini-3-flash-preview`, `deepseek/deepseek-chat`), single-bucket load on `gemini-4-hydrogen`, OpenRouter primary on `resume_validation`, and unbenchmarked candidates across Gemini 4 and OpenRouter.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Completed OpenRouter Benchmark (2026-12-16):** Ran `scripts/run_evaluation.py --live` across all `14` samples (`job_classification`, `skill_extraction`, `job_matching`, `resume_validation`) for `deepseek/deepseek-v4.1-flash-1214`, `deepseek/deepseek-v4.1-flash-1017`, and `qwen/qwen4-35b-a3b` (`$0.007393` actual spend). **`deepseek/deepseek-v4.1-flash-1214`** scored `14/14 (100%)` across all 4 tasks with zero schema errors and was adopted as the Policy B OpenRouter fallback in local `.env`.
- **D. Proposed improvement / Remaining Pending Action Item**
  - **Pending Action Item (Gemini Half):** Once the user's Gemini prepaid Paid Tier identity verification clears, run `scripts/run_evaluation.py --live` across `gemini-3.5-flash-lite`, `gemini-4-hydrogen`, and `gemini-4-neon`, verify live Gemini `responseJsonSchema` + `thinkingConfig` acceptance, and finalize `gemini-4-neon` vs `gemini-4-hydrogen` on Critical tasks (`resume_tailoring`, `resume_validation`).
- **E. Expected benefits**
  - Evidence-based Gemini primary selection per workflow and verified live Gemini schema/thinking behavior.
- **F. Trade-offs and dependencies**
  - **Dependencies:** Completion of Gemini prepaid identity verification on Google Cloud/AI Studio.
- **G. Status:** `Under Review` *(Partially implemented: Policy B, `routing_version: 1.1.0`, priority tiers, and OpenRouter fallback `deepseek/deepseek-v4.1-flash-1214` live benchmark completed; Gemini half remains pending prepaid identity verification.)*

---

## 5. Approved but Unimplemented Recommendations (`Approved`)

_None currently._

---

## 6. Deferred Recommendations (`Deferred`)

_None currently. (`TR-006` OpenRouter `$2.00` budget guardrails, circuit breaker, and alerts were approved by the user and implemented at `342ca723d3668b023b5934c8cceee645a50b4945`.)_

---

## 7. Decisions and Dependencies

| Pending Action / Decision Needed | Details / Impact | Linked Item |
|---|---|---|
| **1. Gemini Prepaid Identity Verification -> Live Benchmark** | User funded Gemini prepaid tier (currently awaiting identity verification). Once active, run `scripts/run_evaluation.py --live` on `gemini-3.5-flash-lite`, `gemini-4-hydrogen`, and `gemini-4-neon` to verify live `responseJsonSchema` + `thinkingConfig` and finalize Critical task primaries. | `TR-008` |
| **2. Bucket C Prioritization (Phase 8)** | Decide when to schedule `TR-011` (`feedback_analysis` SQL aggregates), `TR-013` (`scripts/worktree.ps1` helper), and `TR-019` (`ai_model_runs` provenance migration `0003`). | `TR-011`, `TR-013`, `TR-019` |
