"""Syllabus upload, jobs, review, confirm and lock: API end to end against the seeded DB."""

from __future__ import annotations

import io
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from .conftest import OFFERING_A, OFFERING_B, USERS, WORKER_TEST_URL, headers_for

ROOT = Path(__file__).resolve().parents[3]
PDF = (ROOT / "evals/datasets/syllabus_extraction/syn_ds/syllabus.pdf").read_bytes()
DOCX = (ROOT / "evals/datasets/syllabus_extraction/syn_ds/syllabus.docx").read_bytes()
SEEDED_DRAFT_A = "5a000000-0000-4000-8000-000000000001"
LOCKED_B = "5a000000-0000-4000-8000-000000000002"
PDF_MIME = "application/pdf"


def upload(
    client: TestClient,
    user: str,
    data: bytes,
    offering: str = OFFERING_A,
    mime: str = PDF_MIME,
    **headers: str,
) -> Any:
    return client.post(
        f"/offerings/{offering}/syllabus/uploads",
        content=data,
        headers={
            **headers_for(user),
            "Content-Type": mime,
            "Content-Disposition": "attachment; filename*=UTF-8''syllabus.pdf",
            **headers,
        },
    )


def unique_pdf() -> bytes:
    """The synthetic syllabus with a unique trailer comment (so each test gets a new sha256)."""
    return PDF + f"\n%test-{uuid.uuid4().hex}\n".encode()


def blank_pdf(pages: int = 1, password: str | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if password:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def macro_docx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(DOCX)) as src, zipfile.ZipFile(buf, "w") as dst:
        for item in src.namelist():
            dst.writestr(item, src.read(item))
        dst.writestr("word/vbaProject.bin", b"\x00macro")
    return buf.getvalue()


@pytest.fixture
def queued_jobs() -> Iterator[list[str]]:
    """Delete queue entries created by uploads in these tests (no worker should run them)."""
    executions: list[str] = []
    yield executions
    with psycopg.connect(WORKER_TEST_URL, options="-c search_path=procrastinate") as conn:
        conn.execute(
            "delete from procrastinate.procrastinate_jobs where id in "
            "(select job_id from ops.workflow_executions where id = any(%s::uuid[]))",
            (executions,),
        )
        conn.execute(
            "update ops.workflow_executions set status = 'cancelled' "
            "where id = any(%s::uuid[]) and status = 'queued'",
            (executions,),
        )


# ---------------------------------------------------------------- upload validation
@pytest.mark.parametrize(
    ("data", "mime", "status", "code"),
    [
        (b"Hello, I am a text file pretending to be a PDF", PDF_MIME, 415, "UNSUPPORTED_TYPE"),
        (b"\x89PNG\r\n\x1a\n" + b"0" * 100, "image/png", 415, "UNSUPPORTED_TYPE"),
        (
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 100,
            "application/msword",
            415,
            "LEGACY_OFFICE_FILE",
        ),
        (b"%PDF-1.7 broken", PDF_MIME, 422, "INVALID_PDF"),
        (b"", PDF_MIME, 422, "EMPTY_FILE"),
    ],
)
def test_upload_rejects_by_signature_not_extension(
    db_client: TestClient, data: bytes, mime: str, status: int, code: str
) -> None:
    response = upload(db_client, "faculty_a", data, mime=mime)
    assert response.status_code == status
    assert response.json()["detail"]["code"] == code


def test_upload_rejects_encrypted_pdf(db_client: TestClient) -> None:
    response = upload(db_client, "faculty_a", blank_pdf(password="secret"))
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "ENCRYPTED_PDF"


def test_upload_rejects_too_many_pages(db_client: TestClient) -> None:
    response = upload(db_client, "faculty_a", blank_pdf(pages=61))
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "TOO_MANY_PAGES"


def test_upload_rejects_macro_enabled_word(db_client: TestClient) -> None:
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    response = upload(db_client, "faculty_a", macro_docx(), mime=mime)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "MACRO_ENABLED"


def test_upload_rejects_files_over_20_mb(db_client: TestClient) -> None:
    big = b"%PDF-1.7\n" + b"0" * (20 * 1024 * 1024)
    response = upload(db_client, "faculty_a", big)
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "FILE_TOO_LARGE"


# ---------------------------------------------------------------- upload authorization
@pytest.mark.parametrize(
    ("user", "offering", "status"),
    [
        ("faculty_b", OFFERING_A, 404),  # cannot even see faculty_a's offering
        ("hod_cse", OFFERING_A, 403),  # sees it (department), but HoDs do not upload for others
        ("hod_ece", OFFERING_A, 404),
        ("iqac_1", OFFERING_A, 403),
        ("admin_1", OFFERING_A, 403),
        ("faculty_a", OFFERING_B, 404),
    ],
)
def test_only_the_assigned_faculty_can_upload(
    db_client: TestClient, user: str, offering: str, status: int
) -> None:
    assert upload(db_client, user, unique_pdf(), offering=offering).status_code == status


