"""Request/response models for identity and academic structure (Phase 2 endpoints)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

RoleName = Literal["faculty", "hod", "iqac", "admin"]

ACADEMIC_YEAR_PATTERN = r"^\d{4}-\d{2}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------- identity
class RoleOut(BaseModel):
    role: RoleName
    department_id: UUID | None = None
    department_code: str | None = None


class MeOut(BaseModel):
    id: UUID
    email: str
    full_name: str
    roles: list[RoleOut]


# ---------------------------------------------------------------- departments
class DepartmentIn(_Strict):
    code: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=200)


class DepartmentUpdate(_Strict):
    code: str | None = Field(default=None, min_length=1, max_length=20)
    name: str | None = Field(default=None, min_length=1, max_length=200)


class DepartmentOut(BaseModel):
    id: UUID
    code: str
    name: str


# ---------------------------------------------------------------- courses
class CourseIn(_Strict):
    department_id: UUID
    program_id: UUID | None = None
    regulation_id: UUID
    code: str = Field(min_length=1, max_length=20)
    title: str = Field(min_length=1, max_length=300)
    credits: float | None = Field(default=None, ge=0, le=40)


class CourseUpdate(_Strict):
    program_id: UUID | None = None
    code: str | None = Field(default=None, min_length=1, max_length=20)
    title: str | None = Field(default=None, min_length=1, max_length=300)
    credits: float | None = Field(default=None, ge=0, le=40)


class CourseOut(BaseModel):
    id: UUID
    department_id: UUID
    program_id: UUID | None
    regulation_id: UUID
    code: str
    title: str
    credits: float | None


# ---------------------------------------------------------------- offerings
class OfferingIn(_Strict):
    course_id: UUID
    academic_year: str = Field(pattern=ACADEMIC_YEAR_PATTERN)
    semester: int = Field(ge=1, le=8)
    section: str = Field(min_length=1, max_length=10)
    faculty_id: UUID | None = None
    calendar_id: UUID | None = None


class OfferingUpdate(_Strict):
    section: str | None = Field(default=None, min_length=1, max_length=10)
    faculty_id: UUID | None = None
    calendar_id: UUID | None = None


class OfferingOut(BaseModel):
    id: UUID
    course_id: UUID
    department_id: UUID
    academic_year: str
    semester: int
    section: str
    faculty_id: UUID | None
    calendar_id: UUID | None
