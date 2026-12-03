"""Streamlit demo core: the real rules on the stored sample answers, approvals, access, limits.

No network and no AI: CachedAsk replays samples/cached.json; link checks are faked except
for the SSRF guard, which refuses private addresses before any request."""

from __future__ import annotations

import io
from typing import Any

import demo_core as c
import pytest
from docx import Document
from viit_schemas.lesson_plan import CoPoCell
from viit_schemas.llm.co_po_suggestion import CoPoSuggestionV1

SEED = c.load_seed()
CACHED = c.load_cached()
ASK = c.CachedAsk(CACHED)
PDF = c.SYLLABUS_PDF.read_bytes()


@pytest.fixture(scope="module")
def content() -> Any:
    return c.extract_syllabus(ASK, PDF)


def test_sample_syllabus_passes_the_rules(content: Any) -> None:
    assert content.course_code == "TST101"
    assert len(content.units) == 5
    assert c.syllabus_report(content, PDF, "TST101").passed


def test_sample_co_po_keeps_only_valid_cells_and_averages_in_code(content: Any) -> None:
    cells = c.suggest_co_po(ASK, content, SEED["outcomes"])
    averages, report = c.co_po_check(cells, content, SEED["outcomes"])
    assert report.passed
    assert set(averages) == {o["code"] for o in SEED["outcomes"]}


def test_invalid_co_po_suggestions_are_dropped(content: Any) -> None:
    class Bad:
        def __call__(self, *a: Any, **k: Any) -> CoPoSuggestionV1:
            return CoPoSuggestionV1.model_validate(
                {"mappings": [
                    {"co_code": "CO1", "outcome_code": "PO1", "level": 3},
                    {"co_code": "CO1", "outcome_code": "PO1", "level": 1},  # duplicate
                    {"co_code": "CO9", "outcome_code": "PO1", "level": 2},  # unknown CO
                    {"co_code": "CO2", "outcome_code": "PO1", "level": 7},  # bad level
                ]}
            )  # fmt: skip

    cells = c.suggest_co_po(Bad(), content, SEED["outcomes"])
    assert [(x.co_code, x.outcome_code, x.level) for x in cells] == [("CO1", "PO1", 3)]


def test_sample_lesson_plan_is_allocated_by_code_and_passes(content: Any) -> None:
    alloc = c.allocate_plan(content, SEED)
    assert alloc.ok
    drafts: dict[str, Any] = {}
    for i in range(len(content.units)):
        drafts |= c.draft_unit(ASK, content, alloc, i, SEED["methods"])
    assert c.plan_report(alloc, content, drafts, SEED["methods"]).passed
    empty = c.plan_report(alloc, content, {}, SEED["methods"])
    assert not empty.passed  # undrafted sessions block submission


def test_sample_paper_follows_the_python_plan(content: Any) -> None:
    ctx = c.paper_context(content, SEED)
    questions = c.draft_paper(ASK, ctx, {})
    report, redo, _ = c.review_paper(ctx, questions)
    assert report.passed and redo == []
    assert [q["marks"] for q in questions.values()] == [2, 2, 2, 2, 6, 6]
    questions["A1"]["tagged_bloom"] = "L6"  # the blind tagger disagrees with the plan
    assert "A1" in c.review_paper(ctx, questions)[1]


def test_sample_lecture_passes_after_its_repair_round(content: Any) -> None:
    topic = content.units[0].topics[0].title
    sources = c.retrieve(
        c.notes_chunks(c.NOTES_PDF.read_bytes()), f"{topic} {content.units[0].title}", "x"
    )
    first = c.draft_lecture(ASK, content, 0, topic, sources)
    notes = [i.message for i in c.lecture_report(first, sources).errors]
    fixed = c.draft_lecture(ASK, content, 0, topic, sources, notes, attempt=1)
    assert c.lecture_report(fixed, sources).passed


def test_sample_resources_meet_the_list_rules(content: Any) -> None:
    items = []
    for i in range(len(content.units)):
        taken = {c.dedupe_key(x["url"]) for x in items}
        picked = c.rank_unit(ASK, content, i, CACHED["candidates"][f"unit-{i}"], taken)
        assert 3 <= len(picked) <= 6
        items += [p | {"link_status": "ok"} for p in picked]
    assert c.resources_report(items, len(content.units)).passed
    broken = [items[0] | {"link_status": "broken"}, *items[1:]]
    assert not c.resources_report(broken, len(content.units)).passed


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1/", "http://169.254.169.254/latest/meta-data/", "http://10.0.0.1/"]
)
def test_ssrf_guard_refuses_private_addresses(url: str) -> None:
    assert c.check_links([url]) == ["blocked"]


