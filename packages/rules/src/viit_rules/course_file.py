"""Course file completeness (rule 1: code decides what is ready).

Each section of the course file is `done`, `pending` or `missing`:
- done: its source exists and is final (syllabus locked, CO-PO confirmed, plan approved, ...);
- pending: work exists but is not final yet, or the studio does not fill the section;
- missing: nothing exists yet.

A course file can be submitted only when every *required* section is done. Question papers
stay in the sealed exam lane (never copied into a course file); assignments and CO attainment
are outside the studio for now. None of these three is required.

TODO(VIIT) #28: the section list follows no official format yet; replace SECTIONS with the
NBA/NAAC course file contents VIIT uses (order, titles, which are mandatory).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

RULES_VERSION = "course-file-rules-v2"

State = Literal["done", "pending", "missing"]
Source = Literal[
    "course_info",
    "syllabus",
    "course_outcomes",
    "co_po",
    "lesson_plan",
    "timetable",
    "resources",
    "lecture_material",
    "sealed",
    "manual",
]


@dataclass(frozen=True)
class SectionSpec:
    key: str
    title: str
    source: Source
    required: bool = True


SECTIONS: tuple[SectionSpec, ...] = (
    SectionSpec("course_info", "Course information", "course_info"),
    SectionSpec("syllabus", "Syllabus", "syllabus"),
    SectionSpec("course_outcomes", "Course outcomes", "course_outcomes"),
    SectionSpec("co_po", "CO–PO mapping", "co_po"),
    SectionSpec("timetable", "Timetable", "timetable"),
    SectionSpec("lesson_plan", "Lesson plan", "lesson_plan"),
    SectionSpec("resources", "Resources", "resources", required=False),
    SectionSpec("lecture_material", "Lecture material", "lecture_material", required=False),
    SectionSpec("question_papers", "Question papers", "sealed", required=False),
    SectionSpec("assignments", "Assignments", "manual", required=False),
    SectionSpec("attainment", "CO attainment", "manual", required=False),
)


class CourseFileInputs(BaseModel):
    """What exists for the offering (statuses as stored in the database)."""

    faculty_assigned: bool
    syllabus_status: str | None  # draft / confirmed / locked / None
    course_outcome_count: int = 0
    co_po_status: str | None = None  # draft / confirmed / None
    lesson_plan_status: str | None = None  # best plan of the locked syllabus
    timetable_slots: int = 0
    resource_list_status: str | None = None  # best resource list of the syllabus
    lectures_final: int = 0  # lecture materials approved or released
    lectures_in_progress: int = 0  # lecture materials not final yet


class SectionResult(BaseModel):
    key: str
    title: str
    state: State
    required: bool
    reason: str


class CompletenessReport(BaseModel):
    rules_version: str = RULES_VERSION
    complete: bool
    sections: list[SectionResult]


def _state(spec: SectionSpec, x: CourseFileInputs) -> tuple[State, str]:
    match spec.source:
        case "course_info":
            if x.faculty_assigned:
                return "done", "Course, offering and faculty are recorded."
            return "missing", "No faculty is assigned to this offering."
        case "syllabus":
            if x.syllabus_status == "locked":
                return "done", "Syllabus is locked."
            if x.syllabus_status in ("draft", "confirmed"):
                return "pending", f"Syllabus is {x.syllabus_status}; lock it."
            return "missing", "No syllabus yet."
        case "course_outcomes":
            if x.syllabus_status != "locked":
                return ("pending" if x.syllabus_status else "missing"), (
                    "Course outcomes come from the locked syllabus."
                )
            if x.course_outcome_count > 0:
                return "done", f"{x.course_outcome_count} course outcomes."
            return "missing", "The locked syllabus has no course outcomes."
        case "co_po":
            if x.co_po_status == "confirmed":
                return "done", "CO–PO matrix is confirmed."
            if x.co_po_status == "draft":
                return "pending", "CO–PO matrix is a draft; confirm it."
            return "missing", "No CO–PO matrix yet."
        case "timetable":
            if x.timetable_slots > 0:
                return "done", f"{x.timetable_slots} weekly slots."
            return "missing", "No timetable slots for this offering."
        case "lesson_plan":
            if x.lesson_plan_status in ("approved", "released"):
                return "done", f"Lesson plan is {x.lesson_plan_status}."
            if x.lesson_plan_status:
                return (
                    "pending",
                    f"Lesson plan is {x.lesson_plan_status.replace('_', ' ')}; "
                    "it needs HoD approval.",
                )
            return "missing", "No lesson plan yet."
        case "resources":
            if x.resource_list_status in ("approved", "released"):
                return "done", f"Resource list is {x.resource_list_status}."
            if x.resource_list_status:
                return "pending", f"Resource list is {x.resource_list_status.replace('_', ' ')}."
            return "missing", "No resource list yet."
        case "lecture_material":
            if x.lectures_final:
                n = x.lectures_final
                return "done", f"{n} lecture{'s' if n != 1 else ''} approved or released."
            if x.lectures_in_progress:
                n = x.lectures_in_progress
                return "pending", f"{n} lecture{'s' if n != 1 else ''} not approved yet."
            return "missing", "No lecture material yet."
        case "sealed":
            return (
                "pending",
                "Kept in the sealed exam lane (owner and HoD only); not copied into the "
                "course file.",
            )
        case "manual":
            return "pending", "Not produced by the studio yet; add it outside the studio."
    raise AssertionError(spec.source)  # pragma: no cover


def check_completeness(
    inputs: CourseFileInputs, sections: Sequence[SectionSpec] = SECTIONS
) -> CompletenessReport:
    results = []
    for spec in sections:
        state, reason = _state(spec, inputs)
        results.append(
            SectionResult(
                key=spec.key, title=spec.title, state=state, required=spec.required, reason=reason
            )
        )
    complete = all(r.state == "done" for r in results if r.required)
    return CompletenessReport(complete=complete, sections=results)
