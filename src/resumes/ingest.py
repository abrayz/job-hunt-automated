"""Local PDF resume extraction and SQLite ingestion helper."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from core.contracts import CandidateProfile
from database.repositories.candidates import CandidateRepository


def extract_text_from_pdf(pdf_path: str | Path) -> tuple[str, int]:
    """Extract text and page count from a local PDF file using pypdf."""
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"Resume PDF not found: {path}")

    reader = PdfReader(str(path))
    pages_text: list[str] = []
    for page in reader.pages:
        pages_text.append(page.extract_text() or "")
    return "\n".join(pages_text).strip(), len(reader.pages)


def ingest_resume_file(
    repo: CandidateRepository,
    candidate_id: str,
    file_path: str | Path,
    *,
    is_master: bool = False,
) -> dict[str, Any]:
    """Ingest a local PDF resume into SQLite without printing or returning raw text."""
    path = Path(file_path)
    raw_bytes = path.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    raw_text, page_count = extract_text_from_pdf(path)

    if repo.get_profile(candidate_id) is None:
        repo.upsert_profile(CandidateProfile(id=candidate_id))

    resume_id = repo.save_resume(
        candidate_id=candidate_id,
        file_name=path.name,
        file_path=str(path),
        file_sha256=file_sha256,
        page_count=page_count,
        raw_text=raw_text,
        is_master=is_master,
    )
    return {
        "resume_id": resume_id,
        "candidate_id": candidate_id,
        "file_name": path.name,
        "sha256": file_sha256,
        "page_count": page_count,
        "char_count": len(raw_text),
        "is_master": is_master,
    }
