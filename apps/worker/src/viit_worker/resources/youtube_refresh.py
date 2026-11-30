"""YouTube API data: refreshed within 30 days, deleted when the video is gone or private.

YouTube's developer policies require stored API data to be refreshed or deleted within 30
days. We keep it in the source_* columns of app.resource_items only (documents and the
Sheet show our own url + confirmed_title). A daily job refreshes items whose metadata is
REFRESH_AFTER_DAYS old (headroom before 30) with videos.list (1 quota unit per 50 videos):
- still public: metadata updated, link_status = ok;
- missing (deleted) or not public (private/unlisted): provider metadata is DELETED (set to
  null) and link_status = gone. url and confirmed_title stay (our own data).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from psycopg_pool import AsyncConnectionPool
from viit_core.logging import get_logger

from viit_worker.resources.sources import VideoInfo

log = get_logger("viit_worker.youtube_refresh")

REFRESH_AFTER_DAYS = 25  # < 30-day limit
BATCH = 500


class VideoLookup(Protocol):
    async def videos(self, video_ids: list[str]) -> dict[str, VideoInfo]: ...


async def refresh_youtube_metadata(
    pool: AsyncConnectionPool, youtube: VideoLookup, *, now: datetime | None = None
) -> dict[str, int]:
    now = now or datetime.now(UTC)
    stale_before = now - timedelta(days=REFRESH_AFTER_DAYS)
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select id, external_id from app.resource_items where source = 'youtube' "
            "and link_status <> 'gone' "
            "and (metadata_refreshed_at is null or metadata_refreshed_at < %s) "
            "order by metadata_refreshed_at nulls first limit %s",
            (stale_before, BATCH),
        )
        rows = await cur.fetchall()
    if not rows:
        return {"refreshed": 0, "gone": 0}
    info = await youtube.videos(sorted({r[1] for r in rows}))
    counts = {"refreshed": 0, "gone": 0}
    async with pool.connection() as conn:
        for item_id, video_id in rows:
            v = info.get(video_id)
            if v is None or not v.public:
                await conn.execute(
                    "update app.resource_items set source_title = null, "
                    "source_description = null, source_author = null, source_published = null, "
                    "duration_s = null, licence = null, metadata_refreshed_at = %s, "
                    "link_status = 'gone', link_reason = %s, checked_at = %s where id = %s",
                    (now, "video removed or not public", now, item_id),
                )
                counts["gone"] += 1
            else:
                params: tuple[Any, ...] = (
                    v.title,
                    v.description,
                    v.channel,
                    v.published,
                    v.duration_s,
                    v.licence,
                    now,
                    now,
                    item_id,
                )
                await conn.execute(
                    "update app.resource_items set source_title = %s, source_description = %s, "
                    "source_author = %s, source_published = %s, duration_s = %s, licence = %s, "
                    "metadata_refreshed_at = %s, link_status = 'ok', link_reason = null, "
                    "checked_at = %s where id = %s",
                    params,
                )
                counts["refreshed"] += 1
    log.info("youtube.refreshed", **counts)
    return counts
