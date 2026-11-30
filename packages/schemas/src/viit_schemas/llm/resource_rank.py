"""Response schema for prompt `resource_rank/v1`.

No URL, title or source field: the model only scores numbered candidates; the system maps
each index back to the stored candidate (whose URL came from a provider API).
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class RankedCandidate(BaseModel):
    index: int
    score: float = Field(ge=0.0, le=1.0)
    co_codes: list[str] = []
    reason: str = Field(default="", max_length=400)


class ResourceRankV1(BaseModel):
    ranked: list[RankedCandidate] = []
