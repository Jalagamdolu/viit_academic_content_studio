"""The thin layer that actually talks to Gemini, behind a small protocol.

`GoogleGenAITransport` uses the Google Gen AI SDK. `FakeTransport` replays scripted
responses for tests and CI (no network, no key).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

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


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError) or "Timeout" in type(exc).__name__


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
