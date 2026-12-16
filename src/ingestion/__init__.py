"""End-to-end discovery ingestion pipeline."""

from ingestion.email_alerts import (
    EmailAlertPayload,
    RecruiterReplyPayload,
    classify_recruiter_reply,
    detect_email_portal,
    ingest_email_alert,
    parse_job_alert_email,
    process_recruiter_reply,
)
from ingestion.pipeline import (
    DiscoveryConfig,
    DiscoveryPipeline,
    DiscoveryRunSummary,
    SourceConfig,
    SourceRunError,
    build_adapters_from_config,
    load_discovery_config,
    summary_as_dict,
)

__all__ = [
    "DiscoveryConfig",
    "DiscoveryPipeline",
    "DiscoveryRunSummary",
    "EmailAlertPayload",
    "RecruiterReplyPayload",
    "SourceConfig",
    "SourceRunError",
    "build_adapters_from_config",
    "classify_recruiter_reply",
    "detect_email_portal",
    "ingest_email_alert",
    "load_discovery_config",
    "parse_job_alert_email",
    "process_recruiter_reply",
    "summary_as_dict",
]
