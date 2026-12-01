"""Response schema for prompt `question_paper_part/v1` (sealed).

No marks or count fields: the blueprint fixes them; the model only writes text for the
slots it was given and claims a unit, CO and Bloom's level (checked by a blind tagger).
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class DraftQuestion(BaseModel):
    slot: int
    text: str = Field(min_length=1, max_length=2000)
    unit_number: int | None = None
    co_code: str | None = None
    bloom_level: str | None = None


class QuestionPaperPartV1(BaseModel):
    questions: list[DraftQuestion] = []