def test_upload_queues_a_job_and_is_idempotent(
    db_client: TestClient, queued_jobs: list[str]
) -> None:
    data = unique_pdf()
    first = upload(db_client, "faculty_a", data)
    assert first.status_code == 202
    body = first.json()
    queued_jobs.append(body["job_id"])
    assert body["duplicate"] is False

    again = upload(db_client, "faculty_a", data)  # same file again: no second job
    assert again.status_code == 200
    assert again.json() == {**body, "duplicate": True}

    job = db_client.get(f"/jobs/{body['job_id']}", headers=headers_for("faculty_a"))
    assert job.status_code == 200
    # "queued" in CI; a locally running worker may already have picked it up.
    assert job.json()["status"] in ("queued", "running", "failed")
    assert job.json()["source_document_id"] == body["source_document_id"]

    # job visibility: owner and their HoD only
    assert (
        db_client.get(f"/jobs/{body['job_id']}", headers=headers_for("hod_cse")).status_code == 200
    )
    for other in ("faculty_b", "hod_ece", "iqac_1", "admin_1"):
        assert (
            db_client.get(f"/jobs/{body['job_id']}", headers=headers_for(other)).status_code == 404
        )

    # the source PDF: signed URL for the owner only
    url = db_client.get(
        f"/source-documents/{body['source_document_id']}/view-url", headers=headers_for("faculty_a")
    )
    assert url.status_code == 200
    assert url.json()["expires_in"] == 300
    hod = db_client.get(
        f"/source-documents/{body['source_document_id']}/view-url", headers=headers_for("hod_cse")
    )
    assert hod.status_code == 403


def test_docx_upload_is_accepted(db_client: TestClient, queued_jobs: list[str]) -> None:
    mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    data = DOCX[:-22] + DOCX[-22:]  # same bytes; sha may already exist from another run
    response = upload(
        db_client, "faculty_a", data, mime=mime, **{"Idempotency-Key": uuid.uuid4().hex}
    )
    assert response.status_code in (200, 202)
    queued_jobs.append(response.json()["job_id"])


# ---------------------------------------------------------------- review, edit, confirm, lock
VALID_CONTENT = {
    "course_code": "TST101",
    "course_title": "Data Structures",
    "printed_total_hours": 6,
    "units": [
        {
            "number": 1,
            "title": "Arrays",
            "hours": 4,
            "topics": [{"title": "Intro", "hours": 2}, {"title": "Search", "hours": 2}],
        },
        {
            "number": 2,
            "title": "Lists",
            "hours": 2,
            "topics": [{"title": "Linked lists", "hours": 2}],
        },
    ],
    "course_outcomes": [{"code": "CO1", "statement": "Use arrays."}],
    "textbooks": ["A synthetic book"],
    "reference_books": [],
}


@pytest.fixture
def draft(db_client: TestClient) -> str:
    """A fresh draft version for offering A (copied from the seeded draft)."""
    response = db_client.post(
        f"/syllabus-versions/{SEEDED_DRAFT_A}/new-version", headers=headers_for("faculty_a")
    )
    assert response.status_code == 201
    assert response.json()["status"] == "draft"
    return str(response.json()["id"])


def test_review_edit_confirm_lock(db_client: TestClient, draft: str) -> None:
    fa = headers_for("faculty_a")
    got = db_client.get(f"/syllabus-versions/{draft}", headers=fa).json()
    assert got["can_edit"] is True
    assert got["validation_report"]["passed"] is False  # seeded content breaks hour rules

    # confirm is refused server-side while rules fail
    refused = db_client.post(f"/syllabus-versions/{draft}/confirm", headers=fa)
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "VALIDATION_FAILED"
    assert any(
        i["code"] == "UNIT_HOURS_MISMATCH" for i in refused.json()["detail"]["report"]["issues"]
    )

    # edit: still draft, rules re-run, editor recorded
    saved = db_client.put(f"/syllabus-versions/{draft}/content", headers=fa, json=VALID_CONTENT)
    assert saved.status_code == 200
    body = saved.json()
    assert body["status"] == "draft" and body["validation_report"]["passed"] is True
    assert body["can_confirm"] is True
    assert body["last_edited_by"] == USERS["faculty_a"][0]
    assert [u["title"] for u in body["content"]["units"]] == ["Arrays", "Lists"]

    # HoD reads but cannot edit or confirm someone else's syllabus
    hod = headers_for("hod_cse")
    assert db_client.get(f"/syllabus-versions/{draft}", headers=hod).json()["can_edit"] is False
    assert (
        db_client.put(
            f"/syllabus-versions/{draft}/content", headers=hod, json=VALID_CONTENT
        ).status_code
        == 403
    )
    assert db_client.post(f"/syllabus-versions/{draft}/confirm", headers=hod).status_code == 403
    assert (
        db_client.get(f"/syllabus-versions/{draft}", headers=headers_for("faculty_b")).status_code
        == 404
    )

    # confirm locks the version
    confirmed = db_client.post(f"/syllabus-versions/{draft}/confirm", headers=fa)
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "locked"
    assert confirmed.json()["confirmed_at"]

    # a locked version cannot be edited or re-confirmed
    assert (
        db_client.put(
            f"/syllabus-versions/{draft}/content", headers=fa, json=VALID_CONTENT
        ).status_code
        == 409
    )
    assert db_client.post(f"/syllabus-versions/{draft}/confirm", headers=fa).status_code == 409

    # further changes go into a new version
    nxt = db_client.post(f"/syllabus-versions/{draft}/new-version", headers=fa)
    assert nxt.status_code == 201
    assert nxt.json()["status"] == "draft"
    assert nxt.json()["version"] > confirmed.json()["version"]
    assert nxt.json()["content"]["units"] == confirmed.json()["content"]["units"]


