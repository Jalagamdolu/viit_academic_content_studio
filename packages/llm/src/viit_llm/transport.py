"""The thin layer that actually talks to Gemini, behind a small protocol.

`GoogleGenAITransport` uses the Google Gen AI SDK. `FakeTransport` replays scripted
responses for tests and CI (no network, no key).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

from viit_llm.errors import DailyQuotaError, PermanentTransportError, TransientTransportError


@dataclass(frozen=True)
class FilePart:
    data: bytes
    mime_type: str


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0


@dataclass(frozen=True)
class TransportResult:
    text: str
    usage: Usage


@dataclass(frozen=True)
class EmbedResult:
    vectors: list[list[float]]
    input_tokens: int  # estimated (characters / 4): the embeddings API reports no usage


@runtime_checkable
class EmbedTransport(Protocol):
    async def embed(
        self, *, model: str, texts: Sequence[str], dim: int, task_type: str
    ) -> EmbedResult: ...


class Transport(Protocol):
    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: Sequence[FilePart],
        response_schema: type[BaseModel],
        thinking_level: str | None = None,
    ) -> TransportResult: ...


_RETRY_DELAY = re.compile(r"^(\d+(?:\.\d+)?)s$")


def retry_after_from_details(details: Any) -> float | None:
    """Find google.rpc.RetryInfo.retryDelay ("12s") in an API error body."""
    if not isinstance(details, dict):
        return None
    error = details.get("error", details)
    for item in error.get("details", []) if isinstance(error, dict) else []:
        if isinstance(item, dict) and str(item.get("@type", "")).endswith("RetryInfo"):
            match = _RETRY_DELAY.match(str(item.get("retryDelay", "")))
            if match:
                return float(match.group(1))
    return None


def daily_quota_id(details: Any) -> str | None:
    """The quota id if a 429 body says a per-day quota is used up (google.rpc.QuotaFailure)."""
    if not isinstance(details, dict):
        return None
    error = details.get("error", details)
    for item in error.get("details", []) if isinstance(error, dict) else []:
        if isinstance(item, dict) and str(item.get("@type", "")).endswith("QuotaFailure"):
            for violation in item.get("violations", []):
                quota_id = str(violation.get("quotaId", "")) + str(violation.get("quotaMetric", ""))
                if "perday" in quota_id.lower():
                    return str(violation.get("quotaId", "PerDay"))
    return None


_NETWORK_ERRORS = {"NetworkError", "TransportError", "RemoteProtocolError", "ProtocolError"}


def _is_timeout(exc: BaseException) -> bool:
    """Timeouts AND dropped connections (connection reset, read/connect errors from the
    SDK's HTTP client): both are transient and retried like a 5xx."""
    if isinstance(exc, TimeoutError | ConnectionError) or "Timeout" in type(exc).__name__:
        return True
    return any(
        cls.__name__ in _NETWORK_ERRORS and cls.__module__.startswith(("httpx", "httpcore"))
        for cls in type(exc).__mro__
    )


class GoogleGenAITransport:
    """Gemini through the Google Gen AI SDK, with structured (JSON schema) output."""

    def __init__(self, api_key: str, *, timeout_s: float = 120.0) -> None:
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=int(timeout_s * 1000)),
        )

    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: Sequence[FilePart],
        response_schema: type[BaseModel],
        thinking_level: str | None = None,
    ) -> TransportResult:
        from google.genai import errors

        types = self._types
        contents: list[Any] = [
            types.Part.from_bytes(data=f.data, mime_type=f.mime_type) for f in files
        ]
        contents.append(prompt)
        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=response_schema,
            temperature=0,
            thinking_config=(
                types.ThinkingConfig(thinking_level=types.ThinkingLevel(thinking_level.upper()))
                if thinking_level
                else None
            ),
        )
        try:
            response = await self._client.aio.models.generate_content(
                model=model, contents=contents, config=config
            )
        except errors.APIError as exc:
            status = int(exc.code) if exc.code else None
            quota = daily_quota_id(exc.details) if status == 429 else None
            if quota:
                raise DailyQuotaError(status, quota) from None
            if status == 429 or (status is not None and status >= 500):
                raise TransientTransportError(
                    status, retry_after_from_details(exc.details)
                ) from None
            raise PermanentTransportError(status) from None
        except Exception as exc:
            if _is_timeout(exc):
                raise TransientTransportError(None) from None
            raise
        meta = response.usage_metadata
        usage = Usage(
            input_tokens=(meta.prompt_token_count or 0) if meta else 0,
            output_tokens=(meta.candidates_token_count or 0) if meta else 0,
            thinking_tokens=(meta.thoughts_token_count or 0) if meta else 0,
        )
        return TransportResult(text=response.text or "", usage=usage)

    async def embed(
        self, *, model: str, texts: Sequence[str], dim: int, task_type: str
    ) -> EmbedResult:
        from google.genai import errors

        types = self._types
        config = types.EmbedContentConfig(output_dimensionality=dim, task_type=task_type)
        contents: Any = list(texts)
        try:
            response = await self._client.aio.models.embed_content(
                model=model, contents=contents, config=config
            )
        except errors.APIError as exc:
            status = int(exc.code) if exc.code else None
            quota = daily_quota_id(exc.details) if status == 429 else None
            if quota:
                raise DailyQuotaError(status, quota) from None
            if status == 429 or (status is not None and status >= 500):
                raise TransientTransportError(
                    status, retry_after_from_details(exc.details)
                ) from None
            raise PermanentTransportError(status) from None
        except Exception as exc:
            if _is_timeout(exc):
                raise TransientTransportError(None) from None
            raise
        vectors = [list(e.values or []) for e in (response.embeddings or [])]
        return EmbedResult(vectors=vectors, input_tokens=sum(len(t) for t in texts) // 4)


@dataclass
class FakeTransport:
    """Replays scripted outcomes in order: a JSON string, a dict/list, or an exception."""

    script: list[Any]
    usage: Usage = field(default_factory=lambda: Usage(1000, 200, 50))
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: Sequence[FilePart],
        response_schema: type[BaseModel],
        thinking_level: str | None = None,
    ) -> TransportResult:
        self.calls.append(
            {"model": model, "prompt": prompt, "files": len(files), "thinking": thinking_level}
        )
        if not self.script:
            raise AssertionError("FakeTransport: no scripted response left")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, str):
            return TransportResult(text=item, usage=self.usage)
        import json

        return TransportResult(text=json.dumps(item), usage=self.usage)


def fake_vector(text: str, dim: int) -> list[float]:
    """Deterministic bag-of-words vector for tests: texts sharing words are close."""
    import hashlib
    import math
    import re

    v = [0.0] * dim
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        h = int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big")
        v[h % dim] += 1.0
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


class FakeEmbedder:
    """Test double for EmbedTransport (fake_vector per text)."""

    def __init__(self) -> None:
        self.batches: list[int] = []

    async def embed(
        self, *, model: str, texts: Sequence[str], dim: int, task_type: str
    ) -> EmbedResult:
        self.batches.append(len(texts))
        return EmbedResult(
            vectors=[fake_vector(t, dim) for t in texts],
            input_tokens=sum(len(t) for t in texts) // 4,
        )
