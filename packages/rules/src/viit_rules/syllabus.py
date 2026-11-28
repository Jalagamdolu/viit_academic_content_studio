"""Syllabus checks (rule 1: AI drafts, code decides).

Each check produces issues with an exact reason and a path the review screen can attach
to a row. Errors block confirmation; warnings are shown but do not block.

TODO(VIIT): confirm against VIIT's syllabus format, e.g. whether hours are printed per
topic or only per unit, and whether lab courses have units at all.
"""

from __future__ import annotations

import re

from viit_schemas.syllabus import Severity, SyllabusContent, ValidationIssue, ValidationReport

RULES_VERSION = "syllabus-rules-v1"
HOURS_TOLERANCE = 0.01

E, W = Severity.ERROR, Severity.WARNING


def normalize_code(code: str | None) -> str:
    """'23cs-1101 ' -> '23CS1101' (case, spaces and dashes ignored)."""
    return re.sub(r"[\s\-_/.]", "", code or "").upper()


def _fmt(hours: float) -> str:
    return f"{hours:g}"


def check_units(content: SyllabusContent) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    if not content.units:
        issues.append(ValidationIssue(code="NO_UNITS", severity=E, message="No units found."))
        return issues
    for i, unit in enumerate(content.units):
        if unit.number is None:
            issues.append(
                ValidationIssue(
                    code="UNIT_NUMBER_MISSING",
                    severity=E,
                    path=f"units[{i}]",
                    message=f"Unit in position {i + 1} has no number.",
                )
            )
        if not unit.title.strip():
            issues.append(
                ValidationIssue(
                    code="UNIT_TITLE_MISSING",
                    severity=E,
                    path=f"units[{i}]",
                    message=f"Unit {unit.number or i + 1} has no title.",
                )
            )
        if not unit.topics:
            issues.append(
                ValidationIssue(
                    code="UNIT_HAS_NO_TOPICS",
                    severity=E,
                    path=f"units[{i}]",
                    message=f"Unit {unit.number or i + 1} has no topics.",
                )
            )
    numbers = [u.number for u in content.units]
    if all(n is not None for n in numbers):
        expected = list(range(1, len(numbers) + 1))
        if numbers != expected:
            shown = ", ".join(str(n) for n in numbers)
            issues.append(
                ValidationIssue(
                    code="UNIT_NUMBERS_NOT_CONTINUOUS",
                    severity=E,
                    path="units",
                    message=(f"Unit numbers must run 1 to {len(numbers)} in order; found {shown}."),
                )
            )
    return issues


def check_topic_hours(content: SyllabusContent) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for i, unit in enumerate(content.units):
        label = unit.number or i + 1
        for j, topic in enumerate(unit.topics):
            path = f"units[{i}].topics[{j}]"
            if not topic.title.strip():
                issues.append(
                    ValidationIssue(
                        code="TOPIC_TITLE_MISSING",
                        severity=E,
                        path=path,
                        message=f"Unit {label}, topic {j + 1} has no title.",
                    )
                )
            if topic.hours is None:
                issues.append(
                    ValidationIssue(
                        code="TOPIC_HOURS_MISSING",
                        severity=E,
                        path=path,
                        message=f"Unit {label}, topic {j + 1} has no planned hours.",
                    )
                )
            elif topic.hours <= 0:
                issues.append(
                    ValidationIssue(
                        code="TOPIC_HOURS_NOT_POSITIVE",
                        severity=E,
                        path=path,
                        message=(
                            f"Unit {label}, topic {j + 1} has {_fmt(topic.hours)} hours; "
                            "hours must be more than 0."
                        ),
                    )
                )
        topic_hours = [t.hours for t in unit.topics]
        if unit.hours is not None and topic_hours and all(h is not None for h in topic_hours):
            total = sum(h for h in topic_hours if h is not None)
            if abs(total - unit.hours) > HOURS_TOLERANCE:
                issues.append(
                    ValidationIssue(
                        code="UNIT_HOURS_MISMATCH",
                        severity=E,
                        path=f"units[{i}]",
                        message=(
                            f"Unit {label}: topic hours add up to {_fmt(total)}, "
                            f"but the unit shows {_fmt(unit.hours)}."
                        ),
                    )
                )
    return issues


