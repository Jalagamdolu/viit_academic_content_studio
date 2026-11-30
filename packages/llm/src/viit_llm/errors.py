"""Error codes recorded in ops.llm_calls.error_code and workflow_executions.error_code."""

from __future__ import annotations

LLM_INVALID_JSON = "LLM_INVALID_JSON"  # output failed schema validation twice
LLM_BUDGET_EXCEEDED = "LLM_BUDGET_EXCEEDED"  # per-run token budget used up
LLM_UNAVAILABLE = "LLM_UNAVAILABLE"  # 429/5xx/timeouts after all retries
# Daily quota used up (429 with a per-day QuotaFailure): no fallback, no retry; the job is
# parked as needs_attention until someone resumes it after the quota resets.
LLM_QUOTA_EXHAUSTED = "LLM_QUOTA_EXHAUSTED"
LLM_REQUEST_REJECTED = "LLM_REQUEST_REJECTED"  # 4xx other than 429 (bad request, auth, safety)
LLM_NOT_CONFIGURED = "LLM_NOT_CONFIGURED"  # no API key / model
# The caller said not to send the request (e.g. the daily quota is already known to be
# used up). Nothing was sent, so nothing is recorded in ops.llm_calls.
LLM_SKIPPED = "LLM_SKIPPED"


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


class DailyQuotaError(RuntimeError):
    """429 because a per-day quota is used up. Retrying or falling back only burns requests."""

    def __init__(self, status: int | None, quota_id: str = "") -> None:
        super().__init__(f"daily quota exhausted {quota_id}".strip())
        self.status = status
        self.quota_id = quota_id


class PermanentTransportError(RuntimeError):
    """Any other API error: do not retry."""

    def __init__(self, status: int | None) -> None:
        super().__init__(f"permanent error {status}")
        self.status = status
