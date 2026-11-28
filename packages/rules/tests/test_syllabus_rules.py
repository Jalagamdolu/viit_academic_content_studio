"""Unit tests for every syllabus rule (pass and fail cases)."""

from __future__ import annotations

from typing import Any

import pytest
from viit_rules.syllabus import normalize_code, validate_syllabus
from viit_schemas.syllabus import Severity, SyllabusContent


def content(**overrides: Any) -> SyllabusContent:
    """A syllabus that passes every rule; override parts to break one rule at a time."""
    base: dict[str, Any] = {
        "course_code": "TST101",
        "course_title": "Data Structures",
        "printed_total_hours": 10,
        "units": [
            {
                "number": 1,
                "title": "Arrays",
                "hours": 6,
                "topics": [{"title": "Intro", "hours": 2}, {"title": "Search", "hours": 4}],
            },
            {
                "number": 2,
                "title": "Lists",
                "hours": 4,
                "topics": [{"title": "Linked lists", "hours": 4}],
            },
        ],
        "course_outcomes": [
            {"code": "CO1", "statement": "Use arrays."},
            {"code": "CO2", "statement": "Use lists."},
        ],
    }
    base.update(overrides)
    return SyllabusContent.model_validate(base)


def codes(c: SyllabusContent, **kwargs: Any) -> set[str]:
    return {i.code for i in validate_syllabus(c, **kwargs).issues}


def test_valid_syllabus_passes_with_no_issues() -> None:
    report = validate_syllabus(content(), expected_course_code="TST101")
    assert report.passed
    assert report.issues == []
    assert report.rules_version == "syllabus-rules-v1"


# ---------------------------------------------------------------- units
def test_no_units() -> None:
    report = validate_syllabus(content(units=[]))
    assert not report.passed
    assert "NO_UNITS" in {i.code for i in report.issues}


def test_unit_numbers_must_be_continuous() -> None:
    units = content().model_dump()["units"]
    units[1]["number"] = 3
    report = validate_syllabus(content(units=units))
    issue = next(i for i in report.issues if i.code == "UNIT_NUMBERS_NOT_CONTINUOUS")
    assert issue.severity == Severity.ERROR
    assert issue.message == "Unit numbers must run 1 to 2 in order; found 1, 3."


def test_unit_numbers_out_of_order() -> None:
    units = content().model_dump()["units"]
    units[0]["number"], units[1]["number"] = 2, 1
    assert "UNIT_NUMBERS_NOT_CONTINUOUS" in codes(content(units=units))


def test_unit_number_missing() -> None:
    units = content().model_dump()["units"]
    units[1]["number"] = None
    found = codes(content(units=units))
    assert "UNIT_NUMBER_MISSING" in found
    assert "UNIT_NUMBERS_NOT_CONTINUOUS" not in found  # one clear reason, not two


def test_unit_title_missing_and_no_topics() -> None:
    units = content().model_dump()["units"]
    units[1] = {"number": 2, "title": " ", "hours": None, "topics": []}
    found = codes(content(units=units, printed_total_hours=6))
    assert {"UNIT_TITLE_MISSING", "UNIT_HAS_NO_TOPICS"} <= found


# ---------------------------------------------------------------- topic hours
@pytest.mark.parametrize(
    ("hours", "code"),
    [
        (None, "TOPIC_HOURS_MISSING"),
        (0, "TOPIC_HOURS_NOT_POSITIVE"),
        (-2, "TOPIC_HOURS_NOT_POSITIVE"),
    ],
)
def test_topic_hours_must_be_positive(hours: float | None, code: str) -> None:
    units = content().model_dump()["units"]
    units[0]["topics"][1]["hours"] = hours
    units[0]["hours"] = None
    report = validate_syllabus(content(units=units, printed_total_hours=None))
    issue = next(i for i in report.issues if i.code == code)
    assert issue.path == "units[0].topics[1]"
    assert not report.passed


