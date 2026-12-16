-- Migration 0002: Persistent TaskRouter idempotency cache (TR-007)

CREATE TABLE IF NOT EXISTS ai_idempotency_cache (
    task_name TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    routing_version TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    expires_at_utc TEXT NOT NULL,
    PRIMARY KEY (task_name, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idx_ai_idempotency_expires
    ON ai_idempotency_cache(expires_at_utc);
