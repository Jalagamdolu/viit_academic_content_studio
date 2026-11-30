"""Template lint, rendering (values read back with python-docx) and mapping."""

from __future__ import annotations

import datetime as dt
import io
from decimal import Decimal

import pytest
from docx import Document
from viit_documents.lint import lint_template
from viit_documents.mapping import (
    SourceApproval,
    SourceCell,
    SourceCoPo,
    SourceCourse,
    SourceSession,
    co_po_table,
    lesson_plan_doc,
    natural_key,
)
from viit_documents.render import RenderError, render_docx
from viit_documents.template_types import sample_data
from viit_documents.templates import TEMPLATES_ROOT, read_repo_template


def docx_with(*paragraphs: str) -> bytes:
    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def all_text(data: bytes) -> str:
    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.extend(c.text for c in row.cells)
    for section in doc.sections:
        parts.extend(p.text for p in section.header.paragraphs)
    return "\n".join(parts)


LESSON_PLAN_MINIMUM = (
    "{{ course.code }}",
    "{{ plan.version }}",
    "{%p for s in sessions %}",
    "{{ s.topics }}",
    "{%p endfor %}",
    "{{ co_po.method }}",
)


@pytest.mark.parametrize("template_type", ["lesson_plan", "course_file"])
def test_built_in_placeholders_pass_the_lint(template_type: str) -> None:
    data = read_repo_template(f"repo:{template_type}/v1/template.docx")
    report = lint_template(template_type, data)  # type: ignore[arg-type]
    assert report.passed, report.issues
    assert set(report.required) <= set(report.placeholders)
    assert "SAMPLE – replace with VIIT template" in all_text(data)


def test_minimal_template_passes() -> None:
    report = lint_template("lesson_plan", docx_with(*LESSON_PLAN_MINIMUM))
    assert report.passed and report.issues == []
    assert report.placeholders == ["co_po", "course", "plan", "sessions"]


def test_missing_required_placeholder() -> None:
    report = lint_template("lesson_plan", docx_with("{{ course.code }}", "{{ plan.version }}"))
    assert not report.passed
    assert {(i.code, i.field) for i in report.issues} == {
        ("MISSING_REQUIRED", "co_po"),
        ("MISSING_REQUIRED", "sessions"),
    }


def test_extra_unknown_placeholder() -> None:
    report = lint_template("lesson_plan", docx_with(*LESSON_PLAN_MINIMUM, "{{ principal_name }}"))
    assert not report.passed
    assert [(i.code, i.field) for i in report.issues] == [("UNKNOWN_PLACEHOLDER", "principal_name")]


@pytest.mark.parametrize(
    "broken",
    ["{{ course.code ", "{% for s in sessions %}{{ s.no }}", "{{ course.code }}}} {% endif %}"],
)
def test_broken_placeholder(broken: str) -> None:
    report = lint_template("lesson_plan", docx_with(*LESSON_PLAN_MINIMUM, broken))
    assert not report.passed
    assert report.issues[0].code == "BROKEN_PLACEHOLDER"


def test_render_failure_is_reported() -> None:
    # parses, uses known names, but the attribute does not exist on the data
    report = lint_template("lesson_plan", docx_with(*LESSON_PLAN_MINIMUM, "{{ course.dean }}"))
    assert not report.passed and report.issues[0].code == "RENDER_FAILED"


def test_render_reads_back_values_and_escapes_xml() -> None:
    data = read_repo_template("repo:lesson_plan/v1/template.docx")
    doc = sample_data("lesson_plan").model_copy(deep=True)
    doc.course.title = "Data & Structures <Intro>"  # type: ignore[attr-defined]
    text = all_text(render_docx(data, doc))
    assert "SAMPLE101 – Data & Structures <Intro>" in text
    assert "Sample topic 1" in text and "Sample topic 2" in text
    assert "{{" not in text and "{%" not in text


def test_render_rejects_unknown_fields() -> None:
    with pytest.raises(RenderError):
        render_docx(docx_with("{{ nothing.here }}"), {})


def test_repo_paths_cannot_escape_the_templates_folder() -> None:
    with pytest.raises(ValueError, match="invalid"):
        read_repo_template("repo:../../pyproject.toml")
    assert (TEMPLATES_ROOT / "lesson_plan" / "v1" / "template.docx").is_file()


# ---------------------------------------------------------------- mapping
COURSE = SourceCourse(
    code="CS201",
    title="Data Structures",
    credits=Decimal("3.0"),
    department="Computer Science",
    regulation="R23",
    academic_year="2026-27",
    semester=3,
    section="A",
    faculty="Faculty A",
)


def test_co_po_table_orders_naturally_and_formats_levels() -> None:
    table = co_po_table(
        SourceCoPo(
            course_outcomes=["CO2", "CO1"],
            outcomes=["PO10", "PSO1", "PO2", "PO1"],
            cells=[
                SourceCell(co="CO1", outcome="PO1", level=3),
                SourceCell(co="CO1", outcome="PO10", level=0),
                SourceCell(co="CO2", outcome="PSO1", level=2),
            ],
            averages={"PO1": 3.0, "PO2": None, "PO10": None, "PSO1": 2.0},
            method="mean_nonzero",
        )
    )
    assert table.outcomes == ["PO1", "PO2", "PO10", "PSO1"]
    assert [r.co for r in table.rows] == ["CO1", "CO2"]
    assert table.rows[0].levels == ["3", "-", "-", "-"]
    assert table.rows[1].levels == ["-", "-", "-", "2"]
    assert table.averages == ["3.00", "-", "-", "2.00"]
    assert table.method == "mean of non-zero levels"
    assert sorted(["PO12", "PO3", "PSO2", "PSO1"], key=natural_key) == [
        "PO3",
        "PO12",
        "PSO1",
        "PSO2",
    ]


def test_lesson_plan_doc_formats_sessions() -> None:
    doc = lesson_plan_doc(
        course=COURSE,
        approval=SourceApproval(
            version=2,
            status="approved",
            approved_by="HoD",
            approved_at=dt.datetime(2026, 12, 1, 9, tzinfo=dt.UTC),
        ),
        course_outcomes=[("CO1", "Explain arrays.")],
        co_po=SourceCoPo(
            course_outcomes=["CO1"], outcomes=["PO1"], cells=[], averages={}, method="max"
        ),
        sessions=[
            SourceSession(session_no=2, is_buffer=True),
            SourceSession(
                session_no=1,
                planned_date=dt.date(2027, 1, 4),
                weekday=1,
                period=2,
                unit_number=1,
                topics=["Arrays", "Search"],
                co_codes=["CO2", "CO1"],
                book_references=["T1"],
            ),
        ],
        generated_on=dt.date(2026, 12, 1),
        template_version="v1",
    )
    first, second = doc.sessions
    assert (first.no, first.date, first.day, first.topics, first.cos) == (
        "1",
        "04-01-2027",
        "Mon",
        "Arrays; Search",
        "CO1, CO2",
    )
    assert second.topics == "Buffer / revision"
    assert doc.plan.approved_on == "01-12-2026" and doc.course.credits == "3"
    assert doc.total_sessions == "2"
