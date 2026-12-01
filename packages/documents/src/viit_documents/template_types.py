"""Template types: the data each Word template receives (rule 4: templates format, code fills).

One Pydantic schema per template type. Its top-level fields are the docxtpl placeholders a
template may use; `REQUIRED` lists the ones every template of that type must use (the lint
refuses a template without them). Fields are pre-formatted strings, so a template never
does maths or date formatting: averages, dates and totals come from viit_rules/the worker.

Swapping in VIIT's real .docx needs no code change as long as it uses these names.
TODO(VIIT) #29: confirm the fields VIIT's lesson plan and course file formats need.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

TemplateType = Literal["lesson_plan", "course_file", "question_paper", "lecture_material"]
# Admin-uploadable types. The question paper template lives in the repo only (sealed lane).
AdminTemplateType = Literal["lesson_plan", "course_file", "lecture_material"]
TEMPLATE_TYPES: tuple[AdminTemplateType, ...] = (
    "lesson_plan",
    "course_file",
    "lecture_material",
)


class CourseInfo(BaseModel):
    code: str
    title: str
    credits: str = ""
    department: str
    regulation: str = ""
    academic_year: str
    semester: str
    section: str
    faculty: str


class OutcomeRow(BaseModel):
    code: str
    statement: str


class SessionRow(BaseModel):
    no: str
    date: str  # dd-mm-yyyy
    day: str  # Mon, Tue, ...
    period: str
    kind: str  # theory / lab / tutorial
    unit: str
    topics: str
    objective: str
    method: str
    cos: str  # "CO1, CO2"
    activity: str
    references: str


class CoPoRow(BaseModel):
    co: str
    levels: list[str]  # one per outcome column; "-" for 0


class CoPoTable(BaseModel):
    outcomes: list[str]  # PO1..PO12, PSO1..
    rows: list[CoPoRow]
    averages: list[str]  # one per outcome column, already rounded by viit_rules
    method: str  # averaging method, e.g. "mean of non-zero levels"


class ApprovalInfo(BaseModel):
    version: str
    status: str
    submitted_by: str = ""
    approved_by: str = ""
    approved_on: str = ""
    released_on: str = ""


class UnitRow(BaseModel):
    number: str
    title: str
    hours: str
    topics: str  # "Topic A (3 h); Topic B (2 h)"


class TimetableRow(BaseModel):
    day: str
    period: str
    periods: str
    kind: str


class SectionRow(BaseModel):
    title: str
    state: str  # done / pending / missing
    note: str = ""


class LessonPlanDoc(BaseModel):
    course: CourseInfo
    plan: ApprovalInfo
    course_outcomes: list[OutcomeRow]
    co_po: CoPoTable
    sessions: list[SessionRow]
    total_sessions: str
    generated_on: str
    template_version: str = ""


class CourseFileDoc(BaseModel):
    course: CourseInfo
    approval: ApprovalInfo
    sections: list[SectionRow]
    units: list[UnitRow]
    course_outcomes: list[OutcomeRow]
    co_po: CoPoTable
    sessions: list[SessionRow]
    timetable: list[TimetableRow]
    textbooks: list[str] = Field(default_factory=list)
    reference_books: list[str] = Field(default_factory=list)
    generated_on: str
    template_version: str = ""


class PaperQuestionRow(BaseModel):
    no: str
    text: str
    marks: str
    co: str
    bloom: str


class PaperPart(BaseModel):
    name: str
    instructions: str
    questions: list[PaperQuestionRow]


class PaperInfo(BaseModel):
    version: str
    duration: str  # "60 minutes"
    total_marks: str
    status: str
    synthetic: bool


class QuestionPaperDoc(BaseModel):
    course: CourseInfo
    paper: PaperInfo
    parts: list[PaperPart]
    watermark: str  # e.g. "CONFIDENTIAL - question paper 1a2b3c4d v1 - SYNTHETIC"
    generated_on: str


class NoteSectionRow(BaseModel):
    heading: str
    body: str
    sources: str  # "S1, S3"


class SlideRow(BaseModel):
    no: str
    title: str
    bullets: list[str]


class QuizRow(BaseModel):
    no: str
    question: str
    options: list[str]  # "A. ...", "B. ..."
    answer: str  # "B"
    explanation: str


class SourceRow(BaseModel):
    key: str
    document: str
    page: str


class LectureInfo(BaseModel):
    topic: str
    unit: str
    version: str
    status: str


class LectureMaterialDoc(BaseModel):
    course: CourseInfo
    approval: ApprovalInfo
    lecture: LectureInfo
    notes: list[NoteSectionRow]
    slides: list[SlideRow]
    quiz: list[QuizRow]
    sources: list[SourceRow]
    generated_on: str
    template_version: str = ""


SCHEMAS: dict[TemplateType, type[BaseModel]] = {
    "lesson_plan": LessonPlanDoc,
    "course_file": CourseFileDoc,
    "question_paper": QuestionPaperDoc,
    "lecture_material": LectureMaterialDoc,
}

# Placeholders every template of the type must use (else the lint refuses it).
REQUIRED: dict[TemplateType, frozenset[str]] = {
    "lesson_plan": frozenset({"course", "plan", "co_po", "sessions"}),
    "course_file": frozenset(
        {"course", "approval", "sections", "units", "course_outcomes", "co_po", "sessions"}
    ),
    "question_paper": frozenset({"course", "paper", "parts", "watermark"}),
    "lecture_material": frozenset({"course", "lecture", "notes", "slides", "quiz", "sources"}),
}


def allowed_fields(template_type: TemplateType) -> frozenset[str]:
    return frozenset(SCHEMAS[template_type].model_fields)


# ---------------------------------------------------------------- sample data (lint render)
def _sample_course() -> CourseInfo:
    return CourseInfo(
        code="SAMPLE101",
        title="Sample Course",
        credits="3",
        department="Sample Department",
        regulation="R-SAMPLE",
        academic_year="2026-27",
        semester="3",
        section="A",
        faculty="Sample Faculty",
    )


def _sample_co_po() -> CoPoTable:
    return CoPoTable(
        outcomes=["PO1", "PO2", "PSO1"],
        rows=[CoPoRow(co="CO1", levels=["3", "-", "2"]), CoPoRow(co="CO2", levels=["2", "1", "-"])],
        averages=["2.50", "1.00", "2.00"],
        method="mean of non-zero levels",
    )


def _sample_sessions() -> list[SessionRow]:
    return [
        SessionRow(
            no=str(i),
            date=f"0{i}-07-2026",
            day="Mon",
            period="2",
            kind="theory",
            unit="1",
            topics=f"Sample topic {i}",
            objective="Sample objective",
            method="Lecture",
            cos="CO1",
            activity="Sample activity",
            references="T1",
        )
        for i in (1, 2)
    ]


def sample_data(template_type: TemplateType) -> BaseModel:
    """Synthetic data used to render a template once during lint."""
    approval = ApprovalInfo(version="1", status="approved", approved_by="Sample HoD")
    outcomes = [
        OutcomeRow(code="CO1", statement="Sample outcome one"),
        OutcomeRow(code="CO2", statement="Sample outcome two"),
    ]
    if template_type == "lecture_material":
        return LectureMaterialDoc(
            course=_sample_course(),
            approval=approval,
            lecture=LectureInfo(topic="Sample topic", unit="1", version="1", status="approved"),
            notes=[NoteSectionRow(heading="Sample heading", body="Sample text.", sources="S1")],
            slides=[SlideRow(no="1", title="Sample slide", bullets=["Point one", "Point two"])],
            quiz=[
                QuizRow(
                    no="1",
                    question="Sample question?",
                    options=["A. one", "B. two", "C. three", "D. four"],
                    answer="B",
                    explanation="Sample explanation.",
                )
            ],
            sources=[SourceRow(key="S1", document="Sample notes.pdf", page="3")],
            generated_on="01-07-2026",
        )
    if template_type == "question_paper":
        return QuestionPaperDoc(
            course=_sample_course(),
            paper=PaperInfo(
                version="1",
                duration="60 minutes",
                total_marks="20",
                status="approved",
                synthetic=True,
            ),
            parts=[
                PaperPart(
                    name="Part A",
                    instructions="Answer all questions.",
                    questions=[
                        PaperQuestionRow(
                            no="1", text="Sample question?", marks="2", co="CO1", bloom="L1"
                        )
                    ],
                )
            ],
            watermark="CONFIDENTIAL - SAMPLE",
            generated_on="01-07-2026",
        )
    if template_type == "lesson_plan":
        return LessonPlanDoc(
            course=_sample_course(),
            plan=approval,
            course_outcomes=outcomes,
            co_po=_sample_co_po(),
            sessions=_sample_sessions(),
            total_sessions="2",
            generated_on="01-07-2026",
            template_version="sample",
        )
    return CourseFileDoc(
        course=_sample_course(),
        approval=approval,
        sections=[
            SectionRow(title="Syllabus", state="done"),
            SectionRow(title="Question papers", state="pending", note="Module 2"),
        ],
        units=[UnitRow(number="1", title="Sample unit", hours="6", topics="Sample topic (6 h)")],
        course_outcomes=outcomes,
        co_po=_sample_co_po(),
        sessions=_sample_sessions(),
        timetable=[TimetableRow(day="Mon", period="2", periods="1", kind="theory")],
        textbooks=["T1. Sample Author, Sample Book, 2020."],
        reference_books=[],
        generated_on="01-07-2026",
        template_version="sample",
    )
