"""Question paper checks against a blueprint (rule 1: code decides).

The blueprint is data (exam.blueprints.spec). Python decides counts, marks, totals, the
Bloom's mix, CO and unit coverage; the model only drafts question text and claims a level,
a CO and a unit. A second, blind model call tags each question's Bloom's level and CO; the
checks use the TAGGED values when present (the drafter's own claims are not trusted), and
a claim the tagger disagrees with is a warning.

TODO(VIIT) #2: VIIT's real blueprints (parts, marks, Bloom's mix, internal vs semester-end).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, Field, model_validator
from viit_schemas.syllabus import Severity, ValidationIssue, ValidationReport

RULES_VERSION = "blueprint-rules-v1"
BLOOM = ("L1", "L2", "L3", "L4", "L5", "L6")  # remember .. create
E, W = Severity.ERROR, Severity.WARNING


class PartSpec(BaseModel):
    name: str
    count: int = Field(ge=1, le=30)
    marks_each: int = Field(ge=1, le=50)
    bloom_levels: list[str]
    instructions: str = ""

    @model_validator(mode="after")
    def _levels(self) -> PartSpec:
        bad = [b for b in self.bloom_levels if b not in BLOOM]
        if bad or not self.bloom_levels:
            raise ValueError(f"unknown Bloom's levels {bad}")
        return self


class BlueprintSpec(BaseModel):
    parts: list[PartSpec]
    duration_minutes: int = 90
    min_higher_order_share: float = Field(default=0.3, ge=0, le=1)  # share of marks at L3+
    require_all_cos: bool = True
    require_all_units: bool = True

    @property
    def total_marks(self) -> int:
        return sum(p.count * p.marks_each for p in self.parts)


@dataclass(frozen=True)
class PaperQuestion:
    part: str
    slot: int
    text: str
    marks: int
    unit_number: int | None
    co_code: str | None
    bloom_level: str | None  # the drafter's claim
    tagged_bloom: str | None = None  # the blind tagger's
    tagged_co: str | None = None


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _level(q: PaperQuestion) -> str | None:
    return q.tagged_bloom or q.bloom_level


def _co(q: PaperQuestion) -> str | None:
    return q.tagged_co or q.co_code


def check_paper(
    questions: Sequence[PaperQuestion],
    spec: BlueprintSpec,
    co_codes: Sequence[str],
    unit_numbers: Sequence[int],
) -> ValidationReport:
    """Issues carry `unit` = the PART index, so a repair re-drafts only failing parts."""
    issues: list[ValidationIssue] = []
    part_index = {p.name: n for n, p in enumerate(spec.parts)}
    for n, part in enumerate(spec.parts):
        mine = [q for q in questions if q.part == part.name]
        if len(mine) != part.count:
            issues.append(
                ValidationIssue(
                    code="PART_COUNT",
                    severity=E,
                    unit=n,
                    path=f"parts[{n}]",
                    message=f"{part.name} needs {part.count} questions; it has {len(mine)}.",
                )
            )
        for q in mine:
            path = f"parts[{n}].slot[{q.slot}]"
            if q.marks != part.marks_each:
                issues.append(
                    ValidationIssue(
                        code="MARKS",
                        severity=E,
                        unit=n,
                        path=path,
                        message=f"{part.name} Q{q.slot} carries {q.marks} marks; "
                        f"the blueprint says {part.marks_each}.",
                    )
                )
            if not q.text.strip():
                issues.append(
                    ValidationIssue(
                        code="EMPTY_QUESTION",
                        severity=E,
                        unit=n,
                        path=path,
                        message=f"{part.name} Q{q.slot} has no text.",
                    )
                )
            level = _level(q)
            if level not in part.bloom_levels:
                issues.append(
                    ValidationIssue(
                        code="BLOOM_LEVEL",
                        severity=E,
                        unit=n,
                        path=path,
                        message=f"{part.name} Q{q.slot} is {level or 'untagged'}; this part needs "
                        f"{'/'.join(part.bloom_levels)}.",
                    )
                )
            if q.tagged_bloom and q.bloom_level and q.tagged_bloom != q.bloom_level:
                issues.append(
                    ValidationIssue(
                        code="TAG_MISMATCH",
                        severity=W,
                        unit=n,
                        path=path,
                        message=f"{part.name} Q{q.slot}: drafted as {q.bloom_level}, "
                        f"tagged {q.tagged_bloom}.",
                    )
                )
            if q.tagged_co and q.co_code and q.tagged_co != q.co_code:
                issues.append(
                    ValidationIssue(
                        code="CO_TAG_MISMATCH",
                        severity=W,
                        unit=n,
                        path=path,
                        message=f"{part.name} Q{q.slot}: drafted for {q.co_code}, "
                        f"tagged {q.tagged_co}.",
                    )
                )
    for q in questions:
        if q.part not in part_index:
            issues.append(
                ValidationIssue(
                    code="UNKNOWN_PART",
                    severity=E,
                    path=q.part,
                    message=f"Part {q.part} is not in the blueprint.",
                )
            )

    total = sum(q.marks for q in questions)
    if total != spec.total_marks:
        issues.append(
            ValidationIssue(
                code="TOTAL_MARKS",
                severity=E,
                message=f"The paper totals {total} marks; the blueprint says {spec.total_marks}.",
            )
        )
    higher = sum(q.marks for q in questions if (_level(q) or "L1") >= "L3")
    if total and higher / total < spec.min_higher_order_share:
        issues.append(
            ValidationIssue(
                code="BLOOM_MIX",
                severity=E,
                message=f"{round(100 * higher / total)}% of marks are at L3 or above; "
                f"the blueprint needs at least {round(100 * spec.min_higher_order_share)}%.",
            )
        )
    if spec.require_all_cos:
        missing = sorted(set(co_codes) - {_co(q) for q in questions})
        if missing:
            issues.append(
                ValidationIssue(
                    code="CO_COVERAGE",
                    severity=E,
                    message=f"Not covered: {', '.join(missing)}.",
                )
            )
    if spec.require_all_units:
        missing_units = sorted(set(unit_numbers) - {q.unit_number for q in questions})
        if missing_units:
            issues.append(
                ValidationIssue(
                    code="UNIT_COVERAGE",
                    severity=E,
                    message=f"No question from unit {', '.join(map(str, missing_units))}.",
                )
            )
    seen: dict[str, str] = {}
    for q in questions:
        key = _norm(q.text)
        if key and key in seen:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE",
                    severity=E,
                    unit=part_index.get(q.part),
                    message=f"{q.part} Q{q.slot} repeats {seen[key]}.",
                )
            )
        else:
            seen[key] = f"{q.part} Q{q.slot}"
    return ValidationReport(
        rules_version=RULES_VERSION,
        passed=not any(i.severity == E for i in issues),
        issues=issues,
    )