def test_access_rules() -> None:
    assert not c.can_view("IQAC", "question_paper", "approved")
    assert c.can_view("HoD", "question_paper", "draft")
    assert not c.can_view("IQAC", "lesson_plan", "submitted")
    assert c.can_view("IQAC", "lesson_plan", "approved")
    assert not c.can_view("IQAC", "lecture", "approved")  # lecture material: never IQAC
    assert c.can_view("IQAC", "syllabus", "confirmed")
    assert not c.can_edit("HoD", "draft")
    assert not c.can_edit("Faculty", "submitted")


def test_approval_flow() -> None:
    it = c.Item(status="draft")
    with pytest.raises(c.DemoError, match="rule errors"):
        c.transition("lesson_plan", it, "submit", "Faculty", rules_passed=False)
    with pytest.raises(c.DemoError, match="HoD approval"):
        c.transition("lesson_plan", it, "confirm", "Faculty", rules_passed=True)
    with pytest.raises(c.DemoError, match="Only faculty"):
        c.transition("lesson_plan", it, "submit", "HoD", rules_passed=True)
    c.transition("lesson_plan", it, "submit", "Faculty", rules_passed=True)
    with pytest.raises(c.DemoError, match="Only the HoD"):
        c.transition("lesson_plan", it, "approve", "Faculty", rules_passed=True)
    with pytest.raises(c.DemoError, match="comment is required"):
        c.transition("lesson_plan", it, "request_changes", "HoD", rules_passed=True)
    c.transition("lesson_plan", it, "request_changes", "HoD", rules_passed=True, comment="Fix 3")
    assert it.status == "changes_requested"
    c.transition("lesson_plan", it, "submit", "Faculty", rules_passed=True)
    c.transition("lesson_plan", it, "approve", "HoD", rules_passed=True)
    assert it.status == "approved"
    c.transition("lesson_plan", it, "new_version", "Faculty", rules_passed=True)
    assert (it.status, it.version) == ("draft", 2)


def test_no_self_approval() -> None:
    it = c.Item(status="submitted", submitted_by=c.USERS["HoD"])
    with pytest.raises(c.DemoError, match="own work"):
        c.transition("lesson_plan", it, "approve", "HoD", rules_passed=True)


def test_syllabus_is_confirmed_by_faculty_without_the_hod() -> None:
    it = c.Item(status="draft")
    c.transition("syllabus", it, "confirm", "Faculty", rules_passed=True)
    assert it.status == "confirmed"


def test_ai_limits_per_session_and_per_day() -> None:
    counter = {"used": 0}
    ask = c.BudgetedAsk(ASK, counter, c.DailyBudget(limit=100))
    for _ in range(c.SESSION_AI_LIMIT):
        ask(c.CO_PO_SUGGESTION_V1, {}, CoPoSuggestionV1, key="matrix")
    with pytest.raises(c.DemoError, match="10 AI calls"):
        ask(c.CO_PO_SUGGESTION_V1, {}, CoPoSuggestionV1, key="matrix")
    day = c.BudgetedAsk(ASK, {"used": 0}, c.DailyBudget(limit=1))
    day(c.CO_PO_SUGGESTION_V1, {}, CoPoSuggestionV1, key="matrix")
    with pytest.raises(c.DemoError, match="for today"):
        day(c.CO_PO_SUGGESTION_V1, {}, CoPoSuggestionV1, key="matrix")


def test_uploads_are_checked() -> None:
    with pytest.raises(c.DemoError, match="not a PDF"):
        c.pdf_pages(b"MZ\x90\x00 not a pdf")
    with pytest.raises(c.DemoError, match="2 MB"):
        c.pdf_pages(b"%PDF-" + b"0" * c.MAX_UPLOAD_BYTES)


def test_paper_download_is_watermarked(content: Any) -> None:
    ctx = c.paper_context(content, SEED)
    data = c.question_paper_docx(ctx, c.draft_paper(ASK, ctx, {}), "hod_demo (HoD)")
    doc = Document(io.BytesIO(data))
    header = doc.sections[0].header.paragraphs[0].text
    assert "CONFIDENTIAL" in header and "hod_demo (HoD)" in header
    assert "hod_demo" in doc.sections[0].footer.paragraphs[0].text


def test_answer_key_is_a_separate_file(content: Any) -> None:
    cells = [CoPoCell(co_code="CO1", outcome_code="PO1", level=2)]
    assert c.co_po_docx(content, cells, ["PO1"], {"PO1": 2.0})
    topic = content.units[0].topics[0].title
    sources = c.retrieve(c.notes_chunks(c.NOTES_PDF.read_bytes()), topic, "x")
    material = c.draft_lecture(ASK, content, 0, topic, sources)
    notes = Document(io.BytesIO(c.lecture_docx("t", material, sources, answers=False)))
    text = "\n".join(p.text for p in notes.paragraphs)
    assert "Answer key" not in text
    key = Document(io.BytesIO(c.lecture_docx("t", material, sources, answers=True)))
    assert "Faculty only" in " ".join(p.text for p in key.paragraphs)
