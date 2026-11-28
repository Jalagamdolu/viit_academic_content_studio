"""Syllabus upload, review, edit, confirm (Module 1, Phase 3).

Flow: POST upload (faculty owner) -> worker extracts a draft -> GET version -> PUT content
(still draft, rules re-run server-side) -> POST confirm (rules must pass; version locks)
-> later changes: POST new-version (a new draft copied from the locked one).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, Response, status
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict
from viit_core.db import Conn, fetch_all, fetch_one
from viit_core.logging import get_logger
from viit_core.storage import Storage, StorageError
from viit_documents.uploads import UploadRejectedError, validate_upload
from viit_rules.syllabus import validate_syllabus
from viit_schemas.syllabus import (
    CourseOutcomeIn,
    SyllabusContent,
    TopicIn,
    UnitIn,
    UploadAccepted,
    ValidationReport,
)

from viit_api.audit import audit
from viit_api.auth import forbidden
from viit_api.authz import Action, Kind, Resource, authorize, is_allowed
from viit_api.crud import not_found
from viit_api.deps import Ctx
from viit_api.filenames import clean_filename, filename_from_content_disposition

log = get_logger("viit_api.syllabus")
MISMATCH_CODE = "COURSE_CODE_MISMATCH"
router = APIRouter(tags=["syllabus"])


# ---------------------------------------------------------------- models
class SourceDocumentOut(BaseModel):
    id: UUID
    original_filename: str | None
    mime: str
    page_count: int | None
    is_scanned: bool | None
    parse_status: str


class SyllabusVersionSummary(BaseModel):
    id: UUID
    version: int
    status: str
    errors: int
    warnings: int
    source_document_id: UUID | None
    created_at: str
    confirmed_at: str | None


class SyllabusVersionOut(BaseModel):
    id: UUID
    offering_id: UUID
    offering_course_code: str
    version: int
    status: str
    content: SyllabusContent
    validation_report: ValidationReport | None
    source_document: SourceDocumentOut | None
    llm_call_id: int | None
    last_edited_by: UUID | None
    confirmed_at: str | None
    can_edit: bool
    can_confirm: bool
    needs_course_code_ack: bool = False


# ---------------------------------------------------------------- helpers
def storage_of(request: Request) -> Storage:
    storage: Storage | None = request.app.state.storage
    if storage is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "File storage is not configured")
    return storage


async def _offering(ctx: Ctx, offering_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select o.id, o.faculty_id, c.department_id, c.code as course_code "
        "from app.course_offerings o join app.courses c on c.id = o.course_id where o.id = %s",
        (offering_id,),
    )
    if row is None:
        raise not_found()
    return row


def _content_resource(offering: dict[str, Any], **kw: Any) -> Resource:
    return Resource(
        Kind.COURSE_CONTENT,
        department_id=offering["department_id"],
        owner_id=offering["faculty_id"],
        **kw,
    )


async def _version_row(ctx: Ctx, version_id: UUID) -> dict[str, Any]:
    row = await fetch_one(
        ctx.conn,
        "select v.*, o.faculty_id, c.department_id, c.code as offering_course_code "
        "from app.syllabus_versions v join app.course_offerings o on o.id = v.offering_id "
        "join app.courses c on c.id = o.course_id where v.id = %s",
        (version_id,),
    )
    if row is None:
        raise not_found()
    return row


def _version_resource(row: dict[str, Any]) -> Resource:
    return Resource(
        Kind.COURSE_CONTENT,
        id=row["id"],
        department_id=row["department_id"],
        owner_id=row["faculty_id"],
        created_by=row["created_by"],
        edited_by=frozenset(row["edited_by"] or []),
        state=row["status"],
    )


async def load_content(conn: Conn, row: dict[str, Any]) -> SyllabusContent:
    units = await fetch_all(
        conn,
        "select id, number, title, planned_hours::float as hours from app.units "
        "where syllabus_version_id = %s order by position, number",
        (row["id"],),
    )
    topics = await fetch_all(
        conn,
        "select t.unit_id, t.title, t.planned_hours::float as hours from app.topics t "
        "join app.units u on u.id = t.unit_id where u.syllabus_version_id = %s "
        "order by t.position",
        (row["id"],),
    )
    cos = await fetch_all(
        conn,
        "select code, statement from app.course_outcomes where syllabus_version_id = %s "
        "order by position",
        (row["id"],),
    )
    by_unit: dict[Any, list[TopicIn]] = {}
    for t in topics:
        by_unit.setdefault(t["unit_id"], []).append(TopicIn(title=t["title"], hours=t["hours"]))
    return SyllabusContent(
        course_code=row["extracted_course_code"],
        course_title=row["extracted_course_title"],
        printed_total_hours=(
            float(row["printed_total_hours"]) if row["printed_total_hours"] is not None else None
        ),
        units=[
            UnitIn(
                number=u["number"],
                title=u["title"],
                hours=u["hours"],
                topics=by_unit.get(u["id"], []),
            )
            for u in units
        ],
        course_outcomes=[CourseOutcomeIn(code=c["code"], statement=c["statement"]) for c in cos],
        textbooks=list(row["textbooks"] or []),
        reference_books=list(row["reference_books"] or []),
    )


async def write_children(conn: Conn, version_id: UUID, content: SyllabusContent) -> None:
    for i, unit in enumerate(content.units):
        u = await fetch_one(
            conn,
            "insert into app.units (syllabus_version_id, number, title, planned_hours, position) "
            "values (%s, %s, %s, %s, %s) returning id",
            (version_id, unit.number, unit.title, unit.hours, i + 1),
        )
        if u is None:  # pragma: no cover
            raise forbidden()
        for j, topic in enumerate(unit.topics):
            await conn.execute(
                "insert into app.topics (unit_id, title, planned_hours, position) "
                "values (%s, %s, %s, %s)",
                (u["id"], topic.title, topic.hours, j + 1),
            )
    for k, co in enumerate(content.course_outcomes):
        await conn.execute(
            "insert into app.course_outcomes (syllabus_version_id, code, statement, position) "
            "values (%s, %s, %s, %s)",
            (version_id, co.code, co.statement, k + 1),
        )


def _check(content: SyllabusContent, course_code: str) -> ValidationReport:
    # The PDF text layer is not re-read on edits; the course-code cross-check against the
    # document's text runs at extraction time only.
    return validate_syllabus(content, expected_course_code=course_code)


async def _source_document(ctx: Ctx, doc_id: UUID | None) -> SourceDocumentOut | None:
    if doc_id is None:
        return None
    row = await fetch_one(
        ctx.conn,
        "select id, original_filename, mime, page_count, is_scanned, parse_status::text "
        "from app.source_documents where id = %s",
        (doc_id,),
    )
    return SourceDocumentOut.model_validate(row) if row else None


async def _version_out(ctx: Ctx, row: dict[str, Any]) -> SyllabusVersionOut:
    resource = _version_resource(row)
    report = row["validation_report"]
    return SyllabusVersionOut(
        id=row["id"],
        offering_id=row["offering_id"],
        offering_course_code=row["offering_course_code"],
        version=row["version"],
        status=row["status"],
        content=await load_content(ctx.conn, row),
        validation_report=ValidationReport.model_validate(report) if report else None,
        source_document=await _source_document(ctx, row["source_document_id"]),
        llm_call_id=row["llm_call_id"],
        last_edited_by=row["last_edited_by"],
        confirmed_at=row["confirmed_at"].isoformat() if row["confirmed_at"] else None,
        can_edit=row["status"] == "draft" and _allowed(ctx, Action.UPDATE, resource),
        needs_course_code_ack=bool(
            report and any(i.get("code") == MISMATCH_CODE for i in report.get("issues", []))
        ),
        can_confirm=(
            row["status"] == "draft"
            and bool(report and report.get("passed"))
            and _allowed(ctx, Action.CONFIRM, resource)
        ),
    )


def _allowed(ctx: Ctx, action: Action, resource: Resource) -> bool:
    return is_allowed(ctx.user, action, resource)


# ---------------------------------------------------------------- upload
@router.post(
    "/offerings/{offering_id}/syllabus/uploads",
    response_model=UploadAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses={200: {"model": UploadAccepted, "description": "Same file already uploaded"}},
)
async def upload_syllabus(
    offering_id: UUID,
    request: Request,
    response: Response,
    ctx: Ctx,
    content_disposition: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header()] = None,
) -> UploadAccepted:
    offering = await _offering(ctx, offering_id)
    authorize(ctx.user, Action.CREATE, _content_resource(offering))
    settings = request.app.state.settings
    storage = storage_of(request)

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > settings.upload_max_bytes:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            {"code": "FILE_TOO_LARGE", "message": "The file is larger than 20 MB."},
        )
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
        code = (
            status.HTTP_413_CONTENT_TOO_LARGE
            if exc.code == "FILE_TOO_LARGE"
            else (
                status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
                if exc.code in ("UNSUPPORTED_TYPE", "LEGACY_OFFICE_FILE")
                else status.HTTP_422_UNPROCESSABLE_CONTENT
            )
        )
        log.info("upload.rejected", offering_id=str(offering_id), code=exc.code, size=len(data))
        raise HTTPException(code, {"code": exc.code, "message": exc.message}) from None

    existing = await fetch_one(
        ctx.conn,
        "select d.id, (select w.id from ops.workflow_executions w "
        "where w.source_document_id = d.id "
        "order by w.created_at desc limit 1) as job_id "
        "from app.source_documents d where d.offering_id = %s and d.sha256 = %s",
        (offering_id, info.sha256),
    )
    if existing is not None and existing["job_id"] is not None:
        response.status_code = status.HTTP_200_OK
        return UploadAccepted(
            job_id=existing["job_id"], source_document_id=existing["id"], duplicate=True
        )

    filename = clean_filename(
        filename_from_content_disposition(content_disposition), f"syllabus.{info.extension}"
    )
    doc_id = existing["id"] if existing else uuid.uuid4()
    path = f"{offering_id}/{uuid.uuid4().hex}.{info.extension}"
    if existing is None:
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
            await storage.upload(settings.storage_bucket_course_files, path, data, info.mime)
        except StorageError as exc:
            log.warning("upload.storage_failed", status=exc.status)
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "File storage is unavailable"
            ) from None
        await audit(
            ctx,
            "source_document.upload",
            entity_type="source_document",
            entity_id=doc_id,
            department_id=offering["department_id"],
            details={"kind": info.kind, "size_bytes": info.size_bytes, "pages": info.page_count},
        )

    key = (idempotency_key or f"syllabus_extract:{doc_id}")[:200]
    job = await fetch_one(
        ctx.conn,
        "select execution_id, job_id, created from app.enqueue_job("
        "'viit:syllabus_extract', %s, %s, %s, %s, %s, %s)",
        (
            offering_id,
            Jsonb({"source_document_id": str(doc_id)}),
            f"syllabus_extract:{doc_id}",
            key,
            settings.job_queue,
            doc_id,
        ),
    )
    if job is None:  # pragma: no cover
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "could not queue the job")
    await audit(
        ctx,
        "syllabus.extract_requested",
        entity_type="workflow_execution",
        entity_id=job["execution_id"],
        department_id=offering["department_id"],
        details={"source_document_id": str(doc_id), "queue_job_id": job["job_id"]},
    )
    log.info(
        "upload.accepted",
        offering_id=str(offering_id),
        source_document_id=str(doc_id),
        job_id=str(job["execution_id"]),
        kind=info.kind,
        size=info.size_bytes,
    )
    return UploadAccepted(job_id=job["execution_id"], source_document_id=doc_id)


# ---------------------------------------------------------------- versions
@router.get(
    "/offerings/{offering_id}/syllabus/versions", response_model=list[SyllabusVersionSummary]
)
async def list_versions(offering_id: UUID, ctx: Ctx) -> list[SyllabusVersionSummary]:
    offering = await _offering(ctx, offering_id)
    rows = await fetch_all(
        ctx.conn,
        "select id, version, status::text as status, source_document_id, created_by, edited_by, "
        "created_at, confirmed_at, validation_report from app.syllabus_versions "
        "where offering_id = %s order by version desc",
        (offering_id,),
    )
    out = []
    for r in rows:
        resource = _content_resource(offering, id=r["id"], state=r["status"])
        if not _allowed(ctx, Action.READ, resource):
            continue
        issues = (r["validation_report"] or {}).get("issues", [])
        out.append(
            SyllabusVersionSummary(
                id=r["id"],
                version=r["version"],
                status=r["status"],
                errors=sum(1 for i in issues if i.get("severity") == "error"),
                warnings=sum(1 for i in issues if i.get("severity") == "warning"),
                source_document_id=r["source_document_id"],
                created_at=r["created_at"].isoformat(),
                confirmed_at=r["confirmed_at"].isoformat() if r["confirmed_at"] else None,
            )
        )
    if not out and rows:
        raise forbidden()
    if not rows:
        authorize(ctx.user, Action.READ, _content_resource(offering, state="draft"))
    return out


@router.get("/syllabus-versions/{version_id}", response_model=SyllabusVersionOut)
async def get_version(version_id: UUID, ctx: Ctx) -> SyllabusVersionOut:
    row = await _version_row(ctx, version_id)
    authorize(ctx.user, Action.READ, _version_resource(row))
    return await _version_out(ctx, row)


@router.put("/syllabus-versions/{version_id}/content", response_model=SyllabusVersionOut)
async def save_content(version_id: UUID, body: SyllabusContent, ctx: Ctx) -> SyllabusVersionOut:
    row = await _version_row(ctx, version_id)
    authorize(ctx.user, Action.UPDATE, _version_resource(row))
    if row["status"] != "draft":
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This version is locked. Create a new version to change it."
        )
    report = _check(body, row["offering_course_code"])
    await ctx.conn.execute("delete from app.units where syllabus_version_id = %s", (version_id,))
    await ctx.conn.execute(
        "delete from app.course_outcomes where syllabus_version_id = %s", (version_id,)
    )
    await write_children(ctx.conn, version_id, body)
    updated = await fetch_one(
        ctx.conn,
        "update app.syllabus_versions set extracted_course_code = %s, extracted_course_title = %s, "
        "printed_total_hours = %s, textbooks = %s, reference_books = %s, validation_report = %s "
        "where id = %s and status = 'draft' returning id",
        (
            body.course_code,
            body.course_title,
            body.printed_total_hours,
            body.textbooks,
            body.reference_books,
            Jsonb(report.model_dump(mode="json")),
            version_id,
        ),
    )
    if updated is None:
        raise forbidden()
    await audit(
        ctx,
        "syllabus.edit",
        entity_type="syllabus_version",
        entity_id=version_id,
        department_id=row["department_id"],
        details={
            "units": len(body.units),
            "course_outcomes": len(body.course_outcomes),
            "errors": len(report.errors),
        },
    )
    return await _version_out(ctx, await _version_row(ctx, version_id))


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Required (true) when the document's course code differs from the offering's course.
    acknowledge_course_code_mismatch: bool = False


@router.post("/syllabus-versions/{version_id}/confirm", response_model=SyllabusVersionOut)
async def confirm_version(
    version_id: UUID, ctx: Ctx, body: ConfirmIn | None = None
) -> SyllabusVersionOut:
    body = body or ConfirmIn()
    row = await _version_row(ctx, version_id)
    authorize(ctx.user, Action.CONFIRM, _version_resource(row))
    if row["status"] != "draft":
        raise HTTPException(status.HTTP_409_CONFLICT, "This version is already locked.")
    report = _check(await load_content(ctx.conn, row), row["offering_course_code"])
    if not report.passed:
        await ctx.conn.execute(
            "update app.syllabus_versions set validation_report = %s where id = %s",
            (Jsonb(report.model_dump(mode="json")), version_id),
        )
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {
                "code": "VALIDATION_FAILED",
                "message": "Fix the errors before confirming.",
                "report": report.model_dump(mode="json"),
            },
        )
    mismatch = next((i for i in report.issues if i.code == MISMATCH_CODE), None)
    if mismatch is not None and not body.acknowledge_course_code_mismatch:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            {
                "code": "COURSE_CODE_ACK_REQUIRED",
                "message": "The course code in the document differs from this offering. "
                "Tick the acknowledgement to confirm anyway.",
            },
        )
    await ctx.conn.execute(
        "update app.syllabus_versions set status = 'locked', validation_report = %s, "
        "confirmed_at = now(), confirmed_by = %s where id = %s",
        (Jsonb(report.model_dump(mode="json")), ctx.user.id, version_id),
    )
    await audit(
        ctx,
        "syllabus.confirm",
        entity_type="syllabus_version",
        entity_id=version_id,
        department_id=row["department_id"],
        details={
            "version": row["version"],
            "warnings": len(report.warnings),
            "course_code_mismatch_acknowledged": mismatch is not None,
            **(
                {
                    "document_course_code": row["extracted_course_code"],
                    "offering_course_code": row["offering_course_code"],
                }
                if mismatch is not None
                else {}
            ),
        },
    )
    return await _version_out(ctx, await _version_row(ctx, version_id))


@router.post(
    "/syllabus-versions/{version_id}/new-version",
    response_model=SyllabusVersionOut,
    status_code=status.HTTP_201_CREATED,
)
async def new_version(version_id: UUID, ctx: Ctx) -> SyllabusVersionOut:
    row = await _version_row(ctx, version_id)
    authorize(ctx.user, Action.CREATE, _version_resource(row))
    content = await load_content(ctx.conn, row)
    report = _check(content, row["offering_course_code"])
    new = await fetch_one(
        ctx.conn,
        "insert into app.syllabus_versions (offering_id, version, status, source_document_id, "
        "created_by, validation_report, extracted_course_code, extracted_course_title, "
        "printed_total_hours, textbooks, reference_books) "
        "select %s, max(version) + 1, 'draft', %s, %s, %s, %s, %s, %s, %s, %s "
        "from app.syllabus_versions where offering_id = %s returning id",
        (
            row["offering_id"],
            row["source_document_id"],
            ctx.user.id,
            Jsonb(report.model_dump(mode="json")),
            content.course_code,
            content.course_title,
            content.printed_total_hours,
            content.textbooks,
            content.reference_books,
            row["offering_id"],
        ),
    )
    if new is None:  # pragma: no cover
        raise forbidden()
    await write_children(ctx.conn, new["id"], content)
    await audit(
        ctx,
        "syllabus.new_version",
        entity_type="syllabus_version",
        entity_id=new["id"],
        department_id=row["department_id"],
        details={"from_version_id": str(version_id)},
    )
    return await _version_out(ctx, await _version_row(ctx, new["id"]))


# ---------------------------------------------------------------- source file (owner only)
class ViewUrl(BaseModel):
    url: str
    expires_in: int


@router.get("/source-documents/{document_id}/view-url", response_model=ViewUrl)
async def view_url(document_id: UUID, request: Request, ctx: Ctx) -> ViewUrl:
    doc = await fetch_one(
        ctx.conn,
        "select d.id, d.storage_path, d.pdf_storage_path, d.mime, o.faculty_id, c.department_id "
        "from app.source_documents d join app.course_offerings o on o.id = d.offering_id "
        "join app.courses c on c.id = o.course_id where d.id = %s",
        (document_id,),
    )
    if doc is None:
        raise not_found()
    authorize(
        ctx.user,
        Action.READ,
        Resource(
            Kind.SOURCE_FILE,
            id=doc["id"],
            department_id=doc["department_id"],
            owner_id=doc["faculty_id"],
        ),
    )
    path = doc["pdf_storage_path"] or (
        doc["storage_path"] if doc["mime"] == "application/pdf" else None
    )
    if path is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "The PDF is not ready yet.")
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
        "source_document.view",
        entity_type="source_document",
        entity_id=document_id,
        department_id=doc["department_id"],
    )
    return ViewUrl(url=url, expires_in=settings.signed_url_ttl_s)
