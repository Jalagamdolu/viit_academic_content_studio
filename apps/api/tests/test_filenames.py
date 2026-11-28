from urllib.parse import quote

import pytest
from viit_api.filenames import (
    clean_filename,
    content_disposition,
    filename_from_content_disposition,
)


def rfc5987(name: str) -> str:
    return f"attachment; filename*=UTF-8''{quote(name, safe='')}"


@pytest.mark.parametrize(
    "name",
    [
        "సిలబస్ 2026.pdf",  # Telugu
        "पाठ्यक्रम-योजना.pdf",  # Hindi (with combining vowel signs)
        "Data Structures (R23) syllabus.docx",
        "naïve résumé.pdf",
    ],
)
def test_non_english_names_round_trip(name: str) -> None:
    assert clean_filename(filename_from_content_disposition(rfc5987(name)), "x") == name


def test_dangerous_parts_are_removed() -> None:
    raw = "../../etc/pa\x00ss<wd>|?.pdf"
    assert clean_filename(filename_from_content_disposition(rfc5987(raw)), "x") == "passwd.pdf"
    assert clean_filename("C:\\Users\\x\\evil.pdf", "x") == "evil.pdf"
    assert clean_filename("...", "fallback.pdf") == "fallback.pdf"
    assert clean_filename(None, "fallback.pdf") == "fallback.pdf"
    assert len(clean_filename("a" * 500 + ".pdf", "x")) == 200


def test_bad_encodings_fall_back() -> None:
    assert filename_from_content_disposition("attachment; filename*=UTF-8''%FF%FE.pdf") is None
    assert filename_from_content_disposition("attachment; filename*=ISO-8859-1''abc.pdf") is None
    assert filename_from_content_disposition('attachment; filename="plain.pdf"') == "plain.pdf"
    assert filename_from_content_disposition(None) is None


def test_content_disposition_for_downloads() -> None:
    header = content_disposition("సిలబస్.pdf")
    assert header.startswith('attachment; filename="______.pdf"; filename*=UTF-8')
    assert filename_from_content_disposition(header) == "సిలబస్.pdf"
