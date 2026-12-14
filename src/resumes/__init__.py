"""Resume ingestion, PII redaction, fact parsing, tailoring, and validation."""

from resumes.ingest import extract_text_from_pdf, ingest_resume_file
from resumes.parser import VerifiedFact, parse_candidate_facts, sync_resume_facts_to_db
from resumes.pii import PIIRedactionMap, redact_contact_pii, rehydrate_contact_pii
from resumes.tailor import (
    CoverLetterAIOutput,
    GeneratedResumeDraft,
    ResumeTailor,
    ResumeTailoringAIOutput,
    TailoredBulletAI,
)
from resumes.validator import (
    FactualValidationResult,
    ResumeValidationAIOutput,
    ValidationIssue,
    validate_cover_letter_claims,
    validate_resume_claims,
    validate_resume_with_ai,
)

__all__ = [
    "CoverLetterAIOutput",
    "FactualValidationResult",
    "GeneratedResumeDraft",
    "PIIRedactionMap",
    "ResumeTailor",
    "ResumeTailoringAIOutput",
    "ResumeValidationAIOutput",
    "TailoredBulletAI",
    "ValidationIssue",
    "VerifiedFact",
    "extract_text_from_pdf",
    "ingest_resume_file",
    "parse_candidate_facts",
    "redact_contact_pii",
    "rehydrate_contact_pii",
    "sync_resume_facts_to_db",
    "validate_cover_letter_claims",
    "validate_resume_claims",
    "validate_resume_with_ai",
]
