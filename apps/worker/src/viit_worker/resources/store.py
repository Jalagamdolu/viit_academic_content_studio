"""Check stored resource links and record the result (app.resource_items / catalogue)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from psycopg_pool import AsyncConnectionPool
from viit_core.logging import get_logger
from viit_schemas.resources import LinkResult

from viit_worker.resources.linkcheck import LinkChecker

if TYPE_CHECKING:
    from viit_worker.deps import WorkerDeps

log = get_logger("viit_worker.resources")


async def _save(pool: AsyncConnectionPool, table: str, row_id: Any, result: LinkResult) -> None:
    has_reason = table == "app.resource_items"
    reason_sql = ", link_reason = %s" if has_reason else ""
    params: list[Any] = [result.status.value, result.http_status, result.final_url]
    if has_reason:
        params.append(result.reason[:200])
    params += [result.checked_at, row_id]
    async with pool.connection() as conn:
        await conn.execute(
            f"update {table} set link_status = %s, http_status = %s, final_url = %s"  # noqa: S608 - fixed table names
            f"{reason_sql}, checked_at = %s where id = %s",
            params,
        )


async def check_list_items(
    pool: AsyncConnectionPool, checker: LinkChecker, resource_list_id: UUID
) -> dict[str, int]:
    """Check every non-YouTube item of a list (YouTube: videos.list in youtube_refresh)."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select id, url from app.resource_items where resource_list_id = %s "
            "and source <> 'youtube' and not removed order by position",
            (resource_list_id,),
        )
        rows = await cur.fetchall()
    counts: dict[str, int] = {}
    for item_id, url in rows:
        result = await checker.check(url)
        await _save(pool, "app.resource_items", item_id, result)
        counts[result.status.value] = counts.get(result.status.value, 0) + 1
    log.info("resources.links_checked", resource_list_id=str(resource_list_id), **counts)
    return counts


async def check_catalogue(pool: AsyncConnectionPool, checker: LinkChecker) -> dict[str, int]:
    async with pool.connection() as conn:
        cur = await conn.execute("select id, url from app.resource_catalogue order by created_at")
        rows = await cur.fetchall()
    counts: dict[str, int] = {}
    for row_id, url in rows:
        result = await checker.check(url)
        await _save(pool, "app.resource_catalogue", row_id, result)
        counts[result.status.value] = counts.get(result.status.value, 0) + 1
    return counts


async def recheck_list(deps: WorkerDeps, resource_list_id: UUID) -> dict[str, int]:
    """Manual Re-check: every item of the list, now (no schedule, no automatic retries)."""
    counts: dict[str, int] = {}
    if deps.link_checker is not None:
        counts = await check_list_items(deps.pool, deps.link_checker, resource_list_id)
    if deps.youtube is not None:
        async with deps.pool.connection() as conn:
            cur = await conn.execute(
                "select id, external_id from app.resource_items where resource_list_id = %s "
                "and source = 'youtube'",
                (resource_list_id,),
            )
            rows = await cur.fetchall()
        if rows:
            info = await deps.youtube.videos([r[1] for r in rows])
            now = datetime.now(UTC)
            async with deps.pool.connection() as conn:
                for item_id, vid in rows:
                    v = info.get(vid)
                    ok = v is not None and v.public
                    await conn.execute(
                        "update app.resource_items set link_status = %s, link_reason = %s, "
                        "checked_at = %s where id = %s",
                        (
                            "ok" if ok else "gone",
                            None if ok else "video removed or not public",
                            now,
                            item_id,
                        ),
                    )
                    key = "ok" if ok else "gone"
                    counts[key] = counts.get(key, 0) + 1
    return counts
