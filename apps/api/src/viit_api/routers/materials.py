"""Module 3: lecture material (notes, slide outline, quiz) from the course's own PDFs.

Upload a course PDF -> worker ingests it (text layer -> chunks -> Gemini embeddings in
pgvector) -> faculty ask for a lecture on a topic -> worker retrieves the nearest excerpts
and drafts notes + slides + MCQs citing them -> Python checks -> faculty edit (server
re-checks) -> HoD approves (SoD) -> DOCX/PDF -> release: Drive + Google Form + email link.
Owner faculty and their HoD only (RLS); IQAC has no access to lecture material.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field
from viit_core.db import fetch_all, fetch_one
from viit_core.logging import get_logger
from viit_core.storage import StorageError
from viit_documents.uploads import UploadRejectedError, validate_upload
from viit_rules.materials import check_material
from viit_schemas.llm.lecture_material import LectureMaterialV1
from viit_schemas.syllabus import ValidationReport

from viit_api.audit import audit
from viit_api.authz import Action, Kind, Resource, authorize, is_allowed
from viit_api.crud import not_found
from viit_api.deps import Ctx
from viit_api.filenames import clean_filename, filename_from_content_disposition
from viit_api.routers.module1 import ReviewIn, _enqueue, conflict, unprocessable, use_job_queue
from viit_api.routers.syllabus import storage_of

router = APIRouter(tags=["materials"])
log = get_logger("viit_api.materials")


class SourceOut(BaseModel):
    id: UUID
    title: str
    status: str
    pages: int | None
    chunks: int | None
    error_code: str | None
    created_at: datetime


class MaterialSummary(BaseModel):
    id: UUID
    version: int
    topic: str
    status: str
    created_at: datetime


class UnitOut(BaseModel):
    id: UUID
    number: int | None
    title: str


class MaterialsView(BaseModel):
    offering_id: UUID
    syllabus_version_id: UUID | None  # the locked syllabus, if any
    units: list[UnitOut]
    sources: list[SourceOut]
    materials: list[MaterialSummary]
    can_upload: bool
    can_generate: bool


class CitedSource(BaseModel):
    key: str
    source_title: str
    page: int | None
    excerpt: str


class MaterialOut(BaseModel):
    id: UUID
    offering_id: UUID
    version: int
    status: str
    topic: str
    unit_id: UUID | None
    content: LectureMaterialV1
    sources: list[CitedSource]
    report: ValidationReport
    form_link: str | None
    can_edit: bool
    can_submit: bool
    can_review: bool
    can_release: bool


async def _offering(ctx: Ctx, offering_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select o.id, o.faculty_id, c.department_id from app.course_offerings o "
        "join app.courses c on c.id = o.course_id where o.id = %s",
        (offering_id,),
    )
    if row is None:
        raise not_found()
    return row


def _content(o: dict[str, Any], state: str | None = None) -> Resource:
    return Resource(
        Kind.COURSE_CONTENT,
        id=o.get("id"),
        department_id=o["department_id"],
        owner_id=o["faculty_id"],
        created_by=o.get("created_by"),
        submitted_by=o.get("submitted_by"),
        edited_by=frozenset(o.get("edited_by") or []),
        state=state,
    )


async def _material(ctx: Ctx, material_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select m.*, m.status::text as status_text, o.faculty_id, c.department_id "
        "from app.lecture_materials m "
        "join app.course_offerings o on o.id = m.offering_id "
        "join app.courses c on c.id = o.course_id where m.id = %s",
        (material_id,),
    )
    if row is None:
        raise not_found()
    last = await fetch_one(
        ctx.conn,
        "select actor_id from app.approvals where entity_type = 'lecture_material' "
        "and entity_id = %s and to_state = 'submitted' order by created_at desc limit 1",
        (material_id,),
    )
    row["submitted_by"] = last["actor_id"] if last else None
    return row


def _check(content: LectureMaterialV1, m: dict[str, Any]) -> ValidationReport:
    texts = {s["key"]: s.get("text") or s.get("excerpt") or "" for s in m["sources"]}
    return check_material(content, [s["key"] for s in m["sources"]], texts)


def _out(ctx: Ctx, m: dict[str, Any]) -> MaterialOut:
    content = LectureMaterialV1.model_validate(m["content"])
    report = _check(content, m)
    resource = _content(m, m["status_text"])
    editable = m["status_text"] in ("draft", "changes_requested")
    return MaterialOut(
        id=m["id"],
        offering_id=m["offering_id"],
        version=m["version"],
        status=m["status_text"],
        topic=m["topic"],
        unit_id=m["unit_id"],
        content=content,
        sources=[CitedSource.model_validate(s) for s in m["sources"]],
        report=report,
        form_link=m["form_link"],
        can_edit=editable and is_allowed(ctx.user, Action.UPDATE, resource),
        can_submit=editable and report.passed and is_allowed(ctx.user, Action.SUBMIT, resource),
        can_review=m["status_text"] == "submitted"
        and is_allowed(ctx.user, Action.APPROVE, resource),
        can_release=m["status_text"] == "approved"
        and is_allowed(ctx.user, Action.RELEASE, resource),
    )


@router.get("/offerings/{offering_id}/materials", response_model=MaterialsView)
async def materials_view(offering_id: UUID, ctx: Ctx) -> MaterialsView:
    o = await _offering(ctx, offering_id)
    authorize(ctx.user, Action.READ, _content(o))
    sv = await fetch_one(
        ctx.conn,
        "select id from app.syllabus_versions where offering_id = %s and status = 'locked' "
        "order by version desc limit 1",
        (offering_id,),
    )
    units = (
        await fetch_all(
            ctx.conn,
            "select id, number, title from app.units where syllabus_version_id = %s "
            "order by position, number",
            (sv["id"],),
        )
        if sv
        else []
    )
    sources = await fetch_all(
        ctx.conn,
        "select id, title, status, pages, chunks, error_code, created_at "
        "from app.material_sources where offering_id = %s order by created_at desc",
        (offering_id,),
    )
    materials = await fetch_all(
        ctx.conn,
        "select id, version, topic, status::text as status, created_at "
        "from app.lecture_materials where offering_id = %s order by version desc",
        (offering_id,),
    )
    may_create = is_allowed(ctx.user, Action.CREATE, _content(o))
    return MaterialsView(
        offering_id=offering_id,
        syllabus_version_id=sv["id"] if sv else None,
        units=[UnitOut.model_validate(u) for u in units],
        sources=[SourceOut.model_validate(s) for s in sources],
        materials=[MaterialSummary.model_validate(m) for m in materials],
        can_upload=may_create,
        can_generate=may_create and sv is not None and any(s["status"] == "ready" for s in sources),
    )


@router.post("/offerings/{offering_id}/materials/uploads", status_code=status.HTTP_202_ACCEPTED)
async def upload_material(
    offering_id: UUID,
    request: Request,
    ctx: Ctx,
    content_disposition: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    o = await _offering(ctx, offering_id)
    authorize(ctx.user, Action.CREATE, _content(o))
    settings = request.app.state.settings
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > settings.upload_max_bytes:
            raise HTTPException(
                status.HTTP_413_CONTENT_TOO_LARGE,
                {"code": "FILE_TOO_LARGE", "message": "The file is larger than 20 MB."},
            )
        chunks.append(chunk)
    data = b"".join(chunks)
    try:
        info = validate_upload(
            data, max_bytes=settings.upload_max_bytes, max_pages=settings.upload_max_pages
        )
    except UploadRejectedError as exc:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
            if exc.code in ("UNSUPPORTED_TYPE", "LEGACY_OFFICE_FILE")
            else status.HTTP_422_UNPROCESSABLE_CONTENT,
            {"code": exc.code, "message": exc.message},
        ) from None
    if info.kind != "pdf":
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            {"code": "NOT_PDF", "message": "Course material must be a PDF."},
        )
    existing = await fetch_one(
        ctx.conn,
        "select d.id, s.id as source_id from app.source_documents d "
        "left join app.material_sources s on s.source_document_id = d.id "
        "where d.offering_id = %s and d.sha256 = %s",
        (offering_id, info.sha256),
    )
    if existing is not None and existing["source_id"] is not None:
        raise conflict("This PDF is already in the course material.", "DUPLICATE_MATERIAL")
    filename = clean_filename(
        filename_from_content_disposition(content_disposition), "material.pdf"
    )
    doc_id = existing["id"] if existing else uuid.uuid4()
    if existing is None:
        path = f"{offering_id}/{uuid.uuid4().hex}.pdf"
        await ctx.conn.execute(
            "insert into app.source_documents (id, offering_id, storage_path, sha256, mime, "
            "size_bytes, page_count, uploaded_by, original_filename) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                doc_id,
                offering_id,
                path,
                info.sha256,
                info.mime,
                info.size_bytes,
                info.page_count,
                ctx.user.id,
                filename,
            ),
        )
        try:
            await storage_of(request).upload(
                settings.storage_bucket_course_files, path, data, info.mime
            )
        except StorageError:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "File storage is unavailable"
            ) from None
    source = await fetch_one(
        ctx.conn,
        "insert into app.material_sources (offering_id, source_document_id, title, created_by) "
        "values (%s, %s, %s, %s) returning id",
        (offering_id, doc_id, filename[:300], ctx.user.id),
    )
    assert source is not None  # noqa: S101 - insert ... returning
    job = await fetch_one(
        ctx.conn,
        "select execution_id, job_id from app.enqueue_job("
        "'viit:material_ingest', %s, %s, %s, %s, %s, %s)",
        (
            offering_id,
            Jsonb({"material_source_id": str(source["id"])}),
            f"material_ingest:{source['id']}",
            f"material_ingest:{source['id']}",
            settings.job_queue,
            doc_id,
        ),
    )
    assert job is not None  # noqa: S101
    await audit(
        ctx,
        "material.upload",
        entity_type="source_document",
        entity_id=doc_id,
        department_id=o["department_id"],
        details={"size_bytes": info.size_bytes, "pages": info.page_count},
    )
    return {"job_id": job["execution_id"], "material_source_id": source["id"]}


class GenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    syllabus_version_id: UUID
    unit_id: UUID | None = None
    topic: str = Field(min_length=3, max_length=300)


@router.post("/offerings/{offering_id}/materials/generate", status_code=status.HTTP_202_ACCEPTED)
async def generate_material(
    offering_id: UUID, body: GenerateIn, request: Request, ctx: Ctx
) -> dict[str, Any]:
    o = await _offering(ctx, offering_id)
    authorize(ctx.user, Action.CREATE, _content(o))
    sv = await fetch_one(
        ctx.conn,
        "select status::text as status from app.syllabus_versions "
        "where id = %s and offering_id = %s",
        (body.syllabus_version_id, offering_id),
    )
    if sv is None:
        raise not_found("Syllabus not found")
    if sv["status"] != "locked":
        raise conflict("Lock the syllabus first.", "SYLLABUS_NOT_LOCKED")
    if body.unit_id is not None:
        unit = await fetch_one(
            ctx.conn,
            "select id from app.units where id = %s and syllabus_version_id = %s",
            (body.unit_id, body.syllabus_version_id),
        )
        if unit is None:
            raise not_found("Unit not found")
    ready = await fetch_one(
        ctx.conn,
        "select count(*)::int as n from app.material_sources "
        "where offering_id = %s and status = 'ready'",
        (offering_id,),
    )
    if not ready or ready["n"] == 0:
        raise conflict("Upload a course PDF first (and wait for it to be read).", "NO_MATERIAL")
    job = await _enqueue(
        ctx,
        request,
        task="viit:material_generate",
        offering_id=offering_id,
        args={
            "offering_id": str(offering_id),
            "syllabus_version_id": str(body.syllabus_version_id),
            "unit_id": str(body.unit_id) if body.unit_id else "",
            "topic": body.topic.strip(),
        },
        lock=f"material:{offering_id}",
        key=f"material:{offering_id}:{uuid.uuid4()}",
    )
    await audit(
        ctx,
        "material.generate",
        entity_type="offering",
        entity_id=offering_id,
        department_id=o["department_id"],
        details={"unit_id": str(body.unit_id) if body.unit_id else None},
    )
    return {"job_id": job["execution_id"]}


@router.get("/lecture-materials/{material_id}", response_model=MaterialOut)
async def get_material(material_id: UUID, ctx: Ctx) -> MaterialOut:
    m = await _material(ctx, material_id)
    authorize(ctx.user, Action.READ, _content(m, m["status_text"]))
    return _out(ctx, m)


class MaterialEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: LectureMaterialV1


@router.put("/lecture-materials/{material_id}", response_model=MaterialOut)
async def edit_material(material_id: UUID, body: MaterialEdit, ctx: Ctx) -> MaterialOut:
    m = await _material(ctx, material_id)
    authorize(ctx.user, Action.UPDATE, _content(m, m["status_text"]))
    if m["status_text"] not in ("draft", "changes_requested"):
        raise conflict("This version is locked.", "LOCKED")
    report = _check(body.content, m)
    await ctx.conn.execute(
        "update app.lecture_materials set content = %s, validation_report = %s where id = %s",
        (
            Jsonb(body.content.model_dump(mode="json")),
            Jsonb(report.model_dump(mode="json")),
            material_id,
        ),
    )
    await audit(
        ctx,
        "lecture_material.edit",
        entity_type="lecture_material",
        entity_id=material_id,
        department_id=m["department_id"],
        details={"passed": report.passed, "errors": len(report.errors)},
    )
    return _out(ctx, await _material(ctx, material_id))


async def _transition(
    ctx: Ctx, request: Request, material_id: UUID, action: Action, to: str, comment: str | None
) -> MaterialOut:
    m = await _material(ctx, material_id)
    authorize(ctx.user, action, _content(m, m["status_text"]))
    if action == Action.SUBMIT:
        if m["status_text"] not in ("draft", "changes_requested"):
            raise conflict("Only a draft can be submitted.", "NOT_SUBMITTABLE")
        report = _check(LectureMaterialV1.model_validate(m["content"]), m)
        await ctx.conn.execute(
            "update app.lecture_materials set validation_report = %s where id = %s",
            (Jsonb(report.model_dump(mode="json")), material_id),
        )
        if not report.passed:
            raise unprocessable("Fix the errors before submitting.", "VALIDATION_FAILED")
    elif action == Action.RELEASE:
        if m["status_text"] != "approved":
            raise conflict("Only approved material can be released.", "NOT_APPROVED")
    elif m["status_text"] != "submitted":
        raise conflict("Only submitted material can be reviewed.", "NOT_SUBMITTED")
    await use_job_queue(ctx, request)
    await ctx.conn.execute(
        "insert into app.approvals (offering_id, entity_type, entity_id, entity_version, "
        "from_state, to_state, actor_id, comment) "
        "values (%s, 'lecture_material', %s, %s, %s, %s, %s, %s)",
        (m["offering_id"], material_id, m["version"], m["status_text"], to, ctx.user.id, comment),
    )
    await audit(
        ctx,
        f"lecture_material.{action.value}",
        entity_type="lecture_material",
        entity_id=material_id,
        department_id=m["department_id"],
        details={"from": m["status_text"], "to": to, "has_comment": bool(comment)},
    )
    return _out(ctx, await _material(ctx, material_id))


@router.post("/lecture-materials/{material_id}/submit", response_model=MaterialOut)
async def submit(
    material_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> MaterialOut:
    c = (body or ReviewIn()).comment
    return await _transition(ctx, request, material_id, Action.SUBMIT, "submitted", c)


@router.post("/lecture-materials/{material_id}/approve", response_model=MaterialOut)
async def approve(
    material_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> MaterialOut:
    c = (body or ReviewIn()).comment
    return await _transition(ctx, request, material_id, Action.APPROVE, "approved", c)


@router.post("/lecture-materials/{material_id}/request-changes", response_model=MaterialOut)
async def request_changes(
    material_id: UUID, body: ReviewIn, request: Request, ctx: Ctx
) -> MaterialOut:
    if not (body.comment or "").strip():
        raise unprocessable("Say what should change.", "COMMENT_REQUIRED")
    return await _transition(
        ctx, request, material_id, Action.REQUEST_CHANGES, "changes_requested", body.comment
    )


@router.post("/lecture-materials/{material_id}/release", response_model=MaterialOut)
async def release(
    material_id: UUID, request: Request, ctx: Ctx, body: ReviewIn | None = None
) -> MaterialOut:
    c = (body or ReviewIn()).comment
    return await _transition(ctx, request, material_id, Action.RELEASE, "released", c)
