---
name: project-lifecycle
description: >-
  Use this skill at the start and completion of any substantial development,
  architecture, code-review, or refactoring task to consult and maintain
  PROJECT_STATUS.md and TECHNICAL_RECOMMENDATIONS.md, track exact Git baseline
  commits, handle partial implementations, and verify documentation hygiene.
---

# Project Lifecycle & Persistent Memory

Keep `PROJECT_STATUS.md` (what is implemented and verified) strictly separated from `TECHNICAL_RECOMMENDATIONS.md` (what is proposed, under review, approved, or deferred).

---

## 1. Development-Start Procedure

1. Inspect repository state and current baseline commit:
   - `git status --short --branch`
   - `git log -n 1 --format="%H | %ai | %s"`
2. Read `PROJECT_STATUS.md` to confirm what already exists, what tooling/migrations are active, and what tests currently pass.
3. Read `TECHNICAL_RECOMMENDATIONS.md` (especially the Summary Index and relevant subsystem entries) to identify related findings, open decisions, and dependencies.
4. Check approval boundaries:
   - Do **not** duplicate already-implemented work.
   - Do **not** implement `Proposed`, `Under Review`, or `Deferred` recommendations unless explicitly approved by the user.
5. Note the exact starting commit hash for any new findings discovered during the session.

---

## 2. Development-Completion Procedure

1. Run relevant verification checks (unit/integration tests, linter, CLI/migration smoke checks) after your final edit and observe the exact outputs.
2. Distinguish **application-code changes** (`src/`, `scripts/`, `config/`, `workflows/`, `tests/`, `pyproject.toml`, `.env.example`, `docker-compose.yml`) from **documentation/customization-only changes** (`*.md`, `*.txt`, `.agents/`, `.githooks/`, `docs/`, `.gitignore`, `.gitattributes`).
   - Only update `PROJECT_STATUS.md` when actual functionality, environment setup, or verified workflow tooling changed.
3. Update `PROJECT_STATUS.md` with newly implemented modules, migrations, verified commands/test counts, and current branch/commit state.
4. Update `TECHNICAL_RECOMMENDATIONS.md`:
   - Add newly discovered bugs, risks, architectural gaps, or improvements under stable `TR-###` IDs.
   - Remove entries whose full scope has been implemented and verified.
   - Trim partially implemented entries (see Section 6).
5. Run secret/PII hygiene checks (`git status`, `git diff`) to ensure no `.env`, API keys, candidate PII, `data/`, or handover files are staged or embedded in tracked docs.

---

## 3. Git Commit & Baseline Tracking

- Record the exact commit hash and commit date (`git log -1 --format="%H | %ai"`) against which each recommendation's finding was observed.
- **Never overwrite an existing entry's original baseline commit** with a newer `HEAD` commit unless updating the finding after re-verification against the new commit (in which case preserve the original baseline context if relevant).
- If a recommendation came solely from a design discussion without a verified repository commit, explicitly write `Baseline commit: Not verified`.
- Do not run `git commit` or `git push` without explicit human approval.

---

## 4. Maintaining `PROJECT_STATUS.md`

- Record only **verified, implemented facts**: active branch/commits, installed environment state, completed modules, database migrations, exact test counts run after final edits, and immediate next task.
- Never list `Proposed`, `Under Review`, or `Deferred` recommendations as implemented features.

---

## 5. Maintaining `TECHNICAL_RECOMMENDATIONS.md`

- Assign sequential, stable IDs (`TR-001`, `TR-002`, ...) and never reuse retired IDs.
- Include all 7 mandatory subsections for every entry:
  - **A. Identification** (`ID`, `Title`, `Subsystem / Workflow`, `Date identified`)
  - **B. Original finding** (observed issue/opportunity and why it matters)
  - **C. Evidence and repository baseline** (exact commit hash/date, files, functions, line numbers)
  - **D. Proposed improvement** (what changes and how)
  - **E. Expected benefits** (only relevant benefits)
  - **F. Trade-offs and dependencies** (complexity, risks, costs, approvals needed)
  - **G. Status** (`Proposed`, `Under Review`, `Approved`, `Deferred`, `Rejected`, or `Implemented`)
- Update existing entries in place rather than creating duplicates.

---

## 6. Partial Implementation Handling

When part of a recommendation is implemented (or already existed before the entry was written):
1. Do **not** remove the entire recommendation prematurely.
2. Remove only the completed portion from the pending scope and document what is done vs what remains under `G. Status`.
3. Record the verified completed portion in `PROJECT_STATUS.md`.

---

## 7. Verification & Multi-Agent Consolidation

- **Removal gate:** Remove an entry from `TECHNICAL_RECOMMENDATIONS.md` *only* after verifying the actual intended behavior works (not merely because related code exists) and confirming `PROJECT_STATUS.md` reflects the completed work.
- **Multi-agent ownership:** Delegated specialists (`.agents/agents/*.md`) must read both docs before starting and must **not** directly edit `PROJECT_STATUS.md` or `TECHNICAL_RECOMMENDATIONS.md` from parallel worktrees. Specialists report proposed additions, updates, or verified completions in item #8 of their Completion Report, and the Lead Architect consolidates all documentation updates into the integration branch.
