"""Fallback model on overload, thinking levels, and busy/ok events."""

from __future__ import annotations

import asyncio
import random
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel
from viit_llm.errors import (
    LLM_UNAVAILABLE,
    DailyQuotaError,
    LlmError,
    TransientTransportError,
)
from viit_llm.llm import LlmClient
from viit_llm.models import resolve_thinking_level
from viit_llm.prompts import SYLLABUS_EXTRACTION_V1
from viit_llm.store import InMemoryCallStore
from viit_llm.transport import FakeTransport, Usage, daily_quota_id

OVERLOADED = TransientTransportError(503)


class Answer(BaseModel):
    ok: bool


def client_with(script: list[Any]) -> tuple[LlmClient, FakeTransport, InMemoryCallStore, list[str]]:
    transport = FakeTransport(script=script, usage=Usage(100, 10, 5))
    store = InMemoryCallStore()
    events: list[str] = []

    async def no_sleep(_: float) -> None:
        return None

    client = LlmClient(
        transport=transport,
        store=store,
        run_token_budget=100_000,
        sleep=no_sleep,
        rng=random.Random(1),  # noqa: S311
        today=lambda: datetime(2026, 11, 28, tzinfo=UTC),
    )
    return client, transport, store, events


def run(client: LlmClient, events: list[str], **kw: Any) -> Any:
    async def hook(event: str) -> None:
        events.append(event)

    return asyncio.run(
        client.generate(
            SYLLABUS_EXTRACTION_V1,
            {},
            Answer,
            model="gemini-3.8-flash",
            fallback_model=kw.pop("fallback", "gemini-3.6-flash"),
            thinking_level=kw.pop("thinking", "low"),
            workflow_id=uuid4(),
            node="n",
            on_event=hook,
            **kw,
        )
    )


def test_overloaded_primary_switches_to_fallback_after_two_quick_retries() -> None:
    client, transport, store, events = client_with(
        [OVERLOADED, OVERLOADED, OVERLOADED, {"ok": True}]
    )
    result = run(client, events)
    assert result.value.ok
    assert [c["model"] for c in transport.calls] == [
        "gemini-3.8-flash",
        "gemini-3.8-flash",
        "gemini-3.8-flash",
        "gemini-3.6-flash",
    ]
    [row] = store.rows
    assert row.model == "gemini-3.6-flash"  # who actually answered
    assert row.requested_model == "gemini-3.8-flash"
    assert row.retry_count == 3
    assert row.cost_usd > 0  # priced on the model that answered
    assert events == ["llm_busy", "llm_ok"]


def test_no_fallback_when_primary_recovers() -> None:
    client, transport, store, events = client_with([OVERLOADED, {"ok": True}])
    run(client, events)
    assert [c["model"] for c in transport.calls] == ["gemini-3.8-flash"] * 2
    assert store.rows[0].model == "gemini-3.8-flash"


def test_rate_limits_do_not_trigger_fallback() -> None:
    limited = TransientTransportError(429, retry_after_s=1)
    client, transport, _, events = client_with([limited, limited, limited, {"ok": True}])
    run(client, events)
    assert {c["model"] for c in transport.calls} == {"gemini-3.8-flash"}


def test_fallback_overloaded_too_eventually_fails_transiently() -> None:
    client, transport, store, events = client_with([OVERLOADED] * 7)
    with pytest.raises(LlmError) as exc:
        run(client, events)
    assert exc.value.code == LLM_UNAVAILABLE and exc.value.transient
    assert [c["model"] for c in transport.calls] == ["gemini-3.8-flash"] * 3 + [
        "gemini-3.6-flash"
    ] * 4
    assert store.rows[-1].model == "gemini-3.6-flash"
    assert events == ["llm_busy"]


def test_without_fallback_the_old_behaviour_holds() -> None:
    client, transport, _, events = client_with([OVERLOADED] * 4)
    with pytest.raises(LlmError):
        run(client, events, fallback=None)
    assert len(transport.calls) == 4


def test_thinking_level_is_sent_and_mapped_per_model() -> None:
    client, transport, store, events = client_with([OVERLOADED] * 3 + [{"ok": True}])
    run(client, events, thinking="minimal")
    # 3.8 has no "minimal": mapped to "low"; 3.6 supports "minimal"
    assert [c["thinking"] for c in transport.calls] == ["low", "low", "low", "minimal"]
    assert store.rows[0].thinking_level == "minimal"


