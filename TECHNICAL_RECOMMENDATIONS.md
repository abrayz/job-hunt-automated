# TECHNICAL_RECOMMENDATIONS.md

**Project:** Job Search Automation (Version 3.0 + Version 3.1 Addendum)  
**Register Initialized:** 2026-12-09  
**Latest Sync:** 2026-12-21 (`main` @ `da5bf4bd3999512ead86d3e0920fc489d7820c29` + uncommitted local orchestration & validation fixes)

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
| `TR-011` | Layer deterministic pre-filters, grounding checks, and SQL aggregates ahead of LLMs | Phases 2–8 (`discovery`, `matching`, `resumes`, `feedback`) | `Proposed` | Yes | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-013` | Operationalize isolated specialist Git worktrees and SQLite WAL safety outside OneDrive | Development workflow, `scripts/`, `data/` | `Proposed` | Yes | `0f7016c71ba8350546f96f703a02ad29100420e3` |
| `TR-019` | Persist candidate & package provenance (`candidate_id`, validation/cover-letter run IDs) for `ai_model_runs` | `src/database/migrations/`, `src/matching/`, `src/resumes/`, `src/applications/` | `Proposed` | No | `d2bd13a85aede78d77810ca8fb2ec70e13574154` |
| `TR-020` | Add bounded auto-package preparation API (`POST /packages/prepare`) and n8n bridge between matching and approval queue | `src/api/server.py`, `src/applications/package_builder.py`, `workflows/n8n/01_*`, `workflows/n8n/02_*` | `Proposed` | No | `da5bf4bd3999512ead86d3e0920fc489d7820c29` |
| `TR-021` | Compile ATS-verified single-column PDFs locally (Typst / `RenderCV`) and deliver PDFs in Telegram approval cards | `src/resumes/`, `src/applications/package_builder.py`, `workflows/n8n/04_*` | `Proposed` | No | `da5bf4bd3999512ead86d3e0920fc489d7820c29` |
| `TR-022` | Add on-demand Telegram job URL / JD submission command (`/tailor`) for instant scoring and package generation | `src/api/server.py`, `src/discovery/`, `workflows/n8n/04_*` | `Proposed` | No | `da5bf4bd3999512ead86d3e0920fc489d7820c29` |
| `TR-023` | Add Telegram `[Mark Submitted]` lifecycle button, `POST /applications/{id}/submit`, and `TELEGRAM_BOT_TOKEN` launcher preflight | `src/api/server.py`, `scripts/start_local_orchestration.ps1`, `workflows/n8n/04_*` | `Proposed` | No | `da5bf4bd3999512ead86d3e0920fc489d7820c29` |

*(Retired & transferred to `PROJECT_STATUS.md`: `TR-008` on 2026-12-17 after live Gemini Paid Tier benchmark completion; `TR-001`, `TR-002`, `TR-003`, `TR-004`, `TR-005`, `TR-006`, `TR-007`, `TR-012`, `TR-014` on `342ca723d3668b023b5934c8cceee645a50b4945`; previously retired: `TR-009`, `TR-010`, `TR-015`, `TR-016`, `TR-017`, `TR-018`.)*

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
- **G. Status:** `Proposed`

---

### TR-020: Add Bounded Auto-Package Preparation API (`POST /packages/prepare`) and n8n Bridge Between Matching and Approval Queue
- **A. Recommendation identification**
  - **ID:** `TR-020`
  - **Title:** Add bounded auto-package preparation API (`POST /packages/prepare`) and n8n bridge between matching and approval queue
  - **Subsystem / Workflow:** Orchestration & Application Packaging (`src/api/server.py`, `src/applications/package_builder.py`, `workflows/n8n/01_scheduled_discovery_and_matching.json`, `workflows/n8n/02_gmail_job_alerts_ingestion.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - End-to-end validation showed that Workflow `01` runs discovery and matching, Workflow `02` ingests Gmail job alerts into SQLite, and Workflow `04` fetches `GET /approval-queue`, but no HTTP endpoint or n8n step automatically triggers `ApplicationPackageBuilder` for top shortlisted jobs. Currently `ApplicationPackageBuilder` is only invoked manually via `scripts/prepare_application.py`, and Workflow `02` does not trigger matching after ingesting new Gmail alert jobs.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/api/server.py` (`LocalAPIServer.dispatch`); `src/applications/package_builder.py` (`ApplicationPackageBuilder.prepare_package`); `workflows/n8n/01_scheduled_discovery_and_matching.json`; `workflows/n8n/02_gmail_job_alerts_ingestion.json`
- **D. Proposed improvement**
  - Expose a bounded `POST /packages/prepare` endpoint on `LocalAPIServer` that selects up to `N` un-packaged `should_apply=True` evaluations meeting a configurable `min_score` threshold, skips any job already having a package or application, enforces `BudgetGuard`, prepares validated dual-resume packages in `pending_approval`, and optionally chains from Workflows `01`/`02` directly into Telegram approval-card delivery.
- **E. Expected benefits**
  - Eliminates manual CLI runs between job discovery/matching and receiving reviewable Telegram approval cards.
  - Converts Gmail job alerts (`02`) into scored and packaged candidates automatically while preserving the strict human approval gate.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low-to-moderate.
  - **Dependencies & Costs:** Strict cap `N` per run and existing `BudgetGuard` / daily quota limits prevent runaway LLM spend. Requires explicit user approval before modifying n8n/API workflows.
- **G. Status:** `Proposed`

---

### TR-021: Compile ATS-Verified Single-Column PDFs Locally (Typst / `RenderCV`) and Deliver PDFs in Telegram Approval Cards
- **A. Recommendation identification**
  - **ID:** `TR-021`
  - **Title:** Compile ATS-verified single-column PDFs locally (Typst / `RenderCV`) and deliver PDFs in Telegram approval cards
  - **Subsystem / Workflow:** Resume Export & Telegram Delivery (`src/resumes/`, `src/applications/package_builder.py`, `workflows/n8n/04_telegram_human_approval_queue.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - `ApplicationPackageBuilder._export_local_artifacts()` currently writes only Markdown and plain-text artifacts (`resume_primary.md`, `resume_alternative.md`, `cover_letter.txt`, `application_notes.md`) without contact headers, whereas real Indian ATS portals (Workday, SmartRecruiters, Naukri, Instahyre, Greenhouse, Lever) require uploading clean, ATS-parseable PDFs, and reviewing raw Markdown files from Telegram mobile is cumbersome.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/applications/package_builder.py` (`ApplicationPackageBuilder._export_local_artifacts`, lines 203–220); `src/resumes/pii.py` (`rehydrate_contact_pii`)
- **D. Proposed improvement**
  - Add a deterministic local Typst / `RenderCV` PDF compiler that renders single-column, selectable-text PDFs (`resume_primary.pdf`, `resume_alternative.pdf`) under gitignored `data/packages/<job_id>/` by locally rehydrating contact info from the gitignored candidate profile (keeping PII zero-exposed to cloud LLMs), and attach/send the selected PDF to Telegram via `sendDocument` during approval or card review.
- **E. Expected benefits**
  - Produces portal-ready, ATS-safe PDFs with zero extra manual Word/Google Docs formatting.
  - Improves mobile review ergonomics directly inside Telegram.
- **F. Trade-offs and dependencies**
  - **Complexity:** Moderate.
  - **Dependencies:** Optional Python dependency (`rendercv` / `typst`) + PII-redacted export regression tests. Requires explicit approval.
- **G. Status:** `Proposed`

---

### TR-022: Add On-Demand Telegram Job URL / JD Submission Command (`/tailor`) for Instant Scoring and Package Generation
- **A. Recommendation identification**
  - **ID:** `TR-022`
  - **Title:** Add on-demand Telegram job URL / JD submission command (`/tailor`) for instant scoring and package generation
  - **Subsystem / Workflow:** On-Demand Discovery & Telegram Interface (`src/api/server.py`, `src/discovery/`, `workflows/n8n/04_telegram_human_approval_queue.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - Comparing against Dec 2026 open-source n8n + Telegram job pipelines (`career-ops`, Telegram-LinkedIn agents) highlighted a common UX gap: candidates frequently encounter high-value links manually (Naukri, Instahyre, Wellfound, referrals) between 12-hour schedules and want immediate scoring/tailoring from Telegram. Currently `LocalAPIServer._poll_telegram_callbacks()` filters Telegram `getUpdates` strictly to `allowed_updates: ["callback_query"]`.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/api/server.py` (`LocalAPIServer._poll_telegram_callbacks`); `src/matching/ai_analyzer.py` (`sanitize_untrusted_jd`); `workflows/n8n/04_telegram_human_approval_queue.json`
- **D. Proposed improvement**
  - Extend authorized Telegram polling (strictly sender-checked against `TELEGRAM_CHAT_ID`) to handle `/tailor <url_or_jd_text>` messages: safely fetch public ATS JSON/HTML with SSRF/domain checks (no auth/CAPTCHA bypass) or ingest pasted untrusted JD text via `sanitize_untrusted_jd()`, score the role, prepare a validated dual-resume package, and immediately reply in Telegram with the approval card.
- **E. Expected benefits**
  - Enables 1-message ad-hoc tailoring from mobile or desktop for referrals and Indian portal links without leaving Telegram.
- **F. Trade-offs and dependencies**
  - **Complexity:** Moderate (requires strict SSRF/URL validation and prompt-injection tests for arbitrary user-submitted URLs/JDs). Requires explicit approval.
- **G. Status:** `Proposed`

---

### TR-023: Add Telegram `[Mark Submitted]` Lifecycle Button, `POST /applications/{id}/submit`, and `TELEGRAM_BOT_TOKEN` Launcher Preflight
- **A. Recommendation identification**
  - **ID:** `TR-023`
  - **Title:** Add Telegram `[Mark Submitted]` lifecycle button, `POST /applications/{id}/submit`, and `TELEGRAM_BOT_TOKEN` launcher preflight
  - **Subsystem / Workflow:** Lifecycle Tracking, Local API, & Launcher (`src/api/server.py`, `scripts/start_local_orchestration.ps1`, `workflows/n8n/04_telegram_human_approval_queue.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - End-to-end validation surfaced two friction points: (1) Approving a card in Telegram transitions `applications.status` to `'approved'`, while Workflow `03` (`process_recruiter_reply` in `src/ingestion/email_alerts.py`) intentionally matches only `'submitted'`/`'interview'` applications—requiring a manual PowerShell `scripts/track_application.py submit` call after applying on the portal before recruiter email replies will be matched; (2) `scripts/start_local_orchestration.ps1` (lines 67–82) checks `LOCAL_API_TOKEN` and `TELEGRAM_CHAT_ID` but does not warn when `TELEGRAM_BOT_TOKEN` is unset in `.env`, even though `POST /telegram/poll-callbacks` returns HTTP `503` without it.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/api/server.py` (`LocalAPIServer.dispatch`); `src/ingestion/email_alerts.py` (`process_recruiter_reply`); `scripts/start_local_orchestration.ps1` (lines 67–82); `workflows/n8n/04_telegram_human_approval_queue.json` (`Send Approve Confirmation`)
- **D. Proposed improvement**
  - Add `POST /applications/{id}/submit` delegating to `ApplicationTrackerService.record_manual_submission()`, attach an inline `[✅ Mark Submitted]` button (`mark_submitted:<application_id>`) to Workflow `04`'s approval confirmation card, and add a `TELEGRAM_BOT_TOKEN` check/warning in `scripts/start_local_orchestration.ps1`.
- **E. Expected benefits**
  - Closes the loop between portal application and automated Workflow `03` recruiter reply tracking with one Telegram tap (still 100% manual submission, zero auto-submit).
  - Surfaces missing `TELEGRAM_BOT_TOKEN` immediately at startup before Workflow `04` polls fail with `503`.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low. Requires explicit approval.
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
- **G. Status:** `Proposed`

---

### TR-020: Add Bounded Auto-Package Preparation API (`POST /packages/prepare`) and n8n Bridge Between Matching and Approval Queue
- **A. Recommendation identification**
  - **ID:** `TR-020`
  - **Title:** Add bounded auto-package preparation API (`POST /packages/prepare`) and n8n bridge between matching and approval queue
  - **Subsystem / Workflow:** Orchestration & Application Packaging (`src/api/server.py`, `src/applications/package_builder.py`, `workflows/n8n/01_scheduled_discovery_and_matching.json`, `workflows/n8n/02_gmail_job_alerts_ingestion.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - End-to-end validation showed that Workflow `01` runs discovery and matching, Workflow `02` ingests Gmail job alerts into SQLite, and Workflow `04` fetches `GET /approval-queue`, but no HTTP endpoint or n8n step automatically triggers `ApplicationPackageBuilder` for top shortlisted jobs. Currently `ApplicationPackageBuilder` is only invoked manually via `scripts/prepare_application.py`, and Workflow `02` does not trigger matching after ingesting new Gmail alert jobs.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/api/server.py` (`LocalAPIServer.dispatch`); `src/applications/package_builder.py` (`ApplicationPackageBuilder.prepare_package`); `workflows/n8n/01_scheduled_discovery_and_matching.json`; `workflows/n8n/02_gmail_job_alerts_ingestion.json`
- **D. Proposed improvement**
  - Expose a bounded `POST /packages/prepare` endpoint on `LocalAPIServer` that selects up to `N` un-packaged `should_apply=True` evaluations meeting a configurable `min_score` threshold, skips any job already having a package or application, enforces `BudgetGuard`, prepares validated dual-resume packages in `pending_approval`, and optionally chains from Workflows `01`/`02` directly into Telegram approval-card delivery.
- **E. Expected benefits**
  - Eliminates manual CLI runs between job discovery/matching and receiving reviewable Telegram approval cards.
  - Converts Gmail job alerts (`02`) into scored and packaged candidates automatically while preserving the strict human approval gate.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low-to-moderate.
  - **Dependencies & Costs:** Strict cap `N` per run and existing `BudgetGuard` / daily quota limits prevent runaway LLM spend. Requires explicit user approval before modifying n8n/API workflows.
- **G. Status:** `Proposed`

---

### TR-021: Compile ATS-Verified Single-Column PDFs Locally (Typst / `RenderCV`) and Deliver PDFs in Telegram Approval Cards
- **A. Recommendation identification**
  - **ID:** `TR-021`
  - **Title:** Compile ATS-verified single-column PDFs locally (Typst / `RenderCV`) and deliver PDFs in Telegram approval cards
  - **Subsystem / Workflow:** Resume Export & Telegram Delivery (`src/resumes/`, `src/applications/package_builder.py`, `workflows/n8n/04_telegram_human_approval_queue.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - `ApplicationPackageBuilder._export_local_artifacts()` currently writes only Markdown and plain-text artifacts (`resume_primary.md`, `resume_alternative.md`, `cover_letter.txt`, `application_notes.md`) without contact headers, whereas real Indian ATS portals (Workday, SmartRecruiters, Naukri, Instahyre, Greenhouse, Lever) require uploading clean, ATS-parseable PDFs, and reviewing raw Markdown files from Telegram mobile is cumbersome.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/applications/package_builder.py` (`ApplicationPackageBuilder._export_local_artifacts`, lines 203–220); `src/resumes/pii.py` (`rehydrate_contact_pii`)
- **D. Proposed improvement**
  - Add a deterministic local Typst / `RenderCV` PDF compiler that renders single-column, selectable-text PDFs (`resume_primary.pdf`, `resume_alternative.pdf`) under gitignored `data/packages/<job_id>/` by locally rehydrating contact info from the gitignored candidate profile (keeping PII zero-exposed to cloud LLMs), and attach/send the selected PDF to Telegram via `sendDocument` during approval or card review.
- **E. Expected benefits**
  - Produces portal-ready, ATS-safe PDFs with zero extra manual Word/Google Docs formatting.
  - Improves mobile review ergonomics directly inside Telegram.
- **F. Trade-offs and dependencies**
  - **Complexity:** Moderate.
  - **Dependencies:** Optional Python dependency (`rendercv` / `typst`) + PII-redacted export regression tests. Requires explicit approval.
- **G. Status:** `Proposed`

---

### TR-022: Add On-Demand Telegram Job URL / JD Submission Command (`/tailor`) for Instant Scoring and Package Generation
- **A. Recommendation identification**
  - **ID:** `TR-022`
  - **Title:** Add on-demand Telegram job URL / JD submission command (`/tailor`) for instant scoring and package generation
  - **Subsystem / Workflow:** On-Demand Discovery & Telegram Interface (`src/api/server.py`, `src/discovery/`, `workflows/n8n/04_telegram_human_approval_queue.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - Comparing against Dec 2026 open-source n8n + Telegram job pipelines (`career-ops`, Telegram-LinkedIn agents) highlighted a common UX gap: candidates frequently encounter high-value links manually (Naukri, Instahyre, Wellfound, referrals) between 12-hour schedules and want immediate scoring/tailoring from Telegram. Currently `LocalAPIServer._poll_telegram_callbacks()` filters Telegram `getUpdates` strictly to `allowed_updates: ["callback_query"]`.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/api/server.py` (`LocalAPIServer._poll_telegram_callbacks`); `src/matching/ai_analyzer.py` (`sanitize_untrusted_jd`); `workflows/n8n/04_telegram_human_approval_queue.json`
- **D. Proposed improvement**
  - Extend authorized Telegram polling (strictly sender-checked against `TELEGRAM_CHAT_ID`) to handle `/tailor <url_or_jd_text>` messages: safely fetch public ATS JSON/HTML with SSRF/domain checks (no auth/CAPTCHA bypass) or ingest pasted untrusted JD text via `sanitize_untrusted_jd()`, score the role, prepare a validated dual-resume package, and immediately reply in Telegram with the approval card.
- **E. Expected benefits**
  - Enables 1-message ad-hoc tailoring from mobile or desktop for referrals and Indian portal links without leaving Telegram.
- **F. Trade-offs and dependencies**
  - **Complexity:** Moderate (requires strict SSRF/URL validation and prompt-injection tests for arbitrary user-submitted URLs/JDs). Requires explicit approval.
- **G. Status:** `Proposed`

---

### TR-023: Add Telegram `[Mark Submitted]` Lifecycle Button, `POST /applications/{id}/submit`, and `TELEGRAM_BOT_TOKEN` Launcher Preflight
- **A. Recommendation identification**
  - **ID:** `TR-023`
  - **Title:** Add Telegram `[Mark Submitted]` lifecycle button, `POST /applications/{id}/submit`, and `TELEGRAM_BOT_TOKEN` launcher preflight
  - **Subsystem / Workflow:** Lifecycle Tracking, Local API, & Launcher (`src/api/server.py`, `scripts/start_local_orchestration.ps1`, `workflows/n8n/04_telegram_human_approval_queue.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - End-to-end validation surfaced two friction points: (1) Approving a card in Telegram transitions `applications.status` to `'approved'`, while Workflow `03` (`process_recruiter_reply` in `src/ingestion/email_alerts.py`) intentionally matches only `'submitted'`/`'interview'` applications—requiring a manual PowerShell `scripts/track_application.py submit` call after applying on the portal before recruiter email replies will be matched; (2) `scripts/start_local_orchestration.ps1` (lines 67–82) checks `LOCAL_API_TOKEN` and `TELEGRAM_CHAT_ID` but does not warn when `TELEGRAM_BOT_TOKEN` is unset in `.env`, even though `POST /telegram/poll-callbacks` returns HTTP `503` without it.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/api/server.py` (`LocalAPIServer.dispatch`); `src/ingestion/email_alerts.py` (`process_recruiter_reply`); `scripts/start_local_orchestration.ps1` (lines 67–82); `workflows/n8n/04_telegram_human_approval_queue.json` (`Send Approve Confirmation`)
- **D. Proposed improvement**
  - Add `POST /applications/{id}/submit` delegating to `ApplicationTrackerService.record_manual_submission()`, attach an inline `[✅ Mark Submitted]` button (`mark_submitted:<application_id>`) to Workflow `04`'s approval confirmation card, and add a `TELEGRAM_BOT_TOKEN` check/warning in `scripts/start_local_orchestration.ps1`.
- **E. Expected benefits**
  - Closes the loop between portal application and automated Workflow `03` recruiter reply tracking with one Telegram tap (still 100% manual submission, zero auto-submit).
  - Surfaces missing `TELEGRAM_BOT_TOKEN` immediately at startup before Workflow `04` polls fail with `503`.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low. Requires explicit approval.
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

### TR-020: Add Bounded Auto-Package Preparation API (`POST /packages/prepare`) and n8n Bridge Between Matching and Approval Queue
- **A. Recommendation identification**
  - **ID:** `TR-020`
  - **Title:** Add bounded auto-package preparation API (`POST /packages/prepare`) and n8n bridge between matching and approval queue
  - **Subsystem / Workflow:** Orchestration & Application Packaging (`src/api/server.py`, `src/applications/package_builder.py`, `workflows/n8n/01_scheduled_discovery_and_matching.json`, `workflows/n8n/02_gmail_job_alerts_ingestion.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - End-to-end validation showed that Workflow `01` runs discovery and matching, Workflow `02` ingests Gmail job alerts into SQLite, and Workflow `04` fetches `GET /approval-queue`, but no HTTP endpoint or n8n step automatically triggers `ApplicationPackageBuilder` for top shortlisted jobs. Currently `ApplicationPackageBuilder` is only invoked manually via `scripts/prepare_application.py`, and Workflow `02` does not trigger matching after ingesting new Gmail alert jobs.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/api/server.py` (`LocalAPIServer.dispatch`); `src/applications/package_builder.py` (`ApplicationPackageBuilder.prepare_package`); `workflows/n8n/01_scheduled_discovery_and_matching.json`; `workflows/n8n/02_gmail_job_alerts_ingestion.json`
- **D. Proposed improvement**
  - Expose a bounded `POST /packages/prepare` endpoint on `LocalAPIServer` that selects up to `N` un-packaged `should_apply=True` evaluations meeting a configurable `min_score` threshold, skips any job already having a package or application, enforces `BudgetGuard`, prepares validated dual-resume packages in `pending_approval`, and optionally chains from Workflows `01`/`02` directly into Telegram approval-card delivery.
- **E. Expected benefits**
  - Eliminates manual CLI runs between job discovery/matching and receiving reviewable Telegram approval cards.
  - Converts Gmail job alerts (`02`) into scored and packaged candidates automatically while preserving the strict human approval gate.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low-to-moderate.
  - **Dependencies & Costs:** Strict cap `N` per run and existing `BudgetGuard` / daily quota limits prevent runaway LLM spend. Requires explicit user approval before modifying n8n/API workflows.
- **G. Status:** `Proposed`

---

### TR-021: Compile ATS-Verified Single-Column PDFs Locally (Typst / `RenderCV`) and Deliver PDFs in Telegram Approval Cards
- **A. Recommendation identification**
  - **ID:** `TR-021`
  - **Title:** Compile ATS-verified single-column PDFs locally (Typst / `RenderCV`) and deliver PDFs in Telegram approval cards
  - **Subsystem / Workflow:** Resume Export & Telegram Delivery (`src/resumes/`, `src/applications/package_builder.py`, `workflows/n8n/04_telegram_human_approval_queue.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - `ApplicationPackageBuilder._export_local_artifacts()` currently writes only Markdown and plain-text artifacts (`resume_primary.md`, `resume_alternative.md`, `cover_letter.txt`, `application_notes.md`) without contact headers, whereas real Indian ATS portals (Workday, SmartRecruiters, Naukri, Instahyre, Greenhouse, Lever) require uploading clean, ATS-parseable PDFs, and reviewing raw Markdown files from Telegram mobile is cumbersome.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/applications/package_builder.py` (`ApplicationPackageBuilder._export_local_artifacts`, lines 203–220); `src/resumes/pii.py` (`rehydrate_contact_pii`)
- **D. Proposed improvement**
  - Add a deterministic local Typst / `RenderCV` PDF compiler that renders single-column, selectable-text PDFs (`resume_primary.pdf`, `resume_alternative.pdf`) under gitignored `data/packages/<job_id>/` by locally rehydrating contact info from the gitignored candidate profile (keeping PII zero-exposed to cloud LLMs), and attach/send the selected PDF to Telegram via `sendDocument` during approval or card review.
- **E. Expected benefits**
  - Produces portal-ready, ATS-safe PDFs with zero extra manual Word/Google Docs formatting.
  - Improves mobile review ergonomics directly inside Telegram.
- **F. Trade-offs and dependencies**
  - **Complexity:** Moderate.
  - **Dependencies:** Optional Python dependency (`rendercv` / `typst`) + PII-redacted export regression tests. Requires explicit approval.
- **G. Status:** `Proposed`

---

### TR-022: Add On-Demand Telegram Job URL / JD Submission Command (`/tailor`) for Instant Scoring and Package Generation
- **A. Recommendation identification**
  - **ID:** `TR-022`
  - **Title:** Add on-demand Telegram job URL / JD submission command (`/tailor`) for instant scoring and package generation
  - **Subsystem / Workflow:** On-Demand Discovery & Telegram Interface (`src/api/server.py`, `src/discovery/`, `workflows/n8n/04_telegram_human_approval_queue.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - Comparing against Dec 2026 open-source n8n + Telegram job pipelines (`career-ops`, Telegram-LinkedIn agents) highlighted a common UX gap: candidates frequently encounter high-value links manually (Naukri, Instahyre, Wellfound, referrals) between 12-hour schedules and want immediate scoring/tailoring from Telegram. Currently `LocalAPIServer._poll_telegram_callbacks()` filters Telegram `getUpdates` strictly to `allowed_updates: ["callback_query"]`.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/api/server.py` (`LocalAPIServer._poll_telegram_callbacks`); `src/matching/ai_analyzer.py` (`sanitize_untrusted_jd`); `workflows/n8n/04_telegram_human_approval_queue.json`
- **D. Proposed improvement**
  - Extend authorized Telegram polling (strictly sender-checked against `TELEGRAM_CHAT_ID`) to handle `/tailor <url_or_jd_text>` messages: safely fetch public ATS JSON/HTML with SSRF/domain checks (no auth/CAPTCHA bypass) or ingest pasted untrusted JD text via `sanitize_untrusted_jd()`, score the role, prepare a validated dual-resume package, and immediately reply in Telegram with the approval card.
- **E. Expected benefits**
  - Enables 1-message ad-hoc tailoring from mobile or desktop for referrals and Indian portal links without leaving Telegram.
- **F. Trade-offs and dependencies**
  - **Complexity:** Moderate (requires strict SSRF/URL validation and prompt-injection tests for arbitrary user-submitted URLs/JDs). Requires explicit approval.
- **G. Status:** `Proposed`

---

### TR-023: Add Telegram `[Mark Submitted]` Lifecycle Button, `POST /applications/{id}/submit`, and `TELEGRAM_BOT_TOKEN` Launcher Preflight
- **A. Recommendation identification**
  - **ID:** `TR-023`
  - **Title:** Add Telegram `[Mark Submitted]` lifecycle button, `POST /applications/{id}/submit`, and `TELEGRAM_BOT_TOKEN` launcher preflight
  - **Subsystem / Workflow:** Lifecycle Tracking, Local API, & Launcher (`src/api/server.py`, `scripts/start_local_orchestration.ps1`, `workflows/n8n/04_telegram_human_approval_queue.json`)
  - **Date identified:** 2026-12-21
- **B. Original finding**
  - End-to-end validation surfaced two friction points: (1) Approving a card in Telegram transitions `applications.status` to `'approved'`, while Workflow `03` (`process_recruiter_reply` in `src/ingestion/email_alerts.py`) intentionally matches only `'submitted'`/`'interview'` applications—requiring a manual PowerShell `scripts/track_application.py submit` call after applying on the portal before recruiter email replies will be matched; (2) `scripts/start_local_orchestration.ps1` (lines 67–82) checks `LOCAL_API_TOKEN` and `TELEGRAM_CHAT_ID` but does not warn when `TELEGRAM_BOT_TOKEN` is unset in `.env`, even though `POST /telegram/poll-callbacks` returns HTTP `503` without it.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `da5bf4bd3999512ead86d3e0920fc489d7820c29` (2026-12-16 20:47:39 +0530; inspected with uncommitted Dec 17 working-tree updates on 2026-12-21)
  - **Files / Functions:** `src/api/server.py` (`LocalAPIServer.dispatch`); `src/ingestion/email_alerts.py` (`process_recruiter_reply`); `scripts/start_local_orchestration.ps1` (lines 67–82); `workflows/n8n/04_telegram_human_approval_queue.json` (`Send Approve Confirmation`)
- **D. Proposed improvement**
  - Add `POST /applications/{id}/submit` delegating to `ApplicationTrackerService.record_manual_submission()`, attach an inline `[✅ Mark Submitted]` button (`mark_submitted:<application_id>`) to Workflow `04`'s approval confirmation card, and add a `TELEGRAM_BOT_TOKEN` check/warning in `scripts/start_local_orchestration.ps1`.
- **E. Expected benefits**
  - Closes the loop between portal application and automated Workflow `03` recruiter reply tracking with one Telegram tap (still 100% manual submission, zero auto-submit).
  - Surfaces missing `TELEGRAM_BOT_TOKEN` immediately at startup before Workflow `04` polls fail with `503`.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low. Requires explicit approval.
- **G. Status:** `Proposed`

---

## 4. Recommendations Under Review (`Under Review`)

_None currently. (`TR-008` was retired on 2026-12-17 after Gemini Paid Tier identity verification cleared, live Gemini `responseJsonSchema` + `thinkingConfig` probes and 14-sample benchmarks passed, and the Policy B `.env` stack with `RESUME_WRITING_MODEL=gemini-4-neon` was finalized in `PROJECT_STATUS.md`.)_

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
| **1. Bucket C Prioritization (Phase 8)** | Decide when to schedule `TR-011` (`feedback_analysis` SQL aggregates), `TR-013` (`scripts/worktree.ps1` helper), and `TR-019` (`ai_model_runs` provenance migration `0003`). | `TR-011`, `TR-013`, `TR-019` |
| **2. Automation & UX Upgrades (As of Dec 21, 2026)** | Decide which of `TR-020` (auto-package API/n8n bridge), `TR-021` (local `RenderCV`/Typst PDFs + Telegram delivery), `TR-022` (Telegram `/tailor` command), and `TR-023` (Telegram `[Mark Submitted]` button + `TELEGRAM_BOT_TOKEN` preflight) to approve for implementation. | `TR-020`, `TR-021`, `TR-022`, `TR-023` |
