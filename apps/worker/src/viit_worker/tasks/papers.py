"""Module 2 tasks (sealed lane): paper_generate and paper_render.

paper_render runs on approval (queued by the approval itself): the approved paper is
rendered with the repo-only question paper template, converted to PDF by Gotenberg, and the
master DOCX + PDF go to the private sealed-papers bucket; exam.paper_outputs records them.
Nothing is delivered anywhere (no Drive, no email). Downloads are watermarked per user by
the API and logged in exam.download_log. Logs and audit rows carry ids and counts only.
"""

from __future__ import annotations

import datetime as dt
import uuid
from uuid import UUID

import procrastinate
from psycopg.types.json import Jsonb
from viit_core.logging import get_logger
from viit_core.storage import StorageError
from viit_documents.gotenberg import ConversionError
from viit_documents.mapping import course_info, fmt_date
from viit_documents.render import RenderError, render_docx
from viit_documents.template_types import PaperInfo, PaperPart, PaperQuestionRow, QuestionPaperDoc
from viit_documents.templates import read_repo_template
from viit_rules.blueprint import BlueprintSpec

from viit_worker.deps import WorkerDeps, get_deps
from viit_worker.jobs import (
    REAL_PAPER_NEEDS_PAID_KEY,
    JobFailedError,
    JobOutcome,
    RetryableJobError,
    fetch_all,
    fetch_one,
    run_job,
)
from viit_worker.outputs import DOCX_MIME, PDF_MIME, load_course, sha256
from viit_worker.workflows.question_paper import run_question_paper

log = get_logger("viit_worker.tasks.papers")
bp = procrastinate.Blueprint()
MAX_JOB_ATTEMPTS = 3
PAPER_TEMPLATE = "repo:question_paper/v1/template.docx"


def _retry() -> procrastinate.RetryStrategy:
    return procrastinate.RetryStrategy(
        max_attempts=MAX_JOB_ATTEMPTS - 1, exponential_wait=30, retry_exceptions={RetryableJobError}
    )


async def process_paper_generate(
    deps: WorkerDeps,
    *,
    execution_id: UUID,
    offering_id: UUID,
    syllabus_version_id: UUID,
    blueprint_id: UUID,
    synthetic: bool,
    job_attempts: int = 0,
) -> str:
    async def work() -> JobOutcome:
        # Rule 7, enforced here too (not only in the API): before any Gemini call.
        if not synthetic and deps.settings.gemini_key_tier != "paid":
            raise JobFailedError(REAL_PAPER_NEEDS_PAID_KEY)
        values = await run_question_paper(
            deps,
            execution_id=execution_id,
            offering_id=offering_id,
            syllabus_version_id=syllabus_version_id,
            blueprint_id=blueprint_id,
            synthetic=synthetic,
        )
        report = values.get("report") or {}
        issues = report.get("issues", [])
        return JobOutcome(
            values.get("outcome", "done"),
            {  # ids and counts only (sealed lane)
                "question_paper_id": values.get("paper_id"),
                "questions": len(values.get("questions") or {}),
                "errors": sum(1 for i in issues if i.get("severity") == "error"),
                "repair_rounds": values.get("round", 0),
            },
        )

    return await run_job(
        deps,
        execution_id,
        graph="paper_generate",
        job_attempts=job_attempts,
        max_attempts=MAX_JOB_ATTEMPTS,
        work=work,
    )


