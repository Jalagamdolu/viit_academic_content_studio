"""PDF helpers: page count (pypdf) and the text layer (pdfplumber).

The text layer is used only for cross-checks (e.g. does the course code appear?). The
extraction itself always goes through Gemini's PDF input, which also handles scans.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import pdfplumber

from viit_documents.uploads import pdf_page_count

# Fewer characters than this per page on average means "no usable text layer" (scanned).
SCANNED_CHARS_PER_PAGE = 40


@dataclass(frozen=True)
class TextLayer:
    text: str
    chars: int
    pages: int

    @property
    def is_scanned(self) -> bool:
        return self.pages > 0 and self.chars < SCANNED_CHARS_PER_PAGE * self.pages


def page_count(data: bytes) -> int:
    return pdf_page_count(data)


def read_text_layer(data: bytes, *, max_pages: int = 60) -> TextLayer:
    parts: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        pages = pdf.pages[:max_pages]
        for page in pages:
            parts.append(page.extract_text() or "")
        count = len(pages)
    text = "\n".join(parts)
    return TextLayer(text=text, chars=len(text.strip()), pages=count)


def read_pages(data: bytes, *, max_pages: int = 300) -> list[str]:
    """The text layer page by page (Module 3 ingest). Scanned pages come back empty."""
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return [page.extract_text() or "" for page in pdf.pages[:max_pages]]
