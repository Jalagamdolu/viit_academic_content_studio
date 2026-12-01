from __future__ import annotations

import pytest
from viit_rules.blueprint import BlueprintSpec, PaperQuestion, PartSpec, check_paper

SPEC = BlueprintSpec(
    parts=[
        PartSpec(name="Part A", count=2, marks_each=2, bloom_levels=["L1", "L2"]),
        PartSpec(name="Part B", count=2, marks_each=5, bloom_levels=["L3", "L4"]),
    ],
    min_higher_order_share=0.5,
)
COS, UNITS = ["CO1", "CO2"], [1, 2]


def q(
    part: str,
    slot: int,
    marks: int,
    unit: int,
    co: str,
    level: str,
    *,
    text: str | None = None,
    tagged_bloom: str | None = None,
    tagged_co: str | None = None,
) -> PaperQuestion:
    return PaperQuestion(
        part=part,
        slot=slot,
        text=text if text is not None else f"{part} question {slot} unit {unit}",
        marks=marks,
        unit_number=unit,
        co_code=co,
        bloom_level=level,
        tagged_bloom=tagged_bloom,
        tagged_co=tagged_co,
    )


GOOD = [
    q("Part A", 1, 2, 1, "CO1", "L1"),
    q("Part A", 2, 2, 2, "CO2", "L2"),
    q("Part B", 1, 5, 1, "CO1", "L3"),
    q("Part B", 2, 5, 2, "CO2", "L4"),
]


def codes(questions: list[PaperQuestion]) -> set[str]:
    return {i.code for i in check_paper(questions, SPEC, COS, UNITS).issues}


def test_a_paper_that_follows_the_blueprint_passes() -> None:
    report = check_paper(GOOD, SPEC, COS, UNITS)
    assert report.passed and report.issues == [] and SPEC.total_marks == 14


@pytest.mark.parametrize(
    ("questions", "code"),
    [
        (GOOD[:3], "PART_COUNT"),
        ([*GOOD[:3], q("Part B", 2, 4, 2, "CO2", "L4")], "MARKS"),
        ([*GOOD[:3], q("Part B", 2, 5, 2, "CO2", "L2")], "BLOOM_LEVEL"),
        (
            [
                q("Part A", 1, 2, 1, "CO1", "L1"),
                q("Part A", 2, 2, 2, "CO1", "L2"),
                q("Part B", 1, 5, 1, "CO1", "L3"),
                q("Part B", 2, 5, 2, "CO1", "L4"),
            ],
            "CO_COVERAGE",
        ),
        (
            [
                q("Part A", 1, 2, 1, "CO1", "L1"),
                q("Part A", 2, 2, 1, "CO2", "L2"),
                *GOOD[2:3],
                q("Part B", 2, 5, 1, "CO2", "L4"),
            ],
            "UNIT_COVERAGE",
        ),
        ([*GOOD[:3], q("Part B", 2, 5, 2, "CO2", "L4", text=GOOD[2].text)], "DUPLICATE"),
        ([*GOOD, q("Part C", 1, 1, 1, "CO1", "L1")], "UNKNOWN_PART"),
        ([*GOOD[:3], q("Part B", 2, 5, 2, "CO2", "L4", text="  ")], "EMPTY_QUESTION"),
    ],
)
def test_each_rule_blocks(questions: list[PaperQuestion], code: str) -> None:
    assert code in codes(questions)
    assert not check_paper(questions, SPEC, COS, UNITS).passed


def test_the_blind_tag_wins_over_the_drafters_claim() -> None:
    # drafted as L3, but the blind tagger says L2: Part B allows only L3/L4
    tagged = [*GOOD[:3], q("Part B", 2, 5, 2, "CO2", "L3", tagged_bloom="L2")]
    found = codes(tagged)
    assert {"BLOOM_LEVEL", "TAG_MISMATCH"} <= found
    # and the CO the tagger found counts for coverage
    moved = [
        GOOD[0],
        q("Part A", 2, 2, 2, "CO1", "L2"),
        GOOD[2],
        q("Part B", 2, 5, 2, "CO2", "L4", tagged_co="CO1"),
    ]
    assert "CO_COVERAGE" in codes(moved) and "CO_TAG_MISMATCH" in codes(moved)


