"""Rendering and delivery of approved documents (no AI calls).

render_output: approved/released entity -> active template -> docxtpl -> Gotenberg PDF ->
private bucket, one app.output_versions row per (entity, version, template version).
Running it again is a no-op (idempotent), so retries and re-queues are safe.

deliver_output: released entity only -> (render if needed) -> Drive folder from config ->
upload DOCX + PDF (a new revision of the same Drive files on re-release) -> email alert
with links only. Never called for question papers (rule 5).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import uuid
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb
from viit_core.db import Conn
from viit_core.logging import get_logger
from viit_core.storage import StorageError
from viit_documents.gotenberg import ConversionError
from viit_documents.mapping import (
    SourceApproval,
    SourceCell,
    SourceCoPo,
    SourceCourse,
    SourceSession,
    SourceSlot,
    SourceUnit,
    approval_info,
    course_file_doc,
    course_info,
    fmt_date,
    lesson_plan_doc,
)
from viit_documents.render import RenderError, render_docx
from viit_documents.template_types import (
    LectureInfo,
    LectureMaterialDoc,
    NoteSectionRow,
    QuizRow,
    SlideRow,
    SourceRow,
)
from viit_documents.templates import is_repo_path, read_repo_template
from viit_schemas.llm.lecture_material import LectureMaterialV1

from viit_worker.delivery.alerts import Alert, Mailer
from viit_worker.delivery.drive import SUPERSEDED, DriveClient, clean_part, folder_parts
from viit_worker.delivery.forms import FormQuestion
from viit_worker.deps import WorkerDeps
from viit_worker.jobs import JobFailedError, fetch_all, fetch_one

log = get_logger("viit_worker.outputs")

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PDF_MIME = "application/pdf"
FINAL = ("approved", "released")
LABELS: dict[str, str] = {
    "lesson_plan": "Lesson plan",
    "course_file": "Course file",
    "resource_list": "Resources",
    "lecture_material": "Lecture notes",
}
APP_PATHS: dict[str, str] = {
    "lesson_plan": "/lesson-plans/{id}",
    "course_file": "/offerings/{offering_id}/course-file",
    "resource_list": "/resource-lists/{id}",
    "lecture_material": "/lecture-materials/{id}",
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Entity:
    type: str
    id: UUID
    version: int
    status: str
    offering_id: UUID


# ---------------------------------------------------------------- loading
async def load_entity(conn: Conn, entity_type: str, entity_id: UUID) -> Entity | None:
    table = {
        "lesson_plan": "app.lesson_plans",
        "course_file": "app.course_files",
        "resource_list": "app.resource_lists",
        "lecture_material": "app.lecture_materials",
    }.get(entity_type)
    if table is None:
        raise JobFailedError("UNSUPPORTED_ENTITY")
    row = await fetch_one(
        conn,
        f"select id, version, status::text as status, offering_id from {table} where id = %s",  # noqa: S608 - table from a fixed map
        (entity_id,),
    )
    if row is None:
        return None
    return Entity(entity_type, row["id"], row["version"], row["status"], row["offering_id"])


async def load_course(conn: Conn, offering_id: UUID) -> tuple[SourceCourse, dict[str, Any]]:
    row = await fetch_one(
        conn,
        "select c.code, c.title, c.credits, c.program_id, d.code as department_code, "
        "d.name as department, r.code as regulation, o.academic_year, o.semester, o.section, "
        "coalesce(nullif(p.full_name, ''), p.email, '') as faculty, p.email as faculty_email "
        "from app.course_offerings o join app.courses c on c.id = o.course_id "
        "join app.departments d on d.id = c.department_id "
        "join app.regulations r on r.id = c.regulation_id "
        "left join app.profiles p on p.id = o.faculty_id where o.id = %s",
        (offering_id,),
    )
    if row is None:
        raise JobFailedError("OFFERING_NOT_FOUND")
    return SourceCourse.model_validate(row), row


async def load_approval(conn: Conn, entity: Entity) -> SourceApproval:
    rows = await fetch_all(
        conn,
        "select a.to_state::text as to_state, a.created_at, "
        "coalesce(nullif(p.full_name, ''), p.email, '') as actor "
        "from app.approvals a left join app.profiles p on p.id = a.actor_id "
        "where a.entity_type = %s and a.entity_id = %s and a.entity_version = %s "
        "order by a.created_at",
        (entity.type, entity.id, entity.version),
    )
    last = {r["to_state"]: r for r in rows}
    return SourceApproval(
        version=entity.version,
        status=entity.status,
        submitted_by=last["submitted"]["actor"] if "submitted" in last else "",
        approved_by=last["approved"]["actor"] if "approved" in last else "",
        approved_at=last["approved"]["created_at"] if "approved" in last else None,
        released_at=last["released"]["created_at"] if "released" in last else None,
    )


async def load_outcomes(conn: Conn, syllabus_version_id: UUID) -> list[tuple[str, str]]:
    rows = await fetch_all(
        conn,
        "select code, statement from app.course_outcomes where syllabus_version_id = %s "
        "order by position, code",
        (syllabus_version_id,),
    )
    return [(r["code"], r["statement"]) for r in rows]


async def load_co_po(conn: Conn, matrix_id: UUID | None, program_id: UUID | None) -> SourceCoPo:
    matrix = None
    if matrix_id is not None:
        matrix = await fetch_one(
            conn,
            "select syllabus_version_id, status::text as status, averages, averaging_method "
            "from app.co_po_matrices where id = %s",
            (matrix_id,),
        )
    if matrix is None or matrix["status"] != "confirmed" or matrix["averages"] is None:
        raise JobFailedError("CO_PO_NOT_CONFIRMED")
    outcomes = await fetch_all(
        conn,
        "select code from app.program_outcomes where program_id = %s "
        "union all select code from app.pso where program_id = %s",
        (program_id, program_id),
    )
    cos = await load_outcomes(conn, matrix["syllabus_version_id"])
    cells = await fetch_all(
        conn,
        "select co.code as co, coalesce(po.code, ps.code) as outcome, m.level "
        "from app.co_po_mappings m join app.course_outcomes co on co.id = m.course_outcome_id "
        "left join app.program_outcomes po on po.id = m.program_outcome_id "
        "left join app.pso ps on ps.id = m.pso_id where co.syllabus_version_id = %s",
        (matrix["syllabus_version_id"],),
    )
    return SourceCoPo(
        course_outcomes=[c for c, _ in cos],
        outcomes=[o["code"] for o in outcomes],
        cells=[SourceCell.model_validate(c) for c in cells],
        averages=matrix["averages"],
        method=matrix["averaging_method"],
    )


async def load_sessions(conn: Conn, plan_id: UUID) -> list[SourceSession]:
    rows = await fetch_all(
        conn,
        "select s.session_no, s.planned_date, s.weekday, s.period, s.slot_kind::text as slot_kind, "
        "u.number as unit_number, s.title, s.objective, s.method, s.co_codes, s.activity, "
        "s.book_references, s.is_buffer, "
        "coalesce((select array_agg(t.title order by array_position(s.topic_ids, t.id)) "
        "from app.topics t where t.id = any (s.topic_ids)), '{}') as topics "
        "from app.lesson_sessions s left join app.units u on u.id = s.unit_id "
        "where s.lesson_plan_id = %s order by s.session_no",
        (plan_id,),
    )
    return [SourceSession.model_validate(r) for r in rows]


async def load_units(conn: Conn, syllabus_version_id: UUID) -> list[SourceUnit]:
    units = await fetch_all(
        conn,
        "select id, number, title, planned_hours as hours from app.units "
        "where syllabus_version_id = %s order by position, number",
        (syllabus_version_id,),
    )
    topics = await fetch_all(
        conn,
        "select t.unit_id, t.title, t.planned_hours from app.topics t join app.units u "
        "on u.id = t.unit_id where u.syllabus_version_id = %s order by t.position",
        (syllabus_version_id,),
    )
    return [
        SourceUnit(
            number=u["number"],
            title=u["title"],
            hours=u["hours"],
            topics=[(t["title"], t["planned_hours"]) for t in topics if t["unit_id"] == u["id"]],
        )
        for u in units
    ]


async def build_document(conn: Conn, entity: Entity, template_version: str) -> Any:
    course, course_row = await load_course(conn, entity.offering_id)
    approval = await load_approval(conn, entity)
    today = dt.datetime.now(dt.UTC).date()
    if entity.type == "lesson_plan":
        plan = await fetch_one(
            conn,
            "select syllabus_version_id, co_po_matrix_id from app.lesson_plans where id = %s",
            (entity.id,),
        )
        if plan is None:
            raise JobFailedError("ENTITY_NOT_FOUND")
        return lesson_plan_doc(
            course=course,
            approval=approval,
            course_outcomes=await load_outcomes(conn, plan["syllabus_version_id"]),
            co_po=await load_co_po(conn, plan["co_po_matrix_id"], course_row["program_id"]),
            sessions=await load_sessions(conn, entity.id),
            generated_on=today,
            template_version=template_version,
        )
    if entity.type == "lecture_material":
        return await lecture_material_doc(conn, entity, course, approval, today, template_version)
    cf = await fetch_one(
        conn,
        "select f.syllabus_version_id, f.co_po_matrix_id, f.lesson_plan_id, f.checklist, "
        "v.textbooks, v.reference_books from app.course_files f "
        "left join app.syllabus_versions v on v.id = f.syllabus_version_id where f.id = %s",
        (entity.id,),
    )
    if cf is None:
        raise JobFailedError("ENTITY_NOT_FOUND")
    if cf["syllabus_version_id"] is None or cf["lesson_plan_id"] is None:
        raise JobFailedError("COURSE_FILE_INCOMPLETE")
    slots = await fetch_all(
        conn,
        "select weekday, start_period, periods, kind::text as kind "
        "from app.offering_timetable_slots where offering_id = %s",
        (entity.offering_id,),
    )
    sections = [
        (s["title"], s["state"], "" if s["state"] == "done" else s["reason"])
        for s in (cf["checklist"] or {}).get("sections", [])
    ]
    return course_file_doc(
        course=course,
        approval=approval,
        sections=sections,
        units=await load_units(conn, cf["syllabus_version_id"]),
        course_outcomes=await load_outcomes(conn, cf["syllabus_version_id"]),
        co_po=await load_co_po(conn, cf["co_po_matrix_id"], course_row["program_id"]),
        sessions=await load_sessions(conn, cf["lesson_plan_id"]),
        timetable=[SourceSlot.model_validate(s) for s in slots],
        textbooks=cf["textbooks"] or [],
        reference_books=cf["reference_books"] or [],
        generated_on=today,
        template_version=template_version,
    )


async def lecture_material_doc(
    conn: Conn,
    entity: Entity,
    course: SourceCourse,
    approval: SourceApproval,
    today: dt.date,
    template_version: str,
) -> LectureMaterialDoc:
    m = await fetch_one(
        conn,
        "select m.topic, m.content, m.sources, u.number as unit_number "
        "from app.lecture_materials m left join app.units u on u.id = m.unit_id where m.id = %s",
        (entity.id,),
    )
    if m is None:
        raise JobFailedError("ENTITY_NOT_FOUND")
    content = LectureMaterialV1.model_validate(m["content"])
    letters = "ABCDEF"
    return LectureMaterialDoc(
        course=course_info(course),
        approval=approval_info(approval),
        lecture=LectureInfo(
            topic=m["topic"],
            unit=str(m["unit_number"] or "-"),
            version=str(entity.version),
            status=entity.status,
        ),
        notes=[
            NoteSectionRow(heading=n.heading, body=n.body, sources=", ".join(n.cites))
            for n in content.notes
        ],
        slides=[
            SlideRow(no=str(i + 1), title=sl.title, bullets=sl.bullets)
            for i, sl in enumerate(content.slides)
        ],
        quiz=[
            QuizRow(
                no=str(i + 1),
                question=q.question,
                options=[f"{letters[k]}. {o}" for k, o in enumerate(q.options)],
                answer=letters[q.answer_index] if 0 <= q.answer_index < len(q.options) else "-",
                explanation=q.explanation,
            )
            for i, q in enumerate(content.quiz)
        ],
        sources=[
            SourceRow(
                key=src["key"], document=src["source_title"], page=str(src.get("page") or "-")
            )
            for src in m["sources"]
        ],
        generated_on=fmt_date(today),
        template_version=template_version,
    )


async def deliver_quiz_form(
    deps: WorkerDeps, entity: Entity, folder_id: str, title: str
) -> str | None:
    """Module 3: the released quiz as a Google Form in the same Drive folder (once per version)."""
    if deps.forms is None:
        raise JobFailedError("FORMS_NOT_CONFIGURED")
    async with deps.pool.connection() as conn:
        m = await fetch_one(
            conn, "select content, form_link from app.lecture_materials where id = %s", (entity.id,)
        )
    if m is None:
        raise JobFailedError("ENTITY_NOT_FOUND")
    if m["form_link"]:
        return str(m["form_link"])
    content = LectureMaterialV1.model_validate(m["content"])
    questions = [
        FormQuestion(
            question=q.question,
            options=q.options,
            answer_index=q.answer_index,
            explanation=q.explanation,
        )
        for q in content.quiz
    ]
    try:
        form = await deps.forms.create_quiz(folder_id, title, questions)
    except Exception as exc:  # Forms/HTTP errors: retry later
        log.warning("output.forms_failed", error=type(exc).__name__)
        raise JobFailedError("FORMS_UNAVAILABLE", transient=True) from exc
    async with deps.pool.connection() as conn:
        await conn.execute(
            "update app.lecture_materials set form_id = %s, form_link = %s, delivered_at = now() "
            "where id = %s",
            (form.id, form.web_link, entity.id),
        )
    await _audit(deps, "output.form_created", entity.id, {"questions": len(questions)})
    return form.web_link


# ---------------------------------------------------------------- render
ANSWER_KEY_TEMPLATE = "repo:lecture_answer_key/v1/template.docx"  # faculty/HoD only


async def _template_bytes(deps: WorkerDeps, storage_path: str) -> bytes:
    if is_repo_path(storage_path):
        return read_repo_template(storage_path)
    return await deps.storage.download(deps.settings.storage_bucket_course_files, storage_path)


async def _audit(deps: WorkerDeps, action: str, entity_id: UUID, details: dict[str, Any]) -> None:
    async with deps.pool.connection() as conn:
        await conn.execute(
            "insert into ops.audit_log (actor_kind, action, entity_type, entity_id, details) "
            "values ('worker', %s, 'output_version', %s, %s)",
            (action, str(entity_id), Jsonb(details)),
        )


async def render_output(
    deps: WorkerDeps,
    *,
    entity_type: str,
    entity_id: UUID,
    entity_version: int,
    execution_id: UUID | None = None,
) -> dict[str, Any]:
    """Render once per (entity, version, active template). Returns ids/counts only."""
    async with deps.pool.connection() as conn:
        entity = await load_entity(conn, entity_type, entity_id)
        if entity is None:
            raise JobFailedError("ENTITY_NOT_FOUND")
        if entity.version != entity_version:
            raise JobFailedError("STALE_VERSION")
        if entity.status not in FINAL:
            raise JobFailedError("NOT_APPROVED")  # drafts are never rendered
        template = await fetch_one(
            conn,
            "select id, version, storage_path from app.templates where name = %s and active",
            (entity_type,),
        )
        if template is None:
            raise JobFailedError("NO_ACTIVE_TEMPLATE")
        existing = await fetch_one(
            conn,
            "select id from app.output_versions where entity_type = %s and entity_id = %s "
            "and version = %s and template_id = %s",
            (entity_type, entity_id, entity_version, template["id"]),
        )
        if existing is not None:
            return {"output_version_id": str(existing["id"]), "created": False}
        requester = None
        if execution_id is not None:
            ex = await fetch_one(
                conn,
                "select requested_by from ops.workflow_executions where id = %s",
                (execution_id,),
            )
            requester = ex["requested_by"] if ex else None
        document = await build_document(conn, entity, template["version"])

    try:
        template_bytes = await _template_bytes(deps, template["storage_path"])
    except StorageError as exc:
        raise JobFailedError("TEMPLATE_UNAVAILABLE", transient=exc.status >= 500) from exc
    try:
        docx = render_docx(template_bytes, document)
    except RenderError as exc:
        log.warning("output.render_failed", entity_id=str(entity_id), error=type(exc).__name__)
        raise JobFailedError("RENDER_FAILED") from exc
    try:
        pdf = await deps.converter.docx_to_pdf(docx)
    except ConversionError as exc:
        raise JobFailedError("PDF_CONVERSION_FAILED", transient=True) from exc

    # lecture notes: the quiz answers go to a separate key (faculty/HoD only, never Drive)
    key_docx = key_pdf = None
    if entity_type == "lecture_material":
        try:
            key_docx = render_docx(read_repo_template(ANSWER_KEY_TEMPLATE), document)
            key_pdf = await deps.converter.docx_to_pdf(key_docx)
        except RenderError as exc:
            raise JobFailedError("RENDER_FAILED") from exc
        except ConversionError as exc:
            raise JobFailedError("PDF_CONVERSION_FAILED", transient=True) from exc

    bucket = deps.settings.storage_bucket_course_files
    stem = f"outputs/{entity.offering_id}/{uuid.uuid4().hex}"
    try:
        await deps.storage.upload(bucket, f"{stem}.docx", docx, DOCX_MIME)
        await deps.storage.upload(bucket, f"{stem}.pdf", pdf, PDF_MIME)
        if key_docx is not None and key_pdf is not None:
            await deps.storage.upload(bucket, f"{stem}.answer-key.docx", key_docx, DOCX_MIME)
            await deps.storage.upload(bucket, f"{stem}.answer-key.pdf", key_pdf, PDF_MIME)
    except StorageError as exc:
        raise JobFailedError("STORAGE_UNAVAILABLE", transient=exc.status >= 500) from exc

    async with deps.pool.connection() as conn:
        row = await fetch_one(
            conn,
            "insert into app.output_versions (offering_id, entity_type, entity_id, version, "
            "template_id, template_version, template_sha256, docx_path, pdf_path, docx_sha256, "
            "pdf_sha256, created_by, workflow_execution_id, answer_key_docx_path, "
            "answer_key_pdf_path) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "on conflict (entity_type, entity_id, version, template_id) do nothing returning id",
            (
                entity.offering_id,
                entity_type,
                entity_id,
                entity_version,
                template["id"],
                template["version"],
                sha256(template_bytes),
                f"{stem}.docx",
                f"{stem}.pdf",
                sha256(docx),
                sha256(pdf),
                requester,
                execution_id,
                f"{stem}.answer-key.docx" if key_docx is not None else None,
                f"{stem}.answer-key.pdf" if key_pdf is not None else None,
            ),
        )
    if row is None:  # another run won the race: drop our copies, use theirs
        for ext in ("docx", "pdf", "answer-key.docx", "answer-key.pdf"):
            try:
                await deps.storage.delete(bucket, f"{stem}.{ext}")
            except StorageError:
                log.warning("output.cleanup_failed", path_kind=ext)
        return await render_output(
            deps, entity_type=entity_type, entity_id=entity_id, entity_version=entity_version
        )
    details = {
        "entity_type": entity_type,
        "entity_id": str(entity_id),
        "entity_version": entity_version,
        "template_version": template["version"],
        "docx_sha256": sha256(docx),
        "pdf_sha256": sha256(pdf),
    }
    await _audit(deps, "output.rendered", row["id"], details)
    log.info("output.rendered", output_version_id=str(row["id"]), entity_type=entity_type)
    return {"output_version_id": str(row["id"]), "created": True}


# ---------------------------------------------------------------- deliver
def drive_name(course_code: str, kind: str, version: int, topic: str | None) -> str:
    """What + version, e.g. "TST101 Lesson plan v3", "TST101 Lecture notes - Stacks v1",
    "TST101 Lecture notes - Stacks quiz v1", "TST101 Resources v2"."""
    if kind in ("lecture_material", "quiz"):
        what = f"Lecture notes - {topic}" if topic else "Lecture notes"
        if kind == "quiz":
            what += " quiz"
    else:
        what = LABELS[kind]
    return clean_part(f"{course_code} {what} v{version}")


async def supersede(
    deps: WorkerDeps, drive: DriveClient, parts: list[str], file_ids: list[str | None]
) -> int:
    """Move older releases into <Section folder>/Superseded. Never deletes; a file that is
    gone or cannot be moved is logged and skipped (the new release is already delivered)."""
    ids = [f for f in file_ids if f]
    if not ids:
        return 0
    target = await drive.ensure_folder([*parts, SUPERSEDED])
    moved = 0
    for file_id in ids:
        try:
            await drive.move(file_id, target)
            moved += 1
        except Exception as exc:  # the new release stays delivered either way
            log.warning("output.supersede_failed", error=type(exc).__name__)
    return moved


async def deliver_output(
    deps: WorkerDeps,
    drive: DriveClient,
    mailer: Mailer,
    *,
    entity_type: str,
    entity_id: UUID,
    entity_version: int,
    execution_id: UUID | None = None,
) -> dict[str, Any]:
    async with deps.pool.connection() as conn:
        entity = await load_entity(conn, entity_type, entity_id)
    if entity is None:
        raise JobFailedError("ENTITY_NOT_FOUND")
    if entity.status != "released" or entity.version != entity_version:
        raise JobFailedError("NOT_RELEASED")  # rule 2: delivery only after release
    if entity_type == "resource_list":
        return await deliver_resource_list(deps, drive, mailer, entity)

    rendered = await render_output(
        deps,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_version=entity_version,
        execution_id=execution_id,
    )
    output_id = UUID(rendered["output_version_id"])
    async with deps.pool.connection() as conn:
        out = await fetch_one(
            conn,
            "select id, docx_path, pdf_path, delivered_at, drive_pdf_file_id, drive_pdf_link, "
            "drive_folder_path from app.output_versions where id = %s",
            (output_id,),
        )
        if out is None:
            raise JobFailedError("OUTPUT_NOT_FOUND")
        if out["delivered_at"] is not None:
            return {"output_version_id": str(output_id), "delivered": False}
        topic = None
        if entity_type == "lecture_material":
            m = await fetch_one(
                conn, "select topic from app.lecture_materials where id = %s", (entity_id,)
            )
            topic = m["topic"] if m else None
        course, course_row = await load_course(conn, entity.offering_id)
        hod_emails = await fetch_all(
            conn,
            "select distinct p.email from app.approvals a join app.profiles p on p.id = a.actor_id "
            "where a.entity_type = %s and a.entity_id = %s and a.to_state = 'released'",
            (entity_type, entity_id),
        )

    fields = {
        "department": course_row["department_code"],
        "course_code": course.code,
        "course_title": course.title,
        "academic_year": course.academic_year,
        "semester": str(course.semester),
        "section": course.section,
    }
    parts = folder_parts(deps.settings.drive_folder_layout, fields)
    bucket = deps.settings.storage_bucket_course_files
    try:
        docx = await deps.storage.download(bucket, out["docx_path"])
        pdf = await deps.storage.download(bucket, out["pdf_path"])
    except StorageError as exc:
        raise JobFailedError("STORAGE_UNAVAILABLE", transient=exc.status >= 500) from exc
    name = drive_name(course.code, entity_type, entity_version, topic)
    try:
        folder_id = await drive.ensure_folder(parts)
        # always new files (never a revision over an older release)
        docx_file = await drive.upload(folder_id, f"{name}.docx", docx, DOCX_MIME, None)
        pdf_file = await drive.upload(folder_id, f"{name}.pdf", pdf, PDF_MIME, None)
    except JobFailedError:
        raise
    except Exception as exc:  # Drive/HTTP/OS errors: retry later
        log.warning("output.drive_failed", error=type(exc).__name__)
        raise JobFailedError("DRIVE_UNAVAILABLE", transient=True) from exc

    folder_path = "/".join(parts)
    async with deps.pool.connection() as conn:
        await conn.execute(
            "update app.output_versions set drive_folder_path = %s, drive_docx_file_id = %s, "
            "drive_pdf_file_id = %s, drive_pdf_link = %s, delivered_at = now() where id = %s",
            (folder_path, docx_file.id, pdf_file.id, pdf_file.web_link, output_id),
        )
        # older releases of the same thing (same topic for lecture notes) -> Superseded/
        older = await fetch_all(
            conn,
            "select o.id, o.drive_docx_file_id, o.drive_pdf_file_id from app.output_versions o "
            "left join app.lecture_materials m on m.id = o.entity_id "
            "where o.offering_id = %s and o.entity_type = %s and o.id <> %s "
            "and o.delivered_at is not null and o.drive_pdf_file_id is not null "
            "and o.drive_folder_path = %s and (%s::text is null or m.topic = %s)",
            (entity.offering_id, entity_type, output_id, folder_path, topic, topic),
        )
    superseded = await supersede(
        deps,
        drive,
        parts,
        [f for o in older for f in (o["drive_docx_file_id"], o["drive_pdf_file_id"])],
    )
    if older:
        async with deps.pool.connection() as conn:
            await conn.execute(
                "update app.output_versions set drive_folder_path = %s where id = any(%s)",
                ("/".join([*parts, SUPERSEDED]), [o["id"] for o in older]),
            )
    await _audit(
        deps,
        "output.delivered",
        output_id,
        {
            "drive_folder_path": folder_path,
            "superseded_files": superseded,
            "entity_type": entity_type,
            "entity_version": entity_version,
        },
    )

    form_line = ""
    if entity_type == "lecture_material":
        form_link = await deliver_quiz_form(
            deps, entity, folder_id, drive_name(course.code, "quiz", entity_version, topic)
        )
        async with deps.pool.connection() as conn:  # older quizzes on the same topic
            old_forms = await fetch_all(
                conn,
                "select form_id from app.lecture_materials where offering_id = %s and id <> %s "
                "and topic = %s and form_id is not null",
                (entity.offering_id, entity.id, topic),
            )
        await supersede(deps, drive, parts, [f["form_id"] for f in old_forms])
        form_line = f"Quiz (Google Form): {form_link}\n"
    recipients = sorted(
        {e for e in [course_row["faculty_email"], *(r["email"] for r in hod_emails)] if e}
    )
    label = LABELS[entity_type].lower()
    app_link = deps.settings.app_public_url.rstrip("/") + APP_PATHS[entity_type].format(
        id=entity_id, offering_id=entity.offering_id
    )
    alert = Alert(
        to=recipients,
        subject=f"Released: {label} {course.code} section {course.section} (v{entity_version})",
        body=(
            f"The {label} for {course.code}, {course.academic_year}, section {course.section} "
            f"(version {entity_version}) {'have' if label.endswith('notes') else 'has'} "
            "been released.\n\n"
            f"Drive (PDF): {pdf_file.web_link}\n"
            f"{form_line}"
            f"Studio: {app_link}\n"
        ),
    )
    sent = 0
    try:
        if recipients:
            await mailer.send(alert)
            sent = len(recipients)
    except Exception as exc:  # an alert must not undo a delivery
        log.warning("alert.email_failed", error=type(exc).__name__)
    await _audit(deps, "alert.email", output_id, {"recipients": len(recipients), "sent": sent})
    return {"output_version_id": str(output_id), "delivered": True, "emails": sent}


# ---------------------------------------------------------------- Module 4: Sheet on release
def _minutes(seconds: int | None) -> str:
    return "" if seconds is None else f"{round(seconds / 60)} min"


async def deliver_resource_list(
    deps: WorkerDeps, drive: DriveClient, mailer: Mailer, entity: Entity
) -> dict[str, Any]:
    """Released resource list -> a Sheet (CSV locally) with OUR data only (confirmed title,
    URL, ...), never YouTube API metadata -> link-only email. Re-release updates the file."""
    if deps.sheets is None:
        raise JobFailedError("DELIVERY_NOT_CONFIGURED")
    async with deps.pool.connection() as conn:
        listing = await fetch_one(
            conn,
            "select delivered_at, sheet_file_id from app.resource_lists where id = %s",
            (entity.id,),
        )
        if listing is None:
            raise JobFailedError("ENTITY_NOT_FOUND")
        if listing["delivered_at"] is not None:
            return {"resource_list_id": str(entity.id), "delivered": False}
        rows = await fetch_all(
            conn,
            "select u.number as unit, i.type::text as type, i.confirmed_title, i.source, i.url, "
            "i.duration_s, i.co_codes, i.added_by, i.link_status::text as link_status, "
            "i.checked_at from app.resource_items i left join app.units u on u.id = i.unit_id "
            "where i.resource_list_id = %s and not i.removed order by u.number, i.position",
            (entity.id,),
        )
        older = await fetch_all(
            conn,
            "select sheet_file_id from app.resource_lists where offering_id = %s "
            "and id <> %s and sheet_file_id is not null",
            (entity.offering_id, entity.id),
        )
        course, course_row = await load_course(conn, entity.offering_id)
        hod_emails = await fetch_all(
            conn,
            "select distinct p.email from app.approvals a join app.profiles p on p.id = a.actor_id "
            "where a.entity_type = 'resource_list' and a.entity_id = %s "
            "and a.to_state = 'released'",
            (entity.id,),
        )
    sheet_rows = [
        [
            "" if r["unit"] is None else str(r["unit"]),
            r["type"],
            r["confirmed_title"] or r["url"],
            r["source"],
            r["url"],
            _minutes(r["duration_s"]),
            ", ".join(r["co_codes"] or []),
            r["added_by"],
            r["link_status"],
            r["checked_at"].strftime("%d-%m-%Y %H:%M") if r["checked_at"] else "",
        ]
        for r in rows
    ]
    fields = {
        "department": course_row["department_code"],
        "course_code": course.code,
        "course_title": course.title,
        "academic_year": course.academic_year,
        "semester": str(course.semester),
        "section": course.section,
    }
    parts = folder_parts(deps.settings.drive_folder_layout, fields)
    try:
        folder_id = await drive.ensure_folder(parts)
        sheet = await deps.sheets.write(
            folder_id,
            drive_name(course.code, "resource_list", entity.version, None),
            sheet_rows,
            None,  # a new Sheet per released version, never an overwrite
        )
    except Exception as exc:
        log.warning("resources.sheet_failed", error=type(exc).__name__)
        raise JobFailedError("DRIVE_UNAVAILABLE", transient=True) from exc
    async with deps.pool.connection() as conn:
        await conn.execute(
            "update app.resource_lists set sheet_file_id = %s, sheet_link = %s, "
            "delivered_at = now() where id = %s",
            (sheet.id, sheet.web_link, entity.id),
        )
        await conn.execute(
            "insert into ops.audit_log (actor_kind, action, entity_type, entity_id, details) "
            "values ('worker', 'resources.delivered', 'resource_list', %s, %s)",
            (
                str(entity.id),
                Jsonb({"rows": len(sheet_rows), "superseded_files": len(older)}),
            ),
        )
    await supersede(deps, drive, parts, [o["sheet_file_id"] for o in older])
    recipients = sorted(
        {e for e in [course_row["faculty_email"], *(r["email"] for r in hod_emails)] if e}
    )
    app_link = deps.settings.app_public_url.rstrip("/") + APP_PATHS["resource_list"].format(
        id=entity.id
    )
    sent = 0
    try:
        if recipients:
            await mailer.send(
                Alert(
                    to=recipients,
                    subject=f"Released: resources {course.code} section {course.section} "
                    f"(v{entity.version})",
                    body=(
                        f"The resource list for {course.code}, {course.academic_year}, section "
                        f"{course.section} (version {entity.version}) has been released.\n\n"
                        f"Sheet: {sheet.web_link}\nStudio: {app_link}\n"
                    ),
                )
            )
            sent = len(recipients)
    except Exception as exc:
        log.warning("alert.email_failed", error=type(exc).__name__)
    return {
        "resource_list_id": str(entity.id),
        "delivered": True,
        "rows": len(sheet_rows),
        "emails": sent,
    }
