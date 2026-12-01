"""Shared job plumbing: execution status, busy hook, access re-check, transient-only retries."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from viit_core.access import Action, Kind, Principal, Resource, Role, RoleGrant, is_allowed
from viit_core.db import Conn
from viit_core.logging import bind_correlation_id, get_logger
from viit_llm.errors import LLM_QUOTA_EXHAUSTED

from viit_worker.deps import WorkerDeps

log = get_logger("viit_worker.jobs")

# Failures that park the job as needs_attention instead of retrying or failing it.
REAL_PAPER_NEEDS_PAID_KEY = "REAL_PAPER_NEEDS_PAID_KEY"
# Parked (needs_attention), never retried: an empty quota, or a real question paper on a
# free key (rule 7; the API refuses it too, this is the worker's own guard).
PARK_CODES = frozenset({LLM_QUOTA_EXHAUSTED, REAL_PAPER_NEEDS_PAID_KEY})


class JobFailedError(RuntimeError):
    """A failure with a stable error code. `transient` failures may be retried."""

    def __init__(self, code: str, *, transient: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.transient = transient


class RetryableJobError(RuntimeError):
    """Raised to let Procrastinate retry the job (transient failures only)."""


@dataclass(frozen=True)
class JobOutcome:
    status: str  # "done" | "needs_attention"
    result: dict[str, Any] = field(default_factory=dict)  # ids and counts only


async def fetch_one(conn: Conn, query: Any, params: Any) -> dict[str, Any] | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)
        return await cur.fetchone()


async def fetch_all(conn: Conn, query: Any, params: Any) -> list[dict[str, Any]]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, params)
        return await cur.fetchall()


async def load_principal(conn: Conn, user_id: UUID | str | None) -> Principal | None:
    if user_id is None:
        return None
    profile = await fetch_one(
        conn, "select id, email, full_name, active from app.profiles where id = %s", (user_id,)
    )
    if profile is None or not profile["active"]:
        return None
    rows = await fetch_all(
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


async def authorize_requester(
    conn: Conn, requested_by: UUID | str | None, *, department_id: UUID, faculty_id: UUID | None
) -> Principal:
    """Re-check, at run time, that the requester may still write this offering's content."""
    principal = await load_principal(conn, requested_by)
    resource = Resource(Kind.COURSE_CONTENT, department_id=department_id, owner_id=faculty_id)
    if principal is None or not is_allowed(principal, Action.CREATE, resource):
        raise JobFailedError("NOT_AUTHORIZED")
    return principal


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


async def set_status(
    deps: WorkerDeps,
    execution_id: UUID,
    graph: str,
    status: str,
    *,
    error_code: str | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    async with deps.pool.connection() as conn:
        await conn.execute(
            "update ops.workflow_executions set status = %s, error_code = %s, "
            "status_detail = null, "
            "result = %s, ended_at = case when %s in ('done', 'needs_attention', 'failed') "
            "then now() else ended_at end where id = %s",
            (status, error_code, Jsonb(result or {}), status, execution_id),
        )
        await conn.execute(
            "insert into ops.audit_log (actor_kind, action, entity_type, entity_id, details) "
            "values ('worker', %s, 'workflow_execution', %s, %s)",
            (
                f"{graph}.{status}",
                str(execution_id),
                Jsonb({"error_code": error_code, **(result or {})}),
            ),
        )


async def mark_running(deps: WorkerDeps, execution_id: UUID) -> None:
    async with deps.pool.connection() as conn:
        await conn.execute(
            "update ops.workflow_executions set status = 'running', error_code = null, "
            "status_detail = null, attempts = attempts + 1, "
            "started_at = coalesce(started_at, now()) where id = %s",
            (execution_id,),
        )


async def run_job(
    deps: WorkerDeps,
    execution_id: UUID,
    *,
    graph: str,
    job_attempts: int,
    max_attempts: int,
    work: Callable[[], Awaitable[JobOutcome]],
) -> str:
    """Run one attempt, record the outcome; raise RetryableJobError for transient failures."""
    bind_correlation_id(f"job-{execution_id}")
    await mark_running(deps, execution_id)
    final_attempt = job_attempts + 1 >= max_attempts
    try:
        async with asyncio.timeout(deps.settings.job_timeout_s):
            outcome = await work()
    except JobFailedError as exc:
        error, transient = exc.code, exc.transient
    except TimeoutError:
        error, transient = "JOB_TIMEOUT", True
    except psycopg.OperationalError:
        error, transient = "DATABASE_UNAVAILABLE", True
    else:
        await set_status(deps, execution_id, graph, outcome.status, result=outcome.result)
        return outcome.status

    if error in PARK_CODES:
        # Quota guard: no retries against an empty quota. The checkpoint is kept, so the
        # same run can be resumed later (requeue its Procrastinate job) without redoing work.
        log.warning("job.parked", execution_id=str(execution_id), error_code=error)
        await set_status(deps, execution_id, graph, "needs_attention", error_code=error)
        return "needs_attention"
    if transient and not final_attempt:
        log.warning(
            "job.retrying",
            execution_id=str(execution_id),
            error_code=error,
            attempt=job_attempts + 1,
        )
        await set_status(deps, execution_id, graph, "queued", error_code=error)
        raise RetryableJobError(error)
    log.warning("job.failed", execution_id=str(execution_id), error_code=error)
    await set_status(deps, execution_id, graph, "failed", error_code=error)
    return "failed"
