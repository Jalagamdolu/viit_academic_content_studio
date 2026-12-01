"""Phase 5 end to end on the test database: approve -> render -> downloads -> release ->
Drive (local fake) -> alert; idempotency; re-release; course file; who may download what."""

from __future__ import annotations

import asyncio
import io
import json
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from docx import Document
from fastapi.testclient import TestClient
from viit_core.config import Settings
from viit_core.db import create_pool
from viit_worker.delivery.alerts import MemoryMailer
from viit_worker.delivery.drive import LocalDriveClient
from viit_worker.deps import WorkerDeps
from viit_worker.tasks.outputs import process_deliver, process_render

from .conftest import OFFERING_A, STORAGE, TEST_QUEUE, WORKER_TEST_URL
from .test_module1_api import (
    call,
    cleanup_queue,
    confirmed_matrix,
    generated_plan,
    locked_syllabus,
)

__all__ = ["cleanup_queue"]
LAYOUT = "{department}/{course_code} – {course_title}/{academic_year}/Section {section}"


class FakeConverter:
    def __init__(self) -> None:
        self.calls = 0

    async def docx_to_pdf(self, data: bytes) -> bytes:
        self.calls += 1
        return b"%PDF-1.7 fake pdf for " + str(len(data)).encode()


def worker_sql(query: str, *params: object) -> list[tuple[Any, ...]]:
    with psycopg.connect(WORKER_TEST_URL, options="-c search_path=procrastinate,public") as conn:
        cur = conn.execute(query, params)
        return cur.fetchall() if cur.description else []


@pytest.fixture
def drive_root(tmp_path: Path) -> Path:
    return tmp_path / "drive"


@pytest.fixture
def worker(drive_root: Path) -> Iterator[Callable[..., Any]]:
    """Run a render/deliver job the way the worker does (fake Gotenberg, local Drive)."""
    converter, mailer = FakeConverter(), MemoryMailer()

    def run(kind: str, entity_type: str, entity_id: str, version: int, execution_id: str) -> str:
        async def go() -> str:
            pool = create_pool(WORKER_TEST_URL, min_size=1, max_size=2)
            await pool.open()
            deps = WorkerDeps(
                settings=Settings(job_queue=TEST_QUEUE, drive_folder_layout=LAYOUT),
                pool=pool,
                storage=STORAGE,
                converter=converter,
                llm=None,  # type: ignore[arg-type]  # no AI calls in Phase 5
                drive=LocalDriveClient(drive_root),
                mailer=mailer,
            )
            try:
                process = process_render if kind == "render" else process_deliver
                return await process(
                    deps,
                    entity_type=entity_type,
                    entity_id=uuid.UUID(entity_id),
                    entity_version=version,
                    execution_id=uuid.UUID(execution_id),
                )
            finally:
                await pool.close()

        return asyncio.run(go())

    run.converter = converter  # type: ignore[attr-defined]
    run.mailer = mailer  # type: ignore[attr-defined]
    yield run


def queued(task: str, entity_id: str) -> list[tuple[str, int]]:
    """(execution_id, entity_version) of jobs the approvals queued for this entity."""
    rows = worker_sql(
        "select args->>'execution_id', (args->>'entity_version')::int from procrastinate_jobs "
        "where queue_name = %s and task_name = %s and args->>'entity_id' = %s order by id",
        TEST_QUEUE,
        task,
        entity_id,
    )
    return [(r[0], r[1]) for r in rows]


def approved_plan(client: TestClient) -> tuple[str, str]:
    sv = locked_syllabus()
    plan = generated_plan(client, sv, confirmed_matrix(client, sv))
    assert call(client, "faculty_a", "POST", f"/lesson-plans/{plan}/submit").status_code == 200
    assert call(client, "hod_cse", "POST", f"/lesson-plans/{plan}/approve").status_code == 200
    return sv, plan


def docx_text(data: bytes) -> str:
    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for t in doc.tables:
        for row in t.rows:
            parts.extend(c.text for c in row.cells)
    return "\n".join(parts)


