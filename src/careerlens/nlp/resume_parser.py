"""PDF and TXT resume text extraction with honest empty/scanned and error detection."""

from __future__ import annotations

import io
import re
from typing import Literal

import pdfplumber
from pydantic import BaseModel, ConfigDict
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from careerlens.constants import MIN_EXTRACTABLE_WORDS

_MULTI_SPACE_RE = re.compile(r"[ \t\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")


def count_words(text: str) -> int:
    """Return canonical whitespace-delimited word count consistently across all views."""
    normalized = text.strip()
    return len(normalized.split()) if normalized else 0


class ParsedResumeResult(BaseModel):
    """Structured result of resume text extraction with explicit status & diagnostics."""

    model_config = ConfigDict(frozen=True)

    extraction_status: Literal["success", "empty_or_scanned", "failed"]
    extracted_text: str
    word_count: int
    page_count: int
    extractor_used: Literal["pypdf", "pdfplumber", "text_utf8", "text_cp1252", "none"]
    warnings: tuple[str, ...] = ()
    error_message: str | None = None


def _normalize_text(raw: str) -> str:
    """Normalize line endings and repeated spaces while preserving section line structure."""
    text = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    lines = [_MULTI_SPACE_RE.sub(" ", line).strip() for line in text.split("\n")]
    joined = "\n".join(lines).strip()
    return _MULTI_NEWLINE_RE.sub("\n\n", joined)


def _count_words(text: str) -> int:
    return count_words(text)


def _parse_txt_bytes(content: bytes, *, min_words: int) -> ParsedResumeResult:
    warnings: list[str] = []
    extractor_used: Literal["text_utf8", "text_cp1252"] = "text_utf8"
    try:
        raw_text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            raw_text = content.decode("cp1252")
            extractor_used = "text_cp1252"
            warnings.append("Decoded text resume using Windows-1252 fallback encoding.")
        except UnicodeDecodeError as exc:
            return ParsedResumeResult(
                extraction_status="failed",
                extracted_text="",
                word_count=0,
                page_count=1,
                extractor_used="none",
                warnings=(),
                error_message=f"Unable to decode text file as UTF-8 or Windows-1252: {exc}",
            )

    normalized = _normalize_text(raw_text)
    words = _count_words(normalized)
    if words == 0:
        warnings.append("Text document contains no extractable words.")
        return ParsedResumeResult(
            extraction_status="empty_or_scanned",
            extracted_text="",
            word_count=0,
            page_count=1,
            extractor_used=extractor_used,
            warnings=tuple(warnings),
        )

    if words < min_words:
        warnings.append(
            f"Resume contains only {words} words (minimum {min_words} recommended for analysis)."
        )
        return ParsedResumeResult(
            extraction_status="empty_or_scanned",
            extracted_text=normalized,
            word_count=words,
            page_count=1,
            extractor_used=extractor_used,
            warnings=tuple(warnings),
        )

    return ParsedResumeResult(
        extraction_status="success",
        extracted_text=normalized,
        word_count=words,
        page_count=1,
        extractor_used=extractor_used,
        warnings=tuple(warnings),
    )


def _extract_with_pypdf(content: bytes) -> tuple[str, int, list[str], str | None]:
    """Extract PDF text via pypdf; returns (text, pages, warnings, fatal_error)."""
    warnings: list[str] = []
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            try:
                decrypt_res = reader.decrypt("")
            except Exception:
                decrypt_res = 0
            if not decrypt_res:
                return (
                    "",
                    0,
                    warnings,
                    "PDF is encrypted or password-protected. Please upload an unlocked PDF.",
                )
            warnings.append("Opened owner-restricted PDF with empty user password.")

        page_count = len(reader.pages)
        chunks = [page.extract_text() or "" for page in reader.pages]
        return _normalize_text("\n\n".join(chunks)), page_count, warnings, None
    except PdfReadError as exc:
        return "", 0, warnings, f"Corrupted or unreadable PDF structure: {exc}"
    except Exception as exc:
        return "", 0, warnings, f"Unexpected pypdf extraction failure: {exc}"


def _group_words_into_lines(words: list[dict[str, float | str]]) -> list[str]:
    """Reconstruct ordered text lines from positioned PDF words."""
    if not words:
        return []
    ordered = sorted(words, key=lambda w: (round(float(w["top"]) / 4.0), float(w["x0"])))
    lines: list[list[dict[str, float | str]]] = []
    for w in ordered:
        w_top = float(w["top"])
        if not lines or abs(w_top - float(lines[-1][0]["top"])) > 5.0:
            lines.append([w])
        else:
            lines[-1].append(w)
    out: list[str] = []
    for ln in lines:
        ln.sort(key=lambda w: float(w["x0"]))
        txt = " ".join(str(w["text"]).strip() for w in ln if str(w["text"]).strip())
        if txt:
            out.append(txt)
    return out


