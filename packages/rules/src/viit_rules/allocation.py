"""Session allocation: calendar x timetable -> dated teaching slots -> topics.

Pure and deterministic: the same input always gives the same output.

1. Teaching window: calendar days from the term start to the last instruction day that
   are `working` (holidays and exam days are excluded), crossed with the offering's weekly
   timetable. A slot that runs past the day's number of periods (short days) is dropped.
2. Theory slots are allocated to topics in proportion to planned hours using the
   largest-remainder method, in syllabus order, with at least one slot per topic.
3. Fewer slots than hours: every slot teaches; the shortfall is reported (warning).
   More slots than hours: the extra slots become buffer/revision sessions at the end of
   units, shared between units by the same largest-remainder rule on unit hours.
4. Lab slots are counted and reported only (lab plans are a separate concern).

TODO(VIIT) #3: calendar/timetable source; whether one slot = one hour for every course.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from viit_schemas.lesson_plan import (
    AllocatedSession,
    Allocation,
    AllocationSummary,
    CalendarDay,
    TimetableSlot,
    UnitAllocation,
    UnitRef,
)
from viit_schemas.syllabus import Severity, ValidationIssue

RULES_VERSION = "allocation-rules-v1"


@dataclass(frozen=True, order=True)
class Slot:
    date: date
    start_period: int
    periods: int
    kind: str

    @property
    def weekday(self) -> int:
        return self.date.isoweekday()


def teaching_slots(
    days: Sequence[CalendarDay],
    timetable: Sequence[TimetableSlot],
    start: date,
    last_instruction: date,
) -> tuple[list[Slot], list[Slot]]:
    """(theory slots, lab slots) in chronological order."""
    theory: list[Slot] = []
    lab: list[Slot] = []
    for day in sorted(days, key=lambda d: d.date):
        if day.day_type != "working" or not (start <= day.date <= last_instruction):
            continue
        for t in sorted(timetable, key=lambda s: (s.start_period, s.kind)):
            if t.weekday != day.date.isoweekday():
                continue
            if t.start_period + t.periods - 1 > day.periods:
                continue  # short day: the slot does not exist
            slot = Slot(day.date, t.start_period, t.periods, t.kind)
            (theory if t.kind == "theory" else lab).append(slot)
    return sorted(theory), sorted(lab)


def largest_remainder(weights: Sequence[float], total: int) -> list[int]:
    """Split `total` integer seats by `weights`; ties go to the earlier item."""
    if total <= 0 or not weights:
        return [0] * len(weights)
    weight_sum = sum(weights)
    if weight_sum <= 0:
        weights = [1.0] * len(weights)
        weight_sum = float(len(weights))
    quotas = [w / weight_sum * total for w in weights]
    seats = [math.floor(q) for q in quotas]
    remaining = total - sum(seats)
    order = sorted(range(len(quotas)), key=lambda i: (-(quotas[i] - seats[i]), i))
    for i in order[:remaining]:
        seats[i] += 1
    return seats


def allocate_with_minimum(hours: Sequence[float], total: int) -> list[int]:
    """Largest remainder with at least 1 seat each (requires total >= len(hours))."""
    n = len(hours)
    if total < n:
        raise ValueError("fewer seats than items")
    hour_sum = sum(hours) or float(n)
    # Each item first gets 1; the rest follows each item's share above that 1.
    extra = [max(h / hour_sum * total - 1, 0.0) for h in hours]
    if sum(extra) == 0:
        extra = list(hours) if sum(hours) > 0 else [1.0] * n
    return [1 + s for s in largest_remainder(extra, total - n)]


def _round_half_up(x: float) -> int:
    return int(Decimal(str(x)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def allocate(
    units: Sequence[UnitRef],
    days: Sequence[CalendarDay],
    timetable: Sequence[TimetableSlot],
    *,
    start: date,
    last_instruction: date,
) -> Allocation:
    theory, lab = teaching_slots(days, timetable, start, last_instruction)
    topics = [(ui, t) for ui, u in enumerate(units) for t in u.topics]
    hours = [max(t.hours, 0.0) for _, t in topics]
    total_hours = round(sum(hours), 2)
    available = len(theory)
    issues: list[ValidationIssue] = []

    def summary(
        teaching: int,
        buffers: int,
        per_unit: list[UnitAllocation],
        per_topic: dict[str, int],
        sessions: list[AllocatedSession],
    ) -> AllocationSummary:
        return AllocationSummary(
            first_date=sessions[0].date if sessions else None,
            last_date=sessions[-1].date if sessions else None,
            slots_available=available,
            lab_slots=len(lab),
            hours_planned=total_hours,
            teaching_sessions=teaching,
            buffer_sessions=buffers,
            shortfall_hours=round(max(total_hours - available, 0.0), 2),
            surplus_slots=buffers,
            units=per_unit,
            topic_sessions=per_topic,
        )

    if not topics or available < len(topics):
        issues.append(
            ValidationIssue(
                code="TOO_FEW_SLOTS",
                severity=Severity.ERROR,
                path="allocation",
                message=(
                    f"Only {available} theory slots between {start} and {last_instruction} for "
                    f"{len(topics)} topics; every topic needs at least one session."
                    if topics
                    else "The syllabus has no topics to allocate."
                ),
            )
        )
        return Allocation(
            rules_version=RULES_VERSION,
            ok=False,
            summary=summary(0, 0, [], {}, []),
            sessions=[],
            issues=issues,
        )

    wanted = max(_round_half_up(total_hours), len(topics))
    teaching = min(wanted, available)
    per_topic_counts = allocate_with_minimum(hours, teaching)
    buffers = available - teaching
    unit_hours = [sum(max(t.hours, 0.0) for t in u.topics) for u in units]
    per_unit_buffers = largest_remainder(unit_hours, buffers)

    if total_hours > available:
        issues.append(
            ValidationIssue(
                code="SHORTFALL",
                severity=Severity.WARNING,
                path="allocation",
                message=(
                    f"{available} theory slots for {total_hours:g} planned hours: "
                    f"{total_hours - available:g} hours short. "
                    "Topics get fewer sessions than planned."
                ),
            )
        )
    elif buffers > 0:
        issues.append(
            ValidationIssue(
                code="SURPLUS",
                severity=Severity.WARNING,
                path="allocation",
                message=(
                    f"{available} theory slots for {total_hours:g} planned hours: "
                    f"{buffers} extra sessions are planned as buffer/revision at unit ends."
                ),
            )
        )

    # Build the ordered list of (unit_index, topic_ids, is_buffer) and pair with slots.
    plan: list[tuple[int, list[str], bool]] = []
    per_topic: dict[str, int] = {}
    k = 0
    for ui, unit in enumerate(units):
        for topic in unit.topics:
            count = per_topic_counts[k]
            per_topic[topic.id] = count
            plan.extend((ui, [topic.id], False) for _ in range(count))
            k += 1
        plan.extend((ui, [], True) for _ in range(per_unit_buffers[ui]))

    sessions = [
        AllocatedSession(
            session_no=i + 1,
            date=slot.date,
            weekday=slot.weekday,
            start_period=slot.start_period,
            periods=slot.periods,
            kind="theory",
            unit_index=ui,
            unit_id=units[ui].id,
            topic_ids=topic_ids,
            is_buffer=is_buffer,
        )
        for i, (slot, (ui, topic_ids, is_buffer)) in enumerate(zip(theory, plan, strict=True))
    ]
    per_unit = [
        UnitAllocation(
            unit_index=ui,
            unit_id=u.id,
            hours=round(unit_hours[ui], 2),
            teaching_sessions=sum(1 for s in sessions if s.unit_index == ui and not s.is_buffer),
            buffer_sessions=sum(1 for s in sessions if s.unit_index == ui and s.is_buffer),
        )
        for ui, u in enumerate(units)
    ]
    return Allocation(
        rules_version=RULES_VERSION,
        ok=True,
        summary=summary(teaching, buffers, per_unit, per_topic, sessions),
        sessions=sessions,
        issues=issues,
    )
