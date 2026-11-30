"""Admin template versions: upload (validated .docx) -> lint report -> activate."""

from __future__ import annotations

import io
from collections.abc import Iterator

import pytest
from docx import Document
from fastapi.testclient import TestClient
from viit_documents.templates import read_repo_template

from .conftest import headers_for

BUILT_IN = "7e000000-0000-4000-8000-000000000001"


def docx_with(*paragraphs: str) -> bytes:
    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def upload(client: TestClient, user: str, ttype: str, data: bytes, name: str = "t.docx") -> object:
    return client.post(
        f"/templates/{ttype}/versions",
        content=data,
        headers={**headers_for(user), "Content-Disposition": f'attachment; filename="{name}"'},
    )


@pytest.fixture
def restore_active(db_client: TestClient) -> Iterator[None]:
    yield
    # put the built-in lesson plan template back as the active version for other tests
    db_client.post(f"/templates/{BUILT_IN}/activate", headers=headers_for("admin_1"))


def test_only_admin_manages_templates(db_client: TestClient) -> None:
    data = read_repo_template("repo:lesson_plan/v1/template.docx")
    for user in ("faculty_a", "hod_cse", "iqac_1"):
        assert db_client.get("/templates", headers=headers_for(user)).status_code == 403
        assert upload(db_client, user, "lesson_plan", data).status_code == 403  # type: ignore[attr-defined]
        r = db_client.post(f"/templates/{BUILT_IN}/activate", headers=headers_for(user))
        assert r.status_code == 403
    listing = db_client.get("/templates", headers=headers_for("admin_1")).json()
    lesson = next(t for t in listing if t["template_type"] == "lesson_plan")
    assert "sessions" in lesson["required"] and "course" in lesson["allowed"]
    assert any(v["built_in"] and v["active"] for v in lesson["versions"])


def test_upload_lint_and_activate(db_client: TestClient, restore_active: None) -> None:
    # a valid template (the placeholder with a changed line) passes and can be activated
    base = Document(io.BytesIO(read_repo_template("repo:lesson_plan/v1/template.docx")))
    base.add_paragraph("VIIT test copy {{ course.section }}")
    buf = io.BytesIO()
    base.save(buf)
    good = upload(db_client, "admin_1", "lesson_plan", buf.getvalue(), "VIIT lesson plan.docx")
    assert good.status_code == 201, good.text  # type: ignore[attr-defined]
    g = good.json()  # type: ignore[attr-defined]
    assert g["lint_passed"] and g["active"] is False and g["version"].startswith("v")
    assert g["original_filename"] == "VIIT lesson plan.docx" and not g["built_in"]

    dup = upload(db_client, "admin_1", "lesson_plan", buf.getvalue())
    assert dup.status_code == 409  # type: ignore[attr-defined]

    activated = db_client.post(f"/templates/{g['id']}/activate", headers=headers_for("admin_1"))
    assert activated.status_code == 200 and activated.json()["active"]
    listing = db_client.get("/templates", headers=headers_for("admin_1")).json()
    lesson = next(t for t in listing if t["template_type"] == "lesson_plan")
    active = [v["version"] for v in lesson["versions"] if v["active"]]
    assert active == [g["version"]]  # exactly one active version
    assert any(v["built_in"] for v in lesson["versions"])  # old versions are kept

    # broken / incomplete templates are stored with their lint report but cannot be activated
    bad = upload(db_client, "admin_1", "lesson_plan", docx_with("{{ course.code ", "{{ plan }}"))
    b = bad.json()  # type: ignore[attr-defined]
    assert bad.status_code == 201 and not b["lint_passed"]  # type: ignore[attr-defined]
    assert b["lint_report"]["issues"][0]["code"] == "BROKEN_PLACEHOLDER"
    refused = db_client.post(f"/templates/{b['id']}/activate", headers=headers_for("admin_1"))
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "LINT_FAILED"

    missing = upload(db_client, "admin_1", "course_file", docx_with("{{ course.code }}"))
    m = missing.json()  # type: ignore[attr-defined]
    assert {i["code"] for i in m["lint_report"]["issues"]} == {"MISSING_REQUIRED"}


def test_upload_validation(db_client: TestClient) -> None:
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
    r = upload(db_client, "admin_1", "lesson_plan", pdf)
    assert r.status_code in (415, 422)  # type: ignore[attr-defined]
    r = upload(db_client, "admin_1", "lesson_plan", b"not a document at all")
    assert r.status_code == 415  # type: ignore[attr-defined]
    r = upload(db_client, "admin_1", "question_paper", docx_with("x"))
    assert r.status_code == 422  # type: ignore[attr-defined]  # not a template type here
