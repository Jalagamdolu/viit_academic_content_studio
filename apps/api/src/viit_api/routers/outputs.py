"""Phase 5: rendered outputs (DOCX/PDF downloads, Drive links) and course files.

- Outputs exist only for approved/released documents (the worker never renders drafts).
  Downloads are short-lived signed URLs: the owner faculty, their HoD, and IQAC for
  approved/released documents (rule table: Kind.OUTPUT). Every download is audit-logged.
- A course file is built only from final parts (locked syllabus, confirmed CO-PO, approved
  lesson plan, timetable); viit_rules.course_file decides done/pending/missing per section.
  Same approval state machine as lesson plans; release queues Drive delivery + an alert.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field
from viit_core.db import fetch_all, fetch_one
from viit_core.storage import StorageError
from viit_rules.course_file import CompletenessReport, CourseFileInputs, check_completeness

from viit_api.audit import audit
from viit_api.authz import Action, Kind, Resource, authorize, is_allowed
from viit_api.crud import not_found
from viit_api.deps import Ctx
from viit_api.routers.module1 import conflict, unprocessable, use_job_queue
from viit_api.routers.syllabus import storage_of

router = APIRouter(tags=["outputs"])

EntityType = Literal["lesson_plan", "course_file", "lecture_material"]
ENTITY_TABLES: dict[str, str] = {
    "lesson_plan": "app.lesson_plans",
    "course_file": "app.course_files",
    "lecture_material": "app.lecture_materials",
}


# ================================================================ outputs
class OutputOut(BaseModel):
    id: UUID
    entity_type: str
    entity_id: UUID
    version: int
    template_version: str | None
    created_at: datetime
    has_docx: bool
    has_pdf: bool
    has_answer_key: bool = False  # lecture notes: faculty/HoD-only quiz key (never on Drive)
    drive_pdf_link: str | None
    drive_folder_path: str | None
    delivered_at: datetime | None


class DownloadUrl(BaseModel):
    url: str
    expires_in: int


async def _entity(ctx: Ctx, entity_type: str, entity_id: UUID) -> dict[str, Any]:
    table = ENTITY_TABLES.get(entity_type)
    if table is None:
        raise not_found()
    row = await fetch_one(
        ctx.conn,
        "select e.id, e.offering_id, e.status::text as status, e.created_by, e.edited_by, "  # noqa: S608
        f"o.faculty_id, c.department_id from {table} e "
        "join app.course_offerings o on o.id = e.offering_id "
        "join app.courses c on c.id = o.course_id where e.id = %s",
        (entity_id,),
    )
    if row is None:
        raise not_found()
    return row


def _output_resource(e: dict[str, Any]) -> Resource:
    return Resource(
        Kind.OUTPUT,
        id=e["id"],
        department_id=e["department_id"],
        owner_id=e["faculty_id"],
        state=e["status"],
    )


@router.get("/outputs", response_model=list[OutputOut])
async def list_outputs(entity_type: EntityType, entity_id: UUID, ctx: Ctx) -> list[OutputOut]:
    entity = await _entity(ctx, entity_type, entity_id)
    authorize(ctx.user, Action.READ, _output_resource(entity))
    rows = await fetch_all(
        ctx.conn,
        "select id, entity_type::text as entity_type, entity_id, version, template_version, "
        "created_at, docx_path is not null as has_docx, pdf_path is not null as has_pdf, "
        "answer_key_pdf_path is not null as has_answer_key, "
        "drive_pdf_link, drive_folder_path, delivered_at from app.output_versions "
        "where entity_type = %s and entity_id = %s order by version desc, created_at desc",
        (entity_type, entity_id),
    )
    return [OutputOut.model_validate(r) for r in rows]


@router.get("/outputs/{output_id}/download", response_model=DownloadUrl)
async def download_output(
    output_id: UUID,
    request: Request,
    ctx: Ctx,
    format: Literal["pdf", "docx", "answer_key_pdf", "answer_key_docx"] = "pdf",
) -> DownloadUrl:
    row = await fetch_one(
        ctx.conn,
        "select id, entity_type::text as entity_type, entity_id, docx_path, pdf_path, "
        "answer_key_docx_path, answer_key_pdf_path from app.output_versions where id = %s",
        (output_id,),
    )
    if row is None:  # RLS hides outputs the caller may not read
        raise not_found()
    entity = await _entity(ctx, row["entity_type"], row["entity_id"])
    authorize(ctx.user, Action.READ, _output_resource(entity))
    if format.startswith("answer_key"):
        # the owner faculty and their HoD only (no state: read-only roles never qualify)
        authorize(
            ctx.user,
            Action.READ,
            Resource(
                Kind.COURSE_CONTENT,
                department_id=entity["department_id"],
                owner_id=entity["faculty_id"],
            ),
        )
    path = {
        "pdf": row["pdf_path"],
        "docx": row["docx_path"],
        "answer_key_pdf": row["answer_key_pdf_path"],
        "answer_key_docx": row["answer_key_docx_path"],
    }[format]
    if path is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This file is not ready yet.")
    settings = request.app.state.settings
    try:
        url = await storage_of(request).signed_url(
            settings.storage_bucket_course_files, path, settings.signed_url_ttl_s
        )
    except StorageError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "File storage is unavailable"
        ) from None
    await audit(
        ctx,
        "output.download",
        entity_type="output_version",
        entity_id=output_id,
        department_id=entity["department_id"],
        details={"format": format},
    )
    return DownloadUrl(url=url, expires_in=settings.signed_url_ttl_s)


# ================================================================ course files
class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comment: str | None = Field(default=None, max_length=2000)


class ApprovalOut(BaseModel):
    to_state: str
    actor_name: str | None
    comment: str | None
    created_at: datetime


class CourseFileOut(BaseModel):
    id: UUID
    version: int
    status: str
    syllabus_version_id: UUID | None
    co_po_matrix_id: UUID | None
    lesson_plan_id: UUID | None
    checklist: CompletenessReport | None  # as stored at the last refresh
    approvals: list[ApprovalOut]
    can_refresh: bool
    can_submit: bool
    can_review: bool
    can_release: bool


class CourseFileView(BaseModel):
    offering_id: UUID
    course_code: str
    course_title: str
    academic_year: str
    section: str
    # what the course file would contain right now; None for read-only roles (IQAC), who
    # see only the latest approved/released version
    live: CompletenessReport | None
    links: dict[str, str | None]  # ids the checklist's fix links need
    current: CourseFileOut | None
    can_create: bool


async def _offering(ctx: Ctx, offering_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select o.id, o.faculty_id, o.academic_year, o.section, c.code, c.title, "
        "c.department_id from app.course_offerings o join app.courses c on c.id = o.course_id "
        "where o.id = %s",
        (offering_id,),
    )
    if row is None:
        raise not_found()
    return row


async def _gather(ctx: Ctx, offering: dict[str, Any]) -> tuple[CourseFileInputs, dict[str, Any]]:
    """What exists for the offering now, and the final parts a course file would use."""
    oid = offering["id"]
    sv = await fetch_one(
        ctx.conn,
        "select id, status::text as status from app.syllabus_versions where offering_id = %s "
        "order by (status = 'locked') desc, version desc limit 1",
        (oid,),
    )
    cos = matrix = plan = None
    if sv is not None:
        cos = await fetch_one(
            ctx.conn,
            "select count(*)::int as n from app.course_outcomes where syllabus_version_id = %s",
            (sv["id"],),
        )
        matrix = await fetch_one(
            ctx.conn,
            "select id, status::text as status from app.co_po_matrices "
            "where syllabus_version_id = %s",
            (sv["id"],),
        )
        plan = await fetch_one(
            ctx.conn,
            "select id, status::text as status from app.lesson_plans "
            "where syllabus_version_id = %s "
            "order by (status in ('approved', 'released')) desc, version desc limit 1",
            (sv["id"],),
        )
    slots = await fetch_one(
        ctx.conn,
        "select count(*)::int as n from app.offering_timetable_slots where offering_id = %s",
        (oid,),
    )
    resources = (
        await fetch_one(
            ctx.conn,
            "select status::text as status from app.resource_lists where syllabus_version_id = %s "
            "order by (status in ('approved', 'released')) desc, version desc limit 1",
            (sv["id"],),
        )
        if sv
        else None
    )
    lectures = await fetch_one(
        ctx.conn,
        "select count(*) filter (where status in ('approved', 'released'))::int as final, "
        "count(*) filter (where status not in ('approved', 'released'))::int as open "
        "from app.lecture_materials where offering_id = %s",
        (oid,),
    )
    inputs = CourseFileInputs(
        faculty_assigned=offering["faculty_id"] is not None,
        syllabus_status=sv["status"] if sv else None,
        course_outcome_count=cos["n"] if cos else 0,
        co_po_status=matrix["status"] if matrix else None,
        lesson_plan_status=plan["status"] if plan else None,
        timetable_slots=slots["n"] if slots else 0,
        resource_list_status=resources["status"] if resources else None,
        lectures_final=lectures["final"] if lectures else 0,
        lectures_in_progress=lectures["open"] if lectures else 0,
    )
    final = {
        "syllabus_version_id": sv["id"] if sv and sv["status"] == "locked" else None,
        "co_po_matrix_id": matrix["id"] if matrix and matrix["status"] == "confirmed" else None,
        "lesson_plan_id": plan["id"]
        if plan and plan["status"] in ("approved", "released")
        else None,
    }
    links = {
        "syllabus_version_id": str(sv["id"]) if sv else None,
        "lesson_plan_id": str(plan["id"]) if plan else None,
    }
    return inputs, {"final": final, "links": links}


async def _course_file(ctx: Ctx, file_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select f.*, f.status::text as status_text, o.faculty_id, c.department_id "
        "from app.course_files f join app.course_offerings o on o.id = f.offering_id "
        "join app.courses c on c.id = o.course_id where f.id = %s",
        (file_id,),
    )
    if row is None:
        raise not_found()
    last = await fetch_one(
        ctx.conn,
        "select actor_id from app.approvals where entity_type = 'course_file' "
        "and entity_id = %s and to_state = 'submitted' order by created_at desc limit 1",
        (file_id,),
    )
    row["submitted_by"] = last["actor_id"] if last else None
    return row


def _file_resource(f: dict[str, Any]) -> Resource:
    return Resource(
        Kind.COURSE_CONTENT,
        id=f["id"],
        department_id=f["department_id"],
        owner_id=f["faculty_id"],
        created_by=f["created_by"],
        submitted_by=f["submitted_by"],
        edited_by=frozenset(f["edited_by"] or []),
        state=f["status_text"],
    )


async def _file_out(ctx: Ctx, f: dict[str, Any]) -> CourseFileOut:
    approvals = await fetch_all(
        ctx.conn,
        "select a.to_state::text as to_state, a.comment, a.created_at, "
        "coalesce(a.actor_name, nullif(p.full_name, ''), p.email) as actor_name "
        "from app.approvals a "
        "left join app.profiles p on p.id = a.actor_id "
        "where a.entity_type = 'course_file' and a.entity_id = %s order by a.created_at",
        (f["id"],),
    )
    resource = _file_resource(f)
    editable = f["status_text"] in ("draft", "changes_requested")
    stored = f["checklist"] or {}
    checklist = CompletenessReport.model_validate(stored) if stored.get("sections") else None
    return CourseFileOut(
        id=f["id"],
        version=f["version"],
        status=f["status_text"],
        syllabus_version_id=f["syllabus_version_id"],
        co_po_matrix_id=f["co_po_matrix_id"],
        lesson_plan_id=f["lesson_plan_id"],
        checklist=checklist,
        approvals=[ApprovalOut.model_validate(a) for a in approvals],
        can_refresh=editable and is_allowed(ctx.user, Action.UPDATE, resource),
        can_submit=editable and is_allowed(ctx.user, Action.SUBMIT, resource),
        can_review=f["status_text"] == "submitted"
        and is_allowed(ctx.user, Action.APPROVE, resource),
        can_release=f["status_text"] == "approved"
        and is_allowed(ctx.user, Action.RELEASE, resource),
    )


def _content_resource(o: dict[str, Any]) -> Resource:
    return Resource(Kind.COURSE_CONTENT, department_id=o["department_id"], owner_id=o["faculty_id"])


@router.get("/offerings/{offering_id}/course-file", response_model=CourseFileView)
async def get_course_file(offering_id: UUID, ctx: Ctx) -> CourseFileView:
    offering = await _offering(ctx, offering_id)
    if not is_allowed(ctx.user, Action.READ, _content_resource(offering)):
        # IQAC: no drafts and no live checklist; only the latest approved/released version
        final = await fetch_one(
            ctx.conn,
            "select id from app.course_files where offering_id = %s "
            "and status in ('approved', 'released') order by version desc limit 1",
            (offering_id,),
        )
        f = await _course_file(ctx, final["id"]) if final else None
        if f is None:
            authorize(ctx.user, Action.READ, _content_resource(offering))  # 403 as before
            raise not_found()  # pragma: no cover - authorize raised
        authorize(ctx.user, Action.READ, _file_resource(f))
        return CourseFileView(
            offering_id=offering_id,
            course_code=offering["code"],
            course_title=offering["title"],
            academic_year=offering["academic_year"],
            section=offering["section"],
            live=None,
            links={},
            current=await _file_out(ctx, f),
            can_create=False,
        )
    inputs, parts = await _gather(ctx, offering)
    latest = await fetch_one(
        ctx.conn,
        "select id from app.course_files where offering_id = %s order by version desc limit 1",
        (offering_id,),
    )
    current = await _file_out(ctx, await _course_file(ctx, latest["id"])) if latest else None
    open_draft = current is not None and current.status in (
        "draft",
        "changes_requested",
        "submitted",
    )
    return CourseFileView(
        offering_id=offering_id,
        course_code=offering["code"],
        course_title=offering["title"],
        academic_year=offering["academic_year"],
        section=offering["section"],
        live=check_completeness(inputs),
        links=parts["links"],
        current=current,
        can_create=not open_draft
        and is_allowed(ctx.user, Action.CREATE, _content_resource(offering)),
    )


@router.get("/course-files/{file_id}", response_model=CourseFileOut)
async def get_course_file_by_id(file_id: UUID, ctx: Ctx) -> CourseFileOut:
    f = await _course_file(ctx, file_id)
    authorize(ctx.user, Action.READ, _file_resource(f))
    return await _file_out(ctx, f)


@router.post(
    "/offerings/{offering_id}/course-files",
    response_model=CourseFileOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_course_file(offering_id: UUID, ctx: Ctx) -> CourseFileOut:
    offering = await _offering(ctx, offering_id)
    authorize(ctx.user, Action.CREATE, _content_resource(offering))
    latest = await fetch_one(
        ctx.conn,
        "select version, status::text as status from app.course_files where offering_id = %s "
        "order by version desc limit 1",
        (offering_id,),
    )
    if latest and latest["status"] in ("draft", "changes_requested", "submitted"):
        raise conflict("Finish the open course file version first.", "OPEN_VERSION_EXISTS")
    inputs, parts = await _gather(ctx, offering)
    report = check_completeness(inputs)
    row = await fetch_one(
        ctx.conn,
        "insert into app.course_files (offering_id, version, syllabus_version_id, "
        "co_po_matrix_id, lesson_plan_id, checklist, created_by) "
        "values (%s, %s, %s, %s, %s, %s, %s) returning id",
        (
            offering_id,
            (latest["version"] + 1) if latest else 1,
            parts["final"]["syllabus_version_id"],
            parts["final"]["co_po_matrix_id"],
            parts["final"]["lesson_plan_id"],
            Jsonb(report.model_dump(mode="json")),
            ctx.user.id,
        ),
    )
    assert row is not None  # noqa: S101 - insert ... returning
    await audit(
        ctx,
        "course_file.create",
        entity_type="course_file",
        entity_id=row["id"],
        department_id=offering["department_id"],
        details={"complete": report.complete},
    )
    return await _file_out(ctx, await _course_file(ctx, row["id"]))


async def _refresh(ctx: Ctx, f: dict[str, Any]) -> CompletenessReport:
    """Re-link the newest final parts and store the checklist (draft versions only)."""
    offering = await _offering(ctx, f["offering_id"])
    inputs, parts = await _gather(ctx, offering)
    report = check_completeness(inputs)
    await ctx.conn.execute(
        "update app.course_files set syllabus_version_id = %s, co_po_matrix_id = %s, "
        "lesson_plan_id = %s, checklist = %s where id = %s",
        (
            parts["final"]["syllabus_version_id"],
            parts["final"]["co_po_matrix_id"],
            parts["final"]["lesson_plan_id"],
            Jsonb(report.model_dump(mode="json")),
            f["id"],
        ),
    )
    return report


@router.post("/course-files/{file_id}/refresh", response_model=CourseFileOut)
async def refresh_course_file(file_id: UUID, ctx: Ctx) -> CourseFileOut:
    f = await _course_file(ctx, file_id)
    authorize(ctx.user, Action.UPDATE, _file_resource(f))
    if f["status_text"] not in ("draft", "changes_requested"):
        raise conflict("This course file version is locked.", "LOCKED")
    report = await _refresh(ctx, f)
    await audit(
        ctx,
        "course_file.refresh",
        entity_type="course_file",
        entity_id=file_id,
        department_id=f["department_id"],
        details={"complete": report.complete},
    )
    return await _file_out(ctx, await _course_file(ctx, file_id))


async def _transition(
    ctx: Ctx, request: Request, file_id: UUID, action: Action, to_state: str, comment: str | None
) -> CourseFileOut:
    f = await _course_file(ctx, file_id)
    authorize(ctx.user, action, _file_resource(f))
    if action == Action.SUBMIT:
        if f["status_text"] not in ("draft", "changes_requested"):
            raise conflict("Only a draft can be submitted.", "NOT_SUBMITTABLE")
        report = await _refresh(ctx, f)  # submit what is true now
        if not report.complete:
            raise unprocessable(
                "Some required sections are not done yet.",
                "INCOMPLETE",
                report=report.model_dump(mode="json"),
            )
        f = await _course_file(ctx, file_id)
    elif action == Action.RELEASE:
        if f["status_text"] != "approved":
            raise conflict("Only an approved course file can be released.", "NOT_APPROVED")
    elif f["status_text"] != "submitted":
        raise conflict("Only a submitted course file can be reviewed.", "NOT_SUBMITTED")
    await use_job_queue(ctx, request)
    await ctx.conn.execute(
        "insert into app.approvals (offering_id, entity_type, entity_id, entity_version, "
        "from_state, to_state, actor_id, comment) "
        "values (%s, 'course_file', %s, %s, %s, %s, %s, %s)",
        (f["offering_id"], file_id, f["version"], f["status_text"], to_state, ctx.user.id, comment),
    )
    await audit(
        ctx,
        f"course_file.{action.value}",
        entity_type="course_file",
        entity_id=file_id,
        department_id=f["department_id"],
        details={"from": f["status_text"], "to": to_state, "has_comment": bool(comment)},
    )
    return await _file_out(ctx, await _course_file(ctx, file_id))


@router.post("/course-files/{file_id}/submit", response_model=CourseFileOut)
async def submit_course_file(
    file_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> CourseFileOut:
    return await _transition(
        ctx, request, file_id, Action.SUBMIT, "submitted", (body or ReviewIn()).comment
    )


@router.post("/course-files/{file_id}/approve", response_model=CourseFileOut)
async def approve_course_file(
    file_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> CourseFileOut:
    return await _transition(
        ctx, request, file_id, Action.APPROVE, "approved", (body or ReviewIn()).comment
    )


@router.post("/course-files/{file_id}/request-changes", response_model=CourseFileOut)
async def request_course_file_changes(
    file_id: UUID, body: ReviewIn, request: Request, ctx: Ctx
) -> CourseFileOut:
    if not (body.comment or "").strip():
        raise unprocessable("Say what should change.", "COMMENT_REQUIRED")
    return await _transition(
        ctx, request, file_id, Action.REQUEST_CHANGES, "changes_requested", body.comment
    )


@router.post("/course-files/{file_id}/release", response_model=CourseFileOut)
async def release_course_file(
    file_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> CourseFileOut:
    return await _transition(
        ctx, request, file_id, Action.RELEASE, "released", (body or ReviewIn()).comment
    )
