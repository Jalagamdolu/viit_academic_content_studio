"""Procrastinate tasks for rendering and delivery (queued by approvals; see migration
20261201000300: approved -> render_output, released -> deliver_output)."""

from __future__ import annotations

from uuid import UUID

import procrastinate

from viit_worker.deps import WorkerDeps, get_deps
from viit_worker.jobs import JobFailedError, JobOutcome, RetryableJobError, run_job
from viit_worker.outputs import deliver_output, render_output

MAX_JOB_ATTEMPTS = 3

bp = procrastinate.Blueprint()


def _retry() -> procrastinate.RetryStrategy:
    return procrastinate.RetryStrategy(
        max_attempts=MAX_JOB_ATTEMPTS - 1, exponential_wait=30, retry_exceptions={RetryableJobError}
    )


def _attempts(context: procrastinate.JobContext) -> int:
    return int(getattr(context.job, "attempts", 0) or 0)


async def process_render(
    deps: WorkerDeps,
    *,
    entity_type: str,
    entity_id: UUID,
    entity_version: int,
    execution_id: UUID,
    job_attempts: int = 0,
) -> str:
    async def work() -> JobOutcome:
        result = await render_output(
            deps,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_version=entity_version,
            execution_id=execution_id,
        )
        return JobOutcome("done", result)

    return await run_job(
        deps,
        execution_id,
        graph="render_output",
        job_attempts=job_attempts,
        max_attempts=MAX_JOB_ATTEMPTS,
        work=work,
    )


async def process_deliver(
    deps: WorkerDeps,
    *,
    entity_type: str,
    entity_id: UUID,
    entity_version: int,
    execution_id: UUID,
    job_attempts: int = 0,
) -> str:
    async def work() -> JobOutcome:
        if deps.drive is None or deps.mailer is None:
            raise JobFailedError("DELIVERY_NOT_CONFIGURED")
        result = await deliver_output(
            deps,
            deps.drive,
            deps.mailer,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_version=entity_version,
            execution_id=execution_id,
        )
        return JobOutcome("done", result)

    return await run_job(
        deps,
        execution_id,
        graph="deliver_output",
        job_attempts=job_attempts,
        max_attempts=MAX_JOB_ATTEMPTS,
        work=work,
    )


@bp.task(name="render_output", pass_context=True, retry=_retry())
async def render_output_task(
    context: procrastinate.JobContext,
    entity_type: str,
    entity_id: str,
    entity_version: int,
    execution_id: str,
) -> None:
    await process_render(
        get_deps(),
        entity_type=entity_type,
        entity_id=UUID(entity_id),
        entity_version=int(entity_version),
        execution_id=UUID(execution_id),
        job_attempts=_attempts(context),
    )


@bp.task(name="deliver_output", pass_context=True, retry=_retry())
async def deliver_output_task(
    context: procrastinate.JobContext,
    entity_type: str,
    entity_id: str,
    entity_version: int,
    execution_id: str,
) -> None:
    await process_deliver(
        get_deps(),
        entity_type=entity_type,
        entity_id=UUID(entity_id),
        entity_version=int(entity_version),
        execution_id=UUID(execution_id),
        job_attempts=_attempts(context),
    )
