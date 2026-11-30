"""DOCX -> PDF through a real Gotenberg (the hardened image in infra/gotenberg).

Runs when GOTENBERG_TEST_URL is set (CI starts a Gotenberg service; locally:
`docker run -d -p 127.0.0.1:3100:3000 -e GOTENBERG_API_BASIC_AUTH_USERNAME=viit
-e GOTENBERG_API_BASIC_AUTH_PASSWORD=gotenberg-local-only viit-gotenberg:local`).
"""

from __future__ import annotations

import asyncio
import io
import os

import httpx
import pdfplumber
import pytest
from viit_documents.gotenberg import ConversionError, GotenbergClient
from viit_documents.render import render_docx
from viit_documents.template_types import sample_data
from viit_documents.templates import read_repo_template

URL = os.environ.get("GOTENBERG_TEST_URL", "")
USER = os.environ.get("GOTENBERG_TEST_USERNAME", "viit")
PASSWORD = os.environ.get("GOTENBERG_TEST_PASSWORD", "gotenberg-local-only")

pytestmark = pytest.mark.skipif(not URL, reason="set GOTENBERG_TEST_URL to run")


@pytest.mark.parametrize("template_type", ["lesson_plan", "course_file"])
def test_rendered_template_converts_to_pdf(template_type: str) -> None:
    docx = render_docx(
        read_repo_template(f"repo:{template_type}/v1/template.docx"),
        sample_data(template_type),  # type: ignore[arg-type]
    )
    client = GotenbergClient(URL, username=USER, password=PASSWORD)
    pdf = asyncio.run(client.docx_to_pdf(docx))
    assert pdf.startswith(b"%PDF-")
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        first = doc.pages[0].extract_text() or ""
    assert "SAMPLE101" in first
    assert "SAMPLE" in first and "replace with VIIT template" in first


def test_basic_auth_is_required() -> None:
    client = GotenbergClient(URL)  # no credentials
    with pytest.raises(ConversionError, match="401"):
        asyncio.run(client.docx_to_pdf(b"PK"))


def test_only_the_libreoffice_route_is_exposed() -> None:
    auth = (USER, PASSWORD)
    for route in (
        "/forms/chromium/convert/url",
        "/forms/chromium/convert/html",
        "/forms/pdfengines/merge",
    ):
        r = httpx.post(URL.rstrip("/") + route, auth=auth, data={"url": "http://127.0.0.1/"})
        assert r.status_code == 404, route
