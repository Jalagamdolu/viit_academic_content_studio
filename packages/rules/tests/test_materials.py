from __future__ import annotations

from viit_rules.materials import check_material, chunk_text
from viit_schemas.llm.lecture_material import LectureMaterialV1, NoteSection, QuizQuestion, Slide


def good() -> LectureMaterialV1:
    return LectureMaterialV1(
        notes=[NoteSection(heading=f"H{i}", body="Body text.", cites=["S1"]) for i in range(3)],
        slides=[Slide(title=f"T{i}", bullets=["a", "b"], cites=["S2"]) for i in range(5)],
        quiz=[
            QuizQuestion(
                question=f"Question {i}?",
                options=["alpha", "beta", "gamma", "delta"],
                answer_index=i % 4,
                explanation="Because.",
                cites=["S1"],
            )
            for i in range(5)
        ],
    )


def codes(content: LectureMaterialV1) -> set[str]:
    return {i.code for i in check_material(content, ["S1", "S2"]).issues}


def test_good_material_passes() -> None:
    report = check_material(good(), ["S1", "S2"])
    assert report.passed, report.issues


def test_citations_must_point_at_real_excerpts() -> None:
    c = good()
    c.notes[0].cites = ["S9"]
    c.quiz[0].cites = []
    assert {"UNKNOWN_SOURCE", "NO_CITATION"} <= codes(c)


def test_quiz_shape() -> None:
    c = good()
    c.quiz[0].options = ["a", "a", "b", "c"]
    c.quiz[1].options = ["a", "b", "c"]
    c.quiz[2].answer_index = 7
    c.quiz[3].question = c.quiz[4].question
    assert {"DUPLICATE_OPTIONS", "OPTIONS", "ANSWER", "DUPLICATE_QUESTION"} <= codes(c)


def test_counts() -> None:
    c = good()
    c.notes = c.notes[:1]
    c.slides = []
    c.quiz = c.quiz[:2]
    assert {"NOTES_COUNT", "SLIDES_COUNT", "QUIZ_COUNT"} <= codes(c)


def test_too_many_bullets_is_a_warning() -> None:
    c = good()
    c.slides[0].bullets = ["x"] * 8
    report = check_material(c, ["S1", "S2"])
    assert report.passed and any(i.code == "TOO_MANY_BULLETS" for i in report.issues)


def test_chunk_text_keeps_pages_and_overlaps() -> None:
    page = ". ".join(f"Sentence number {i} about stacks and queues" for i in range(80))
    chunks = chunk_text([page, "short", "Second page text that is long enough to keep."])
    assert chunks[0][0] == 1 and chunks[-1][0] == 3
    assert all(len(t) <= 1200 for _, t in chunks)
    assert not any(t == "short" for _, t in chunks)
    first, second = chunks[0][1], chunks[1][1]
    assert first[-60:].split()[-1] in second  # overlap


def test_answer_must_be_supported_by_the_cited_passage() -> None:
    from viit_rules.materials import answer_supported

    passage = "The push operation adds an element on top of the stack in constant time, O(1)."
    assert answer_supported("O(1)", passage)
    assert answer_supported("Adds elements on top", passage)
    assert answer_supported("push operation", passage)
    assert not answer_supported("LIFO", passage)
    assert not answer_supported("Removes the bottom element", passage)
    texts = {"S1": passage, "S2": "Queues use first in, first out order."}
    c = good()
    for q in c.quiz:
        q.options, q.answer_index, q.cites = ["O(1)", "O(n)", "O(log n)", "O(n^2)"], 0, ["S1"]
        q.question = f"{q.question} cost of push"
    assert check_material(c, ["S1", "S2"], texts).passed
    c.quiz[1].cites = ["S2"]  # answer not in the passage it cites
    report = check_material(c, ["S1", "S2"], texts)
    assert not report.passed
    assert [i.path for i in report.issues if i.code == "UNGROUNDED_ANSWER"] == ["quiz[1]"]


def test_distractor_meaning_the_same_as_the_answer_is_a_warning() -> None:
    c = good()
    c.quiz[0].options = ["FIFO", "LIFO", "LILO", "FILO"]  # FILO = LIFO
    c.quiz[0].answer_index = 1
    c.quiz[1].options = ["O(n)", "O(log n)", "O(1)", "constant time"]
    c.quiz[1].answer_index = 2
    c.quiz[2].options = ["LIFO (Last In, First Out)", "FIFO", "random", "not LIFO"]
    c.quiz[2].answer_index = 0
    report = check_material(c, ["S1", "S2"])
    same = [i for i in report.issues if i.code == "SAME_AS_ANSWER"]
    assert [(i.path, i.severity.value) for i in same] == [
        ("quiz[0]", "warning"),
        ("quiz[1]", "warning"),
    ]
    assert "option D" in same[0].message and "option D" in same[1].message
    assert report.passed  # a warning for faculty, not a blocker
    # a clearly wrong distractor clears it ("not LIFO" in quiz[2] is not a second answer)
    c.quiz[0].options[3] = "Random access"
    c.quiz[1].options[3] = "O(n^2)"
    assert "SAME_AS_ANSWER" not in codes(c)
