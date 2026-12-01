"""Quota probe on the real ops.llm_calls: two workers (two pools) race for the same probe and
exactly one wins; a successful call after the quota error unblocks the model for everyone."""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from viit_core.db import create_pool
from viit_llm.store import LlmCallRecord, PostgresCallStore

WORKER_URL = os.environ.get(
    "TEST_WORKER_DATABASE_URL",
    "postgresql://worker_app:worker-app-local-only@127.0.0.1:54322/postgres",
)
EVERY = timedelta(minutes=60)

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pytest.fixture(scope="module")
def db() -> None:
    try:
        psycopg.connect(WORKER_URL, connect_timeout=2).close()
    except psycopg.Error:
        if os.environ.get("REQUIRE_DB") == "1":
            pytest.fail("database not reachable")
        pytest.skip("local Supabase database not running")


def row(model: str, at: datetime, *, error: str | None, ok: bool = False) -> LlmCallRecord:
    return LlmCallRecord(
        workflow_id=None, node="n", item_key="", attempt=1, model=model, prompt_name="p",
        prompt_version="v1", error_code=error, schema_valid=ok, created_at=at,
    )  # fmt: skip


def test_two_workers_one_probe_and_success_unblocks(db: None) -> None:
    model = f"probe-test-{uuid.uuid4().hex[:8]}"  # unique per run: the test DB is shared
    blocked_at = datetime.now(UTC) - timedelta(minutes=61)

    async def go() -> tuple[list[bool], bool, set[str], set[str]]:
        pools = [create_pool(WORKER_URL, min_size=1, max_size=2) for _ in range(2)]
        for p in pools:
            await p.open()
        try:
            a, b = (PostgresCallStore(p) for p in pools)
            await a.record(row(model, blocked_at, error="LLM_QUOTA_EXHAUSTED"))
            since = blocked_at - timedelta(hours=1)
            before = await a.quota_exhausted_models(since, datetime.now(UTC))
            now = datetime.now(UTC)
            claims = await asyncio.gather(*(s.claim_probe(model, now, EVERY) for s in (a, b, a, b)))
            again = await b.claim_probe(model, now + timedelta(minutes=5), EVERY)
            await b.record(row(model, now + timedelta(seconds=1), error=None, ok=True))
            after = await a.quota_exhausted_models(since, now + timedelta(seconds=2))
            return list(claims), again, before, after
        finally:
            for p in pools:
                await p.close()

    claims, again, before, after = asyncio.run(go())
    assert model in before
    assert claims.count(True) == 1  # four simultaneous claims, one probe
    assert again is False  # the next probe waits a full hour
    assert model not in after  # the probe's success unblocks it for every worker
