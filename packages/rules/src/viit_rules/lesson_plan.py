"""Lesson plan checks (rule 1: AI drafts the content, code decides).

Structural checks compare the plan with its allocation, so dates, counts and topic
assignment can never drift from what allocate() produced. Content checks keep the AI (and
faculty) inside the syllabus: known CO codes, references from the syllabus's books, a
method from the configured list, an objective for every session.

Every issue carries `unit` (index) when it belongs to one unit, so the workflow can repair
only the failing units.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from viit_schemas.lesson_plan import Allocation, PlanSession, UnitRef
from viit_schemas.syllabus import Severity, ValidationIssue, ValidationReport

RULES_VERSION = "lesson-plan-rules-v1"
E, W = Severity.ERROR, Severity.WARNING


def _norm(text: str) -> str:
    return " ".join(text.split()).casefold()


def check_structure(
    allocation: Allocation, sessions: Sequence[PlanSession], units: Sequence[UnitRef]
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    by_no = {s.session_no: s for s in sessions}
    for a in allocation.sessions:
        s = by_no.get(a.session_no)
        path = f"sessions[{a.session_no - 1}]"
        if s is None:
            issues.append(
                ValidationIssue(
                    code="SESSION_MISSING",
                    severity=E,
                    path=path,
                    unit=a.unit_index,
                    message=f"Session {a.session_no} is missing.",
                )
            )
            continue
        if (s.date, s.start_period, s.periods) != (a.date, a.start_period, a.periods):
            issues.append(
                ValidationIssue(
                    code="SESSION_DATE_MISMATCH",
                    severity=E,
                    path=path,
                    unit=a.unit_index,
                    message=f"Session {a.session_no} must be on {a.date} "
                    f"(period {a.start_period}), "
                    f"as allocated; it shows {s.date} (period {s.start_period}).",
                )
            )
        if (
            s.unit_index != a.unit_index
            or list(s.topic_ids) != list(a.topic_ids)
            or s.is_buffer != a.is_buffer
        ):
            issues.append(
                ValidationIssue(
                    code="SESSION_TOPICS_CHANGED",
                    severity=E,
                    path=path,
                    unit=a.unit_index,
                    message=(
                        f"Session {a.session_no}'s unit and topics are fixed by the allocation."
                    ),
                )
            )
    extra = sorted(set(by_no) - {a.session_no for a in allocation.sessions})
    for no in extra:
        issues.append(
            ValidationIssue(
                code="UNEXPECTED_SESSION",
                severity=E,
                path=f"sessions[{no - 1}]",
                unit=by_no[no].unit_index,
                message=f"Session {no} is not in the allocation.",
            )
        )
    # per-unit counts
    want = Counter(a.unit_index for a in allocation.sessions)
    have = Counter(s.unit_index for s in sessions)
    for ui, u in enumerate(units):
        if want[ui] != have[ui]:
            issues.append(
                ValidationIssue(
                    code="UNIT_SESSION_COUNT_MISMATCH",
                    severity=E,
                    path=f"units[{ui}]",
                    unit=ui,
                    message=f"Unit {u.number} should have {want[ui]} sessions; it has {have[ui]}.",
                )
            )
    # topic coverage and unit membership
    covered = {t for s in sessions for t in s.topic_ids}
    topic_unit = {t.id: ui for ui, u in enumerate(units) for t in u.topics}
    for ui, u in enumerate(units):
        for j, t in enumerate(u.topics):
            if t.id not in covered:
                issues.append(
                    ValidationIssue(
                        code="TOPIC_NOT_COVERED",
                        severity=E,
                        path=f"units[{ui}].topics[{j}]",
                        unit=ui,
                        message=f"Topic '{t.title}' (unit {u.number}) has no session.",
                    )
                )
    for s in sessions:
        for topic_id in s.topic_ids:
            if topic_unit.get(topic_id, s.unit_index) != s.unit_index:
                issues.append(
                    ValidationIssue(
                        code="TOPIC_FROM_OTHER_UNIT",
                        severity=E,
                        path=f"sessions[{s.session_no - 1}]",
                        unit=s.unit_index,
                        message=f"Session {s.session_no} lists a topic from another unit.",
                    )
                )
    return issues


def check_content(
    sessions: Sequence[PlanSession],
    *,
    co_codes: Sequence[str],
    textbooks: Sequence[str],
    methods: Sequence[str],
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    known_cos = {c.strip().upper() for c in co_codes}
    books = {_norm(b) for b in textbooks}
    allowed = {_norm(m) for m in methods}
    for s in sessions:
        path, label = f"sessions[{s.session_no - 1}]", f"Session {s.session_no} ({s.date})"
        if not (s.objective or "").strip():
            issues.append(
                ValidationIssue(
                    code="OBJECTIVE_MISSING",
                    severity=E,
                    path=path,
                    unit=s.unit_index,
                    message=f"{label} has no objective.",
                )
            )
        if not s.method or _norm(s.method) not in allowed:
            issues.append(
                ValidationIssue(
                    code="METHOD_NOT_ALLOWED",
                    severity=E,
                    path=path,
                    unit=s.unit_index,
                    message=(
                        f"{label}: method '{s.method or ''}' is not one of: {', '.join(methods)}."
                    ),
                )
            )
        if not s.co_codes:
            issues.append(
                ValidationIssue(
                    code="SESSION_HAS_NO_CO",
                    severity=E,
                    path=path,
                    unit=s.unit_index,
                    message=f"{label} lists no course outcome.",
                )
            )
        for code in s.co_codes:
            if code.strip().upper() not in known_cos:
                issues.append(
                    ValidationIssue(
                        code="UNKNOWN_CO_CODE",
                        severity=E,
                        path=path,
                        unit=s.unit_index,
                        message=(
                            f"{label} lists {code}, which is not a course outcome of this syllabus."
                        ),
                    )
                )
        for ref in s.references:
            if _norm(ref) not in books:
                issues.append(
                    ValidationIssue(
                        code="REFERENCE_NOT_IN_SYLLABUS",
                        severity=E,
                        path=path,
                        unit=s.unit_index,
                        message=(
                            f"{label} cites a book that is not in the syllabus's "
                            "textbooks or references."
                        ),
                    )
                )
    return issues


def check_co_coverage(
    sessions: Sequence[PlanSession], co_codes: Sequence[str]
) -> list[ValidationIssue]:
    used = {c.strip().upper() for s in sessions for c in s.co_codes}
    return [
        ValidationIssue(
            code="CO_NOT_COVERED",
            severity=E,
            path=f"course_outcomes/{co}",
            message=f"{co} is not addressed by any session.",
        )
        for co in co_codes
        if co.strip().upper() not in used
    ]


def validate_lesson_plan(
    allocation: Allocation,
    sessions: Sequence[PlanSession],
    units: Sequence[UnitRef],
    *,
    co_codes: Sequence[str],
    textbooks: Sequence[str],
    methods: Sequence[str],
) -> ValidationReport:
    issues = [
        *check_structure(allocation, sessions, units),
        *check_content(sessions, co_codes=co_codes, textbooks=textbooks, methods=methods),
        *check_co_coverage(sessions, co_codes),
    ]
    passed = not any(i.severity == E for i in issues)
    return ValidationReport(rules_version=RULES_VERSION, passed=passed, issues=issues)


def failing_units(report: ValidationReport) -> list[int]:
    return sorted({i.unit for i in report.issues if i.severity == E and i.unit is not None})
