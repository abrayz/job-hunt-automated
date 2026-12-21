# TECHNICAL_RECOMMENDATIONS.md

**Project:** Job Search Automation (Version 3.0 + Version 3.1 Addendum)  
**Register Initialized:** 2026-12-09  
**Latest Sync:** 2026-12-21 (`main` @ `37bfe5d3f165142e6afcb09374676b3380a2749e` + uncommitted Phase 8 `TR-011`, `TR-013`, `TR-019`, `TR-020`–`TR-023` upgrades)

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

_None currently — all 23 tracked recommendations (`TR-001` through `TR-023`) have been implemented, verified, and transferred to `PROJECT_STATUS.md`._

*(Retired & transferred to `PROJECT_STATUS.md`: `TR-011`, `TR-013`, `TR-019`, `TR-020`, `TR-021`, `TR-022`, `TR-023` on 2026-12-21; `TR-008` at `37bfe5d3f165142e6afcb09374676b3380a2749e`; `TR-001`, `TR-002`, `TR-003`, `TR-004`, `TR-005`, `TR-006`, `TR-007`, `TR-012`, `TR-014` at `342ca723d3668b023b5934c8cceee645a50b4945`; previously retired: `TR-009`, `TR-010`, `TR-015`, `TR-016`, `TR-017`, `TR-018`.)*

---

## 3. Pending Recommendations (`Proposed`)

_None currently._

---

## 4. Recommendations Under Review (`Under Review`)

_None currently._

---

## 5. Approved but Unimplemented Recommendations (`Approved`)

_None currently._

---

## 6. Deferred Recommendations (`Deferred`)

_None currently._

---

## 7. Decisions and Dependencies

_None currently._
