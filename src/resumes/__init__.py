"""Resume ingestion and processing package."""

from resumes.ingest import extract_text_from_pdf, ingest_resume_file

__all__ = ["extract_text_from_pdf", "ingest_resume_file"]
