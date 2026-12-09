"""Tests for local PDF resume ingestion using a synthetic generated PDF."""

from __future__ import annotations

from pathlib import Path

from database.connection import DatabaseManager
from database.migrations.runner import MigrationRunner
from database.repositories.candidates import CandidateRepository
from resumes.ingest import ingest_resume_file


def _build_minimal_pdf(text: str) -> bytes:
    """Create a minimal valid single-page PDF containing synthetic text."""
    stream_content = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n"
        ),
        (
            f"4 0 obj\n<< /Length {len(stream_content)} >>\nstream\n".encode("latin-1")
            + stream_content
            + b"\nendstream\nendobj\n"
        ),
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    header = b"%PDF-1.4\n"
    offsets: list[int] = []
    body = bytearray(header)
    for obj in objects:
        offsets.append(len(body))
        body.extend(obj)
    xref_pos = len(body)
    body.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for offset in offsets:
        body.extend(f"{offset:010d} 00000 n \n".encode("latin-1"))
    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n"
    )
    body.extend(trailer.encode("latin-1"))
    return bytes(body)


def test_ingest_synthetic_pdf_resume(tmp_path: Path) -> None:
    pdf_path = tmp_path / "synthetic_resume.pdf"
    pdf_path.write_bytes(_build_minimal_pdf("Synthetic DevOps Engineer Kubernetes Linux"))

    db = DatabaseManager(":memory:")
    try:
        MigrationRunner(db).apply_pending()
        repo = CandidateRepository(db)
        summary = ingest_resume_file(repo, "cand_synthetic", pdf_path)

        assert summary["page_count"] == 1
        assert summary["char_count"] > 0
        assert summary["file_name"] == "synthetic_resume.pdf"
        stored = repo.get_resume(summary["resume_id"])
        assert stored is not None
        assert "Synthetic DevOps Engineer" in stored["raw_text"]
    finally:
        db.close()
