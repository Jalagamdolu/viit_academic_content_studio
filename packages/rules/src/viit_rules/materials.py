"""Lecture material checks (rule 1: code decides).

The model drafts notes, a slide outline and a quiz from retrieved excerpts; Python decides
whether the draft is usable: counts, citations that point at real excerpts, and quiz
questions that are well formed (4 distinct options, one valid answer, no duplicates).

TODO(VIIT) #46: VIIT's expectations for notes length, slides per lecture and quiz size.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping

from viit_schemas.llm.lecture_material import LectureMaterialV1
from viit_schemas.syllabus import Severity, ValidationIssue, ValidationReport

RULES_VERSION = "material-rules-v2"
E, W = Severity.ERROR, Severity.WARNING

MIN_SECTIONS, MAX_SECTIONS = 2, 12
MIN_SLIDES, MAX_SLIDES = 4, 20
MAX_BULLETS = 6
MIN_QUIZ, MAX_QUIZ = 5, 15
OPTIONS = 4


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


_STOP = frozenset(
    [
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "which",
        "into",
        "onto",
        "than",
        "then",
        "there",
        "their",
        "they",
        "them",
        "its",
        "are",
        "was",
        "were",
        "has",
        "have",
        "had",
        "not",
        "but",
        "all",
        "any",
        "each",
        "per",
        "can",
        "may",
        "will",
        "one",
        "two",
        "also",
        "only",
        "more",
        "most",
        "when",
        "what",
        "how",
        "why",
        "who",
        "whom",
        "over",
        "under",
        "about",
        "between",
    ]
)


# Phrasings that mean the same thing. A distractor in the same group as the answer is a second
# correct option (e.g. "FILO" for a LIFO question). Normalised with _norm. Extend as found.
_SAME_MEANING: tuple[frozenset[str], ...] = (
    frozenset({"lifo", "filo", "last in first out", "first in last out"}),
    frozenset({"fifo", "lilo", "first in first out", "last in last out"}),
    frozenset({"o 1", "constant", "constant time"}),
    frozenset({"o n", "linear", "linear time"}),
    frozenset({"o log n", "logarithmic", "logarithmic time"}),
    frozenset({"o n 2", "o n n", "quadratic", "quadratic time"}),
    frozenset({"o n log n", "linearithmic", "n log n"}),
)


def _meaning(option: str) -> int | None:
    """The group an option belongs to: its whole text is made of that group's phrasings
    ("LIFO (Last In, First Out)" -> the LIFO group; "not LIFO" -> none)."""
    text = f" {_norm(option)} "
    for n, group in enumerate(_SAME_MEANING):
        rest = text
        for phrase in sorted(group, key=len, reverse=True):
            rest = rest.replace(f" {phrase} ", " ")
        if rest != text and not rest.strip():
            return n
    return None


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def answer_supported(answer: str, cited: str) -> bool:
    """Is the answer key backed by the cited passage? The whole answer appears in it, or every
    content word of the answer does (light stemming: "operations" matches "operation")."""
    a, c = _norm(answer), _norm(cited)
    if not a or not c:
        return False
    if f" {a} " in f" {c} ":
        return True
    terms = [w for w in _words(answer) if len(w) >= 3 and w not in _STOP]
    if not terms:
        return False
    cited_words = set(_words(cited))

    def hit(t: str) -> bool:
        stem = t[: max(4, len(t) - 2)] if len(t) > 5 else t
        return any(w.startswith(stem) or (t.startswith(w) and len(w) >= 4) for w in cited_words)

    return all(hit(t) for t in terms)


def check_material(
    content: LectureMaterialV1,
    source_keys: Collection[str],
    source_texts: Mapping[str, str] | None = None,
) -> ValidationReport:
    """`source_texts` (key -> passage text): when given, every quiz answer must be supported by
    the passages its question cites (UNGROUNDED_ANSWER, an error)."""
    issues: list[ValidationIssue] = []
    keys = set(source_keys)

    def add(code: str, message: str, path: str = "", sev: Severity = E) -> None:
        issues.append(ValidationIssue(code=code, severity=sev, message=message, path=path))

    def cites(path: str, label: str, cited: list[str], required: bool = True) -> None:
        unknown = sorted(set(cited) - keys)
        if unknown:
            add(
                "UNKNOWN_SOURCE",
                f"{label} cites {', '.join(unknown)}, which is not an excerpt.",
                path,
            )
        if required and not set(cited) & keys:
            add("NO_CITATION", f"{label} cites no excerpt.", path)

    if not MIN_SECTIONS <= len(content.notes) <= MAX_SECTIONS:
        add(
            "NOTES_COUNT",
            f"Notes need {MIN_SECTIONS}-{MAX_SECTIONS} sections; there are {len(content.notes)}.",
        )
    for n, s in enumerate(content.notes):
        path = f"notes[{n}]"
        if not s.heading.strip() or not s.body.strip():
            add("EMPTY_SECTION", f"Notes section {n + 1} has no heading or text.", path)
        cites(path, f"Notes section {n + 1}", s.cites)

    if not MIN_SLIDES <= len(content.slides) <= MAX_SLIDES:
        add(
            "SLIDES_COUNT",
            f"The outline needs {MIN_SLIDES}-{MAX_SLIDES} slides; there are {len(content.slides)}.",
        )
    for n, sl in enumerate(content.slides):
        path = f"slides[{n}]"
        if not sl.title.strip():
            add("EMPTY_SLIDE", f"Slide {n + 1} has no title.", path)
        if len(sl.bullets) > MAX_BULLETS:
            add(
                "TOO_MANY_BULLETS",
                f"Slide {n + 1} has {len(sl.bullets)} bullets (max {MAX_BULLETS}).",
                path,
                W,
            )
        cites(path, f"Slide {n + 1}", sl.cites, required=False)

    if not MIN_QUIZ <= len(content.quiz) <= MAX_QUIZ:
        add(
            "QUIZ_COUNT",
            f"The quiz needs {MIN_QUIZ}-{MAX_QUIZ} questions; there are {len(content.quiz)}.",
        )
    seen: dict[str, int] = {}
    for n, q in enumerate(content.quiz):
        path = f"quiz[{n}]"
        label = f"Quiz question {n + 1}"
        if not q.question.strip():
            add("EMPTY_QUESTION", f"{label} has no text.", path)
        options = [_norm(o) for o in q.options]
        if len(q.options) != OPTIONS or any(not o for o in options):
            add("OPTIONS", f"{label} needs exactly {OPTIONS} non-empty options.", path)
        elif len(set(options)) != OPTIONS:
            add("DUPLICATE_OPTIONS", f"{label} repeats an option.", path)
        if not 0 <= q.answer_index < len(q.options):
            add("ANSWER", f"{label} has no valid answer.", path)
        else:
            group = _meaning(q.options[q.answer_index])
            same = [
                "ABCD"[k] if k < 4 else str(k + 1)
                for k, o in enumerate(q.options)
                if k != q.answer_index and group is not None and _meaning(o) == group
            ]
            if same:
                add(
                    "SAME_AS_ANSWER",
                    f"{label}: option {', '.join(same)} means the same as the correct answer; "
                    "replace it with a clearly wrong option.",
                    path,
                    W,
                )
        cites(path, label, q.cites)
        if source_texts is not None and 0 <= q.answer_index < len(q.options):
            cited = " ".join(source_texts.get(k, "") for k in q.cites)
            if not answer_supported(q.options[q.answer_index], cited):
                add(
                    "UNGROUNDED_ANSWER",
                    f"{label}: the answer is not supported by the cited passage "
                    f"({', '.join(q.cites) or 'none cited'}).",
                    path,
                )
        key = _norm(q.question)
        if key and key in seen:
            add("DUPLICATE_QUESTION", f"{label} repeats question {seen[key] + 1}.", path)
        else:
            seen[key] = n
    return ValidationReport(
        rules_version=RULES_VERSION,
        passed=not any(i.severity == E for i in issues),
        issues=issues,
    )


def chunk_text(pages: list[str], *, size: int = 1200, overlap: int = 150) -> list[tuple[int, str]]:
    """Split page texts into (page_number, chunk) pieces of about `size` characters, cutting
    at paragraph or sentence breaks where possible, with a small overlap between pieces."""
    out: list[tuple[int, str]] = []
    for page_no, raw in enumerate(pages, start=1):
        text = re.sub(r"[ \t]+", " ", raw).strip()
        start = 0
        while start < len(text):
            end = min(len(text), start + size)
            if end < len(text):
                window = text[start:end]
                cut = max(window.rfind("\n\n"), window.rfind(". "))
                if cut > size // 2:
                    end = start + cut + 1
            piece = text[start:end].strip()
            if len(piece) >= 40:
                out.append((page_no, piece))
            if end >= len(text):
                break
            start = max(end - overlap, start + 1)
    return out
