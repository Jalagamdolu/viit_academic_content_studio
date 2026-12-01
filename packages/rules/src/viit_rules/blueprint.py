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


def _level(q: PaperQuestion, trust_tags: bool = True) -> str | None:
    return (q.tagged_bloom or q.bloom_level) if trust_tags else q.bloom_level


def _co(q: PaperQuestion, trust_tags: bool = True) -> str | None:
    return (q.tagged_co or q.co_code) if trust_tags else q.co_code


# A question must be answerable from its own text: the paper prints text only, so "the graph
# shown", "the table below", "Figure 2" point at nothing.
_MISSING_MATERIAL = re.compile(
    r"\b(?:shown|given|depicted|illustrated|listed)\s+(?:below|above|here)\b"
    r"|\b(?:following|above|below|accompanying|attached)\s+"
    r"(?:figure|diagram|table|graph|tree|code|program|snippet|data|dataset|image|chart)\b"
    r"|\b(?:figure|diagram|table|graph|code|program|snippet|data|image|chart)\s+"
    r"(?:below|above)\b"
    r"|\b(?:figure|fig\.|diagram|table|exhibit)\s*\d+"
    r"|\b(?:representation|figure|diagram|table|graph|code)\s+(?:is\s+)?shown\b"
    r"|\bas\s+shown\b",
    re.IGNORECASE,
)


def refers_to_missing_material(text: str) -> bool:
    return bool(_MISSING_MATERIAL.search(text))


def check_paper(
    questions: Sequence[PaperQuestion],
    spec: BlueprintSpec,
    co_codes: Sequence[str],
    unit_numbers: Sequence[int],
    *,
    trust_tags: bool = True,
) -> ValidationReport:
    """Issues carry `unit` = the PART index, so a repair re-drafts only failing parts.

    trust_tags=False (slot-filling): level and CO come from the slot plan, which Python
    made; a blind tag that disagrees stays a TAG_MISMATCH warning (re-ask that slot)."""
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
            elif refers_to_missing_material(q.text):
                issues.append(
                    ValidationIssue(
                        code="NOT_SELF_CONTAINED",
                        severity=E,
                        unit=n,
                        path=path,
                        message=f"{part.name} Q{q.slot} refers to a figure, table, code or data "
                        "that the paper does not include; state everything in the question.",
                    )
                )
            level = _level(q, trust_tags)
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
    higher = sum(q.marks for q in questions if (_level(q, trust_tags) or "L1") >= "L3")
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
        missing = sorted(set(co_codes) - {_co(q, trust_tags) for q in questions})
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
                    path=f"parts[{part_index.get(q.part)}].slot[{q.slot}]",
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


@dataclass(frozen=True)
class Slot:
    """One question to write. Everything but the text is decided here, in Python."""

    id: str  # "A1", "B2": part letter + slot number
    part: str
    part_index: int
    slot: int
    marks: int
    bloom_level: str
    unit_number: int
    co_code: str


def plan_slots(
    spec: BlueprintSpec, co_codes: Sequence[str], unit_numbers: Sequence[int]
) -> list[Slot]:
    """Spread units and COs round-robin over all questions (every unit and CO is covered
    when there are at least as many questions), cycle each part's allowed Bloom levels,
    then raise levels within each part's allowance until the higher-order share is met."""
    units = list(unit_numbers) or [1]
    cos = list(co_codes) or [""]
    planned: list[dict[str, object]] = []
    k = 0
    for n, part in enumerate(spec.parts):
        levels = sorted(part.bloom_levels)
        for s_no in range(1, part.count + 1):
            planned.append(
                {
                    "id": f"{chr(ord('A') + n)}{s_no}",
                    "part": part.name,
                    "part_index": n,
                    "slot": s_no,
                    "marks": part.marks_each,
                    "bloom_level": levels[(s_no - 1) % len(levels)],
                    "unit_number": units[k % len(units)],
                    "co_code": cos[k % len(cos)],
                }
            )
            k += 1
    total = sum(int(str(p["marks"])) for p in planned) or 1

    def share() -> float:
        return sum(int(str(p["marks"])) for p in planned if str(p["bloom_level"]) >= "L3") / total

    for p in sorted(planned, key=lambda p: -int(str(p["marks"]))):
        if share() >= spec.min_higher_order_share:
            break
        allowed = spec.parts[int(str(p["part_index"]))].bloom_levels
        higher = sorted(lv for lv in allowed if lv >= "L3")
        if higher and str(p["bloom_level"]) < "L3":
            p["bloom_level"] = higher[0]
    return [
        Slot(
            id=str(p["id"]),
            part=str(p["part"]),
            part_index=int(str(p["part_index"])),
            slot=int(str(p["slot"])),
            marks=int(str(p["marks"])),
            bloom_level=str(p["bloom_level"]),
            unit_number=int(str(p["unit_number"])),
            co_code=str(p["co_code"]),
        )
        for p in planned
    ]
