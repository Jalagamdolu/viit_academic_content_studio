"""Procrastinate tasks for Module 1: CO-PO suggestion and lesson plan generation."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import procrastinate

from viit_worker.deps import WorkerDeps, get_deps
from viit_worker.jobs import JobOutcome, RetryableJobError, run_job
from viit_worker.workflows.co_po_suggest import run_co_po_suggest
from viit_worker.workflows.lesson_plan import run_lesson_plan

MAX_JOB_ATTEMPTS = 3

bp = procrastinate.Blueprint()


def _retry() -> procrastinate.RetryStrategy:
    return procrastinate.RetryStrategy(
        max_attempts=MAX_JOB_ATTEMPTS - 1, exponential_wait=30, retry_exceptions={RetryableJobError}
    )


def _attempts(context: procrastinate.JobContext) -> int:
    return int(getattr(context.job, "attempts", 0) or 0)


async def process_co_po_suggest(
    deps: WorkerDeps, matrix_id: UUID, execution_id: UUID, *, job_attempts: int
) -> str:
    return await run_job(
        deps,
        execution_id,
        graph="co_po_suggest",
        job_attempts=job_attempts,
        max_attempts=MAX_JOB_ATTEMPTS,
        work=lambda: run_co_po_suggest(deps, matrix_id, execution_id),
    )


async def process_lesson_plan(
    deps: WorkerDeps,
    checkpointer: Any,
    *,
    execution_id: UUID,
    offering_id: UUID,
    syllabus_version_id: UUID,
    matrix_id: UUID,
    job_attempts: int,
) -> str:
    async def work() -> JobOutcome:
        values = await run_lesson_plan(
            deps,
            checkpointer,
            execution_id=execution_id,
            offering_id=offering_id,
            syllabus_version_id=syllabus_version_id,
            matrix_id=matrix_id,
        )
        report = values.get("report") or {}
        issues = report.get("issues", [])
        return JobOutcome(
            status=values["outcome"],
            result={
                "lesson_plan_id": values.get("lesson_plan_id"),
                "sessions": len(values.get("allocation", {}).get("sessions", [])),
                "repair_rounds": values.get("round", 0),
                "errors": sum(1 for i in issues if i.get("severity") == "error"),
                "warnings": sum(1 for i in issues if i.get("severity") == "warning"),
                "llm_calls": len(values.get("llm_call_ids", [])),
            },
        )

    return await run_job(
        deps,
        execution_id,
        graph="lesson_plan_generate",
        job_attempts=job_attempts,
        max_attempts=MAX_JOB_ATTEMPTS,
        work=work,
    )


@bp.task(name="co_po_suggest", pass_context=True, retry=_retry())
async def co_po_suggest(
    context: procrastinate.JobContext, matrix_id: str, execution_id: str
) -> None:
    await process_co_po_suggest(
        get_deps(), UUID(matrix_id), UUID(execution_id), job_attempts=_attempts(context)
    )


@bp.task(name="lesson_plan_generate", pass_context=True, retry=_retry())
async def lesson_plan_generate(
    context: procrastinate.JobContext,
    offering_id: str,
    syllabus_version_id: str,
    matrix_id: str,
    execution_id: str,
) -> None:
    deps = get_deps()
    await process_lesson_plan(
        deps,
        deps.checkpointer,
        execution_id=UUID(execution_id),
        offering_id=UUID(offering_id),
        syllabus_version_id=UUID(syllabus_version_id),
        matrix_id=UUID(matrix_id),
        job_attempts=_attempts(context),
    )
