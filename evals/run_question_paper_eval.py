"""Module 2 eval: question paper drafting against the SYNTHETIC blueprint and question bank.

    RUN_LIVE_GEMINI=1 uv run python evals/run_question_paper_eval.py [--langsmith]
    uv run python evals/run_question_paper_eval.py --fake

Same prompts and rules as the sealed workflow: one call per part (question_paper_part/v1),
one blind tagging call (question_tag/v1), viit_rules.blueprint.check_paper decides, failing
parts are redrafted (max 2 rounds). SYNTHETIC course and bank only - never a real paper.
Reports METRICS ONLY (no question text is printed or uploaded): first-try pass, rounds,
final pass, drafter/tagger Bloom agreement, calls, tokens, cost.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path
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
from viit_llm.prompts import QUESTION_PAPER_PART_V1, QUESTION_TAG_V1
from viit_llm.transport import TransportResult, Usage
from viit_rules.blueprint import BlueprintSpec, PaperQuestion, check_paper
from viit_schemas.llm.question_paper_part import QuestionPaperPartV1
from viit_schemas.llm.question_tag import QuestionTagV1

ROOT = Path(__file__).resolve().parents[1]
COURSE = json.loads(
    (ROOT / "evals/datasets/syllabus_extraction/syn_ds/labels.json").read_text(encoding="utf-8")
)
MAX_REPAIR_ROUNDS = 2


def blueprints() -> list[tuple[str, BlueprintSpec]]:
    with (ROOT / "supabase/seed/exam.blueprints.csv").open(encoding="utf-8") as f:
        return [
            (r["name"][:14], BlueprintSpec.model_validate_json(r["spec"]))
            for r in csv.DictReader(f)
        ]


def bank() -> list[dict[str, str]]:
    with (ROOT / "supabase/seed/exam.question_bank.csv").open(encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r["course_code"] == COURSE["course_code"]]


class FakePaper:
    """Drafts at the first allowed level; the tagger agrees except for one question."""

    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        files: Any,
        response_schema: Any,
        thinking_level: str | None = None,
    ) -> TransportResult:
        if response_schema is QuestionTagV1:
            idx = [int(i) for i in re.findall(r"^\[(\d+)\]", prompt, re.M)]
            levels = re.findall(r"\[(L\d)\]", prompt)
            units = re.findall(r"on unit (\d)", prompt)
            tags = [{"index": i, "bloom_level": levels[i], "co_code": f"CO{units[i]}"} for i in idx]
            return TransportResult(text=json.dumps({"tags": tags}), usage=Usage(300, 60, 0))
        slots = [int(x) for x in re.search(r"slot number\): ([\d, ]+)", prompt).group(1).split(",")]  # type: ignore[union-attr]
        level = re.search(r"levels for this part: (L\d)", prompt).group(1)  # type: ignore[union-attr]
        part = "A" if "Part A" in prompt else "B"
        qs = [
            {
                "slot": s,
                "text": f"[{level}] Synthetic {part}{s} on unit {(s - 1 + (0 if part == 'A' else 4)) % 5 + 1}",
                "unit_number": (s - 1 + (0 if part == "A" else 4)) % 5 + 1,
                "co_code": f"CO{(s - 1 + (0 if part == 'A' else 4)) % 5 + 1}",
                "bloom_level": level,
            }
            for s in slots
        ]
        return TransportResult(text=json.dumps({"questions": qs}), usage=Usage(900, 200, 0))


async def one(client: Any, settings: Settings, spec: BlueprintSpec) -> Metrics:
    workflow = uuid4()
    cos = COURSE["course_outcomes"]
    units = COURSE["units"]
    questions: dict[str, dict[str, Any]] = {}
    examples = bank()

    async def draft(n: int, attempt: int, notes: list[str]) -> None:
        part = spec.parts[n]
        task = settings.llm_task("question_paper")
        result = await client.generate(
            QUESTION_PAPER_PART_V1,
            {
                "course_title": f"{COURSE['course_code']} {COURSE['course_title']}",
                "part": f"{part.name} ({part.count} questions, {part.marks_each} marks each)",
                "slots": ", ".join(str(s) for s in range(1, part.count + 1)),
                "bloom_levels": ", ".join(part.bloom_levels),
                "units": "\n".join(
                    f"Unit {u['number']}: {u['title']} ({'; '.join(t['title'] for t in u['topics'])})"
                    for u in units
                ),
                "course_outcomes": "\n".join(f"{c['code']}: {c['statement']}" for c in cos),
                "bank": "\n".join(
                    f"- [unit {b['unit_number']}, {b['co_code']}, {b['bloom_level']}] {b['text']}"
                    for b in examples
                    if b["bloom_level"] in part.bloom_levels
                )
                or "(none)",
                "repair_notes": (
                    "\nThe previous draft of this part had these problems; fix them:\n"
                    + "\n".join(f"- {m}" for m in notes)
                )
                if notes
                else "",
            },
            QuestionPaperPartV1,
            model=task.model,
            chain=task.chain,
            thinking_level=task.thinking_level,
            workflow_id=workflow,
            node="eval_part",
            item_key=f"part-{n}",
            attempt=attempt,
            sealed=True,
        )
        for k in [k for k in questions if k.startswith(f"{part.name}#")]:
            del questions[k]
        for d in result.value.questions:
            if 1 <= d.slot <= part.count:
                questions[f"{part.name}#{d.slot}"] = {
                    "part": part.name,
                    "slot": d.slot,
                    "text": d.text,
                    "marks": part.marks_each,
                    "unit_number": d.unit_number,
                    "co_code": d.co_code,
                    "bloom_level": d.bloom_level,
                }

    async def tag(attempt: int) -> None:
        keys = list(questions)
        task = settings.llm_task("question_tag")
        result = await client.generate(
            QUESTION_TAG_V1,
            {
                "course_outcomes": "\n".join(f"{c['code']}: {c['statement']}" for c in cos),
                "questions": "\n".join(f"[{i}] {questions[k]['text']}" for i, k in enumerate(keys)),
            },
            QuestionTagV1,
            model=task.model,
            chain=task.chain,
            thinking_level=task.thinking_level,
            workflow_id=workflow,
            node="eval_tag",
            item_key="all",
            attempt=attempt,
            sealed=True,
        )
        for t in result.value.tags:
            if 0 <= t.index < len(keys):
                questions[keys[t.index]]["tagged_bloom"] = t.bloom_level
                questions[keys[t.index]]["tagged_co"] = t.co_code

    def check() -> Any:
        return check_paper(
            [PaperQuestion(**q) for q in questions.values()],
            spec,
            [c["code"] for c in cos],
            [u["number"] for u in units],
        )

    for n in range(len(spec.parts)):
        await draft(n, 1, [])
    await tag(1)
    report = check()
    first = report.passed
    rounds = 0
    while not report.passed and rounds < MAX_REPAIR_ROUNDS:
        rounds += 1
        failing = sorted({i.unit for i in report.errors if i.unit is not None}) or list(
            range(len(spec.parts))
        )
        for n in failing:
            await draft(n, rounds + 1, [i.message for i in report.errors if i.unit in (n, None)])
        await tag(rounds + 1)
        report = check()
    tagged = [q for q in questions.values() if q.get("tagged_bloom")]
    agree = sum(q["tagged_bloom"] == q["bloom_level"] for q in tagged) / max(len(tagged), 1)
    if report.errors:  # check codes only (never question text)
        print(
            "remaining checks:", ", ".join(sorted(i.code for i in report.errors)), file=sys.stderr
        )
    return {
        "first_try": first,
        "rounds": rounds,
        "passed": report.passed,
        "bloom_agree": round(agree, 2),
        "errors": len(report.errors),
    }


async def main(args: argparse.Namespace) -> int:
    if args.fake:
        transport: Any = FakePaper()
        settings = Settings(
            gemini_model_question_paper="fake-model",
            gemini_model_question_paper_fallback="",
            gemini_model_question_tag="fake-model",
            gemini_model_question_tag_fallback="",
        )
    else:
        transport = live_transport()
        if transport is None:
            return 2
        settings = live_settings()
    rows = []
    for name, spec in blueprints():
        client, store = new_client(transport)
        rows.append((name, {**await one(client, settings, spec), **usage(store)}))
    print_table(
        f"Question paper eval - {QUESTION_PAPER_PART_V1.name}/{QUESTION_PAPER_PART_V1.version} + {QUESTION_TAG_V1.name}/{QUESTION_TAG_V1.version} (metrics only)",
        rows,
    )
    if args.langsmith and not args.fake:
        upload(
            "viit-question-paper-synthetic",
            f"{QUESTION_PAPER_PART_V1.name}/{QUESTION_PAPER_PART_V1.version}",
            rows,
        )
    return 0 if all(m["passed"] for _, m in rows) or not args.fake else 1


if __name__ == "__main__":
    run(main, parser(__doc__).parse_args())