def test_render_download_release_deliver(
    db_client: TestClient,
    cleanup_queue: None,
    worker: Callable[..., Any],
    drive_root: Path,
    as_user: Callable[[str, str], list[tuple[Any, ...]]],
) -> None:
    _, plan = approved_plan(db_client)

    # approval queued exactly one render job (and no delivery)
    jobs = queued("viit:render_output", plan)
    assert len(jobs) == 1 and queued("viit:deliver_output", plan) == []
    execution, version = jobs[0]

    # delivery refuses an entity that is not released (rule 2): nothing reaches Drive
    assert worker("deliver", "lesson_plan", plan, version, execution) == "failed"
    assert not drive_root.exists() or not any(drive_root.rglob("*.pdf"))

    assert worker("render", "lesson_plan", plan, version, execution) == "done"
    outputs = call(
        db_client, "faculty_a", "GET", f"/outputs?entity_type=lesson_plan&entity_id={plan}"
    ).json()
    assert len(outputs) == 1 and outputs[0]["template_version"] == "v1"
    assert outputs[0]["has_docx"] and outputs[0]["has_pdf"] and outputs[0]["delivered_at"] is None

    # values read back from the DOCX
    row = worker_sql(
        "select docx_path, pdf_path, docx_sha256, template_sha256 from app.output_versions "
        "where id = %s",
        outputs[0]["id"],
    )[0]
    docx = STORAGE.objects[("course-files", row[0])][0]
    text = docx_text(docx)
    assert "TST101" in text and "SAMPLE – replace with VIIT template" in text
    assert "Topic 1.1" in text  # a session topic
    assert "2.50" in text  # PO1 average: CO1 = 3, CO2 = 2 (computed on confirm)
    assert STORAGE.objects[("course-files", row[1])][0].startswith(b"%PDF-")
    assert len(row[2]) == 64 and len(row[3]) == 64

    # idempotent: rendering again changes nothing
    assert worker("render", "lesson_plan", plan, version, execution) == "done"
    assert len(worker_sql("select 1 from app.output_versions where entity_id = %s", plan)) == 1
    assert worker.converter.calls == 1  # type: ignore[attr-defined]

    # downloads: owner, their HoD, IQAC (approved); not another faculty or the admin
    out_id = outputs[0]["id"]
    for user, code in [
        ("faculty_a", 200),
        ("hod_cse", 200),
        ("iqac_1", 200),
        ("faculty_b", 404),
        ("hod_ece", 404),
        ("admin_1", 404),
    ]:
        r = call(db_client, user, "GET", f"/outputs/{out_id}/download?format=docx")
        assert r.status_code == code, (user, r.text)
    url = call(db_client, "faculty_a", "GET", f"/outputs/{out_id}/download").json()
    assert url["url"].startswith("https://storage.test/course-files/outputs/") and url["expires_in"]
    assert as_user(
        "admin_1",
        "select count(*) from ops.audit_log where action = 'output.download' "
        f"and entity_id = '{out_id}'",
    ) == [(4,)]  # three role checks + the PDF link above

    # release -> one delivery job -> local Drive folder with the configured layout
    released = call(db_client, "hod_cse", "POST", f"/lesson-plans/{plan}/release")
    assert released.status_code == 200 and released.json()["status"] == "released"
    assert call(db_client, "faculty_a", "POST", f"/lesson-plans/{plan}/release").status_code == 403
    assert call(db_client, "hod_cse", "POST", f"/lesson-plans/{plan}/release").status_code == 409
    (deliver_ex, _), *rest = queued("viit:deliver_output", plan)
    assert rest == []
    assert worker("deliver", "lesson_plan", plan, version, deliver_ex) == "done"
    folder = (
        drive_root / "TST-CSE" / "TST101 – Test Course- Data Structures" / "2026-27" / "Section A"
    )
    first_names = {f"TST101 Lesson plan v{version}.docx", f"TST101 Lesson plan v{version}.pdf"}
    assert first_names <= {p.name for p in folder.iterdir() if p.is_file()}
    delivered = call(
        db_client, "faculty_a", "GET", f"/outputs?entity_type=lesson_plan&entity_id={plan}"
    ).json()[0]
    assert delivered["delivered_at"] and delivered["drive_pdf_link"].startswith("file:")
    assert (
        delivered["drive_folder_path"]
        == "TST-CSE/TST101 – Test Course- Data Structures/2026-27/Section A"
    )
    first_ids = worker_sql(
        "select drive_docx_file_id, drive_pdf_file_id from app.output_versions where id = %s",
        out_id,
    )[0]

    # the alert: links only, to the faculty and the HoD who released
    (alert,) = worker.mailer.sent  # type: ignore[attr-defined]
    assert alert.to == ["faculty_a@viit.test", "hod_cse@viit.test"]
    assert "Drive (PDF): file:" in alert.body and f"/lesson-plans/{plan}" in alert.body
    assert "Topic 1.1" not in alert.body + alert.subject  # no document text

    # delivering again is a no-op
    assert worker("deliver", "lesson_plan", plan, version, deliver_ex) == "done"
    assert len(worker.mailer.sent) == 1  # type: ignore[attr-defined]

    # a newer plan version is released -> NEW files with its version in the name; the older
    # release moves to Superseded/ in the same Section folder (nothing is overwritten)
    _, plan2 = approved_plan(db_client)
    ((_, v2),) = queued("viit:render_output", plan2)
    assert call(db_client, "hod_cse", "POST", f"/lesson-plans/{plan2}/release").status_code == 200
    ((dex2, _),) = queued("viit:deliver_output", plan2)
    assert worker("deliver", "lesson_plan", plan2, v2, dex2) == "done"  # renders, then delivers
    second_ids = worker_sql(
        "select drive_docx_file_id, drive_pdf_file_id from app.output_versions "
        "where entity_id = %s",
        plan2,
    )[0]
    assert set(second_ids).isdisjoint(first_ids)  # new files, never a revision over the old
    here = {p.name for p in folder.iterdir() if p.is_file()}
    assert {f"TST101 Lesson plan v{v2}.docx", f"TST101 Lesson plan v{v2}.pdf"} <= here
    assert not first_names & here  # the older release is no longer next to the new one
    assert first_names <= {p.name for p in (folder / "Superseded").iterdir()}
    old = call(
        db_client, "faculty_a", "GET", f"/outputs?entity_type=lesson_plan&entity_id={plan}"
    ).json()[0]
    assert old["drive_folder_path"].endswith("/Section A/Superseded")


