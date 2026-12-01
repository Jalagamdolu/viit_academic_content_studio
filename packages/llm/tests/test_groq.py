"""Groq (dev-only last rung): request shape, strict schema, TPM waits, daily limits, routing
and the guards (no PDFs, no embeddings, no non-synthetic data, never with a paid key)."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import BaseModel, Field
from viit_core.config import Settings
from viit_llm.errors import LlmError
from viit_llm.groq import GroqTransport, RoutingTransport, parse_duration, strict_schema
from viit_llm.llm import LlmClient
from viit_llm.prompts import QUESTION_TAG_V1
from viit_llm.store import InMemoryCallStore
from viit_llm.transport import FakeTransport, FilePart
from viit_schemas.llm.lecture_material import LectureMaterialV1
from viit_schemas.llm.question_tag import QuestionTagV1

MODEL = "groq:openai/gpt-oss-120b"
GOOD = {"tags": [{"index": 0, "bloom_level": "L1", "co_code": "CO1"}]}


class Small(BaseModel):
    name: str = Field(max_length=10)
    note: str | None = None


def ok(body: Any = GOOD, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": json.dumps(body)}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 30},
        },
        headers=headers or {},
    )


def groq(
    responses: list[httpx.Response], sleeps: list[float], now: list[float]
) -> tuple[GroqTransport, list[dict[str, Any]]]:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return responses.pop(0)

    async def sleep(s: float) -> None:
        sleeps.append(s)
        now[0] += s

    return (
        GroqTransport(
            "k", transport=httpx.MockTransport(handler), sleep=sleep, clock=lambda: now[0]
        ),
        sent,
    )


def call(t: Any, files: list[FilePart] | None = None) -> Any:
    return asyncio.run(
        t.generate(
            model=MODEL,
            prompt="Tag these.",
            files=files or [],
            response_schema=QuestionTagV1,
            thinking_level="minimal",
        )
    )


def test_strict_schema_requires_everything_and_keeps_field_names() -> None:
    s = strict_schema(Small)
    assert s["required"] == ["name", "note"] and s["additionalProperties"] is False
    assert "maxLength" not in json.dumps(s) and "default" not in json.dumps(s)
    lm = strict_schema(LectureMaterialV1)
    slide = lm["properties"]["slides"]["items"]
    assert "title" in slide["properties"] and "$ref" not in json.dumps(lm)  # inlined
    assert slide["required"] == ["title", "bullets", "cites"]


def test_parse_duration() -> None:
    assert parse_duration("7.66s") == pytest.approx(7.66)
    assert parse_duration("2m59.56s") == pytest.approx(179.56)
    assert parse_duration("250ms") == pytest.approx(0.25)
    assert parse_duration("2") == 2.0


def test_request_shape_and_usage() -> None:
    t, sent = groq([ok()], [], [0.0])
    result = call(t)
    body = sent[0]
    assert body["model"] == "openai/gpt-oss-120b"  # prefix stripped
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["reasoning_effort"] == "low"
    assert result.usage.input_tokens == 120 and json.loads(result.text) == GOOD


def test_waits_for_the_per_minute_token_window() -> None:
    sleeps: list[float] = []
    t, _ = groq(
        [
            ok(headers={"x-ratelimit-remaining-tokens": "50", "x-ratelimit-reset-tokens": "7.66s"}),
            ok(),
        ],
        sleeps,
        [0.0],
    )
    call(t)
    call(t)  # would not fit in 50 tokens: waits for the window instead of failing
    assert sleeps == [pytest.approx(7.66)]


def test_per_minute_429_is_waited_out_daily_429_is_a_quota_error() -> None:
    sleeps: list[float] = []
    minute = httpx.Response(
        429,
        json={"error": {"message": "Rate limit reached ... tokens per minute (TPM)"}},
        headers={"retry-after": "2"},
    )
    t, _ = groq([minute, ok()], sleeps, [0.0])
    assert json.loads(call(t).text) == GOOD and sleeps == [2.0]

    daily = httpx.Response(
        429,
        json={"error": {"message": "Rate limit reached ... tokens per day (TPD)"}},
        headers={"retry-after": "600"},
    )
    t, _ = groq([daily], [], [0.0])
    with pytest.raises(Exception) as exc:
        call(t)
    assert type(exc.value).__name__ == "DailyQuotaError"


def test_schema_violation_goes_to_the_repair_loop() -> None:
    bad = httpx.Response(
        400, json={"error": {"code": "json_validate_failed", "failed_generation": '{"tags": 5}'}}
    )
    t, _ = groq([bad], [], [0.0])
    assert call(t).text == '{"tags": 5}'


def test_text_only() -> None:
    t, sent = groq([], [], [0.0])
    with pytest.raises(Exception, match="permanent"):
        call(t, files=[FilePart(data=b"%PDF", mime_type="application/pdf")])
    assert sent == []


def client(transport: Any) -> tuple[LlmClient, InMemoryCallStore]:
    store = InMemoryCallStore()

    async def nosleep(_: float) -> None:
        return None

    return LlmClient(transport=transport, store=store, run_token_budget=10**6, sleep=nosleep), store


def test_last_rung_after_gemini_quota_logged_at_zero_cost() -> None:
    from viit_llm.errors import DailyQuotaError

    gemini = FakeTransport(
        [DailyQuotaError(429, "GenerateRequestsPerDayPerProjectPerModel-FreeTier")]
    )
    t, _ = groq([ok()], [], [0.0])
    llm, store = client(RoutingTransport(gemini, t))
    result = asyncio.run(
        llm.generate(
            QUESTION_TAG_V1,
            {"course_outcomes": "CO1: x", "questions": "[0] Define a stack."},
            QuestionTagV1,
            model="fake-model",
            chain=["fake-model", MODEL],
            workflow_id=uuid4(),
            node="t",
        )
    )
    assert result.value.tags[0].co_code == "CO1"
    last = store.rows[-1]
    assert last.model == MODEL and last.cost_usd == 0.0 and last.schema_valid


def test_never_for_pdfs_or_non_synthetic_data() -> None:
    t, sent = groq([], [], [0.0])
    llm, _ = client(RoutingTransport(None, t))
    for kwargs in (
        {"files": [FilePart(data=b"%PDF", mime_type="application/pdf")]},
        {"synthetic": False},
    ):
        with pytest.raises(LlmError) as exc:
            asyncio.run(
                llm.generate(
                    QUESTION_TAG_V1,
                    {"course_outcomes": "", "questions": ""},
                    QuestionTagV1,
                    model=MODEL,
                    chain=[MODEL],
                    workflow_id=uuid4(),
                    node="t",
                    **kwargs,
                )
            )
        assert exc.value.code == "LLM_NOT_CONFIGURED"
    assert sent == []
    with pytest.raises(LlmError):
        asyncio.run(llm.embed(["x"], model=MODEL, dim=8, workflow_id=None, node="e"))


def test_config_refuses_groq_outside_dev() -> None:
    Settings(gemini_chain_lesson_plan=("gemini-3.6-flash", MODEL))  # dev: fine
    with pytest.raises(ValueError, match="dev-only"):
        Settings(gemini_chain_lesson_plan=("gemini-3.6-flash", MODEL), gemini_key_tier="paid")
    with pytest.raises(ValueError, match="dev-only"):
        Settings(gemini_chain_co_po=(MODEL,), app_env="production")
    with pytest.raises(ValueError, match="extraction"):
        Settings(gemini_chain_extraction=("gemini-3.6-flash", MODEL))
