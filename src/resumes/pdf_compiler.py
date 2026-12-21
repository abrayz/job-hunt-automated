"""Pure-Python single-column ATS-safe PDF 1.4 compiler for tailored resumes (TR-021)."""

from __future__ import annotations

import re
import textwrap
from pathlib import Path

from core.config import load_yaml_config

_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_UNICODE_REPLACEMENTS = {
    "\u2013": "-",
    "\u2014": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2022": "-",
    "\u2026": "...",
    "\u00a0": " ",
}


def _to_pdf_ascii(text: str) -> str:
    cleaned = text
    for src, dst in _UNICODE_REPLACEMENTS.items():
        cleaned = cleaned.replace(src, dst)
    cleaned = _MD_BOLD_RE.sub(r"\1", cleaned)
    return cleaned.encode("latin-1", errors="replace").decode("latin-1")


def _pdf_escape(text: str) -> str:
    return (
        _to_pdf_ascii(text)
        .replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def load_local_contact_header(profile_yaml_path: Path | str | None) -> str | None:
    """Load optional contact fields from local gitignored YAML without exposing them to LLMs."""
    if profile_yaml_path is None:
        return None
    path = Path(profile_yaml_path)
    if not path.exists():
        return None
    try:
        data = load_yaml_config(path)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    fields = (
        data.get("contact_email"),
        data.get("contact_phone"),
        data.get("location"),
        data.get("linkedin_url"),
        data.get("github_url"),
    )
    parts = [str(f).strip() for f in fields if f and str(f).strip()]
    return " | ".join(parts) if parts else None


def _build_pdf_document(pages_commands: list[str]) -> bytes:
    """Assemble valid PDF 1.4 bytes with accurate xref offsets."""
    # Object 1: Catalog
    # Object 2: Pages
    # Object 3: Font F1 (Helvetica)
    # Object 4: Font F2 (Helvetica-Bold)
    # Then for each page: Page obj + Content stream obj
    objects: list[bytes] = []
    page_obj_ids: list[int] = []

    next_id = 5
    page_objects: list[tuple[int, bytes, int, bytes]] = []
    for cmds in pages_commands:
        page_id = next_id
        content_id = next_id + 1
        next_id += 2
        page_obj_ids.append(page_id)
        stream_bytes = cmds.encode("latin-1")
        page_body = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("ascii")
        content_body = (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )
        page_objects.append((page_id, page_body, content_id, content_body))

    kids_ref = " ".join(f"{pid} 0 R" for pid in page_obj_ids)
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(
        f"<< /Type /Pages /Kids [ {kids_ref} ] /Count {len(page_obj_ids)} >>".encode("ascii")
    )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>")

    for _pid, page_body, _cid, content_body in page_objects:
        objects.append(page_body)
        objects.append(content_body)

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    out.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def compile_markdown_to_ats_pdf(
    markdown_text: str,
    output_path: Path | str,
    *,
    contact_line: str | None = None,
) -> Path:
    """Compile tailored resume Markdown into a clean, single-column ATS-safe PDF."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    margin_x = 46.0
    page_top = 746.0
    page_bottom = 48.0
    y = page_top
    pages: list[list[str]] = [[]]
    contact_inserted = False

    def _new_page() -> None:
        nonlocal y
        pages.append([])
        y = page_top

    def _ensure_space(height: float) -> None:
        if y - height < page_bottom and pages[-1]:
            _new_page()

    def _draw_text(
        text: str,
        *,
        font: str = "F1",
        size: float = 9.5,
        x: float = margin_x,
        leading: float = 13.0,
    ) -> None:
        nonlocal y
        _ensure_space(leading)
        escaped = _pdf_escape(text)
        pages[-1].append(f"BT /{font} {size:.1f} Tf 1 0 0 1 {x:.1f} {y:.1f} Tm ({escaped}) Tj ET")
        y -= leading

    def _draw_rule() -> None:
        nonlocal y
        _ensure_space(8.0)
        pages[-1].append(
            f"0.6 w 0.35 0.35 0.35 RG {margin_x:.1f} {y + 2:.1f} m "
            f"{612.0 - margin_x:.1f} {y + 2:.1f} l S"
        )
        y -= 8.0

    for raw_line in markdown_text.splitlines():
        line = raw_line.strip()
        if not line:
            y -= 4.0
            continue

        if line.startswith("# "):
            _draw_text(line[2:].strip(), font="F2", size=16.0, leading=20.0)
            if contact_line and not contact_inserted:
                contact_inserted = True
                for wrapped in textwrap.wrap(_to_pdf_ascii(contact_line), width=95) or [""]:
                    _draw_text(wrapped, font="F1", size=8.8, leading=11.5)
            _draw_rule()
        elif line.startswith("## "):
            y -= 4.0
            _draw_text(line[3:].strip().upper(), font="F2", size=11.0, leading=14.0)
            _draw_rule()
        elif line.startswith("### "):
            y -= 2.0
            for wrapped in textwrap.wrap(_to_pdf_ascii(line[4:].strip()), width=86) or [""]:
                _draw_text(wrapped, font="F2", size=9.8, leading=13.0)
        elif line.startswith(("- ", "* ")):
            bullet_body = _to_pdf_ascii(line[2:].strip())
            wrapped_lines = textwrap.wrap(bullet_body, width=88) or [""]
            for idx, wline in enumerate(wrapped_lines):
                prefix = "- " if idx == 0 else "  "
                _draw_text(
                    f"{prefix}{wline}",
                    font="F1",
                    size=9.2,
                    x=margin_x + 8.0,
                    leading=12.2,
                )
        else:
            plain = _to_pdf_ascii(line)
            for wrapped in textwrap.wrap(plain, width=94) or [""]:
                _draw_text(wrapped, font="F1", size=9.3, leading=12.5)

    page_streams = ["\n".join(cmds) for cmds in pages if cmds]
    if not page_streams:
        page_streams = ["BT /F1 10.0 Tf 46.0 740.0 Td (Resume) Tj ET"]

    pdf_bytes = _build_pdf_document(page_streams)
    target.write_bytes(pdf_bytes)
    return target
