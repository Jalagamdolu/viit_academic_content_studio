"""Generate the PLACEHOLDER lesson_plan and course_file templates (v1).

    uv run python packages/documents/scripts/make_placeholder_templates.py

These are not VIIT's formats (TODO(VIIT) #2): every page carries the watermark
"SAMPLE – replace with VIIT template". VIIT's real .docx replaces them through the admin
Templates page (a new version, linted, then activated); no code change is needed as long
as it uses the placeholders of viit_documents.template_types.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from pathlib import Path

from docx import Document
from docx.document import Document as DocumentType
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt, RGBColor
from docx.table import Table

ROOT = Path(__file__).resolve().parents[1] / "templates"
WATERMARK = "SAMPLE – replace with VIIT template"
FIXED_TIME = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)


def _new_document(title: str) -> DocumentType:
    doc = Document()
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Cm(29.7), Cm(21.0)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(section, side, Cm(1.5))
    style = doc.styles["Normal"]
    style.font.name = "Carlito"  # metric-compatible with Calibri; installed in Gotenberg
    style.font.size = Pt(10)
    # Watermark on every page (header), plus a banner on page 1.
    header = section.header.paragraphs[0]
    header.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = header.add_run(WATERMARK)
    run.bold = True
    run.font.size = Pt(20)
    run.font.color.rgb = RGBColor(0xC0, 0xC0, 0xC0)
    banner = doc.add_paragraph()
    banner.alignment = WD_ALIGN_PARAGRAPH.CENTER
    b = banner.add_run(f"{WATERMARK}. Placeholder layout, not VIIT's official format.")
    b.italic = True
    b.font.color.rgb = RGBColor(0xA0, 0x00, 0x00)
    doc.add_heading(title, level=1)
    props = doc.core_properties
    props.title, props.author, props.comments = title, "VIIT Content Studio", WATERMARK
    props.created = props.modified = FIXED_TIME
    return doc


def _course_block(doc: DocumentType) -> None:
    lines = [
        "Course: {{ course.code }} – {{ course.title }} (credits: {{ course.credits }})",
        "Department: {{ course.department }}    Regulation: {{ course.regulation }}",
        "Academic year: {{ course.academic_year }}    Semester: {{ course.semester }}    "
        "Section: {{ course.section }}",
        "Faculty: {{ course.faculty }}",
    ]
    for line in lines:
        doc.add_paragraph(line)


def _table(doc: DocumentType, header: Sequence[str], loop: str, cells: Sequence[str]) -> Table:
    """Header row, then a docxtpl row loop: {%tr for ... %} / cells / {%tr endfor %}."""
    table = doc.add_table(rows=4, cols=len(header))
    table.style = "Table Grid"
    for i, text in enumerate(header):
        table.cell(0, i).text = text
        for r in table.cell(0, i).paragraphs[0].runs:
            r.bold = True
    table.cell(1, 0).text = "{%tr for " + loop + " %}"
    for i, text in enumerate(cells):
        table.cell(2, i).text = text
    table.cell(3, 0).text = "{%tr endfor %}"
    return table  # type: ignore[no-any-return]


def _co_po(doc: DocumentType) -> None:
    doc.add_heading("CO–PO mapping", level=2)
    # Outcome columns repeat with {%tc %}; the loop tags need cells of their own.
    table = doc.add_table(rows=5, cols=4)
    table.style = "Table Grid"
    for i, text in enumerate(
        ["CO", "{%tc for o in co_po.outcomes %}", "{{ o }}", "{%tc endfor %}"]
    ):
        table.cell(0, i).text = text
    table.cell(1, 0).text = "{%tr for r in co_po.rows %}"
    for i, text in enumerate(
        ["{{ r.co }}", "{%tc for l in r.levels %}", "{{ l }}", "{%tc endfor %}"]
    ):
        table.cell(2, i).text = text
    table.cell(3, 0).text = "{%tr endfor %}"
    for i, text in enumerate(
        ["Average", "{%tc for a in co_po.averages %}", "{{ a }}", "{%tc endfor %}"]
    ):
        table.cell(4, i).text = text
    doc.add_paragraph("Levels: 3 high, 2 medium, 1 low, - none. Average: {{ co_po.method }}.")


def _outcomes(doc: DocumentType) -> None:
    doc.add_heading("Course outcomes", level=2)
    _table(doc, ["CO", "Statement"], "o in course_outcomes", ["{{ o.code }}", "{{ o.statement }}"])


def _sessions(doc: DocumentType) -> None:
    doc.add_heading("Session plan", level=2)
    _table(
        doc,
        [
            "#",
            "Date",
            "Day",
            "Period",
            "Unit",
            "Topics",
            "Objective",
            "Method",
            "COs",
            "Activity",
            "References",
        ],
        "s in sessions",
        [
            "{{ s.no }}",
            "{{ s.date }}",
            "{{ s.day }}",
            "{{ s.period }}",
            "{{ s.unit }}",
            "{{ s.topics }}",
            "{{ s.objective }}",
            "{{ s.method }}",
            "{{ s.cos }}",
            "{{ s.activity }}",
            "{{ s.references }}",
        ],
    )


def lesson_plan() -> DocumentType:
    doc = _new_document("Lesson plan")
    _course_block(doc)
    doc.add_paragraph(
        "Plan version {{ plan.version }} – {{ plan.status }}. Approved by {{ plan.approved_by }} "
        "on {{ plan.approved_on }}. Sessions: {{ total_sessions }}."
    )
    _outcomes(doc)
    _co_po(doc)
    _sessions(doc)
    doc.add_paragraph("Generated on {{ generated_on }} (template {{ template_version }}).")
    return doc


def course_file() -> DocumentType:
    doc = _new_document("Course file")
    _course_block(doc)
    doc.add_paragraph(
        "Course file version {{ approval.version }} – {{ approval.status }}. "
        "Approved by {{ approval.approved_by }} on {{ approval.approved_on }}."
    )
    doc.add_heading("Contents", level=2)
    _table(
        doc,
        ["Section", "State", "Note"],
        "c in sections",
        ["{{ c.title }}", "{{ c.state }}", "{{ c.note }}"],
    )
    doc.add_heading("Syllabus", level=2)
    _table(
        doc,
        ["Unit", "Title", "Hours", "Topics"],
        "u in units",
        ["{{ u.number }}", "{{ u.title }}", "{{ u.hours }}", "{{ u.topics }}"],
    )
    doc.add_paragraph("Text books:")
    doc.add_paragraph("{%p for b in textbooks %}")
    doc.add_paragraph("{{ b }}")
    doc.add_paragraph("{%p endfor %}")
    doc.add_paragraph("Reference books:")
    doc.add_paragraph("{%p for b in reference_books %}")
    doc.add_paragraph("{{ b }}")
    doc.add_paragraph("{%p endfor %}")
    _outcomes(doc)
    _co_po(doc)
    doc.add_heading("Timetable", level=2)
    _table(
        doc,
        ["Day", "Period", "Periods", "Kind"],
        "t in timetable",
        ["{{ t.day }}", "{{ t.period }}", "{{ t.periods }}", "{{ t.kind }}"],
    )
    _sessions(doc)
    doc.add_heading("Question papers, assignments, attainment", level=2)
    doc.add_paragraph("Pending: these sections are added by later modules.")
    doc.add_paragraph("Generated on {{ generated_on }} (template {{ template_version }}).")
    return doc


def question_paper() -> DocumentType:
    """Sealed lane: every page says CONFIDENTIAL + the paper id via {{ watermark }}."""
    doc = _new_document("Question paper")
    header = doc.sections[0].header
    mark = header.add_paragraph()
    mark.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = mark.add_run("{{ watermark }}")
    run.bold = True
    run.font.color.rgb = RGBColor(0xA0, 0x00, 0x00)
    _course_block(doc)
    doc.add_paragraph(
        "Paper version {{ paper.version }} \u2013 {{ paper.status }}. Time: {{ paper.duration }}. "
        "Maximum marks: {{ paper.total_marks }}."
    )
    doc.add_paragraph("{%p for part in parts %}")
    doc.add_heading("{{ part.name }}", level=2)
    doc.add_paragraph("{{ part.instructions }}")
    table = doc.add_table(rows=4, cols=5)
    table.style = "Table Grid"
    for i, text in enumerate(["Q", "Question", "Marks", "CO", "Bloom"]):
        table.cell(0, i).text = text
    table.cell(1, 0).text = "{%tr for q in part.questions %}"
    for i, text in enumerate(
        ["{{ q.no }}", "{{ q.text }}", "{{ q.marks }}", "{{ q.co }}", "{{ q.bloom }}"]
    ):
        table.cell(2, i).text = text
    table.cell(3, 0).text = "{%tr endfor %}"
    doc.add_paragraph("{%p endfor %}")
    doc.add_paragraph("Generated on {{ generated_on }}.")
    return doc


def lecture_material(with_answers: bool = False) -> DocumentType:
    """v1 printed the answers; v2 (with_answers=False) does not: the key is a separate file."""
    doc = _new_document("Lecture notes")
    _course_block(doc)
    doc.add_paragraph(
        "Topic: {{ lecture.topic }} (unit {{ lecture.unit }}). Version {{ lecture.version }} "
        "\u2013 {{ lecture.status }}."
    )
    doc.add_heading("Notes", level=2)
    doc.add_paragraph("{%p for s in notes %}")
    doc.add_heading("{{ s.heading }}", level=3)
    doc.add_paragraph("{{ s.body }}")
    doc.add_paragraph("Sources: {{ s.sources }}")
    doc.add_paragraph("{%p endfor %}")
    doc.add_heading("Slide outline", level=2)
    doc.add_paragraph("{%p for sl in slides %}")
    doc.add_paragraph("{{ sl.no }}. {{ sl.title }}")
    doc.add_paragraph("{%p for b in sl.bullets %}")
    doc.add_paragraph("\u2022 {{ b }}")
    doc.add_paragraph("{%p endfor %}")
    doc.add_paragraph("{%p endfor %}")
    doc.add_heading("Quiz", level=2)
    doc.add_paragraph("{%p for q in quiz %}")
    doc.add_paragraph("{{ q.no }}. {{ q.question }}")
    doc.add_paragraph("{%p for o in q.options %}")
    doc.add_paragraph("    {{ o }}")
    doc.add_paragraph("{%p endfor %}")
    if with_answers:
        doc.add_paragraph("Answer: {{ q.answer }}. {{ q.explanation }}")
    doc.add_paragraph("{%p endfor %}")
    _table(
        doc,
        ["Key", "Document", "Page"],
        "s in sources",
        ["{{ s.key }}", "{{ s.document }}", "{{ s.page }}"],
    )
    doc.add_paragraph("Generated on {{ generated_on }}.")
    return doc


def lecture_notes_v1() -> DocumentType:
    return lecture_material(with_answers=True)


def lecture_notes_v2() -> DocumentType:
    return lecture_material(with_answers=False)


def lecture_answer_key() -> DocumentType:
    """Faculty/HoD only: never delivered to Drive or Forms (repo-only, not admin-uploadable)."""
    doc = _new_document("Quiz answer key")
    mark = doc.sections[0].header.add_paragraph()
    mark.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = mark.add_run("ANSWER KEY - faculty and HoD only, do not share with students")
    run.bold = True
    run.font.color.rgb = RGBColor(0xA0, 0x00, 0x00)
    _course_block(doc)
    doc.add_paragraph("Topic: {{ lecture.topic }}. Version {{ lecture.version }}.")
    doc.add_paragraph("{%p for q in quiz %}")
    doc.add_paragraph("{{ q.no }}. {{ q.question }}")
    doc.add_paragraph("Answer: {{ q.answer }}. {{ q.explanation }}")
    doc.add_paragraph("{%p endfor %}")
    doc.add_paragraph("Generated on {{ generated_on }}.")
    return doc


def main() -> None:
    import sys

    if sys.argv[1:] == ["answer-key"]:
        for name, build in (
            ("lecture_material/v2", lecture_notes_v2),
            ("lecture_answer_key/v1", lecture_answer_key),
        ):
            path = ROOT / name / "template.docx"
            path.parent.mkdir(parents=True, exist_ok=True)
            build().save(str(path))
            print(f"wrote {path.relative_to(ROOT.parent)}")
        return
    for name, build in (
        ("lesson_plan", lesson_plan),
        ("course_file", course_file),
        ("question_paper", question_paper),
        ("lecture_material", lecture_notes_v1),
    ):
        path = ROOT / name / "v1" / "template.docx"
        path.parent.mkdir(parents=True, exist_ok=True)
        build().save(str(path))
        print(f"wrote {path.relative_to(ROOT.parent)}")


if __name__ == "__main__":
    main()
