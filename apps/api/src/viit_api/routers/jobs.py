"""GET /jobs/{id}: status of a workflow execution, for the job owner and their HoD."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter
from viit_core.db import fetch_one
from viit_schemas.syllabus import JobOut

from viit_api.authz import Action, Kind, Resource, authorize
from viit_api.crud import not_found
from viit_api.deps import Ctx

router = APIRouter(prefix="/jobs", tags=["jobs"])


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
