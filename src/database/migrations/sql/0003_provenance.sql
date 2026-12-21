-- Migration 0003: Candidate & package provenance for ai_model_runs, resume_versions, and application_packages (TR-019)

ALTER TABLE ai_model_runs ADD COLUMN candidate_id TEXT;
ALTER TABLE resume_versions ADD COLUMN validation_model_run_id TEXT REFERENCES ai_model_runs(id) ON DELETE SET NULL;
ALTER TABLE application_packages ADD COLUMN cover_letter_model_run_id TEXT REFERENCES ai_model_runs(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_ai_model_runs_candidate
    ON ai_model_runs(candidate_id, task_name);
