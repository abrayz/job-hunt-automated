# PROJECT_STATUS.md

**Project:** Job Search Automation (Version 3.0 + Version 3.1 Addendum)  
**Last Updated:** 2026-12-09  
**Current Phase:** Phase 0 — Initial Repository Setup (awaiting human review before baseline commit and Phase 1)

---

## 1. Repository & Git Baseline

- **Active Branch:** `main` (tracking `origin/main`)
- **GitHub Remote:** `origin` -> `https://github.com/abrayz/job-hunt-automated.git` (private)
- **Initial Commit Hash:** `2b916c2e22532366943b840a42ec6c9705a6782a` (`Initial commit`: `.gitignore`, `README.md`)
- **Connectivity Verified:** `git ls-remote --heads origin` and `git fetch --dry-run origin` succeeded (exit code 0)
- **Local Handover Files:** `Handover 3.0.txt` and `Handover 3.1.txt` are preserved untouched locally and excluded from Git via `.gitignore` (`Handover *.txt`) to prevent personal candidate details from being committed.

---

## 2. Initial Setup Checklist (Handover 3.1 Section 9)

- [x] Inspect existing repository, remote, branch, and working-tree status
- [x] Verify GitHub remote connectivity (`origin` fetch/ls-remote)
- [x] Preserve existing `README.md` and `.gitignore` base rules without overwriting
- [x] Extend `.gitignore` for `.env*`, credentials, SQLite DBs, local candidate data, resumes, generated docs, handover files, logs, and worktrees
- [x] Create `.env.example` with placeholder variables and zero secrets
- [x] Create `data/README.md` placeholder for local-only runtime storage
- [x] Create `AGENTS.md` with architecture boundaries, security rules, Git strategy, and specialist coordination rules
- [x] Create `PROJECT_STATUS.md`
- [x] Configure the five specialist agent definitions in `.agents/agents/`
- [x] Verify isolated Git worktree functionality (verified outside OneDrive; see Section 5)
- [ ] Create and push baseline setup commit after human review

---

## 3. Architectural Decisions Recorded

1. **Runtime Stack:** n8n orchestration + Python application engine + model-agnostic AI routing layer (Gemini primary, OpenRouter independent fallback) + SQLite initially (clean repository/migration layer for future Neon PostgreSQL migration).
2. **Development-Time Separation:** Antigravity custom subagents (`.agents/agents/`) and OpenCode are development-time tools only and must never become runtime dependencies.
3. **Human-in-the-Loop Controls:** Explicit human approval is mandatory before application submission, production model-routing changes, merges into `main`, and Git commits/pushes.
4. **No Premature Scaffolding:** Empty `src/`, `config/`, `workflows/`, and `tests/` folders are omitted until Phase 1/4 implementation begins, avoiding empty boilerplate.
5. **Worktree Placement:** Because the repository resides under OneDrive, isolated Git worktrees for parallel specialists should be created outside OneDrive (e.g. `%USERPROFILE%\.worktrees\job-hunt-automated\`).

---

## 4. Environment Prerequisites & Known Blockers

- **Python Runtime Missing:** `python` / `py` / `uv` / `pip` are not currently installed or on `PATH` (Python 3.11+ required before Phase 1 backend setup and tests).
- **n8n / Container Runtime Missing:** Neither `n8n` nor `docker` / `wsl` is installed locally. Node.js `v26.14.0` (`npm`/`npx`) is installed; verify n8n Node compatibility (Node LTS 20/22 or Docker) before local n8n setup.
- **Runtime Credentials & Model IDs:** `.env` is not created yet; `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, and verified task model IDs must be populated locally when runtime testing begins.
- **Local Candidate Resume & Preferences:** Candidate resume file and confirmed location/remote/compensation constraints must be stored locally in `data/` outside Git before resume parsing and matching calibration.

---

## 5. Worktree Isolation Verification

- **Status:** Passed (2026-12-09)
- **Test Performed:** Created isolated worktree on branch `test/worktree-verify` at `%TEMP%\job-hunt-worktree-test` (outside OneDrive), created a temporary probe file inside the worktree, verified it was isolated from the main working tree, and cleanly removed the worktree and temporary branch.
- **Operational Note:** Keep specialist worktrees outside OneDrive (e.g., `%USERPROFILE%\.worktrees\job-hunt-automated\<branch>`) to avoid cloud-sync locking conflicts.

---

## 6. Recommended Next Implementation Task

After human review and approval of the baseline setup commit:
1. Install Python 3.11/3.12 and create `.venv` with `pytest` and `ruff`.
2. **Phase 1 + Early Phase 4 Foundation:** Establish shared domain contracts, SQLite schema and initial migrations (`src/database/`), configuration loading, editable local candidate profile schema (`data/`), and the core model-agnostic `LLMProvider` interface + Gemini/OpenRouter adapters + task router + `ai_model_runs` audit persistence (`src/ai/`).