async def render_paper(deps: WorkerDeps, paper_id: UUID, version: int) -> dict[str, str | bool]:
    if deps.exam_pool is None:
        raise JobFailedError("EXAM_LANE_NOT_CONFIGURED")
    async with deps.exam_pool.connection() as conn:
        paper = await fetch_one(
            conn,
            "select q.id, q.offering_id, q.version, q.status::text as status, q.synthetic, b.spec "
            "from exam.question_papers q join exam.blueprints b on b.id = q.blueprint_id "
            "where q.id = %s",
            (paper_id,),
        )
        if paper is None:
            raise JobFailedError("ENTITY_NOT_FOUND")
        if paper["status"] not in ("approved", "released") or paper["version"] != version:
            raise JobFailedError("NOT_APPROVED")
        done = await fetch_one(
            conn,
            "select id from exam.paper_outputs where paper_id = %s and version = %s",
            (paper_id, version),
        )
        if done is not None:
            return {"paper_output_id": str(done["id"]), "created": False}
        questions = await fetch_all(
            conn,
            "select part, slot, text, marks, coalesce(tagged_co, co_code) as co, "
            "coalesce(tagged_bloom, bloom_level) as bloom from exam.paper_questions "
            "where paper_id = %s order by position",
            (paper_id,),
        )
    async with deps.pool.connection() as conn:
        course, _ = await load_course(conn, paper["offering_id"])
    spec = BlueprintSpec.model_validate(paper["spec"])
    parts = []
    number = 0
    for part in spec.parts:
        rows = []
        for q in [q for q in questions if q["part"] == part.name]:
            number += 1
            rows.append(
                PaperQuestionRow(
                    no=str(number),
                    text=q["text"],
                    marks=str(q["marks"]),
                    co=q["co"] or "",
                    bloom=q["bloom"] or "",
                )
            )
        parts.append(PaperPart(name=part.name, instructions=part.instructions, questions=rows))
    doc = QuestionPaperDoc(
        course=course_info(course),
        paper=PaperInfo(
            version=str(version),
            duration=f"{spec.duration_minutes} minutes",
            total_marks=str(spec.total_marks),
            status=paper["status"],
            synthetic=paper["synthetic"],
        ),
        parts=parts,
        watermark=f"CONFIDENTIAL - question paper {str(paper_id)[:8]} v{version}"
        + (" - SYNTHETIC, not for a real exam" if paper["synthetic"] else ""),
        generated_on=fmt_date(dt.datetime.now(dt.UTC).date()),
    )
    try:
        docx = render_docx(read_repo_template(PAPER_TEMPLATE), doc)
    except RenderError as exc:
        raise JobFailedError("RENDER_FAILED") from exc
    try:
        pdf = await deps.converter.docx_to_pdf(docx)
    except ConversionError as exc:
        raise JobFailedError("PDF_CONVERSION_FAILED", transient=True) from exc
    bucket = deps.settings.storage_bucket_sealed_papers
    stem = f"papers/{paper['offering_id']}/{uuid.uuid4().hex}"
    try:
        await deps.storage.upload(bucket, f"{stem}.docx", docx, DOCX_MIME)
        await deps.storage.upload(bucket, f"{stem}.pdf", pdf, PDF_MIME)
    except StorageError as exc:
        raise JobFailedError("STORAGE_UNAVAILABLE", transient=exc.status >= 500) from exc
    async with deps.exam_pool.connection() as conn:
        row = await fetch_one(
            conn,
            "insert into exam.paper_outputs (paper_id, version, docx_path, pdf_path, docx_sha256, "
            "pdf_sha256) values (%s, %s, %s, %s, %s, %s) "
            "on conflict (paper_id, version) do nothing returning id",
            (paper_id, version, f"{stem}.docx", f"{stem}.pdf", sha256(docx), sha256(pdf)),
        )
    if row is None:
        return {"created": False}
    async with deps.pool.connection() as conn:
        await conn.execute(
            "insert into ops.audit_log (actor_kind, action, entity_type, entity_id, details) "
            "values ('worker', 'paper.rendered', 'question_paper', %s, %s)",
            (str(paper_id), Jsonb({"version": version, "questions": len(questions)})),
        )
    log.info("paper.rendered", paper_id=str(paper_id), version=version)
    return {"paper_output_id": str(row["id"]), "created": True}


async def process_paper_render(
    deps: WorkerDeps,
    *,
    entity_id: UUID,
    entity_version: int,
    execution_id: UUID,
    job_attempts: int = 0,
) -> str:
    async def work() -> JobOutcome:
        return JobOutcome("done", await render_paper(deps, entity_id, entity_version))

    return await run_job(
        deps,
        execution_id,
        graph="paper_render",
        job_attempts=job_attempts,
        max_attempts=MAX_JOB_ATTEMPTS,
        work=work,
    )


@bp.task(name="paper_generate", pass_context=True, retry=_retry())
async def paper_generate_task(
    context: procrastinate.JobContext,
    offering_id: str,
    syllabus_version_id: str,
    blueprint_id: str,
    synthetic: str,
    execution_id: str,
) -> None:
    await process_paper_generate(
        get_deps(),
        execution_id=UUID(execution_id),
        offering_id=UUID(offering_id),
        syllabus_version_id=UUID(syllabus_version_id),
        blueprint_id=UUID(blueprint_id),
        synthetic=synthetic == "true",
        job_attempts=int(getattr(context.job, "attempts", 0) or 0),
    )


@bp.task(name="paper_render", pass_context=True, retry=_retry())
async def paper_render_task(
    context: procrastinate.JobContext,
    entity_type: str,
    entity_id: str,
    entity_version: int,
    execution_id: str,
) -> None:
    await process_paper_render(
        get_deps(),
        entity_id=UUID(entity_id),
        entity_version=int(entity_version),
        execution_id=UUID(execution_id),
        job_attempts=int(getattr(context.job, "attempts", 0) or 0),
    )
