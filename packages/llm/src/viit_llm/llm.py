"""Single Gemini wrapper. Placeholder: no model call is made in Phase 1.

Contract for Phase 2:
    generate(prompt: PromptRef, response_schema: type[BaseModel], *, run_id, sealed=False)
- uses the Google Gen AI SDK (paid API only in production, rule 7)
- validates the response against the Pydantic schema; retries on invalid output
- enforces the per-run token budget (LLM_RUN_TOKEN_BUDGET)
- writes one `ops.llm_calls` row: model, prompt name, prompt version, tokens, cost, valid
- sealed=True: never sends text to LangSmith or logs (rule 5)
"""

from __future__ import annotations

from dataclasses import dataclass

from viit_llm.prompts import PromptRef


@dataclass(frozen=True)
class LlmCallRecord:
    """Shape of one `ops.llm_calls` row (the table arrives in a later migration)."""

    model: str
    prompt_name: str
    prompt_version: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    valid: bool


def record_for(prompt: PromptRef, model: str) -> LlmCallRecord:
    """Start a call record; the prompt name and version are always captured."""
    return LlmCallRecord(
        model=model,
        prompt_name=prompt.name,
        prompt_version=prompt.version,
        input_tokens=0,
        output_tokens=0,
        cost_usd=0.0,
        valid=False,
    )
