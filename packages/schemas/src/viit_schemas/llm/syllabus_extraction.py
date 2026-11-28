"""Response schema for prompt `syllabus_extraction/v1`.

This is the shape Gemini must return (sent as the SDK response schema, then validated
with Pydantic). Every field is nullable: the model must return null for anything that is
not printed in the document. No numeric constraints here on purpose: the rules engine
(viit_rules.syllabus), not the schema, decides what is acceptable, with exact reasons.

TODO(VIIT): check against real VIIT syllabus PDFs (unit/topic layout, where hours are
printed, CO numbering, textbook/reference sections) before using real documents.
"""

from __future__ import annotations

from pydantic import BaseModel


class ExtractedTopic(BaseModel):
    title: str | None = None
    hours: float | None = None


class ExtractedUnit(BaseModel):
    number: int | None = None
    title: str | None = None
    hours: float | None = None
    topics: list[ExtractedTopic] = []


class ExtractedCourseOutcome(BaseModel):
    code: str | None = None
    statement: str | None = None


class SyllabusExtractionV1(BaseModel):
    course_code: str | None = None
    course_title: str | None = None
    total_hours: float | None = None
    units: list[ExtractedUnit] = []
    course_outcomes: list[ExtractedCourseOutcome] = []
    textbooks: list[str] = []
    references: list[str] = []
