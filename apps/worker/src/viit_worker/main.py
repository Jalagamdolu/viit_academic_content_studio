"""Worker entry point: `python -m viit_worker.main`.

Connects to Postgres through Procrastinate. If the queue schema has not been
migrated yet it waits and retries instead of creating tables itself.
"""

from __future__ import annotations

import asyncio
import sys

from viit_core.config import get_settings
from viit_core.logging import configure_logging, get_logger

from viit_worker.app import build_app
from viit_worker.deps import build_deps, set_deps

SCHEMA_RETRY_SECONDS = 30


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.app_env != "local")
    log = get_logger("viit_worker")
    if not settings.worker_database_url:
        log.error("worker.no_database_url", hint="set WORKER_DATABASE_URL (role worker_app)")
        raise SystemExit(1)

    app = build_app(settings.worker_database_url)
    deps = build_deps(settings)
    await deps.pool.open(wait=False)
    if deps.checkpointer_pool is not None:
        await deps.checkpointer_pool.open(wait=False)
    if deps.exam_pool is not None:
        await deps.exam_pool.open(wait=False)
    set_deps(deps)
    if deps.llm is not None and not settings.gemini_api_key:
        log.warning("worker.gemini_not_configured", hint="set GEMINI_API_KEY to run extraction")
    async with app.open_async():
        log.info("worker.connected")
        while not await app.check_connection_async():
            log.warning(
                "worker.queue_schema_missing",
                hint="apply supabase/migrations; see docs/database-migrations.md",
                retry_in_s=SCHEMA_RETRY_SECONDS,
            )
            await asyncio.sleep(SCHEMA_RETRY_SECONDS)
        log.info("worker.starting")
        try:
            # Only this process's queue: tests use their own queues on the same database.
            await app.run_worker_async(queues=[settings.job_queue])
        finally:
            set_deps(None)
            await deps.pool.close()
            if deps.checkpointer_pool is not None:
                await deps.checkpointer_pool.close()
            if deps.exam_pool is not None:
                await deps.exam_pool.close()


def main() -> None:
    if sys.platform == "win32":
        # psycopg async needs the selector loop on Windows (local dev only).
        asyncio.run(run(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(run())


if __name__ == "__main__":
    main()
