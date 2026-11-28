"""Syllabus extraction: source document -> Gemini -> rules -> draft syllabus version.

Steps (each a small function, logged with ids and counts only):
  1. load + authorize   re-check that the requester may still write this offering's content
  2. to_pdf             DOCX -> PDF via Gotenberg (original kept), so there is one extraction path
  3. inspect_pdf        page count + pdfplumber text layer (empty -> scanned; Gemini reads scans)
  4. extract            llm.generate(syllabus_extraction/v1, SyllabusExtractionV1)
  5. check              viit_rules.syllabus (exact reasons, paths for inline display)
  6. save               draft syllabus version + units/topics/COs + report + llm_call id

Plain async steps rather than a LangGraph graph: this flow is linear and has no human
pause inside it. LangGraph (and its checkpointer migration) arrives with the first
branching workflow. Crash safety comes from the LLM reuse cache and from saving one
version per execution (workflow_execution_id is unique).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from viit_core.access import Action, Kind, Principal, Resource, Role, RoleGrant, is_allowed
from viit_core.db import Conn
from viit_core.logging import get_logger
from viit_core.storage import StorageError
from viit_documents.gotenberg import ConversionError
from viit_documents.pdf import read_text_layer
from viit_documents.uploads import UploadRejectedError, pdf_page_count
from viit_llm.errors import LlmError
from viit_llm.prompts import SYLLABUS_EXTRACTION_V1
from viit_llm.transport import FilePart
from viit_rules.syllabus import validate_syllabus
from viit_schemas.llm.syllabus_extraction import SyllabusExtractionV1
from viit_schemas.syllabus import SyllabusContent, ValidationReport

from viit_worker.deps import WorkerDeps

log = get_logger("viit_worker.syllabus")

NODE = "syllabus_extract"


class JobFailedError(RuntimeError):
    """A failure with a stable error code. `transient` failures may be retried."""

    def __init__(self, code: str, *, transient: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.transient = transient


@dataclass(frozen=True)
class Outcome:
    status: str  # "done" | "needs_attention"
    syllabus_version_id: UUID
    errors: int
    warnings: int
    llm_call_id: int | None


async def _fetch_one(conn: Conn, query: Any, params: Any) -> dict[str, Any] | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)
        return await cur.fetchone()


async def _fetch_all(conn: Conn, query: Any, params: Any) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)
        return await cur.fetchall()


# ---------------------------------------------------------------- 1. load + authorize
async def load_context(conn: Conn, source_document_id: UUID, execution_id: UUID) -> dict[str, Any]:
    doc = await _fetch_one(
        conn,
        "select d.id, d.offering_id, d.storage_path, d.mime, d.pdf_storage_path, "
        "o.faculty_id, c.code as course_code, c.department_id "
        "from app.source_documents d "
        "join app.course_offerings o on o.id = d.offering_id "
        "join app.courses c on c.id = o.course_id where d.id = %s",
        (source_document_id,),
    )
    if doc is None:
        raise JobFailedError("SOURCE_DOCUMENT_NOT_FOUND")
    execution = await _fetch_one(
        conn,
        "select requested_by, source_document_id from ops.workflow_executions where id = %s",
        (execution_id,),
    )
    if execution is None or execution["source_document_id"] != source_document_id:
        raise JobFailedError("EXECUTION_NOT_FOUND")
    return {**doc, "requested_by": execution["requested_by"]}


async def load_principal(conn: Conn, user_id: UUID | None) -> Principal | None:
    if user_id is None:
        return None
    profile = await _fetch_one(
        conn, "select id, email, full_name, active from app.profiles where id = %s", (user_id,)
    )
    if profile is None or not profile["active"]:
        return None
    rows = await _fetch_all(
        conn,
        "select role::text as role, department_id from app.user_roles where user_id = %s",
        (user_id,),
    )
    return Principal(
        id=profile["id"],
        email=profile["email"],
        full_name=profile["full_name"],
        grants=frozenset(RoleGrant(Role(r["role"]), r["department_id"]) for r in rows),
    )


def authorize_requester(principal: Principal | None, doc: dict[str, Any]) -> Principal:
    resource = Resource(
        Kind.COURSE_CONTENT,
        id=doc["offering_id"],
        department_id=doc["department_id"],
        owner_id=doc["faculty_id"],
    )
    if principal is None or not is_allowed(principal, Action.CREATE, resource):
        raise JobFailedError("NOT_AUTHORIZED")
    return principal


# ---------------------------------------------------------------- 2-3. to_pdf + inspect
async def to_pdf(deps: WorkerDeps, conn: Conn, doc: dict[str, Any]) -> bytes:
    bucket = deps.settings.storage_bucket_course_files
    try:
        if doc["pdf_storage_path"]:
            return await deps.storage.download(bucket, doc["pdf_storage_path"])
        original = await deps.storage.download(bucket, doc["storage_path"])
        if doc["mime"] == "application/pdf":
            pdf, pdf_path = original, doc["storage_path"]
        else:
            pdf = await deps.converter.docx_to_pdf(original)
            pdf_path = f"{doc['offering_id']}/{doc['id']}.converted.pdf"
            try:
                await deps.storage.upload(bucket, pdf_path, pdf, "application/pdf")
            except StorageError as exc:
                if exc.status not in (400, 409):  # 409/400: already uploaded by an earlier try
                    raise
    except StorageError as exc:
        raise JobFailedError("STORAGE_UNAVAILABLE", transient=exc.status >= 500) from None
    except ConversionError:
        raise JobFailedError("DOCX_CONVERSION_FAILED", transient=True) from None
    await conn.execute(
        "update app.source_documents set pdf_storage_path = %s, parse_status = 'parsing' "
        "where id = %s",
        (pdf_path, doc["id"]),
    )
    return pdf


async def inspect_pdf(
    conn: Conn, doc_id: UUID, pdf: bytes, max_pages: int
) -> tuple[str | None, int]:
    try:
        pages = pdf_page_count(pdf)
    except UploadRejectedError:
        raise JobFailedError("INVALID_PDF") from None
    if pages > max_pages:
        raise JobFailedError("TOO_MANY_PAGES")
    layer = read_text_layer(pdf, max_pages=max_pages)
    await conn.execute(
        "update app.source_documents set page_count = %s, text_chars = %s, is_scanned = %s "
        "where id = %s",
        (pages, layer.chars, layer.is_scanned, doc_id),
    )
    log.info(
        "syllabus.pdf_inspected",
        source_document_id=str(doc_id),
        pages=pages,
        text_chars=layer.chars,
        scanned=layer.is_scanned,
    )
    return (None if layer.is_scanned else layer.text), pages


# ---------------------------------------------------------------- 6. save
async def save_draft(
    conn: Conn,
    *,
    doc: dict[str, Any],
    execution_id: UUID,
    created_by: UUID,
    content: SyllabusContent,
    report: ValidationReport,
    llm_call_id: int | None,
) -> UUID:
    existing = await _fetch_one(
        conn,
        "select id from app.syllabus_versions where workflow_execution_id = %s",
        (execution_id,),
    )
    if existing is not None:
        return UUID(str(existing["id"]))
    row = await _fetch_one(
        conn,
        "insert into app.syllabus_versions (offering_id, version, status, source_document_id, "
        "created_by, validation_report, llm_call_id, extracted_course_code, "
        "extracted_course_title, "
        "printed_total_hours, textbooks, reference_books, workflow_execution_id) "
        "select %s, coalesce(max(version), 0) + 1, 'draft', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s "
        "from app.syllabus_versions where offering_id = %s returning id",
        (
            doc["offering_id"],
            doc["id"],
            created_by,
            Jsonb(report.model_dump(mode="json")),
            llm_call_id,
            content.course_code,
            content.course_title,
            content.printed_total_hours,
            content.textbooks,
            content.reference_books,
            execution_id,
            doc["offering_id"],
        ),
    )
    if row is None:  # pragma: no cover
        raise RuntimeError("insert returned no row")
    version_id = UUID(str(row["id"]))
    await insert_children(conn, version_id, content)
    return version_id


async def insert_children(conn: Conn, version_id: UUID, content: SyllabusContent) -> None:
    for i, unit in enumerate(content.units):
        u = await _fetch_one(
            conn,
            "insert into app.units (syllabus_version_id, number, title, planned_hours, position) "
            "values (%s, %s, %s, %s, %s) returning id",
            (version_id, unit.number, unit.title, unit.hours, i + 1),
        )
        if u is None:  # pragma: no cover
            raise RuntimeError("insert into app.units returned no row")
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


def busy_hook(deps: WorkerDeps, execution_id: UUID) -> Callable[[str], Awaitable[None]]:
    """Show "AI service busy, retrying" on the job while the LLM wrapper retries."""

    async def hook(event: str) -> None:
        detail = "llm_busy" if event == "llm_busy" else None
        async with deps.pool.connection() as conn:
            await conn.execute(
                "update ops.workflow_executions set status_detail = %s where id = %s",
                (detail, execution_id),
            )

    return hook


# ---------------------------------------------------------------- the whole run
async def run_syllabus_extraction(
    deps: WorkerDeps, source_document_id: UUID, execution_id: UUID
) -> Outcome:
    settings = deps.settings
    async with deps.pool.connection() as conn:
        doc = await load_context(conn, source_document_id, execution_id)
        principal = authorize_requester(await load_principal(conn, doc["requested_by"]), doc)
        pdf = await to_pdf(deps, conn, doc)
        text_layer, _pages = await inspect_pdf(conn, doc["id"], pdf, settings.upload_max_pages)
        await conn.commit()

    task = settings.llm_task("extraction")
    try:
        result = await deps.llm.generate(
            SYLLABUS_EXTRACTION_V1,
            {},
            SyllabusExtractionV1,
            model=task.model,
            fallback_model=task.fallback,
            thinking_level=task.thinking_level,
            on_event=busy_hook(deps, execution_id),
            workflow_id=execution_id,
            node=NODE,
            item_key=str(source_document_id),
            files=[FilePart(pdf, "application/pdf")],
        )
    except LlmError as exc:
        raise JobFailedError(exc.code, transient=exc.transient) from None

    content = SyllabusContent.from_extraction(result.value)
    report = validate_syllabus(
        content, expected_course_code=doc["course_code"], text_layer=text_layer
    )
    async with deps.pool.connection() as conn, conn.transaction():
        version_id = await save_draft(
            conn,
            doc=doc,
            execution_id=execution_id,
            created_by=principal.id,
            content=content,
            report=report,
            llm_call_id=result.call_id,
        )
        await conn.execute(
            "update app.source_documents set parse_status = 'parsed' where id = %s", (doc["id"],)
        )
    log.info(
        "syllabus.extracted",
        source_document_id=str(source_document_id),
        syllabus_version_id=str(version_id),
        units=len(content.units),
        topics=sum(len(u.topics) for u in content.units),
        course_outcomes=len(content.course_outcomes),
        errors=len(report.errors),
        warnings=len(report.warnings),
        reused_llm_call=result.reused,
    )
    return Outcome(
        status="done" if report.passed else "needs_attention",
        syllabus_version_id=version_id,
        errors=len(report.errors),
        warnings=len(report.warnings),
        llm_call_id=result.call_id,
    )
