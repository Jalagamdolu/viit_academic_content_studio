"""LlmClient behaviour with a fake transport and an in-memory call store (no network)."""

from __future__ import annotations

import asyncio
import random
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel
from viit_llm.errors import (
    LLM_BUDGET_EXCEEDED,
    LLM_INVALID_JSON,
    LLM_REQUEST_REJECTED,
    LLM_UNAVAILABLE,
    LlmError,
    PermanentTransportError,
    TransientTransportError,
)
from viit_llm.llm import LlmClient
from viit_llm.pricing import cost_usd
from viit_llm.prompts import SYLLABUS_EXTRACTION_V1
from viit_llm.store import InMemoryCallStore, LlmCallRecord
from viit_llm.transport import FakeTransport, FilePart, Usage, retry_after_from_details


class Answer(BaseModel):
    units: list[str]
    total: int | None = None


VALID = {"units": ["Arrays", "Lists"], "total": 10}


def make(
    script: list[Any], **kw: Any
) -> tuple[LlmClient, FakeTransport, InMemoryCallStore, list[float]]:
    transport = FakeTransport(script=script, usage=Usage(1000, 200, 50))
    store = InMemoryCallStore()
    sleeps: list[float] = []

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)

    client = LlmClient(
        transport=transport,
        store=store,
        run_token_budget=kw.pop("budget", 100_000),
        sleep=fake_sleep,
        rng=random.Random(0),  # noqa: S311
        today=lambda: datetime(2026, 11, 27, tzinfo=UTC),
        **kw,
    )
    return client, transport, store, sleeps


def run(client: LlmClient, **kw: Any) -> Any:
    args: dict[str, Any] = {
        "model": "fake-model",
        "workflow_id": kw.pop("workflow_id", uuid4()),
        "node": "extract",
        "item_key": "doc-1",
    }
    args.update(kw)
    return asyncio.run(client.generate(SYLLABUS_EXTRACTION_V1, {}, Answer, **args))


def test_valid_response_is_validated_and_logged() -> None:
    client, transport, store, _ = make([VALID])
    result = run(client, files=[FilePart(b"%PDF-", "application/pdf")])
    assert result.value == Answer.model_validate(VALID)
    assert not result.reused
    assert transport.calls[0]["files"] == 1
    [row] = store.rows
    assert (row.prompt_name, row.prompt_version, row.model) == (
        "syllabus_extraction",
        "v1",
        "fake-model",
    )
    assert (row.input_tokens, row.output_tokens, row.thinking_tokens) == (1000, 200, 50)
    assert row.schema_valid and row.error_code is None
    assert row.cost_usd == pytest.approx((1000 * 1.0 + 250 * 2.0) / 1_000_000)
    assert row.response == VALID


def test_invalid_output_is_reasked_once_with_errors() -> None:
    client, transport, store, _ = make(['{"units": "not a list"}', VALID])
    assert run(client).value.units == ["Arrays", "Lists"]
    assert len(transport.calls) == 2
    assert "did not match the required JSON schema" in transport.calls[1]["prompt"]
    assert "- units: Input should be a valid" in transport.calls[1]["prompt"]
    assert [r.schema_valid for r in store.rows] == [False, True]
    assert store.rows[0].error_code == LLM_INVALID_JSON


def test_invalid_twice_fails_with_llm_invalid_json() -> None:
    client, _, store, _ = make(["not json at all", '{"units": 3}'])
    with pytest.raises(LlmError) as exc:
        run(client)
    assert exc.value.code == LLM_INVALID_JSON
    assert not exc.value.transient
    assert [r.error_code for r in store.rows] == [LLM_INVALID_JSON, LLM_INVALID_JSON]


def test_reask_does_not_leak_input_values() -> None:
    client, transport, _, _ = make(['{"units": ["SECRET TEXT", 5]}', VALID])
    run(client)
    assert "SECRET TEXT" not in transport.calls[1]["prompt"]


def test_transient_errors_retry_with_backoff_then_succeed() -> None:
    client, transport, store, sleeps = make(
        [TransientTransportError(503), TransientTransportError(None), VALID]
    )
    assert run(client).value.total == 10
    assert len(transport.calls) == 3
    assert len(sleeps) == 2
    assert 0 <= sleeps[0] <= 1 and 0 <= sleeps[1] <= 2  # full jitter under 1s, 2s ceilings
    assert store.rows[-1].retry_count == 2


def test_retry_hint_is_honoured() -> None:
    client, _, _, sleeps = make([TransientTransportError(429, retry_after_s=7), VALID])
    run(client)
    assert 7 <= sleeps[0] <= 8


def test_gives_up_after_four_attempts() -> None:
    client, transport, store, sleeps = make([TransientTransportError(500)] * 4)
    with pytest.raises(LlmError) as exc:
        run(client)
    assert exc.value.code == LLM_UNAVAILABLE
    assert exc.value.transient  # the job may retry later
    assert len(transport.calls) == 4 and len(sleeps) == 3
    assert store.rows[-1].error_code == LLM_UNAVAILABLE


