"""Response schema for prompt `lesson_plan_unit/v1`: content for one unit's sessions only.

Dates, counts and topics are not part of the schema: they come from the allocation and the
model cannot change them.
"""

from __future__ import annotations

from pydantic import BaseModel


class SessionDraft(BaseModel):
    session_no: int | None = None
    objective: str | None = None
    method: str | None = None
    activity: str | None = None
    co_codes: list[str] = []
    references: list[str] = []


class LessonPlanUnitV1(BaseModel):
    sessions: list[SessionDraft] = []
