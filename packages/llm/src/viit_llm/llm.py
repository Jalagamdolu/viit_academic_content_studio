"""The single Gemini wrapper. Every AI call in the system goes through `LlmClient.generate`.

What it guarantees
- Structured output: the Pydantic model is sent as the SDK response schema, then the reply
  is validated with Pydantic. Invalid output is re-asked once with the validation errors
  (field paths and messages only); a second failure raises LLM_INVALID_JSON.
- Transport retries: only on 429 / 5xx / timeouts, exponential backoff with full jitter,
  honouring the server's retry hint, at most `max_attempts` (4) attempts per model.
- Model chain: each task has an ordered chain of models (GEMINI_CHAIN_<TASK>; default
  primary + fallback). On 503 (overloaded) a model gets 2 quick retries, then the call
  moves to the next available model. ops.llm_calls records which model answered.
- Quota guard (per model): a daily-quota 429 is not retried; it marks THAT model exhausted
  until the next reset (midnight Pacific) and the call moves on to the next model in the
  chain. Only when every model in the chain is exhausted does it raise
  LLM_QUOTA_EXHAUSTED (the job is parked as needs_attention). Exhaustion is also read
  back from ops.llm_calls, so other processes and restarts skip used-up models.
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
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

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
from viit_llm.groq import is_dev_model
from viit_llm.models import resolve_thinking_level
from viit_llm.pricing import cost_usd
from viit_llm.prompts import PromptRef
from viit_llm.store import CallStore, LlmCallRecord
from viit_llm.transport import EmbedTransport, FilePart, Transport, TransportResult

log = get_logger("viit_llm")

MAX_ATTEMPTS = 4
BACKOFF_BASE_S = 1.0
BACKOFF_CAP_S = 30.0
RETRY_HINT_CAP_S = 60.0
QUICK_RETRIES = 2  # quick retries on an overloaded model before moving down the chain
QUICK_RETRY_CAP_S = 1.0
DEFAULT_MAX_CONCURRENCY = 2

EventHook = Callable[[str], Awaitable[None]]
QUOTA_TZ = ZoneInfo("America/Los_Angeles")  # Gemini daily quotas reset at midnight Pacific
PROBE_EVERY = timedelta(minutes=60)  # a used-up model gets one shared probe per hour
PROBE_RECHECK = timedelta(minutes=5)  # how often this process asks whether a probe is due
LOCAL_MARK_GRACE = timedelta(seconds=60)  # a fresh local mark wins over a lagging read


def last_quota_reset(now: datetime) -> datetime:
    """The most recent midnight Pacific at or before `now` (UTC)."""
    local = now.astimezone(QUOTA_TZ)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def next_quota_reset(now: datetime) -> datetime:
    local = now.astimezone(QUOTA_TZ) + timedelta(days=1)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def model_chain(model: str, fallback: str | None, chain: Sequence[str] | None) -> list[str]:
    """The ordered, de-duplicated chain for a call."""
    models = list(chain) if chain else [model, *([fallback] if fallback else [])]
    return list(dict.fromkeys(m for m in models if m))


@dataclass(frozen=True)
class EmbedResultRef:
    vectors: list[list[float]]
    call_id: int


EMBED_BATCH = 50  # texts per embeddings request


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
        embedder: EmbedTransport | None = None,
    ) -> None:
        self._transport = transport
        # embeddings (Module 3): the same Gemini client unless a test passes its own
        self._embedder = embedder or (transport if isinstance(transport, EmbedTransport) else None)
        self._store = store
        self._budget = run_token_budget
        self._max_attempts = max_attempts
        self._sleep = sleep
        self._rng = rng or random.Random()  # noqa: S311 - jitter, not security
        self._today = today
        # At most this many Gemini requests in flight per process (eases rate limits when
        # a workflow fans out one call per unit).
        self._slots = asyncio.Semaphore(max(1, max_concurrency))
        # model -> when its daily quota resets (UTC); shared by every call of this client
        self._exhausted_until: dict[str, datetime] = {}
        self._marked_at: dict[str, datetime] = {}
        self._probe_check_after: dict[str, datetime] = {}

    def _is_exhausted(self, model: str) -> bool:
        until = self._exhausted_until.get(model)
        return until is not None and self._today() < until

    def _mark_exhausted(self, model: str) -> None:
        now = self._today()
        self._exhausted_until[model] = next_quota_reset(now)
        self._marked_at[model] = now
        self._probe_check_after[model] = now + PROBE_RECHECK

    async def _load_exhausted(self) -> None:
        """Sync with ops.llm_calls: quota errors since the last reset block a model (other
        processes, restarts); a later successful call (e.g. another worker's probe) unblocks."""
        now = self._today()
        blocked = await self._store.quota_exhausted_models(last_quota_reset(now), now)
        for model in blocked:
            self._exhausted_until.setdefault(model, next_quota_reset(now))
        for model in [m for m in self._exhausted_until if m not in blocked]:
            if (
                now - self._marked_at.get(model, datetime.min.replace(tzinfo=UTC))
                > LOCAL_MARK_GRACE
            ):
                del self._exhausted_until[model]

    async def _maybe_probe(self, models: Sequence[str]) -> str | None:
        """Quota probe: walking the chain in order, the first used-up model whose last quota
        error (or probe) is over PROBE_EVERY old gets ONE request, claimed in ops.llm_calls so
        two workers never probe together. Success unblocks it for everyone (a successful call
        newer than the quota error); another quota error blocks it for PROBE_EVERY again.
        Returns the model THIS call may probe: it stays blocked for every other call (also the
        parallel ones in this process) until the probe has succeeded."""
        now = self._today()
        for model in models:
            if not self._is_exhausted(model):
                return None  # a preferred model is available: nothing to probe
            if now < self._probe_check_after.get(model, now):
                continue
            self._probe_check_after[model] = now + PROBE_RECHECK
            if await self._store.claim_probe(model, now, PROBE_EVERY):
                log.info("llm.quota_probe", model=model)
                return model
        return None

    def _probe_succeeded(self, model: str) -> None:
        self._exhausted_until.pop(model, None)
        self._marked_at.pop(model, None)
        log.info("llm.quota_probe_ok", model=model)

    def exhausted_models(self) -> set[str]:
        return {m for m in self._exhausted_until if self._is_exhausted(m)}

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
        chain: Sequence[str] | None = None,
        thinking_level: str | None = None,
        on_event: EventHook | None = None,
        go_ahead: Callable[[], bool] | None = None,
        on_daily_quota: Callable[[], None] | None = None,
        synthetic: bool | None = None,
    ) -> LlmResult[T]:
        """Return a validated `response_schema` instance or raise LlmError.

        `chain`: the ordered models to use (default: `model`, then `fallback_model`). A model
        that is overloaded (503, after QUICK_RETRIES quick retries) or out of daily quota
        hands the call to the next model in the chain. `thinking_level` is mapped to the
        nearest level each model supports. `on_event("llm_busy" | "llm_ok")` lets the
        caller show status.
        `go_ahead()` is checked once a concurrency slot is free, right before each request;
        False raises LlmError(LLM_SKIPPED) without sending anything. `on_daily_quota()` runs
        synchronously the moment the LAST model in the chain is found out of quota, before
        the next queued call can check `go_ahead`.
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
        models = model_chain(model, fallback_model, chain)
        if files or synthetic is False:  # dev-only providers: text + synthetic data only
            models = [m for m in models if not is_dev_model(m)]
            if not models:
                raise LlmError(LLM_NOT_CONFIGURED, "no model allowed for this input")
        await self._load_exhausted()
        probe = await self._maybe_probe(models)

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
                created_at=self._today(),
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
                models=models,
                thinking_level=thinking_level,
                prompt=text,
                files=files,
                schema=response_schema,
                record=base_record,
                ctx=ctx,
                on_event=on_event,
                go_ahead=go_ahead,
                on_daily_quota=on_daily_quota,
                probe=probe,
            )
            probe = None  # one probe request per call at most (a re-ask is not a probe)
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
        models: list[str],
        thinking_level: str | None,
        prompt: str,
        files: Sequence[FilePart],
        schema: type[BaseModel],
        record: Callable[..., LlmCallRecord],
        ctx: dict[str, Any],
        on_event: EventHook | None,
        go_ahead: Callable[[], bool] | None = None,
        on_daily_quota: Callable[[], None] | None = None,
        probe: str | None = None,
    ) -> tuple[TransportResult, int, str]:
        """Call the transport along the model chain; returns (result, retries, model).

        `probe`: a used-up model this call has claimed the probe for; only this call may send
        to it, and only a successful answer unblocks it.

        - 503 (overloaded): QUICK_RETRIES quick retries (sub-second), then the next available
          model in the chain for the rest of this call.
        - Daily-quota 429: that model is marked exhausted until the next reset (no retry) and
          the call moves to the next available model; none left -> LLM_QUOTA_EXHAUSTED.
        - Other transient errors (429, 5xx, timeouts): exponential backoff with jitter,
          honouring retry hints, at most `max_attempts` attempts on the current model.
        """
        if self._transport is None:  # pragma: no cover - checked in generate()
            raise LlmError(LLM_NOT_CONFIGURED)

        probing = [probe] if probe else []

        def blocked(m: str) -> bool:
            return self._is_exhausted(m) and m not in probing

        def available(after: str | None = None) -> str | None:
            start = 0 if after is None else models.index(after) + 1
            return next((m for m in models[start:] if not blocked(m)), None)

        def all_exhausted() -> LlmError:
            if on_daily_quota is not None:
                on_daily_quota()  # synchronous: queued calls must see it before they send
            log.warning("llm.chain_exhausted", chain=models, **ctx)
            return LlmError(LLM_QUOTA_EXHAUSTED, "every model in the chain is out of daily quota")

        first = available()
        if first is None:
            raise all_exhausted()  # nothing sent, so nothing to record
        current = first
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
                    if blocked(current):  # a parallel call just used it up
                        nxt = available()
                        if nxt is None:
                            raise all_exhausted()
                        current, attempts_on_current = nxt, 1
                    result = await self._transport.generate(
                        model=current,
                        prompt=prompt,
                        files=files,
                        response_schema=schema,
                        thinking_level=resolve_thinking_level(current, thinking_level),
                    )
                if busy and on_event is not None:
                    await on_event("llm_ok")
                if current in probing:
                    self._probe_succeeded(current)
                return result, retries, current
            except TransientTransportError as exc:
                retries += 1
                if not busy and on_event is not None:
                    await on_event("llm_busy")
                busy = True
                nxt = available(current) if exc.status == 503 else None
                if nxt is not None and attempts_on_current > QUICK_RETRIES:
                    log.warning("llm.fallback", from_model=current, to_model=nxt, **ctx)
                    current, attempts_on_current = nxt, 0
                    continue
                if nxt is None and attempts_on_current >= self._max_attempts:
                    await self._store.record(
                        record(current, error_code=LLM_UNAVAILABLE, retry_count=retries - 1)
                    )
                    log.warning("llm.unavailable", status=exc.status, answered_by=current, **ctx)
                    raise LlmError(
                        LLM_UNAVAILABLE, f"status {exc.status}", transient=True
                    ) from None
                delay = (
                    self._rng.uniform(0, QUICK_RETRY_CAP_S)
                    if nxt is not None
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
                # Quota guard: never retry a used-up daily quota. Mark THIS model (before any
                # await, so parallel calls skip it), record the failed request, move on.
                self._mark_exhausted(current)
                if current in probing:
                    probing.clear()  # failed probe: blocked for another PROBE_EVERY
                nxt = available(current) or available()
                error = all_exhausted() if nxt is None else None
                await self._store.record(
                    record(current, error_code=LLM_QUOTA_EXHAUSTED, retry_count=retries)
                )
                log.warning(
                    "llm.quota_exhausted",
                    quota=exc.quota_id,
                    model_tried=current,
                    next_model=nxt,
                    **ctx,
                )
                if error is not None:
                    raise error from None
                current, attempts_on_current = str(nxt), 0
            except PermanentTransportError as exc:
                await self._store.record(
                    record(current, error_code=LLM_REQUEST_REJECTED, retry_count=retries)
                )
                log.warning("llm.rejected", status=exc.status, **ctx)
                raise LlmError(LLM_REQUEST_REJECTED, f"status {exc.status}") from None

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        dim: int,
        workflow_id: UUID | None,
        node: str,
        item_key: str = "",
        task_type: str = "RETRIEVAL_DOCUMENT",
    ) -> EmbedResultRef:
        """Embed `texts` (batched). One ops.llm_calls row per request (prompt "embedding"),
        tokens estimated from characters. Retries transient errors like `generate`; a
        daily-quota error marks the model exhausted and raises LLM_QUOTA_EXHAUSTED."""
        if self._embedder is None or not model or is_dev_model(model):
            raise LlmError(LLM_NOT_CONFIGURED, "no embeddings model configured")
        await self._load_exhausted()
        probe = await self._maybe_probe([model])
        ctx = {"workflow_id": str(workflow_id), "node": node, "model": model}
        vectors: list[list[float]] = []
        last_id = 0
        for start in range(0, len(texts), EMBED_BATCH):
            batch = list(texts[start : start + EMBED_BATCH])
            record = LlmCallRecord(
                workflow_id=workflow_id,
                node=node,
                item_key=f"{item_key}#{start // EMBED_BATCH}",
                attempt=1,
                model=model,
                requested_model=model,
                prompt_name="embedding",
                prompt_version=f"{task_type.lower()}-{dim}",
                created_at=self._today(),
            )
            if self._is_exhausted(model) and model != probe:
                raise LlmError(LLM_QUOTA_EXHAUSTED, "the embeddings model is out of daily quota")
            retries = 0
            started = time.perf_counter()
            while True:
                try:
                    async with self._slots:
                        result = await self._embedder.embed(
                            model=model, texts=batch, dim=dim, task_type=task_type
                        )
                    if model == probe:
                        self._probe_succeeded(model)
                        probe = None
                    break
                except TransientTransportError as exc:
                    retries += 1
                    if retries >= self._max_attempts:
                        await self._store.record(
                            replace(record, error_code=LLM_UNAVAILABLE, retry_count=retries)
                        )
                        raise LlmError(
                            LLM_UNAVAILABLE, f"status {exc.status}", transient=True
                        ) from None
                    await self._sleep(self._backoff(retries, exc.retry_after_s))
                except DailyQuotaError:
                    self._mark_exhausted(model)
                    probe = None
                    await self._store.record(
                        replace(record, error_code=LLM_QUOTA_EXHAUSTED, retry_count=retries)
                    )
                    log.warning("llm.quota_exhausted", **ctx)
                    raise LlmError(
                        LLM_QUOTA_EXHAUSTED, "the embeddings model is out of daily quota"
                    ) from None
                except PermanentTransportError as exc:
                    await self._store.record(
                        replace(record, error_code=LLM_REQUEST_REJECTED, retry_count=retries)
                    )
                    raise LlmError(LLM_REQUEST_REJECTED, f"status {exc.status}") from None
            valid = len(result.vectors) == len(batch) and all(len(v) == dim for v in result.vectors)
            try:
                cost = cost_usd(
                    model,
                    input_tokens=result.input_tokens,
                    output_tokens=0,
                    thinking_tokens=0,
                    on=self._today().date(),
                )
            except LlmError:
                cost = 0.0  # no verified price yet (docs/llm.md)
            last_id = await self._store.record(
                replace(
                    record,
                    input_tokens=result.input_tokens,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    cost_usd=cost,
                    schema_valid=valid,
                    error_code=None if valid else LLM_INVALID_JSON,
                    retry_count=retries,
                )
            )
            if not valid:
                raise LlmError(LLM_INVALID_JSON, "the embeddings response had the wrong shape")
            vectors.extend(result.vectors)
        log.info("llm.embed", texts=len(texts), call_id=last_id, **ctx)
        return EmbedResultRef(vectors=vectors, call_id=last_id)

    def _backoff(self, attempt: int, retry_after_s: float | None) -> float:
        if retry_after_s is not None:
            return min(retry_after_s, RETRY_HINT_CAP_S) + self._rng.uniform(0, 1)
        ceiling = min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2 ** (attempt - 1))
        return self._rng.uniform(0, ceiling)  # full jitter
