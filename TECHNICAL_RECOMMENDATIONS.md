# TECHNICAL_RECOMMENDATIONS.md

**Project:** Job Search Automation (Version 3.0 + Version 3.1 Addendum)  
**Register Initialized:** 2026-12-09  
**Audit Repository HEAD:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (`main`)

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
| `TR-001` | Classify HTTP `402` (and `403` budget cap) for immediate provider failover | `src/ai/exceptions.py`, `src/ai/router.py` | `Proposed` | No | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-002` | Skip same-provider retry backoff on `QuotaExhaustedError` | `src/ai/router.py` | `Proposed` | No | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-003` | Bounded quality fallback and malformed-JSON repair escalation | `src/ai/router.py`, `config/model_routing.yaml` | `Under Review` | No | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-004` | Enforce provider-level strict `json_schema` structured outputs | `src/ai/providers/gemini.py`, `src/ai/providers/openrouter.py` | `Proposed` | No | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-005` | Add explicit thinking/reasoning token budget controls | `src/ai/providers/`, `config/model_routing.yaml` | `Proposed` | No | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-006` | Application-level OpenRouter `$2.00` budget guardrails, circuit breaker, and alerts | `src/ai/router.py`, `src/ai/pricing.py`, `src/ai/performance.py` | `Deferred` | Yes | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-007` | Persist `TaskRouter` idempotency keys in SQLite across restarts | `src/ai/router.py`, `src/database/` | `Proposed` | Yes | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-008` | Reassess workflow model assignments, retire preview/outdated IDs, and benchmark candidates | `config/model_routing.yaml`, `.env`, `tests/evaluation/` | `Under Review` | No | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-009` | Deterministic candidate PII anonymization before external/free-tier LLM calls | `src/resumes/`, `src/matching/`, `src/ai/` | `Proposed` | Yes | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-010` | Expose lightweight localhost Python HTTP service for n8n 2.x orchestration | `src/api/`, `workflows/n8n/` | `Proposed` | No | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-011` | Layer deterministic pre-filters, grounding checks, and SQL aggregates ahead of LLMs | Phases 2–6 (`discovery`, `matching`, `resumes`, `feedback`) | `Proposed` | Yes | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-012` | Separate Gemini quota telemetry and record verified Gemini pricing rates | `src/database/repositories/ai_runs.py`, `config/pricing.yaml` | `Proposed` | No | `cc83a03fd46e3bdde8fce760534f36be1fb25af8` |
| `TR-013` | Operationalize isolated specialist Git worktrees and SQLite WAL safety outside OneDrive | Development workflow, `scripts/`, `data/` | `Proposed` | Yes | `0f7016c71ba8350546f96f703a02ad29100420e3` |
| `TR-014` | Add `.gitattributes` to normalize LF/CRLF line endings | Repository root | `Proposed` | No | `0f7016c71ba8350546f96f703a02ad29100420e3` |
| `TR-016` | Add Workday (`*.myworkdayjobs.com/wday/cxs`) and Adzuna India API adapters | `src/discovery/`, `config/discovery.yaml` | `Proposed` | No | `65f4610229f66b1bc17c93c972d9def8bebf157b` |
| `TR-017` | Implement ToS-compliant n8n Gmail Job-Alert and Recruiter-Reply outcome ingestion | Phase 6 / Phase 8 (`workflows/n8n/`, `src/ingestion/`, `src/feedback/`) | `Proposed` | No | `65f4610229f66b1bc17c93c972d9def8bebf157b` |
| `TR-018` | Add Telegram Bot channel for human approval queue and daily shortlisted digest | Phase 6 (`workflows/n8n/`, `src/applications/`) | `Proposed` | No | `65f4610229f66b1bc17c93c972d9def8bebf157b` |

---

## 3. Pending Recommendations (`Proposed`)

### TR-001: Classify HTTP `402 Payment Required` (and `403` Budget Cap) for Immediate Provider Failover
- **A. Recommendation identification**
  - **ID:** `TR-001`
  - **Title:** Classify HTTP `402 Payment Required` (and `403` budget cap) for immediate provider failover
  - **Subsystem / Workflow:** AI Provider Error Classification & Routing (`src/ai/exceptions.py`, `src/ai/router.py`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - `classify_http_error()` handles HTTP `429`, `401`, `403`, `404`, `400/422`, and `5xx`, but has no branch for HTTP `402` (`Payment Required`). Any `402` falls through to `ErrorCategory.UNKNOWN` with `recoverable=False`. Live re-probing of the upgraded prepaid `GEMINI_API_KEY` returned HTTP `402` (`"Your prepayment credits are depleted"`) across all 12 Gemini models, and OpenRouter documentation confirms OpenRouter returns HTTP `402` when account credits run out (and `403` when a key/workspace spending cap is hit). Because `recoverable=False`, `TaskRouter.execute()` aborts instead of failing over to the backup provider.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / Functions:** `src/ai/exceptions.py` (`classify_http_error`, lines 202–287); `src/ai/router.py` (`_execute_target` & `execute`, lines 160–194, 331–368)
  - **Supporting evidence:** Live Gemini probe on 2026-12-09 returned HTTP `402` on all 12 tested Gemini 3/4 models; OpenRouter API docs specify HTTP `402` for depleted credits and `403` for configured budget guardrails.
- **D. Proposed improvement**
  - Add a dedicated `CreditDepletedError` (or map to `ErrorCategory.QUOTA_EXHAUSTED` with a distinct `retry_same_provider=False, failover_eligible=True` attribute on `AIProviderError`). Map HTTP `402` (and `403` messages indicating spending/budget limit rather than invalid permissions) to this exception so `TaskRouter` skips same-provider retries and immediately fails over to the backup provider.
- **E. Expected benefits**
  - Lower failure rates when prepaid credits on either Gemini or OpenRouter deplete mid-run.
  - Zero wasted retry latency on a depleted provider.
  - Clearer failure diagnostics in `ai_model_runs.error_category` and `fallback_reason`.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low (small update to `src/ai/exceptions.py`, `src/ai/router.py`, and unit tests).
  - **Risks:** Must distinguish `403` budget-cap responses from true permission/auth failures so real auth misconfigurations do not silently trigger blind fallback.
  - **Dependencies:** Coordinates cleanly with `TR-002` and `TR-006`.
- **G. Status:** `Proposed`

---

### TR-002: Skip Same-Provider Retry Backoff on `QuotaExhaustedError`
- **A. Recommendation identification**
  - **ID:** `TR-002`
  - **Title:** Skip same-provider retry backoff on `QuotaExhaustedError`
  - **Subsystem / Workflow:** AI Task Router (`src/ai/router.py`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - In `TaskRouter._execute_target()`, `QuotaExhaustedError` sets `recoverable=True`, which currently causes the retry loop to sleep and re-call the same quota-exhausted provider/model `max_retries` times before failing over to the secondary provider. Live testing on `gemini-4-neon` and `gemini-3.1-pro-preview` (while on Free Tier) showed quota-exhausted `429` errors fail deterministically on immediate retries, wasting time and quota calls.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / Functions:** `src/ai/exceptions.py` (`QuotaExhaustedError`, lines 50–64); `src/ai/router.py` (`_execute_target`, lines 160–193)
- **D. Proposed improvement**
  - Separate `retry_same_provider` from `failover_eligible` on `AIProviderError`: transient `RateLimitError` (short RPM burst), `ProviderTimeoutError`, `ProviderServerError`, and `ProviderConnectionError` allow bounded same-provider retries, whereas `QuotaExhaustedError` sets `retry_same_provider=False, failover_eligible=True` so `TaskRouter` fails over to the secondary provider immediately.
- **E. Expected benefits**
  - Reduced latency during provider quota exhaustion.
  - Avoids hammering an already-exhausted provider bucket.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low.
  - **Risks:** Ensure upstream transient RPM `429` messages are not misclassified as quota exhaustion (`classify_http_error` checks `"quota"`, `"insufficient_quota"`, `"exhausted"`, `"credit"`).
- **G. Status:** `Proposed`

---

### TR-004: Enforce Provider-Level Strict `json_schema` Structured Outputs
- **A. Recommendation identification**
  - **ID:** `TR-004`
  - **Title:** Enforce provider-level strict `json_schema` structured outputs
  - **Subsystem / Workflow:** AI Provider Adapters (`src/ai/providers/gemini.py`, `src/ai/providers/openrouter.py`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - When `response_schema` is passed, `GeminiProvider` sets only `generationConfig.responseMimeType = "application/json"` without supplying `responseJsonSchema` / `responseSchema`. Similarly, `OpenRouterProvider` sends only `"response_format": {"type": "json_object"}` rather than `"type": "json_schema"` even though target models (Gemini 4, DeepSeek V4.1 Flash, DeepSeek V3.2, Claude Haiku 5.5, Qwen4) advertise native `structured_outputs=True`.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / Functions:** `src/ai/providers/gemini.py` (`GeminiProvider.generate`, lines 125–126); `src/ai/providers/openrouter.py` (`OpenRouterProvider.generate`, lines 131–132); live OpenRouter `/api/v1/models` `supported_parameters` inspection (`structured_outputs=True`)
- **D. Proposed improvement**
  - Convert Pydantic `BaseModel` (`response_schema.model_json_schema()`) or JSON Schema dictionaries into provider-native strict schema payloads:
    - Gemini: pass `responseJsonSchema` (or `responseSchema`) alongside `responseMimeType: "application/json"`.
    - OpenRouter: send `response_format: {"type": "json_schema", "json_schema": {...}}` when `ModelRegistry` confirms `supports_structured_output=True`, gracefully falling back to `{"type": "json_object"}` otherwise.
- **E. Expected benefits**
  - Higher schema compliance and lower malformed-output / missing-field error rates for `job_classification`, `skill_extraction`, `job_matching`, `resume_tailoring`, and `resume_validation`.
  - Fewer wasted tokens on validation failures.
- **F. Trade-offs and dependencies**
  - **Complexity:** Moderate (Gemini's OpenAPI subset has schema keyword restrictions such as `additionalProperties` / `$defs` flattening on some endpoints; requires mocked + live smoke tests).
  - **Dependencies:** Relies on accurate `supports_structured_output` metadata in `config/model_registry.yaml`.
- **G. Status:** `Proposed`

---

### TR-005: Add Explicit Thinking and Reasoning Token Budget Controls
- **A. Recommendation identification**
  - **ID:** `TR-005`
  - **Title:** Add explicit thinking and reasoning token budget controls
  - **Subsystem / Workflow:** AI Provider Adapters & Routing Config (`src/ai/providers/`, `config/model_routing.yaml`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - Neither `GeminiProvider` nor `OpenRouterProvider` configures `thinkingConfig` (Gemini) or `reasoning` parameters (OpenRouter), nor does `TaskRouteConfig` expose a reasoning-budget setting. Live `/v1beta/models` metadata showed all Gemini 3/4 text models have `thinking=True`, and OpenRouter models (`deepseek/deepseek-v4.1-flash`, `meta/muse-ember-1.1:free`) have `reasoning=True`. During live smoke probes at `max_tokens=64`, `deepseek/deepseek-v4.1-flash-1017` and `meta/muse-ember-1.1:free` consumed all tokens internally and returned empty `content`, causing `SchemaOutputError`; `gemini-3.5-flash` through `3.8-flash` also timed out at 20–25s on a trivial prompt.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / Functions:** `src/ai/providers/gemini.py` (`GeminiProvider.generate`, lines 118–133); `src/ai/providers/openrouter.py` (`OpenRouterProvider.generate`, lines 121–133); `src/ai/router.py` (`TaskRouteConfig`, lines 38–46)
  - **Supporting evidence:** Live probes on 2026-12-09 (`deepseek/deepseek-v4.1-flash-1017` & `meta/muse-ember-1.1:free` failed at `max_tokens=64` but passed at `max_tokens=512`; `muse-ember` used 130 output tokens for `{"ok": true}`).
- **D. Proposed improvement**
  - Add an optional `reasoning_effort` / `thinking_budget` field to `TaskRouteConfig` in `config/model_routing.yaml` and translate it in each provider adapter (e.g., low/minimal thinking for `job_classification` and `skill_extraction`, moderate/high for `job_matching`, `resume_validation`, and `feedback_analysis`). Enforce safe minimum `max_tokens` headroom when reasoning is enabled.
- **E. Expected benefits**
  - Prevents empty-output `SchemaOutputError` from token exhaustion on reasoning models.
  - Reduces latency and output-token spending on simple extraction/classification workflows.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low-to-moderate (provider-specific parameter mapping must be verified per model family so unsupported parameters do not trigger `400 InvalidRequestError`).
- **G. Status:** `Proposed`

---

### TR-007: Persist `TaskRouter` Idempotency Keys in SQLite Across Restarts
- **A. Recommendation identification**
  - **ID:** `TR-007`
  - **Title:** Persist `TaskRouter` idempotency keys in SQLite across restarts
  - **Subsystem / Workflow:** AI Task Router & Database Layer (`src/ai/router.py`, `src/database/`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - `TaskRouter._idempotency_cache` is an in-memory Python dictionary (`dict[str, NormalizedAIResponse]`). While it prevents duplicate calls within a single Python process lifetime (partially implemented), any process restart, CLI invocation boundary, or n8n retry after worker restart clears the cache, risking duplicate LLM billing and duplicate application package preparation.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / Functions:** `src/ai/router.py` (`TaskRouter.__init__` line 84, `execute` lines 301–302, 328–329, 365–366); `src/database/migrations/sql/0001_initial_schema.sql` (`ai_model_runs` currently has no `idempotency_key` column or lookup table)
- **D. Proposed improvement**
  - Add an `ai_idempotency_cache` table (or `idempotency_key` + serialized response payload with TTL/routing-version stamp) via migration `0002` and back `TaskRouter`'s idempotency check with SQLite repository lookup when `PerformanceTracker`/DB is configured. Retain in-memory cache as fallback for unit tests without DB persistence.
- **E. Expected benefits**
  - Prevents duplicate API spending and duplicate outputs across CLI runs, HTTP service restarts, and n8n workflow retries.
  - Better reliability for resumable workflows after partial failures.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low-to-moderate (requires DB migration `0002` + cache invalidation/TTL rules if prompt or routing version changes).
- **G. Status:** `Proposed` *(Partially implemented: in-memory `_idempotency_cache` exists; SQLite persistence remains outstanding.)*

---

### TR-009: Deterministic Candidate PII Anonymization Before External or Free-Tier LLM Calls
- **A. Recommendation identification**
  - **ID:** `TR-009`
  - **Title:** Deterministic candidate PII anonymization before external or free-tier LLM calls
  - **Subsystem / Workflow:** Resume Ingestion, Matching, Tailoring & AI Security (`src/resumes/`, `src/matching/`, `src/ai/`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - `src/resumes/ingest.py` stores raw PDF text in SQLite, and no PII-stripping/redaction layer exists yet before assembling prompts for `job_matching`, `resume_tailoring`, or `resume_validation`. Google AI Studio Free Tier terms allow prompts and responses to be reviewed and used for product improvement, and Handover 3.0 Section 17 explicitly requires not exposing personal data unnecessarily to external models.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / References:** `src/resumes/ingest.py` (`ingest_resume_file`); `src/core/contracts.py` (`CandidateProfile`); `Handover 3.0.txt` Section 17; Google AI Studio Free Tier documentation.
- **D. Proposed improvement**
  - Build a deterministic PII sanitizer / placeholder mapper in Python that strips contact details (full name, phone, email, street address, LinkedIn/GitHub URLs, exact current compensation) and replaces them with reversible tokens (e.g., `[CANDIDATE_NAME]`, `[EMAIL]`) before any LLM prompt is sent, re-hydrating contact headers locally only when rendering the final application document.
- **E. Expected benefits**
  - Protects candidate privacy regardless of whether a task runs on Gemini Free Tier, paid Gemini, or OpenRouter providers.
  - Zero impact on matching or tailoring quality because contact strings carry no technical matching signal.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low.
  - **Dependencies:** Should be integrated into Phase 3 (`matching`) and Phase 5 (`resumes`) before live resume text is sent to any LLM.
- **G. Status:** `Proposed` *(Partially implemented: matching-scope `build_anonymized_candidate_summary()` in `src/matching/ai_analyzer.py` strips `full_name`, `experiences`, skill `notes`, and contact strings before `job_matching` LLM prompts as of `b72955b4a00b3c9596df0235d92980e846903b1a`; resume tailoring/validation placeholder redaction & re-hydration in `src/resumes/` remains pending for Phase 5.)*

---

### TR-010: Expose a Lightweight Localhost Python HTTP Service for n8n 2.x Orchestration
- **A. Recommendation identification**
  - **ID:** `TR-010`
  - **Title:** Expose a lightweight localhost Python HTTP service for n8n 2.x orchestration
  - **Subsystem / Workflow:** n8n Orchestration & Python Interface (`src/api/`, `workflows/n8n/`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - `n8n audit` on the newly installed local `n8n 2.50.8` instance reported that `n8n-nodes-base.executeCommand` is excluded by default under `nodes.nodesExclude`. Consequently, n8n 2.x workflows cannot invoke Python CLI scripts via Execute Command nodes out of the box without relaxing default security settings. Furthermore, no `src/api/` HTTP interface exists yet in the repository.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / References:** `PROJECT_STATUS.md` (Section 2, line 23); `Handover 3.0.txt` Section 9.1 (`POST /ai/execute`, `GET /ai/performance`, etc.); local `n8n audit` output on `n8n 2.50.8`.
- **D. Proposed improvement**
  - Keep n8n's default `executeCommand` exclusion intact for security and expose a thin localhost-only Python HTTP service (e.g., FastAPI or minimal ASGI/HTTP server) under `src/api/` when n8n workflow integration begins, authenticated with a local shared token and calling the tested Python engine (`TaskRouter`, discovery, matching, resume packages, approval queue).
- **E. Expected benefits**
  - Preserves n8n 2.x default security posture (`executeCommand` disabled).
  - Keeps central routing, validation, and database access inside Python rather than scattered across n8n nodes.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low-to-moderate (adds FastAPI/Uvicorn dependency when implemented).
  - **Dependencies:** Should follow MVP Python modules (Phases 2–5) so the API stays a thin adapter over working business logic.
- **G. Status:** `Proposed`

---

### TR-011: Layer Deterministic Pre-Filters, Grounding Checks, and SQL Aggregates Ahead of LLMs
- **A. Recommendation identification**
  - **ID:** `TR-011`
  - **Title:** Layer deterministic pre-filters, grounding checks, and SQL aggregates ahead of LLMs
  - **Subsystem / Workflow:** Phases 2–6 Workflows (`discovery`, `matching`, `resumes`, `feedback`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - Evaluating all six AI workflows highlighted substantial reliability and cost risks if raw untrusted inputs or unverified claims go straight to LLMs without deterministic guardrails: (1) noisy/expired listings wasting classification tokens, (2) skill hallucinations or prompt-injection payloads during extraction, (3) inflated proficiency (`limited_exposure` treated as `production`) during matching/tailoring, (4) ungrounded numbers/dates in tailored resumes, and (5) small-sample hallucinated trends in feedback analysis.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / References:** `src/core/contracts.py` (`SkillProficiency`, `NormalizedJob`, `JobEvaluationResult`, `ResumePackage`); `src/database/migrations/sql/0001_initial_schema.sql` (`resume_facts`, `job_skill_matches`, `application_feedback`); `Handover 3.0.txt` Section 5.3 & 10.
- **D. Proposed improvement**
  - Enforce deterministic stages around each LLM workflow when built in Phases 2–8:
    - *Job Classification:* Rule-based title/location/freshness pre-filter before LLM classification.
    - *Skill Extraction:* Canonical taxonomy normalization + deterministic check verifying extracted skills/phrases are grounded in the JD text, isolating JD content in untrusted-input delimiters.
    - *Job Matching:* Deterministic hard filters + proficiency-aware base scoring before LLM rationale/transferability analysis.
    - *Resume Tailoring & Review:* Require structured `source_fact_id` citations on generated bullets, run a deterministic regex/date/employer/GPA/skill-proficiency diff *before* the LLM `resume_validation` call, and block unverified claims automatically.
    - *Feedback Analysis:* Compute exact descriptive SQL metrics first (keeping candidate preference, candidate decision, and employer outcome strictly separate) and verify cited figures in LLM recommendations.
- **E. Expected benefits**
  - Higher factual integrity and lower risk of fabricated resume claims or prompt injection.
  - Substantially fewer unnecessary LLM calls and lower token spend.
  - Higher repeatability across runs.
- **F. Trade-offs and dependencies**
  - **Complexity:** Moderate (distributed across Phases 2, 3, 5, and 8 as each module is built).
  - **Dependencies:** Canonical skill taxonomy and verified `resume_facts` population.
- **G. Status:** `Proposed` *(Partially implemented: Phase 2 deterministic pre-filters and skill/experience/INR LPA extraction in `src/normalisation/` and `src/ingestion/pipeline.py` at `65f4610229f66b1bc17c93c972d9def8bebf157b`, plus Phase 3 deterministic hard filters, proficiency-aware base scoring, `<untrusted_job_description>`/`<untrusted_job_metadata>` fences + tag-breakout sanitization, `SkillTaxonomy` JD skill-grounding verification in `AIJobAnalyzer.extract_skills()`, bounded `score_delta`, and immutable hard blockers in `src/matching/` at `b72955b4a00b3c9596df0235d92980e846903b1a`; `resume_tailoring`/`resume_validation` `source_fact_id` fact-diffs (Phase 5) and `feedback_analysis` SQL aggregates (Phase 8) remain pending.)*

---

### TR-012: Separate Gemini Quota Telemetry and Record Verified Gemini Pricing Rates
- **A. Recommendation identification**
  - **ID:** `TR-012`
  - **Title:** Separate Gemini quota telemetry and record verified Gemini pricing rates
  - **Subsystem / Workflow:** Performance Tracking & Pricing (`src/database/repositories/ai_runs.py`, `config/pricing.yaml`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - `AIRunRepository.summarize_performance()` aggregates runs across latency, tokens, and estimated cost, but provides no daily/minute request-count (`RPD`/`RPM`) quota utilization view per provider/model bucket. Additionally, `config/pricing.yaml` intentionally omits Gemini pricing rates (keeping Gemini costs `CostType.UNAVAILABLE`), and Gemini's `/v1beta/models` endpoint does not expose billing prices. Finally, OpenRouter live `/api/v1/models` pricing fluctuated during testing (`deepseek/deepseek-v4.1-flash` shifted between `$0.12/$0.48` and `$0.002/$0.500` per 1M tokens), making `actual_cost` from provider responses more accurate than static YAML rates where available.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / Functions:** `src/database/repositories/ai_runs.py` (`summarize_performance`, lines 121–185); `src/ai/pricing.py`; `src/ai/router.py` (lines 195–200, 262–264)
  - **Supporting evidence:** Uncommitted `config/pricing.yaml` currently records OpenRouter rates only; live OpenRouter `/api/v1/models` probe on 2026-12-09 showed dynamic price variation.
- **D. Proposed improvement**
  - Add a UTC-day request/token counter query (`get_daily_usage_by_provider_model`) to `AIRunRepository` so Gemini quota pressure is visible separately from OpenRouter spend.
  - Once the user finalizes Gemini billing tier (Free Tier vs Paid Tier), add verified dated Gemini rates from official Google AI Studio pricing docs to `config/pricing.yaml` (preserving `CostType.UNAVAILABLE` if unverified, and preferring `actual_cost` when returned by OpenRouter).
- **E. Expected benefits**
  - Visibility into Gemini quota saturation before `429` throttling hits critical workflows.
  - Honest, auditable cost comparison across Gemini and OpenRouter once billing tier is settled.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low.
  - **Dependencies:** User decision on Gemini Free Tier vs Prepaid Paid Tier.
- **G. Status:** `Proposed`

---

### TR-013: Operationalize Isolated Specialist Git Worktrees and SQLite WAL Safety Outside OneDrive
- **A. Recommendation identification**
  - **ID:** `TR-013`
  - **Title:** Operationalize isolated specialist Git worktrees and SQLite WAL safety outside OneDrive
  - **Subsystem / Workflow:** Development Tooling & Local Data Safety (`AGENTS.md`, `scripts/`, `data/`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - The primary repository clone resides inside `OneDrive` (`c:\Users\abrre\OneDrive\Documents\JobHunt_automated\job-hunt-automated`). While policy documentation and an initial worktree probe under `%TEMP%` succeeded (partially implemented), creating specialist worktrees or running high-write SQLite WAL databases inside a cloud-synced OneDrive folder risks sync-lock contention (`-wal`/`-shm` file locks) during concurrent builds/tests or parallel specialist execution.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `0f7016c71ba8350546f96f703a02ad29100420e3` (2026-12-09 18:56:54 +0530; OneDrive path originally observed at `2b916c2e22532366943b840a42ec6c9705a6782a`)
  - **Files / References:** `AGENTS.md` (Section 5); `PROJECT_STATUS.md` (Section 4); `src/database/connection.py` (`PRAGMA journal_mode = WAL;`)
- **D. Proposed improvement**
  - Provide a small helper script (e.g., `scripts/worktree.ps1`) to create/clean specialist worktrees consistently under `%USERPROFILE%\.worktrees\job-hunt-automated\<branch>` outside OneDrive, and optionally configure `DATABASE_URL` in local `.env` to point to a non-OneDrive local app-data path (or ensure OneDrive ignores/excludes `.db-wal`/`.db-shm` contention) if concurrent database writes occur.
- **E. Expected benefits**
  - Prevents OneDrive file-locking errors during parallel specialist development and SQLite WAL writes.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low.
  - **Risks:** Storing the SQLite DB outside `data/` requires clear documentation so backups and relative paths in `config/app.yaml` stay consistent.
- **G. Status:** `Proposed` *(Partially implemented: policy documented in `AGENTS.md` and manual `%TEMP%` worktree test passed; standardized worktree helper and DB non-OneDrive option remain outstanding.)*

---

### TR-014: Add `.gitattributes` to Normalize LF/CRLF Line Endings
- **A. Recommendation identification**
  - **ID:** `TR-014`
  - **Title:** Add `.gitattributes` to normalize LF/CRLF line endings
  - **Subsystem / Workflow:** Git Configuration / Cross-Platform Hygiene
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - Every `git add` on Windows emitted `warning: in the working copy of '...', LF will be replaced by CRLF the next time Git touches it`. Without `.gitattributes`, mixed LF/CRLF endings can cause noisy diffs across Windows editors, WSL/Docker containers, Python tools, and GitHub Actions.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `0f7016c71ba8350546f96f703a02ad29100420e3` (2026-12-09 18:56:54 +0530)
  - **Supporting evidence:** `git add` output during commits `0f7016c71ba8350546f96f703a02ad29100420e3` and `14b6017de8c40ca77b95709be85e853494af09cd`.
- **D. Proposed improvement**
  - Add a `.gitattributes` file at repo root enforcing `* text=auto eol=lf` (with explicit `*.ps1 text eol=crlf` and `*.pdf binary`).
- **E. Expected benefits**
  - Eliminates line-ending warnings and spurious whitespace diffs across Windows, n8n/Docker, and CI.
- **F. Trade-offs and dependencies**
  - **Complexity:** Trivial (one small config file + optional `git add --renormalize .`).
- **G. Status:** `Proposed`

---

### TR-016: Add Workday (`*.myworkdayjobs.com/wday/cxs`) and Adzuna India API Adapters
- **A. Recommendation identification**
  - **ID:** `TR-016`
  - **Title:** Add Workday (`*.myworkdayjobs.com/wday/cxs`) and Adzuna India API adapters
  - **Subsystem / Workflow:** Job Discovery (`src/discovery/`, `config/discovery.yaml`, `.env.example`)
  - **Date identified:** 2026-12-14
- **B. Original finding**
  - Current Phase 2 adapters cover `Greenhouse`, `Lever`, `Ashby`, `SmartRecruiters`, `Workable`, `Himalayas`, and `Remotive`. Research across Indian tech communities (`r/developersIndia`, GitHub ATS crawlers) shows major Indian GCCs and MNCs (e.g., NVIDIA, Walmart Global Tech, Adobe, PayPal) predominantly host career portals on Workday (`*.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs`), while Adzuna provides an official free India (`in`) search API for broad local board coverage.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `65f4610229f66b1bc17c93c972d9def8bebf157b` (2026-12-14 20:36:42 +0530)
  - **Files / References:** `src/discovery/__init__.py`; `config/discovery.yaml`
- **D. Proposed improvement**
  - Implement `WorkdayAdapter` (public `POST /wday/cxs/{tenant}/{site}/jobs` endpoint with India location facet support) and `AdzunaIndiaAdapter` (using optional `ADZUNA_APP_ID`/`ADZUNA_APP_KEY` from `.env`) behind `JobSourceAdapter`.
- **E. Expected benefits**
  - Broader coverage of Indian GCCs and domestic India openings without brittle HTML scraping.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low-to-moderate; Adzuna requires registering free developer keys in `.env`, and Workday tenant/site tuples must be verified per target employer.
- **G. Status:** `Proposed`

---

### TR-017: Implement ToS-Compliant n8n Gmail Job-Alert and Recruiter-Reply Outcome Ingestion
- **A. Recommendation identification**
  - **ID:** `TR-017`
  - **Title:** Implement ToS-compliant n8n Gmail Job-Alert and Recruiter-Reply outcome ingestion
  - **Subsystem / Workflow:** Orchestration & Application Tracking (`workflows/n8n/`, `src/ingestion/`, `src/feedback/`)
  - **Date identified:** 2026-12-14
- **B. Original finding**
  - High-signal Indian portals (Naukri, LinkedIn, Instahyre, Wellfound) enforce auth walls, CAPTCHAs, or strict anti-scraping ToS rules (`r/developersIndia`, `r/n8n` consensus confirms direct LinkedIn/Naukri scraping risks bans and breaks frequently). However, all four platforms send structured job-alert emails, and recruiter replies arrive in the same inbox.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `65f4610229f66b1bc17c93c972d9def8bebf157b` (2026-12-14 20:36:42 +0530)
  - **Files / References:** `src/database/migrations/sql/0001_initial_schema.sql` (`job_sources`, `application_events`, `application_feedback`); `AGENTS.md` (Section 3.4)
- **D. Proposed improvement**
  - Add an n8n Gmail Trigger workflow (watching a dedicated `Job Alerts` label) that forwards alert payloads to Python (`TR-010`) for parsing, normalisation, and deduplication against `JobRepository`, plus a recruiter-reply watcher updating `application_events` and `application_feedback`.
- **E. Expected benefits**
  - Captures LinkedIn, Naukri, Instahyre, and Wellfound vacancies legitimately with zero scraping or ban risk, and closes the employer-outcome feedback loop.
- **F. Trade-offs and dependencies**
  - **Complexity:** Moderate; depends on `TR-010` (localhost HTTP API), Gmail OAuth credentials in n8n, and Phase 6 workflow implementation.
- **G. Status:** `Proposed`

---

### TR-018: Add Telegram Bot Channel for Human Approval Queue and Daily Shortlisted Digest
- **A. Recommendation identification**
  - **ID:** `TR-018`
  - **Title:** Add Telegram Bot channel for human approval queue and daily shortlisted digest
  - **Subsystem / Workflow:** Human Approval & Notifications (`workflows/n8n/`, `src/applications/`)
  - **Date identified:** 2026-12-14
- **B. Original finding**
  - Handover 3.0 requires an explicit human approval queue before any application submission while avoiding premature web dashboards. Across `r/n8n` job-automation implementations, a Telegram Bot connected to n8n is the fastest low-friction approval/notification interface.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `65f4610229f66b1bc17c93c972d9def8bebf157b` (2026-12-14 20:36:42 +0530)
  - **Files / References:** `src/database/migrations/sql/0001_initial_schema.sql` (`application_packages`, `applications`); `Handover 3.0.txt` Section 1 & 10.5
- **D. Proposed improvement**
  - Add an n8n Telegram notification + inline-approval workflow in Phase 6 presenting match score, identified gaps, tailored resume summary, and direct apply link, updating `application_packages.approval_status` only upon explicit user approval.
- **E. Expected benefits**
  - Fast mobile/desktop human review without building custom frontend UI prematurely.
- **F. Trade-offs and dependencies**
  - **Complexity:** Low; depends on Phases 3 & 5 outputs, `TR-010` HTTP API, and optional Telegram Bot token in n8n credentials.
- **G. Status:** `Proposed`

---

## 4. Recommendations Under Review (`Under Review`)

### TR-003: Bounded Quality Fallback and Malformed-JSON Repair Escalation
- **A. Recommendation identification**
  - **ID:** `TR-003`
  - **Title:** Bounded quality fallback and malformed-JSON repair escalation
  - **Subsystem / Workflow:** AI Task Router & Output Validation (`src/ai/router.py`, `config/model_routing.yaml`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - Currently, `TaskRouter` implements **technical fallback** (network/HTTP/timeout/rate-limit errors) but treats `SchemaOutputError` and `ValidationFailedError` as `recoverable=False`. If a primary model returns HTTP `200` with malformed JSON or fails a quality threshold / factual check, `TaskRouter.execute()` aborts immediately without attempting a repair pass or escalating to a stronger/alternate model. Conversely, adding blind multi-hop escalations could inflate latency and spend.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / Functions:** `src/ai/exceptions.py` (`SchemaOutputError`, `ValidationFailedError`); `src/ai/router.py` (`_execute_target` lines 209–242, `execute` lines 331–343); `config/model_routing.yaml` (`require_validation`, `quality_threshold`)
- **D. Proposed improvement**
  - Distinguish **Technical Fallback** from **Quality Fallback** in `TaskRouter` via an explicit, bounded `quality_escalation` configuration per workflow:
    - On `SchemaOutputError` or schema-field omission: allow at most **1** lightweight repair retry or escalate to the configured fallback/stronger model.
    - On semantic/factual validation failure (`ValidationFailedError`): allow at most **1** escalation pass when enabled for high-stakes workflows (`job_matching` borderline cases, `resume_tailoring`, `resume_validation`), never silently lowering `quality_threshold`.
    - Log both initial `validation_failure` and escalation attempt under the same `request_correlation_id`.
- **E. Expected benefits**
  - Higher completion rate and quality on critical workflows without sacrificing strict validation gates.
  - Avoids discarding near-valid outputs caused by minor JSON formatting glitches.
- **F. Trade-offs and dependencies**
  - **Complexity:** Moderate.
  - **Risks / Costs:** Doubles token cost on escalated calls; must remain strictly capped at 1 escalation and tied to workflow weights and budget rules (`TR-006`).
  - **Decisions needed:** User approval of routing pattern (Section D of the routing reassessment) and workflow weights.
- **G. Status:** `Under Review`

---

### TR-008: Reassess Workflow Model Assignments, Retire Preview/Outdated IDs, and Run Candidate Benchmark
- **A. Recommendation identification**
  - **ID:** `TR-008`
  - **Title:** Reassess workflow model assignments, retire preview/outdated IDs, and run candidate benchmark
  - **Subsystem / Workflow:** Model Routing & Evaluation (`config/model_routing.yaml`, `.env`, `tests/evaluation/`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - Auditing the starter `.env` configuration and live APIs revealed several routing weaknesses:
    1. `SKILL_EXTRACTION_MODEL=gemini-3-flash-preview` relies on a `preview` (`12-2025`) model ID (deprecation risk, as already seen with `gemini-2.5-*` and `gemini-4-argon` returning `404`).
    2. `RESUME_WRITING_FALLBACK_MODEL=deepseek/deepseek-chat` (`$0.32/$0.89/1M`, `163k` ctx, non-reasoning) is pricier on output and older than `deepseek/deepseek-v4.1-flash` (`~$0.12/$0.50/1M`, `1M` ctx, reasoning, near-0% structured-output error rate) and `deepseek/deepseek-v3.2` (`$0.28/$0.42/1M`).
    3. `gemini-4-hydrogen` is assigned as primary on four tasks (`job_matching`, `resume_tailoring`, `feedback_analysis` + fallback on `resume_validation`), risking single-bucket RPM/RPD congestion on Free Tier.
    4. `RESUME_REVIEW_MODEL=deepseek/deepseek-v3.2` makes OpenRouter the primary caller on every normal run, draining the `$2.00` OpenRouter ceiling even when Gemini is healthy.
    5. `gemini-4-neon` (and `gemini-4-carbon`) returned HTTP `429` on Free Tier and HTTP `402` (`prepayment credits depleted`) after linking billing, so Gemini 4 Neon is not yet usable on `GEMINI_API_KEY` until prepaid credits are funded or Free Tier is restored.
    6. Promising low-cost OpenRouter alternatives (`anthropic/claude-haiku-5.5` at `$0.10/$0.50`, `qwen/qwen4-35b-a3b` at `$0.024/$0.144`, `openai/gpt-5-nano` at `$0.05/$0.40`) have not yet been live-probed or benchmarked.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / References:** `config/model_routing.yaml`; uncommitted `config/model_registry.yaml` & `config/pricing.yaml`; live Gemini/OpenRouter probes executed 2026-12-09; `Handover 3.0.txt` Section 5.3 & 7.4.
- **D. Proposed improvement**
  - After user decisions on workflow weights, Gemini billing tier, and preferred routing pattern (Gemini-first vs Tiered Escalation vs Workflow-Split):
    1. Run a small (~`$0.002`) controlled live benchmark across `gemini-4-hydrogen`, `gemini-4-neon` (if funded), `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`, `deepseek/deepseek-v4.1-flash`, `deepseek/deepseek-v3.2`, `anthropic/claude-haiku-5.5`, `qwen/qwen4-35b-a3b`, and `openai/gpt-5-nano` on synthetic DevOps JD extraction, matching, and claim-entailment tasks.
    2. Replace `gemini-3-flash-preview` with a stable model (`gemini-3.5-flash-lite` / `gemini-3.1-flash-lite` or `deepseek/deepseek-v4.1-flash`) and retire `deepseek/deepseek-chat`.
    3. Finalize primary/fallback assignments per workflow based on measured quality, schema reliability, latency, and cost.
- **E. Expected benefits**
  - Evidence-based model selection per workflow rather than assumptions.
  - Lower deprecation risk, better quota distribution, and higher cost efficiency.
- **F. Trade-offs and dependencies**
  - **Dependencies:** User decisions on workflow weights (explicitly undecided), Gemini billing/prepayment tier, and OpenRouter usage policy.
  - **Cost:** Small evaluation run (`~$0.002`–`$0.01` on OpenRouter; Gemini cost depends on chosen billing tier).
- **G. Status:** `Under Review`

---

## 5. Approved but Unimplemented Recommendations (`Approved`)

*No recommendations are currently approved for implementation.*

---

## 6. Deferred Recommendations (`Deferred`)

### TR-006: Application-Level OpenRouter `$2.00` Budget Guardrails, Circuit Breaker, and Alerts
- **A. Recommendation identification**
  - **ID:** `TR-006`
  - **Title:** Application-level OpenRouter `$2.00` budget guardrails, circuit breaker, and alerts
  - **Subsystem / Workflow:** Cost Control & Budget Governance (`src/ai/router.py`, `src/ai/pricing.py`, `src/ai/performance.py`, `src/database/`)
  - **Date identified:** 2026-12-09
- **B. Original finding**
  - While OpenRouter enforces a server-side `$2.00` key limit and `ai_model_runs` records per-run estimated/actual costs (partially implemented), the Python application engine currently lacks any pre-flight spend estimation, per-request spend ceiling, cumulative `$2.00` hard-stop check, circuit breaker for depleted/capped accounts, or budget threshold alerts. In addition, OpenRouter upstream dynamic pricing changed mid-session (`deepseek/deepseek-v4.1-flash` shifted between `$0.12/$0.48` and `$0.002/$0.500` per 1M), meaning static YAML estimates can drift from actual account deductions unless OpenRouter's returned `usage.cost` (`actual_cost`) and `/api/v1/auth/key` balance checks are used.
  - **Reason for deferral:** Explicitly held on 2026-12-09 per user instruction not to implement cost-control changes until pending recommendations are reviewed, prioritized, and approved separately from the multi-phase plan.
- **C. Evidence and repository baseline**
  - **Baseline commit:** `cc83a03fd46e3bdde8fce760534f36be1fb25af8` (2026-12-09 21:12:20 +0530)
  - **Files / Functions:** `src/ai/router.py` (`_execute_target` lines 195–200, 244–264); `src/ai/pricing.py` (`PricingCatalog.estimate_cost`); `src/ai/providers/openrouter.py` (line 175 `actual_cost`); `src/database/migrations/sql/0001_initial_schema.sql` (`ai_model_runs`, `system_events`)
- **D. Proposed improvement**
  - Implement multi-layer application budget controls while keeping OpenRouter's server-side `$2.00` key cap active:
    1. Pre-flight worst-case cost check (`input_est + max_tokens * output_rate`) against per-task `max_cost_usd` and a software hard-stop buffer (e.g., `$1.85` of `$2.00`).
    2. Prefer `actual_cost` from OpenRouter responses in `ai_model_runs` and reconcile periodically against `GET /api/v1/auth/key`.
    3. Circuit breaker switching paid OpenRouter calls to `:free` / Gemini / queued resumption on HTTP `402` or budget breach.
    4. Emit `system_events` alerts at 50% (`$1.00`), 75% (`$1.50`), and 90% (`$1.80`) budget thresholds.
- **E. Expected benefits**
  - Guarantees OpenRouter spending cannot silently drift up to or fail unexpectedly at the `$2.00` hard ceiling.
  - Prevents runaway retry/escalation spend.
- **F. Trade-offs and dependencies**
  - **Complexity:** Moderate.
  - **Dependencies:** Coordinates with `TR-001` (`402` classification), `TR-005` (`max_tokens`/reasoning caps), and `TR-007` (persistent SQLite idempotency). Requires explicit user prioritization and approval before implementation.
- **G. Status:** `Deferred` *(Partially implemented: server-side `$2.00` OpenRouter key limit and per-run `ai_model_runs` cost logging exist; application-level budget enforcement, `/auth/key` sync, circuit breaker, and alerts remain deferred.)*

---

## 7. Decisions and Dependencies

| Decision Needed (From User) | Options / Impact | Blocked / Dependent Recommendations |
|---|---|---|
| **1. Workflow Importance Weights** | Relative priority across `job_classification`, `skill_extraction`, `job_matching`, `resume_tailoring`, `resume_validation`, `feedback_analysis` (left explicitly undecided). Determines where premium/paid calls and quality escalation are justified. | `TR-003`, `TR-008` |
| **2. Gemini API Billing Tier & Prepayment** | Current `GEMINI_API_KEY` is on prepaid paid tier with `$0` balance (returning `402`). Decide whether to fund prepaid credits (unlocking `gemini-4-neon`, `gemini-4-hydrogen`, and paid-tier privacy) or revert to an unbilled Free Tier key (`$0`, `gemini-4-hydrogen` + `3.1-flash-lite` only, product-improvement ToS). | `TR-008`, `TR-009`, `TR-012` |
| **3. OpenRouter Usage Policy Within `$2.00` Cap** | Use paid OpenRouter (`deepseek/deepseek-v4.1-flash`, `claude-haiku-5.5`, etc.) strictly as fallback + independent review, also as primary on sensitive tasks, or `:free`-first with paid fallback. | `TR-006`, `TR-008` |
| **4. Routing Architecture Pattern** | Choose between Gemini-First Zero-Steady-Spend, Tiered Escalation (fast/cheap first, escalate on ambiguity/validation failure), or Workflow-Split Multi-Provider. | `TR-003`, `TR-008` |
| **5. Pre-Implementation Live Benchmark** | Approve running a `~$0.002` structured-output comparison across shortlisted Gemini, DeepSeek, Claude Haiku, Qwen4, and GPT-5-nano candidates before finalizing `.env` / `config/model_routing.yaml`. | `TR-008` |
| **6. Cost-Control & Hardening Prioritization** | Decide when to approve and schedule `TR-001`, `TR-002`, `TR-004`, `TR-005`, `TR-006`, and `TR-007` alongside Phases 2–6. | `TR-001`–`TR-007` |