def test_bloom_mix_needs_enough_higher_order_marks() -> None:
    spec = SPEC.model_copy(update={"min_higher_order_share": 0.9})
    assert "BLOOM_MIX" in {i.code for i in check_paper(GOOD, spec, COS, UNITS).issues}


def test_issues_point_at_the_part_to_repair() -> None:
    bad = [*GOOD[:3], q("Part B", 2, 5, 2, "CO2", "L1")]
    level = [i for i in check_paper(bad, SPEC, COS, UNITS).issues if i.code == "BLOOM_LEVEL"]
    assert level[0].unit == 1  # Part B


def test_blueprint_rejects_unknown_levels() -> None:
    with pytest.raises(ValueError):
        PartSpec(name="X", count=1, marks_each=1, bloom_levels=["L9"])


def test_plan_slots_covers_everything_and_meets_the_mix() -> None:
    from viit_rules.blueprint import plan_slots

    spec = BlueprintSpec(
        parts=[
            PartSpec(name="Part A", count=4, marks_each=2, bloom_levels=["L1", "L2"]),
            PartSpec(name="Part B", count=2, marks_each=6, bloom_levels=["L3", "L4"]),
        ],
        min_higher_order_share=0.5,
    )
    cos, units = ["CO1", "CO2", "CO3", "CO4", "CO5"], [1, 2, 3, 4, 5]
    slots = plan_slots(spec, cos, units)
    assert [s.id for s in slots] == ["A1", "A2", "A3", "A4", "B1", "B2"]
    questions = [
        PaperQuestion(
            part=s.part,
            slot=s.slot,
            text=f"Question {s.id}?",
            marks=s.marks,
            unit_number=s.unit_number,
            co_code=s.co_code,
            bloom_level=s.bloom_level,
        )
        for s in slots
    ]
    assert check_paper(questions, spec, cos, units, trust_tags=False).passed


def test_untrusted_tags_are_warnings_in_slot_mode() -> None:
    a = [
        q("Part A", 1, 2, 1, "CO1", "L1", tagged_bloom="L3", tagged_co="CO2"),
        q("Part A", 2, 2, 2, "CO2", "L2"),
        q("Part B", 1, 5, 1, "CO1", "L3"),
        q("Part B", 2, 5, 2, "CO2", "L4"),
    ]
    trusted = check_paper(a, SPEC, COS, UNITS)
    planned = check_paper(a, SPEC, COS, UNITS, trust_tags=False)
    assert not trusted.passed and planned.passed
    assert {i.code for i in planned.issues} == {"TAG_MISMATCH", "CO_TAG_MISMATCH"}


def test_questions_must_be_self_contained() -> None:
    from viit_rules.blueprint import refers_to_missing_material

    bad = [
        "Given an undirected graph with 8 vertices and the adjacency list representation shown, "
        "use BFS to find the shortest path.",
        "Trace the code below and give its output.",
        "Using the following table, compute the average.",
        "Refer to Figure 2 and label the nodes.",
        "Insert the keys as shown above.",
    ]
    good = [
        "Insert the keys 5, 3, 8 into an empty BST and draw the tree after each insertion.",
        "Show that the height of a complete binary tree with n nodes is O(log n).",
        "Explain how a hash table handles collisions.",
    ]
    assert all(refers_to_missing_material(t) for t in bad)
    assert not any(refers_to_missing_material(t) for t in good)
    a = [
        q("Part A", 1, 2, 1, "CO1", "L1", text="Trace the code below."),
        q("Part A", 2, 2, 2, "CO2", "L2"),
        q("Part B", 1, 5, 1, "CO1", "L3"),
        q("Part B", 2, 5, 2, "CO2", "L4"),
    ]
    report = check_paper(a, SPEC, COS, UNITS, trust_tags=False)
    assert [i.path for i in report.errors if i.code == "NOT_SELF_CONTAINED"] == ["parts[0].slot[1]"]
