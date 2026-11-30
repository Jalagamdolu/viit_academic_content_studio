"""YouTube 30-day rule: stale metadata is refreshed; gone/private videos have their provider
metadata deleted (our url + confirmed_title stay); fresh items are not touched."""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
from viit_core.db import create_pool
from viit_worker.resources.sources import VideoInfo
from viit_worker.resources.youtube_refresh import refresh_youtube_metadata

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

WORKER_URL = os.environ.get(
    "TEST_WORKER_DATABASE_URL",
    "postgresql://worker_app:worker-app-local-only@127.0.0.1:54322/postgres",
)
OFFERING_A = "e0000000-0000-4000-8000-000000000001"
SYLLABUS_A = "5a000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


class FakeYouTube:
    def __init__(self, known: dict[str, VideoInfo]) -> None:
        self.known = known
        self.asked: list[list[str]] = []

    async def videos(self, video_ids: list[str]) -> dict[str, VideoInfo]:
        self.asked.append(video_ids)
        return {v: self.known[v] for v in video_ids if v in self.known}


def video(vid: str, *, public: bool = True, title: str = "New title") -> VideoInfo:
    return VideoInfo(
        video_id=vid,
        title=title,
        description="new description",
        channel="New channel",
        published=date(2025, 1, 2),
        duration_s=600,
        language="en",
        public=public,
        embeddable=True,
        licence="youtube",
    )


@pytest.fixture
def items() -> dict[str, str]:
    try:
        conn = psycopg.connect(WORKER_URL, connect_timeout=2)
    except psycopg.Error:
        if os.environ.get("REQUIRE_DB") == "1":
            pytest.fail("database not reachable")
        pytest.skip("local Supabase database not running")
    tag = uuid.uuid4().hex[:8]
    ids: dict[str, str] = {}
    with conn:
        list_id = str(uuid.uuid4())
        conn.execute(
            "insert into app.resource_lists (id, offering_id, syllabus_version_id, version) "
            "values (%s, %s, %s, (select coalesce(max(version), 0) + 1 from app.resource_lists "
            "where offering_id = %s))",
            (list_id, OFFERING_A, SYLLABUS_A, OFFERING_A),
        )
        for name, refreshed_days_ago in [
            ("fresh", 3),
            ("stale", 26),
            ("deleted", 40),
            ("private", 29),
        ]:
            vid = f"{name}-{tag}"
            row = conn.execute(
                "insert into app.resource_items (resource_list_id, source, external_id, url, type, "
                "confirmed_title, source_title, source_description, source_author, duration_s, "
                "metadata_refreshed_at, link_status) values (%s, 'youtube', %s, %s, 'video', %s, "
                "'Old title', 'old description', 'Old channel', 300, %s, 'ok') returning id",
                (
                    list_id,
                    vid,
                    f"https://www.youtube.com/watch?v={vid}",
                    f"Faculty title {name}",
                    NOW - timedelta(days=refreshed_days_ago),
                ),
            ).fetchone()
            assert row is not None
            ids[name] = str(row[0])
    ids["tag"] = tag
    return ids


def test_refresh_updates_stale_and_deletes_gone_or_private(items: dict[str, str]) -> None:
    tag = items["tag"]
    yt = FakeYouTube(
        {
            f"fresh-{tag}": video(f"fresh-{tag}"),
            f"stale-{tag}": video(f"stale-{tag}"),
            f"private-{tag}": video(f"private-{tag}", public=False),
            # deleted-<tag> is missing: the video no longer exists
        }
    )

    async def go() -> dict[str, int]:
        pool = create_pool(WORKER_URL, min_size=1, max_size=2)
        await pool.open()
        try:
            return await refresh_youtube_metadata(pool, yt, now=NOW)
        finally:
            await pool.close()

    counts = asyncio.run(go())
    assert counts["refreshed"] >= 1 and counts["gone"] >= 2
    asked = {v for batch in yt.asked for v in batch}
    assert f"fresh-{tag}" not in asked  # refreshed 3 days ago: not touched, no quota spent

    with psycopg.connect(WORKER_URL) as conn:
        rows = {
            r[0]: r[1:]
            for r in conn.execute(
                "select external_id, url, confirmed_title, source_title, source_description, "
                "source_author, duration_s, link_status::text, metadata_refreshed_at "
                "from app.resource_items where external_id like %s",
                (f"%-{tag}",),
            ).fetchall()
        }
    url, confirmed, title, desc, author, dur, status, refreshed = rows[f"stale-{tag}"]
    assert (title, desc, author, dur, status) == (
        "New title",
        "new description",
        "New channel",
        600,
        "ok",
    )
    assert refreshed == NOW and confirmed == "Faculty title stale"

    for gone in (f"deleted-{tag}", f"private-{tag}"):
        url, confirmed, title, desc, author, dur, status, refreshed = rows[gone]
        assert (title, desc, author, dur) == (None, None, None, None)  # YouTube data deleted
        assert status == "gone" and refreshed == NOW
        assert url.endswith(gone) and confirmed.startswith("Faculty title")  # our data stays

    fresh = rows[f"fresh-{tag}"]
    assert fresh[2] == "Old title" and fresh[6] == "ok"  # untouched
