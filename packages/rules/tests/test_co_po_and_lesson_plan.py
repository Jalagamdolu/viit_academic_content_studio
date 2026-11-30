from __future__ import annotations

from datetime import date, timedelta

import pytest
from viit_rules.allocation import allocate
from viit_rules.co_po import compute_averages, validate_matrix
from viit_rules.lesson_plan import failing_units, validate_lesson_plan
from viit_schemas.lesson_plan import (
    CalendarDay,
    CoPoCell,
    PlanSession,
    TimetableSlot,
    TopicRef,
    UnitRef,
)


# ---------------------------------------------------------------- CO-PO
def cell(co: str, out: str, level: int | None) -> CoPoCell:
    return CoPoCell(co_code=co, outcome_code=out, level=level)


GRID = [
    cell("CO1", "PO1", 3),
    cell("CO1", "PO2", 0),
    cell("CO1", "PSO1", 2),
    cell("CO2", "PO1", 2),
    cell("CO2", "PO2", 0),
    cell("CO2", "PSO1", 1),
    cell("CO3", "PO1", 2),
    cell("CO3", "PO2", 1),
    cell("CO3", "PSO1", 0),
]
OUTCOMES = ["PO1", "PO2", "PSO1"]


def test_mean_of_nonzero_levels_is_the_default() -> None:
    assert compute_averages(GRID, OUTCOMES) == {"PO1": 2.33, "PO2": 1.0, "PSO1": 1.5}


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        ("mean_all", {"PO1": 2.33, "PO2": 0.33, "PSO1": 1.0}),
        ("max", {"PO1": 3.0, "PO2": 1.0, "PSO1": 2.0}),
    ],
)
def test_other_methods(method: str, expected: dict[str, float]) -> None:
    assert compute_averages(GRID, OUTCOMES, method=method) == expected


def test_unlinked_po_has_no_average_and_rounding_is_half_up() -> None:
    cells = [
        cell("CO1", "PO1", 1),
        cell("CO2", "PO1", 2),
        cell("CO3", "PO1", 2),
        cell("CO1", "PO9", 0),
    ]
    assert compute_averages(cells, ["PO1", "PO9"]) == {"PO1": 1.67, "PO9": None}
    with pytest.raises(ValueError):
        compute_averages(cells, ["PO1"], method="median")


def test_matrix_must_be_complete_and_known() -> None:
    assert validate_matrix(GRID, ["CO1", "CO2", "CO3"], OUTCOMES).passed
    missing = validate_matrix(GRID[:-1], ["CO1", "CO2", "CO3"], OUTCOMES)
    assert not missing.passed and missing.issues[0].code == "LEVEL_MISSING"
    bad = validate_matrix(
        [*GRID, cell("CO9", "PO1", 1), cell("CO1", "PO1", 2)], ["CO1", "CO2", "CO3"], OUTCOMES
    )
    assert {"UNKNOWN_CO", "DUPLICATE_CELL"} <= {i.code for i in bad.issues}


def test_co_linked_to_nothing_is_a_warning() -> None:
    cells = [cell("CO1", "PO1", 0), cell("CO2", "PO1", 2)]
    report = validate_matrix(cells, ["CO1", "CO2"], ["PO1"])
    assert report.passed and [i.code for i in report.issues] == ["CO_MAPS_TO_NOTHING"]


# ---------------------------------------------------------------- lesson plan checks
MON = date(2027, 1, 4)
UNITS = [
    UnitRef(
        id="u0",
        number=1,
        title="Arrays",
        topics=[
            TopicRef(id="t0", title="Intro", hours=1),
            TopicRef(id="t1", title="Search", hours=1),
        ],
    ),
    UnitRef(id="u1", number=2, title="Lists", topics=[TopicRef(id="t2", title="Linked", hours=1)]),
]
DAYS = [CalendarDay(date=MON + timedelta(days=i), day_type="working", periods=7) for i in range(7)]
TT = [TimetableSlot(weekday=d, start_period=1, kind="theory") for d in (1, 2, 3, 4)]
ALLOC = allocate(UNITS, DAYS, TT, start=MON, last_instruction=MON + timedelta(days=6))
BOOKS = ["A. Author, Synthetic Data Structures, Example Press, 2020."]
METHODS = ["Lecture", "Revision"]


def good_plan() -> list[PlanSession]:
    return [
        PlanSession(
            **a.model_dump(),
            objective="Learn",
            method="Revision" if a.is_buffer else "Lecture",
            co_codes=["CO1"] if a.unit_index == 0 else ["CO2"],
            references=[BOOKS[0]],
        )
        for a in ALLOC.sessions
    ]


def check(plan: list[PlanSession]):  # type: ignore[no-untyped-def]
    return validate_lesson_plan(
        ALLOC, plan, UNITS, co_codes=["CO1", "CO2"], textbooks=BOOKS, methods=METHODS
    )


def test_allocation_fixture() -> None:
    assert len(ALLOC.sessions) == 4 and ALLOC.summary.buffer_sessions == 1


def test_good_plan_passes() -> None:
    report = check(good_plan())
    assert report.passed and report.issues == []


def test_dates_and_topics_cannot_change() -> None:
    plan = good_plan()
    plan[0] = plan[0].model_copy(update={"date": MON + timedelta(days=5)})
    plan[1] = plan[1].model_copy(update={"topic_ids": ["t2"]})
    report = check(plan)
    codes = {i.code for i in report.issues}
    assert {
        "SESSION_DATE_MISMATCH",
        "SESSION_TOPICS_CHANGED",
        "TOPIC_FROM_OTHER_UNIT",
        "TOPIC_NOT_COVERED",
    } <= codes
    assert failing_units(report) == [0]


def test_missing_and_extra_sessions_and_unit_counts() -> None:
    plan = good_plan()[:-1]
    plan.append(plan[0].model_copy(update={"session_no": 99}))
    codes = {i.code for i in check(plan).issues}
    assert {"SESSION_MISSING", "UNEXPECTED_SESSION"} <= codes


def test_content_rules() -> None:
    plan = good_plan()
    plan[0] = plan[0].model_copy(
        update={
            "objective": " ",
            "method": "Dance",
            "co_codes": ["CO7"],
            "references": ["An invented book"],
        }
    )
    plan[3] = plan[3].model_copy(update={"co_codes": []})  # unit 2 session
    report = check(plan)
    codes = [i.code for i in report.issues]
    for code in (
        "OBJECTIVE_MISSING",
        "METHOD_NOT_ALLOWED",
        "UNKNOWN_CO_CODE",
        "REFERENCE_NOT_IN_SYLLABUS",
        "SESSION_HAS_NO_CO",
    ):
        assert code in codes
    assert failing_units(report) == [0, 1]


def test_every_co_must_be_covered() -> None:
    plan = [s.model_copy(update={"co_codes": ["CO1"]}) for s in good_plan()]
    report = check(plan)
    assert [i.code for i in report.issues] == ["CO_NOT_COVERED"]
    assert report.issues[0].unit is None  # plan-level issue