def test_permanent_errors_are_not_retried() -> None:
    client, transport, store, sleeps = make([PermanentTransportError(400)])
    with pytest.raises(LlmError) as exc:
        run(client)
    assert exc.value.code == LLM_REQUEST_REJECTED
    assert len(transport.calls) == 1 and sleeps == []
    assert store.rows[-1].error_code == LLM_REQUEST_REJECTED


def test_budget_exceeded_stops_before_calling() -> None:
    wf = uuid4()
    client, transport, store, _ = make([VALID, VALID], budget=1500)
    run(client, workflow_id=wf, item_key="a")  # uses 1250 tokens
    run(client, workflow_id=wf, item_key="b")  # 1250 < 1500: allowed, now 2500
    with pytest.raises(LlmError) as exc:
        run(client, workflow_id=wf, item_key="c")
    assert exc.value.code == LLM_BUDGET_EXCEEDED
    assert len(transport.calls) == 2
    assert store.rows[-1].error_code == LLM_BUDGET_EXCEEDED


def test_budget_is_per_workflow() -> None:
    client, _, _, _ = make([VALID, VALID], budget=1500)
    run(client, workflow_id=uuid4())
    run(client, workflow_id=uuid4())


def test_reuse_cache_skips_the_second_call() -> None:
    wf = uuid4()
    client, transport, store, _ = make([VALID])
    first = run(client, workflow_id=wf)
    again = run(client, workflow_id=wf)  # e.g. the job crashed after the call and restarted
    assert again.reused and again.value == first.value and again.call_id == first.call_id
    assert len(transport.calls) == 1 and len(store.rows) == 1


def test_reuse_is_keyed_by_attempt_and_item() -> None:
    wf = uuid4()
    client, transport, _, _ = make([VALID, VALID, VALID])
    run(client, workflow_id=wf, attempt=1)
    run(client, workflow_id=wf, attempt=2)
    run(client, workflow_id=wf, item_key="other")
    assert len(transport.calls) == 3


def test_sealed_calls_store_no_text_and_are_never_reused() -> None:
    wf = uuid4()
    client, transport, store, _ = make([VALID, VALID])
    run(client, workflow_id=wf, sealed=True)
    run(client, workflow_id=wf, sealed=True)
    assert len(transport.calls) == 2
    assert all(r.sealed and r.response is None for r in store.rows)


def test_in_memory_store_strips_sealed_responses() -> None:
    store = InMemoryCallStore()
    rec = LlmCallRecord(None, "n", "", 1, "m", "p", "v1", sealed=True, response={"x": 1})
    asyncio.run(store.record(rec))
    assert store.rows[0].response is None


def test_not_configured() -> None:
    client = LlmClient(transport=None, store=InMemoryCallStore(), run_token_budget=10)
    with pytest.raises(LlmError) as exc:
        run(client)
    assert exc.value.code == "LLM_NOT_CONFIGURED"


def test_cost_table_has_dated_prices() -> None:
    before = cost_usd(
        "gemini-3.8-flash",
        input_tokens=1_000_000,
        output_tokens=0,
        thinking_tokens=0,
        on=datetime(2026, 12, 31).date(),
    )
    after = cost_usd(
        "gemini-3.8-flash",
        input_tokens=1_000_000,
        output_tokens=0,
        thinking_tokens=0,
        on=datetime(2027, 1, 1).date(),
    )
    assert (before, after) == (0.75, 1.5)
    assert (
        cost_usd(
            "gemini-3.8-flash",
            input_tokens=0,
            output_tokens=500_000,
            thinking_tokens=500_000,
            on=datetime(2026, 11, 27).date(),
        )
        == 3.75
    )


def test_unknown_model_has_no_price() -> None:
    with pytest.raises(LlmError):
        cost_usd(
            "gemini-unknown",
            input_tokens=1,
            output_tokens=1,
            thinking_tokens=0,
            on=datetime(2026, 1, 1).date(),
        )


def test_retry_after_parsing() -> None:
    body = {
        "error": {
            "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "12s"}]
        }
    }
    assert retry_after_from_details(body) == 12.0
    assert retry_after_from_details({"error": {"details": []}}) is None
    assert retry_after_from_details("nope") is None


def test_go_ahead_false_sends_and_records_nothing() -> None:
    client, transport, store, _ = make([VALID])
    with pytest.raises(LlmError) as err:
        run(client, go_ahead=lambda: False)
    assert err.value.code == "LLM_SKIPPED"
    assert transport.calls == [] and store.rows == []  # not sent, so not logged or billed
    assert run(client, go_ahead=lambda: True).value.units == ["Arrays", "Lists"]


def test_dropped_connections_are_transient() -> None:
    import httpx
    from viit_llm.transport import _is_timeout

    assert _is_timeout(httpx.ReadError("connection reset"))
    assert _is_timeout(httpx.ConnectError("refused"))
    assert _is_timeout(ConnectionResetError())
    assert not _is_timeout(ValueError("bad"))
