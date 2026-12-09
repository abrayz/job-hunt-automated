-- 0001_initial_schema.sql
-- Initial SQLite schema for Job Search Automation (Version 3.0)

-- ============================================================================
-- Candidate and Resume Data
-- ============================================================================

CREATE TABLE IF NOT EXISTS candidate_profiles (
    id TEXT PRIMARY KEY,
    full_name TEXT,
    current_designation TEXT,
    total_experience_years REAL,
    notice_period_days INTEGER,
    target_roles_json TEXT NOT NULL DEFAULT '[]',
    preferred_locations_json TEXT NOT NULL DEFAULT '[]',
    work_mode_preferences_json TEXT NOT NULL DEFAULT '[]',
    relocation_willing INTEGER,
    min_compensation_inr_lpa REAL,
    verified_against_resume_id TEXT,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS candidate_skills (
    id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES candidate_profiles(id) ON DELETE CASCADE,
    skill_name TEXT NOT NULL,
    proficiency TEXT NOT NULL CHECK (
        proficiency IN ('production', 'practical', 'limited_exposure', 'learning')
    ),
    years_used REAL,
    verified INTEGER NOT NULL DEFAULT 1,
    notes TEXT,
    created_at_utc TEXT NOT NULL,
    UNIQUE (candidate_id, skill_name)
);

CREATE TABLE IF NOT EXISTS candidate_experience (
    id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES candidate_profiles(id) ON DELETE CASCADE,
    employer TEXT NOT NULL,
    title TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT,
    is_current INTEGER NOT NULL DEFAULT 0,
    summary TEXT,
    verified_achievements_json TEXT NOT NULL DEFAULT '[]',
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resumes (
    id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES candidate_profiles(id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    page_count INTEGER,
    raw_text TEXT NOT NULL,
    parsed_json TEXT,
    is_master INTEGER NOT NULL DEFAULT 0,
    ingested_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resume_versions (
    id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES candidate_profiles(id) ON DELETE CASCADE,
    base_resume_id TEXT REFERENCES resumes(id) ON DELETE SET NULL,
    job_id TEXT,
    positioning_type TEXT NOT NULL CHECK (positioning_type IN ('primary', 'alternative')),
    positioning_focus TEXT,
    content_markdown TEXT NOT NULL,
    source_facts_json TEXT NOT NULL DEFAULT '[]',
    model_run_id TEXT,
    factual_validation_passed INTEGER NOT NULL DEFAULT 0,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resume_facts (
    id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES candidate_profiles(id) ON DELETE CASCADE,
    source_resume_id TEXT REFERENCES resumes(id) ON DELETE SET NULL,
    fact_category TEXT NOT NULL,
    fact_text TEXT NOT NULL,
    proficiency TEXT CHECK (
        proficiency IS NULL OR proficiency IN ('production', 'practical', 'limited_exposure', 'learning')
    ),
    verified INTEGER NOT NULL DEFAULT 1,
    created_at_utc TEXT NOT NULL
);

-- ============================================================================
-- Job Discovery, Normalisation, and Evaluation
-- ============================================================================

CREATE TABLE IF NOT EXISTS companies (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    website_url TEXT,
    career_page_url TEXT,
    ats_platform TEXT,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    dedup_key TEXT NOT NULL UNIQUE,
    company_id TEXT REFERENCES companies(id) ON DELETE SET NULL,
    company_name TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT,
    work_mode TEXT NOT NULL DEFAULT 'unspecified' CHECK (
        work_mode IN ('remote', 'hybrid', 'onsite', 'unspecified')
    ),
    min_experience_years REAL,
    max_experience_years REAL,
    salary_min_inr_lpa REAL,
    salary_max_inr_lpa REAL,
    employment_type TEXT,
    required_skills_json TEXT NOT NULL DEFAULT '[]',
    description TEXT NOT NULL,
    primary_url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'expired', 'closed', 'duplicate')),
    published_at_utc TEXT,
    discovered_at_utc TEXT NOT NULL,
    last_seen_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_sources (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    source_name TEXT NOT NULL,
    external_job_id TEXT,
    source_url TEXT NOT NULL,
    raw_payload_json TEXT,
    discovered_at_utc TEXT NOT NULL,
    last_seen_at_utc TEXT NOT NULL,
    UNIQUE (source_name, source_url)
);

CREATE TABLE IF NOT EXISTS job_evaluations (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    candidate_id TEXT NOT NULL REFERENCES candidate_profiles(id) ON DELETE CASCADE,
    scoring_version TEXT NOT NULL,
    overall_score REAL NOT NULL,
    should_apply INTEGER NOT NULL,
    mismatch_flags_json TEXT NOT NULL DEFAULT '[]',
    uncertain_items_json TEXT NOT NULL DEFAULT '[]',
    explanation TEXT NOT NULL,
    model_run_id TEXT,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_skill_matches (
    id TEXT PRIMARY KEY,
    evaluation_id TEXT NOT NULL REFERENCES job_evaluations(id) ON DELETE CASCADE,
    skill_name TEXT NOT NULL,
    match_status TEXT NOT NULL CHECK (
        match_status IN ('matched_production', 'matched_practical', 'limited_exposure', 'missing')
    ),
    weight REAL
);

-- ============================================================================
-- Application Packages, Approval Queue, and Tracking
-- ============================================================================

CREATE TABLE IF NOT EXISTS application_packages (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    candidate_id TEXT NOT NULL REFERENCES candidate_profiles(id) ON DELETE CASCADE,
    primary_resume_version_id TEXT NOT NULL REFERENCES resume_versions(id),
    alternative_resume_version_id TEXT REFERENCES resume_versions(id),
    cover_letter_text TEXT,
    application_notes TEXT,
    recommended_positioning TEXT NOT NULL,
    factual_validation_passed INTEGER NOT NULL DEFAULT 0,
    approval_status TEXT NOT NULL DEFAULT 'pending_approval' CHECK (
        approval_status IN ('pending_approval', 'approved', 'rejected')
    ),
    approved_by TEXT,
    approved_at_utc TEXT,
    rejection_reason TEXT,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    candidate_id TEXT NOT NULL REFERENCES candidate_profiles(id) ON DELETE CASCADE,
    package_id TEXT NOT NULL REFERENCES application_packages(id),
    selected_resume_version_id TEXT NOT NULL REFERENCES resume_versions(id),
    status TEXT NOT NULL DEFAULT 'draft' CHECK (
        status IN ('draft', 'pending_approval', 'approved', 'rejected', 'submitted', 'interview', 'offer', 'closed')
    ),
    human_approved INTEGER NOT NULL DEFAULT 0,
    submitted_at_utc TEXT,
    employer_response_status TEXT,
    notes TEXT,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    UNIQUE (job_id, candidate_id),
    CHECK (status != 'submitted' OR human_approved = 1)
);

CREATE TABLE IF NOT EXISTS application_events (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    event_data_json TEXT NOT NULL DEFAULT '{}',
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS application_feedback (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    evidence_type TEXT NOT NULL CHECK (
        evidence_type IN ('candidate_preference', 'candidate_decision', 'employer_outcome')
    ),
    outcome TEXT NOT NULL,
    notes TEXT,
    created_at_utc TEXT NOT NULL
);

-- ============================================================================
-- Model-Agnostic AI Infrastructure & Performance Registry
-- ============================================================================

CREATE TABLE IF NOT EXISTS ai_providers (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_models (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL REFERENCES ai_providers(id) ON DELETE CASCADE,
    model_id TEXT NOT NULL,
    display_name TEXT,
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    supports_structured_output INTEGER,
    context_limit INTEGER,
    availability_status TEXT NOT NULL DEFAULT 'unverified',
    approved_for_production INTEGER NOT NULL DEFAULT 0,
    last_tested_at_utc TEXT,
    created_at_utc TEXT NOT NULL,
    UNIQUE (provider_id, model_id)
);

CREATE TABLE IF NOT EXISTS ai_routing_versions (
    version TEXT PRIMARY KEY,
    config_json TEXT NOT NULL,
    approved_by TEXT,
    rollback_from_version TEXT,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_task_configs (
    id TEXT PRIMARY KEY,
    routing_version TEXT NOT NULL REFERENCES ai_routing_versions(version) ON DELETE CASCADE,
    task_name TEXT NOT NULL,
    preferred_provider TEXT NOT NULL,
    preferred_model TEXT NOT NULL,
    fallback_provider TEXT,
    fallback_model TEXT,
    quality_threshold REAL NOT NULL,
    max_retries INTEGER NOT NULL,
    timeout_seconds INTEGER NOT NULL,
    require_validation INTEGER NOT NULL DEFAULT 0,
    UNIQUE (routing_version, task_name)
);

CREATE TABLE IF NOT EXISTS ai_model_runs (
    id TEXT PRIMARY KEY,
    task_name TEXT NOT NULL,
    provider_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL,
    application_id TEXT REFERENCES applications(id) ON DELETE SET NULL,
    application_package_id TEXT REFERENCES application_packages(id) ON DELETE SET NULL,
    prompt_version TEXT,
    routing_version TEXT,
    started_at_utc TEXT NOT NULL,
    completed_at_utc TEXT,
    latency_ms INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    total_tokens INTEGER,
    estimated_cost REAL,
    actual_cost REAL,
    cost_currency TEXT NOT NULL DEFAULT 'USD',
    cost_type TEXT NOT NULL DEFAULT 'unavailable' CHECK (
        cost_type IN ('actual', 'estimated', 'unavailable')
    ),
    status TEXT NOT NULL CHECK (
        status IN ('success', 'fallback_success', 'failure', 'validation_failure')
    ),
    retry_count INTEGER NOT NULL DEFAULT 0,
    fallback_used INTEGER NOT NULL DEFAULT 0,
    fallback_reason TEXT,
    validation_score REAL,
    validation_status TEXT,
    error_category TEXT,
    request_correlation_id TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_pricing_history (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    effective_from_utc TEXT NOT NULL,
    effective_to_utc TEXT,
    input_cost_per_1m REAL NOT NULL,
    output_cost_per_1m REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    is_free_tier INTEGER NOT NULL DEFAULT 0,
    notes TEXT,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_evaluations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    task_name TEXT NOT NULL,
    dataset_version TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_evaluation_results (
    id TEXT PRIMARY KEY,
    evaluation_id TEXT NOT NULL REFERENCES ai_evaluations(id) ON DELETE CASCADE,
    model_run_id TEXT NOT NULL REFERENCES ai_model_runs(id) ON DELETE CASCADE,
    sample_id TEXT NOT NULL,
    quality_score REAL,
    passed INTEGER NOT NULL,
    notes TEXT,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_validation_results (
    id TEXT PRIMARY KEY,
    model_run_id TEXT NOT NULL REFERENCES ai_model_runs(id) ON DELETE CASCADE,
    validator_name TEXT NOT NULL,
    passed INTEGER NOT NULL,
    score REAL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_routing_proposals (
    id TEXT PRIMARY KEY,
    task_name TEXT NOT NULL,
    current_routing_version TEXT NOT NULL,
    proposed_provider TEXT NOT NULL,
    proposed_model TEXT NOT NULL,
    rationale TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_approval' CHECK (
        status IN ('pending_approval', 'approved', 'rejected', 'rolled_back')
    ),
    approved_by TEXT,
    approved_at_utc TEXT,
    resulting_routing_version TEXT,
    created_at_utc TEXT NOT NULL
);

-- ============================================================================
-- System, Experiments, and Workflow Tracking
-- ============================================================================

CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY,
    related_entity_type TEXT NOT NULL,
    related_entity_id TEXT NOT NULL,
    category TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS experiments (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    hypothesis TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned',
    results_json TEXT,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_runs (
    id TEXT PRIMARY KEY,
    workflow_name TEXT NOT NULL,
    trigger_source TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at_utc TEXT NOT NULL,
    completed_at_utc TEXT,
    summary_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS system_events (
    id TEXT PRIMARY KEY,
    event_level TEXT NOT NULL,
    component TEXT NOT NULL,
    message TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at_utc TEXT NOT NULL
);

-- ============================================================================
-- Indexes for Frequent Queries
-- ============================================================================

CREATE INDEX IF NOT EXISTS idx_jobs_dedup_key ON jobs(dedup_key);
CREATE INDEX IF NOT EXISTS idx_jobs_discovered_at ON jobs(discovered_at_utc);
CREATE INDEX IF NOT EXISTS idx_job_sources_lookup ON job_sources(source_name, external_job_id);
CREATE INDEX IF NOT EXISTS idx_job_evaluations_score ON job_evaluations(job_id, overall_score);
CREATE INDEX IF NOT EXISTS idx_app_packages_status ON application_packages(job_id, approval_status);
CREATE INDEX IF NOT EXISTS idx_applications_status ON applications(status);
CREATE INDEX IF NOT EXISTS idx_ai_runs_task_model ON ai_model_runs(task_name, provider_id, model_id, created_at_utc);
CREATE INDEX IF NOT EXISTS idx_ai_runs_correlation ON ai_model_runs(request_correlation_id);
CREATE INDEX IF NOT EXISTS idx_ai_runs_job ON ai_model_runs(job_id);
