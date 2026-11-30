"""Module 4 tasks: curate (LangGraph + one LLM call per unit), manual re-check, and the
YouTube 30-day metadata refresh (daily)."""

from __future__ import annotations

from uuid import UUID

import procrastinate
from viit_core.logging import get_logger

from viit_worker.deps import WorkerDeps, get_deps
from viit_worker.jobs import JobOutcome, RetryableJobError, run_job
from viit_worker.resources.linkcheck import user_agent
from viit_worker.resources.sources import SourceError, YouTubeClient
from viit_worker.resources.store import recheck_list
from viit_worker.resources.youtube_refresh import refresh_youtube_metadata
from viit_worker.workflows.resource_curate import run_resource_curate

log = get_logger("viit_worker.tasks.resources")

bp = procrastinate.Blueprint()


@bp.periodic(cron="17 3 * * *", periodic_id="refresh_youtube_metadata")  # daily, 03:17 UTC
@bp.task(
    name="refresh_youtube_metadata", queueing_lock="refresh_youtube_metadata", pass_context=True
)
async def refresh_youtube_metadata_task(context: procrastinate.JobContext, timestamp: int) -> None:
    deps = get_deps()
    if not deps.settings.youtube_api_key:
        return  # no key: nothing was stored from YouTube
    client = YouTubeClient(
        deps.settings.youtube_api_key, user_agent=user_agent(deps.settings.resources_contact)
    )
    try:
        await refresh_youtube_metadata(deps.pool, client)
    except SourceError as exc:  # quota or network: the next daily run retries
        log.warning("youtube.refresh_skipped", error=type(exc).__name__)


MAX_JOB_ATTEMPTS = 3


def _retry() -> procrastinate.RetryStrategy:
    return procrastinate.RetryStrategy(
        max_attempts=MAX_JOB_ATTEMPTS - 1, exponential_wait=30, retry_exceptions={RetryableJobError}
    )


async def process_resource_curate(
    deps: WorkerDeps,
    *,
    execution_id: UUID,
    offering_id: UUID,
    syllabus_version_id: UUID,
    job_attempts: int = 0,
) -> str:
    async def work() -> JobOutcome:
        values = await run_resource_curate(
            deps,
            deps.checkpointer,
            execution_id=execution_id,
            offering_id=offering_id,
            syllabus_version_id=syllabus_version_id,
        )
        return JobOutcome(
            "done",
            {
                "resource_list_id": values.get("resource_list_id"),
                "unranked_units": len(set(values.get("unranked") or [])),
                "llm_calls": len(values.get("llm_call_ids") or []),
            },
        )

    return await run_job(
        deps,
        execution_id,
        graph="resource_curate",
        job_attempts=job_attempts,
        max_attempts=MAX_JOB_ATTEMPTS,
        work=work,
    )


async def process_resource_recheck(
    deps: WorkerDeps, *, execution_id: UUID, resource_list_id: UUID, job_attempts: int = 0
) -> str:
    async def work() -> JobOutcome:
        counts = await recheck_list(deps, resource_list_id)
        return JobOutcome("done", {"resource_list_id": str(resource_list_id), **counts})

    return await run_job(
        deps,
        execution_id,
        graph="resource_recheck",
        job_attempts=job_attempts,
        max_attempts=MAX_JOB_ATTEMPTS,
        work=work,
    )


@bp.task(name="resource_curate", pass_context=True, retry=_retry())
async def resource_curate_task(
    context: procrastinate.JobContext, offering_id: str, syllabus_version_id: str, execution_id: str
) -> None:
    await process_resource_curate(
        get_deps(),
        execution_id=UUID(execution_id),
        offering_id=UUID(offering_id),
        syllabus_version_id=UUID(syllabus_version_id),
        job_attempts=int(getattr(context.job, "attempts", 0) or 0),
    )


@bp.task(name="resource_recheck", pass_context=True, retry=_retry())
async def resource_recheck_task(
    context: procrastinate.JobContext, resource_list_id: str, execution_id: str
) -> None:
    await process_resource_recheck(
        get_deps(),
        execution_id=UUID(execution_id),
        resource_list_id=UUID(resource_list_id),
        job_attempts=int(getattr(context.job, "attempts", 0) or 0),
    )