def test_topic_title_missing() -> None:
    units = content().model_dump()["units"]
    units[1]["topics"][0]["title"] = ""
    assert "TOPIC_TITLE_MISSING" in codes(content(units=units))


def test_unit_hours_must_match_topic_hours() -> None:
    units = content().model_dump()["units"]
    units[0]["hours"] = 7
    report = validate_syllabus(content(units=units))
    issue = next(i for i in report.issues if i.code == "UNIT_HOURS_MISMATCH")
    assert issue.message == "Unit 1: topic hours add up to 6, but the unit shows 7."


# ---------------------------------------------------------------- total hours
def test_total_must_match_printed_total() -> None:
    report = validate_syllabus(content(printed_total_hours=12))
    issue = next(i for i in report.issues if i.code == "TOTAL_HOURS_MISMATCH")
    assert issue.severity == Severity.ERROR
    assert issue.message == "Topic hours add up to 10, but the printed total is 12."


def test_fractional_hours_within_tolerance() -> None:
    units = content().model_dump()["units"]
    units[0]["topics"][0]["hours"] = 1.5
    units[0]["topics"][1]["hours"] = 4.5
    assert validate_syllabus(content(units=units)).passed


def test_missing_printed_total_is_flagged_but_does_not_block() -> None:
    report = validate_syllabus(content(printed_total_hours=None))
    assert report.passed
    issue = next(i for i in report.issues if i.code == "TOTAL_HOURS_NOT_PRINTED")
    assert issue.severity == Severity.WARNING
    assert "add up to 10" in issue.message


# ---------------------------------------------------------------- course outcomes
def test_at_least_one_co() -> None:
    report = validate_syllabus(content(course_outcomes=[]))
    assert not report.passed
    assert "NO_COURSE_OUTCOMES" in {i.code for i in report.issues}


def test_co_codes_unique_case_insensitive() -> None:
    cos = [{"code": "CO1", "statement": "a"}, {"code": "co1", "statement": "b"}]
    report = validate_syllabus(content(course_outcomes=cos))
    issue = next(i for i in report.issues if i.code == "CO_CODE_DUPLICATE")
    assert issue.path == "course_outcomes[1]"
    assert issue.message == "co1 appears more than once (also at position 1)."


def test_co_code_and_statement_required() -> None:
    cos = [{"code": "", "statement": ""}]
    assert {"CO_CODE_MISSING", "CO_STATEMENT_MISSING"} <= codes(content(course_outcomes=cos))


# ---------------------------------------------------------------- course code
def test_course_code_mismatch_is_a_warning() -> None:
    report = validate_syllabus(content(course_code="TST999"), expected_course_code="TST101")
    assert report.passed
    issue = next(i for i in report.issues if i.code == "COURSE_CODE_MISMATCH")
    assert issue.severity == Severity.WARNING


def test_course_code_formatting_differences_are_ignored() -> None:
    assert (
        validate_syllabus(content(course_code="tst-101"), expected_course_code="TST 101").issues
        == []
    )


def test_course_code_not_found() -> None:
    assert "COURSE_CODE_NOT_FOUND" in codes(
        content(course_code=None), expected_course_code="TST101"
    )


def test_course_code_cross_checked_against_text_layer() -> None:
    assert "COURSE_CODE_NOT_IN_TEXT" in codes(content(), text_layer="Syllabus for ABC200 ...")
    assert codes(content(), text_layer="Course: TST-101 Data Structures") == set()


def test_scanned_pdf_skips_text_cross_check() -> None:
    assert codes(content(), text_layer=None) == set()


def test_normalize_code() -> None:
    assert normalize_code(" 23cs-11.01 ") == "23CS1101"
    assert normalize_code(None) == ""


def test_errors_and_warnings_properties() -> None:
    report = validate_syllabus(content(printed_total_hours=None, course_outcomes=[]))
    assert [i.code for i in report.errors] == ["NO_COURSE_OUTCOMES"]
    assert [i.code for i in report.warnings] == ["TOTAL_HOURS_NOT_PRINTED"]
