"""Syllabus content as faculty see and edit it, plus the validation report.

`SyllabusContent` is what the rules engine checks, what the review screen edits, and what
is stored in app.units / app.topics / app.course_outcomes for a syllabus version.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from viit_schemas.llm.syllabus_extraction import SyllabusExtractionV1


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TopicIn(_Strict):
    title: str = Field(default="", max_length=500)
    hours: float | None = Field(default=None, ge=-1000, le=1000)


class UnitIn(_Strict):
    number: int | None = Field(default=None, ge=-1000, le=1000)
    title: str = Field(default="", max_length=500)
    hours: float | None = Field(default=None, ge=-1000, le=1000)
    topics: list[TopicIn] = Field(default_factory=list, max_length=200)


class CourseOutcomeIn(_Strict):
    code: str = Field(default="", max_length=20)
    statement: str = Field(default="", max_length=2000)


class SyllabusContent(_Strict):
    """Editable syllabus content. Values are only loosely bounded; the rules decide."""

    course_code: str | None = Field(default=None, max_length=40)
    course_title: str | None = Field(default=None, max_length=300)
    printed_total_hours: float | None = Field(default=None, ge=0, le=10000)
    units: list[UnitIn] = Field(default_factory=list, max_length=50)
    course_outcomes: list[CourseOutcomeIn] = Field(default_factory=list, max_length=50)
    textbooks: list[str] = Field(default_factory=list, max_length=50)
    reference_books: list[str] = Field(default_factory=list, max_length=50)

    @classmethod
    def from_extraction(cls, ex: SyllabusExtractionV1) -> SyllabusContent:
        """Map the model's output onto editable content. Nulls stay empty; nothing is guessed."""
        return cls(
            course_code=(ex.course_code or None),
            course_title=(ex.course_title or None),
            printed_total_hours=ex.total_hours if (ex.total_hours or 0) >= 0 else None,
            units=[
                UnitIn(
                    number=u.number,
                    title=(u.title or "").strip(),
                    hours=u.hours,
                    topics=[
                        TopicIn(title=(t.title or "").strip(), hours=t.hours) for t in u.topics
                    ],
                )
                for u in ex.units
            ],
            course_outcomes=[
                CourseOutcomeIn(code=(c.code or "").strip(), statement=(c.statement or "").strip())
                for c in ex.course_outcomes
            ],
            textbooks=[t.strip() for t in ex.textbooks if t and t.strip()],
            reference_books=[r.strip() for r in ex.references if r and r.strip()],
        )


class Severity(StrEnum):
    ERROR = "error"  # blocks confirmation
    WARNING = "warning"  # shown, does not block


class ValidationIssue(BaseModel):
    code: str
    severity: Severity
    message: str
    # Where the issue applies, for inline display: e.g. "units[1]", "units[0].topics[2]",
    # "course_outcomes[3]", "course_code", "printed_total_hours".
    path: str = ""
    # For lesson plans: index of the unit the issue belongs to (repair only that unit).
    unit: int | None = None


class ValidationReport(BaseModel):
    rules_version: str
    passed: bool
    issues: list[ValidationIssue]

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == Severity.ERROR]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == Severity.WARNING]


JobStatus = Literal["queued", "running", "needs_attention", "failed", "done", "cancelled"]


class JobOut(BaseModel):
    id: UUID
    graph: str
    status: JobStatus
    status_detail: str | None = None  # 'llm_busy': AI service busy, retrying
    error_code: str | None
    source_document_id: UUID | None
    offering_id: UUID | None
    result: dict[str, object]
    attempts: int


class UploadAccepted(BaseModel):
    job_id: UUID
    source_document_id: UUID
    duplicate: bool = False
