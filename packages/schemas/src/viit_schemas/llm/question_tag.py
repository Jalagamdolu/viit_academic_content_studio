"""Response schema for prompt `question_tag/v1` (sealed, blind tagger)."""

from __future__ import annotations

from pydantic import BaseModel


class QuestionTag(BaseModel):
    index: int
    bloom_level: str
    co_code: str | None = None


class QuestionTagV1(BaseModel):
    tags: list[QuestionTag] = []
