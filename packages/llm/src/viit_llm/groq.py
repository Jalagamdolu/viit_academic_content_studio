"""Groq as a DEV-ONLY last rung of the model chain (docs/llm.md "Groq (dev only)").

Chain entries look like "groq:<model>" (e.g. "groq:openai/gpt-oss-120b"). Groq speaks the
OpenAI Chat Completions API; we call it with httpx (no SDK) and ask for strict JSON-schema
output (`response_format.json_schema.strict = true`), then the wrapper validates with
Pydantic exactly as for Gemini (repair loop unchanged).

Rules (enforced in config, LlmClient and here):
- text only: never PDF input (files) and never embeddings;
- never with GEMINI_KEY_TIER=paid or APP_ENV=production, never for the extraction task;
- never for data marked non-synthetic (LlmClient drops groq models when synthetic=False);
- price $0 (free tier); ops.llm_calls.model keeps the "groq:" prefix (provider column).
Rate limits: the x-ratelimit-*-tokens headers are per MINUTE (TPM): when the next request
would not fit, we wait for the window instead of failing. A 429 for a per-day limit (RPD,
TPD) becomes DailyQuotaError, so the existing quota guard skips the model until reset.
"""

from __future__ import annotations

import asyncio
import copy
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx
from pydantic import BaseModel
from viit_core.logging import get_logger

from viit_llm.errors import DailyQuotaError, PermanentTransportError, TransientTransportError
from viit_llm.transport import (
    EmbedResult,
    EmbedTransport,
    FilePart,
    Transport,
    TransportResult,
    Usage,
)

log = get_logger("viit_llm.groq")

GROQ_PREFIX = "groq:"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
MAX_WAIT_S = 65.0  # longest wait for a per-minute window; longer means a daily limit
MAX_429_RETRIES = 3
OUTPUT_ALLOWANCE = 1500  # tokens reserved for the reply when checking the TPM window
_DROP = {
    "title", "default", "minLength", "maxLength", "minItems", "maxItems", "minimum",
    "maximum", "exclusiveMinimum", "exclusiveMaximum", "pattern", "format",
}  # fmt: skip
_EFFORT = {"minimal": "low", "low": "low", "medium": "medium", "high": "high"}


def is_dev_model(model: str) -> bool:
    return model.startswith(GROQ_PREFIX)


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Pydantic JSON schema -> Groq strict mode: $refs inlined, every property required,
    additionalProperties false, unsupported keywords dropped (Pydantic re-checks them)."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def walk(node: Any, properties: bool = False) -> Any:
        if isinstance(node, list):
            return [walk(v) for v in node]
        if not isinstance(node, dict):
            return node
        if properties:  # keys are field names (a field may be called "title")
            return {k: walk(v) for k, v in node.items()}
        if "$ref" in node:
            return walk(copy.deepcopy(defs[node["$ref"].rsplit("/", 1)[-1]]))
        out = {k: walk(v, k == "properties") for k, v in node.items() if k not in _DROP}
        if out.get("type") == "object":
            out["required"] = list(out.get("properties", {}))
            out["additionalProperties"] = False
        return out

    result: dict[str, Any] = walk(schema)
    return result


def parse_duration(value: str | None) -> float | None:
    """Groq reset values: "7.66s", "2m59.56s", "1h2m3s", "250ms"."""
    if not value:
        return None
    total, found = 0.0, False
    for number, unit in re.findall(r"([\d.]+)(ms|h|m|s)", value):
        found = True
        total += float(number) * {"ms": 0.001, "h": 3600, "m": 60, "s": 1}[unit]
    if not found:
        try:
            return float(value)
        except ValueError:
            return None
    return total


