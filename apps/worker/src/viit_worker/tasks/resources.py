"""Periodic Module 4 tasks (no AI): the YouTube 30-day metadata refresh."""

from __future__ import annotations

import procrastinate
from viit_core.logging import get_logger

from viit_worker.deps import get_deps
from viit_worker.resources.linkcheck import user_agent
from viit_worker.resources.sources import SourceError, YouTubeClient
from viit_worker.resources.youtube_refresh import refresh_youtube_metadata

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
