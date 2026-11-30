"""Lesson plan, allocation and CO-PO models shared by the rules, worker, API and LLM prompts."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from viit_schemas.syllabus import ValidationIssue

DayType = Literal["working", "holiday", "exam"]
SlotKind = Literal["theory", "lab"]


# ---------------------------------------------------------------- allocation inputs
class TopicRef(BaseModel):
    id: str
    title: str
    hours: float


class UnitRef(BaseModel):
    id: str
    number: int
    title: str
    topics: list[TopicRef]


class CalendarDay(BaseModel):
    date: date
    day_type: DayType
    periods: int


class TimetableSlot(BaseModel):
    weekday: int = Field(ge=1, le=7)  # ISO: 1 = Monday
    start_period: int = Field(ge=1)
    periods: int = Field(default=1, ge=1)
    kind: SlotKind


# ---------------------------------------------------------------- allocation result
class AllocatedSession(BaseModel):
    session_no: int
    date: date
    weekday: int
    start_period: int
    periods: int
    kind: SlotKind
    unit_index: int
    unit_id: str
    topic_ids: list[str]
    is_buffer: bool = False


class UnitAllocation(BaseModel):
    unit_index: int
    unit_id: str
    hours: float
    teaching_sessions: int
    buffer_sessions: int


class AllocationSummary(BaseModel):
    first_date: date | None
    last_date: date | None
    slots_available: int  # theory slots in the teaching window
    lab_slots: int  # reported only; lab sessions are not allocated to topics
    hours_planned: float
    teaching_sessions: int
    buffer_sessions: int
    shortfall_hours: float  # > 0: fewer slots than planned hours
    surplus_slots: int  # > 0: extra slots used as buffer/revision sessions
    units: list[UnitAllocation]
    topic_sessions: dict[str, int]  # topic_id -> number of sessions


class Allocation(BaseModel):
    rules_version: str
    ok: bool  # False: the plan cannot be built (e.g. fewer slots than topics)
    summary: AllocationSummary
    sessions: list[AllocatedSession]
    issues: list[ValidationIssue]


# ---------------------------------------------------------------- plan content
# (AI-drafted, faculty-edited)
class SessionContent(BaseModel):
    """The only fields the AI drafts and faculty edit. Everything else comes from allocation."""

    model_config = ConfigDict(extra="forbid")

    objective: str | None = Field(default=None, max_length=1000)
    method: str | None = Field(default=None, max_length=100)
    activity: str | None = Field(default=None, max_length=1000)
    co_codes: list[str] = Field(default_factory=list, max_length=20)
    references: list[str] = Field(default_factory=list, max_length=10)


class PlanSession(AllocatedSession):
    title: str = ""
    objective: str | None = None
    method: str | None = None
    activity: str | None = None
    co_codes: list[str] = Field(default_factory=list)
    references: list[str] = Field(default_factory=list)


class CourseOutcomeRef(BaseModel):
    code: str
    statement: str


# ---------------------------------------------------------------- CO-PO
class CoPoCell(BaseModel):
    co_code: str
    outcome_code: str  # "PO1".. or "PSO1"..
    level: int | None = Field(default=None, ge=0, le=3)
    justification: str | None = None
    set_by: Literal["ai", "faculty"] = "faculty"
