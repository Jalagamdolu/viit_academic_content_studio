"""Template mapping: database values -> template-type data (viit_documents.template_types).

The worker loads rows into the Source* models below and calls `lesson_plan_doc` /
`course_file_doc`. Everything a template shows is formatted here (dates, levels, lists), so
templates stay pure layout and swapping VIIT's real .docx needs no code change.
Numbers are never computed here: CO-PO averages come from the confirmed matrix (viit_rules).
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable, Sequence
from decimal import Decimal

from pydantic import BaseModel, Field

from viit_documents.template_types import (
    ApprovalInfo,
    CoPoRow,
    CoPoTable,
    CourseFileDoc,
    CourseInfo,
    LessonPlanDoc,
    OutcomeRow,
    SectionRow,
    SessionRow,
    TimetableRow,
    UnitRow,
)

DAYS = ("", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")  # ISO weekday 1..7
METHOD_LABELS = {
    "mean_nonzero": "mean of non-zero levels",
    "mean_all": "mean of all levels",
    "max": "highest level",
}


class SourceCourse(BaseModel):
    code: str
    title: str
    credits: Decimal | None = None
    department: str
    regulation: str = ""
    academic_year: str
    semester: int
    section: str
    faculty: str


class SourceApproval(BaseModel):
    version: int
    status: str
    submitted_by: str = ""
    approved_by: str = ""
    approved_at: dt.datetime | None = None
    released_at: dt.datetime | None = None


class SourceCell(BaseModel):
    co: str
    outcome: str
    level: int


class SourceCoPo(BaseModel):
    course_outcomes: list[str]
    outcomes: list[str]
    cells: list[SourceCell]
    averages: dict[str, float | None]
    method: str


class SourceSession(BaseModel):
    session_no: int
    planned_date: dt.date | None = None
    weekday: int | None = None
    period: int | None = None
    slot_kind: str = "theory"
    unit_number: int | None = None
    topics: list[str] = Field(default_factory=list)
    title: str = ""
    objective: str | None = None
    method: str | None = None
    co_codes: list[str] = Field(default_factory=list)
    activity: str | None = None
    book_references: list[str] = Field(default_factory=list)
    is_buffer: bool = False


class SourceUnit(BaseModel):
    number: int
    title: str
    hours: Decimal | None = None
    topics: list[tuple[str, Decimal | None]] = Field(default_factory=list)


class SourceSlot(BaseModel):
    weekday: int
    start_period: int
    periods: int
    kind: str


def natural_key(code: str) -> tuple[str, int, str]:
    """PO2 before PO10; POs before PSOs."""
    m = re.match(r"^([A-Za-z]+)(\d+)(.*)$", code)
    if not m:
        return (code, 0, "")
    return (m.group(1).upper(), int(m.group(2)), m.group(3))


def fmt_date(value: dt.date | dt.datetime | None) -> str:
    return value.strftime("%d-%m-%Y") if value else ""


def fmt_hours(value: Decimal | float | None) -> str:
    return "" if value is None else f"{float(value):g}"


def _join(items: Iterable[str], sep: str = ", ") -> str:
    return sep.join(i for i in items if i)


def course_info(c: SourceCourse) -> CourseInfo:
    return CourseInfo(
        code=c.code,
        title=c.title,
        credits=fmt_hours(c.credits),
        department=c.department,
        regulation=c.regulation,
        academic_year=c.academic_year,
        semester=str(c.semester),
        section=c.section,
        faculty=c.faculty,
    )


def approval_info(a: SourceApproval) -> ApprovalInfo:
    return ApprovalInfo(
        version=str(a.version),
        status=a.status.replace("_", " "),
        submitted_by=a.submitted_by,
        approved_by=a.approved_by,
        approved_on=fmt_date(a.approved_at),
        released_on=fmt_date(a.released_at),
    )


def co_po_table(m: SourceCoPo) -> CoPoTable:
    outcomes = sorted(m.outcomes, key=natural_key)
    levels = {(c.co, c.outcome): c.level for c in m.cells}
    rows = [
        CoPoRow(
            co=co,
            levels=[str(levels[(co, o)]) if levels.get((co, o)) else "-" for o in outcomes],
        )
        for co in sorted(m.course_outcomes, key=natural_key)
    ]
    averages = ["-" if m.averages.get(o) is None else f"{m.averages[o]:.2f}" for o in outcomes]
    return CoPoTable(
        outcomes=outcomes,
        rows=rows,
        averages=averages,
        method=METHOD_LABELS.get(m.method, m.method),
    )


def session_rows(sessions: Sequence[SourceSession]) -> list[SessionRow]:
    out = []
    for s in sorted(sessions, key=lambda x: x.session_no):
        topics = _join(s.topics, "; ") or s.title
        if s.is_buffer:
            topics = _join(["Buffer / revision", topics], ": ") if topics else "Buffer / revision"
        out.append(
            SessionRow(
                no=str(s.session_no),
                date=fmt_date(s.planned_date),
                day=DAYS[s.weekday] if s.weekday and 1 <= s.weekday <= 7 else "",
                period="" if s.period is None else str(s.period),
                kind=s.slot_kind,
                unit="" if s.unit_number is None else str(s.unit_number),
                topics=topics,
                objective=s.objective or "",
                method=s.method or "",
                cos=_join(sorted(s.co_codes, key=natural_key)),
                activity=s.activity or "",
                references=_join(s.book_references),
            )
        )
    return out


def outcome_rows(outcomes: Sequence[tuple[str, str]]) -> list[OutcomeRow]:
    return [OutcomeRow(code=c, statement=s) for c, s in outcomes]


def lesson_plan_doc(
    *,
    course: SourceCourse,
    approval: SourceApproval,
    course_outcomes: Sequence[tuple[str, str]],
    co_po: SourceCoPo,
    sessions: Sequence[SourceSession],
    generated_on: dt.date,
    template_version: str,
) -> LessonPlanDoc:
    return LessonPlanDoc(
        course=course_info(course),
        plan=approval_info(approval),
        course_outcomes=outcome_rows(course_outcomes),
        co_po=co_po_table(co_po),
        sessions=session_rows(sessions),
        total_sessions=str(len(sessions)),
        generated_on=fmt_date(generated_on),
        template_version=template_version,
    )


def course_file_doc(
    *,
    course: SourceCourse,
    approval: SourceApproval,
    sections: Sequence[tuple[str, str, str]],  # (title, state, note)
    units: Sequence[SourceUnit],
    course_outcomes: Sequence[tuple[str, str]],
    co_po: SourceCoPo,
    sessions: Sequence[SourceSession],
    timetable: Sequence[SourceSlot],
    textbooks: Sequence[str],
    reference_books: Sequence[str],
    generated_on: dt.date,
    template_version: str,
) -> CourseFileDoc:
    return CourseFileDoc(
        course=course_info(course),
        approval=approval_info(approval),
        sections=[SectionRow(title=t, state=s, note=n) for t, s, n in sections],
        units=[
            UnitRow(
                number=str(u.number),
                title=u.title,
                hours=fmt_hours(u.hours),
                topics=_join(
                    (f"{t} ({fmt_hours(h)} h)" if h is not None else t for t, h in u.topics), "; "
                ),
            )
            for u in sorted(units, key=lambda x: x.number)
        ],
        course_outcomes=outcome_rows(course_outcomes),
        co_po=co_po_table(co_po),
        sessions=session_rows(sessions),
        timetable=[
            TimetableRow(
                day=DAYS[s.weekday] if 1 <= s.weekday <= 7 else "",
                period=str(s.start_period),
                periods=str(s.periods),
                kind=s.kind,
            )
            for s in sorted(timetable, key=lambda x: (x.weekday, x.start_period))
        ],
        textbooks=list(textbooks),
        reference_books=list(reference_books),
        generated_on=fmt_date(generated_on),
        template_version=template_version,
    )
