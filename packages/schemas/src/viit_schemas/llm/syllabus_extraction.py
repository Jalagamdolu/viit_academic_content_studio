"""Response schema for prompt `syllabus_extraction/v1`.

PLACEHOLDER: fields are a first guess and must be checked against real VIIT
syllabus PDFs before Module 1 work starts (see docs/open-questions.md).
"""

from pydantic import BaseModel, Field


class ExtractedTopic(BaseModel):
    title: str


class ExtractedUnit(BaseModel):
    number: int = Field(ge=1)
    title: str
    hours: int | None = Field(default=None, ge=0)
    topics: list[ExtractedTopic] = Field(default_factory=list)


class ExtractedCourseOutcome(BaseModel):
    code: str
    statement: str


class SyllabusExtractionV1(BaseModel):
    """What Gemini must return for syllabus_extraction v1. Code, not AI, checks the numbers."""

    course_code: str | None = None
    course_title: str | None = None
    units: list[ExtractedUnit] = Field(default_factory=list)
    course_outcomes: list[ExtractedCourseOutcome] = Field(default_factory=list)