class GroqTransport:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = GROQ_BASE_URL,
        timeout_s: float = 120.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not api_key:
            raise ValueError("GROQ_API_KEY is required for groq: models")
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._timeout = timeout_s
        self._transport = transport
        self._sleep = sleep
        self._clock = clock
        self._tokens_left: int | None = None  # in the current minute window
        self._window_ends = 0.0
        self._lock = asyncio.Lock()

    def _read_limits(self, headers: httpx.Headers) -> None:
        left = headers.get("x-ratelimit-remaining-tokens")
        reset = parse_duration(headers.get("x-ratelimit-reset-tokens"))
        if left is not None and left.isdigit():
            self._tokens_left = int(left)
        if reset is not None:
            self._window_ends = self._clock() + reset

    async def _wait_for_window(self, need: int) -> None:
        wait = self._window_ends - self._clock()
        if self._tokens_left is not None and self._tokens_left < need and wait > 0:
            log.info("llm.groq_wait", reason="tpm", wait_s=round(min(wait, MAX_WAIT_S), 2))
            await self._sleep(min(wait, MAX_WAIT_S))
            self._tokens_left = None

    @staticmethod
    def _is_daily(response: httpx.Response, retry_after: float | None) -> bool:
        try:
            message = str(response.json().get("error", {}).get("message", "")).lower()
        except ValueError:
            message = ""
        if "per day" in message or "(rpd)" in message or "(tpd)" in message:
            return True
        if response.headers.get("x-ratelimit-remaining-requests") == "0":  # RPD used up
            return True
        return retry_after is not None and retry_after > MAX_WAIT_S

    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: Sequence[FilePart],
        response_schema: type[BaseModel],
        thinking_level: str | None = None,
    ) -> TransportResult:
        if files:
            raise PermanentTransportError(None)  # text only: never PDF input
        body: dict[str, Any] = {
            "model": model.removeprefix(GROQ_PREFIX),
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": response_schema.__name__,
                    "strict": True,
                    "schema": strict_schema(response_schema),
                },
            },
        }
        if thinking_level:
            body["reasoning_effort"] = _EFFORT.get(thinking_level, "low")
        need = len(prompt) // 4 + OUTPUT_ALLOWANCE
        for _ in range(MAX_429_RETRIES + 1):
            async with self._lock:  # one request at a time keeps the TPM window honest
                await self._wait_for_window(need)
                try:
                    async with httpx.AsyncClient(
                        timeout=self._timeout, transport=self._transport, trust_env=False
                    ) as client:
                        response = await client.post(self._url, json=body, headers=self._headers)
                except httpx.TimeoutException:
                    raise TransientTransportError(None) from None
                self._read_limits(response.headers)
            retry_after = parse_duration(response.headers.get("retry-after"))
            if response.status_code == 429:
                if self._is_daily(response, retry_after):
                    raise DailyQuotaError(429, "groq-daily-limit")
                wait = retry_after or max(self._window_ends - self._clock(), 1.0)
                log.info("llm.groq_wait", reason="429", wait_s=round(min(wait, MAX_WAIT_S), 2))
                await self._sleep(min(wait, MAX_WAIT_S))
                continue
            if response.status_code == 400:
                error = _error(response)
                if error.get("code") == "json_validate_failed":
                    # the model broke the schema: hand the text to the wrapper's repair loop
                    text = str(error.get("failed_generation") or "")
                    return TransportResult(text=text, usage=Usage(0, 0, 0))
                raise PermanentTransportError(400)
            if response.status_code in (408, 409) or response.status_code >= 500:
                raise TransientTransportError(response.status_code, retry_after)
            if response.status_code >= 400:
                raise PermanentTransportError(response.status_code)
            data = response.json()
            usage = data.get("usage") or {}
            text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
            return TransportResult(
                text=text,
                usage=Usage(
                    int(usage.get("prompt_tokens") or 0),
                    int(usage.get("completion_tokens") or 0),
                    0,
                ),
            )
        raise TransientTransportError(429, None)


def _error(response: httpx.Response) -> dict[str, Any]:
    try:
        error = response.json().get("error", {})
    except ValueError:
        return {}
    return error if isinstance(error, dict) else {}


class RoutingTransport:
    """Sends "groq:" models to Groq and everything else to Gemini. Embeddings: Gemini only."""

    def __init__(self, gemini: Transport | None, groq: Transport | None) -> None:
        self._gemini = gemini
        self._groq = groq

    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: Sequence[FilePart],
        response_schema: type[BaseModel],
        thinking_level: str | None = None,
    ) -> TransportResult:
        target = self._groq if is_dev_model(model) else self._gemini
        if target is None:
            raise PermanentTransportError(None)  # no key for this provider
        return await target.generate(
            model=model,
            prompt=prompt,
            files=files,
            response_schema=response_schema,
            thinking_level=thinking_level,
        )

    async def embed(
        self, *, model: str, texts: Sequence[str], dim: int, task_type: str
    ) -> EmbedResult:
        if is_dev_model(model) or not isinstance(self._gemini, EmbedTransport):
            raise PermanentTransportError(None)  # embeddings: Gemini only
        return await self._gemini.embed(model=model, texts=texts, dim=dim, task_type=task_type)
