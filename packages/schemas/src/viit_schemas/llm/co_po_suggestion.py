"""Response schema for prompt `co_po_suggestion/v1` (all nullable; Python decides validity)."""

from __future__ import annotations

from pydantic import BaseModel


class CoPoSuggestionItem(BaseModel):
    co_code: str | None = None
    outcome_code: str | None = None
    level: int | None = None
    justification: str | None = None


class CoPoSuggestionV1(BaseModel):
    mappings: list[CoPoSuggestionItem] = []
