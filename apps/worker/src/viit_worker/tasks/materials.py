"""Module 3 jobs: material_ingest (PDF -> chunks + embeddings) and material_generate
(retrieval -> notes, slide outline, quiz; see workflows/lecture_material.py).

Rendering on approval and Drive + Google Form on release go through the shared output
tasks (render_output / deliver_output). Logs carry ids and counts only.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import procrastinate
from viit_core.logging import get_logger
from viit_core.storage import StorageError
from viit_documents.pdf import SCANNED_CHARS_PER_PAGE, read_pages
from viit_llm.errors import LlmError
from viit_rules.materials import chunk_text

from viit_worker.deps import WorkerDeps, get_deps
from viit_worker.jobs import (
    JobFailedError,
    JobOutcome,
    RetryableJobError,
    authorize_requester,
    fetch_one,
    run_job,
)
from viit_worker.workflows.lecture_material import run_lecture_material, vector_literal

log = get_logger("viit_worker.tasks.materials")
bp = procrastinate.Blueprint()
MAX_JOB_ATTEMPTS = 3
MAX_CHUNKS = 600  # per document (about 700 pages of dense text)


def _retry() -> procrastinate.RetryStrategy:
    return procrastinate.RetryStrategy(
        max_attempts=MAX_JOB_ATTEMPTS - 1, exponential_wait=30, retry_exceptions={RetryableJobError}
    )


async def ingest(deps: WorkerDeps, execution_id: UUID, material_source_id: UUID) -> JobOutcome:
    async with deps.pool.connection() as conn:
        src = await fetch_one(
            conn,
            "select s.id, s.offering_id, d.storage_path, d.mime, o.faculty_id, c.department_id, "
            "w.requested_by from app.material_sources s "
            "join app.source_documents d on d.id = s.source_document_id "
            "join app.course_offerings o on o.id = s.offering_id "
            "join app.courses c on c.id = o.course_id "
            "join ops.workflow_executions w on w.id = %s where s.id = %s",
            (execution_id, material_source_id),
        )
        if src is None:
            raise JobFailedError("ENTITY_NOT_FOUND")
        await authorize_requester(
            conn,
            src["requested_by"],
            department_id=src["department_id"],
            faculty_id=src["faculty_id"],
        )
    if src["mime"] != "application/pdf":
        raise JobFailedError("NOT_A_PDF")
    try:
        data = await deps.storage.download(
            deps.settings.storage_bucket_course_files, src["storage_path"]
        )
    except StorageError as exc:
        raise JobFailedError("STORAGE_UNAVAILABLE", transient=exc.status >= 500) from exc
    pages = read_pages(data)
    chars = sum(len(p.strip()) for p in pages)
    if not pages or chars < SCANNED_CHARS_PER_PAGE * len(pages):
        # TODO(VIIT) #47: scanned course PDFs (needs OCR via Gemini PDF input; not in v1)
        async with deps.pool.connection() as conn:
            await conn.execute(
                "update app.material_sources set status = 'no_text', pages = %s, chunks = 0, "
                "error_code = 'NO_TEXT_LAYER' where id = %s",
                (len(pages), material_source_id),
            )
        return JobOutcome(
            "needs_attention", {"material_source_id": str(material_source_id), "pages": len(pages)}
        )
    chunks = chunk_text(pages)[:MAX_CHUNKS]
    try:
        emb = await deps.llm.embed(
            [t for _, t in chunks],
            model=deps.settings.gemini_embedding_model,
            dim=deps.settings.gemini_embedding_dim,
            workflow_id=execution_id,
            node="embed_chunks",
            item_key=str(material_source_id),
        )
    except LlmError as exc:
        raise JobFailedError(exc.code, transient=exc.transient) from None
    async with deps.pool.connection() as conn, conn.transaction():
        await conn.execute(
            "delete from app.material_chunks where source_id = %s", (material_source_id,)
        )
        async with conn.cursor() as cur:
            await cur.executemany(
                "insert into app.material_chunks (source_id, offering_id, position, page, text, "
                "embedding) values (%s, %s, %s, %s, %s, %s::extensions.vector)",
                [
                    (material_source_id, src["offering_id"], n, page, text, vector_literal(v))
                    for n, ((page, text), v) in enumerate(zip(chunks, emb.vectors, strict=True))
                ],
            )
        await conn.execute(
            "update app.material_sources set status = 'ready', pages = %s, chunks = %s, "
            "error_code = null where id = %s",
            (len(pages), len(chunks), material_source_id),
        )
    log.info("material.ingested", material_source_id=str(material_source_id), chunks=len(chunks))
    return JobOutcome(
        "done",
        {"material_source_id": str(material_source_id), "pages": len(pages), "chunks": len(chunks)},
    )


async def process_material_ingest(
    deps: WorkerDeps, *, execution_id: UUID, material_source_id: UUID, job_attempts: int = 0
) -> str:
    async def work() -> JobOutcome:
        try:
            return await ingest(deps, execution_id, material_source_id)
        except JobFailedError as exc:
            if not exc.transient:
                async with deps.pool.connection() as conn:
                    await conn.execute(
                        "update app.material_sources set status = 'failed', error_code = %s "
                        "where id = %s",
                        (exc.code, material_source_id),
                    )
            raise

    return await run_job(
        deps,
        execution_id,
        graph="material_ingest",
        job_attempts=job_attempts,
        max_attempts=MAX_JOB_ATTEMPTS,
        work=work,
    )


async def process_material_generate(
    deps: WorkerDeps,
    *,
    execution_id: UUID,
    offering_id: UUID,
    syllabus_version_id: UUID,
    unit_id: UUID | None,
    topic: str,
    job_attempts: int = 0,
) -> str:
    async def work() -> JobOutcome:
        values: dict[str, Any] = await run_lecture_material(
            deps,
            deps.checkpointer,
            execution_id=execution_id,
            offering_id=offering_id,
            syllabus_version_id=syllabus_version_id,
            unit_id=unit_id,
            topic=topic,
        )
        issues = (values.get("report") or {}).get("issues", [])
        return JobOutcome(
            values.get("outcome", "done"),
            {
                "lecture_material_id": values.get("lecture_material_id"),
                "sources": len(values.get("sources") or []),
                "errors": sum(1 for i in issues if i.get("severity") == "error"),
                "repair_rounds": values.get("round", 0),
            },
        )

    return await run_job(
        deps,
        execution_id,
        graph="material_generate",
        job_attempts=job_attempts,
        max_attempts=MAX_JOB_ATTEMPTS,
        work=work,
    )


@bp.task(name="material_ingest", pass_context=True, retry=_retry())
async def material_ingest_task(
    context: procrastinate.JobContext, material_source_id: str, execution_id: str
) -> None:
    await process_material_ingest(
        get_deps(),
        execution_id=UUID(execution_id),
        material_source_id=UUID(material_source_id),
        job_attempts=int(getattr(context.job, "attempts", 0) or 0),
    )


@bp.task(name="material_generate", pass_context=True, retry=_retry())
async def material_generate_task(
    context: procrastinate.JobContext,
    offering_id: str,
    syllabus_version_id: str,
    unit_id: str,
    topic: str,
    execution_id: str,
) -> None:
    await process_material_generate(
        get_deps(),
        execution_id=UUID(execution_id),
        offering_id=UUID(offering_id),
        syllabus_version_id=UUID(syllabus_version_id),
        unit_id=UUID(unit_id) if unit_id else None,
        topic=topic,
        job_attempts=int(getattr(context.job, "attempts", 0) or 0),
    )