@pytest.mark.parametrize(
    ("model", "level", "sent"),
    [
        ("gemini-3.8-flash", "minimal", "low"),
        ("gemini-3.8-flash", "medium", "medium"),
        ("gemini-3.6-flash", "minimal", "minimal"),
        ("unknown-model", "high", "high"),
        ("gemini-3.8-flash", None, None),
        ("gemini-3.8-flash", "", None),
    ],
)
def test_resolve_thinking_level(model: str, level: str | None, sent: str | None) -> None:
    assert resolve_thinking_level(model, level) == sent


def test_unknown_thinking_level_is_an_error() -> None:
    with pytest.raises(ValueError):
        resolve_thinking_level("gemini-3.8-flash", "extreme")


def test_daily_quota_moves_to_the_next_model_without_retrying() -> None:
    client, transport, store, events = client_with(
        [DailyQuotaError(429, "PerDay-FreeTier"), {"ok": True}]
    )
    result = run(client, events)
    assert result.value.ok
    assert [c["model"] for c in transport.calls] == ["gemini-3.8-flash", "gemini-3.6-flash"]
    assert [(r.model, r.error_code) for r in store.rows] == [
        ("gemini-3.8-flash", "LLM_QUOTA_EXHAUSTED"),  # the failed request is logged
        ("gemini-3.6-flash", None),  # the model that answered
    ]
    assert store.rows[-1].requested_model == "gemini-3.8-flash"


def test_every_model_out_of_quota_parks() -> None:
    client, transport, store, events = client_with(
        [DailyQuotaError(429, "PerDay-FreeTier"), DailyQuotaError(429, "PerDay-FreeTier")]
    )
    with pytest.raises(LlmError) as exc:
        run(client, events)
    assert exc.value.code == "LLM_QUOTA_EXHAUSTED" and not exc.value.transient
    assert [c["model"] for c in transport.calls] == ["gemini-3.8-flash", "gemini-3.6-flash"]
    assert [r.error_code for r in store.rows] == ["LLM_QUOTA_EXHAUSTED"] * 2


def test_ordinary_rate_limit_is_still_retried() -> None:
    limited = TransientTransportError(429, retry_after_s=8339)  # long hint but not a daily quota
    client, transport, _, events = client_with([limited, {"ok": True}])
    run(client, events)
    assert [c["model"] for c in transport.calls] == ["gemini-3.8-flash"] * 2


def test_daily_quota_is_recognised_in_the_error_body() -> None:
    body = {
        "error": {
            "code": 429,
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [
                        {
                            "quotaMetric": "generate_content_free_tier_requests",
                            "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                        }
                    ],
                },
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "8339s"},
            ],
        }
    }
    assert daily_quota_id(body) == "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
    per_minute = {
        "error": {
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [{"quotaId": "GenerateRequestsPerMinutePerProject"}],
                }
            ]
        }
    }
    assert daily_quota_id(per_minute) is None
    assert daily_quota_id("nope") is None


def test_concurrency_is_capped() -> None:
    in_flight = 0
    peak = 0

    class Slow:
        async def generate(self, **_: Any) -> Any:
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1
            from viit_llm.transport import TransportResult

            return TransportResult(text='{"ok": true}', usage=Usage(1, 1, 0))

    client = LlmClient(
        transport=Slow(), store=InMemoryCallStore(), run_token_budget=10**6, max_concurrency=2
    )

    async def many() -> None:
        await asyncio.gather(
            *(
                client.generate(
                    SYLLABUS_EXTRACTION_V1,
                    {},
                    Answer,
                    model="fake-model",
                    workflow_id=uuid4(),
                    node="n",
                )
                for _ in range(6)
            )
        )

    asyncio.run(many())
    assert peak == 2


def test_daily_quota_callback_runs_when_the_chain_is_used_up() -> None:
    client, _, store, events = client_with(
        [DailyQuotaError(429, "PerDay-FreeTier"), DailyQuotaError(429, "PerDay-FreeTier")]
    )
    seen: list[int] = []
    with pytest.raises(LlmError):
        run(client, events, on_daily_quota=lambda: seen.append(len(store.rows)))
    # once, for the last model, synchronously before its llm_calls row is written
    assert seen == [1]
    assert store.rows[-1].error_code == "LLM_QUOTA_EXHAUSTED"
