from __future__ import annotations

import pytest
from viit_rules.resources import (
    ListItem,
    ResourceRules,
    check_list,
    dedupe_key,
    filter_candidates,
)
from viit_schemas.resources import Candidate, LinkStatus, ResourceType, Source

RULES = ResourceRules()
V, B, A, N, P = (
    ResourceType.VIDEO,
    ResourceType.BOOK,
    ResourceType.ARTICLE,
    ResourceType.NOTES,
    ResourceType.PAPER,
)


def cand(url: str, type_: ResourceType = A, **kw: object) -> Candidate:
    return Candidate(source=Source.WIKIPEDIA, external_id=url, url=url, type=type_, title="t", **kw)  # type: ignore[arg-type]


def item(
    unit: int,
    type_: ResourceType,
    n: int,
    *,
    link_status: LinkStatus = LinkStatus.OK,
    language: str | None = None,
    duration_s: int | None = None,
) -> ListItem:
    return ListItem(
        unit_index=unit,
        type=type_,
        url=f"https://example.org/{unit}/{n}",
        link_status=link_status,
        language=language,
        duration_s=duration_s,
    )


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("https://www.youtube.com/watch?v=abc123&t=10", "https://youtu.be/abc123"),
        ("https://m.youtube.com/watch?v=abc123", "https://youtube.com/watch?v=abc123"),
        ("https://doi.org/10.1000/XYZ.1", "https://dx.doi.org/10.1000/xyz.1"),
        ("https://arxiv.org/abs/2101.00001v2", "https://arxiv.org/abs/2101.00001"),
        ("https://www.example.org/a/", "https://example.org/a"),
    ],
)
def test_dedupe_key_merges_spellings(a: str, b: str) -> None:
    assert dedupe_key(a) == dedupe_key(b)


def test_filter_drops_duplicates_other_languages_and_long_videos() -> None:
    kept, rejected = filter_candidates(
        [
            cand("https://www.youtube.com/watch?v=x1", V, duration_s=600, language="en"),
            cand("https://youtu.be/x1", V, duration_s=600),
            cand("https://example.org/hi", language="hi"),
            cand("https://www.youtube.com/watch?v=long", V, duration_s=61 * 60),
            cand("https://www.youtube.com/watch?v=edge", V, duration_s=60 * 60),
            cand("https://example.org/en-in", language="en-IN"),
            cand("https://example.org/unknown-language"),
        ],
        RULES,
    )
    assert [c.url for c in kept] == [
        "https://www.youtube.com/watch?v=x1",
        "https://www.youtube.com/watch?v=edge",
        "https://example.org/en-in",
        "https://example.org/unknown-language",
    ]
    assert [r for _, r in rejected] == ["duplicate", "language hi", "video longer than 60 min"]


def full_unit(unit: int) -> list[ListItem]:
    return [item(unit, V, 0), item(unit, B, 1), item(unit, P, 2)]


def test_a_complete_list_passes() -> None:
    report = check_list([*full_unit(0), *full_unit(1)], unit_count=2, rules=RULES)
    assert report.passed and report.issues == []


@pytest.mark.parametrize(
    ("items", "code"),
    [
        ([item(0, V, 0), item(0, B, 1)], "UNIT_TOO_FEW"),
        ([item(0, V, n) for n in range(6)] + [item(0, B, 9)], "UNIT_TOO_MANY"),
        ([item(0, V, 0), item(0, V, 1), item(0, P, 2)], "UNIT_NO_TEXT"),
        (
            [item(0, V, 0), item(0, B, 1), item(0, A, 2, link_status=LinkStatus.BLOCKED)],
            "LINK_NOT_OK",
        ),
        ([item(0, V, 0, duration_s=3700), item(0, B, 1), item(0, A, 2)], "VIDEO_TOO_LONG"),
        ([item(0, V, 0), item(0, B, 1), item(0, A, 2, language="te")], "LANGUAGE"),
    ],
)
def test_each_failure_blocks(items: list[ListItem], code: str) -> None:
    report = check_list(items, unit_count=1, rules=RULES)
    assert not report.passed
    assert code in {i.code for i in report.issues}


def test_removed_items_do_not_count_and_duplicates_are_errors() -> None:
    items = [*full_unit(0), item(0, V, 0)]  # same URL twice
    assert "DUPLICATE" in {i.code for i in check_list(items, 1, RULES).issues}
    removed = [
        *full_unit(0)[:2],
        ListItem(0, P, "https://example.org/x", LinkStatus.OK, removed=True),
    ]
    assert "UNIT_TOO_FEW" in {i.code for i in check_list(removed, 1, RULES).issues}


def test_a_unit_with_nothing_reports_every_gap() -> None:
    codes = {i.code for i in check_list([], unit_count=1, rules=RULES).issues}
    assert codes == {"UNIT_TOO_FEW", "UNIT_NO_TEXT"}


def test_videos_are_optional() -> None:
    # college decision (Dec 2026): no videos needed; text-only units pass
    report = check_list([item(0, B, 0), item(0, N, 1), item(0, A, 2)], unit_count=1, rules=RULES)
    assert report.passed, report.issues
