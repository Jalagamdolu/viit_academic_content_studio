from __future__ import annotations

import pytest
from viit_rules.course_file import SECTIONS, CourseFileInputs, check_completeness

READY = CourseFileInputs(
    faculty_assigned=True,
    syllabus_status="locked",
    course_outcome_count=5,
    co_po_status="confirmed",
    lesson_plan_status="approved",
    timetable_slots=4,
)


def states(inputs: CourseFileInputs) -> dict[str, str]:
    return {s.key: s.state for s in check_completeness(inputs).sections}


def test_everything_final_is_complete_and_later_modules_pending() -> None:
    report = check_completeness(READY)
    assert report.complete
    assert states(READY) == {
        "course_info": "done",
        "syllabus": "done",
        "course_outcomes": "done",
        "co_po": "done",
        "timetable": "done",
        "lesson_plan": "done",
        "resources": "missing",
        "lecture_material": "missing",
        "question_papers": "pending",
        "assignments": "pending",
        "attainment": "pending",
    }
    assert [s.key for s in report.sections] == [s.key for s in SECTIONS]


def test_nothing_yet_is_missing() -> None:
    s = states(CourseFileInputs(faculty_assigned=False, syllabus_status=None))
    for key in ("course_info", "syllabus", "course_outcomes", "co_po", "timetable", "lesson_plan"):
        assert s[key] == "missing", key


@pytest.mark.parametrize(
    ("change", "key", "state"),
    [
        ({"syllabus_status": "draft"}, "syllabus", "pending"),
        ({"syllabus_status": "confirmed"}, "syllabus", "pending"),
        ({"syllabus_status": "confirmed"}, "course_outcomes", "pending"),
        ({"course_outcome_count": 0}, "course_outcomes", "missing"),
        ({"co_po_status": "draft"}, "co_po", "pending"),
        ({"co_po_status": None}, "co_po", "missing"),
        ({"lesson_plan_status": "draft"}, "lesson_plan", "pending"),
        ({"lesson_plan_status": "submitted"}, "lesson_plan", "pending"),
        ({"lesson_plan_status": "changes_requested"}, "lesson_plan", "pending"),
        ({"lesson_plan_status": "released"}, "lesson_plan", "done"),
        ({"lesson_plan_status": None}, "lesson_plan", "missing"),
        ({"timetable_slots": 0}, "timetable", "missing"),
        ({"faculty_assigned": False}, "course_info", "missing"),
    ],
)
def test_each_section_state(change: dict[str, object], key: str, state: str) -> None:
    inputs = READY.model_copy(update=change)
    report = check_completeness(inputs)
    assert states(inputs)[key] == state
    # a required section that is not done blocks completeness; done keeps it complete
    assert report.complete is (state == "done")


@pytest.mark.parametrize(
    ("change", "state", "reason"),
    [
        ({}, "missing", "No lecture material yet."),
        ({"lectures_in_progress": 2}, "pending", "2 lectures not approved yet."),
        (
            {"lectures_final": 1, "lectures_in_progress": 3},
            "done",
            "1 lecture approved or released.",
        ),
    ],
)
def test_lecture_material_is_optional(change: dict[str, object], state: str, reason: str) -> None:
    report = check_completeness(READY.model_copy(update=change))
    section = next(s for s in report.sections if s.key == "lecture_material")
    assert (section.state, section.reason, section.required) == (state, reason, False)
    assert report.complete