def test_course_file_checklist_approval_and_delivery(
    db_client: TestClient,
    cleanup_queue: None,
    worker: Callable[..., Any],
    drive_root: Path,
    as_user: Callable[[str, str], list[tuple[Any, ...]]],
) -> None:
    sv = locked_syllabus()
    matrix = confirmed_matrix(db_client, sv)

    # before a plan exists: the lesson plan section is missing, the file is incomplete
    view = call(db_client, "faculty_a", "GET", f"/offerings/{OFFERING_A}/course-file").json()
    sections = {s["key"]: s["state"] for s in view["live"]["sections"]}
    assert sections["lesson_plan"] == "missing" and sections["co_po"] == "done"
    assert sections["question_papers"] == "pending" and view["live"]["complete"] is False
    assert view["can_create"] is True
    hod_view = call(db_client, "hod_cse", "GET", f"/offerings/{OFFERING_A}/course-file").json()
    assert hod_view["can_create"] is False
    assert call(
        db_client, "faculty_b", "GET", f"/offerings/{OFFERING_A}/course-file"
    ).status_code in (
        403,
        404,
    )

    created = call(db_client, "faculty_a", "POST", f"/offerings/{OFFERING_A}/course-files")
    assert created.status_code == 201, created.text
    cf = created.json()
    assert cf["status"] == "draft" and cf["lesson_plan_id"] is None
    refused = call(db_client, "faculty_a", "POST", f"/course-files/{cf['id']}/submit")
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "INCOMPLETE"
    again = call(db_client, "faculty_a", "POST", f"/offerings/{OFFERING_A}/course-files")
    assert again.status_code == 409  # one open version at a time

    # IQAC cannot see a draft course file, nor its (non-existent) outputs
    assert call(db_client, "iqac_1", "GET", f"/course-files/{cf['id']}").status_code == 404
    assert (
        call(
            db_client, "iqac_1", "GET", f"/outputs?entity_type=course_file&entity_id={cf['id']}"
        ).status_code
        == 404
    )

    # approve a plan for this syllabus, then the submit refreshes and passes
    plan = generated_plan(db_client, sv, matrix)
    call(db_client, "faculty_a", "POST", f"/lesson-plans/{plan}/submit")
    call(db_client, "hod_cse", "POST", f"/lesson-plans/{plan}/approve")
    submitted = call(db_client, "faculty_a", "POST", f"/course-files/{cf['id']}/submit")
    assert submitted.status_code == 200, submitted.text
    body = submitted.json()
    assert body["status"] == "submitted" and body["lesson_plan_id"] == plan
    assert body["checklist"]["complete"] is True
    assert (
        call(db_client, "faculty_a", "POST", f"/course-files/{cf['id']}/approve").status_code == 403
    )
    assert (
        call(db_client, "hod_cse", "POST", f"/course-files/{cf['id']}/refresh").status_code == 403
    )
    approved = call(db_client, "hod_cse", "POST", f"/course-files/{cf['id']}/approve")
    assert approved.status_code == 200 and approved.json()["can_release"] is True
    assert call(db_client, "iqac_1", "GET", f"/course-files/{cf['id']}").status_code == 200

    ((ex, version),) = queued("viit:render_output", cf["id"])
    assert worker("render", "course_file", cf["id"], version, ex) == "done"
    (out,) = call(
        db_client, "iqac_1", "GET", f"/outputs?entity_type=course_file&entity_id={cf['id']}"
    ).json()
    docx = STORAGE.objects[
        (
            "course-files",
            worker_sql("select docx_path from app.output_versions where id = %s", out["id"])[0][0],
        )
    ][0]
    text = docx_text(docx)
    assert "Course file" in text and "Question papers" in text and "pending" in text
    assert "Topic 1.1" in text and "Mon" in text  # syllabus topics and the timetable

    assert (
        call(db_client, "hod_cse", "POST", f"/course-files/{cf['id']}/release").status_code == 200
    )
    ((dex, _),) = queued("viit:deliver_output", cf["id"])
    assert worker("deliver", "course_file", cf["id"], version, dex) == "done"
    course_alert = worker.mailer.sent[-1]  # type: ignore[attr-defined]
    assert f"/offerings/{OFFERING_A}/course-file" in course_alert.body  # a page that exists
    folder = (
        drive_root / "TST-CSE" / "TST101 – Test Course- Data Structures" / "2026-27" / "Section A"
    )
    assert {f"TST101 Course file v{version}.pdf", f"TST101 Course file v{version}.docx"} <= {
        p.name for p in folder.iterdir()
    }

    # faculty see who approved (the name is stored on the approval; HoD profiles are not
    # readable by faculty)
    mine = call(db_client, "faculty_a", "GET", f"/course-files/{cf['id']}").json()
    names = {a["to_state"]: a["actor_name"] for a in mine["approvals"]}
    assert names["approved"] == "Test HoD CSE" and names["released"] == "Test HoD CSE"
    # IQAC: the offering page shows the latest released version, read-only, no live checklist
    iqac = call(db_client, "iqac_1", "GET", f"/offerings/{OFFERING_A}/course-file")
    assert iqac.status_code == 200, iqac.text
    body = iqac.json()
    assert body["live"] is None and body["can_create"] is False and body["links"] == {}
    assert body["current"]["status"] == "released" and not body["current"]["can_review"]

    # a released course file is locked; the next version starts a new draft
    assert (
        call(db_client, "faculty_a", "POST", f"/course-files/{cf['id']}/refresh").status_code == 409
    )
    nxt = call(db_client, "faculty_a", "POST", f"/offerings/{OFFERING_A}/course-files").json()
    assert nxt["version"] == cf["version"] + 1 and nxt["status"] == "draft"
    call(db_client, "faculty_a", "POST", f"/course-files/{nxt['id']}/refresh")
    assert json.dumps(nxt["checklist"])  # stored checklist present
    # leave no open draft behind (the next run on the same database starts clean)
    assert as_user(
        "faculty_a", f"delete from app.course_files where id = '{nxt['id']}' returning id"
    ) == [(uuid.UUID(nxt["id"]),)]
