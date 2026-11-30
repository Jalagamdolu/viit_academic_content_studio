"""CO-PO matrix checks and averages (AI suggests levels; Python does the maths).

Averaging method (TODO(VIIT) #5: VIIT's attainment method):
  mean_nonzero (default): mean of the non-zero levels for each PO across COs
  mean_all: mean over every CO, zeros included
  max: the highest level
Rounded to 2 decimals (half-up). A PO no CO maps to (all zero) has average None.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from statistics import mean

from viit_schemas.lesson_plan import CoPoCell
from viit_schemas.syllabus import Severity, ValidationIssue, ValidationReport

RULES_VERSION = "co-po-rules-v1"
METHODS = ("mean_nonzero", "mean_all", "max")


def _round2(x: float) -> float:
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def compute_averages(
    cells: Sequence[CoPoCell],
    outcomes: Sequence[str],
    *,
    method: str = "mean_nonzero",
) -> dict[str, float | None]:
    if method not in METHODS:
        raise ValueError(f"unknown averaging method {method!r}; use one of {METHODS}")
    result: dict[str, float | None] = {}
    for outcome in outcomes:
        levels = [c.level for c in cells if c.outcome_code == outcome and c.level is not None]
        nonzero = [lv for lv in levels if lv > 0]
        if not nonzero:
            result[outcome] = None
        elif method == "mean_nonzero":
            result[outcome] = _round2(mean(nonzero))
        elif method == "mean_all":
            result[outcome] = _round2(mean(levels))
        else:
            result[outcome] = float(max(nonzero))
    return result


def validate_matrix(
    cells: Sequence[CoPoCell], co_codes: Sequence[str], outcomes: Sequence[str]
) -> ValidationReport:
    """Every CO x outcome needs exactly one level 0-3; codes must exist."""
    issues: list[ValidationIssue] = []
    seen: dict[tuple[str, str], int] = {}
    for i, c in enumerate(cells):
        key = (c.co_code, c.outcome_code)
        if c.co_code not in co_codes:
            issues.append(
                ValidationIssue(
                    code="UNKNOWN_CO",
                    severity=Severity.ERROR,
                    path=f"cells[{i}]",
                    message=f"{c.co_code} is not a course outcome of this syllabus.",
                )
            )
        if c.outcome_code not in outcomes:
            issues.append(
                ValidationIssue(
                    code="UNKNOWN_OUTCOME",
                    severity=Severity.ERROR,
                    path=f"cells[{i}]",
                    message=f"{c.outcome_code} is not a PO/PSO of this programme.",
                )
            )
        if key in seen:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE_CELL",
                    severity=Severity.ERROR,
                    path=f"cells[{i}]",
                    message=f"{c.co_code} x {c.outcome_code} appears twice.",
                )
            )
        seen[key] = i
    for co in co_codes:
        for outcome in outcomes:
            idx = seen.get((co, outcome))
            if idx is None or cells[idx].level is None:
                issues.append(
                    ValidationIssue(
                        code="LEVEL_MISSING",
                        severity=Severity.ERROR,
                        path=f"{co}/{outcome}",
                        message=f"{co} x {outcome} has no level (use 0 for no link).",
                    )
                )
    for co in co_codes:
        if all((cells[seen[(co, o)]].level or 0) == 0 for o in outcomes if (co, o) in seen):
            issues.append(
                ValidationIssue(
                    code="CO_MAPS_TO_NOTHING",
                    severity=Severity.WARNING,
                    path=co,
                    message=f"{co} is not linked to any PO or PSO.",
                )
            )
    passed = not any(i.severity == Severity.ERROR for i in issues)
    return ValidationReport(rules_version=RULES_VERSION, passed=passed, issues=issues)
