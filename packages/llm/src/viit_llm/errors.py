"""Error codes recorded in ops.llm_calls.error_code and workflow_executions.error_code."""

from __future__ import annotations

LLM_INVALID_JSON = "LLM_INVALID_JSON"  # output failed schema validation twice
LLM_BUDGET_EXCEEDED = "LLM_BUDGET_EXCEEDED"  # per-run token budget used up
LLM_UNAVAILABLE = "LLM_UNAVAILABLE"  # 429/5xx/timeouts after all retries
LLM_QUOTA_EXHAUSTED = (
    "LLM_QUOTA_EXHAUSTED"  # 429 with a retry hint of minutes/hours (quota used up)
)
LLM_REQUEST_REJECTED = "LLM_REQUEST_REJECTED"  # 4xx other than 429 (bad request, auth, safety)
LLM_NOT_CONFIGURED = "LLM_NOT_CONFIGURED"  # no API key / model


class LlmError(RuntimeError):
    """A failed LLM call. `transient` means a later job retry may succeed."""

    def __init__(self, code: str, message: str = "", *, transient: bool = False) -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.transient = transient


class TransientTransportError(RuntimeError):
    """429, 5xx or a timeout: retry with backoff. `retry_after_s` is the server's hint."""

    def __init__(self, status: int | None, retry_after_s: float | None = None) -> None:
        super().__init__(f"transient error {status}")
        self.status = status
        self.retry_after_s = retry_after_s


class PermanentTransportError(RuntimeError):
    """Any other API error: do not retry."""

    def __init__(self, status: int | None) -> None:
        super().__init__(f"permanent error {status}")
        self.status = status
