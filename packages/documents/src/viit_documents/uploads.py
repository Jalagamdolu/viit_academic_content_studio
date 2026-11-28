"""Upload validation by file signature and structure (not by extension or client MIME type).

Accepted: PDF (not encrypted, at most N pages) and DOCX (Office Open XML, no macros).
Rejected with a stable `code` the API maps to a clear message.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass
from typing import Literal

from pypdf import PdfReader
from pypdf.errors import PdfReadError

PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

_PDF_MAGIC = b"%PDF-"
_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # legacy .doc / .xls (and many macro carriers)
_DOCX_MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
_MACRO_MARKERS = ("vbaproject.bin", "vbadata.xml", "macroenabled", "activex")


class UploadRejectedError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ValidatedUpload:
    kind: Literal["pdf", "docx"]
    mime: str
    extension: str
    sha256: str
    size_bytes: int
    page_count: int | None  # PDFs only; DOCX pages are known after conversion


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pdf_page_count(data: bytes) -> int:
    """Validate a PDF and return its page count (raises UploadRejectedError)."""
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise UploadRejectedError(
                "ENCRYPTED_PDF", "This PDF is password-protected. Upload an unprotected copy."
            )
        return len(reader.pages)
    except UploadRejectedError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise UploadRejectedError("INVALID_PDF", "This PDF could not be read.") from exc


def _check_docx(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = [n.lower() for n in zf.namelist()]
            if "[content_types].xml" not in names or "word/document.xml" not in names:
                raise UploadRejectedError(
                    "UNSUPPORTED_TYPE", "Only PDF and Word (.docx) files are accepted."
                )
            content_types = zf.read("[Content_Types].xml").decode("utf-8", errors="replace").lower()
    except zipfile.BadZipFile as exc:
        raise UploadRejectedError("INVALID_DOCX", "This Word file could not be read.") from exc
    if any(marker in name for name in names for marker in _MACRO_MARKERS) or any(
        marker in content_types for marker in _MACRO_MARKERS
    ):
        raise UploadRejectedError(
            "MACRO_ENABLED",
            "Word files with macros are not accepted. Save as .docx without macros.",
        )
    if _DOCX_MAIN not in content_types:
        raise UploadRejectedError(
            "UNSUPPORTED_TYPE", "Only PDF and Word (.docx) files are accepted."
        )


def validate_upload(data: bytes, *, max_bytes: int, max_pages: int) -> ValidatedUpload:
    if not data:
        raise UploadRejectedError("EMPTY_FILE", "The file is empty.")
    if len(data) > max_bytes:
        raise UploadRejectedError(
            "FILE_TOO_LARGE", f"The file is larger than {max_bytes // (1024 * 1024)} MB."
        )
    head = data[:1024]
    if head.startswith(_PDF_MAGIC) or (_PDF_MAGIC in head and head.lstrip().startswith(_PDF_MAGIC)):
        pages = pdf_page_count(data)
        if pages == 0:
            raise UploadRejectedError("INVALID_PDF", "This PDF has no pages.")
        if pages > max_pages:
            raise UploadRejectedError(
                "TOO_MANY_PAGES", f"This PDF has {pages} pages; the limit is {max_pages}."
            )
        return ValidatedUpload("pdf", PDF_MIME, "pdf", sha256_hex(data), len(data), pages)
    if head.startswith(_ZIP_MAGIC):
        _check_docx(data)
        return ValidatedUpload("docx", DOCX_MIME, "docx", sha256_hex(data), len(data), None)
    if head.startswith(_OLE_MAGIC):
        raise UploadRejectedError(
            "LEGACY_OFFICE_FILE", "Old Word (.doc) files are not accepted. Save as .docx or PDF."
        )
    raise UploadRejectedError("UNSUPPORTED_TYPE", "Only PDF and Word (.docx) files are accepted.")