def test_locked_version_is_immutable_in_the_database_too(db_client: TestClient, draft: str) -> None:
    fa = headers_for("faculty_a")
    assert (
        db_client.put(
            f"/syllabus-versions/{draft}/content", headers=fa, json=VALID_CONTENT
        ).status_code
        == 200
    )
    assert db_client.post(f"/syllabus-versions/{draft}/confirm", headers=fa).status_code == 200
    # Even the worker role cannot touch a locked version or its units.
    with psycopg.connect(WORKER_TEST_URL) as conn:
        assert (
            conn.execute(
                "update app.syllabus_versions set extracted_course_title = 'x' where id = %s",
                (draft,),
            ).rowcount
            == 0
        )
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "insert into app.units (syllabus_version_id, number, title) values (%s, 9, 'x')",
                (draft,),
            )


def test_iqac_sees_locked_versions_only(db_client: TestClient) -> None:
    iq = headers_for("iqac_1")
    assert db_client.get(f"/syllabus-versions/{LOCKED_B}", headers=iq).status_code == 200
    assert db_client.get(f"/syllabus-versions/{SEEDED_DRAFT_A}", headers=iq).status_code == 404
    listed = db_client.get(f"/offerings/{OFFERING_B}/syllabus/versions", headers=iq)
    assert listed.status_code == 200
    assert {v["status"] for v in listed.json()} == {"locked"}


def test_edit_rejects_malformed_content(db_client: TestClient, draft: str) -> None:
    bad = {**VALID_CONTENT, "units": "not a list"}
    response = db_client.put(
        f"/syllabus-versions/{draft}/content", headers=headers_for("faculty_a"), json=bad
    )
    assert response.status_code == 422


# ---------------------------------------------------------------- follow-ups (Phase 3)
def test_non_english_filename_is_stored_intact(
    db_client: TestClient, queued_jobs: list[str]
) -> None:
    name = "సిలబస్ - डेटा संरचना.pdf"
    response = db_client.post(
        f"/offerings/{OFFERING_A}/syllabus/uploads",
        content=unique_pdf(),
        headers={
            **headers_for("faculty_a"),
            "Content-Type": PDF_MIME,
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}",
        },
    )
    assert response.status_code == 202
    queued_jobs.append(response.json()["job_id"])
    with psycopg.connect(WORKER_TEST_URL) as conn:
        row = conn.execute(
            "select original_filename from app.source_documents where id = %s",
            (response.json()["source_document_id"],),
        ).fetchone()
    assert row == (name,)


def test_course_code_mismatch_needs_explicit_acknowledgement(
    db_client: TestClient, draft: str, as_user: Any
) -> None:
    fa = headers_for("faculty_a")
    other_code = {**VALID_CONTENT, "course_code": "TST999"}
    saved = db_client.put(f"/syllabus-versions/{draft}/content", headers=fa, json=other_code)
    assert saved.json()["validation_report"]["passed"] is True  # a warning, not an error
    assert saved.json()["needs_course_code_ack"] is True

    refused = db_client.post(f"/syllabus-versions/{draft}/confirm", headers=fa)
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "COURSE_CODE_ACK_REQUIRED"

    ok = db_client.post(
        f"/syllabus-versions/{draft}/confirm",
        headers=fa,
        json={"acknowledge_course_code_mismatch": True},
    )
    assert ok.status_code == 200 and ok.json()["status"] == "locked"
    [details] = as_user(
        "admin_1",
        "select details from ops.audit_log "
        f"where action = 'syllabus.confirm' and entity_id = '{draft}'",
    )
    assert details[0]["course_code_mismatch_acknowledged"] is True
    assert details[0]["document_course_code"] == "TST999"
    assert details[0]["offering_course_code"] == "TST101"
