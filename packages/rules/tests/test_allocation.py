"""Allocation edge cases: holidays, exam weeks, labs, surplus, shortfall, tiny topics, one unit."""

from __future__ import annotations

from collections.abc import Collection
from datetime import date, timedelta

import pytest
from viit_rules.allocation import (
    allocate,
    allocate_with_minimum,
    largest_remainder,
    teaching_slots,
)
from viit_schemas.lesson_plan import CalendarDay, TimetableSlot, TopicRef, UnitRef

MON = date(2027, 1, 4)  # a Monday
MWF = [TimetableSlot(weekday=d, start_period=1, kind="theory") for d in (1, 3, 5)]


def calendar(
    weeks: int,
    *,
    holidays: Collection[date] = (),
    exams: Collection[date] = (),
    periods: int = 7,
) -> list[CalendarDay]:
    days = []
    for i in range(weeks * 7):
        d = MON + timedelta(days=i)
        if d.isoweekday() == 7 or d in holidays:
            days.append(CalendarDay(date=d, day_type="holiday", periods=0))
        elif d in exams:
            days.append(CalendarDay(date=d, day_type="exam", periods=0))
        else:
            days.append(CalendarDay(date=d, day_type="working", periods=periods))
    return days


def units(*spec: list[float]) -> list[UnitRef]:
    return [
        UnitRef(
            id=f"u{i}",
            number=i + 1,
            title=f"Unit {i + 1}",
            topics=[
                TopicRef(id=f"u{i}t{j}", title=f"T{i}.{j}", hours=h) for j, h in enumerate(hours)
            ],
        )
        for i, hours in enumerate(spec)
    ]


def run(us: list[UnitRef], days: list[CalendarDay], tt: list[TimetableSlot] = MWF, weeks: int = 4):  # type: ignore[no-untyped-def]
    return allocate(us, days, tt, start=MON, last_instruction=MON + timedelta(days=weeks * 7 - 1))


# ---------------------------------------------------------------- slots from the calendar
def test_holiday_mid_week_removes_that_slot() -> None:
    wed = MON + timedelta(days=2)
    theory, _ = teaching_slots(calendar(1, holidays={wed}), MWF, MON, MON + timedelta(days=6))
    assert [s.date for s in theory] == [MON, MON + timedelta(days=4)]


def test_exam_week_has_no_teaching() -> None:
    exam_week = {MON + timedelta(days=7 + i) for i in range(6)}
    theory, _ = teaching_slots(calendar(3, exams=exam_week), MWF, MON, MON + timedelta(days=20))
    assert len(theory) == 6 and all(s.date not in exam_week for s in theory)


def test_labs_are_counted_separately_and_not_allocated() -> None:
    tt = [*MWF, TimetableSlot(weekday=4, start_period=5, periods=3, kind="lab")]
    result = run(units([2, 2]), calendar(2), tt, weeks=2)
    assert result.summary.slots_available == 6
    assert result.summary.lab_slots == 2
    assert all(s.kind == "theory" for s in result.sessions)


def test_window_limits_and_short_days() -> None:
    tt = [TimetableSlot(weekday=1, start_period=6, periods=2, kind="theory")]  # needs 7 periods
    theory, _ = teaching_slots(calendar(2, periods=6), tt, MON, MON + timedelta(days=13))
    assert theory == []  # the slot does not fit a 6-period day
    theory, _ = teaching_slots(calendar(2), tt, MON + timedelta(days=1), MON + timedelta(days=13))
    assert [s.date for s in theory] == [MON + timedelta(days=7)]  # first Monday is before the start


# ---------------------------------------------------------------- allocation
def test_exact_fit_gives_each_topic_its_hours() -> None:
    result = run(units([2, 4], [3, 3]), calendar(4))  # 12 hours, 12 MWF slots
    assert result.ok and not result.issues
    assert result.summary.topic_sessions == {"u0t0": 2, "u0t1": 4, "u1t0": 3, "u1t1": 3}
    assert result.summary.buffer_sessions == 0 and result.summary.shortfall_hours == 0
    assert [s.session_no for s in result.sessions] == list(range(1, 13))


def test_more_slots_than_hours_adds_buffers_at_unit_ends() -> None:
    result = run(units([2, 2], [2, 2]), calendar(4))  # 8 hours, 12 slots
    assert result.summary.surplus_slots == 4
    assert [u.buffer_sessions for u in result.summary.units] == [2, 2]
    unit0 = [s for s in result.sessions if s.unit_index == 0]
    assert [s.is_buffer for s in unit0] == [False] * 4 + [
        True
    ] * 2  # buffers at the end of the unit
    assert {i.code for i in result.issues} == {"SURPLUS"}


def test_fewer_slots_than_hours_reports_shortfall() -> None:
    result = run(units([6, 6], [6]), calendar(4))  # 18 hours, 12 slots
    assert result.ok
    assert result.summary.teaching_sessions == 12 and result.summary.shortfall_hours == 6
    assert result.summary.topic_sessions == {"u0t0": 4, "u0t1": 4, "u1t0": 4}
    issue = next(i for i in result.issues if i.code == "SHORTFALL")
    assert (
        issue.message == "12 theory slots for 18 planned hours: 6 hours short. "
        "Topics get fewer sessions than planned."
    )


def test_topic_with_tiny_hours_still_gets_one_slot() -> None:
    result = run(units([0.25, 5.75]), calendar(2))  # 6 hours, 6 slots
    assert result.summary.topic_sessions == {"u0t0": 1, "u0t1": 5}


def test_too_few_slots_for_the_topics_fails() -> None:
    result = run(units([1, 1, 1, 1]), calendar(1), weeks=1)  # 3 slots, 4 topics
    assert not result.ok and result.sessions == []
    assert result.issues[0].code == "TOO_FEW_SLOTS"


def test_single_unit_syllabus() -> None:
    result = run(units([1.5, 1.5]), calendar(1), weeks=1)  # 3 hours, 3 slots
    assert result.ok and len(result.sessions) == 3
    assert {s.unit_index for s in result.sessions} == {0}
    assert result.summary.topic_sessions in (
        {"u0t0": 2, "u0t1": 1},
    )  # tie goes to the earlier topic


def test_syllabus_order_and_dates_are_chronological() -> None:
    result = run(units([2], [2], [2]), calendar(2), weeks=2)
    assert [s.unit_index for s in result.sessions] == [0, 0, 1, 1, 2, 2]
    assert [s.date for s in result.sessions] == sorted(s.date for s in result.sessions)


def test_deterministic() -> None:
    a = run(units([1.3, 2.7], [4.1]), calendar(4))
    b = run(units([1.3, 2.7], [4.1]), calendar(4))
    assert a.model_dump() == b.model_dump()


# ---------------------------------------------------------------- the arithmetic
@pytest.mark.parametrize(
    ("weights", "total", "seats"),
    [
        ([1, 1, 1], 4, [2, 1, 1]),
        ([5, 3], 0, [0, 0]),
        ([0, 0], 3, [2, 1]),
        ([2, 4, 3, 3], 12, [2, 4, 3, 3]),
    ],
)
def test_largest_remainder(weights: list[float], total: int, seats: list[int]) -> None:
    assert largest_remainder(weights, total) == seats
    assert sum(seats) == total


def test_allocate_with_minimum() -> None:
    assert allocate_with_minimum([0.1, 10], 5) == [1, 4]
    with pytest.raises(ValueError):
        allocate_with_minimum([1, 1, 1], 2)