def check_total_hours(content: SyllabusContent) -> list[ValidationIssue]:
    all_hours = [t.hours for u in content.units for t in u.topics]
    if not all_hours or any(h is None for h in all_hours):
        return []  # missing hours are already reported per topic
    total = sum(h for h in all_hours if h is not None)
    if content.printed_total_hours is None:
        return [
            ValidationIssue(
                code="TOTAL_HOURS_NOT_PRINTED",
                severity=W,
                path="printed_total_hours",
                message=(
                    f"The document has no printed total; topic hours add up to {_fmt(total)}. "
                    "Check this against the regulation."
                ),
            )
        ]
    if abs(total - content.printed_total_hours) > HOURS_TOLERANCE:
        return [
            ValidationIssue(
                code="TOTAL_HOURS_MISMATCH",
                severity=E,
                path="printed_total_hours",
                message=(
                    f"Topic hours add up to {_fmt(total)}, but the printed total is "
                    f"{_fmt(content.printed_total_hours)}."
                ),
            )
        ]
    return []


def check_course_outcomes(content: SyllabusContent) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    if not content.course_outcomes:
        return [
            ValidationIssue(
                code="NO_COURSE_OUTCOMES",
                severity=E,
                path="course_outcomes",
                message="At least one course outcome is required.",
            )
        ]
    seen: dict[str, int] = {}
    for i, co in enumerate(content.course_outcomes):
        path = f"course_outcomes[{i}]"
        code = co.code.strip().upper()
        if not code:
            issues.append(
                ValidationIssue(
                    code="CO_CODE_MISSING",
                    severity=E,
                    path=path,
                    message=f"Course outcome {i + 1} has no code.",
                )
            )
        elif code in seen:
            issues.append(
                ValidationIssue(
                    code="CO_CODE_DUPLICATE",
                    severity=E,
                    path=path,
                    message=(
                        f"{co.code} appears more than once (also at position {seen[code] + 1})."
                    ),
                )
            )
        else:
            seen[code] = i
        if not co.statement.strip():
            issues.append(
                ValidationIssue(
                    code="CO_STATEMENT_MISSING",
                    severity=E,
                    path=path,
                    message=f"{co.code or f'Course outcome {i + 1}'} has no statement.",
                )
            )
    return issues


def check_course_code(
    content: SyllabusContent,
    expected_course_code: str | None,
    text_layer: str | None,
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    if expected_course_code:
        found = normalize_code(content.course_code)
        expected = normalize_code(expected_course_code)
        if not found:
            issues.append(
                ValidationIssue(
                    code="COURSE_CODE_NOT_FOUND",
                    severity=W,
                    path="course_code",
                    message=(
                        "No course code was found; this offering's course is "
                        f"{expected_course_code}."
                    ),
                )
            )
        elif found != expected:
            issues.append(
                ValidationIssue(
                    code="COURSE_CODE_MISMATCH",
                    severity=W,
                    path="course_code",
                    message=(
                        f"The document's course code {content.course_code} does not match this "
                        f"offering's course {expected_course_code}. Is this the right syllabus?"
                    ),
                )
            )
    if (
        text_layer
        and content.course_code
        and normalize_code(content.course_code) not in normalize_code(text_layer)
    ):
        issues.append(
            ValidationIssue(
                code="COURSE_CODE_NOT_IN_TEXT",
                severity=W,
                path="course_code",
                message=(
                    f"The extracted course code {content.course_code} does not appear in the "
                    "PDF's text. Check it against the document."
                ),
            )
        )
    return issues


def validate_syllabus(
    content: SyllabusContent,
    *,
    expected_course_code: str | None = None,
    text_layer: str | None = None,
) -> ValidationReport:
    """Run every syllabus check. `text_layer` is only used for cross-checks (None if scanned)."""
    issues = [
        *check_course_code(content, expected_course_code, text_layer),
        *check_units(content),
        *check_topic_hours(content),
        *check_total_hours(content),
        *check_course_outcomes(content),
    ]
    passed = not any(i.severity == Severity.ERROR for i in issues)
    return ValidationReport(rules_version=RULES_VERSION, passed=passed, issues=issues)
