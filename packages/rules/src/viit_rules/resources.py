"""Course resource rules (rule 1: code decides what may be offered and approved).

Filters (before anyone sees a candidate) and the per-unit coverage check for a list.
Defaults are assumptions until VIIT confirms (docs/open-questions.md #30-#37):
English only; 3-6 resources per unit with at least one video and one text resource (book,
notes or article); papers optional; videos at most 60 minutes. Only links the guarded
checker marked `ok` may be offered or approved.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from viit_schemas.resources import TEXT_TYPES, Candidate, LinkStatus, ResourceType
from viit_schemas.syllabus import Severity, ValidationIssue, ValidationReport

RULES_VERSION = "resource-rules-v1"
E, W = Severity.ERROR, Severity.WARNING


@dataclass(frozen=True)
class ResourceRules:
    language: str = "en"
    min_per_unit: int = 3
    max_per_unit: int = 6
    max_video_minutes: int = 60


@dataclass(frozen=True)
class ListItem:
    """One resource of a list, as the coverage check sees it."""

    unit_index: int
    type: ResourceType
    url: str
    link_status: LinkStatus
    language: str | None = None
    duration_s: int | None = None
    removed: bool = False


def dedupe_key(url: str) -> str:
    """Same resource, different URL spellings -> one key (YouTube id, DOI, normalised URL)."""
    parts = urlsplit(url.strip())
    host = parts.netloc.lower().removeprefix("www.").removeprefix("m.")
    if host in ("youtube.com", "youtu.be"):
        vid = (
            parse_qs(parts.query).get("v", [""])[0]
            if host == "youtube.com"
            else parts.path.strip("/")
        )
        if vid:
            return f"youtube:{vid}"
    doi = re.search(r"(10\.\d{4,9}/\S+)", parts.path) if host in ("doi.org", "dx.doi.org") else None
    if doi:
        return f"doi:{doi.group(1).lower()}"
    if host == "arxiv.org":
        return "arxiv:" + re.sub(r"v\d+$", "", parts.path.rsplit("/", 1)[-1])
    path = parts.path.rstrip("/") or "/"
    return f"{host}{path}" + (f"?{parts.query}" if parts.query else "")


def _language_ok(language: str | None, rules: ResourceRules) -> bool:
    return language is None or language.lower().startswith(rules.language)


def filter_candidates(
    candidates: Iterable[Candidate], rules: ResourceRules
) -> tuple[list[Candidate], list[tuple[Candidate, str]]]:
    """Keep what may be offered; return (kept, [(rejected, reason)]). Order is preserved."""
    kept: list[Candidate] = []
    rejected: list[tuple[Candidate, str]] = []
    seen: set[str] = set()
    for c in candidates:
        key = dedupe_key(c.url)
        if key in seen:
            rejected.append((c, "duplicate"))
        elif not _language_ok(c.language, rules):
            rejected.append((c, f"language {c.language}"))
        elif (
            c.type == ResourceType.VIDEO
            and c.duration_s is not None
            and c.duration_s > rules.max_video_minutes * 60
        ):
            rejected.append((c, f"video longer than {rules.max_video_minutes} min"))
        else:
            seen.add(key)
            kept.append(c)
    return kept, rejected


def check_list(
    items: Sequence[ListItem], unit_count: int, rules: ResourceRules
) -> ValidationReport:
    """Coverage per unit + link/limit checks. Errors block submission."""
    issues: list[ValidationIssue] = []
    active = [i for i in items if not i.removed]
    seen: dict[str, int] = {}
    for n, item in enumerate(active):
        path = f"items[{n}]"
        if item.link_status != LinkStatus.OK:
            issues.append(
                ValidationIssue(
                    code="LINK_NOT_OK",
                    severity=E,
                    path=path,
                    unit=item.unit_index,
                    message=f"Link is {item.link_status.value}; "
                    "only working links can be approved.",
                )
            )
        if not _language_ok(item.language, rules):
            issues.append(
                ValidationIssue(
                    code="LANGUAGE",
                    severity=E,
                    path=path,
                    unit=item.unit_index,
                    message=f"Language {item.language} (expected {rules.language}).",
                )
            )
        if (
            item.type == ResourceType.VIDEO
            and item.duration_s is not None
            and item.duration_s > rules.max_video_minutes * 60
        ):
            issues.append(
                ValidationIssue(
                    code="VIDEO_TOO_LONG",
                    severity=E,
                    path=path,
                    unit=item.unit_index,
                    message=f"Video is {item.duration_s // 60} min; "
                    f"at most {rules.max_video_minutes}.",
                )
            )
        key = dedupe_key(item.url)
        if key in seen:
            issues.append(
                ValidationIssue(
                    code="DUPLICATE",
                    severity=E,
                    path=path,
                    unit=item.unit_index,
                    message=f"Same resource as item {seen[key] + 1}.",
                )
            )
        else:
            seen[key] = n

    for unit in range(unit_count):
        mine = [i for i in active if i.unit_index == unit]
        path = f"units[{unit}]"
        if len(mine) < rules.min_per_unit:
            issues.append(
                ValidationIssue(
                    code="UNIT_TOO_FEW",
                    severity=E,
                    path=path,
                    unit=unit,
                    message=f"Unit {unit + 1} has {len(mine)} resources; "
                    f"at least {rules.min_per_unit}.",
                )
            )
        if len(mine) > rules.max_per_unit:
            issues.append(
                ValidationIssue(
                    code="UNIT_TOO_MANY",
                    severity=E,
                    path=path,
                    unit=unit,
                    message=f"Unit {unit + 1} has {len(mine)} resources; "
                    f"at most {rules.max_per_unit}.",
                )
            )
        if not any(i.type == ResourceType.VIDEO for i in mine):
            issues.append(
                ValidationIssue(
                    code="UNIT_NO_VIDEO",
                    severity=E,
                    path=path,
                    unit=unit,
                    message=f"Unit {unit + 1} needs at least one video.",
                )
            )
        if not any(i.type in TEXT_TYPES for i in mine):
            issues.append(
                ValidationIssue(
                    code="UNIT_NO_TEXT",
                    severity=E,
                    path=path,
                    unit=unit,
                    message=f"Unit {unit + 1} needs at least one book, notes or article.",
                )
            )
    return ValidationReport(
        rules_version=RULES_VERSION,
        passed=not any(i.severity == E for i in issues),
        issues=issues,
    )
