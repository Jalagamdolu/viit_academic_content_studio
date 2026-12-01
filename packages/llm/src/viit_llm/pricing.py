"""Gemini price table (USD per 1M tokens), used to compute ops.llm_calls.cost_usd.

!!! VERIFY AGAINST GOOGLE'S PRICING PAGE BEFORE RELYING ON COSTS !!!
    https://ai.google.dev/gemini-api/docs/pricing  (paid tier, "Standard")
Prices below were read from that page on 2026-11-27. Thinking tokens are billed at the
output rate. PDF (DOCUMENT modality) input is billed at the image rate, which for these
models equals the input rate. Update this table (and docs/llm.md) when Google changes it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from viit_llm.errors import LlmError


@dataclass(frozen=True)
class Price:
    effective_from: date
    input_per_m: float
    output_per_m: float  # includes thinking tokens


PRICES: dict[str, tuple[Price, ...]] = {
    # Stable Flash models (newest first). Introductory price until 2026-12-31.
    "gemini-3.8-flash": (
        Price(date(2027, 1, 1), 1.50, 7.50),
        Price(date(2000, 1, 1), 0.75, 3.75),
    ),
    "gemini-3.6-flash": (
        Price(date(2027, 1, 1), 1.50, 7.50),
        Price(date(2000, 1, 1), 0.75, 3.75),
    ),
    # Flash-Lite (free-tier development chain). Read 2026-11-30 from
    # https://aistudio.google.com/docs/pricing (Standard, paid tier).
    "gemini-3.5-flash-lite": (Price(date(2000, 1, 1), 0.30, 2.50),),
    # Verified verbatim 2026-12-01 (aistudio.google.com/docs/pricing): $0.25 text in, $1.50 out.
    "gemini-3.1-flash-lite": (Price(date(2000, 1, 1), 0.25, 1.50),),
    # Embeddings (Module 3), input only. Verified verbatim 2026-12-01 on the same page
    # "Gemini Embedding", paid tier Standard): $0.15 per 1M input tokens; free tier free of charge.
    "gemini-embedding-001": (Price(date(2000, 1, 1), 0.15, 0.0),),
    # Used only by tests with the fake client.
    "fake-model": (Price(date(2000, 1, 1), 1.00, 2.00),),
}


def price_for(model: str, on: date) -> Price:
    if model.startswith("groq:"):  # dev-only free tier (docs/llm.md "Groq (dev only)")
        return Price(date(2000, 1, 1), 0.0, 0.0)
    if model not in PRICES:
        raise LlmError(
            "LLM_NO_PRICE", f"no price for model {model!r}; add it to viit_llm/pricing.py"
        )
    for price in PRICES[model]:  # newest first
        if on >= price.effective_from:
            return price
    raise LlmError("LLM_NO_PRICE", f"no price for {model!r} on {on}")


def cost_usd(
    model: str, *, input_tokens: int, output_tokens: int, thinking_tokens: int, on: date
) -> float:
    price = price_for(model, on)
    cost = (
        input_tokens * price.input_per_m + (output_tokens + thinking_tokens) * price.output_per_m
    ) / 1_000_000
    return round(cost, 6)
