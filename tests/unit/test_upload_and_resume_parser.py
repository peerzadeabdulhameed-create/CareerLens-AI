"""Unit and security tests for resume upload validation and PDF/TXT parsing."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image
from pypdf import PdfWriter

from careerlens.nlp.resume_parser import parse_resume_bytes
from careerlens.security.upload_guard import (
    UploadValidationError,
    save_validated_upload,
    validate_resume_upload,
)


def _build_minimal_text_pdf(lines: list[str]) -> bytes:
    """Create a valid PDF 1.4 document containing selectable Helvetica text lines."""
    escaped_ops = []
    y = 750
    for line in lines:
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        escaped_ops.append(f"BT /F1 12 Tf 50 {y} Td ({safe}) Tj ET")
        y -= 18
    stream_bytes = "\n".join(escaped_ops).encode("latin-1")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        (
            b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
        ),
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        ),
    ]

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)

    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
        .encode("ascii")
    )
    return buf.getvalue()


def _build_blank_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _build_image_only_pdf() -> bytes:
    img = Image.new("RGB", (300, 120), color=(255, 255, 255))
    out = io.BytesIO()
    img.save(out, format="PDF")
    return out.getvalue()


def _build_encrypted_pdf(password: str) -> bytes:
    reader_bytes = _build_minimal_text_pdf(["Confidential Python Developer Resume"])
    writer = PdfWriter(clone_from=io.BytesIO(reader_bytes))
    writer.encrypt(password)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_upload_guard_rejects_disallowed_oversized_empty_and_spoofed_files() -> None:
    """Upload guard enforces extension, size, path sanitization, and magic-byte rules."""
    with pytest.raises(UploadValidationError, match="Unsupported file type"):
        validate_resume_upload("malware.exe", b"MZ...")

    with pytest.raises(UploadValidationError, match="empty or invalid"):
        validate_resume_upload("   ", b"hello")

    with pytest.raises(UploadValidationError, match="0 bytes"):
        validate_resume_upload("resume.txt", b"")

    with pytest.raises(UploadValidationError, match="exceeds maximum limit"):
        validate_resume_upload("big.txt", b"a" * 1025, max_bytes=1024)

    # Spoofed PDF (HTML/text renamed to .pdf)
    with pytest.raises(UploadValidationError, match="%PDF-"):
        validate_resume_upload("spoofed.pdf", b"<script>alert(1)</script>")

    # Binary disguised as .txt
    with pytest.raises(UploadValidationError, match="binary"):
        validate_resume_upload("binary.txt", b"Python\x00\x01\x02\x03")


def test_upload_guard_sanitizes_paths_and_persists_safely(tmp_path: Path) -> None:
    """Path traversal filenames are stripped and UUID files persist strictly in uploads_dir."""
    payload = b"Python SQL FastAPI Backend Developer with 2 years experience in Bengaluru"
    validated = validate_resume_upload("../../secret/resume.txt", payload, user_id=7)

    assert validated.original_filename == "resume.txt"
    assert validated.stored_filename.startswith("u7_")
    assert validated.stored_filename.endswith(".txt")
    assert validated.file_ext == ".txt"
    assert validated.mime_type == "text/plain"
    assert validated.file_size_bytes == len(payload)

    saved_path = save_validated_upload(validated, tmp_path / "uploads")
    assert saved_path.is_file()
    assert saved_path.read_bytes() == payload

    escaped = validated.model_copy(update={"stored_filename": "../escape.txt"})
    with pytest.raises(UploadValidationError, match="escapes"):
        save_validated_upload(escaped, tmp_path / "uploads")


def test_parse_txt_resume_success_cp1252_and_empty_detection() -> None:
    """TXT parser handles UTF-8, Windows-1252 fallback, and empty/short files honestly."""
    txt = (
        b"Rohan Kulkarni\n"
        b"Skills: Python, FastAPI, PostgreSQL, Docker, Git\n"
        b"Experience: 2 years Backend Developer in Pune India\n"
        b"Education: B.Tech Computer Science\n"
    )
    res = parse_resume_bytes(txt, file_ext=".txt")
    assert res.extraction_status == "success"
    assert res.extractor_used == "text_utf8"
    assert res.word_count >= 15
    assert "FastAPI" in res.extracted_text

    # Windows-1252 currency/em-dash bytes fallback cleanly
    cp1252_bytes = (
        "Ananya Rao \u2014 Data Analyst\n"
        "Skills: SQL Python Tableau PowerBI Excel Statistics Bengaluru India\n"
    ).encode("cp1252")
    cp_res = parse_resume_bytes(cp1252_bytes, file_ext=".txt")
    assert cp_res.extraction_status == "success"
    assert cp_res.extractor_used == "text_cp1252"
    assert any("Windows-1252" in w for w in cp_res.warnings)

    # Whitespace-only or too-short TXT must be flagged empty_or_scanned
    empty_res = parse_resume_bytes(b"   \n\t  ", file_ext=".txt")
    assert empty_res.extraction_status == "empty_or_scanned"
    assert empty_res.word_count == 0

    short_res = parse_resume_bytes(b"Python developer", file_ext=".txt")
    assert short_res.extraction_status == "empty_or_scanned"
    assert short_res.word_count == 2


def test_parse_pdf_resume_text_scanned_encrypted_and_corrupted() -> None:
    """PDF parser extracts selectable text and detects scanned, encrypted, and broken PDFs."""
    text_pdf = _build_minimal_text_pdf(
        [
            "Vikram Patel - Cloud and DevOps Engineer in Hyderabad",
            "Skills: AWS, Docker, Kubernetes, Terraform, Linux, Python, CI CD",
            "Experience: 3 years managing production cloud infrastructure.",
        ]
    )
    res = parse_resume_bytes(text_pdf, file_ext=".pdf")
    assert res.extraction_status == "success"
    assert res.page_count == 1
    assert res.word_count >= 15
    assert "Kubernetes" in res.extracted_text

    # Blank PDF -> empty_or_scanned
    blank_res = parse_resume_bytes(_build_blank_pdf(), file_ext=".pdf")
    assert blank_res.extraction_status == "empty_or_scanned"
    assert blank_res.word_count == 0
    assert any("OCR is not enabled" in w for w in blank_res.warnings)

    # Raster image-only PDF -> empty_or_scanned (no fake OCR)
    scanned_res = parse_resume_bytes(_build_image_only_pdf(), file_ext=".pdf")
    assert scanned_res.extraction_status == "empty_or_scanned"
    assert scanned_res.word_count == 0

    # Encrypted PDF -> failed with explicit message
    enc_res = parse_resume_bytes(_build_encrypted_pdf("pass123"), file_ext=".pdf")
    assert enc_res.extraction_status == "failed"
    assert enc_res.error_message is not None
    assert "encrypted" in enc_res.error_message.lower()

    # Corrupted PDF bytes -> failed clearly
    broken_res = parse_resume_bytes(b"%PDF-1.4\ncorrupted_stream_bytes", file_ext=".pdf")
    assert broken_res.extraction_status == "failed"
    assert broken_res.error_message is not None

    # Empty bytes -> failed clearly
    zero_res = parse_resume_bytes(b"", file_ext=".pdf")
    assert zero_res.extraction_status == "failed"
