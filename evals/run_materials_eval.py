"""Module 3 eval: lecture material (notes, slides, quiz) from SYNTHETIC course text.

    RUN_LIVE_GEMINI=1 uv run python evals/run_materials_eval.py [--langsmith]
    uv run python evals/run_materials_eval.py --fake

Same pipeline as the worker: chunk_text -> embeddings (gemini-embedding-001 live, a hashed
bag-of-words with --fake) -> nearest 8 chunks (cosine, in Python) -> lecture_material/v1 ->
viit_rules.materials decides -> repair (max 2). Metrics: first-try pass, rounds, final
pass, retrieval hit (a chunk from the topic's own section was retrieved), grounded share
(quiz answers whose key words appear in a cited excerpt), calls, tokens, cost.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from typing import Any
from uuid import uuid4

from common import (
    Metrics,
    live_settings,
    live_transport,
    new_client,
    parser,
    print_table,
    run,
    upload,
    usage,
)
from viit_core.config import Settings
from viit_llm.prompts import LECTURE_MATERIAL_V1, LECTURE_QUIZ_FIX_V1
from viit_llm.transport import FakeEmbedder, TransportResult, Usage
from viit_rules.materials import answer_supported, chunk_text
from viit_schemas.llm.lecture_material import LectureMaterialV1, QuizFixV1
from viit_worker.workflows.lecture_material import (
    MAX_REPAIR_ROUNDS,
    TOP_K,
    apply_quiz_fix,
    material_inputs,
    quiz_fix_inputs,
    review_material,
    source_texts,
)

SECTIONS = {
    "stacks": (
        "A stack stores items in last in, first out order. Push places an item on the top; pop "
        "removes the top item. Peek reads the top without removing it. Popping an empty stack "
        "is called underflow; pushing onto a full array-based stack is overflow. Stacks support "
        "function calls, undo features and the evaluation of postfix expressions."
    ),
    "queues": (
        "A queue stores items in first in, first out order. Enqueue adds at the rear and dequeue "
        "removes from the front. A circular queue reuses the array by wrapping the rear index "
        "around. Queues model waiting lines, printer jobs and breadth-first search."
    ),
    "linked lists": (
        "A singly linked list is a chain of nodes where each node holds data and a pointer to the "
        "next node. Insertion at the head takes constant time; searching takes linear time. A "
        "doubly linked list also keeps a pointer to the previous node, which makes deletion of a "
        "given node easier."
    ),
}
CASES = [("stacks", "stack push and pop operations"), ("queues", "queue enqueue and dequeue")]


def corpus() -> list[tuple[str, int, str]]:
    """(section, page, chunk) - each section repeated with filler so it spans chunks."""
    out = []
    for page, (name, text) in enumerate(SECTIONS.items(), start=1):
        for _, chunk in chunk_text([(text + " ") * 4], size=500, overlap=80):
            out.append((name, page, chunk))
    return out


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class FakeMaterial:
    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: Any,
        response_schema: Any,
        thinking_level: str | None = None,
    ) -> TransportResult:
        keys = re.findall(r"^\[(S\d+)\] .*\n(.+)$", prompt, re.M)
        first, passage = keys[0] if keys else ("S1", "push pop")
        answer = " ".join(passage.split()[:3])
        body = {
            "notes": [
                {"heading": f"Part {i}", "body": "Explained from the excerpts.", "cites": [first]}
                for i in range(3)
            ],
            "slides": [
                {"title": f"Slide {i}", "bullets": ["one", "two"], "cites": [first]}
                for i in range(5)
            ],
            "quiz": [
                {
                    "question": f"Question {i}?",
                    "options": [answer, f"wrong {i}a", f"wrong {i}b", f"wrong {i}c"],
                    "answer_index": 0,
                    "explanation": "From the text.",
                    "cites": [first],
                }
                for i in range(5)
            ],
        }
        return TransportResult(text=json.dumps(body), usage=Usage(2500, 900, 0))


async def one(client: Any, settings: Settings, section: str, topic: str) -> Metrics:
    workflow = uuid4()
    chunks = corpus()
    model, dim = settings.gemini_embedding_model, settings.gemini_embedding_dim
    docs = await client.embed(
        [c[2] for c in chunks], model=model, dim=dim, workflow_id=workflow, node="eval_embed"
    )
    query = await client.embed(
        [topic],
        model=model,
        dim=dim,
        workflow_id=workflow,
        node="eval_query",
        task_type="RETRIEVAL_QUERY",
    )
    ranked = sorted(range(len(chunks)), key=lambda i: -cosine(docs.vectors[i], query.vectors[0]))[
        :TOP_K
    ]
    sources: list[dict[str, Any]] = [
        {
            "key": f"S{n + 1}",
            "source_title": "Synthetic notes.pdf",
            "page": chunks[i][1],
            "section": chunks[i][0],
            "text": chunks[i][2],
        }
        for n, i in enumerate(ranked)
    ]
    texts = source_texts(sources)
    ctx = {
        "course_title": "TST101 Data Structures (Synthetic)",
        "unit": "(not tied to one unit)",
        "course_outcomes": "CO1: Implement list-based data structures.",
    }
    task = settings.llm_task("notes")
    common: dict[str, Any] = {
        "model": task.model, "chain": task.chain, "thinking_level": task.thinking_level,
        "workflow_id": workflow,
    }  # fmt: skip
    notes: list[str] = []
    redo: list[int] | None = None
    rounds, first, fixes = 0, False, 0
    content: LectureMaterialV1 | None = None
    for attempt in range(1, MAX_REPAIR_ROUNDS + 2):
        if redo and content is not None:  # only the unsupported quiz questions (as the worker)
            fixes += len(redo)
            fix = await client.generate(
                LECTURE_QUIZ_FIX_V1, quiz_fix_inputs(ctx, topic, sources, content, redo, notes),
                QuizFixV1, node="eval_fix", item_key=",".join(map(str, redo)), attempt=attempt,
                **common,
            )  # fmt: skip
            content = apply_quiz_fix(content, redo, fix.value)
        else:
            result = await client.generate(
                LECTURE_MATERIAL_V1, material_inputs(ctx, topic, sources, notes),
                LectureMaterialV1, node="eval_material", item_key="all", attempt=attempt,
                **common,
            )  # fmt: skip
            content = result.value
        report, redo, notes = review_material(content, sources)
        if attempt == 1:
            first = report.passed
            if not first:  # check codes only
                print(f"{section} first try:", ", ".join(sorted(i.code for i in report.errors)),
                      file=sys.stderr)  # fmt: skip
        if report.passed or attempt > MAX_REPAIR_ROUNDS:
            break
        rounds += 1
    assert content is not None
    supported = sum(
        0 <= q.answer_index < len(q.options)
        and answer_supported(q.options[q.answer_index], " ".join(texts.get(k, "") for k in q.cites))
        for q in content.quiz
    )
    grounded = round(supported / max(len(content.quiz), 1), 2)
    return {
        "first_try": first,
        "rounds": rounds,
        "quiz_reasked": fixes,
        "passed": report.passed and grounded == 1.0,  # every answer in its cited passage
        "retrieval_hit": any(s["section"] == section for s in sources[:3]),
        "grounded": grounded,
        "quiz": len(content.quiz),
    }


async def main(args: argparse.Namespace) -> int:
    if args.fake:
        transport: Any = FakeMaterial()
        embedder: Any = FakeEmbedder()
        settings = Settings(
            gemini_model_notes="fake-model",
            gemini_model_notes_fallback="",
            gemini_embedding_model="fake-embedding",
        )
    else:
        transport = live_transport()
        if transport is None:
            return 2
        embedder, settings = None, live_settings()
    rows = []
    for section, topic in CASES:
        client, store = new_client(transport, embedder, shared=not args.fake)
        rows.append((section, {**await one(client, settings, section, topic), **usage(store)}))
    print_table(
        f"Lecture material eval - {LECTURE_MATERIAL_V1.name}/{LECTURE_MATERIAL_V1.version}", rows
    )
    if args.langsmith and not args.fake:
        upload(
            "viit-lecture-material-synthetic",
            f"{LECTURE_MATERIAL_V1.name}/{LECTURE_MATERIAL_V1.version}",
            rows,
        )
    return 0 if all(m["passed"] for _, m in rows) or not args.fake else 1


if __name__ == "__main__":
    run(main, parser(__doc__).parse_args())
