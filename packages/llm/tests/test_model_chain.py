"""Model chain: per-model daily quota until the Pacific reset, 503 walks the chain."""

from __future__ import annotations

import asyncio
import random
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel
from viit_core.config import Settings
from viit_llm.errors import DailyQuotaError, LlmError, TransientTransportError
from viit_llm.llm import LlmClient, last_quota_reset, model_chain, next_quota_reset
from viit_llm.prompts import SYLLABUS_EXTRACTION_V1
from viit_llm.store import InMemoryCallStore, LlmCallRecord
from viit_llm.transport import FakeTransport, Usage

CHAIN = ["gemini-3.6-flash", "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
QUOTA = DailyQuotaError(429, "GenerateRequestsPerDayPerProjectPerModel-FreeTier")
OK = {"ok": True}


class Answer(BaseModel):
    ok: bool


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def make(
    script: list[Any], store: InMemoryCallStore | None = None, clock: Clock | None = None
) -> tuple[LlmClient, FakeTransport, InMemoryCallStore, Clock]:
    clock = clock or Clock(datetime(2026, 11, 30, 10, 0, tzinfo=UTC))  # 02:00 Pacific
    transport = FakeTransport(script=script, usage=Usage(100, 10, 5))
    store = store if store is not None else InMemoryCallStore()

    async def no_sleep(_: float) -> None:
        return None

    client = LlmClient(
        transport=transport,
        store=store,
        run_token_budget=10**6,
        sleep=no_sleep,
        rng=random.Random(1),  # noqa: S311
        today=clock,
    )
    return client, transport, store, clock


def call(client: LlmClient, chain: list[str] = CHAIN, **kw: Any) -> Any:
    return asyncio.run(
        client.generate(
            SYLLABUS_EXTRACTION_V1,
            {},
            Answer,
            model=chain[0],
            chain=chain,
            workflow_id=kw.pop("workflow_id", uuid4()),
            node="n",
            **kw,
        )
    )


def models(transport: FakeTransport) -> list[str]:
    return [c["model"] for c in transport.calls]


def test_quota_walks_the_chain_and_logs_who_answered() -> None:
    client, transport, store, _ = make([QUOTA, QUOTA, OK])
    assert call(client).value.ok
    assert models(transport) == CHAIN[:3]
    assert [(r.model, r.error_code) for r in store.rows] == [
        ("gemini-3.6-flash", "LLM_QUOTA_EXHAUSTED"),
        ("gemini-3.8-flash", "LLM_QUOTA_EXHAUSTED"),
        ("gemini-3.5-flash-lite", None),
    ]
    assert store.rows[-1].requested_model == "gemini-3.6-flash"
    assert store.rows[-1].cost_usd > 0  # Flash-Lite has a price


def test_an_exhausted_model_is_skipped_by_later_calls_until_the_reset() -> None:
    client, transport, _, clock = make([QUOTA, OK, OK, OK])
    call(client)  # 3.6 out of quota -> 3.8 answers
    call(client)
    assert models(transport) == ["gemini-3.6-flash", "gemini-3.8-flash", "gemini-3.8-flash"]
    assert client.exhausted_models() == {"gemini-3.6-flash"}
    clock.now = next_quota_reset(clock.now) + timedelta(seconds=1)  # midnight Pacific passed
    call(client)
    assert models(transport)[-1] == "gemini-3.6-flash"
    assert client.exhausted_models() == set()


def test_exhaustion_is_read_back_from_ops_llm_calls() -> None:
    """Another process (or a restart) already used up 3.6 today: no request is spent on it."""
    now = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    store = InMemoryCallStore()

    def quota_row(model: str, at: datetime) -> LlmCallRecord:
        return LlmCallRecord(
            workflow_id=None,
            node="n",
            item_key="",
            attempt=1,
            model=model,
            prompt_name="p",
            prompt_version="v1",
            error_code="LLM_QUOTA_EXHAUSTED",
            created_at=at,
        )

    store.rows.append(quota_row("gemini-3.6-flash", now - timedelta(hours=1)))
    store.rows.append(quota_row("gemini-3.8-flash", now - timedelta(days=1)))  # before reset
    client, transport, _, _ = make([OK], store=store, clock=Clock(now))
    call(client)
    assert models(transport) == ["gemini-3.8-flash"]


def test_whole_chain_exhausted_sends_nothing() -> None:
    client, transport, store, _ = make([QUOTA, QUOTA, QUOTA, QUOTA])
    with pytest.raises(LlmError) as exc:
        call(client)
    assert exc.value.code == "LLM_QUOTA_EXHAUSTED"
    assert models(transport) == CHAIN  # one request per model, no retries
    rows = len(store.rows)
    seen: list[str] = []
    with pytest.raises(LlmError) as again:
        call(client, on_daily_quota=lambda: seen.append("parked"))
    assert again.value.code == "LLM_QUOTA_EXHAUSTED" and seen == ["parked"]
    assert len(transport.calls) == 4 and len(store.rows) == rows  # nothing sent or logged


def test_overload_walks_the_chain_after_quick_retries() -> None:
    busy = TransientTransportError(503)
    client, transport, store, _ = make([busy, busy, busy, busy, busy, busy, OK])
    assert call(client).value.ok
    assert models(transport) == ["gemini-3.6-flash"] * 3 + ["gemini-3.8-flash"] * 3 + [
        "gemini-3.5-flash-lite"
    ]
    assert store.rows[-1].model == "gemini-3.5-flash-lite"
    assert client.exhausted_models() == set()  # overload is not a quota


def test_overload_then_quota_then_answer() -> None:
    busy = TransientTransportError(503)
    client, transport, _, _ = make([busy, busy, busy, QUOTA, OK])
    assert call(client).value.ok
    assert models(transport) == ["gemini-3.6-flash"] * 3 + [
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
    ]
    assert client.exhausted_models() == {"gemini-3.8-flash"}


def test_quota_reset_is_midnight_pacific_including_dst() -> None:
    winter = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)  # 02:00 PST
    assert last_quota_reset(winter) == datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    assert next_quota_reset(winter) == datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    summer = datetime(2026, 7, 1, 6, 30, tzinfo=UTC)  # 23:30 PDT on 30 June
    assert last_quota_reset(summer) == datetime(2026, 6, 30, 7, 0, tzinfo=UTC)
    assert next_quota_reset(summer) == datetime(2026, 7, 1, 7, 0, tzinfo=UTC)


def test_chain_from_settings() -> None:
    s = Settings(gemini_chain_lesson_plan=tuple(CHAIN))
    task = s.llm_task("lesson_plan")
    assert task.chain == CHAIN and task.model == CHAIN[0] and task.fallback == CHAIN[1]
    default = Settings().llm_task("extraction")  # no chain set: model + fallback
    assert default.chain == ["gemini-3.8-flash", "gemini-3.6-flash"]
    assert model_chain("a", "a", None) == ["a"]  # de-duplicated
