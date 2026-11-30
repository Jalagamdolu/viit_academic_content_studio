"""The single Gemini wrapper. Every AI call in the system goes through `LlmClient.generate`.

What it guarantees
- Structured output: the Pydantic model is sent as the SDK response schema, then the reply
  is validated with Pydantic. Invalid output is re-asked once with the validation errors
  (field paths and messages only); a second failure raises LLM_INVALID_JSON.
- Transport retries: only on 429 / 5xx / timeouts, exponential backoff with full jitter,
  honouring the server's retry hint, at most `max_attempts` (4) attempts per model.
- Fallback: on 503 (overloaded) the primary gets 2 quick retries, then the call
  switches to the task's fallback model. ops.llm_calls records which model answered.
- Quota guard: a daily-quota 429 is neither retried nor sent to the fallback; it raises
  LLM_QUOTA_EXHAUSTED at once and the job is parked as needs_attention.
- Thinking: a per-task `thinking_level`, mapped to what each model supports.
- Per-run token budget: checked before every call against ops.llm_calls for the workflow;
  exceeding it raises LLM_BUDGET_EXCEEDED.
- Reuse cache: a valid stored response for (workflow_id, node, item_key, attempt) is reused,
  so a job that crashed after the call does not pay for it twice.
- Logging (rule 6): one ops.llm_calls row per call with model, prompt name and version,
  tokens, latency, cost, validity, error code, retries, sealed.
- Sealed calls (exam lane): no prompt or response text is logged or stored, and the
  reuse cache is not used. Logs never contain document text in any mode.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ValidationError
from viit_core.logging import get_logger

from viit_llm.errors import (
    LLM_BUDGET_EXCEEDED,
    LLM_INVALID_JSON,
    LLM_NOT_CONFIGURED,
    LLM_QUOTA_EXHAUSTED,
    LLM_REQUEST_REJECTED,
    LLM_SKIPPED,
    LLM_UNAVAILABLE,
    DailyQuotaError,
    LlmError,
    PermanentTransportError,
    TransientTransportError,
)
from viit_llm.models import resolve_thinking_level
from viit_llm.pricing import cost_usd
from viit_llm.prompts import PromptRef
from viit_llm.store import CallStore, LlmCallRecord
from viit_llm.transport import FilePart, Transport, TransportResult

log = get_logger("viit_llm")

MAX_ATTEMPTS = 4
BACKOFF_BASE_S = 1.0
BACKOFF_CAP_S = 30.0
RETRY_HINT_CAP_S = 60.0
QUICK_RETRIES = 2  # quick retries on an overloaded primary before using the fallback
QUICK_RETRY_CAP_S = 1.0
DEFAULT_MAX_CONCURRENCY = 2

EventHook = Callable[[str], Awaitable[None]]


@dataclass(frozen=True)
class LlmResult[T: BaseModel]:
    value: T
    call_id: int  # ops.llm_calls.id of the call that produced (or originally produced) it
    reused: bool = False


def _validation_summary(exc: ValidationError, limit: int = 10) -> str:
    """Field paths and messages only (no input values, so no document text)."""
    lines = []
    for err in exc.errors(include_input=False, include_url=False)[:limit]:
        loc = ".".join(str(p) for p in err["loc"]) or "(root)"
        lines.append(f"- {loc}: {err['msg']}")
    return "\n".join(lines)


def _repair_prompt(prompt: str, summary: str) -> str:
    return (
        f"{prompt}\n\nYour previous reply did not match the required JSON schema:\n{summary}\n"
        "Reply again with JSON that matches the schema exactly. Use null for anything that "
        "is not in the document."
    )


class LlmClient:
    def __init__(
        self,
        *,
        transport: Transport | None,
        store: CallStore,
        run_token_budget: int,
        max_attempts: int = MAX_ATTEMPTS,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
        today: Callable[[], datetime] = lambda: datetime.now(UTC),
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    ) -> None:
        self._transport = transport
        self._store = store
        self._budget = run_token_budget
        self._max_attempts = max_attempts
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not security
        self._today = today
        # At most this many Gemini requests in flight per process (eases rate limits when
        # a workflow fans out one call per unit).
        self._slots = asyncio.Semaphore(max(1, max_concurrency))

    async def generate[T: BaseModel](
        self,
        prompt_ref: PromptRef,
        inputs: Mapping[str, str],
        response_schema: type[T],
        *,
        model: str,
        workflow_id: UUID,
        node: str,
        item_key: str = "",
        attempt: int = 1,
        sealed: bool = False,
        files: Sequence[FilePart] | None = None,
        fallback_model: str | None = None,
        thinking_level: str | None = None,
        on_event: EventHook | None = None,
        go_ahead: Callable[[], bool] | None = None,
        on_daily_quota: Callable[[], None] | None = None,
    ) -> LlmResult[T]:
        """Return a validated `response_schema` instance or raise LlmError.

        `fallback_model`: used for this call when `model` is overloaded (503) after
        QUICK_RETRIES quick retries. `thinking_level` is mapped to the nearest level each
        model supports. `on_event("llm_busy" | "llm_ok")` lets the caller show status.
        `go_ahead()` is checked once a concurrency slot is free, right before each request;
        False raises LlmError(LLM_SKIPPED) without sending anything. `on_daily_quota()` runs
        synchronously the moment a daily-quota error comes back, before the next queued call
        can check `go_ahead`.
        """
        ctx = {
            "workflow_id": str(workflow_id),
            "node": node,
            "prompt": prompt_ref.name,
            "prompt_version": prompt_ref.version,
            "model": model,
            "sealed": sealed,
        }
        if not sealed:
            cached = await self._store.find_reusable(workflow_id, node, item_key, attempt)
            if cached is not None:
                try:
                    value = response_schema.model_validate(cached.response)
                except ValidationError:
                    value = None
                if value is not None:
                    log.info("llm.reused", call_id=cached.id, **ctx)
                    return LlmResult(value=value, call_id=cached.id, reused=True)

        if self._transport is None or not model:
            raise LlmError(LLM_NOT_CONFIGURED, "no Gemini API key or model configured")

        prompt = prompt_ref.render(inputs)
        files = list(files or [])

        def base_record(answered_by: str = model, **kw: Any) -> LlmCallRecord:
            return LlmCallRecord(
                workflow_id=workflow_id,
                node=node,
                item_key=item_key,
                attempt=attempt,
                model=answered_by,
                requested_model=model,
                prompt_name=prompt_ref.name,
                prompt_version=prompt_ref.version,
                sealed=sealed,
                thinking_level=resolve_thinking_level(answered_by, thinking_level),
                **kw,
            )

        last_summary: str | None = None
        for ask in (1, 2):  # first ask, then at most one re-ask on invalid output
            used = await self._store.tokens_used(workflow_id)
            if used >= self._budget:
                await self._store.record(base_record(error_code=LLM_BUDGET_EXCEEDED))
                log.warning("llm.budget_exceeded", used=used, budget=self._budget, **ctx)
                raise LlmError(LLM_BUDGET_EXCEEDED, f"{used} of {self._budget} tokens used")

            text = prompt if last_summary is None else _repair_prompt(prompt, last_summary)
            started = time.perf_counter()
            result, retries, answered_by = await self._call_with_retries(
                model=model,
                fallback_model=fallback_model,
                thinking_level=thinking_level,
                prompt=text,
                files=files,
                schema=response_schema,
                record=base_record,
                ctx=ctx,
                on_event=on_event,
                go_ahead=go_ahead,
                on_daily_quota=on_daily_quota,
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            u = result.usage
            cost = cost_usd(
                answered_by,
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                thinking_tokens=u.thinking_tokens,
                on=self._today().date(),
            )
            usage: dict[str, Any] = {
                "input_tokens": u.input_tokens,
                "output_tokens": u.output_tokens,
                "thinking_tokens": u.thinking_tokens,
                "latency_ms": latency_ms,
                "cost_usd": cost,
                "retry_count": retries,
            }
            try:
                value = response_schema.model_validate_json(result.text)
            except ValidationError as exc:
                last_summary = _validation_summary(exc)
                await self._store.record(
                    base_record(
                        answered_by, schema_valid=False, error_code=LLM_INVALID_JSON, **usage
                    )
                )
                log.warning(
                    "llm.invalid_output",
                    ask=ask,
                    errors=len(exc.errors()),
                    answered_by=answered_by,
                    **ctx,
                )
                continue
            call_id = await self._store.record(
                base_record(
                    answered_by,
                    schema_valid=True,
                    response=None if sealed else value.model_dump(mode="json"),
                    **usage,
                )
            )
            log.info(
                "llm.call",
                call_id=call_id,
                ask=ask,
                answered_by=answered_by,
                thinking_level=thinking_level,
                valid=True,
                **usage,
                **ctx,
            )
            return LlmResult(value=value, call_id=call_id)

        raise LlmError(LLM_INVALID_JSON, "the model returned invalid output twice")

    async def _call_with_retries(
        self,
        *,
        model: str,
        fallback_model: str | None,
        thinking_level: str | None,
        prompt: str,
        files: Sequence[FilePart],
        schema: type[BaseModel],
        record: Callable[..., LlmCallRecord],
        ctx: dict[str, Any],
        on_event: EventHook | None,
        go_ahead: Callable[[], bool] | None = None,
        on_daily_quota: Callable[[], None] | None = None,
    ) -> tuple[TransportResult, int, str]:
        """Call the transport with retries; returns (result, retries, model that answered).

        - 503 (overloaded) on the primary with a fallback configured: QUICK_RETRIES quick
          retries (sub-second), then switch to the fallback for the rest of this call.
        - Other transient errors (429, 5xx, timeouts): exponential backoff with jitter,
          honouring retry hints, at most `max_attempts` attempts on the current model.
        """
        if self._transport is None:  # pragma: no cover - checked in generate()
            raise LlmError(LLM_NOT_CONFIGURED)
        current = model
        attempts_on_current = 0
        retries = 0
        busy = False
        while True:
            attempts_on_current += 1
            try:
                async with self._slots:
                    if go_ahead is not None and not go_ahead():
                        log.info("llm.skipped", **ctx)
                        raise LlmError(LLM_SKIPPED, "not sent: the caller stopped further calls")
                    result = await self._transport.generate(
                        model=current,
                        prompt=prompt,
                        files=files,
                        response_schema=schema,
                        thinking_level=resolve_thinking_level(current, thinking_level),
                    )
                if busy and on_event is not None:
                    await on_event("llm_ok")
                return result, retries, current
            except TransientTransportError as exc:
                retries += 1
                if not busy and on_event is not None:
                    await on_event("llm_busy")
                busy = True
                can_fall_back = bool(
                    exc.status == 503
                    and fallback_model
                    and current == model
                    and fallback_model != model
                )
                if can_fall_back and attempts_on_current > QUICK_RETRIES:
                    log.warning("llm.fallback", from_model=current, to_model=fallback_model, **ctx)
                    current, attempts_on_current = str(fallback_model), 0
                    continue
                if not can_fall_back and attempts_on_current >= self._max_attempts:
                    await self._store.record(
                        record(current, error_code=LLM_UNAVAILABLE, retry_count=retries - 1)
                    )
                    log.warning("llm.unavailable", status=exc.status, answered_by=current, **ctx)
                    raise LlmError(
                        LLM_UNAVAILABLE, f"status {exc.status}", transient=True
                    ) from None
                delay = (
                    self._rng.uniform(0, QUICK_RETRY_CAP_S)
                    if can_fall_back
                    else self._backoff(attempts_on_current, exc.retry_after_s)
                )
                log.info(
                    "llm.retry",
                    status=exc.status,
                    model_tried=current,
                    attempt=attempts_on_current,
                    delay_s=round(delay, 2),
                    **ctx,
                )
                await self._sleep(delay)
            except DailyQuotaError as exc:
                # Quota guard: a used-up daily quota is not retried and does not fall back
                # (both would only burn requests); the caller parks the job.
                if on_daily_quota is not None:
                    on_daily_quota()  # before any await: queued calls must see it first
                await self._store.record(
                    record(current, error_code=LLM_QUOTA_EXHAUSTED, retry_count=retries)
                )
                log.warning("llm.quota_exhausted", quota=exc.quota_id, model_tried=current, **ctx)
                raise LlmError(LLM_QUOTA_EXHAUSTED, exc.quota_id, transient=False) from None
            except PermanentTransportError as exc:
                await self._store.record(
                    record(current, error_code=LLM_REQUEST_REJECTED, retry_count=retries)
                )
                log.warning("llm.rejected", status=exc.status, **ctx)
                raise LlmError(LLM_REQUEST_REJECTED, f"status {exc.status}") from None

    def _backoff(self, attempt: int, retry_after_s: float | None) -> float:
        if retry_after_s is not None:
            return min(retry_after_s, RETRY_HINT_CAP_S) + self._rng.uniform(0, 1)
        ceiling = min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2 ** (attempt - 1))
        return self._rng.uniform(0, ceiling)  # full jitter
