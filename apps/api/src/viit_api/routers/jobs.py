"""Workflow executions (jobs).

- GET /jobs/{id}: status, for the job owner and their HoD.
- GET /jobs/resumable, POST /jobs/{id}/resume: admin only. Jobs the AI service stopped
  (LLM_QUOTA_EXHAUSTED, LLM_UNAVAILABLE) are requeued as the SAME Procrastinate job, so a
  LangGraph run continues from its checkpoint. The admin sees ids, status and course code
  only (app.resumable_jobs), never the job's content.
- POST /jobs/{id}/close: admin only (same RESUME permission: managing a stopped job). Marks a
  stopped job 'cancelled' (status change only; error code, times and checkpoint are kept).
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from psycopg import errors as pg_errors
from pydantic import BaseModel
from viit_core.db import fetch_all, fetch_one
from viit_schemas.syllabus import JobOut

from viit_api.audit import audit
from viit_api.authz import Action, Kind, Resource, authorize
from viit_api.crud import not_found
from viit_api.deps import Ctx

router = APIRouter(prefix="/jobs", tags=["jobs"])


class ResumableJob(BaseModel):
    execution_id: UUID
    graph: str
    status: str
    error_code: str | None
    ended_at: datetime | None
    course_code: str | None
    section: str | None
    requested_by_name: str | None
    queue_status: str | None


class ResumeResult(BaseModel):
    job_id: UUID
    status: str


@router.get("/resumable", response_model=list[ResumableJob])
async def list_resumable(ctx: Ctx) -> list[ResumableJob]:
    authorize(ctx.user, Action.RESUME, Resource(Kind.JOB))
    rows = await fetch_all(ctx.conn, "select * from app.resumable_jobs()", ())
    return [ResumableJob.model_validate(r) for r in rows]


@router.post("/{job_id}/resume", response_model=ResumeResult)
async def resume_job(job_id: UUID, ctx: Ctx) -> ResumeResult:
    authorize(ctx.user, Action.RESUME, Resource(Kind.JOB, id=job_id))
    try:
        async with ctx.conn.transaction():  # savepoint: a refused resume changes nothing
            row = await fetch_one(ctx.conn, "select app.resume_job(%s) as queue_job_id", (job_id,))
    except pg_errors.InvalidParameterValue as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This job cannot be resumed: it was not stopped by the AI service, "
            "or it is already queued.",
        ) from exc
    except pg_errors.ForeignKeyViolation as exc:
        raise not_found() from exc
    if row is None:  # pragma: no cover - the function always returns the job id
        raise not_found()
    await audit(
        ctx,
        "job.resume",
        entity_type="workflow_execution",
        entity_id=job_id,
        details={"queue_job_id": row["queue_job_id"]},
    )
    return ResumeResult(job_id=job_id, status="queued")


@router.post("/{job_id}/close", response_model=ResumeResult)
async def close_job(job_id: UUID, ctx: Ctx) -> ResumeResult:
    authorize(ctx.user, Action.RESUME, Resource(Kind.JOB, id=job_id))
    try:
        async with ctx.conn.transaction():  # savepoint: a refused close changes nothing
            await fetch_one(ctx.conn, "select app.close_job(%s)", (job_id,))
    except pg_errors.InvalidParameterValue as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Only jobs stopped by the AI service can be closed.",
        ) from exc
    except pg_errors.ForeignKeyViolation as exc:
        raise not_found() from exc
    await audit(ctx, "job.close", entity_type="workflow_execution", entity_id=job_id, details={})
    return ResumeResult(job_id=job_id, status="cancelled")


@router.get("/{job_id}", response_model=JobOut)
async def get_job(job_id: UUID, ctx: Ctx) -> JobOut:
    row = await fetch_one(
        ctx.conn,
        "select w.id, w.graph, w.status, w.status_detail, w.error_code, "
        "w.source_document_id, w.offering_id, "
        "w.result, w.attempts, w.requested_by, c.department_id "
        "from ops.workflow_executions w "
        "left join app.course_offerings o on o.id = w.offering_id "
        "left join app.courses c on c.id = o.course_id where w.id = %s",
        (job_id,),
    )
    if row is None:
        raise not_found()
    authorize(
        ctx.user,
        Action.READ,
        Resource(
            Kind.JOB, id=row["id"], department_id=row["department_id"], owner_id=row["requested_by"]
        ),
    )
    return JobOut.model_validate(row)
