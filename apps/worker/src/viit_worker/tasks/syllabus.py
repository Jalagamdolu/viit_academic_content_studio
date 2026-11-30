"""Procrastinate tasks for Module 1 syllabus extraction, plus the stalled-job sweeper.

Retry policy
- Only transient failures are retried by Procrastinate (RetryStrategy on
  RetryableJobError): Gemini 429/5xx/timeouts after the LLM wrapper's own retries,
  Storage 5xx, Gotenberg failures, the per-job hard timeout, and lost DB connections.
- Everything else fails immediately with a stable error_code.
- `retry_stalled_jobs` runs every 5 minutes and requeues jobs whose worker stopped
  sending heartbeats for longer than STALLED_AFTER_S (> JOB_TIMEOUT_S).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import procrastinate
import psycopg
from psycopg.types.json import Jsonb
from viit_core.logging import bind_correlation_id, get_logger

from viit_worker.deps import WorkerDeps, get_deps
from viit_worker.jobs import PARK_CODES
from viit_worker.workflows.syllabus_extraction import JobFailedError, run_syllabus_extraction

log = get_logger("viit_worker.tasks")

MAX_JOB_ATTEMPTS = 3

bp = procrastinate.Blueprint()


class RetryableJobError(RuntimeError):
    """Raised to let Procrastinate retry the job (transient failures only)."""


async def _set_status(deps: WorkerDeps, execution_id: UUID, status: str, **fields: Any) -> None:
    async with deps.pool.connection() as conn:
        await conn.execute(
            "update ops.workflow_executions set status = %s, error_code = %s, "
            "status_detail = null, "
            "result = %s, ended_at = case when %s in ('done', 'needs_attention', 'failed') "
            "then now() else ended_at end where id = %s",
            (
                status,
                fields.get("error_code"),
                Jsonb(fields.get("result", {})),
                status,
                execution_id,
            ),
        )
        if status == "failed" and fields.get("source_document_id"):
            await conn.execute(
                "update app.source_documents set parse_status = 'failed' where id = %s",
                (fields["source_document_id"],),
            )
        await conn.execute(
            "insert into ops.audit_log (actor_kind, action, entity_type, entity_id, details) "
            "values ('worker', %s, 'workflow_execution', %s, %s)",
            (
                f"syllabus_extract.{status}",
                str(execution_id),
                Jsonb({"error_code": fields.get("error_code"), **fields.get("result", {})}),
            ),
        )


async def _mark_running(deps: WorkerDeps, execution_id: UUID) -> None:
    async with deps.pool.connection() as conn:
        await conn.execute(
            "update ops.workflow_executions set status = 'running', error_code = null, "
            "status_detail = null, "
            "attempts = attempts + 1, started_at = coalesce(started_at, now()) where id = %s",
            (execution_id,),
        )


async def process_syllabus_extract(
    deps: WorkerDeps, source_document_id: UUID, execution_id: UUID, *, job_attempts: int
) -> str:
    """Run one attempt and record the outcome. Returns the final status, or raises
    RetryableJobError when Procrastinate should try again."""
    bind_correlation_id(f"job-{execution_id}")
    await _mark_running(deps, execution_id)
    final_attempt = job_attempts + 1 >= MAX_JOB_ATTEMPTS
    try:
        async with asyncio.timeout(deps.settings.job_timeout_s):
            outcome = await run_syllabus_extraction(deps, source_document_id, execution_id)
    except JobFailedError as exc:
        error, transient = exc.code, exc.transient
    except TimeoutError:
        error, transient = "JOB_TIMEOUT", True
    except psycopg.OperationalError:
        error, transient = "DATABASE_UNAVAILABLE", True
    else:
        result = {
            "syllabus_version_id": str(outcome.syllabus_version_id),
            "errors": outcome.errors,
            "warnings": outcome.warnings,
            "llm_call_id": outcome.llm_call_id,
        }
        await _set_status(deps, execution_id, outcome.status, result=result)
        return outcome.status

    if error in PARK_CODES:
        log.warning("job.parked", execution_id=str(execution_id), error_code=error)
        await _set_status(deps, execution_id, "needs_attention", error_code=error)
        return "needs_attention"
    if transient and not final_attempt:
        log.warning(
            "job.retrying",
            execution_id=str(execution_id),
            error_code=error,
            attempt=job_attempts + 1,
        )
        await _set_status(deps, execution_id, "queued", error_code=error)
        raise RetryableJobError(error)
    log.warning("job.failed", execution_id=str(execution_id), error_code=error)
    await _set_status(
        deps, execution_id, "failed", error_code=error, source_document_id=source_document_id
    )
    return "failed"


@bp.task(
    name="syllabus_extract",
    pass_context=True,
    retry=procrastinate.RetryStrategy(
        max_attempts=MAX_JOB_ATTEMPTS - 1,  # retries after the first attempt
        exponential_wait=30,
        retry_exceptions={RetryableJobError},
    ),
)
async def syllabus_extract(
    context: procrastinate.JobContext, source_document_id: str, execution_id: str
) -> None:
    attempts = getattr(context.job, "attempts", 0) or 0
    await process_syllabus_extract(
        get_deps(), UUID(source_document_id), UUID(execution_id), job_attempts=attempts
    )


@bp.periodic(cron="*/5 * * * *", periodic_id="retry_stalled_jobs")
@bp.task(name="retry_stalled_jobs", queueing_lock="retry_stalled_jobs", pass_context=True)
async def retry_stalled_jobs(context: procrastinate.JobContext, timestamp: int) -> None:
    deps = get_deps()
    manager = context.app.job_manager
    stalled = await manager.get_stalled_jobs(seconds_since_heartbeat=deps.settings.stalled_after_s)
    for job in stalled:
        if job.id is None:
            continue
        log.warning("job.stalled_requeued", job_id=job.id, task=job.task_name)
        await manager.retry_job_by_id_async(job.id, retry_at=datetime.now(UTC))