def _extract_page_text_layout_aware(page: pdfplumber.page.Page) -> tuple[str, bool]:
    """Extract PDF page text separating two-column blocks when bounding boxes indicate columns."""
    raw_words = page.extract_words(keep_blank_chars=False) or []
    width = float(page.width or 0.0)
    if width >= 300.0 and len(raw_words) >= 16:
        mid = width * 0.46
        gutter_lo = width * 0.42
        gutter_hi = width * 0.56
        left_words = [w for w in raw_words if float(w["x1"]) <= gutter_hi]
        right_words = [w for w in raw_words if float(w["x0"]) >= gutter_lo]
        spanning = [
            w for w in raw_words if float(w["x0"]) < gutter_lo and float(w["x1"]) > gutter_hi
        ]
        # Detect clean 2-column resume split (significant text in both columns, low mid crossing)
        if (
            len(left_words) >= 6
            and len(right_words) >= 6
            and len(left_words) / len(raw_words) >= 0.22
            and len(right_words) / len(raw_words) >= 0.22
            and len(spanning) / len(raw_words) <= 0.12
        ):
            true_left = [w for w in raw_words if float(w["x0"]) < mid]
            true_right = [w for w in raw_words if float(w["x0"]) >= mid]
            left_lines = _group_words_into_lines(true_left)
            right_lines = _group_words_into_lines(true_right)
            combined = "\n".join([*left_lines, "", *right_lines]).strip()
            if combined:
                return combined, True
    return (page.extract_text() or ""), False


def _extract_with_pdfplumber(content: bytes) -> tuple[str, int, bool, str | None]:
    """Layout-aware PDF text extraction via pdfplumber for multi-column or complex layouts."""
    try:
        used_multicol = False
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            page_count = len(pdf.pages)
            chunks: list[str] = []
            for page in pdf.pages:
                p_text, is_col = _extract_page_text_layout_aware(page)
                used_multicol = used_multicol or is_col
                chunks.append(p_text)
        return _normalize_text("\n\n".join(chunks)), page_count, used_multicol, None
    except Exception as exc:
        return "", 0, False, f"pdfplumber extraction failed: {exc}"


def parse_resume_bytes(
    content: bytes,
    *,
    file_ext: Literal[".pdf", ".txt"],
    min_words: int = MIN_EXTRACTABLE_WORDS,
) -> ParsedResumeResult:
    """Extract readable text from .pdf or .txt bytes with honest status reporting."""
    if not content:
        return ParsedResumeResult(
            extraction_status="failed",
            extracted_text="",
            word_count=0,
            page_count=0,
            extractor_used="none",
            error_message="Cannot parse empty file bytes.",
        )

    if file_ext == ".txt":
        return _parse_txt_bytes(content, min_words=min_words)

    pypdf_text, pypdf_pages, warnings, pypdf_error = _extract_with_pypdf(content)
    if pypdf_error and "encrypted" in pypdf_error.lower():
        return ParsedResumeResult(
            extraction_status="failed",
            extracted_text="",
            word_count=0,
            page_count=pypdf_pages,
            extractor_used="none",
            warnings=tuple(warnings),
            error_message=pypdf_error,
        )

    pypdf_words = _count_words(pypdf_text)
    chosen_text = pypdf_text
    chosen_words = pypdf_words
    chosen_pages = pypdf_pages
    extractor_used: Literal["pypdf", "pdfplumber", "none"] = (
        "none" if pypdf_error else "pypdf"
    )

    avg_chars_per_page = (len(pypdf_text) / pypdf_pages) if pypdf_pages > 0 else 0.0
    needs_fallback = bool(pypdf_error) or pypdf_words < min_words or avg_chars_per_page < 40.0

    plumber_text, plumber_pages, is_multicol, plumber_error = _extract_with_pdfplumber(content)
    plumber_words = _count_words(plumber_text)

    if not plumber_error and (
        is_multicol
        or (needs_fallback and (plumber_words > chosen_words or pypdf_error))
    ):
        chosen_text = plumber_text
        chosen_words = plumber_words
        chosen_pages = plumber_pages or chosen_pages
        extractor_used = "pdfplumber"
        warnings.append(
            "Used multi-column pdfplumber layout reconstruction."
            if is_multicol
            else "Used pdfplumber layout extraction fallback."
        )
    elif pypdf_error and plumber_error:
        return ParsedResumeResult(
            extraction_status="failed",
            extracted_text="",
            word_count=0,
            page_count=0,
            extractor_used="none",
            warnings=tuple(warnings),
            error_message=f"{pypdf_error} ({plumber_error})",
        )

    if chosen_pages == 0 and chosen_words == 0:
        return ParsedResumeResult(
            extraction_status="failed",
            extracted_text="",
            word_count=0,
            page_count=0,
            extractor_used="none",
            warnings=tuple(warnings),
            error_message="PDF contains zero readable pages.",
        )

    if chosen_words < min_words:
        warnings.append(
            "No sufficient selectable text detected (likely a scanned image-only PDF). "
            "OCR is not enabled; please upload a text-based PDF or .txt resume."
        )
        return ParsedResumeResult(
            extraction_status="empty_or_scanned",
            extracted_text=chosen_text,
            word_count=chosen_words,
            page_count=chosen_pages,
            extractor_used=extractor_used,
            warnings=tuple(warnings),
        )

    return ParsedResumeResult(
        extraction_status="success",
        extracted_text=chosen_text,
        word_count=chosen_words,
        page_count=chosen_pages,
        extractor_used=extractor_used,
        warnings=tuple(warnings),
    )
