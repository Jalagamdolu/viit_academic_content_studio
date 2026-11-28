from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from pypdf import PdfWriter
from viit_documents.pdf import read_text_layer
from viit_documents.uploads import UploadRejectedError, validate_upload

ROOT = Path(__file__).resolve().parents[3]
DATASET = ROOT / "evals" / "datasets" / "syllabus_extraction"
LIMITS = {"max_bytes": 20 * 1024 * 1024, "max_pages": 60}


def blank_pdf(pages: int = 1, password: str | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=100, height=100)
    if password:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def rejected(data: bytes, **limits: int) -> str:
    with pytest.raises(UploadRejectedError) as exc:
        validate_upload(data, **{**LIMITS, **limits})
    return exc.value.code


def test_valid_pdf_and_docx() -> None:
    pdf = validate_upload((DATASET / "syn_ds" / "syllabus.pdf").read_bytes(), **LIMITS)
    assert (pdf.kind, pdf.page_count, len(pdf.sha256)) == ("pdf", 1, 64)
    docx = validate_upload((DATASET / "syn_ds" / "syllabus.docx").read_bytes(), **LIMITS)
    assert (docx.kind, docx.page_count) == ("docx", None)


def test_rejections() -> None:
    assert rejected(b"") == "EMPTY_FILE"
    assert rejected(b"x" * 11, max_bytes=10) == "FILE_TOO_LARGE"
    assert rejected(b"plain text") == "UNSUPPORTED_TYPE"
    assert rejected(blank_pdf(password="pw")) == "ENCRYPTED_PDF"
    assert rejected(blank_pdf(pages=3), max_pages=2) == "TOO_MANY_PAGES"
    assert rejected(b"%PDF-1.4 garbage") == "INVALID_PDF"
    assert rejected(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest") == "LEGACY_OFFICE_FILE"


def test_zip_that_is_not_word_is_rejected() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("hello.txt", "hi")
    assert rejected(buf.getvalue()) == "UNSUPPORTED_TYPE"


def test_macro_enabled_word_is_rejected() -> None:
    src = (DATASET / "syn_ds" / "syllabus.docx").read_bytes()
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(src)) as zin, zipfile.ZipFile(buf, "w") as zout:
        for name in zin.namelist():
            zout.writestr(name, zin.read(name))
        zout.writestr("word/vbaProject.bin", b"macro")
    assert rejected(buf.getvalue()) == "MACRO_ENABLED"


def test_text_layer_and_scan_detection() -> None:
    layer = read_text_layer((DATASET / "syn_ds" / "syllabus.pdf").read_bytes())
    assert not layer.is_scanned and "TST101" in layer.text
    blank = read_text_layer(blank_pdf(pages=2))
    assert blank.is_scanned and blank.chars == 0 and blank.pages == 2
